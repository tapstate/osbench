"""The e-mail gate: after a few demo questions, a visitor proves an e-mail address before running more.

  - Every run a visitor starts (live, instant replay or their own question) is counted. Once they have
    started OSB_EMAIL_GATE_AFTER runs (default 3), the server refuses further runs with code
    "email_required" until they give an address. The count is kept on the server and keyed two ways,
    by a long-lived visitor cookie and by a salted hash of the address, so clearing cookies or
    changing address alone does not reset it.
  - Without a mailer (OSB_MAIL unset, the default for now), no mail is sent: the address and the
    notice for OSB_NOTIFY_EMAIL are appended as one JSON line to OSB_EMAIL_LOG (default
    server/var/emails.log), and the visitor continues at once with a pass cookie.
  - With a mailer (OSB_MAIL=ses from OSB_MAIL_FROM, or OSB_MAIL=log for development), the address is
    verified: the server mails a 6-digit code and the page posts it back. A correct code sets the pass
    cookie. Codes expire after 10 minutes and allow 5 attempts. Each code sent also mails a notice to
    OSB_NOTIFY_EMAIL (who is testing), without the code.
  - Either way, submissions are rate-limited per address and per visitor, and the server looks the
    pass cookie up on every run.

Codes are stored only as salted hashes. Addresses are stored, because knowing who tests the demo is the
point of the gate.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import sqlite3
import threading
import time
from pathlib import Path

log = logging.getLogger("osbench.gate")

VISITOR_COOKIE = "osb_v"
PASS_COOKIE = "osb_pass"
CODE_TTL_S = 600
CODE_ATTEMPTS = 5
RESEND_S = 60                 # one code per address per minute
SENDS_PER_EMAIL_DAY = 5
SENDS_PER_VISITOR_HOUR = 5
EMAIL_RE = re.compile(r"^[^@\s<>\",;]{1,64}@[A-Za-z0-9](?:[A-Za-z0-9-]{0,62}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,62}[A-Za-z0-9])?)+$")


class GateError(Exception):
    def __init__(self, code: str, message: str, status: int = 400, **extra):
        super().__init__(message)
        self.code, self.message, self.status, self.extra = code, message, status, extra


def normalize(email: str) -> str:
    e = (email or "").strip()
    if len(e) > 254 or not EMAIL_RE.match(e):
        raise GateError("invalid_email", "Please enter a valid e-mail address.")
    local, domain = e.rsplit("@", 1)
    return f"{local}@{domain.lower()}"


# The mail the visitor receives, in the page language.
MAIL = {
    "en": ("Your OSBench verification code: {code}",
           "Your verification code for the OSBench demo is:\n\n    {code}\n\nIt expires in 10 minutes. "
           "If you did not ask for it, you can ignore this e-mail.\n\nOSBench\nhttps://osbench.tapstate.com\n"),
    "ja": ("OSBench の確認コード：{code}",
           "OSBench デモの確認コードは次のとおりです。\n\n    {code}\n\n有効期限は10分です。"
           "お心当たりがない場合は、このメールを無視してください。\n\nOSBench\nhttps://osbench.tapstate.com\n"),
    "zh": ("您的 OSBench 验证码：{code}",
           "您的 OSBench 演示验证码是：\n\n    {code}\n\n验证码10分钟内有效。如果这不是您本人的操作，请忽略此邮件。"
           "\n\nOSBench\nhttps://osbench.tapstate.com\n"),
}


class Mailer:
    name = "none"

    def send(self, to: str, subject: str, body: str) -> None:
        raise NotImplementedError


class LogMailer(Mailer):
    """Development only: writes the mail to the server log instead of sending it."""
    name = "log"

    def __init__(self):
        self.sent: list[tuple[str, str, str]] = []

    def send(self, to, subject, body):
        self.sent.append((to, subject, body))
        log.warning("mail to %s: %s\n%s", to, subject, body)


class SesMailer(Mailer):
    """Amazon SES (v2 API) with credentials from the usual AWS chain: the instance role on the VM."""
    name = "ses"

    def __init__(self, sender: str, region: str | None = None, config_set: str | None = None):
        import boto3
        self.sender = sender
        self.config_set = config_set
        self.client = boto3.client("sesv2", region_name=region or os.environ.get("AWS_REGION") or "ap-southeast-1")

    def send(self, to, subject, body):
        args = {"FromEmailAddress": self.sender, "Destination": {"ToAddresses": [to]},
                "Content": {"Simple": {"Subject": {"Data": subject, "Charset": "UTF-8"},
                                       "Body": {"Text": {"Data": body, "Charset": "UTF-8"}}}}}
        if self.config_set:
            args["ConfigurationSetName"] = self.config_set
        self.client.send_email(**args)


class Gate:
    def __init__(self, path: str | Path, mailer: Mailer | None, after: int = 3, notify: str | None = None,
                 salt: str | None = None, email_log: str | Path | None = None):
        self.after = after
        self.mailer = mailer
        self.email_log = Path(email_log) if email_log else None
        self.notify = notify
        self.salt = salt or os.urandom(16).hex()
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        self.lock = threading.Lock()
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS gate_runs (run_id TEXT PRIMARY KEY, vid TEXT, ipkey TEXT, at REAL);
            CREATE INDEX IF NOT EXISTS gate_runs_vid ON gate_runs(vid);
            CREATE INDEX IF NOT EXISTS gate_runs_ip ON gate_runs(ipkey);
            CREATE TABLE IF NOT EXISTS gate_codes (email TEXT, code_hash TEXT, expires REAL, attempts INTEGER,
                                                   vid TEXT, ipkey TEXT, lang TEXT, at REAL);
            CREATE INDEX IF NOT EXISTS gate_codes_email ON gate_codes(email);
            CREATE TABLE IF NOT EXISTS gate_passes (token_hash TEXT PRIMARY KEY, email TEXT, vid TEXT, at REAL);""")

    @classmethod
    def from_env(cls, data_dir: Path) -> "Gate":
        env = os.environ.get
        kind = (env("OSB_MAIL") or "").lower()
        mailer: Mailer | None = None
        if kind == "ses":
            sender = env("OSB_MAIL_FROM")
            if not sender:
                log.error("OSB_MAIL=ses needs OSB_MAIL_FROM; the e-mail gate is off")
            else:
                mailer = SesMailer(sender, env("OSB_MAIL_REGION"), env("OSB_MAIL_CONFIG_SET") or None)
        elif kind == "log":
            mailer = LogMailer()
        elif kind not in ("", "off", "none", "file"):
            log.error("unknown OSB_MAIL=%r; no mail is sent", kind)
        var = data_dir.parent / "var"
        return cls(env("OSB_GATE_DB", str(var / "gate.db")), mailer,
                   after=int(env("OSB_EMAIL_GATE_AFTER", "3")), notify=env("OSB_NOTIFY_EMAIL") or None,
                   salt=env("OSB_VISITOR_SALT") or None, email_log=env("OSB_EMAIL_LOG", str(var / "emails.log")))

    @property
    def enabled(self) -> bool:
        return self.after > 0 and (self.mailer is not None or self.email_log is not None)

    @property
    def verify(self) -> bool:
        """Whether an address is checked with a mailed code, or only recorded."""
        return self.mailer is not None

    def _h(self, s: str) -> str:
        return hashlib.sha256(f"{self.salt}|{s}".encode()).hexdigest()[:24]

    def ipkey(self, ip: str) -> str:
        return self._h(f"ip|{ip}")

    # --- counting -----------------------------------------------------------------------------

    def used(self, vid: str | None, ip: str) -> int:
        with self.lock:
            (by_ip,) = self.db.execute("SELECT COUNT(*) FROM gate_runs WHERE ipkey = ?", (self.ipkey(ip),)).fetchone()
            by_vid = 0
            if vid:
                (by_vid,) = self.db.execute("SELECT COUNT(*) FROM gate_runs WHERE vid = ?", (vid,)).fetchone()
        return max(int(by_ip), int(by_vid))

    def record(self, run_id: str, vid: str | None, ip: str) -> None:
        with self.lock:
            self.db.execute("INSERT OR IGNORE INTO gate_runs VALUES (?, ?, ?, ?)", (run_id, vid, self.ipkey(ip), time.time()))

    def verified(self, token: str | None) -> str | None:
        """The verified address behind a pass cookie, or None."""
        if not token:
            return None
        with self.lock:
            row = self.db.execute("SELECT email FROM gate_passes WHERE token_hash = ?", (self._h(f"pass|{token}"),)).fetchone()
        return row[0] if row else None

    def required(self, vid: str | None, ip: str, token: str | None) -> bool:
        return self.enabled and not self.verified(token) and self.used(vid, ip) >= self.after

    def status(self, vid: str | None, ip: str, token: str | None) -> dict:
        email = self.verified(token)
        used = self.used(vid, ip) if self.enabled else 0
        return {"enabled": self.enabled, "after": self.after, "verify": self.verify, "used": used, "verified": email is not None,
                "required": self.enabled and email is None and used >= self.after}

    # --- verifying ----------------------------------------------------------------------------

    def submit(self, email: str, vid: str | None, ip: str, lang: str = "en") -> dict:
        """The page's address. With a mailer, sends a code: {"email", "verified": False}. Without one,
        records the address and lets the visitor on: {"email", "verified": True, "token"}."""
        if self.verify:
            return {"email": self.send_code(email, vid, ip, lang), "verified": False}
        if not self.enabled:
            raise GateError("gate_off", "E-mail verification is not needed on this server.", 404)
        email = normalize(email)
        now = time.time()
        self._limit(email, vid, self.ipkey(ip), now)
        when = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now))
        line = {"at": when, "email": email, "questions_run": self.used(vid, ip), "lang": lang,
                "notify": self.notify, "notice": f"OSBench: {email} is testing the demo" if self.notify else None}
        try:
            self.email_log.parent.mkdir(parents=True, exist_ok=True)
            with self.lock, open(self.email_log, "a", encoding="utf-8") as f:
                f.write(json.dumps(line, ensure_ascii=False) + "\n")
        except OSError:
            log.exception("writing the e-mail log failed")
        log.info("tester %s", email)
        with self.lock:
            self.db.execute("INSERT INTO gate_codes VALUES (?, '', 0, 0, ?, ?, ?, ?)", (email, vid, self.ipkey(ip), lang, now))
        return {"email": email, "verified": True, "token": self._pass(email, vid, now)}

    def _pass(self, email: str, vid: str | None, now: float) -> str:
        token = secrets.token_urlsafe(24)
        with self.lock:
            self.db.execute("INSERT INTO gate_passes VALUES (?, ?, ?, ?)", (self._h(f"pass|{token}"), email, vid, now))
        return token

    def _limit(self, email: str, vid: str | None, ipk: str, now: float) -> None:
        with self.lock:
            (last,) = self.db.execute("SELECT MAX(at) FROM gate_codes WHERE email = ?", (email,)).fetchone()
            (per_email,) = self.db.execute("SELECT COUNT(*) FROM gate_codes WHERE email = ? AND at > ?",
                                           (email, now - 86400)).fetchone()
            (per_visitor,) = self.db.execute("SELECT COUNT(*) FROM gate_codes WHERE (ipkey = ? OR vid = ?) AND at > ?",
                                             (ipk, vid or "", now - 3600)).fetchone()
        if last and now - last < RESEND_S:
            raise GateError("too_soon", "A code was just sent. Please wait a minute before asking for another.", 429,
                            retry_s=int(RESEND_S - (now - last)) + 1)
        if per_email >= SENDS_PER_EMAIL_DAY or per_visitor >= SENDS_PER_VISITOR_HOUR:
            raise GateError("too_many", "Too many codes were asked for. Please try again later.", 429)

    def send_code(self, email: str, vid: str | None, ip: str, lang: str = "en") -> str:
        if not self.verify:
            raise GateError("gate_off", "E-mail verification is not needed on this server.", 404)
        email = normalize(email)
        now = time.time()
        ipk = self.ipkey(ip)
        self._limit(email, vid, ipk, now)
        code = f"{secrets.randbelow(1_000_000):06d}"
        subject, body = MAIL.get(lang, MAIL["en"])
        try:
            self.mailer.send(email, subject.format(code=code), body.format(code=code))
        except Exception:
            log.exception("sending the verification code failed")
            raise GateError("mail_failed", "The e-mail could not be sent. Please check the address or try again later.", 502)
        with self.lock:
            self.db.execute("INSERT INTO gate_codes VALUES (?, ?, ?, 0, ?, ?, ?, ?)",
                            (email, self._h(f"code|{email}|{code}"), now + CODE_TTL_S, vid, ipk, lang, now))
        self._notify(email, vid, ip, lang)
        return email

    def _notify(self, email: str, vid: str | None, ip: str, lang: str) -> None:
        if not self.notify:
            return
        when = time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime())
        body = (f"Someone asked for an OSBench verification code.\n\n"
                f"E-mail:          {email}\n"
                f"Time:            {when}\n"
                f"Questions run:   {self.used(vid, ip)}\n"
                f"Page language:   {lang}\n\n"
                f"They are verified once they enter the code. This notice does not include the code.\n")
        try:
            self.mailer.send(self.notify, f"OSBench: {email} is testing the demo", body)
        except Exception:
            log.exception("sending the tester notice failed")

    def check_code(self, email: str, code: str, vid: str | None) -> str:
        """Returns a new pass token, or raises GateError."""
        if not self.verify:
            raise GateError("gate_off", "E-mail verification is not needed on this server.", 404)
        email = normalize(email)
        code = re.sub(r"\D", "", code or "")
        now = time.time()
        with self.lock:
            row = self.db.execute("SELECT rowid, code_hash, expires, attempts FROM gate_codes WHERE email = ? "
                                  "ORDER BY at DESC LIMIT 1", (email,)).fetchone()
            if not row or row[2] < now:
                raise GateError("expired", "The code has expired. Please ask for a new one.")
            rowid, code_hash, _, attempts = row
            if attempts >= CODE_ATTEMPTS:
                raise GateError("expired", "Too many wrong codes. Please ask for a new one.")
            if not hmac.compare_digest(code_hash, self._h(f"code|{email}|{code}")):
                self.db.execute("UPDATE gate_codes SET attempts = attempts + 1 WHERE rowid = ?", (rowid,))
                left = CODE_ATTEMPTS - attempts - 1
                raise GateError("wrong_code", "That code is not right. Please check the e-mail and try again.",
                                attempts_left=left)
            self.db.execute("UPDATE gate_codes SET expires = 0 WHERE email = ?", (email,))
        log.info("verified %s", email)
        return self._pass(email, vid, now)
