import { useState } from "react";
import { ApiClientError, Button, useAuth } from "@map/shared";

export function LoginPage() {
  const { login, register } = useAuth();
  const [mode, setMode] = useState<"login" | "register">("login");
  const [email, setEmail] = useState("");
  const [pwd, setPwd] = useState("");
  const [tenantName, setTenantName] = useState("");
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);

  async function submit() {
    const e = email.trim();
    if (!e.includes("@")) {
      setErr("请输入有效邮箱地址（含 @）");
      return;
    }
    setErr("");
    setBusy(true);
    try {
      if (mode === "login") await login(e, pwd);
      else await register(e, pwd, tenantName.trim() || "我的店铺");
    } catch (ex) {
      const msg = ex instanceof ApiClientError ? ex.message : "操作失败，请重试";
      setErr(mode === "login" ? `登录失败：${msg}` : `注册失败：${msg}`);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="grid min-h-full place-items-center bg-bg p-8">
      <div className="w-full max-w-sm rounded-2xl border border-border bg-panel p-8">
        <div className="mb-6 flex items-center gap-3">
          <span className="flex h-10 w-10 items-center justify-center rounded-xl bg-accent text-lg font-bold text-white">
            E
          </span>
          <div>
            <h1 className="text-lg font-semibold">MAP · ERP 工作台</h1>
            <p className="text-xs text-dim">一站式跨境电商运营服务</p>
          </div>
        </div>

        <div className="mb-4 flex rounded-lg bg-surface p-1 text-sm">
          {(["login", "register"] as const).map((m) => (
            <button key={m} onClick={() => { setMode(m); setErr(""); }}
              className={`flex-1 rounded-md py-1.5 transition ${
                mode === m ? "bg-accent text-white" : "text-dim hover:text-text"}`}>
              {m === "login" ? "登录" : "注册"}
            </button>
          ))}
        </div>

        <label className="mb-1 block text-xs text-dim">邮箱</label>
        <input
          value={email}
          onChange={(e) => setEmail(e.target.value)}
          className="mb-3 w-full rounded-md border border-border bg-surface px-3 py-2 text-sm outline-none focus:border-accent"
          placeholder="you@example.com"
          autoComplete="email"
        />
        {mode === "register" && (
          <>
            <label className="mb-1 block text-xs text-dim">店铺名称</label>
            <input
              value={tenantName}
              onChange={(e) => setTenantName(e.target.value)}
              className="mb-3 w-full rounded-md border border-border bg-surface px-3 py-2 text-sm outline-none focus:border-accent"
              placeholder="如 我的跨境电商店铺"
            />
          </>
        )}
        <label className="mb-1 block text-xs text-dim">密码</label>
        <input
          type="password"
          value={pwd}
          onChange={(e) => setPwd(e.target.value)}
          onKeyDown={(e) => e.key === "Enter" && submit()}
          className="mb-4 w-full rounded-md border border-border bg-surface px-3 py-2 text-sm outline-none focus:border-accent"
          placeholder="••••••••"
          autoComplete={mode === "login" ? "current-password" : "new-password"}
        />
        {err && <p className="mb-3 text-sm text-err">{err}</p>}
        <Button onClick={submit} disabled={busy || !email.trim() || !pwd} className="w-full">
          {busy ? "处理中…" : mode === "login" ? "登录" : "注册并登录"}
        </Button>
        <p className="mt-3 text-center text-xs text-dim">
          {mode === "login" ? "还没有账号？点击上方「注册」" : "已有账号？点击上方「登录」"}
        </p>
      </div>
    </div>
  );
}
