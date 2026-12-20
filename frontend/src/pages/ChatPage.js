import { useCallback, useEffect, useRef, useState } from "react";
import { useNavigate, useParams } from "react-router-dom";
import { api } from "../api";
import { useAuth } from "../auth";
import ChatPane from "./ChatPane";
import Sidebar from "./Sidebar";

export default function ChatPage() {
  const { chatId } = useParams();
  const navigate = useNavigate();
  const { user, logout } = useAuth();

  const [chats, setChats] = useState([]);
  const [chatsLoading, setChatsLoading] = useState(true);
  const [chat, setChat] = useState(null); // detail of the open chat
  const [chatLoading, setChatLoading] = useState(false);
  const [notice, setNotice] = useState("");
  const [sidebarOpen, setSidebarOpen] = useState(false);
  const justCreated = useRef(null);
  const activeRef = useRef(chatId);
  activeRef.current = chatId;

  const noticeTimer = useRef(null);
  const flash = useCallback((msg) => {
    setNotice(msg);
    window.clearTimeout(noticeTimer.current);
    noticeTimer.current = window.setTimeout(() => setNotice(""), 5000);
  }, []);

  useEffect(() => {
    api
      .listChats()
      .then((d) => setChats(d.chats))
      .catch((e) => flash(e.message))
      .finally(() => setChatsLoading(false));
  }, [flash]);

  useEffect(() => {
    setSidebarOpen(false);
    if (!chatId) {
      setChat(null);
      return;
    }
    if (justCreated.current === chatId) {
      justCreated.current = null;
      return;
    }
    setChatLoading(true);
    api
      .getChat(chatId)
      .then((d) => activeRef.current === chatId && setChat(d))
      .catch((e) => {
        flash(e.message);
        if (e.status === 404) navigate("/", { replace: true });
      })
      .finally(() => setChatLoading(false));
  }, [chatId, navigate, flash]);

  // Keep the sidebar entry in sync and move it to the top.
  const touchChat = useCallback((id, patch) => {
    setChats((list) => {
      const old = list.find((c) => c.id === id);
      if (!old) return list;
      const updated = { ...old, ...patch, updated_at: new Date().toISOString() };
      return [updated, ...list.filter((c) => c.id !== id)];
    });
  }, []);

  // Latest chat for async code (closures would otherwise see a stale value).
  const chatRef = useRef(chat);
  chatRef.current = chat;
  const creating = useRef(null);

  const ensureChat = async () => {
    if (chatRef.current) return chatRef.current;
    // Several callers at once (e.g. 3 dropped PDFs) share one new chat.
    if (!creating.current) {
      creating.current = api
        .createChat()
        .then((created) => {
          justCreated.current = created.id;
          chatRef.current = created;
          setChat(created);
          setChats((list) => [created, ...list]);
          navigate(`/c/${created.id}`);
          return created;
        })
        .finally(() => {
          creating.current = null;
        });
    }
    return creating.current;
  };

  const streamRef = useRef(null); // {controller, chatId} of the answer being streamed

  const updateChat = (id, fn) => setChat((c) => (c && c.id === id ? fn(c) : c));

  const sendMessage = async (content, retryOf) => {
    if (streamRef.current) return false;
    let target;
    try {
      target = await ensureChat();
    } catch (e) {
      flash(e.message);
      return false;
    }
    const stamp = Date.now();
    const userId = `tmp-u-${stamp}`;
    const draftId = `tmp-a-${stamp}`;
    setChat((c) => ({
      ...c,
      messages: [
        ...c.messages.filter((m) => m.id !== retryOf),
        { id: userId, role: "user", content, pending: true },
        { id: draftId, role: "assistant", content: "", streaming: true },
      ],
    }));
    const patchDraft = (patch) =>
      updateChat(target.id, (c) => ({
        ...c,
        messages: c.messages.map((m) => (m.id === draftId ? { ...m, ...(typeof patch === "function" ? patch(m) : patch) } : m)),
      }));

    const controller = new AbortController();
    streamRef.current = { controller, chatId: target.id };
    let finished = false;
    try {
      await api.streamMessage(target.id, content, {
        signal: controller.signal,
        onEvent: (events) => {
          // One state update per network read, however many tokens it carried.
          let text = null;
          for (const ev of events) {
            if (ev.type === "delta") {
              text = (text ?? "") + ev.text;
            } else {
              if (text !== null) {
                const add = text;
                patchDraft((m) => ({ content: m.content + add }));
                text = null;
              }
              if (ev.type === "provider") {
                patchDraft({ provider: ev.provider, model: ev.model });
              } else if (ev.type === "reset") {
                patchDraft({ content: "", note: ev.message });
              } else if (ev.type === "done") {
                finished = true;
                updateChat(target.id, (c) => ({
                  ...c,
                  title: ev.title,
                  messages: [...c.messages.filter((m) => m.id !== userId && m.id !== draftId), ...ev.messages],
                }));
                touchChat(target.id, { title: ev.title });
              } else if (ev.type === "error") {
                finished = true;
                updateChat(target.id, (c) => ({
                  ...c,
                  messages: c.messages
                    .filter((m) => m.id !== draftId)
                    .map((m) => (m.id === userId ? { ...m, pending: false, error: ev.error } : m)),
                }));
              }
            }
          }
          if (text !== null) {
            const add = text;
            patchDraft((m) => ({ content: m.content + add }));
          }
        },
      });
      if (!finished) throw new Error("The connection closed before the answer finished.");
    } catch (e) {
      if (e.name === "AbortError") {
        // Stopped by the user: the server saves whatever was streamed so far.
        updateChat(target.id, (c) => ({
          ...c,
          messages: c.messages
            .filter((m) => !(m.id === draftId && !m.content))
            .map((m) =>
              m.id === userId ? { ...m, pending: false } : m.id === draftId ? { ...m, streaming: false, stopped: true } : m
            ),
        }));
        window.setTimeout(() => {
          api
            .getChat(target.id)
            .then((d) => touchChat(target.id, { title: d.title }))
            .catch(() => {});
        }, 800);
      } else if (!finished) {
        updateChat(target.id, (c) => ({
          ...c,
          messages: c.messages
            .filter((m) => m.id !== draftId)
            .map((m) => (m.id === userId ? { ...m, pending: false, error: e.message } : m)),
        }));
      }
    } finally {
      streamRef.current = null;
    }
    return true;
  };

  const stopStreaming = () => streamRef.current?.controller.abort();

  // Upload several PDFs one after another (the server extracts text per file).
  const uploadQueue = useRef(Promise.resolve());
  const uploadFiles = (fileList) => {
    const files = Array.from(fileList || []);
    const pdfs = files.filter((f) => f.type === "application/pdf" || f.name.toLowerCase().endsWith(".pdf"));
    if (pdfs.length < files.length) flash(`Skipped ${files.length - pdfs.length} non-PDF file(s). Only PDFs are supported.`);
    for (const file of pdfs) {
      uploadQueue.current = uploadQueue.current.then(() => uploadFile(file));
    }
  };

  const uploadFile = async (file) => {
    let target;
    try {
      target = await ensureChat();
    } catch (e) {
      flash(e.message);
      return;
    }
    const tempId = `up-${Date.now()}`;
    setChat((c) => ({ ...c, documents: [...c.documents, { id: tempId, name: file.name, uploading: true }] }));
    try {
      const doc = await api.uploadDocument(target.id, file);
      setChat((c) => {
        if (!c || c.id !== target.id) return c;
        const documents = c.documents.map((d) => (d.id === tempId ? doc : d));
        const title = c.messages.length === 0 && c.title === "New chat" ? doc.name : c.title;
        return { ...c, documents, title };
      });
      // Refresh the sidebar entry: the first upload also names the chat.
      api
        .getChat(target.id)
        .then((d) => touchChat(target.id, { title: d.title, document_count: d.document_count }))
        .catch(() => {});
    } catch (e) {
      setChat((c) => (c && c.id === target.id ? { ...c, documents: c.documents.filter((d) => d.id !== tempId) } : c));
      flash(`${file.name}: ${e.message}`);
    }
  };

  const removeDocument = async (docId) => {
    if (!chat) return;
    try {
      await api.deleteDocument(chat.id, docId);
      setChat((c) => ({ ...c, documents: c.documents.filter((d) => d.id !== docId) }));
      touchChat(chat.id, { document_count: chat.documents.length - 1 });
    } catch (e) {
      flash(e.message);
    }
  };

  const renameChat = async (id, title) => {
    try {
      await api.renameChat(id, title);
      setChats((list) => list.map((c) => (c.id === id ? { ...c, title } : c)));
      if (chat && chat.id === id) setChat((c) => ({ ...c, title }));
    } catch (e) {
      flash(e.message);
    }
  };

  const deleteChat = async (id) => {
    try {
      await api.deleteChat(id);
      setChats((list) => list.filter((c) => c.id !== id));
      if (id === chatId) navigate("/");
    } catch (e) {
      flash(e.message);
    }
  };

  return (
    <div className={`layout ${sidebarOpen ? "sidebar-open" : ""}`}>
      <Sidebar
        chats={chats}
        loading={chatsLoading}
        activeId={chatId}
        user={user}
        onSelect={(id) => (id === chatId ? setSidebarOpen(false) : navigate(`/c/${id}`))}
        onNew={() => (chatId ? navigate("/") : setSidebarOpen(false))}
        onRename={renameChat}
        onDelete={deleteChat}
        onClose={() => setSidebarOpen(false)}
        onLogout={logout}
      />
      <div className="scrim" onClick={() => setSidebarOpen(false)} />
      <ChatPane
        chat={chat}
        loading={chatLoading}
        onOpenSidebar={() => setSidebarOpen(true)}
        onSend={sendMessage}
        onStop={stopStreaming}
        onUpload={uploadFiles}
        onRemoveDocument={removeDocument}
      />
      {notice && (
        <div className="toast" role="status" onClick={() => setNotice("")}>
          {notice}
        </div>
      )}
    </div>
  );
}
