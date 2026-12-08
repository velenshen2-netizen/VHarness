import { FormEvent, useState } from "react";
import { api, setToken, User } from "./api";

export default function Login({ onLogin }: { onLogin: (u: User) => void }) {
  const [mode, setMode] = useState<"login" | "register">("login");
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError("");
    try {
      const r = await api<{ token: string; user: User }>(`/auth/${mode}`, { body: { username, password } });
      setToken(r.token);
      onLogin(r.user);
    } catch (err: any) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="center">
      <form className="card login" onSubmit={submit}>
        <h1>VHarness</h1>
        <p className="muted">本地 coding agent · Gemma 4</p>
        <label>帳號<input value={username} onChange={(e) => setUsername(e.target.value)} autoFocus required /></label>
        <label>密碼<input type="password" value={password} onChange={(e) => setPassword(e.target.value)} required /></label>
        {error && <div className="error">{error}</div>}
        <button className="primary block" disabled={busy}>{mode === "login" ? "登入" : "註冊"}</button>
        <button type="button" className="link" onClick={() => setMode(mode === "login" ? "register" : "login")}>
          {mode === "login" ? "沒有帳號？註冊" : "已有帳號？登入"}
        </button>
      </form>
    </div>
  );
}
