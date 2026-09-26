import { useState } from "react";
import { ApiClientError, Button, useAuth } from "@thor/shared";
import { useI18n } from "../i18n";

export function LoginPage() {
  const { login, register, sendEmailCode } = useAuth();
  const { t } = useI18n();
  const [mode, setMode] = useState<"login" | "register">("login");
  const [email, setEmail] = useState("");
  const [pwd, setPwd] = useState("");
  const [tenantName, setTenantName] = useState("");
  const [emailCode, setEmailCode] = useState("");
  const [codeSent, setCodeSent] = useState(false);
  const [codeBusy, setCodeBusy] = useState(false);
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);

  async function submit() {
    if (mode === "register" && !emailCode.trim()) {
      setErr(t("login.codeRequired"));
      return;
    }
    setErr("");
    setBusy(true);
    try {
      if (mode === "login") await login(email.trim(), pwd);
      else await register(email.trim(), pwd, tenantName.trim() || t("login.tenantPlaceholder"), emailCode.trim());
    } catch (e) {
      setErr(e instanceof ApiClientError ? e.message : t("login.fail"));
    } finally {
      setBusy(false);
    }
  }

  async function requestCode() {
    setErr("");
    setCodeSent(false);
    setCodeBusy(true);
    try {
      await sendEmailCode(email.trim());
      setCodeSent(true);
    } catch (e) {
      setErr(e instanceof ApiClientError ? e.message : t("login.codeSendFailed"));
    } finally {
      setCodeBusy(false);
    }
  }

  return (
    <div className="grid min-h-full lg:grid-cols-2">
      {/* 左侧品牌介绍 */}
      <section className="hidden flex-col justify-center gap-6 bg-gradient-to-br from-cobalt-700 to-cobalt-900 p-16 text-white lg:flex">
        <div className="flex h-12 w-12 items-center justify-center rounded-xl bg-white/15 text-2xl font-bold backdrop-blur">
          M
        </div>
        <p className="text-xs uppercase tracking-widest text-cobalt-100">{t("login.brand")}</p>
        <h1 className="font-serif text-4xl font-semibold leading-tight">
          {t("login.title1")}
          <br />
          {t("login.title2")}
        </h1>
        <p className="max-w-md text-cobalt-50/90">{t("login.copy")}</p>
        <div className="flex flex-col gap-2 text-sm text-cobalt-50/80">
          <span>{t("login.featTrace")}</span>
          <span>{t("login.featIsolation")}</span>
          <span>{t("login.featBudget")}</span>
        </div>
      </section>

      {/* 右侧表单 */}
      <section className="flex items-center justify-center bg-porcelain p-8">
        <div className="w-full max-w-sm">
          <div className="mb-6 flex items-center gap-2 lg:hidden">
            <span className="flex h-9 w-9 items-center justify-center rounded-lg bg-cobalt-600 text-lg font-bold text-white">M</span>
            <b className="font-serif text-lg">MAP</b>
          </div>
          <p className="text-xs uppercase tracking-widest text-ink-faint">
            {mode === "login" ? t("login.welcome") : t("login.getStarted")}
          </p>
          <h2 className="mb-6 mt-1 font-serif text-2xl font-semibold">
            {mode === "login" ? t("login.loginTitle") : t("login.registerTitle")}
          </h2>

          <label className="mb-3 block">
            <span className="mb-1 block text-xs text-ink-dim">{t("login.email")}</span>
            <input
              type="email"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              placeholder={t("login.emailPlaceholder")}
              autoComplete="username"
              className="w-full rounded-md border border-line bg-white px-3 py-2 outline-none focus:border-cobalt-500"
            />
          </label>
          <label className="mb-3 block">
            <span className="mb-1 block text-xs text-ink-dim">{t("login.password")}</span>
            <input
              type="password"
              value={pwd}
              onChange={(e) => setPwd(e.target.value)}
              onKeyDown={(e) => e.key === "Enter" && submit()}
              placeholder={t("login.pwdPlaceholder")}
              autoComplete={mode === "login" ? "current-password" : "new-password"}
              className="w-full rounded-md border border-line bg-white px-3 py-2 outline-none focus:border-cobalt-500"
            />
          </label>
          {mode === "register" && (
            <>
              <label className="mb-3 block">
                <span className="mb-1 block text-xs text-ink-dim">{t("login.tenantName")}</span>
                <input
                  value={tenantName}
                  onChange={(e) => setTenantName(e.target.value)}
                  placeholder={t("login.tenantPlaceholder")}
                  className="w-full rounded-md border border-line bg-white px-3 py-2 outline-none focus:border-cobalt-500"
                />
              </label>
              <label className="mb-2 block">
                <span className="mb-1 block text-xs text-ink-dim">{t("login.emailCode")}</span>
                <input
                  value={emailCode}
                  onChange={(e) => setEmailCode(e.target.value)}
                  autoComplete="one-time-code"
                  inputMode="numeric"
                  className="w-full rounded-md border border-line bg-white px-3 py-2 outline-none focus:border-cobalt-500"
                />
              </label>
              <button type="button" onClick={requestCode} disabled={codeBusy || !email.trim()}
                className="mb-3 min-h-11 text-sm text-cobalt-700 underline disabled:opacity-50">
                {codeBusy ? t("login.codeSending") : t("login.sendCode")}
              </button>
              {codeSent && <p className="mb-3 text-sm text-jade" role="status">{t("login.codeSent")}</p>}
            </>
          )}

          {err && <p className="mb-3 text-sm text-err" role="alert">{err}</p>}

          <Button onClick={submit} disabled={busy} className="w-full justify-center py-2.5">
            {busy ? t("login.busy") : mode === "login" ? t("login.submitLogin") : t("login.submitRegister")}
          </Button>

          <div className="my-5 flex items-center gap-3 text-xs text-ink-faint">
            <span className="h-px flex-1 bg-line" />{t("login.or")}<span className="h-px flex-1 bg-line" />
          </div>
          <Button
            variant="ghost"
            onClick={() => {
              setErr("");
              setMode(mode === "login" ? "register" : "login");
            }}
            className="w-full justify-center py-2.5"
          >
            {mode === "login" ? t("login.switchRegister") : t("login.switchLogin")}
          </Button>
        </div>
      </section>
    </div>
  );
}
