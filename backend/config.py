"""All settings come from environment variables (or a .env file).

Lookup order: real environment, then <repo>/.env, then backend/.env.
"""
import os
import secrets
import logging
from pathlib import Path

from dotenv import load_dotenv

BACKEND_DIR = Path(__file__).resolve().parent
REPO_DIR = BACKEND_DIR.parent

# load_dotenv never overrides variables that are already set.
load_dotenv(REPO_DIR / ".env")
load_dotenv(BACKEND_DIR / ".env")

log = logging.getLogger("chatify.config")


def _str(name, default=""):
    value = os.environ.get(name)
    return value.strip() if value and value.strip() else default


def _int(name, default):
    try:
        return int(_str(name, str(default)))
    except ValueError:
        return default


def _list(name, default):
    return [x.strip().lower() for x in _str(name, default).split(",") if x.strip()]


# --- Core -------------------------------------------------------------------
SECRET_KEY = _str("SECRET_KEY")
if not SECRET_KEY:
    SECRET_KEY = secrets.token_hex(32)
    log.warning("SECRET_KEY is not set: using a random key, so logins reset on every restart.")

JWT_EXPIRES_HOURS = _int("JWT_EXPIRES_HOURS", 24)
CORS_ORIGINS = _str("CORS_ORIGINS", "http://localhost:3000,http://127.0.0.1:3000")
SIGNUP_ENABLED = _str("SIGNUP_ENABLED", "true").lower() in ("1", "true", "yes")

# --- Database ---------------------------------------------------------------
MONGO_URI = _str("MONGO_URI", "mongodb://127.0.0.1:27017")
MONGO_DB = _str("MONGO_DB", "chatify")

# --- Uploads & retrieval ----------------------------------------------------
MAX_UPLOAD_MB = _int("MAX_UPLOAD_MB", 20)
CHUNK_SIZE = _int("CHUNK_SIZE", 1200)
CHUNK_OVERLAP = _int("CHUNK_OVERLAP", 200)
TOP_K = _int("TOP_K", 5)
# Upper bound on excerpt text sent per question (characters).
MAX_CONTEXT_CHARS = _int("MAX_CONTEXT_CHARS", 16000)
HISTORY_TURNS = _int("HISTORY_TURNS", 6)

# --- LLM providers (tried in LLM_PROVIDERS order) ---------------------------
LLM_PROVIDERS = _list("LLM_PROVIDERS", "openrouter,groq,gemini")
LLM_TIMEOUT = _int("LLM_TIMEOUT", 90)
LLM_MAX_TOKENS = _int("LLM_MAX_TOKENS", 1500)

OPENROUTER_API_KEY = _str("OPENROUTER_API_KEY")
OPENROUTER_MODEL = _str("OPENROUTER_MODEL", "openrouter/free")
OPENROUTER_BASE_URL = _str("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1")
# Free routed models are often "thinking" models that can spend the whole token
# budget on hidden reasoning and return no answer. off | low | medium | high
OPENROUTER_REASONING = _str("OPENROUTER_REASONING", "off").lower()

GROQ_API_KEY = _str("GROQ_API_KEY")
GROQ_MODEL = _str("GROQ_MODEL", "openai/gpt-oss-120b")
GROQ_BASE_URL = _str("GROQ_BASE_URL", "https://api.groq.com/openai/v1")

GEMINI_API_KEY = _str("GEMINI_API_KEY")
GEMINI_MODEL = _str("GEMINI_MODEL", "gemini-2.5-flash")
# Gemini 2.5 "thinking" tokens count against the output limit. 0 = no thinking
# (fast; flash/flash-lite only), -1 = model decides, empty = don't send.
GEMINI_THINKING_BUDGET = _str("GEMINI_THINKING_BUDGET", "0")
GEMINI_BASE_URL = _str("GEMINI_BASE_URL", "https://generativelanguage.googleapis.com/v1beta")

# --- Static frontend (production: Flask serves the built React app) ---------
FRONTEND_BUILD_DIR = Path(_str("FRONTEND_BUILD_DIR", str(REPO_DIR / "frontend" / "build")))
