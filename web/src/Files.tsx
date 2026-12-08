import { useEffect, useState } from "react";
import { api, fmtSize, rawUrl } from "./api";

type F = { path: string; dir: boolean; size: number };
const MAX_VIEW = 1_000_000; // larger files open in a new tab instead

export default function Files({ convId, tick, onClose }: { convId: number; tick: number; onClose: () => void }) {
  const [files, setFiles] = useState<F[]>([]);
  const [open, setOpen] = useState<{ path: string; content: string } | null>(null);
  const [error, setError] = useState("");

  const load = () =>
    api<{ files: F[] }>(`/conversations/${convId}/files`).then((r) => setFiles(r.files)).catch((e) => setError(e.message));

  useEffect(() => { load(); }, [convId, tick]);

  const view = async (f: F) => {
    if (f.size > MAX_VIEW) return window.open(rawUrl(convId, f.path), "_blank");
    try {
      const res = await fetch(rawUrl(convId, f.path));
      if (!res.ok) throw new Error(`無法開啟檔案 (${res.status})`);
      setOpen({ path: f.path, content: await res.text() });
    } catch (e: any) {
      setError(e.message);
    }
  };

  return (
    <aside className="files">
      <div className="files-head">
        <b>📁 工作目錄</b>
        <button className="icon" onClick={load} title="重新整理">⟳</button>
        <button className="icon" onClick={onClose} title="關閉">×</button>
      </div>
      {error && <div className="error small">{error}</div>}
      {open ? (
        <div className="file-view">
          <div>
            <button className="link" onClick={() => setOpen(null)}>← 返回</button> <code>{open.path}</code>
          </div>
          <pre className="code">{open.content}</pre>
        </div>
      ) : (
        <ul className="tree">
          {files.length === 0 && <li className="muted small">（空）</li>}
          {files.map((f) => {
            const parts = f.path.split("/");
            return (
              <li key={f.path} style={{ paddingLeft: 8 + (parts.length - 1) * 14 }}
                  className={f.dir ? "dir" : "file"} onClick={() => !f.dir && view(f)}>
                {f.dir ? "▸ " : ""}{parts[parts.length - 1]}
                {!f.dir && <span className="muted small"> {fmtSize(f.size)}</span>}
              </li>
            );
          })}
        </ul>
      )}
    </aside>
  );
}
