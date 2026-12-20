"""Chatify API: accounts, chat sessions, PDF uploads and LLM answers.

Run locally:   python app.py            (port FLASK_RUN_PORT, default 5001)
Production:    gunicorn -c gunicorn.conf.py app:app
"""
import json
import logging
import os
import re
import uuid
from datetime import datetime, timedelta, timezone
from functools import wraps

import gridfs
import jwt
from flask import Flask, Response, g, jsonify, request, send_from_directory, stream_with_context
from flask_cors import CORS
from pymongo import ASCENDING, DESCENDING, MongoClient
from pymongo.errors import DuplicateKeyError, PyMongoError
from werkzeug.exceptions import HTTPException
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.utils import secure_filename

import config
import llm
import retrieval

logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("chatify")

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

SYSTEM_PROMPT = "You are Chatify, a helpful assistant. Answer clearly and concisely, using Markdown when useful."
DOCUMENT_PROMPT = (
    "The user has attached documents. Base your answer on the excerpts below and cite them like [1]. "
    "When the question is about several or all documents, cover each document by name. "
    "Excerpts are only parts of long documents; for a summary, summarize what the excerpts show. "
    "If the excerpts do not contain the answer, say so, then answer from general knowledge if you can, "
    "making clear which part is not from the document."
)


def utcnow():
    return datetime.now(timezone.utc)


def iso(dt):
    if not dt:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.isoformat()


def create_app(mongo_client=None):
    app = Flask(__name__, static_folder=None)
    app.config["MAX_CONTENT_LENGTH"] = config.MAX_UPLOAD_MB * 1024 * 1024
    CORS(app, resources={r"/api/*": {"origins": [o.strip() for o in config.CORS_ORIGINS.split(",") if o.strip()]}})

    client = mongo_client or MongoClient(config.MONGO_URI, serverSelectionTimeoutMS=5000, tz_aware=True)
    db = client[config.MONGO_DB]
    fs = gridfs.GridFS(db, collection="files")
    app.extensions["mongo_db"] = db

    def ensure_indexes():
        db.users.create_index("email", unique=True)
        db.chats.create_index([("user_id", ASCENDING), ("updated_at", DESCENDING)])
        db.chunks.create_index([("chat_id", ASCENDING), ("doc_id", ASCENDING), ("idx", ASCENDING)])

    try:
        ensure_indexes()
    except PyMongoError as exc:  # Mongo not up yet: retry on first request
        log.warning("could not create indexes yet: %s", exc)
        state = {"done": False}

        def lazy_indexes():
            if not state["done"]:
                ensure_indexes()
                state["done"] = True

        app.before_request(lazy_indexes)

    # ---------------------------------------------------------------- helpers
    def error(message, status):
        return jsonify({"error": message}), status

    def make_token(user):
        payload = {
            "sub": user["_id"],
            "email": user["email"],
            "exp": utcnow() + timedelta(hours=config.JWT_EXPIRES_HOURS),
        }
        return jwt.encode(payload, config.SECRET_KEY, algorithm="HS256")

    def user_json(user):
        return {"id": user["_id"], "email": user["email"]}

    def auth_required(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            header = request.headers.get("Authorization", "")
            token = header[7:] if header.lower().startswith("bearer ") else None
            if not token:
                return error("Not signed in.", 401)
            try:
                payload = jwt.decode(token, config.SECRET_KEY, algorithms=["HS256"])
            except jwt.ExpiredSignatureError:
                return error("Session expired. Please sign in again.", 401)
            except jwt.InvalidTokenError:
                return error("Invalid session. Please sign in again.", 401)
            user = db.users.find_one({"_id": payload.get("sub")})
            if not user:
                return error("Account no longer exists.", 401)
            g.user = user
            return fn(*args, **kwargs)

        return wrapper

    def get_chat_or_404(chat_id):
        chat = db.chats.find_one({"_id": chat_id, "user_id": g.user["_id"]})
        if not chat:
            return None, error("Chat not found.", 404)
        return chat, None

    def chat_summary(chat):
        return {
            "id": chat["_id"],
            "title": chat.get("title") or "New chat",
            "created_at": iso(chat.get("created_at")),
            "updated_at": iso(chat.get("updated_at")),
            "document_count": len(chat.get("documents", [])),
            "message_count": len(chat.get("messages", [])),
        }

    def doc_json(d):
        return {
            "id": d["id"],
            "name": d["name"],
            "pages": d.get("pages"),
            "chunks": d.get("chunks"),
            "size": d.get("size"),
            "uploaded_at": iso(d.get("uploaded_at")),
        }

    def message_json(m):
        out = {"id": m["id"], "role": m["role"], "content": m["content"], "created_at": iso(m.get("created_at"))}
        for key in ("provider", "model", "sources", "stopped"):
            if m.get(key):
                out[key] = m[key]
        return out

    def chat_detail(chat):
        data = chat_summary(chat)
        data["documents"] = [doc_json(d) for d in chat.get("documents", [])]
        data["messages"] = [message_json(m) for m in chat.get("messages", [])]
        return data

    # ------------------------------------------------------------------ errors
    @app.errorhandler(HTTPException)
    def http_error(exc):
        if request.path.startswith("/api/"):
            if exc.code == 413:
                return error(f"File too large (max {config.MAX_UPLOAD_MB} MB).", 413)
            return error(exc.description or exc.name, exc.code)
        return exc

    @app.errorhandler(PyMongoError)
    def mongo_error(exc):
        log.exception("database error")
        return error("Database unavailable. Is MongoDB running?", 503)

    # ------------------------------------------------------------------ health
    @app.get("/api/health")
    def health():
        try:
            client.admin.command("ping")
            mongo_ok = True
        except PyMongoError:
            mongo_ok = False
        return (
            jsonify(
                {
                    "status": "ok" if mongo_ok else "degraded",
                    "mongo": mongo_ok,
                    "llm_providers": llm.configured_providers(),
                    "llm_order": config.LLM_PROVIDERS,
                    "openrouter_model": config.OPENROUTER_MODEL,
                    "groq_model": config.GROQ_MODEL,
                    "gemini_model": config.GEMINI_MODEL,
                    "max_upload_mb": config.MAX_UPLOAD_MB,
                    "signup_enabled": config.SIGNUP_ENABLED,
                }
            ),
            200 if mongo_ok else 503,
        )

    # -------------------------------------------------------------------- auth
    def read_credentials():
        data = request.get_json(silent=True) or {}
        email = str(data.get("email", "")).strip().lower()
        password = str(data.get("password", ""))
        return email, password

    @app.post("/api/auth/signup")
    def signup():
        if not config.SIGNUP_ENABLED:
            return error("Sign-up is disabled.", 403)
        email, password = read_credentials()
        if not EMAIL_RE.match(email):
            return error("Enter a valid email address.", 400)
        if len(password) < 6:
            return error("Password must be at least 6 characters.", 400)
        user = {
            "_id": str(uuid.uuid4()),
            "email": email,
            "password": generate_password_hash(password),
            "created_at": utcnow(),
        }
        try:
            db.users.insert_one(user)
        except DuplicateKeyError:
            return error("An account with this email already exists.", 409)
        return jsonify({"token": make_token(user), "user": user_json(user)}), 201

    @app.post("/api/auth/login")
    def login():
        email, password = read_credentials()
        if not email or not password:
            return error("Email and password are required.", 400)
        user = db.users.find_one({"email": email})
        if not user or not check_password_hash(user["password"], password):
            return error("Wrong email or password.", 401)
        return jsonify({"token": make_token(user), "user": user_json(user)})

    @app.get("/api/auth/me")
    @auth_required
    def me():
        return jsonify({"user": user_json(g.user)})

    # ------------------------------------------------------------------- chats
    @app.get("/api/chats")
    @auth_required
    def list_chats():
        cursor = db.chats.find(
            {"user_id": g.user["_id"]},
            {"documents.id": 1, "title": 1, "created_at": 1, "updated_at": 1},
        ).sort("updated_at", DESCENDING)
        chats = []
        for chat in cursor:
            item = chat_summary(chat)
            item.pop("message_count")
            chats.append(item)
        return jsonify({"chats": chats})

    @app.post("/api/chats")
    @auth_required
    def create_chat():
        now = utcnow()
        title = str((request.get_json(silent=True) or {}).get("title", "")).strip()[:120]
        chat = {
            "_id": str(uuid.uuid4()),
            "user_id": g.user["_id"],
            "title": title or "New chat",
            "created_at": now,
            "updated_at": now,
            "documents": [],
            "messages": [],
        }
        db.chats.insert_one(chat)
        return jsonify(chat_detail(chat)), 201

    @app.get("/api/chats/<chat_id>")
    @auth_required
    def get_chat(chat_id):
        chat, err = get_chat_or_404(chat_id)
        return err or jsonify(chat_detail(chat))

    @app.patch("/api/chats/<chat_id>")
    @auth_required
    def rename_chat(chat_id):
        chat, err = get_chat_or_404(chat_id)
        if err:
            return err
        title = str((request.get_json(silent=True) or {}).get("title", "")).strip()[:120]
        if not title:
            return error("Title cannot be empty.", 400)
        db.chats.update_one({"_id": chat_id}, {"$set": {"title": title}})
        chat["title"] = title
        return jsonify(chat_summary(chat))

    @app.delete("/api/chats/<chat_id>")
    @auth_required
    def delete_chat(chat_id):
        chat, err = get_chat_or_404(chat_id)
        if err:
            return err
        for d in chat.get("documents", []):
            try:
                fs.delete(d["file_id"])
            except Exception:  # already gone
                pass
        db.chunks.delete_many({"chat_id": chat_id})
        db.chats.delete_one({"_id": chat_id})
        return "", 204

    # --------------------------------------------------------------- documents
    @app.post("/api/chats/<chat_id>/documents")
    @auth_required
    def upload_document(chat_id):
        chat, err = get_chat_or_404(chat_id)
        if err:
            return err
        file = request.files.get("file")
        if not file or not file.filename:
            return error("Choose a PDF file to upload.", 400)
        name = secure_filename(file.filename) or "document.pdf"
        data = file.read()
        if not data.startswith(b"%PDF"):
            return error("Only PDF files are supported.", 400)
        try:
            text, pages = retrieval.extract_pdf_text(data)
        except ValueError as exc:
            return error(str(exc), 400)
        chunks = retrieval.chunk_text(text, config.CHUNK_SIZE, config.CHUNK_OVERLAP)
        if not chunks:
            return error("No text found in this PDF (scanned images are not supported).", 400)

        doc_id = str(uuid.uuid4())
        file_id = fs.put(data, filename=name, content_type="application/pdf", chat_id=chat_id, doc_id=doc_id)
        db.chunks.insert_many(
            [{"chat_id": chat_id, "doc_id": doc_id, "doc_name": name, "idx": i, "text": c} for i, c in enumerate(chunks)]
        )
        doc = {
            "id": doc_id,
            "file_id": file_id,
            "name": name,
            "pages": pages,
            "chunks": len(chunks),
            "size": len(data),
            "uploaded_at": utcnow(),
        }
        update = {"$push": {"documents": doc}, "$set": {"updated_at": utcnow()}}
        if not chat.get("messages") and chat.get("title") in (None, "", "New chat"):
            update["$set"]["title"] = name[:120]
        db.chats.update_one({"_id": chat_id}, update)
        return jsonify(doc_json(doc)), 201

    @app.delete("/api/chats/<chat_id>/documents/<doc_id>")
    @auth_required
    def delete_document(chat_id, doc_id):
        chat, err = get_chat_or_404(chat_id)
        if err:
            return err
        doc = next((d for d in chat.get("documents", []) if d["id"] == doc_id), None)
        if not doc:
            return error("Document not found.", 404)
        try:
            fs.delete(doc["file_id"])
        except Exception:
            pass
        db.chunks.delete_many({"chat_id": chat_id, "doc_id": doc_id})
        db.chats.update_one({"_id": chat_id}, {"$pull": {"documents": {"id": doc_id}}})
        return "", 204

    # ---------------------------------------------------------------- messages
    def prepare_message(chat_id):
        """Validate the request and build the LLM prompt.

        Returns (ctx, None) or (None, error_response)."""
        chat, err = get_chat_or_404(chat_id)
        if err:
            return None, err
        content = str((request.get_json(silent=True) or {}).get("content", "")).strip()
        if not content:
            return None, error("Message cannot be empty.", 400)
        if len(content) > 8000:
            return None, error("Message too long (max 8000 characters).", 400)

        messages = [{"role": "system", "content": SYSTEM_PROMPT}]
        sources = []
        if chat.get("documents"):
            docs = chat["documents"]
            chunks = list(
                db.chunks.find({"chat_id": chat_id}, {"_id": 0, "doc_id": 1, "doc_name": 1, "idx": 1, "text": 1})
            )
            top = retrieval.select_context(
                content, chunks, [d["id"] for d in docs], config.TOP_K, config.MAX_CONTEXT_CHARS
            )
            total = {d["id"]: d.get("chunks") or 0 for d in docs}
            excerpts = []
            for n, c in enumerate(top, 1):
                excerpts.append(f"[{n}] {c['doc_name']} (part {c['idx'] + 1} of {total.get(c['doc_id']) or '?'})\n{c['text']}")
                sources.append({"n": n, "document": c["doc_name"], "chunk": c["idx"]})
            listing = "\n".join(
                f"{i}. {d['name']} ({d.get('pages') or '?'} pages)" for i, d in enumerate(docs, 1)
            )
            messages.append(
                {
                    "role": "system",
                    "content": f"{DOCUMENT_PROMPT}\n\nDocuments in this chat ({len(docs)}):\n{listing}\n\n"
                    "Excerpts (every document above has at least one):\n\n" + "\n\n".join(excerpts),
                }
            )
        for m in chat.get("messages", [])[-config.HISTORY_TURNS * 2 :]:
            messages.append({"role": m["role"], "content": m["content"]})
        messages.append({"role": "user", "content": content})
        return {"chat": chat, "content": content, "messages": messages, "sources": sources}, None

    def save_exchange(ctx, answer, provider, model, stopped=False):
        """Store the question and answer; returns (user_msg, bot_msg, title)."""
        chat = ctx["chat"]
        now = utcnow()
        user_msg = {"id": str(uuid.uuid4()), "role": "user", "content": ctx["content"], "created_at": now}
        bot_msg = {
            "id": str(uuid.uuid4()),
            "role": "assistant",
            "content": answer,
            "provider": provider,
            "model": model,
            "sources": ctx["sources"],
            "created_at": now,
        }
        if stopped:
            bot_msg["stopped"] = True
        update = {"$push": {"messages": {"$each": [user_msg, bot_msg]}}, "$set": {"updated_at": now}}
        title = chat.get("title")
        if not chat.get("messages") and title in (None, "", "New chat"):
            title = ctx["content"][:60] + ("…" if len(ctx["content"]) > 60 else "")
            update["$set"]["title"] = title
        db.chats.update_one({"_id": chat["_id"]}, update)
        return user_msg, bot_msg, title or "New chat"

    @app.post("/api/chats/<chat_id>/messages")
    @auth_required
    def send_message(chat_id):
        """Non-streaming: waits for the whole answer."""
        ctx, err = prepare_message(chat_id)
        if err:
            return err
        try:
            answer, provider, model = llm.complete(ctx["messages"])
        except llm.LLMError as exc:
            log.error("all LLM providers failed: %s", exc)
            return error(f"The AI service is unavailable right now. ({exc})", 502)
        user_msg, bot_msg, title = save_exchange(ctx, answer, provider, model)
        return jsonify({"messages": [message_json(user_msg), message_json(bot_msg)], "title": title})

    @app.post("/api/chats/<chat_id>/messages/stream")
    @auth_required
    def stream_message(chat_id):
        """Streaming (Server-Sent Events). Events, each `data: {json}`:

        {"type": "provider", "provider", "model"}  a provider started answering
        {"type": "delta", "text"}                  next piece of the answer
        {"type": "reset", "message"}               provider failed mid-answer: clear text, next one follows
        {"type": "done", "messages": [user, assistant], "title"}
        {"type": "error", "error"}

        If the client disconnects (Stop button), the partial answer is saved.
        """
        ctx, err = prepare_message(chat_id)
        if err:
            return err

        def sse(payload):
            return f"data: {json.dumps(payload)}\n\n"

        def generate():
            state = {"provider": None, "model": None, "parts": [], "finished": False}
            try:
                yield ": stream open\n\n"  # flush headers right away
                for event in llm.stream(ctx["messages"]):
                    kind = event[0]
                    if kind == "provider":
                        state.update(provider=event[1], model=event[2], parts=[])
                        yield sse({"type": "provider", "provider": event[1], "model": event[2]})
                    elif kind == "delta":
                        state["parts"].append(event[1])
                        yield sse({"type": "delta", "text": event[1]})
                    elif kind == "reset":
                        state.update(provider=None, model=None, parts=[])
                        yield sse({"type": "reset", "message": event[1]})
                    elif kind == "done":
                        _, provider, model, text = event
                        state["finished"] = True
                        user_msg, bot_msg, title = save_exchange(ctx, text, provider, model)
                        yield sse(
                            {"type": "done", "messages": [message_json(user_msg), message_json(bot_msg)], "title": title}
                        )
            except llm.LLMError as exc:
                log.error("all LLM providers failed: %s", exc)
                state["finished"] = True
                yield sse({"type": "error", "error": f"The AI service is unavailable right now. ({exc})"})
            finally:
                # Client went away mid-answer (Stop, closed tab): keep what we have.
                partial = "".join(state["parts"]).strip()
                if not state["finished"] and partial:
                    try:
                        save_exchange(ctx, partial, state["provider"], state["model"], stopped=True)
                    except PyMongoError:
                        log.exception("could not save partial answer")

        return Response(
            stream_with_context(generate()),
            mimetype="text/event-stream",
            headers={
                # no-transform stops proxies/dev-server compression from buffering
                "Cache-Control": "no-cache, no-transform",
                "X-Accel-Buffering": "no",
            },
        )

    @app.route("/api/<path:_unused>", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
    def api_not_found(_unused):
        return error("Not found.", 404)

    # --------------------------------------------------- built React frontend
    build_dir = config.FRONTEND_BUILD_DIR

    @app.get("/", defaults={"path": ""})
    @app.get("/<path:path>")
    def spa(path):
        if not (build_dir / "index.html").exists():
            return jsonify({"message": "Chatify API is running. Frontend build not found; use `npm start` in frontend/."})
        target = build_dir / path
        if path and target.is_file():
            return send_from_directory(build_dir, path)
        return send_from_directory(build_dir, "index.html")

    return app


app = create_app()

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("FLASK_RUN_PORT", 5001)), debug=os.environ.get("FLASK_DEBUG") == "1")
