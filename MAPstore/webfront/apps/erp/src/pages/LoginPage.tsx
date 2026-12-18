import { useRef, useState } from "react";
import { ArrowRight, Eye, EyeOff, KeyRound, LoaderCircle, LockKeyhole, Mail, Store } from "lucide-react";
import { ApiClientError, decodeJwt } from "@shop/shared";
import { useCommerceAuth as useAuth } from "../commerceAuth";
import { BrandMark } from "../components/BrandMark";
import { inputCls } from "../components/ui";
import { trackEvent } from "../lib/analytics";

function ParcelRoute() {
  return (
    <svg viewBox="0 0 580 390" aria-hidden="true" className="w-full" fill="none" strokeLinejoin="round" strokeLinecap="round">
      <defs>
        <radialGradient id="erp-grid-fade">
          <stop stopColor="white" />
          <stop offset="1" stopColor="white" stopOpacity="0" />
        </radialGradient>
        <mask id="erp-plane">
          <ellipse cx="290" cy="242" rx="290" ry="145" fill="url(#erp-grid-fade)" />
        </mask>
        <pattern id="erp-grid" width="72" height="36" patternUnits="userSpaceOnUse">
          <path d="M0 0 72 36M0 36 72 0" stroke="#5896ed" strokeOpacity=".55" />
        </pattern>
        <linearGradient id="erp-carton" x2="0" y2="1">
          <stop stopColor="#2663c8" />
          <stop offset="1" stopColor="#153972" />
        </linearGradient>
        <g id="erp-box" stroke="#9ac6ff" strokeWidth="1.6">
          <path d="M0 54 108 0 216 54 108 108Z" fill="#417fe2" />
          <path d="M0 54 108 108V228L0 174Z" fill="url(#erp-carton)" />
          <path d="M108 108 216 54V174L108 228Z" fill="#112f60" />
          <path d="M42 33 66 21 174 75V109L162 107 150 121V87Z" stroke="#bbdcff" fill="#79baff" />
          <path d="M42 33 150 87 174 75" />
          <g transform="matrix(1 .5 0 1 16 82)">
            <rect width="61" height="38" rx="3" stroke="none" fill="#e1eeff" />
            <path d="M8 7H29M8 12H21M8 20V31M14 20V31M19 20V31M28 20V31M33 20V31M39 20V31M47 20V31M53 20V31" stroke="#163e7b" />
            <path d="M24 20V31M43 20V31" stroke="#163e7b" strokeWidth="3" />
          </g>
          <path d="M16 166 40 178M16 160 40 172M170 183 200 168M177 171V151L172 161M177 151 182 156M193 163V143L188 153M193 143 198 148" />
        </g>
        <g id="erp-pin">
          <ellipse rx="23" ry="11" stroke="#5de5da" strokeOpacity=".65" />
          <ellipse rx="11" ry="5" fill="#5de5da" fillOpacity=".7" />
          <path d="M0 -5Q-20 -27 -20 -39A20 20 0 0 1 20 -39Q20 -27 0 -5Z" fill="#64e3db" />
          <circle cy="-39" r="8" fill="#153456" />
        </g>
      </defs>
      <path fill="url(#erp-grid)" mask="url(#erp-plane)" d="M0 90H580V390H0Z" />
      <path d="M64 206 206 135Q223 127 238 135L444 238Q461 246 444 255L259 347Q243 355 226 347L105 287" stroke="#669cff" strokeWidth="2" strokeDasharray="5 6" />
      <path d="M64 190C89 39 275 1 420 64S535 223 504 256" stroke="#80aef2" strokeDasharray="3 8" strokeWidth="2" />
      <path d="M398 51 359 14 369 15 431 59 455 66Q472 72 460 78L430 74 379 89 370 86 398 67 371 58 358 61 350 58 360 48 359 35 367 37 376 46Z" fill="#dbeafe" />
      <use href="#erp-pin" x="64" y="206" />
      <use href="#erp-box" transform="translate(360 144) scale(.52)" />
      <use href="#erp-box" x="173" y="85" />
      <use href="#erp-box" transform="translate(99 198) scale(.5)" />
      <use href="#erp-pin" x="475" y="309" />
      <path d="M475 309 418 338Q397 349 375 338L350 326Q334 318 350 310L450 260" stroke="#5de5da" strokeWidth="2" strokeDasharray="5 6" />
      <path d="M139 91V105M132 98H146M521 101V113M515 107H527M302 28V36M298 32H306" stroke="#afd1ff" strokeWidth="2" />
    </svg>
  );
}

const fieldIcon = "pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-dim";
const field = `${inputCls} h-11 pl-10`;
const switchMethod = "rounded text-[13px] font-medium text-accent hover:underline disabled:opacity-60";

export function LoginPage() {
  const { login, loginWithCode, register, sendEmailCode, api } = useAuth();
  const [mode, setMode] = useState<"login" | "register">("login");
  const [loginMethod, setLoginMethod] = useState<"password" | "code">("password");
  const [email, setEmail] = useState("");
  const [pwd, setPwd] = useState("");
  const [showPassword, setShowPassword] = useState(false);
  const [tenantName, setTenantName] = useState("");
  const [code, setCode] = useState("");
  const [codeBusy, setCodeBusy] = useState(false);
  const [codeSent, setCodeSent] = useState(false);
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  const emailField = useRef<HTMLInputElement>(null);
  const codeField = useRef<HTMLInputElement>(null);

  const registering = mode === "register";
  const needsCode = registering || loginMethod === "code";
  const needsPassword = registering || loginMethod === "password";
  const pending = busy || codeBusy;
  const disabled = pending || !email.trim() || (needsPassword && !pwd) || (needsCode && code.length !== 6);
  const codeId = registering ? "erp-code" : "erp-login-code";

  function resetVerification() {
    setErr("");
    setCode("");
    setCodeSent(false);
    setShowPassword(false);
  }

  function changeMode(next: typeof mode) {
    if (pending || next === mode) return;
    setMode(next);
    setPwd("");
    resetVerification();
  }

  function toggleMethod() {
    const next = loginMethod === "code" ? "password" : "code";
    setLoginMethod(next);
    resetVerification();
    // The switch is replaced along with its field. Keep keyboard focus inside the form.
    requestAnimationFrame(() => {
      if (!emailField.current?.validity.valid) emailField.current?.focus();
      else document.getElementById(next === "code" ? codeId : "erp-password")?.focus();
    });
  }

  async function submit() {
    if (disabled) return;
    const e = email.trim();
    setErr("");
    setBusy(true);
    try {
      const response = registering
        ? await register(e, pwd, tenantName.trim() || "我的店铺", code.trim())
        : loginMethod === "password" ? await login(e, pwd) : await loginWithCode(e, code.trim());
      // /erp/analytics tracks merchant activity only.
      if (decodeJwt(response.access_token)?.commerce_admin !== true) trackEvent(api, "login");
    } catch (ex) {
      const msg = ex instanceof ApiClientError ? ex.message : "操作失败，请重试";
      setErr(mode === "login" ? `登录失败：${msg}` : `注册失败：${msg}`);
    } finally {
      setBusy(false);
    }
  }

  async function requestCode() {
    if (pending || !emailField.current?.reportValidity()) return;
    setErr("");
    setCodeBusy(true);
    setCodeSent(false);
    try {
      await sendEmailCode(email.trim());
      setCode("");
      setCodeSent(true);
      codeField.current?.focus();
    } catch (ex) {
      setErr(ex instanceof ApiClientError ? `验证码发送失败：${ex.message}` : "验证码发送失败，请重试");
    } finally {
      setCodeBusy(false);
    }
  }

  return (
    <main className="grid min-h-full min-w-[1024px] grid-cols-2 bg-panel text-text [&_button:focus-visible]:outline [&_button:focus-visible]:outline-2 [&_button:focus-visible]:outline-offset-2 [&_button:focus-visible]:outline-accent">
      <section className="relative flex flex-col justify-center bg-[#11223e] bg-[radial-gradient(ellipse_at_50%_45%,#183c72,transparent_65%)] px-[4vw] py-24 text-white">
        <div className="absolute left-[4vw] top-9 flex items-center gap-3 text-lg font-semibold">
          <BrandMark className="h-9 w-9" />
          MAP · 电商工作台
        </div>
        <div className="mx-auto w-full max-w-[640px] text-center">
          <ParcelRoute />
          <h2 className="mt-5 text-2xl font-semibold tracking-wide">跨境订单与履约管理</h2>
          <p className="mt-3 text-sm leading-6 text-blue-100">管理商品和库存，处理待发货订单，跟踪包裹进度。</p>
        </div>
      </section>

      <section className="flex items-center justify-center px-14 py-8">
        <div className="w-full max-w-[392px]">
          <h1 className="mb-7 text-[30px] font-semibold leading-tight">{registering ? "创建商户账号" : "欢迎回来"}</h1>
          <div className="mb-7 flex rounded-xl bg-surface p-1 text-sm" role="tablist" aria-label="账号入口">
            {(["login", "register"] as const).map((m) => (
              <button
                key={m}
                id={`erp-${m}-tab`}
                type="button"
                role="tab"
                aria-selected={mode === m}
                tabIndex={mode === m ? 0 : -1}
                aria-controls="erp-auth-panel"
                disabled={pending}
                onClick={() => changeMode(m)}
                onKeyDown={(event) => {
                  if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
                  event.preventDefault();
                  const next = event.key === "Home" ? "login" : event.key === "End" ? "register" : registering ? "login" : "register";
                  changeMode(next);
                  document.getElementById(`erp-${next}-tab`)?.focus();
                }}
                className={`flex-1 rounded-lg py-2.5 transition-colors ${mode === m ? "bg-white font-semibold text-accent shadow-sm" : "text-dim hover:text-text"}`}
              >
                {m === "login" ? "登录" : "注册"}
              </button>
            ))}
          </div>
          <div id="erp-auth-panel" role="tabpanel" aria-labelledby={`erp-${mode}-tab`}>
            <form
              className="space-y-5 text-sm"
              aria-busy={pending}
              onSubmit={(event) => { event.preventDefault(); void submit(); }}
              onChange={() => setErr("")}
            >
              <div>
                <label htmlFor="erp-email" className="mb-2 block font-medium">邮箱</label>
                <div className="relative">
                  <Mail className={fieldIcon} size={17} aria-hidden="true" />
                  <input
                    ref={emailField}
                    id="erp-email"
                    type="email"
                    value={email}
                    onChange={(event) => { setEmail(event.target.value); resetVerification(); }}
                    className={field}
                    placeholder="you@example.com"
                    autoComplete="email"
                    readOnly={pending}
                    required
                  />
                </div>
              </div>
              {registering && (
                <div>
                  <label htmlFor="erp-tenant" className="mb-2 block font-medium">店铺名称 <span className="font-normal text-dim">（选填）</span></label>
                  <div className="relative">
                    <Store className={fieldIcon} size={17} aria-hidden="true" />
                    <input id="erp-tenant" value={tenantName} onChange={(event) => setTenantName(event.target.value)}
                      className={field} placeholder="我的店铺" autoComplete="organization" readOnly={busy} />
                  </div>
                </div>
              )}
              {needsCode && (
                <div>
                  <div className="mb-2 flex items-center justify-between">
                    <label htmlFor={codeId} className="font-medium">邮箱验证码</label>
                    {!registering && <button type="button" className={switchMethod} disabled={pending} onClick={toggleMethod}>密码登录</button>}
                  </div>
                  <div className="flex gap-2">
                    <div className="relative min-w-0 flex-1">
                      <KeyRound className={fieldIcon} size={17} aria-hidden="true" />
                      <input
                        ref={codeField}
                        id={codeId}
                        inputMode="numeric"
                        autoComplete="one-time-code"
                        value={code}
                        onPaste={event => {
                          const digits = event.clipboardData.getData("text").replace(/\D/g, "");
                          // Browsers otherwise apply maxLength before filtering separators.
                          if (pending || digits.length !== 6) return;
                          event.preventDefault();
                          setErr("");
                          setCode(digits);
                        }}
                        onChange={(event) => setCode(event.target.value.replace(/\D/g, "").slice(0, 6))}
                        className={field}
                        placeholder="6 位验证码"
                        pattern="[0-9]{6}"
                        maxLength={6}
                        required
                        readOnly={pending}
                        aria-describedby={codeSent ? "erp-code-sent" : undefined}
                      />
                    </div>
                    <button type="button" onClick={requestCode} disabled={pending || !email.trim()}
                      className="min-w-28 rounded-lg border border-accent/20 bg-accent/5 px-4 font-medium text-accent hover:bg-accent/10 disabled:cursor-not-allowed disabled:opacity-60">
                      {codeBusy ? "发送中…" : codeSent ? "重新发送" : "获取验证码"}
                    </button>
                  </div>
                  {codeSent && <p id="erp-code-sent" role="status" className="mt-2 text-xs text-ok">验证码已发送，请检查邮箱。</p>}
                </div>
              )}
              {needsPassword && (
                <div>
                  <div className="mb-2 flex items-center justify-between">
                    <label htmlFor="erp-password" className="font-medium">密码</label>
                    {!registering && <button type="button" className={switchMethod} disabled={pending} onClick={toggleMethod}>验证码登录</button>}
                  </div>
                  <div className="relative">
                    <LockKeyhole className={fieldIcon} size={17} aria-hidden="true" />
                    <input
                      id="erp-password"
                      type={showPassword ? "text" : "password"}
                      value={pwd}
                      onChange={(event) => setPwd(event.target.value)}
                      className={`${field} pr-11`}
                      placeholder={registering ? "设置登录密码" : "请输入密码"}
                      autoComplete={registering ? "new-password" : "current-password"}
                      readOnly={busy}
                      required
                    />
                    <button type="button" className="absolute inset-y-0 right-0 grid w-11 place-items-center rounded-lg text-dim hover:text-accent"
                      onClick={() => setShowPassword(value => !value)} aria-label={showPassword ? "隐藏密码" : "显示密码"}>
                      {showPassword ? <EyeOff size={17} aria-hidden="true" /> : <Eye size={17} aria-hidden="true" />}
                    </button>
                  </div>
                </div>
              )}
              {err && <div role="alert" className="rounded-lg border border-err/20 bg-err/5 px-3 py-2.5 leading-5 text-err">{err}</div>}
              <div className="pt-1">
                <button type="submit" disabled={disabled}
                  className="flex h-11 w-full items-center justify-center gap-2 rounded-lg bg-accent font-semibold text-white transition-colors hover:bg-blue-700 disabled:cursor-not-allowed disabled:bg-accent/65">
                  {busy ? "处理中…" : registering ? "注册并登录" : loginMethod === "code" ? "验证码登录" : "登录"}
                  {busy ? <LoaderCircle size={17} aria-hidden="true" className="motion-safe:animate-spin" /> : <ArrowRight size={17} aria-hidden="true" />}
                </button>
              </div>
            </form>
          </div>
        </div>
      </section>
    </main>
  );
}
