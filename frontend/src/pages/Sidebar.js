import { useState } from "react";
import logo from "../assets/logo.png";
import { CloseIcon, EditIcon, LogoutIcon, PlusIcon, TrashIcon } from "./Icons";

function groupLabel(iso) {
  const d = new Date(iso);
  const today = new Date();
  const days = Math.floor((new Date(today.toDateString()) - new Date(d.toDateString())) / 86400000);
  if (days <= 0) return "Today";
  if (days === 1) return "Yesterday";
  if (days < 7) return "Previous 7 days";
  if (days < 30) return "Previous 30 days";
  return d.toLocaleDateString(undefined, { month: "long", year: "numeric" });
}

export default function Sidebar({ chats, loading, activeId, onSelect, onNew, onRename, onDelete, onClose, user, onLogout }) {
  const [editing, setEditing] = useState(null);
  const [draft, setDraft] = useState("");

  const startEdit = (chat) => {
    setEditing(chat.id);
    setDraft(chat.title);
  };
  const commit = () => {
    const t = draft.trim();
    if (t && editing) onRename(editing, t);
    setEditing(null);
  };

  const groups = [];
  for (const chat of chats) {
    const label = groupLabel(chat.updated_at);
    const last = groups[groups.length - 1];
    if (last && last.label === label) last.items.push(chat);
    else groups.push({ label, items: [chat] });
  }

  return (
    <aside className="sidebar">
      <div className="sidebar-top">
        <div className="brand">
          <img src={logo} alt="" />
          <span>Chatify</span>
        </div>
        <button className="icon-btn only-mobile" onClick={onClose} aria-label="Close history">
          <CloseIcon />
        </button>
      </div>

      <button className="btn new-chat" onClick={onNew}>
        <PlusIcon /> New chat
      </button>

      <nav className="history" aria-label="Chat history">
        {loading && <p className="muted small pad">Loading chats…</p>}
        {!loading && chats.length === 0 && <p className="muted small pad">No chats yet. Start one!</p>}
        {groups.map((g) => (
          <div key={g.label} className="history-group">
            <div className="history-label">{g.label}</div>
            {g.items.map((chat) =>
              editing === chat.id ? (
                <input
                  key={chat.id}
                  className="history-edit"
                  autoFocus
                  value={draft}
                  onChange={(e) => setDraft(e.target.value)}
                  onBlur={commit}
                  onKeyDown={(e) => {
                    if (e.key === "Enter") commit();
                    if (e.key === "Escape") setEditing(null);
                  }}
                />
              ) : (
                <div key={chat.id} className={`history-item ${chat.id === activeId ? "active" : ""}`}>
                  <button className="history-title" onClick={() => onSelect(chat.id)} title={chat.title}>
                    {chat.title}
                    {chat.document_count > 0 && <span className="badge">{chat.document_count} PDF</span>}
                  </button>
                  <div className="history-actions">
                    <button className="icon-btn sm" onClick={() => startEdit(chat)} aria-label="Rename chat">
                      <EditIcon />
                    </button>
                    <button
                      className="icon-btn sm"
                      onClick={() => window.confirm(`Delete "${chat.title}"?`) && onDelete(chat.id)}
                      aria-label="Delete chat"
                    >
                      <TrashIcon />
                    </button>
                  </div>
                </div>
              )
            )}
          </div>
        ))}
      </nav>

      <div className="sidebar-footer">
        <div className="avatar">{user.email[0].toUpperCase()}</div>
        <span className="email" title={user.email}>{user.email}</span>
        <button className="icon-btn" onClick={onLogout} aria-label="Log out" title="Log out">
          <LogoutIcon />
        </button>
      </div>
    </aside>
  );
}
