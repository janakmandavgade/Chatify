// Thin fetch wrapper. In dev, CRA proxies /api to the Flask backend
// (see "proxy" in package.json). Set REACT_APP_API_URL to call another origin.
const BASE = (process.env.REACT_APP_API_URL || "").replace(/\/$/, "");
const TOKEN_KEY = "chatify.token";

export const tokenStore = {
  get: () => localStorage.getItem(TOKEN_KEY),
  set: (t) => localStorage.setItem(TOKEN_KEY, t),
  clear: () => localStorage.removeItem(TOKEN_KEY),
};

let onUnauthorized = () => {};
export function setUnauthorizedHandler(fn) {
  onUnauthorized = fn;
}

export class ApiError extends Error {
  constructor(message, status) {
    super(message);
    this.status = status;
  }
}

async function request(path, { method = "GET", body, form } = {}) {
  const headers = {};
  const token = tokenStore.get();
  if (token) headers.Authorization = `Bearer ${token}`;
  let payload;
  if (form) payload = form;
  else if (body !== undefined) {
    headers["Content-Type"] = "application/json";
    payload = JSON.stringify(body);
  }
  let res;
  try {
    res = await fetch(`${BASE}/api${path}`, { method, headers, body: payload });
  } catch {
    throw new ApiError("Cannot reach the server. Is the backend running?", 0);
  }
  if (res.status === 204) return null;
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    if (res.status === 401 && token) onUnauthorized();
    throw new ApiError(data.error || `Request failed (${res.status})`, res.status);
  }
  return data;
}

/**
 * POST a message and read the Server-Sent Events answer.
 * onEvent receives {type: "provider"|"delta"|"reset"|"done"|"error", ...}.
 * Pass an AbortSignal to stop; the server then saves the partial answer.
 */
async function streamMessage(id, content, { onEvent, signal }) {
  const headers = { "Content-Type": "application/json", Accept: "text/event-stream" };
  const token = tokenStore.get();
  if (token) headers.Authorization = `Bearer ${token}`;
  let res;
  try {
    res = await fetch(`${BASE}/api/chats/${id}/messages/stream`, {
      method: "POST",
      headers,
      body: JSON.stringify({ content }),
      signal,
    });
  } catch (e) {
    if (e.name === "AbortError") throw e;
    throw new ApiError("Cannot reach the server. Is the backend running?", 0);
  }
  if (!res.ok) {
    const data = await res.json().catch(() => ({}));
    if (res.status === 401 && token) onUnauthorized();
    throw new ApiError(data.error || `Request failed (${res.status})`, res.status);
  }
  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    const events = [];
    let sep;
    while ((sep = buffer.indexOf("\n\n")) !== -1) {
      const block = buffer.slice(0, sep);
      buffer = buffer.slice(sep + 2);
      const data = block
        .split("\n")
        .filter((l) => l.startsWith("data:"))
        .map((l) => l.slice(5).trimStart())
        .join("\n");
      if (data) {
        try {
          events.push(JSON.parse(data));
        } catch {
          /* ignore malformed event */
        }
      }
    }
    if (events.length) onEvent(events);
  }
}

export const api = {
  streamMessage,
  signup: (email, password) => request("/auth/signup", { method: "POST", body: { email, password } }),
  login: (email, password) => request("/auth/login", { method: "POST", body: { email, password } }),
  me: () => request("/auth/me"),
  health: () => request("/health"),
  listChats: () => request("/chats"),
  createChat: () => request("/chats", { method: "POST", body: {} }),
  getChat: (id) => request(`/chats/${id}`),
  renameChat: (id, title) => request(`/chats/${id}`, { method: "PATCH", body: { title } }),
  deleteChat: (id) => request(`/chats/${id}`, { method: "DELETE" }),
  sendMessage: (id, content) => request(`/chats/${id}/messages`, { method: "POST", body: { content } }),
  uploadDocument: (id, file) => {
    const form = new FormData();
    form.append("file", file);
    return request(`/chats/${id}/documents`, { method: "POST", form });
  },
  deleteDocument: (id, docId) => request(`/chats/${id}/documents/${docId}`, { method: "DELETE" }),
};
