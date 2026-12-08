export type User = { id: number; username: string; role: string };
export type Conversation = { id: number; title: string; updated_at: string };
export type AgentEvent = { type: string; [k: string]: any };
export type Attachment = { path: string; name: string; size: number; kind: "image" | "document"; text_path?: string };

const TOKEN_KEY = "vh_token";
export const getToken = () => { try { return localStorage.getItem(TOKEN_KEY); } catch { return null; } };
export const setToken = (t: string | null) => {
  try { t ? localStorage.setItem(TOKEN_KEY, t) : localStorage.removeItem(TOKEN_KEY); } catch { /* ignore */ }
};

/** JSON API call. `body` may be a plain object (sent as JSON) or FormData (file upload). */
export async function api<T = any>(path: string, opts: { method?: string; body?: object | FormData } = {}): Promise<T> {
  const token = getToken();
  const isForm = opts.body instanceof FormData;
  const res = await fetch(`/api${path}`, {
    method: opts.method ?? (opts.body ? "POST" : "GET"),
    headers: {
      ...(isForm || !opts.body ? {} : { "Content-Type": "application/json" }),
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
    },
    body: isForm ? (opts.body as FormData) : opts.body ? JSON.stringify(opts.body) : undefined,
  });
  if (res.status === 401) {
    setToken(null);
    window.dispatchEvent(new Event("vh-logout"));
  }
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    const d = err.detail;
    throw new Error(typeof d === "string" ? d : Array.isArray(d) ? d.map((x: any) => x.msg).join("; ") : `請求失敗 (${res.status})`);
  }
  return res.json();
}

export function uploadFiles(convId: number, files: File[]): Promise<Attachment[]> {
  const fd = new FormData();
  files.forEach((f) => fd.append("files", f, f.name));
  return api(`/conversations/${convId}/upload`, { body: fd });
}

/** URL of a workspace file (auth via query: <img>/<a> can't send headers). */
export function rawUrl(convId: number, path: string) {
  return `/api/conversations/${convId}/raw?path=${encodeURIComponent(path)}&token=${encodeURIComponent(getToken() ?? "")}`;
}

export function wsUrl(convId: number) {
  const proto = location.protocol === "https:" ? "wss" : "ws";
  return `${proto}://${location.host}/api/ws/${convId}?token=${encodeURIComponent(getToken() ?? "")}`;
}

export const fmtSize = (n: number) =>
  n < 1024 ? `${n}B` : n < 1048576 ? `${(n / 1024).toFixed(1)}K` : `${(n / 1048576).toFixed(1)}M`;
