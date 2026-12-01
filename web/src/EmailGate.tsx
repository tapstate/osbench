import { FormEvent, useEffect, useRef, useState } from "react";
import { useLang } from "./i18n";

// The e-mail gate (server/osbench/gate.py). After a few questions the server refuses further runs with
// code "email_required"; this popup asks for an address, then, when the server mails codes, for the code,
// and calls onVerified once the server has set the pass cookie. The server keeps the count, so this is only the form.

type Err = { code: string; message: string; retry_s?: number; attempts_left?: number };

async function post(path: string, body: unknown): Promise<{ ok: true; email?: string; verified?: boolean } | Err> {
  try {
    const r = await fetch(path, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body) });
    const data = await r.json().catch(() => ({}));
    if (r.ok) return data;
    return { code: data.code ?? "error", message: data.message ?? "", retry_s: data.retry_s, attempts_left: data.attempts_left };
  } catch {
    return { code: "network", message: "" };
  }
}

const isErr = (x: unknown): x is Err => !!x && typeof (x as Err).code === "string";

/** verify: the server mails a code to check the address; without it, the address is only recorded. */
export default function EmailGate({ after, verify, onVerified, onClose }: { after: number; verify: boolean; onVerified: () => void; onClose: () => void }) {
  const { lang, t } = useLang();
  const [step, setStep] = useState<"email" | "code">("email");
  const [email, setEmail] = useState("");
  const [code, setCode] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [sentAgain, setSentAgain] = useState(false);
  const input = useRef<HTMLInputElement>(null);

  useEffect(() => {
    input.current?.focus();
  }, [step]);
  useEffect(() => {
    const esc = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", esc);
    return () => window.removeEventListener("keydown", esc);
  }, [onClose]);

  const message = (e: Err): string => {
    switch (e.code) {
      case "invalid_email": return t("Please enter a valid e-mail address.");
      case "too_soon": return t("A code was just sent. Please wait {n} seconds before asking for another.", { n: e.retry_s ?? 60 });
      case "too_many": return t("Too many codes were asked for. Please try again later.");
      case "mail_failed": return t("The e-mail could not be sent. Please check the address or try again later.");
      case "wrong_code": return e.attempts_left
        ? t("That code is not right. {n} tries left.", { n: e.attempts_left })
        : t("That code is not right. Please ask for a new one.");
      case "expired": return t("The code has expired. Please ask for a new one.");
      case "network": return t("Could not reach the server. Please try again.");
      default: return e.message || t("Something went wrong. Please try again.");
    }
  };

  const send = async (again = false) => {
    setBusy(true);
    setError(null);
    setSentAgain(false);
    const r = await post("/api/verify/start", { email, lang });
    setBusy(false);
    if (isErr(r)) return setError(message(r));
    if (r.verified) return onVerified();
    if (r.email) setEmail(r.email);
    setCode("");
    setStep("code");
    setSentAgain(again);
  };

  const check = async () => {
    setBusy(true);
    setError(null);
    const r = await post("/api/verify/check", { email, code });
    setBusy(false);
    if (isErr(r)) return setError(message(r));
    onVerified();
  };

  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (busy) return;
    if (step === "email") send();
    else check();
  };

  return (
    <div className="gate-back" onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <form className="gate" role="dialog" aria-modal="true" aria-labelledby="gate-title" onSubmit={submit} noValidate>
        <button type="button" className="gate-x" aria-label={t("Close")} onClick={onClose}>×</button>
        {step === "email" ? (
          <>
            <h2 id="gate-title">{t("Keep asking questions")}</h2>
            <p>{verify
              ? t("You have tried {n} questions. Enter your e-mail address to keep going. We will send you a code to confirm it.", { n: after })
              : t("You have tried {n} questions. Enter your e-mail address to keep going.", { n: after })}</p>
            <label className="gate-label" htmlFor="gate-email">{t("E-mail address")}</label>
            <input ref={input} id="gate-email" className="gate-input" type="email" autoComplete="email" inputMode="email"
              required maxLength={254} value={email} onChange={(e) => setEmail(e.target.value)} placeholder="name@company.com" />
          </>
        ) : (
          <>
            <h2 id="gate-title">{t("Enter the code")}</h2>
            <p>{sentAgain ? t("We sent a new 6-digit code to {email}.", { email }) : t("We sent a 6-digit code to {email}. It expires in 10 minutes.", { email })}</p>
            <label className="gate-label" htmlFor="gate-code">{t("Verification code")}</label>
            <input ref={input} id="gate-code" className="gate-input gate-code" type="text" autoComplete="one-time-code"
              inputMode="numeric" pattern="[0-9 ]*" maxLength={7} value={code}
              onChange={(e) => setCode(e.target.value.replace(/[^0-9]/g, "").slice(0, 6))} placeholder="000000" />
          </>
        )}
        {error && <div className="gate-err" role="alert">{error}</div>}
        <button className="sendbtn gate-go" type="submit"
          disabled={busy || (step === "email" ? !email.trim() : code.length !== 6)}>
          {busy ? t("Please wait…") : step === "email" ? (verify ? t("Send code") : t("Continue")) : t("Verify and continue")}
        </button>
        {step === "code" && (
          <div className="gate-more">
            <button type="button" className="linkbtn" disabled={busy} onClick={() => send(true)}>{t("Send a new code")}</button>
            <button type="button" className="linkbtn" disabled={busy} onClick={() => { setStep("email"); setError(null); }}>{t("Use a different address")}</button>
          </div>
        )}
      </form>
    </div>
  );
}
