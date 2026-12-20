# Chatify

Chat with an AI assistant and ask questions about your PDFs. Your chat history is on the left and the chat is on the right. The layout works on desktop, tablet and phone.

**Live:** https://chatify.janakmandavgade.dedyn.io (Oracle Cloud Always Free Ampere VM, arm64, behind a shared Caddy with automatic HTTPS).

- **Chats.** Create, rename and delete chats. Each chat gets a title from its first message or PDF.
- **PDF Q&A.** Attach one or more PDFs to a chat with the paperclip button (several at once) or by dropping them on the chat. They upload one after another. Questions are answered from the most relevant passages, and each answer shows how many sources it used.
- **General chat.** A chat with no PDF works as a normal assistant. The last few turns are sent as context.
- **Streaming answers.** Text appears token by token as the model writes it, with a Stop button. A stopped answer keeps (and saves) what was written so far.
- **LLM fallback chain.** OpenRouter (`openrouter/free`) is tried first, then Groq, then Gemini, all streamed. If a provider fails before answering (rate limit, outage, empty reply), the next one takes over without a visible gap. If it fails mid-answer, the partial text is cleared, a short note says so, and the next provider answers from the start. No OpenAI key is used.
- **Self-hosted.** One app container (Flask API + built React app) and a local MongoDB container. PDFs are stored in MongoDB (GridFS), so no Firebase or cloud storage is needed.

## Contents

1. [Architecture](#architecture)
   - [Performance](#performance)
   - [How it was built](#how-it-was-built)
2. [Quick start with Docker](#quick-start-with-docker)
3. [Local development](#local-development)
4. [Configuration](#configuration)
5. [Deploy to a VM (Oracle Cloud or any Linux box)](#deploy-to-a-vm)
6. [Tests](#tests)
7. [API reference](#api-reference)
8. [Troubleshooting](#troubleshooting)
9. [Repository layout](#repository-layout)

---

## Architecture

```
Browser ──HTTPS──> Caddy (optional "tls" profile, automatic Let's Encrypt)
                     │
                     └──> chatify: gunicorn + Flask  (port 5001)
                            ├─ /           built React app (frontend/build)
                            ├─ /api/*      JSON API, JWT auth
                            │                └─ LLM: OpenRouter → Groq → Gemini (HTTPS, streamed)
                            └──> mongo:7   users, chats, PDF text chunks, PDF files (GridFS)
                                            internal network only, no published port
```

**How a PDF question is answered:**
1. On upload, the PDF's text is extracted (`pypdf`), split into ~1200-character overlapping chunks, and stored in MongoDB.
2. On each question, the chat's chunks are ranked with BM25 (keyword relevance, pure Python) and sent to the LLM as numbered excerpts, grouped by document:
   - **Every attached document gets at least one excerpt**, so with several PDFs none is left out.
   - **Specific questions** ("what is the salary?"): each document's best match, then the best remaining matches overall, up to `TOP_K`.
   - **Broad questions** ("summarize all docs", "compare them", "what are these files about"): the opening sections of each document, taken evenly, up to `2 × TOP_K`.
   - Total excerpt text is capped at `MAX_CONTEXT_CHARS`.
3. The LLM answers and cites excerpts like `[1]`. The answer streams to the browser as Server-Sent Events.

### Streaming and fallback

```
browser ──POST /api/chats/<id>/messages/stream──> Flask ──stream=true──> OpenRouter
        <── data: {"type":"provider",...}  ◄── first token
        <── data: {"type":"delta","text":"…"} (many)
             OpenRouter drops mid-answer?
        <── data: {"type":"reset",...}     browser clears the partial text
                                                 └──stream──> Groq (then Gemini)
        <── data: {"type":"provider",...} / {"type":"delta",...}
        <── data: {"type":"done","messages":[…]}   saved to MongoDB
```

- A provider that fails **before** its first token is skipped silently. One that fails **after** sending text triggers `reset`.
- A stream that ends without its end marker (`[DONE]`, `finish_reason` or Gemini's `finishReason`) counts as a failure, so a truncated answer is never saved as complete.
- `LLM_TIMEOUT` is the longest wait **between** chunks, so long answers are fine.
- **Stop** closes the connection. The server notices, stops the provider stream and saves the partial answer, marked "stopped".
- Free "thinking" models can spend the whole token budget on hidden reasoning and return nothing. Reasoning is therefore off for OpenRouter (`OPENROUTER_REASONING=off`), and thinking is off for Gemini Flash (`GEMINI_THINKING_BUDGET=0`).

BM25 needs no embeddings API and no ML model download, so the app stays small (about 100 MB RAM) and runs on a free VM. Scanned (image-only) PDFs have no text and are rejected.

**Data model (database `chatify`):**
- `users`: `_id`, `email` (unique), `password` (hash), `created_at`
- `chats`: `_id`, `user_id`, `title`, `documents[]`, `messages[]` (`role`, `content`, `provider`, `model`, `sources`), timestamps
- `chunks`: `chat_id`, `doc_id`, `doc_name`, `idx`, `text`
- `files.files` / `files.chunks`: the original PDFs (GridFS)

### Performance

Measured on 20 Dec 2026.

**Each provider, called from the VM.** 5 streamed calls each, ~100-word answer, 15 of 15 succeeded.

| Provider (model) | First token, median (range) | Full answer, median |
|---|---|---|
| OpenRouter (`openrouter/free`, reasoning off) | 0.31 s (0.25–0.35) | 1.98 s |
| Groq (`openai/gpt-oss-120b`) | 1.20 s (0.75–1.59) | 1.34 s |
| Gemini (`gemini-2.5-flash`, thinking off) | 2.52 s (0.37–4.47) | 3.08 s |

**Live site, over public HTTPS from a dev machine.** 5 questions in a chat with a PDF:
- First token: median 0.89 s (0.81–0.98).
- Full answer: median 1.24 s, all answered by OpenRouter.
- Health check and chat list: 0.42 s median. Small PDF upload: 0.44 s. Each was a new TLS connection.

**Streaming really streams.** Tokens arrived at 9 to 56 separate times per answer from provider to backend, and at 43 separate times through the React dev proxy.

**Footprint on the VM at idle:**
- App: about 98 MB RAM. MongoDB: about 77 MB, briefly ~220 MB during its periodic flush.
- Under 1% CPU.
- Image: 244 MB (arm64).

`openrouter/free` routes each request to whichever free model is available, so speed and quality vary. With reasoning left on, it often picked thinking models that used the whole token budget and returned nothing after ~15 s. That is why `OPENROUTER_REASONING=off` is the default.

No load test has been run. With the default gunicorn settings (2 workers × 4 threads), 8 answers can stream at the same time.

### How it was built

The project began as a React (Create React App) frontend and a Flask API in two separate repos. It answered questions about one uploaded PDF with:
- LangChain 0.0.349 and OpenAI embeddings,
- a FAISS index rebuilt on every question,
- PDFs in Firebase Storage and data in MongoDB Atlas.

**Faults found and fixed:**
1. `MONGO_URI` pointed at an Atlas cluster that no longer exists, so the API could not start.
2. `torch==2.1` has no Python 3.12 wheel, and the app crashed at import without a Firebase key.
3. Most routes skipped the JWT check. Chats were looked up by a client-sent `userID` header that anyone could forge. `GET /clear` deleted every user and chat with no auth.
4. Atlas credentials were hard-coded, and a Firebase private key was in the project folder.
5. The frontend's `useLocalStorage` hook never stored anything.
6. The New chat button was commented out, and the history showed raw IDs.
7. The API URL was hard-coded in 7 places. A failed question spun forever. There was no mobile layout.

**What replaced it:**
- JWT on every route, with per-user queries.
- MongoDB with GridFS, so Firebase is gone.
- pypdf and BM25 replace OpenAI embeddings, LangChain, FAISS and torch: 148 pinned packages down to 8.
- A streaming OpenRouter → Groq → Gemini chain.
- A rewritten React frontend.
- Docker Compose and Caddy deployment.

**Later fixes:**
- Multi-PDF chats: "Summarize all docs" used to send excerpts from the first PDF only. Every PDF now gets at least one excerpt.
- Two quick uploads into a new chat used to create two chats.
- Answers used to arrive in clumps because of 512-byte reads.
- Truncated provider streams are now detected instead of being saved as complete answers.

---

## Quick start with Docker

Needs Docker with the compose plugin.

```bash
cp .env.example .env
sed -i "s|^SECRET_KEY=.*|SECRET_KEY=$(openssl rand -hex 32)|" .env
# Add at least one LLM key to .env: OPENROUTER_API_KEY, GROQ_API_KEY or GEMINI_API_KEY
docker compose up -d --build
```

Open http://127.0.0.1:5001, sign up, and start chatting.

Get free API keys here:
- OpenRouter: https://openrouter.ai/keys
- Groq: https://console.groq.com/keys
- Gemini: https://aistudio.google.com/apikey

`http://127.0.0.1:5001/api/health` lists which providers have a key (`llm_providers`).

Useful commands:

```bash
docker compose ps                 # both services should be "healthy"
docker compose logs -f chatify        # shows which provider answered or failed
docker compose down               # stop (data stays in the mongodata volume)
docker compose down -v            # stop AND delete all data
```

---

## Local development

Mongo runs in a container. The backend and frontend run on your machine with hot reload.

```bash
# 1. MongoDB on 127.0.0.1:27017
docker compose -f docker-compose.dev.yml up -d

# 2. Backend on :5001 (reads ../.env)
cd backend
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
python app.py

# 3. Frontend on :3000 (another terminal). /api is proxied to :5001.
cd frontend
npm install
npm start
```

Open http://localhost:3000.

> Do not run `docker compose up` (the full stack) and `python app.py` at the same time: both use port 5001. Set `APP_PORT` in `.env` to publish the Docker app on another port.

---

## Configuration

All settings are environment variables in the root `.env` file, which both Docker Compose and `backend/config.py` read. `.env.example` lists every setting. Real environment variables override `.env`.

### How to change a setting

1. Edit `.env`.
2. Apply it:
   - **Docker:** run `docker compose up -d`. Compose recreates the app container with the new values; no rebuild is needed.
   - **Local dev:** restart `python app.py`.
3. Check the result with `curl http://127.0.0.1:5001/api/health`.

Only changes to code or `frontend/` need `docker compose up -d --build`.

### Common changes

| I want to… | Set in `.env` |
|---|---|
| Add or change an API key | `OPENROUTER_API_KEY=…`, `GROQ_API_KEY=…`, `GEMINI_API_KEY=…` |
| Change the provider order | `LLM_PROVIDERS=groq,openrouter,gemini` |
| Use only one provider | `LLM_PROVIDERS=gemini` |
| Let OpenRouter models "think" (slower, may return nothing on free models) | `OPENROUTER_REASONING=low` (or `medium`, `high`) |
| Use `gemini-2.5-pro` | `GEMINI_MODEL=gemini-2.5-pro` and `GEMINI_THINKING_BUDGET=-1` (Pro cannot turn thinking off) |
| Use a specific OpenRouter model | `OPENROUTER_MODEL=<model-id>:free` (copy any ID from openrouter.ai/models) |
| Use another Groq model | `GROQ_MODEL=qwen/qwen3.8-27b` (see console.groq.com/docs/models) |
| Use another Gemini model | `GEMINI_MODEL=gemini-2.5-flash-lite` |
| Allow bigger PDFs | `MAX_UPLOAD_MB=50`. Behind Caddy, also raise `max_size` in `deploy/caddy/Caddyfile`. |
| Send more document context | `TOP_K=8` and/or `MAX_CONTEXT_CHARS=24000`. `CHUNK_SIZE=1500` changes chunk size for new uploads only. |
| Stay signed in longer | `JWT_EXPIRES_HOURS=168` |
| Close sign-ups | `SIGNUP_ENABLED=false` |
| Sign everyone out | Set a new `SECRET_KEY` |
| Use another MongoDB (e.g. Atlas) | `MONGO_URI=mongodb+srv://…`. In Docker, also remove the `MONGO_URI` line under `chatify.environment` in `docker-compose.yml`, which forces the local container. |

### Reference

| Variable | Default | Meaning |
|---|---|---|
| `SECRET_KEY` | random per start | JWT signing key. **Set it**, or every restart signs users out. |
| `LLM_PROVIDERS` | `openrouter,groq,gemini` | Order to try providers. Providers without a key fail fast and are skipped. |
| `OPENROUTER_API_KEY` / `OPENROUTER_MODEL` | – / `openrouter/free` | OpenRouter. `openrouter/free` routes to an available free model. |
| `OPENROUTER_REASONING` | `off` | `off` disables hidden reasoning. `low`/`medium`/`high` enable it. |
| `GROQ_API_KEY` / `GROQ_MODEL` | – / `openai/gpt-oss-120b` | Groq (OpenAI-compatible API). |
| `GEMINI_API_KEY` / `GEMINI_MODEL` | – / `gemini-2.5-flash` | Google Gemini. |
| `GEMINI_THINKING_BUDGET` | `0` | Thinking tokens: `0` = off (Flash models), `-1` = model decides, empty = not sent |
| `OPENROUTER_BASE_URL`, `GROQ_BASE_URL`, `GEMINI_BASE_URL` | official endpoints | Override to use a proxy. |
| `LLM_TIMEOUT` | `90` | Longest wait in seconds for the next chunk before the provider counts as failed |
| `LLM_MAX_TOKENS` | `1500` | Maximum answer length |
| `MONGO_URI` / `MONGO_DB` | `mongodb://127.0.0.1:27017` / `chatify` | Database. Docker forces `mongodb://mongo:27017`. |
| `JWT_EXPIRES_HOURS` | `24` | Login lifetime |
| `SIGNUP_ENABLED` | `true` | Allow new accounts |
| `MAX_UPLOAD_MB` | `20` | Largest PDF |
| `CHUNK_SIZE` / `CHUNK_OVERLAP` | `1200` / `200` | Characters per chunk / overlap between chunks |
| `TOP_K` | `5` | Excerpts per question (broad questions: twice this). Never fewer than one per document. |
| `MAX_CONTEXT_CHARS` | `16000` | Cap on excerpt text per question. Each document still keeps one excerpt. |
| `HISTORY_TURNS` | `6` | Previous question/answer pairs sent as context |
| `CORS_ORIGINS` | `http://localhost:3000,…` | Only needed if the frontend is hosted on another origin |
| `APP_BIND` / `APP_PORT` | `127.0.0.1` / `5001` | Where Docker publishes the app on the host |
| `DOMAIN` | `localhost` | Caddy site address (`tls` profile) |
| `GUNICORN_WORKERS` / `GUNICORN_THREADS` / `GUNICORN_TIMEOUT` | `2` / `4` / `180` | Concurrency: each streaming answer holds one thread while it runs, so 2×4 = 8 answers can stream at once. Raise threads for more users. |
| `REACT_APP_API_URL` | empty | Build-time, frontend only: API origin if not the same host |

---

## Deploy to a VM

These steps assume an Oracle Cloud Always Free Ampere VM with Ubuntu 24.04, but any Linux machine with Docker works. All images are multi-arch (amd64 and arm64).

### 1. Prepare the VM

If the VM already runs the File Vault stack, Docker and the firewall are already set up: skip to step 2.

1. **Open ports in OCI.** Under **Networking → Virtual cloud network → Security list**, add ingress rules for TCP 80 and TCP 443 from `0.0.0.0/0`.
2. **Open the same ports in the VM's own firewall.** Oracle's Ubuntu images reject everything except SSH:
   ```bash
   sudo iptables -I INPUT 6 -m state --state NEW -p tcp --dport 80 -j ACCEPT
   sudo iptables -I INPUT 6 -m state --state NEW -p tcp --dport 443 -j ACCEPT
   sudo iptables -I INPUT 6 -m state --state NEW -p udp --dport 443 -j ACCEPT
   sudo netfilter-persistent save
   ```
3. **Install Docker Engine and the compose plugin:**
   ```bash
   sudo apt-get update && sudo apt-get install -y ca-certificates curl git
   sudo install -m 0755 -d /etc/apt/keyrings
   sudo curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
   echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] \
     https://download.docker.com/linux/ubuntu $(. /etc/os-release && echo $VERSION_CODENAME) stable" \
     | sudo tee /etc/apt/sources.list.d/docker.list
   sudo apt-get update
   sudo apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
   sudo usermod -aG docker $USER && newgrp docker
   ```

### 2. Get the code and create `.env`

```bash
git clone <your repo url> chatify && cd chatify
cp .env.example .env
sed -i "s|^SECRET_KEY=.*|SECRET_KEY=$(openssl rand -hex 32)|" .env
nano .env        # add OPENROUTER_API_KEY / GROQ_API_KEY / GEMINI_API_KEY
chmod 600 .env
```

### 3. Create a DNS record

Point a name at the VM's public IP. With a free [deSEC](https://desec.io) `dedyn.io` domain, add a record set of type `A` with subname `chatify` and the VM's IP as value. That gives `chatify.<yourname>.dedyn.io`.

Use a **reserved** public IP in OCI (VNIC → IPv4 addresses → edit → reserved) so the address never changes. Check the record before going on:

```bash
dig +short chatify.<yourname>.dedyn.io     # must print the VM's IP
```

### 4a. The VM already runs File Vault (shared Caddy)

This is how the live site runs.

File Vault's Caddy already owns ports 80 and 443, so Chatify joins its `filevault_edge` network under the name `chatify` instead of starting a second Caddy.

The compose service is deliberately named `chatify`, not `app`. Compose registers every service name as a DNS name on each network it joins. File Vault's Caddy proxies to `app:8000`, so any other service named `app` on the shared network would receive some of File Vault's traffic. Give every app on the shared network a unique service name.

```bash
# In the chatify folder: enable the overlay once, in .env
cat >> .env <<'EOF'
COMPOSE_FILE=docker-compose.yml:docker-compose.filevault.yml
EDGE_NETWORK=filevault_edge
EOF
docker compose up -d --build

# Add the site to File Vault's Caddy and reload it
cp deploy/caddy/chatify.caddy.sample ~/filevault/deploy/caddy/sites/chatify.caddy
sed -i 's/<yourname>/janakmandavgade/' ~/filevault/deploy/caddy/sites/chatify.caddy
cd ~/filevault && docker compose exec caddy caddy reload --config /etc/caddy/Caddyfile
docker compose logs -f caddy               # wait for "certificate obtained successfully"
```

Check the network name with `docker network ls`; set `EDGE_NETWORK` if it differs.

With `COMPOSE_FILE` in `.env`, plain `docker compose` commands include the overlay, so updates are just:

```bash
git pull && docker compose up -d --build
```

### 4b. Chatify alone on the VM (its own Caddy)

```bash
# .env:
#   DOMAIN=chatify.<yourname>.dedyn.io
#   APP_BIND=127.0.0.1
docker compose --profile tls up -d --build
docker compose logs -f caddy               # wait for "certificate obtained successfully"
```

Open `https://chatify.<yourname>.dedyn.io`. Update later with `git pull && docker compose --profile tls up -d --build`.

For a quick test without a domain, set `APP_BIND=0.0.0.0`, open TCP 5001 in the security list and iptables, run `docker compose up -d --build`, and open `http://<vm-ip>:5001`. Passwords then cross the internet unencrypted, so switch to HTTPS before real use.

### Backups

All data is in the `mongodata` volume:

```bash
docker compose exec -T mongo mongodump --archive --gzip > chatify-$(date +%F).archive.gz
# restore:
docker compose exec -T mongo mongorestore --archive --gzip --drop < chatify-YYYY-MM-DD.archive.gz
```

---

## Tests

**Backend (pytest, 19 tests).** Covers auth, per-user isolation, chat CRUD, PDF upload and retrieval, and auto titles. Streaming tests cover the SSE endpoint, fallback before the first token, `reset` on a mid-stream failure, truncated streams, every provider failing, validation, and a client disconnect that saves the partial answer. Each provider's real streaming request format is tested with HTTP mocked. Multi-document tests check that every attached PDF reaches the prompt. LLM calls are mocked, so no keys are needed. The tests need MongoDB on `MONGO_URI` and use a throwaway database.

```bash
docker compose -f docker-compose.dev.yml up -d
cd backend && .venv/bin/pytest -q
```

**Frontend.** `CI=true npm run build` in `frontend/` fails on any lint warning.

**Browser end-to-end (manual, Playwright with Chrome).** Run locally and against the live site. It covers:
- sign-up and a general chat;
- picking 2 PDFs and a .txt at once (one chat is created, the .txt is skipped);
- "Summarize all docs" covering both PDFs, citing both;
- Stop saving the partial answer;
- a 390 px phone width with no horizontal scroll;
- logout.

Forced failures were also tested:
- a stub OpenRouter that drops after 5 tokens, with real Groq behind it (a reset, then Groq's answer);
- bad keys moving OpenRouter to Groq to Gemini.

---

## API reference

All endpoints are under `/api`. Send `Authorization: Bearer <token>` everywhere except signup, login and health. Errors are JSON: `{"error": "message"}`.

| Method | Path | Body / notes |
|---|---|---|
| GET | `/health` | Mongo status, configured providers, models |
| POST | `/auth/signup` | `{email, password}` → 201 `{token, user}` |
| POST | `/auth/login` | `{email, password}` → `{token, user}` |
| GET | `/auth/me` | Current user |
| GET | `/chats` | History, newest first |
| POST | `/chats` | New chat |
| GET | `/chats/<id>` | Chat with `documents` and `messages` |
| PATCH | `/chats/<id>` | `{title}` |
| DELETE | `/chats/<id>` | Deletes the chat, its PDFs and chunks |
| POST | `/chats/<id>/documents` | multipart field `file` (PDF) → 201 document |
| DELETE | `/chats/<id>/documents/<doc_id>` | Remove a PDF |
| POST | `/chats/<id>/messages/stream` | `{content}` → `text/event-stream`. Each event is `data: {json}` with `type`: `provider` (`provider`, `model`), `delta` (`text`), `reset` (`message`), `done` (`messages: [user, assistant]`, `title`), or `error` (`error`). Used by the web app. |
| POST | `/chats/<id>/messages` | Same, without streaming: `{content}` → `{messages: [user, assistant], title}`. Returns 502 if every provider fails; the question is then not saved. |

---

## Troubleshooting

- **"The AI service is unavailable right now (…)".** Every provider failed. The message lists each reason, and `docker compose logs chatify` has the details.
  - `… not set`: add that key to `.env`, then run `docker compose up -d`.
  - `HTTP 401` or `HTTP 400 API key not valid`: the key is wrong.
  - `HTTP 429`: rate limited. Free tiers have per-minute and per-day limits, and the next provider in `LLM_PROVIDERS` is used automatically.
- **"Database unavailable. Is MongoDB running?"** Run `docker compose ps`. For local dev, start `docker compose -f docker-compose.dev.yml up -d`.
- **Signed out after every restart.** `SECRET_KEY` is not set in `.env`.
- **Answers appear all at once instead of streaming.** Something between the browser and the app is buffering. Caddy is set up with `flush_interval -1`. For nginx, add `proxy_buffering off;`. The app already sends `X-Accel-Buffering: no` and `Cache-Control: no-transform`.
- **OpenRouter often fails with "empty response".** The free router picked a thinking model that used the whole token budget on reasoning. Keep `OPENROUTER_REASONING=off`, or raise `LLM_MAX_TOKENS`.
- **The answer ignores one of several PDFs.** Each document always gets at least one excerpt, but a long PDF may need more. Ask about it by name, or raise `TOP_K` / `MAX_CONTEXT_CHARS`.
- **"No text found in this PDF".** The PDF is a scanned image. Run OCR on it first.
- **Upload fails with "File too large".** Raise `MAX_UPLOAD_MB`, and `max_size` in the Caddyfile if you use Caddy.
- **Port 5001 already in use.** Another copy is running (`python app.py` or the Docker app). Stop it, or change `APP_PORT`.
- **Site doesn't load on the VM.** Check the OCI security list and iptables (deploy step 1), then `docker compose ps` and `docker compose logs caddy`.

---

## Repository layout

```
backend/
  app.py              Flask app: auth, chats, uploads, messages, serves the React build
  config.py           every setting, read from the environment / .env
  llm.py              streaming OpenRouter → Groq → Gemini fallback chain (plain HTTPS)
  retrieval.py        PDF text extraction, chunking, BM25 ranking
  gunicorn.conf.py    production server settings
  tests/test_api.py   pytest suite
frontend/
  src/api.js          fetch wrapper + token storage
  src/auth.js         auth context
  src/pages/          AuthPage, ChatPage (layout), Sidebar (history), ChatPane (chat), Icons
  src/styles.css      all styles, including the responsive layout
deploy/caddy/         Caddyfile (tls profile) and a site sample for a shared File Vault Caddy
Dockerfile            multi-stage: builds React, then the Python image
docker-compose.yml            app + mongo (+ caddy with --profile tls)
docker-compose.dev.yml        MongoDB only, for local development
docker-compose.filevault.yml  joins File Vault's Caddy network on a shared VM
.env.example          all settings with comments
```

Made with ❤️ by Janak Mandavgade
