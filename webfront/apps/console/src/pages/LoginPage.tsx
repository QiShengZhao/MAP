import { useState } from "react";
import { ApiClientError, Button, useAuth } from "@map/shared";

export function LoginPage() {
  const { login } = useAuth();
  const [email, setEmail] = useState("");
  const [pwd, setPwd] = useState("");
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);

  async function submit() {
    setErr("");
    setBusy(true);
    try {
      await login(email.trim(), pwd);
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
        <p className="text-xs uppercase tracking-widest text-dim">Platform Governance · Console</p>
        <h1 className="text-4xl font-semibold leading-tight">
          统一监管
          <br />
          平台与电商经营
        </h1>
        <p className="max-w-md text-dim">
          面向平台管理员：商家准入、交易与结算、支付通道、平台审计和服务健康，一处掌控。
        </p>
        <div className="flex flex-col gap-2 text-sm text-dim">
          <span>· 商家与店铺监管</span>
          <span>· 支付、结算与提现审核</span>
          <span>· 平台审计与服务健康</span>
        </div>
      </section>

      {/* 右侧表单 */}
      <section className="flex items-center justify-center p-8">
        <div className="w-full max-w-sm">
          <p className="text-xs uppercase tracking-widest text-dim">
            Platform administrator
          </p>
          <h2 className="mb-6 mt-1 text-2xl font-semibold">
            登录平台管理后台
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
              autoComplete="current-password"
              className="w-full rounded-md border border-border bg-panel px-3 py-2 outline-none focus:border-accent"
            />
          </label>
          {err && <p className="mb-3 text-sm text-err">{err}</p>}

          <Button onClick={submit} disabled={busy} className="w-full justify-center py-2">
            {busy ? "处理中…" : "登录"}
          </Button>
          <p className="mt-5 text-center text-xs leading-5 text-dim">
            此入口仅供已授权的平台管理员使用。普通用户与商家请从对应产品入口登录。
          </p>
        </div>
      </section>
    </div>
  );
}
