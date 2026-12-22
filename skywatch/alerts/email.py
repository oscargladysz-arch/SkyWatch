"""Email delivery: Resend (preferred) with an SMTP fallback (ARCHITECTURE.md §3.1, §8).

* Resend: ``POST https://api.resend.com/emails`` with ``Authorization: Bearer RESEND_API_KEY``;
  sender = ``Secrets.resend_from``. 429/5xx/network errors are retried (honouring ``Retry-After``).
* SMTP: port 465 uses implicit TLS (``SMTP_SSL``); any other port uses STARTTLS (default 587).
  Sender = ``SMTP_FROM`` or ``SMTP_USER``.

If Resend is configured but fails and SMTP is also configured, SMTP is tried. Credentials and
addresses are never logged. Transports, ``sleep`` and the SMTP factory are injectable for offline
tests.
"""

from __future__ import annotations

import hashlib
import logging
import re
import smtplib
import ssl
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from typing import Any

import httpx

from ..config import Secrets
from .render import EmailContent

log = logging.getLogger(__name__)

RESEND_URL = "https://api.resend.com/emails"
MAX_ATTEMPTS = 3
BACKOFF_S = (1.0, 2.0, 4.0)
MAX_RETRY_AFTER_S = 30.0
DEFAULT_SMTP_PORT = 587
SMTP_SSL_PORT = 465
USER_AGENT = "SkyWatch/1.0 (+flight-deal monitor)"

#: ``factory(host, port, use_ssl, timeout)`` -> an ``smtplib.SMTP``-like object.
SmtpFactory = Callable[[str, int, bool, float], Any]

_ADDRESS = re.compile(r"[^\s@<>()'\",;:]+@[^\s@<>()'\",;:]+")


@dataclass(frozen=True, slots=True)
class EmailResult:
    status: str  # sent | error | not_configured
    provider: str | None = None  # "resend" | "smtp" when sent
    error: str | None = None


def parse_recipients(value: str | None) -> list[str]:
    """Split ``ALERT_EMAIL_TO`` on commas/semicolons."""
    return [p.strip() for p in re.split(r"[,;]", value or "") if p.strip()]


def _redact(text: str, credential: str) -> str:
    """A server's error text as it may be logged: the server can repeat the credential and the owner's address."""
    return _ADDRESS.sub("***", text.replace(credential, "***") if credential else text)


def default_smtp_factory(host: str, port: int, use_ssl: bool, timeout: float) -> smtplib.SMTP:
    if use_ssl:
        return smtplib.SMTP_SSL(host, port, timeout=timeout, context=ssl.create_default_context())
    return smtplib.SMTP(host, port, timeout=timeout)


def build_mime(content: EmailContent, *, sender: str, to: Sequence[str]) -> EmailMessage:
    """multipart/alternative message: plain text first, then the HTML part."""
    msg = EmailMessage()
    msg["Subject"] = content.subject
    msg["From"] = sender
    msg["To"] = ", ".join(to)
    msg["Date"] = formatdate(localtime=False)
    msg["Message-ID"] = make_msgid(domain="skywatch.local")
    msg.set_content(content.text)
    msg.add_alternative(content.html, subtype="html")
    return msg


def _retry_wait(resp: httpx.Response, attempt: int) -> float:
    header = resp.headers.get("Retry-After")
    try:
        if header is not None:
            return min(MAX_RETRY_AFTER_S, max(0.0, float(header)))
    except ValueError:
        pass
    return BACKOFF_S[attempt - 1]


def send_via_resend(
    content: EmailContent,
    *,
    api_key: str,
    sender: str,
    to: Sequence[str],
    transport: httpx.BaseTransport | None = None,
    sleep: Callable[[float], None] = time.sleep,
    timeout: float = 20.0,
) -> tuple[bool, str | None]:
    """POST the digest to Resend. Returns ``(sent, error)``."""
    payload = {"from": sender, "to": list(to), "subject": content.subject, "html": content.html, "text": content.text}
    idempotency = hashlib.sha256(f"{content.subject}\n{content.text}".encode()).hexdigest()
    headers = {"Authorization": f"Bearer {api_key}", "User-Agent": USER_AGENT, "Idempotency-Key": idempotency}
    error: str | None = None
    with httpx.Client(transport=transport, timeout=timeout) as client:
        for attempt in range(1, MAX_ATTEMPTS + 1):
            last = attempt == MAX_ATTEMPTS
            try:
                resp = client.post(RESEND_URL, json=payload, headers=headers)
            except httpx.HTTPError as exc:
                error = f"network error ({type(exc).__name__})"
                if last:
                    return False, error
                sleep(BACKOFF_S[attempt - 1])
                continue
            if 200 <= resp.status_code < 300:
                return True, None
            try:
                body = resp.json()
                message = body.get("message") if isinstance(body, dict) else None
            except ValueError:
                message = None
            error = f"HTTP {resp.status_code}: {_redact(str(message or resp.reason_phrase or 'error'), api_key)}"
            if resp.status_code == 429 or resp.status_code >= 500:
                if last:
                    return False, error
                sleep(_retry_wait(resp, attempt))
                continue
            return False, error
    return False, error


def send_via_smtp(
    content: EmailContent,
    *,
    host: str,
    port: int | None,
    user: str,
    password: str,
    sender: str,
    to: Sequence[str],
    smtp_factory: SmtpFactory | None = None,
    timeout: float = 30.0,
) -> tuple[bool, str | None]:
    """Send through SMTP (465 = implicit TLS, otherwise STARTTLS). Returns ``(sent, error)``."""
    port = port or DEFAULT_SMTP_PORT
    use_ssl = port == SMTP_SSL_PORT
    factory = smtp_factory or default_smtp_factory
    server = None
    try:
        server = factory(host, port, use_ssl, timeout)
        if not use_ssl:
            server.ehlo()
            server.starttls(context=ssl.create_default_context())
            server.ehlo()
        server.login(user, password)
        server.send_message(build_mime(content, sender=sender, to=to))
        return True, None
    except (smtplib.SMTPException, OSError) as exc:
        return False, f"{type(exc).__name__}: {_redact(str(exc), password)[:200]}"
    finally:
        if server is not None:
            try:
                server.quit()
            except (smtplib.SMTPException, OSError):
                pass


def send_email(
    content: EmailContent,
    secrets: Secrets,
    *,
    transport: httpx.BaseTransport | None = None,
    sleep: Callable[[float], None] = time.sleep,
    smtp_factory: SmtpFactory | None = None,
) -> EmailResult:
    """Deliver one digest via Resend, falling back to SMTP. Never raises."""
    to = parse_recipients(secrets.alert_email_to)
    if not to or not secrets.has_email:
        return EmailResult("not_configured", error="RESEND_API_KEY or SMTP_* + ALERT_EMAIL_TO not set")
    errors: list[str] = []
    if secrets.has_resend:
        ok, err = send_via_resend(
            content, api_key=secrets.resend_api_key or "", sender=secrets.resend_from, to=to,
            transport=transport, sleep=sleep,
        )
        if ok:
            return EmailResult("sent", provider="resend")
        errors.append(f"resend: {err}")
        log.warning("email: Resend failed (%s)%s", err, "; trying SMTP" if secrets.has_smtp else "")
    if secrets.has_smtp:
        ok, err = send_via_smtp(
            content,
            host=secrets.smtp_host or "",
            port=secrets.smtp_port,
            user=secrets.smtp_user or "",
            password=secrets.smtp_pass or "",
            sender=secrets.smtp_from or secrets.smtp_user or "",
            to=to,
            smtp_factory=smtp_factory,
        )
        if ok:
            return EmailResult("sent", provider="smtp")
        errors.append(f"smtp: {err}")
        log.warning("email: SMTP failed (%s)", err)
    return EmailResult("error", error="; ".join(errors))
