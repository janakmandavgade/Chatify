import { useEffect, useRef, useState } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { ClipIcon, CloseIcon, FileIcon, MenuIcon, SendIcon, StopIcon } from "./Icons";

const SUGGESTIONS = [
  "Summarize the uploaded document in 5 bullet points",
  "Explain retrieval-augmented generation simply",
  "Write a polite follow-up email after an interview",
  "What are the key risks mentioned in this PDF?",
];

function Message({ m, onRetry }) {
  const isUser = m.role === "user";
  if (!isUser && m.streaming && !m.content) {
    return (
      <div className="msg assistant">
        {m.note && <div className="meta note">{m.note}</div>}
        <div className="bubble typing" aria-label="Assistant is typing">
          <span />
          <span />
          <span />
        </div>
      </div>
    );
  }
  return (
    <div className={`msg ${isUser ? "user" : "assistant"}`}>
      {m.note && <div className="meta note">{m.note}</div>}
      <div className={`bubble ${m.streaming ? "streaming" : ""}`}>
        {isUser ? (
          <p className="plain">{m.content}</p>
        ) : (
          <div className="md">
            <ReactMarkdown remarkPlugins={[remarkGfm]}>{m.content}</ReactMarkdown>
          </div>
        )}
      </div>
      {!isUser && (m.model || m.sources?.length > 0 || m.stopped) && (
        <div className="meta">
          {m.sources?.length > 0 && (
            <span title={m.sources.map((s) => `[${s.n}] ${s.document} · part ${s.chunk + 1}`).join("\n")}>
              {m.sources.length} source{m.sources.length > 1 ? "s" : ""} ·{" "}
            </span>
          )}
          {m.model && <span>{m.model}</span>}
          {m.stopped && <span> · stopped</span>}
        </div>
      )}
      {m.error && (
        <div className="msg-error">
          {m.error}{" "}
          <button className="link" onClick={() => onRetry(m)}>
            Retry
          </button>
        </div>
      )}
    </div>
  );
}

export default function ChatPane({ chat, loading, onOpenSidebar, onSend, onStop, onUpload, onRemoveDocument }) {
  const [text, setText] = useState("");
  const [dragging, setDragging] = useState(false);
  const listRef = useRef(null);
  const fileRef = useRef(null);
  const inputRef = useRef(null);

  const messages = chat?.messages || [];
  const documents = chat?.documents || [];
  const waiting = messages.some((m) => m.pending || m.streaming);
  const stickToBottom = useRef(true);
  const lastContent = messages.length ? messages[messages.length - 1].content : "";

  // Follow the answer as it streams, unless the user scrolled up to read.
  useEffect(() => {
    stickToBottom.current = true;
  }, [chat?.id, messages.length]);
  useEffect(() => {
    const el = listRef.current;
    if (el && stickToBottom.current) el.scrollTop = el.scrollHeight;
  }, [messages.length, lastContent, chat?.id]);

  useEffect(() => {
    inputRef.current?.focus();
  }, [chat?.id]);

  // Auto-grow the textarea up to a limit.
  useEffect(() => {
    const el = inputRef.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, 200)}px`;
  }, [text]);

  const submit = (e) => {
    e?.preventDefault();
    const content = text.trim();
    if (!content || waiting) return;
    setText("");
    onSend(content);
  };

  const onDrop = (e) => {
    e.preventDefault();
    setDragging(false);
    if (e.dataTransfer.files?.length) onUpload(e.dataTransfer.files);
  };

  return (
    <main
      className={`pane ${dragging ? "dragging" : ""}`}
      onDragOver={(e) => {
        e.preventDefault();
        setDragging(true);
      }}
      onDragLeave={(e) => e.currentTarget === e.target && setDragging(false)}
      onDrop={onDrop}
    >
      <header className="pane-header">
        <button className="icon-btn only-mobile" onClick={onOpenSidebar} aria-label="Open chat history">
          <MenuIcon />
        </button>
        <h2 className="pane-title" title={chat?.title}>{chat?.title || "New chat"}</h2>
      </header>

      {documents.length > 0 && (
        <div className="doc-bar">
          {documents.map((d) => (
            <span key={d.id} className={`doc-chip ${d.uploading ? "uploading" : ""}`} title={d.pages ? `${d.pages} pages` : ""}>
              <FileIcon />
              <span className="doc-name">{d.name}</span>
              {d.uploading ? (
                <span className="spinner" aria-label="Uploading" />
              ) : (
                <button className="icon-btn xs" onClick={() => onRemoveDocument(d.id)} aria-label={`Remove ${d.name}`}>
                  <CloseIcon />
                </button>
              )}
            </span>
          ))}
        </div>
      )}

      <div
        className="messages"
        ref={listRef}
        onScroll={(e) => {
          const el = e.currentTarget;
          stickToBottom.current = el.scrollHeight - el.scrollTop - el.clientHeight < 80;
        }}
      >
        <div className="messages-inner">
          {loading && <p className="muted center pad">Loading…</p>}
          {!loading && messages.length === 0 && (
            <div className="empty">
              <h1>How can I help?</h1>
              <p className="muted">
                Ask anything, or attach a PDF <ClipIcon /> (or drop it here) and ask questions about it.
              </p>
              <div className="suggestions">
                {SUGGESTIONS.map((s) => (
                  <button key={s} className="suggestion" disabled={waiting} onClick={() => onSend(s)}>
                    {s}
                  </button>
                ))}
              </div>
            </div>
          )}
          {messages.map((m) => (
            <Message key={m.id} m={m} onRetry={(msg) => onSend(msg.content, msg.id)} />
          ))}
        </div>
      </div>

      <form className="composer" onSubmit={submit}>
        <div className="composer-box">
          <input
            ref={fileRef}
            type="file"
            accept="application/pdf,.pdf"
            multiple
            hidden
            onChange={(e) => {
              onUpload(e.target.files);
              e.target.value = "";
            }}
          />
          <button
            type="button"
            className="icon-btn"
            onClick={() => fileRef.current?.click()}
            aria-label="Attach PDFs"
            title="Attach PDFs"
          >
            <ClipIcon />
          </button>
          <textarea
            ref={inputRef}
            rows={1}
            placeholder={documents.length ? "Ask about your documents…" : "Message Chatify…"}
            value={text}
            onChange={(e) => setText(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) submit(e);
            }}
          />
          {waiting ? (
            <button type="button" className="icon-btn send stop" onClick={onStop} aria-label="Stop generating" title="Stop">
              <StopIcon />
            </button>
          ) : (
            <button className="icon-btn send" disabled={!text.trim()} aria-label="Send">
              <SendIcon />
            </button>
          )}
        </div>
        <p className="hint">Enter to send · Shift+Enter for a new line · AI can make mistakes.</p>
      </form>
      {dragging && <div className="drop-overlay">Drop PDFs to add them to this chat</div>}
    </main>
  );
}
