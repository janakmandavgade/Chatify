"""LLM access with streaming: OpenRouter, then Groq, then Gemini (order set by LLM_PROVIDERS).

All are called over plain HTTPS with `requests`, so no vendor SDK is needed.

Each provider is a generator yielding ("model", name) and ("text", chunk) items.
`stream()` runs the fallback chain on top of them:
  * a provider that fails before its first token is skipped silently;
  * a provider that fails mid-answer emits a "reset" event, and the next
    provider starts the answer again from scratch.
"""
import json
import logging

import requests

import config

log = logging.getLogger("chatify.llm")


class LLMError(Exception):
    pass


def _timeout():
    # (connect, read). The read timeout applies between received chunks,
    # so a long answer is fine as long as tokens keep arriving.
    return (10, config.LLM_TIMEOUT)


def _sse_data(resp):
    """Yield the decoded JSON payload of each `data:` line of an SSE response."""
    resp.encoding = "utf-8"
    # chunk_size=None: hand over bytes as they arrive (the default 512 would batch tokens).
    for line in resp.iter_lines(chunk_size=None, decode_unicode=True):
        if not line or line.startswith(":"):  # blank separator or comment (keep-alive)
            continue
        if not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if data == "[DONE]":
            yield {"__done__": True}
            return
        try:
            yield json.loads(data)
        except ValueError:
            continue


def _check(resp):
    if resp.status_code != 200:
        raise LLMError(f"HTTP {resp.status_code}: {resp.text[:300]}")


def _stream_openai_compatible(name, base_url, api_key, model, messages, extra_headers=None, extra_body=None):
    """OpenRouter and Groq both speak the OpenAI chat-completions format."""
    if not api_key:
        raise LLMError(f"{name.upper()}_API_KEY not set")
    with requests.post(
        f"{base_url}/chat/completions",
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json", **(extra_headers or {})},
        json={
            "model": model,
            "messages": messages,
            "max_tokens": config.LLM_MAX_TOKENS,
            "stream": True,
            **(extra_body or {}),
        },
        timeout=_timeout(),
        stream=True,
    ) as resp:
        _check(resp)
        sent_model, finished = False, False
        for event in _sse_data(resp):
            if event.get("__done__"):
                finished = True
                break
            if event.get("error"):
                raise LLMError(str(event["error"])[:300])
            if not sent_model and event.get("model"):
                # openrouter/free routes to a concrete model; report which one answered.
                sent_model = True
                yield "model", event["model"]
            for choice in event.get("choices") or []:
                text = (choice.get("delta") or {}).get("content")
                if text:
                    yield "text", text
                reason = choice.get("finish_reason")
                if reason == "error":
                    raise LLMError("provider reported an error mid-stream")
                if reason:
                    finished = True
        if not finished:
            raise LLMError("stream ended before the answer was complete")


def _openrouter(messages):
    effort = config.OPENROUTER_REASONING
    reasoning = {"enabled": False} if effort in ("off", "false", "none", "0") else {"effort": effort}
    return _stream_openai_compatible(
        "openrouter", config.OPENROUTER_BASE_URL, config.OPENROUTER_API_KEY, config.OPENROUTER_MODEL,
        messages, {"X-Title": "Chatify"}, {"reasoning": reasoning},
    )


def _groq(messages):
    return _stream_openai_compatible("groq", config.GROQ_BASE_URL, config.GROQ_API_KEY, config.GROQ_MODEL, messages)


def _gemini(messages):
    if not config.GEMINI_API_KEY:
        raise LLMError("GEMINI_API_KEY not set")
    system = "\n\n".join(m["content"] for m in messages if m["role"] == "system")
    contents = [
        {"role": "model" if m["role"] == "assistant" else "user", "parts": [{"text": m["content"]}]}
        for m in messages
        if m["role"] != "system"
    ]
    generation = {"maxOutputTokens": config.LLM_MAX_TOKENS}
    if config.GEMINI_THINKING_BUDGET not in ("", "default"):
        try:
            generation["thinkingConfig"] = {"thinkingBudget": int(config.GEMINI_THINKING_BUDGET)}
        except ValueError:
            pass
    body = {"contents": contents, "generationConfig": generation}
    if system:
        body["systemInstruction"] = {"parts": [{"text": system}]}
    with requests.post(
        f"{config.GEMINI_BASE_URL}/models/{config.GEMINI_MODEL}:streamGenerateContent?alt=sse",
        headers={"x-goog-api-key": config.GEMINI_API_KEY, "Content-Type": "application/json"},
        json=body,
        timeout=_timeout(),
        stream=True,
    ) as resp:
        _check(resp)
        yield "model", config.GEMINI_MODEL
        finished = False
        for event in _sse_data(resp):
            if event.get("error"):
                raise LLMError(str(event["error"])[:300])
            for cand in event.get("candidates") or []:
                if cand.get("finishReason"):
                    finished = True
                for part in (cand.get("content") or {}).get("parts") or []:
                    if part.get("text") and not part.get("thought"):
                        yield "text", part["text"]
        if not finished:
            raise LLMError("stream ended before the answer was complete")


PROVIDERS = {"openrouter": _openrouter, "groq": _groq, "gemini": _gemini}
DEFAULT_MODELS = {
    "openrouter": lambda: config.OPENROUTER_MODEL,
    "groq": lambda: config.GROQ_MODEL,
    "gemini": lambda: config.GEMINI_MODEL,
}


def configured_providers():
    keys = {"openrouter": config.OPENROUTER_API_KEY, "groq": config.GROQ_API_KEY, "gemini": config.GEMINI_API_KEY}
    return [p for p in config.LLM_PROVIDERS if p in PROVIDERS and keys.get(p)]


def stream(messages):
    """Run the fallback chain, yielding events (tuples):

    ("provider", name, model)   first token of this provider follows
    ("delta", text)             a piece of the answer
    ("reset", message)          provider failed mid-answer; discard the text so far
    ("done", name, model, text) the complete answer

    Raises LLMError when every provider fails.
    """
    errors = []
    for name in config.LLM_PROVIDERS:
        fn = PROVIDERS.get(name)
        if fn is None:
            errors.append(f"{name}: unknown provider")
            continue
        default = DEFAULT_MODELS.get(name, lambda: name)()
        model, parts, started = None, [], False
        try:
            for kind, value in fn(messages):
                if kind == "model":
                    model = value
                    continue
                if not started:
                    started = True
                    yield ("provider", name, model or default)
                parts.append(value)
                yield ("delta", value)
            text = "".join(parts).strip()
            if not text:
                raise LLMError("empty response")
            yield ("done", name, model or default, text)
            return
        except (LLMError, requests.RequestException, ValueError) as exc:
            log.warning("provider %s failed%s: %s", name, " mid-stream" if started else "", exc)
            errors.append(f"{name}: {exc}")
            if started:
                yield ("reset", f"{name} stopped responding; retrying with the next provider")
    raise LLMError("; ".join(errors) or "no LLM providers configured")


def complete(messages):
    """Non-streaming helper: return (text, provider, model)."""
    for event in stream(messages):
        if event[0] == "done":
            _, name, model, text = event
            return text, name, model
    raise LLMError("no answer")  # pragma: no cover - stream() raises first
