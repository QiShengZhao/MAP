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
    setErr("");
    setBusy(true);
    try {
      if (mode === "login") await login(email.trim(), pwd);
      else await register(email.trim(), pwd, tenantName.trim() || "我的团队");
    } catch (e) {
      setErr(e instanceof ApiClientError ? e.message : "操作失败，请重试");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="grid min-h-full lg:grid-cols-2">
      {/* 左侧品牌介绍 */}
      <section className="hidden flex-col justify-center gap-6 bg-panel p-16 lg:flex">
        <div className="flex h-12 w-12 items-center justify-center rounded-xl bg-accent text-2xl font-bold text-white">
          M
        </div>
        <p className="text-xs uppercase tracking-widest text-dim">Multi-Agent Platform · Console</p>
        <h1 className="text-4xl font-semibold leading-tight">
          统一管控
          <br />
          智能体运行与风险
        </h1>
        <p className="max-w-md text-dim">
          面向管理员的后台：成员、运行审计、风控规则、计费与沙箱，一处掌控整个租户。
        </p>
        <div className="flex flex-col gap-2 text-sm text-dim">
          <span>· 运行审计与暂停 / 恢复</span>
          <span>· 风控规则与熔断</span>
          <span>· 席位、计费与配置</span>
        </div>
      </section>

      {/* 右侧表单 */}
      <section className="flex items-center justify-center p-8">
        <div className="w-full max-w-sm">
          <p className="text-xs uppercase tracking-widest text-dim">
            {mode === "login" ? "Welcome back" : "Get started"}
          </p>
          <h2 className="mb-6 mt-1 text-2xl font-semibold">
            {mode === "login" ? "登录管理后台" : "创建新租户"}
          </h2>

          <label className="mb-3 block">
            <span className="mb-1 block text-xs text-dim">邮箱</span>
            <input
              type="email"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              placeholder="name@company.com"
              autoComplete="username"
              className="w-full rounded-md border border-border bg-panel px-3 py-2 outline-none focus:border-accent"
            />
          </label>
          <label className="mb-3 block">
            <span className="mb-1 block text-xs text-dim">密码</span>
            <input
              type="password"
              value={pwd}
              onChange={(e) => setPwd(e.target.value)}
              onKeyDown={(e) => e.key === "Enter" && submit()}
              placeholder="输入密码"
              autoComplete={mode === "login" ? "current-password" : "new-password"}
              className="w-full rounded-md border border-border bg-panel px-3 py-2 outline-none focus:border-accent"
            />
          </label>
          {mode === "register" && (
            <label className="mb-3 block">
              <span className="mb-1 block text-xs text-dim">租户名称</span>
              <input
                value={tenantName}
                onChange={(e) => setTenantName(e.target.value)}
                placeholder="我的团队"
                className="w-full rounded-md border border-border bg-panel px-3 py-2 outline-none focus:border-accent"
              />
            </label>
          )}

          {err && <p className="mb-3 text-sm text-err">{err}</p>}

          <Button onClick={submit} disabled={busy} className="w-full justify-center py-2">
            {busy ? "处理中…" : mode === "login" ? "登录" : "创建并登录"}
          </Button>

          <div className="my-5 flex items-center gap-3 text-xs text-dim">
            <span className="h-px flex-1 bg-border" />或<span className="h-px flex-1 bg-border" />
          </div>
          <Button
            variant="ghost"
            onClick={() => {
              setErr("");
              setMode(mode === "login" ? "register" : "login");
            }}
            className="w-full justify-center py-2"
          >
            {mode === "login" ? "创建新租户" : "已有账号？去登录"}
          </Button>
        </div>
      </section>
    </div>
  );
}
