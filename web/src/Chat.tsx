import { ClipboardEvent, DragEvent, KeyboardEvent, useCallback, useEffect, useRef, useState } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { AgentEvent, api, Attachment, Conversation, fmtSize, rawUrl, uploadFiles, wsUrl } from "./api";
import Files from "./Files";

const EMAIL_TOOL = "mcp__vh__send_email";
const NO_ALWAYS = new Set([EMAIL_TOOL]); // must match CONFIRM_EVERY_TIME in server/tools.py

type Props = {
  conv: Conversation | null;           // null = new chat, created on first send/upload
  username: string;
  onCreate: () => Promise<Conversation>;
  onSent: () => void;
  onTitle: (convId: number, title: string) => void;
};

function toolSummary(name: string, input: any): string {
  if (!input) return "";
  if (name === "Bash") return input.command ?? "";
  if (name === "Skill") return String(input.skill ?? input.command ?? "").replace(/^[^:]+:/, "");
  if (name === EMAIL_TOOL) return `→ ${(input.to ?? []).join(", ")}  「${input.subject ?? ""}」`;
  if (input.file_path) return String(input.file_path).replace(/^.*[\\/]workspaces[\\/]u\d+[\\/][^\\/]+[\\/]?/, "");
  if (input.pattern) return `${input.pattern}${input.path ? `  in ${input.path}` : ""}`;
  const s = JSON.stringify(input);
  return s === "{}" ? "" : s.slice(0, 120);
}

function EmailPreview({ input }: { input: any }) {
  const list = (v: any) => (Array.isArray(v) ? v.join(", ") : v ?? "");
  return (
    <div className="email">
      <div><span className="muted">收件人</span>{list(input.to)}</div>
      {input.cc?.length > 0 && <div><span className="muted">副本</span>{list(input.cc)}</div>}
      <div><span className="muted">主旨</span><b>{input.subject}</b></div>
      {input.attachments?.length > 0 && <div><span className="muted">附件</span>📎 {list(input.attachments)}</div>}
      <pre className="email-body">{input.body}</pre>
    </div>
  );
}

function ToolDetail({ name, input }: { name: string; input: any }) {
  if (name === EMAIL_TOOL && input) return <EmailPreview input={input} />;
  if (name === "Edit" && input)
    return (
      <div className="diff">
        <pre className="del">{input.old_string}</pre>
        <pre className="add">{input.new_string}</pre>
      </div>
    );
  if (name === "Write" && input) return <pre className="code">{input.content}</pre>;
  if (name === "Bash" && input) return <pre className="code">$ {input.command}</pre>;
  return <pre className="code">{JSON.stringify(input, null, 2)}</pre>;
}

function ToolCard({ ev, result }: { ev: AgentEvent; result?: AgentEvent }) {
  const [open, setOpen] = useState(false);
  const state = !result ? "running" : result.is_error ? "err" : "ok";
  return (
    <div className={`tool ${state}`}>
      <div className="tool-head" onClick={() => setOpen(!open)}>
        <span className="dot" />
        <b>{ev.name.replace(/^mcp__vh__/, "")}</b>
        <code className="summary">{toolSummary(ev.name, ev.input)}</code>
        <span className="chev">{open ? "▾" : "▸"}</span>
      </div>
      {open && (
        <div className="tool-body">
          <ToolDetail name={ev.name} input={ev.input} />
          {result && <pre className={`code result ${result.is_error ? "err" : ""}`}>{result.content || "(無輸出)"}</pre>}
        </div>
      )}
    </div>
  );
}

function PermissionCard({ req, respond }: { req: AgentEvent; respond: (allow: boolean, always?: boolean) => void }) {
  return (
    <div className="perm">
      <div className="perm-title">
        {req.tool === EMAIL_TOOL
          ? <>✉ Agent 要<b>寄出以下郵件</b>，請確認收件人和內容</>
          : <>⚠ Agent 要使用 <b>{req.tool}</b>，是否允許？</>}
      </div>
      <ToolDetail name={req.tool} input={req.input} />
      <div className="perm-actions">
        <button className="primary" onClick={() => respond(true)}>{req.tool === EMAIL_TOOL ? "確認寄出" : "允許"}</button>
        {!NO_ALWAYS.has(req.tool) && <button onClick={() => respond(true, true)}>本對話一律允許 {req.tool}</button>}
        <button className="danger" onClick={() => respond(false)}>拒絕</button>
      </div>
    </div>
  );
}

function AttachmentList({ convId, items, onRemove }: { convId: number; items: Attachment[]; onRemove?: (i: number) => void }) {
  return (
    <div className="attachments">
      {items.map((a, i) => (
        <div key={a.path} className={`att ${a.kind}`} title={a.path}>
          {a.kind === "image" ? (
            <a href={rawUrl(convId, a.path)} target="_blank" rel="noreferrer">
              <img src={rawUrl(convId, a.path)} alt={a.name} />
            </a>
          ) : (
            <a className="att-doc" href={rawUrl(convId, a.path)} target="_blank" rel="noreferrer">
              📄 <span className="att-name">{a.name}</span>
              {a.size ? <span className="muted small">{fmtSize(a.size)}</span> : null}
            </a>
          )}
          {onRemove && <button className="att-x" onClick={() => onRemove(i)} title="移除">×</button>}
        </div>
      ))}
    </div>
  );
}


function greeting(name: string) {
  const h = new Date().getHours();
  const g = h < 5 ? "夜深了" : h < 11 ? "早安" : h < 18 ? "午安" : "晚安";
  return `${g}，${name}`;
}

const SUGGESTIONS = [
  { label: "寫程式", text: "幫我寫一個 Python 腳本，" },
  { label: "分析檔案", text: "幫我分析我上傳的檔案，整理重點" },
  { label: "寫郵件", text: "幫我起草一封郵件，" },
  { label: "解釋概念", text: "用簡單的方式解釋一下" },
];

export default function Chat({ conv, username, onCreate, onSent, onTitle }: Props) {
  const [events, setEvents] = useState<AgentEvent[]>([]);
  const [streaming, setStreaming] = useState("");
  const [busy, setBusy] = useState(false);
  const [autoEdit, setAutoEdit] = useState(false);
  const [pending, setPending] = useState<AgentEvent[]>([]);
  const [connected, setConnected] = useState(false);
  const [input, setInput] = useState("");
  const [showFiles, setShowFiles] = useState(false);
  const [filesTick, setFilesTick] = useState(0);
  const [attachments, setAttachments] = useState<Attachment[]>([]);
  const [uploading, setUploading] = useState(0);
  const [uploadError, setUploadError] = useState("");
  const [dragging, setDragging] = useState(false);
  const [starting, setStarting] = useState(false); // draft -> conversation in progress
  const fileInputRef = useRef<HTMLInputElement>(null);
  const textRef = useRef<HTMLTextAreaElement>(null);
  const wsRef = useRef<WebSocket | null>(null);
  const bottomRef = useRef<HTMLDivElement>(null);
  const firstMsgRef = useRef<object | null>(null); // queued until the new conversation's socket opens
  const creatingRef = useRef<Promise<Conversation> | null>(null);
  const cbRef = useRef({ onTitle, onSent, convId: conv?.id });
  cbRef.current = { onTitle, onSent, convId: conv?.id };

  const handle = useCallback((ev: AgentEvent) => {
    switch (ev.type) {
      case "text_delta":
        setStreaming((s) => s + ev.text);
        return;
      case "status":
        setBusy(ev.busy);
        if (ev.auto_edit !== undefined) setAutoEdit(ev.auto_edit);
        if (!ev.busy) setStreaming("");
        return;
      case "permission_request":
        setPending((p) => (p.some((x) => x.request_id === ev.request_id) ? p : [...p, ev]));
        return;
      case "permission_resolved":
        setPending((p) => p.filter((x) => x.request_id !== ev.request_id));
        return;
      case "title":
        if (cbRef.current.convId) cbRef.current.onTitle(cbRef.current.convId, ev.title);
        return;
      case "user":
        setStarting(false);
        cbRef.current.onSent(); // the conversation now has a message -> show it in the sidebar
        break;
      case "assistant":
      case "tool_use":
        setStreaming("");
        break;
      case "result":
        setFilesTick((t) => t + 1);
        break;
      case "error":
        setStarting(false);
        break;
    }
    setEvents((e) => [...e, ev]);
  }, []);

  useEffect(() => {
    if (!conv) return;
    let closed = false;
    let retry = 0;
    let timer: number | undefined;

    const connect = () => {
      const ws = new WebSocket(wsUrl(conv.id));
      wsRef.current = ws;
      ws.onopen = () => {
        retry = 0;
        setConnected(true);
        ws.send(JSON.stringify({ type: "hello" }));
        if (firstMsgRef.current) {
          ws.send(JSON.stringify(firstMsgRef.current));
          firstMsgRef.current = null;
        }
      };
      ws.onmessage = (m) => {
        const ev = JSON.parse(m.data);
        if (ev.fatal) closed = true;
        handle(ev);
      };
      ws.onclose = () => {
        setConnected(false);
        if (!closed) timer = window.setTimeout(connect, Math.min(1000 * 2 ** retry++, 15000));
      };
    };

    setPending([]);
    api<AgentEvent[]>(`/conversations/${conv.id}/events`).then((h) => { setEvents(h); connect(); });
    return () => { closed = true; clearTimeout(timer); wsRef.current?.close(); };
  }, [conv?.id, handle]);

  useEffect(() => { bottomRef.current?.scrollIntoView({ block: "end" }); }, [events, streaming, pending]);
  useEffect(() => { textRef.current?.focus(); }, []);

  const send = (msg: object) => wsRef.current?.readyState === WebSocket.OPEN && wsRef.current.send(JSON.stringify(msg));

  /** Create the conversation lazily — on the first upload or the first message. */
  const ensureConv = async (): Promise<Conversation> => {
    if (conv) return conv;
    if (!creatingRef.current) creatingRef.current = onCreate();
    return creatingRef.current;
  };

  const addFiles = async (files: File[]) => {
    if (!files.length) return;
    setUploadError("");
    setUploading((n) => n + files.length);
    try {
      const c = await ensureConv();
      const saved = await uploadFiles(c.id, files);
      setAttachments((a) => [...a, ...saved].slice(0, 10));
      setFilesTick((t) => t + 1);
    } catch (e: any) {
      setUploadError(e.message);
    } finally {
      setUploading((n) => n - files.length);
    }
  };

  const onPaste = (e: ClipboardEvent<HTMLTextAreaElement>) => {
    const files = Array.from(e.clipboardData.files);
    if (files.length) {
      e.preventDefault();
      // pasted screenshots are all named "image.png"; give them distinct names
      addFiles(files.map((f, i) => (f.name === "image.png"
        ? new File([f], `paste-${Date.now()}-${i}.png`, { type: f.type }) : f)));
    }
  };

  const onDrop = (e: DragEvent) => {
    e.preventDefault();
    setDragging(false);
    addFiles(Array.from(e.dataTransfer.files));
  };

  const canSend = (input.trim() || attachments.length) && !busy && !uploading && !starting && (!conv || connected);

  const submit = async () => {
    if (!canSend) return;
    const msg = { type: "user_message", text: input.trim(), attachments };
    setInput("");
    setAttachments([]);
    setUploadError("");
    if (conv && connected) {
      send(msg);
      return;
    }
    setStarting(true);
    firstMsgRef.current = msg; // sent as soon as the new conversation's socket opens
    try {
      await ensureConv();
    } catch (e: any) {
      setStarting(false);
      firstMsgRef.current = null;
      setUploadError(`無法建立對話：${e.message}`);
    }
  };

  const onKey = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); submit(); }
  };

  const results = new Map(events.filter((e) => e.type === "tool_result").map((e) => [e.tool_use_id, e]));
  const toolIds = new Set(events.filter((e) => e.type === "tool_use").map((e) => e.id));
  const isEmpty = events.length === 0 && !busy && !starting && !streaming && pending.length === 0;
  const convId = conv?.id ?? 0;

  const composer = (
    <div className={`composer ${dragging ? "dragging" : ""}`}
         onDragOver={(e) => { e.preventDefault(); setDragging(true); }}
         onDragLeave={(e) => { if (!e.currentTarget.contains(e.relatedTarget as Node)) setDragging(false); }}
         onDrop={onDrop}>
      <div className="input-box">
        {(attachments.length > 0 || uploading > 0 || uploadError) && (
          <div className="composer-atts">
            <AttachmentList convId={convId} items={attachments}
                            onRemove={(i) => setAttachments((a) => a.filter((_, j) => j !== i))} />
            {uploading > 0 && <span className="muted small">上傳中…</span>}
            {uploadError && <span className="error small">{uploadError}</span>}
          </div>
        )}
        <textarea ref={textRef} value={input} onChange={(e) => setInput(e.target.value)} onKeyDown={onKey}
                  onPaste={onPaste} rows={isEmpty ? 3 : 2}
                  placeholder={conv && !connected ? "連線中…" : isEmpty ? "今天想做什麼？" : "回覆 VHarness…"} />
        <div className="input-tools">
          <input ref={fileInputRef} type="file" multiple hidden
                 onChange={(e) => { addFiles(Array.from(e.target.files ?? [])); e.target.value = ""; }} />
          <button className="round ghost" title="上傳圖片或文件（也可以拖放或直接貼上）" aria-label="上傳檔案"
                  onClick={() => fileInputRef.current?.click()}>
            <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor"
                 strokeWidth="2" strokeLinecap="round"><path d="M12 5v14M5 12h14" /></svg>
          </button>
          <span className="spacer" />
          {busy ? (
            <button className="round send" title="停止" aria-label="停止" onClick={() => send({ type: "interrupt" })}>
              <svg viewBox="0 0 24 24" width="14" height="14" fill="currentColor"><rect x="5" y="5" width="14" height="14" rx="2" /></svg>
            </button>
          ) : (
            <button className="round send" title="送出（Enter）" aria-label="送出" onClick={submit} disabled={!canSend}>
              <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor"
                   strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round"><path d="M12 19V5M5 12l7-7 7 7" /></svg>
            </button>
          )}
        </div>
      </div>
      {dragging && <div className="drop-hint">放開以上傳檔案</div>}
    </div>
  );

  if (isEmpty) {
    return (
      <div className="chat-wrap">
        <div className="chat welcome">
          <div className="welcome-inner">
            <h1 className="hello"><span className="spark">✻</span>{greeting(username)}</h1>
            {composer}
            <div className="suggestions">
              {SUGGESTIONS.map((s) => (
                <button key={s.label} className="chip"
                        onClick={() => { setInput(s.text); textRef.current?.focus(); }}>{s.label}</button>
              ))}
            </div>
          </div>
        </div>
      </div>
    );
  }

  return (
    <div className="chat-wrap">
      <div className="chat">
        <header className="chat-head">
          <div className="title">{conv?.title ?? "新對話"}</div>
          {conv && <span className={`conn ${connected ? "on" : ""}`} title={connected ? "已連線" : "連線中…"} />}
          <label className="toggle" title="自動允許 Write / Edit，不再逐次詢問">
            <input type="checkbox" checked={autoEdit} disabled={!connected}
                   onChange={(e) => send({ type: "set_auto_edit", on: e.target.checked })} />
            自動允許編輯
          </label>
          {conv && <button onClick={() => setShowFiles(!showFiles)}>{showFiles ? "隱藏檔案" : "檔案"}</button>}
        </header>

        <div className="messages">
          {events.map((ev, i) => {
            switch (ev.type) {
              case "user":
                return (
                  <div key={i} className="msg-user-wrap">
                    {ev.attachments?.length > 0 && <AttachmentList convId={convId} items={ev.attachments} />}
                    {ev.text && <div className="msg user">{ev.text}</div>}
                  </div>
                );
              case "assistant":
                return (
                  <div key={i} className="msg assistant md">
                    <ReactMarkdown remarkPlugins={[remarkGfm]}>{ev.text}</ReactMarkdown>
                  </div>
                );
              case "thinking":
                return (
                  <details key={i} className="thinking"><summary>思考過程</summary><div>{ev.text}</div></details>
                );
              case "tool_use":
                return <ToolCard key={i} ev={ev} result={results.get(ev.id)} />;
              case "tool_result":
                return toolIds.has(ev.tool_use_id) ? null : (
                  <pre key={i} className="code result">{ev.content}</pre>
                );
              case "result":
                return (
                  <div key={i} className={`meta ${ev.is_error ? "err" : ""}`}>
                    {ev.subtype === "success" ? "✓" : `⚠ ${ev.subtype}`} · {ev.num_turns} 輪 ·{" "}
                    {(ev.duration_ms / 1000).toFixed(1)}s · in {ev.input_tokens ?? "?"} / out {ev.output_tokens ?? "?"} tokens
                  </div>
                );
              case "error":
                return <div key={i} className="error">{ev.message}</div>;
              default:
                return null;
            }
          })}
          {streaming && (
            <div className="msg assistant md streaming">
              <ReactMarkdown remarkPlugins={[remarkGfm]}>{streaming}</ReactMarkdown>
            </div>
          )}
          {pending.map((req) => (
            <PermissionCard key={req.request_id} req={req}
              respond={(allow, always) => send({ type: "permission_response", request_id: req.request_id, allow, always })} />
          ))}
          {(starting || (busy && !streaming && pending.length === 0)) && <div className="typing"><span /><span /><span /></div>}
          <div ref={bottomRef} />
        </div>

        {composer}
      </div>
      {showFiles && conv && <Files convId={conv.id} tick={filesTick} onClose={() => setShowFiles(false)} />}
    </div>
  );
}
