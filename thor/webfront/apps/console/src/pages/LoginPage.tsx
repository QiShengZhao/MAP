import { useState } from "react";
import { ApiClientError, Button, useAuth } from "@thor/shared";

export function LoginPage() {
  const { login, loginWithCode, sendEmailCode } = useAuth();
  const [email, setEmail] = useState("");
  const [pwd, setPwd] = useState("");
  const [method, setMethod] = useState<"password" | "code">("code");
  const [code, setCode] = useState("");
  const [sending, setSending] = useState(false);
  const [sentTo, setSentTo] = useState("");
  async function sendCode() {
    if (!email.trim() || sending) return;
    setSending(true); setErr("");
    try { await sendEmailCode(email.trim()); setSentTo(email.trim()); }
    catch (e) { setErr(e instanceof ApiClientError ? e.message : "验证码发送失败，请重试"); }
    finally { setSending(false); }
  }
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);

  async function submit() {
    setErr("");
    setBusy(true);
    try {
      if (method === "code") await loginWithCode(email.trim(), code.trim());
      else await login(email.trim(), pwd);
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
          <div className="mb-4 flex gap-3" role="group" aria-label="登录方式">
            <button type="button" aria-pressed={method === "code"} onClick={() => { setMethod("code"); setErr(""); }} className={method === "code" ? "text-accent" : "text-dim"}>邮箱验证码</button>
            <button type="button" aria-pressed={method === "password"} onClick={() => { setMethod("password"); setErr(""); }} className={method === "password" ? "text-accent" : "text-dim"}>密码登录</button>
          </div>
          {method === "password" ? <label className="mb-3 block">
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
          : <div className="mb-3"><label htmlFor="admin-login-code" className="mb-1 block text-xs text-dim">邮箱验证码</label><div className="flex gap-2"><input id="admin-login-code" value={code} onChange={e => setCode(e.target.value)} onKeyDown={e => e.key === "Enter" && !busy && submit()} inputMode="numeric" autoComplete="one-time-code" maxLength={6} placeholder="6 位验证码" className="min-w-0 flex-1 rounded-md border border-border bg-panel px-3 py-2"/><Button disabled={sending || !email.trim()} onClick={() => void sendCode()}>{sending ? "发送中…" : "获取验证码"}</Button></div>{sentTo === email.trim() && sentTo && <p role="status" className="mt-2 text-xs text-dim">验证码已发送，请检查邮箱。</p>}</div>}
          {err && <p role="alert" className="mb-3 text-sm text-err">{err}</p>}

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
