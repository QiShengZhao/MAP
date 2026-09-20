import { useState } from "react";
import { ApiClientError, Button } from "@shop/shared";
import { useCommerceAuth as useAuth } from "../commerceAuth";
import { inputCls } from "../components/ui";
import { trackEvent } from "../lib/analytics";

export function LoginPage() {
  const { login, loginWithCode, register, sendEmailCode, api } = useAuth();
  const [mode, setMode] = useState<"login" | "register">("login");
  const [loginMethod, setLoginMethod] = useState<"password" | "code">("password");
  const [email, setEmail] = useState("");
  const [pwd, setPwd] = useState("");
  const [tenantName, setTenantName] = useState("");
  const [code, setCode] = useState("");
  const [codeBusy, setCodeBusy] = useState(false);
  const [codeSent, setCodeSent] = useState(false);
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
      if (mode === "login" && loginMethod === "password") await login(e, pwd);
      else if (mode === "login") await loginWithCode(e, code.trim());
      else await register(e, pwd, tenantName.trim() || "我的店铺", code.trim());
      trackEvent(api, "login");
    } catch (ex) {
      const msg = ex instanceof ApiClientError ? ex.message : "操作失败，请重试";
      setErr(mode === "login" ? `登录失败：${msg}` : `注册失败：${msg}`);
    } finally {
      setBusy(false);
    }
  }

  async function requestCode() {
    const e = email.trim();
    if (!e.includes("@")) {
      setErr("请先输入有效邮箱地址");
      return;
    }
    setErr("");
    setCodeBusy(true);
    try {
      await sendEmailCode(e);
      setCodeSent(true);
    } catch (ex) {
      setErr(ex instanceof ApiClientError ? `验证码发送失败：${ex.message}` : "验证码发送失败，请重试");
    } finally {
      setCodeBusy(false);
    }
  }

  return (
    <main className="relative min-h-full overflow-hidden bg-[#f3f6fb] px-5 py-8 sm:px-8">
      <div className="pointer-events-none absolute inset-0" aria-hidden="true">
        <div className="absolute -left-32 -top-32 h-96 w-96 rounded-full bg-accent/10 blur-3xl" />
        <div className="absolute -bottom-40 right-0 h-[30rem] w-[30rem] rounded-full bg-cyan-300/10 blur-3xl" />
      </div>
      <div className="relative mx-auto grid min-h-[calc(100vh-4rem)] w-full max-w-6xl overflow-hidden rounded-[28px] border border-white/80 bg-white shadow-[0_24px_80px_rgba(35,52,85,.12)] lg:grid-cols-[1.15fr_.85fr]">
        <section className="relative hidden overflow-hidden bg-[#102a56] p-12 text-white lg:flex lg:flex-col">
          <div className="absolute -right-16 top-24 h-56 w-56 rounded-full border border-white/10" aria-hidden="true" />
          <div className="absolute -right-2 top-40 h-56 w-56 rounded-full border border-white/10" aria-hidden="true" />
          <div className="flex items-center gap-3">
            <span className="flex h-11 w-11 items-center justify-center rounded-xl bg-white text-lg font-bold text-[#102a56]">MAP</span>
            <div><p className="font-semibold">MAP · 电商工作台</p><p className="text-xs text-blue-100/75">跨境经营操作系统</p></div>
          </div>
          <div className="my-auto max-w-lg py-12">
            <p className="mb-4 text-sm font-medium tracking-[.18em] text-blue-200">从订单到交付，一处协同</p>
            <h1 className="text-4xl font-semibold leading-[1.18] tracking-tight">把复杂的跨境经营，变成清晰的下一步。</h1>
            <p className="mt-5 max-w-md text-base leading-7 text-blue-100/80">统一管理商品、订单、支付、库存、国际物流与九类外贸单据，异常优先呈现，关键动作全程留痕。</p>
          </div>
          <div className="grid grid-cols-3 gap-3 border-t border-white/10 pt-6 text-sm">
            <div><b className="block text-lg">6</b><span className="text-blue-100/65">经营域</span></div>
            <div><b className="block text-lg">9</b><span className="text-blue-100/65">外贸单据</span></div>
            <div><b className="block text-lg">1</b><span className="text-blue-100/65">统一工作台</span></div>
          </div>
        </section>

        <section className="flex items-center justify-center px-6 py-10 sm:px-12 lg:px-16">
          <div className="w-full max-w-md">
            <div className="mb-8 flex items-center gap-3 lg:hidden">
              <span className="flex h-11 w-11 items-center justify-center rounded-xl bg-accent text-sm font-bold text-white">MAP</span>
              <span className="font-semibold">MAP · 电商工作台</span>
            </div>
            <div className="mb-7">
              <p className="text-sm font-medium text-accent">商家经营中心</p>
              <h2 className="mt-2 text-3xl font-semibold tracking-tight">{mode === "login" ? "欢迎回来" : "创建你的店铺"}</h2>
              <p className="mt-2 text-sm leading-6 text-dim">{mode === "login" ? "登录后继续处理订单、履约与经营异常。" : "几分钟完成设置，开始管理你的跨境业务。"}</p>
            </div>

        <div className="mb-6 flex rounded-xl bg-surface p-1 text-sm" role="tablist" aria-label="账号入口">
          {(["login", "register"] as const).map((m) => (
            <button key={m} id={`erp-${m}-tab`} type="button" role="tab" aria-selected={mode === m} aria-controls="erp-auth-panel" onClick={() => { setMode(m); setErr(""); setCode(""); setCodeSent(false); }}
              className={`flex-1 rounded-lg py-2 transition ${mode === m ? "bg-white font-medium text-text shadow-sm" : "text-dim hover:text-text"}`}>
              {m === "login" ? "登录" : "注册"}
            </button>
          ))}
        </div>

        <div id="erp-auth-panel" role="tabpanel" aria-labelledby={`erp-${mode}-tab`}>
        {mode === "login" && (
          <div className="mb-5 flex gap-1 border-b border-border text-sm" aria-label="登录方式">
            {(["password", "code"] as const).map((method) => (
              <button key={method} type="button" aria-pressed={loginMethod === method}
                onClick={() => { setLoginMethod(method); setErr(""); setCode(""); setCodeSent(false); }}
                className={`relative px-3 pb-2 ${loginMethod === method ? "font-medium text-accent after:absolute after:inset-x-0 after:-bottom-px after:h-0.5 after:bg-accent" : "text-dim hover:text-text"}`}>
                {method === "password" ? "密码登录" : "验证码登录"}
              </button>
            ))}
          </div>
        )}
        <label htmlFor="erp-email" className="mb-1.5 block text-sm font-medium">邮箱</label>
        <input
          id="erp-email"
          type="email"
          value={email}
          onChange={(e) => setEmail(e.target.value)}
          className={`mb-4 h-11 ${inputCls}`}
          placeholder="you@example.com"
          autoComplete="email"
          required
        />
        {mode === "register" && (
          <>
            <label htmlFor="erp-tenant" className="mb-1.5 block text-sm font-medium">店铺名称</label>
            <input
              id="erp-tenant"
              value={tenantName}
              onChange={(e) => setTenantName(e.target.value)}
              className={`mb-4 h-11 ${inputCls}`}
              placeholder="如 我的跨境电商店铺"
              autoComplete="organization"
            />
            <label htmlFor="erp-code" className="mb-1.5 block text-sm font-medium">邮箱验证码</label>
            <div className="mb-4 flex gap-2">
              <input
                id="erp-code"
                inputMode="numeric"
                autoComplete="one-time-code"
                value={code}
                onChange={(event) => setCode(event.target.value.replace(/\D/g, "").slice(0, 6))}
                className={`h-11 min-w-0 flex-1 ${inputCls}`}
                placeholder="6 位验证码"
                pattern="[0-9]{6}"
                maxLength={6}
                required
                aria-describedby={codeSent ? "erp-code-sent" : undefined}
              />
              <Button type="button" variant="ghost" onClick={requestCode} disabled={codeBusy} className="h-11 shrink-0 rounded-xl px-4">
                {codeBusy ? "发送中…" : codeSent ? "重新发送" : "获取验证码"}
              </Button>
            </div>
            {codeSent && <p id="erp-code-sent" role="status" className="-mt-2 mb-4 text-xs text-ok">验证码已发送，请检查邮箱。</p>}
          </>
        )}
        {mode === "login" && loginMethod === "code" && (
          <>
            <label htmlFor="erp-login-code" className="mb-1.5 block text-sm font-medium">邮箱验证码</label>
            <div className="mb-4 flex gap-2">
              <input id="erp-login-code" inputMode="numeric" autoComplete="one-time-code" value={code}
                onChange={(event) => setCode(event.target.value.replace(/\D/g, "").slice(0, 6))}
                className={`h-11 min-w-0 flex-1 ${inputCls}`} placeholder="6 位验证码"
                pattern="[0-9]{6}" maxLength={6} required aria-describedby={codeSent ? "erp-login-code-sent" : undefined} />
              <Button type="button" variant="ghost" onClick={requestCode} disabled={codeBusy} className="h-11 shrink-0 rounded-xl px-4">
                {codeBusy ? "发送中…" : codeSent ? "重新发送" : "获取验证码"}
              </Button>
            </div>
            {codeSent && <p id="erp-login-code-sent" role="status" className="-mt-2 mb-4 text-xs text-ok">验证码已发送，请检查邮箱。</p>}
          </>
        )}
        {(mode === "register" || loginMethod === "password") && <>
        <label htmlFor="erp-password" className="mb-1.5 block text-sm font-medium">密码</label>
        <input
          id="erp-password"
          type="password"
          value={pwd}
          onChange={(e) => setPwd(e.target.value)}
          onKeyDown={(e) => e.key === "Enter" && submit()}
          className={`mb-5 h-11 ${inputCls}`}
          placeholder="••••••••"
          autoComplete={mode === "login" ? "current-password" : "new-password"}
          required
        />
        </>}
        {err && <div role="alert" className="mb-4 rounded-xl border border-err/20 bg-err/5 px-3 py-2.5 text-sm leading-5 text-err">{err}</div>}
        <Button onClick={submit} disabled={busy || !email.trim() || ((mode === "register" || loginMethod === "password") && !pwd) || ((mode === "register" || loginMethod === "code") && code.length !== 6)} className="h-11 w-full justify-center rounded-xl">
          {busy ? "处理中…" : mode === "register" ? "注册并登录" : loginMethod === "code" ? "验证码登录" : "登录"}
        </Button>
        <p className="mt-4 text-center text-xs text-dim">
          {mode === "login" ? "还没有账号？点击上方「注册」" : "已有账号？点击上方「登录」"}
        </p>
        </div>
          </div>
        </section>
      </div>
    </main>
  );
}
