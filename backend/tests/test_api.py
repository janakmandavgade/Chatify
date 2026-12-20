"""API tests. Need a MongoDB (MONGO_URI, default mongodb://127.0.0.1:27017).

The LLM is mocked, so no API key or network access is used.
Run:  cd backend && .venv/bin/pytest -q
"""
import io
import os
import sys
import uuid

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["MONGO_DB"] = f"chatify_test_{uuid.uuid4().hex[:8]}"
os.environ.setdefault("SECRET_KEY", "test-secret")

import config  # noqa: E402
import llm  # noqa: E402
import requests  # noqa: E402
from pymongo import MongoClient  # noqa: E402

client = MongoClient(config.MONGO_URI, serverSelectionTimeoutMS=2000, tz_aware=True)
try:
    client.admin.command("ping")
except Exception:  # pragma: no cover
    pytest.skip("MongoDB not reachable", allow_module_level=True)

from app import create_app  # noqa: E402


def make_pdf(text):
    """Build a tiny one-page PDF with the given text (no extra dependency)."""
    stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode()
    objs = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = io.BytesIO()
    out.write(b"%PDF-1.4\n")
    offsets = []
    for i, body in enumerate(objs, 1):
        offsets.append(out.tell())
        out.write(b"%d 0 obj\n" % i + body + b"\nendobj\n")
    xref = out.tell()
    out.write(b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1))
    for off in offsets:
        out.write(b"%010d 00000 n \n" % off)
    out.write(b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, xref))
    return out.getvalue()


@pytest.fixture(scope="module")
def app():
    application = create_app(client)
    yield application
    client.drop_database(config.MONGO_DB)


@pytest.fixture
def c(app):
    return app.test_client()


@pytest.fixture
def calls(monkeypatch):
    """Mock both providers; record which were called and the prompt."""
    record = {"order": [], "messages": None, "fail": set(), "fail_mid": set()}

    def fake(name):
        def fn(messages):
            record["order"].append(name)
            record["messages"] = messages
            if name in record["fail"]:
                raise llm.LLMError(f"{name} down")
            yield "model", f"{name}-model"
            yield "text", "answer "
            if name in record["fail_mid"]:
                raise llm.LLMError(f"{name} died mid-stream")
            yield "text", f"from {name}"

        return fn

    monkeypatch.setattr(
        llm, "PROVIDERS", {"openrouter": fake("openrouter"), "groq": fake("groq"), "gemini": fake("gemini")}
    )
    monkeypatch.setattr(config, "LLM_PROVIDERS", ["openrouter", "groq", "gemini"])
    return record


def signup(c, email=None):
    email = email or f"{uuid.uuid4().hex[:8]}@example.com"
    r = c.post("/api/auth/signup", json={"email": email, "password": "secret123"})
    assert r.status_code == 201, r.json
    return {"Authorization": f"Bearer {r.json['token']}"}, email


def test_health(c):
    r = c.get("/api/health")
    assert r.status_code == 200
    assert r.json["mongo"] is True


def test_signup_login_me(c):
    h, email = signup(c)
    assert c.get("/api/auth/me", headers=h).json["user"]["email"] == email
    assert c.post("/api/auth/signup", json={"email": email, "password": "secret123"}).status_code == 409
    assert c.post("/api/auth/login", json={"email": email.upper(), "password": "secret123"}).status_code == 200
    assert c.post("/api/auth/login", json={"email": email, "password": "wrong"}).status_code == 401
    assert c.post("/api/auth/signup", json={"email": "bad", "password": "secret123"}).status_code == 400
    assert c.post("/api/auth/signup", json={"email": "a@b.co", "password": "123"}).status_code == 400


def test_auth_required(c):
    assert c.get("/api/chats").status_code == 401
    assert c.get("/api/chats", headers={"Authorization": "Bearer junk"}).status_code == 401


def test_chat_crud_and_isolation(c):
    h, _ = signup(c)
    other, _ = signup(c)
    chat = c.post("/api/chats", headers=h).json
    assert chat["title"] == "New chat"
    assert [x["id"] for x in c.get("/api/chats", headers=h).json["chats"]] == [chat["id"]]
    assert c.get("/api/chats", headers=other).json["chats"] == []
    assert c.get(f"/api/chats/{chat['id']}", headers=other).status_code == 404
    assert c.patch(f"/api/chats/{chat['id']}", headers=h, json={"title": "Renamed"}).json["title"] == "Renamed"
    assert c.delete(f"/api/chats/{chat['id']}", headers=other).status_code == 404
    assert c.delete(f"/api/chats/{chat['id']}", headers=h).status_code == 204
    assert c.get("/api/chats", headers=h).json["chats"] == []


def test_general_chat_and_auto_title(c, calls):
    h, _ = signup(c)
    chat = c.post("/api/chats", headers=h).json
    r = c.post(f"/api/chats/{chat['id']}/messages", headers=h, json={"content": "Hello there"})
    assert r.status_code == 200, r.json
    assert r.json["messages"][1]["content"] == "answer from openrouter"
    assert r.json["messages"][1]["provider"] == "openrouter"
    assert r.json["title"] == "Hello there"
    assert calls["order"] == ["openrouter"]
    detail = c.get(f"/api/chats/{chat['id']}", headers=h).json
    assert [m["role"] for m in detail["messages"]] == ["user", "assistant"]
    # history is sent on the next turn
    c.post(f"/api/chats/{chat['id']}/messages", headers=h, json={"content": "Again"})
    assert [m["role"] for m in calls["messages"]] == ["system", "user", "assistant", "user"]


def test_fallback_to_groq_then_gemini(c, calls):
    calls["fail"].add("openrouter")
    h, _ = signup(c)
    chat = c.post("/api/chats", headers=h).json
    r = c.post(f"/api/chats/{chat['id']}/messages", headers=h, json={"content": "Hi"})
    assert r.json["messages"][1]["provider"] == "groq"
    assert calls["order"] == ["openrouter", "groq"]

    calls["order"].clear()
    calls["fail"].add("groq")
    r = c.post(f"/api/chats/{chat['id']}/messages", headers=h, json={"content": "Hi again"})
    assert r.json["messages"][1]["provider"] == "gemini"
    assert calls["order"] == ["openrouter", "groq", "gemini"]


def test_all_providers_fail(c, calls):
    calls["fail"].update({"openrouter", "groq", "gemini"})
    h, _ = signup(c)
    chat = c.post("/api/chats", headers=h).json
    r = c.post(f"/api/chats/{chat['id']}/messages", headers=h, json={"content": "Hi"})
    assert r.status_code == 502
    assert c.get(f"/api/chats/{chat['id']}", headers=h).json["messages"] == []


def test_upload_and_ask_document(c, calls):
    h, _ = signup(c)
    chat = c.post("/api/chats", headers=h).json
    pdf = make_pdf("The secret launch code is PINEAPPLE42 for project Zephyr.")
    r = c.post(
        f"/api/chats/{chat['id']}/documents",
        headers=h,
        data={"file": (io.BytesIO(pdf), "zephyr.pdf")},
        content_type="multipart/form-data",
    )
    assert r.status_code == 201, r.json
    assert r.json["pages"] == 1
    detail = c.get(f"/api/chats/{chat['id']}", headers=h).json
    assert detail["title"] == "zephyr.pdf"
    assert len(detail["documents"]) == 1

    r = c.post(f"/api/chats/{chat['id']}/messages", headers=h, json={"content": "What is the launch code?"})
    assert r.status_code == 200
    context = calls["messages"][1]["content"]
    assert "PINEAPPLE42" in context
    assert r.json["messages"][1]["sources"][0]["document"] == "zephyr.pdf"

    doc_id = detail["documents"][0]["id"]
    assert c.delete(f"/api/chats/{chat['id']}/documents/{doc_id}", headers=h).status_code == 204
    assert c.get(f"/api/chats/{chat['id']}", headers=h).json["documents"] == []


def test_upload_rejects_non_pdf(c):
    h, _ = signup(c)
    chat = c.post("/api/chats", headers=h).json
    r = c.post(
        f"/api/chats/{chat['id']}/documents",
        headers=h,
        data={"file": (io.BytesIO(b"hello"), "x.txt")},
        content_type="multipart/form-data",
    )
    assert r.status_code == 400


def test_real_provider_chain_with_http_mocked(monkeypatch):
    """Real provider functions, HTTP mocked as SSE streams:
    OpenRouter streams nothing, Groq returns 429, Gemini streams the answer."""
    monkeypatch.setattr(config, "OPENROUTER_API_KEY", "k1")
    monkeypatch.setattr(config, "GROQ_API_KEY", "k3")
    monkeypatch.setattr(config, "GEMINI_API_KEY", "k2")
    monkeypatch.setattr(config, "LLM_PROVIDERS", ["openrouter", "groq", "gemini"])
    monkeypatch.setattr(llm, "PROVIDERS", {"openrouter": llm._openrouter, "groq": llm._groq, "gemini": llm._gemini})
    seen = []

    class Resp:
        def __init__(self, lines, status=200):
            self.status_code, self.lines, self.text, self.encoding = status, lines, "rate limited", None

        def iter_lines(self, chunk_size=512, decode_unicode=False):
            return iter(self.lines)

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def fake_post(url, **kw):
        seen.append(url.split("/")[2])
        assert kw["stream"] is True
        if "groq" in url:
            assert kw["json"]["model"] == config.GROQ_MODEL and kw["json"]["stream"] is True
            return Resp([], 429)
        if "openrouter" in url:
            assert kw["json"]["model"] == config.OPENROUTER_MODEL
            assert kw["json"]["reasoning"] == {"enabled": False}
            return Resp([": OPENROUTER PROCESSING", 'data: {"model":"x","choices":[{"delta":{"content":""}}]}', "data: [DONE]"])
        assert url.endswith(":streamGenerateContent?alt=sse")
        assert kw["json"]["systemInstruction"]["parts"][0]["text"] == "sys"
        assert kw["json"]["generationConfig"]["thinkingConfig"] == {"thinkingBudget": 0}
        return Resp(
            [
                'data: {"candidates":[{"content":{"parts":[{"text":"gem "}]}}]}',
                "",
                'data: {"candidates":[{"content":{"parts":[{"text":"thinking","thought":true},{"text":"ok"}]},"finishReason":"STOP"}]}',
            ]
        )

    monkeypatch.setattr(requests, "post", fake_post)
    events = list(llm.stream([{"role": "system", "content": "sys"}, {"role": "user", "content": "q"}]))
    assert events == [
        ("provider", "gemini", config.GEMINI_MODEL),
        ("delta", "gem "),
        ("delta", "ok"),
        ("done", "gemini", config.GEMINI_MODEL, "gem ok"),
    ]
    assert seen == ["openrouter.ai", "api.groq.com", "generativelanguage.googleapis.com"]


def test_truncated_stream_falls_back(monkeypatch):
    """OpenRouter sends tokens then the connection ends without [DONE]: reset, Groq answers."""
    monkeypatch.setattr(config, "OPENROUTER_API_KEY", "k1")
    monkeypatch.setattr(config, "GROQ_API_KEY", "k3")
    monkeypatch.setattr(config, "LLM_PROVIDERS", ["openrouter", "groq"])
    monkeypatch.setattr(llm, "PROVIDERS", {"openrouter": llm._openrouter, "groq": llm._groq})

    class Resp:
        status_code, text, encoding = 200, "", None

        def __init__(self, lines):
            self.lines = lines

        def iter_lines(self, chunk_size=512, decode_unicode=False):
            return iter(self.lines)

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def fake_post(url, **kw):
        if "openrouter" in url:
            return Resp(['data: {"model":"m1","choices":[{"delta":{"content":"half an"}}]}'])
        return Resp(
            [
                'data: {"model":"m2","choices":[{"delta":{"content":"full answer"}}]}',
                'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}',
                "data: [DONE]",
            ]
        )

    monkeypatch.setattr(requests, "post", fake_post)
    kinds = [e[0] for e in llm.stream([{"role": "user", "content": "q"}])]
    assert kinds == ["provider", "delta", "reset", "provider", "delta", "done"]
    assert llm.complete([{"role": "user", "content": "q"}])[:2] == ("full answer", "groq")


def parse_sse(body):
    import json

    return [json.loads(line[5:]) for line in body.decode().splitlines() if line.startswith("data:")]


def test_stream_endpoint(c, calls):
    h, _ = signup(c)
    chat = c.post("/api/chats", headers=h).json
    r = c.post(f"/api/chats/{chat['id']}/messages/stream", headers=h, json={"content": "Hello stream"})
    assert r.status_code == 200
    assert r.mimetype == "text/event-stream"
    events = parse_sse(r.data)
    assert [e["type"] for e in events] == ["provider", "delta", "delta", "done"]
    assert events[0]["provider"] == "openrouter"
    assert "".join(e["text"] for e in events if e["type"] == "delta") == "answer from openrouter"
    assert events[-1]["title"] == "Hello stream"
    saved = c.get(f"/api/chats/{chat['id']}", headers=h).json["messages"]
    assert saved[1]["content"] == "answer from openrouter"


def test_stream_mid_failure_resets_and_falls_back(c, calls):
    calls["fail_mid"].add("openrouter")
    calls["fail"].add("groq")
    h, _ = signup(c)
    chat = c.post("/api/chats", headers=h).json
    events = parse_sse(c.post(f"/api/chats/{chat['id']}/messages/stream", headers=h, json={"content": "Hi"}).data)
    types = [e["type"] for e in events]
    assert types == ["provider", "delta", "reset", "provider", "delta", "delta", "done"]
    assert events[3]["provider"] == "gemini"
    assert events[-1]["messages"][1]["content"] == "answer from gemini"
    assert events[-1]["messages"][1]["provider"] == "gemini"


def test_stream_all_fail_sends_error(c, calls):
    calls["fail"].update({"openrouter", "groq", "gemini"})
    h, _ = signup(c)
    chat = c.post("/api/chats", headers=h).json
    events = parse_sse(c.post(f"/api/chats/{chat['id']}/messages/stream", headers=h, json={"content": "Hi"}).data)
    assert [e["type"] for e in events] == ["error"]
    assert c.get(f"/api/chats/{chat['id']}", headers=h).json["messages"] == []


def test_stream_client_disconnect_saves_partial(app, calls):
    calls["fail_mid"].add("openrouter")  # never reached: client leaves first
    c = app.test_client()
    h, _ = signup(c)
    chat = c.post("/api/chats", headers=h).json
    r = c.post(f"/api/chats/{chat['id']}/messages/stream", headers=h, json={"content": "Hi"}, buffered=False)
    it = iter(r.response)
    got = b""
    while b'"delta"' not in got:
        got += next(it)
    r.close()  # simulates the browser aborting
    saved = c.get(f"/api/chats/{chat['id']}", headers=h).json["messages"]
    assert saved[1]["content"] == "answer"
    assert saved[1]["stopped"] is True


def test_stream_validation(c):
    h, _ = signup(c)
    chat = c.post("/api/chats", headers=h).json
    assert c.post(f"/api/chats/{chat['id']}/messages/stream", headers=h, json={"content": " "}).status_code == 400
    assert c.post("/api/chats/nope/messages/stream", headers=h, json={"content": "x"}).status_code == 404
    assert c.post(f"/api/chats/{chat['id']}/messages/stream", json={"content": "x"}).status_code == 401


def test_chunking_and_bm25():
    import retrieval

    text = "\n\n".join(f"Paragraph {i} talks about topic{i} in detail. " * 5 for i in range(20))
    chunks = retrieval.chunk_text(text, 300, 50)
    assert len(chunks) > 5 and all(len(ch) <= 300 for ch in chunks)
    top = retrieval.bm25_top("topic7", [{"text": ch} for ch in chunks], 2)
    assert "topic7" in top[0]["text"]


def test_select_context_covers_every_document():
    import retrieval

    def doc(doc_id, texts):
        return [{"doc_id": doc_id, "idx": i, "text": t} for i, t in enumerate(texts)]

    fitness = doc("fit", [f"Week {i} plan: push-ups squats running drills section {i}. " * 8 for i in range(12)])
    offer = doc("offer", ["Offer letter for the engineer role.", "Salary is 20 LPA with bonus.", "Joining date March."])
    chunks = fitness + offer
    order = ["fit", "offer"]

    # Broad question: opening chunks of BOTH documents, grouped by document.
    picked = retrieval.select_context("Summarize all docs", chunks, order, 5, 16000)
    assert {c["doc_id"] for c in picked} == {"fit", "offer"}
    assert [c["doc_id"] for c in picked] == sorted([c["doc_id"] for c in picked], key=order.index)
    assert [c["idx"] for c in picked if c["doc_id"] == "offer"] == [0, 1, 2]

    # Specific question: best match is included, other doc still represented.
    picked = retrieval.select_context("What is the salary?", chunks, order, 5, 16000)
    assert any(c["doc_id"] == "offer" and c["idx"] == 1 for c in picked)
    assert any(c["doc_id"] == "fit" for c in picked)
    picked = retrieval.select_context("How many push-ups in week 3?", chunks, order, 5, 16000)
    assert sum(c["doc_id"] == "fit" for c in picked) >= 3 and any(c["doc_id"] == "offer" for c in picked)

    # Character budget is respected, but every document keeps one excerpt.
    picked = retrieval.select_context("Summarize all docs", chunks, order, 5, 10)
    assert {c["doc_id"] for c in picked} == {"fit", "offer"} and len(picked) == 2


def test_two_documents_both_reach_the_prompt(c, calls):
    h, _ = signup(c)
    chat = c.post("/api/chats", headers=h).json
    for name, text in [("alpha.pdf", "Alpha project budget is 500 dollars."), ("beta.pdf", "Beta team meets on Fridays.")]:
        r = c.post(
            f"/api/chats/{chat['id']}/documents",
            headers=h,
            data={"file": (io.BytesIO(make_pdf(text)), name)},
            content_type="multipart/form-data",
        )
        assert r.status_code == 201
    r = c.post(f"/api/chats/{chat['id']}/messages", headers=h, json={"content": "Summarize all docs"})
    context = calls["messages"][1]["content"]
    assert "Documents in this chat (2)" in context
    assert "Alpha project budget" in context and "Beta team meets" in context
    assert {s["document"] for s in r.json["messages"][1]["sources"]} == {"alpha.pdf", "beta.pdf"}
