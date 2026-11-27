import { useCallback, useEffect, useRef, useState } from "react";
import { api, Conversation, getToken, setToken, User } from "./api";
import Chat from "./Chat";
import Login from "./Login";

/** Group conversations like the Claude app: 今天 / 昨天 / 過去 7 天 / 過去 30 天 / 更早 */
function groupByDate(convs: Conversation[]): [string, Conversation[]][] {
  const startOfToday = new Date();
  startOfToday.setHours(0, 0, 0, 0);
  const day = 86400000;
  const label = (iso: string) => {
    const t = new Date(iso).getTime();
    if (t >= startOfToday.getTime()) return "今天";
    if (t >= startOfToday.getTime() - day) return "昨天";
    if (t >= startOfToday.getTime() - 7 * day) return "過去 7 天";
    if (t >= startOfToday.getTime() - 30 * day) return "過去 30 天";
    return "更早";
  };
  const groups = new Map<string, Conversation[]>();
  for (const c of convs) {
    const k = label(c.updated_at);
    groups.set(k, [...(groups.get(k) ?? []), c]);
  }
  return [...groups.entries()];
}

const Icon = {
  plus: <path d="M12 5v14M5 12h14" />,
  pencil: <><path d="M12 20h9" /><path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4Z" /></>,
  trash: <path d="M3 6h18M8 6V4h8v2M19 6l-1 14H6L5 6" />,
};
const Svg = ({ children, size = 14 }: { children: React.ReactNode; size?: number }) => (
  <svg viewBox="0 0 24 24" width={size} height={size} fill="none" stroke="currentColor" strokeWidth="2"
       strokeLinecap="round" strokeLinejoin="round">{children}</svg>
);

export default function App() {
  const [user, setUser] = useState<User | null>(null);
  const [checking, setChecking] = useState(!!getToken());
  const [convs, setConvs] = useState<Conversation[]>([]);
  // active === null  -> a new, not-yet-created conversation (draft)
  const [active, setActive] = useState<Conversation | null>(null);
  // Chat is keyed by this so a draft that turns into a real conversation keeps its state.
  const [chatKey, setChatKey] = useState(() => `d${Date.now()}`);
  const [sidebarOpen, setSidebarOpen] = useState(false);

  useEffect(() => {
    if (getToken()) api<User>("/auth/me").then(setUser).catch(() => {}).finally(() => setChecking(false));
    const onLogout = () => setUser(null);
    window.addEventListener("vh-logout", onLogout);
    return () => window.removeEventListener("vh-logout", onLogout);
  }, []);

  const refresh = useCallback(async () => {
    const list = await api<Conversation[]>("/conversations");
    setConvs(list);
    return list;
  }, []);

  useEffect(() => { if (user) refresh(); }, [user, refresh]);

  const newChat = () => {
    setActive(null);
    setChatKey(`d${Date.now()}`);
    setSidebarOpen(false);
  };

  const openChat = (c: Conversation) => {
    setActive(c);
    setChatKey(`c${c.id}`);
    setSidebarOpen(false);
  };

  // Called by Chat on the first send/upload of a draft.
  const createConv = useCallback(async () => {
    const c = await api<Conversation>("/conversations", { body: {} });
    setActive(c);
    return c;
  }, []);

  const delConv = async (id: number) => {
    if (!confirm("刪除這個對話？對話紀錄和它的檔案都會一併刪除。")) return;
    await api(`/conversations/${id}`, { method: "DELETE" });
    await refresh();
    if (active?.id === id) newChat();
  };

  // ---- rename ----
  const [editingId, setEditingId] = useState<number | null>(null);
  const [editTitle, setEditTitle] = useState("");
  const editDone = useRef(false); // Enter/Esc/blur can fire together; only act once

  const startRename = (c: Conversation) => { editDone.current = false; setEditingId(c.id); setEditTitle(c.title); };
  const cancelRename = () => { editDone.current = true; setEditingId(null); };
  const commitRename = async () => {
    if (editDone.current) return;
    editDone.current = true;
    const id = editingId;
    const title = editTitle.trim();
    setEditingId(null);
    if (id === null) return;
    const old = convs.find((c) => c.id === id);
    if (!title || title === old?.title) return;
    setConvs((l) => l.map((c) => (c.id === id ? { ...c, title } : c)));
    setActive((a) => (a?.id === id ? { ...a, title } : a));
    try {
      await api(`/conversations/${id}`, { method: "PATCH", body: { title } });
    } catch (e: any) {
      alert(`重新命名失敗：${e.message}`);
      refresh();
    }
  };

  const logout = () => { setToken(null); setUser(null); setConvs([]); newChat(); };

  if (checking) return <div className="center muted">載入中…</div>;
  if (!user) return <Login onLogin={(u) => { setUser(u); newChat(); }} />;

  return (
    <div className="layout">
      <aside className={`sidebar ${sidebarOpen ? "open" : ""}`}>
        <div className="brand">VHarness</div>
        <button className={`new-chat ${active === null ? "active" : ""}`} onClick={newChat}>
          <span className="new-chat-icon"><Svg size={14}>{Icon.plus}</Svg></span>
          新對話
        </button>
        <nav className="conv-list">
          {groupByDate(convs).map(([label, items]) => (
            <section key={label}>
              <div className="conv-group">{label}</div>
              {items.map((c) => (
                <div key={c.id} className={`conv ${c.id === active?.id ? "active" : ""}`}
                     onClick={() => { if (editingId !== c.id) openChat(c); }}>
                  {editingId === c.id ? (
                    <input className="conv-edit" value={editTitle} autoFocus maxLength={200}
                           onChange={(e) => setEditTitle(e.target.value)}
                           onFocus={(e) => e.target.select()}
                           onBlur={commitRename}
                           onKeyDown={(e) => {
                             if (e.key === "Enter" && !e.nativeEvent.isComposing) commitRename();
                             if (e.key === "Escape") cancelRename();
                           }} />
                  ) : (
                    <div className="conv-title" onDoubleClick={(e) => { e.stopPropagation(); startRename(c); }}
                         title={c.title}>{c.title}</div>
                  )}
                  {editingId !== c.id && (
                    <div className="conv-actions">
                      <button className="icon" title="重新命名" aria-label="重新命名"
                              onClick={(e) => { e.stopPropagation(); startRename(c); }}><Svg>{Icon.pencil}</Svg></button>
                      <button className="icon danger-hover" title="刪除" aria-label="刪除"
                              onClick={(e) => { e.stopPropagation(); delConv(c.id); }}><Svg>{Icon.trash}</Svg></button>
                    </div>
                  )}
                </div>
              ))}
            </section>
          ))}
          {convs.length === 0 && <div className="muted small pad">對話紀錄會顯示在這裡</div>}
        </nav>
        <div className="me">
          <span className="avatar">{user.username.slice(0, 1).toUpperCase()}</span>
          <span className="me-name">{user.username}{user.role === "admin" ? "（管理員）" : ""}</span>
          <button className="link" onClick={logout}>登出</button>
        </div>
      </aside>
      {sidebarOpen && <div className="scrim" onClick={() => setSidebarOpen(false)} />}
      <main className="main">
        <button className="icon menu" onClick={() => setSidebarOpen(true)} aria-label="選單">☰</button>
        <Chat key={chatKey} conv={active} username={user.username} onCreate={createConv}
              onSent={refresh}
              onTitle={(id, t) => {
                setConvs((l) => l.map((c) => (c.id === id ? { ...c, title: t } : c)));
                setActive((a) => (a?.id === id ? { ...a, title: t } : a));
              }} />
      </main>
    </div>
  );
}
