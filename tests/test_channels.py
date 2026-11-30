"""Alert delivery channels (ARCHITECTURE.md §8): Telegram, Resend, SMTP, not_configured. Fully offline."""

from __future__ import annotations

import json
import logging
import smtplib
from collections.abc import Callable

import httpx
import pytest

from skywatch.alerts import ChannelNotifier, build_notifier
from skywatch.alerts.email import parse_recipients, send_email
from skywatch.alerts.render import EmailContent
from skywatch.config import Secrets
from tests.fixtures.engine.factory import NOW, make_scored, make_settings, small_catalog

TOKEN = "123456:SECRET-token"
TG = Secrets(telegram_bot_token=TOKEN, telegram_chat_id="42")
RESEND = Secrets(resend_api_key="re_test_key", alert_email_to="me@example.com, you@example.com")
SMTP_SECRETS = dict(smtp_host="smtp.example.com", smtp_user="bot@example.com", smtp_pass="hunter2-pass", alert_email_to="me@example.com")
CONTEXT = {"now": NOW, "mode": "live", "dashboard_url": "https://me.github.io/SkyWatch/", "health": None}
OK = {"ok": True, "result": {"message_id": 1}}


class Server:
    """Scripted MockTransport handler: pops one response (or exception factory) per request."""

    def __init__(self, *script: httpx.Response | Callable[[httpx.Request], httpx.Response]) -> None:
        self.script = list(script)
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        item = self.script.pop(0) if len(self.script) > 1 else self.script[0]
        return item(request) if callable(item) else item

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self)

    def payloads(self) -> list[dict]:
        return [json.loads(r.content) for r in self.requests]


def connect_error(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("connection refused", request=request)


def no_network(request: httpx.Request) -> httpx.Response:
    raise AssertionError(f"unexpected HTTP call to {request.url.host}")


class Sleeps(list):
    def __call__(self, seconds: float) -> None:
        self.append(seconds)


def deals(n: int) -> list:
    return [make_scored(f"JFK-{c}", 500 + i, median=900.0) for i, c in enumerate(["BCN", "MAD", "PAR", "NCE", "TYO", "SAO", "FNJ", "BCN"][:n])]


def notifier(secrets: Secrets, server: Server | None = None, sleeps: Sleeps | None = None, **kw) -> ChannelNotifier:
    transport = (server or Server(no_network)).transport
    sleep = sleeps if sleeps is not None else Sleeps()
    return build_notifier(make_settings(), secrets, small_catalog(), transport=transport, sleep=sleep, **kw)


# --------------------------------------------------------------------------- not configured


def test_missing_secrets_are_not_configured_and_make_no_calls(caplog):
    caplog.set_level(logging.INFO)
    statuses = notifier(Secrets()).dispatch(deals(2), CONTEXT)
    assert statuses == {"telegram": "not_configured", "email": "not_configured"}
    assert "Telegram not configured" in caplog.text and "email not configured" in caplog.text


def test_no_deals_is_skipped():
    assert notifier(TG).dispatch([], CONTEXT) == {"telegram": "skipped", "email": "skipped"}


# --------------------------------------------------------------------------- Telegram


def test_telegram_sends_html_cards_spaced_apart():
    server, sleeps = Server(httpx.Response(200, json=OK)), Sleeps()
    statuses = notifier(TG, server, sleeps).dispatch(deals(3), CONTEXT)
    assert statuses == {"telegram": "sent", "email": "not_configured"}
    assert len(server.requests) == 3
    assert str(server.requests[0].url) == f"https://api.telegram.org/bot{TOKEN}/sendMessage"
    body = server.payloads()[0]
    assert body["chat_id"] == "42" and body["parse_mode"] == "HTML" and body["disable_web_page_preview"] is True
    assert "<b>JFK → Barcelona, Spain</b>" in body["text"]
    assert "https://me.github.io/SkyWatch/#nation/ES" in body["text"]
    assert sleeps == [1.1, 1.1]


def test_telegram_more_than_five_deals_sends_five_cards_plus_digest():
    server, sleeps = Server(httpx.Response(200, json=OK)), Sleeps()
    assert notifier(TG, server, sleeps).dispatch(deals(8), CONTEXT)["telegram"] == "sent"
    texts = [p["text"] for p in server.payloads()]
    assert len(texts) == 6
    assert "SkyWatch digest" in texts[-1] and "3 more deals this run (8 total)" in texts[-1]
    assert sleeps == [1.1] * 5
    assert all(len(t) <= 4096 for t in texts)


def test_telegram_429_honours_retry_after():
    limited = httpx.Response(429, json={"ok": False, "error_code": 429, "parameters": {"retry_after": 3}})
    server, sleeps = Server(limited, httpx.Response(200, json=OK)), Sleeps()
    assert notifier(TG, server, sleeps).dispatch(deals(1), CONTEXT)["telegram"] == "sent"
    assert len(server.requests) == 2 and sleeps == [3.0]


def test_telegram_429_header_fallback():
    limited = httpx.Response(429, headers={"Retry-After": "2"}, json={"ok": False})
    server, sleeps = Server(limited, httpx.Response(200, json=OK)), Sleeps()
    assert notifier(TG, server, sleeps).dispatch(deals(1), CONTEXT)["telegram"] == "sent"
    assert sleeps == [2.0]


def test_telegram_excessive_flood_wait_aborts_instead_of_stalling():
    limited = httpx.Response(429, json={"ok": False, "parameters": {"retry_after": 900}})
    server, sleeps = Server(limited), Sleeps()
    assert notifier(TG, server, sleeps).dispatch(deals(3), CONTEXT)["telegram"] == "error"
    assert len(server.requests) == 1 and sleeps == []


def test_telegram_auth_error_stops_the_batch():
    server = Server(httpx.Response(401, json={"ok": False, "error_code": 401, "description": "Unauthorized"}))
    assert notifier(TG, server).dispatch(deals(4), CONTEXT)["telegram"] == "error"
    assert len(server.requests) == 1


def test_telegram_retries_server_errors():
    server, sleeps = Server(httpx.Response(502, text="bad gateway"), httpx.Response(200, json=OK)), Sleeps()
    assert notifier(TG, server, sleeps).dispatch(deals(1), CONTEXT)["telegram"] == "sent"
    assert sleeps == [1.0]


def test_telegram_partial_delivery_counts_as_sent():
    bad = httpx.Response(400, json={"ok": False, "description": "Bad Request: can't parse entities"})
    server = Server(httpx.Response(200, json=OK), bad, httpx.Response(200, json=OK))
    n = notifier(TG, server)
    assert n.dispatch(deals(3), CONTEXT)["telegram"] == "sent"
    result = n.last_results["telegram"]
    assert (result.sent, result.failed) == (2, 1)


def test_telegram_network_errors_never_leak_the_token(caplog):
    caplog.set_level(logging.DEBUG)
    server, sleeps = Server(connect_error), Sleeps()
    n = notifier(TG, server, sleeps)
    assert n.dispatch(deals(1), CONTEXT)["telegram"] == "error"
    assert len(server.requests) == 3 and sleeps == [1.0, 2.0]
    assert TOKEN not in caplog.text and TOKEN not in (n.last_results["telegram"].error or "")


def test_unexpected_channel_crash_is_contained():
    def explode(request):
        raise RuntimeError("kaboom")

    statuses = notifier(TG, Server(explode)).dispatch(deals(1), CONTEXT)
    assert statuses == {"telegram": "error", "email": "not_configured"}


# --------------------------------------------------------------------------- email: Resend


def test_resend_posts_the_digest():
    server = Server(httpx.Response(200, json={"id": "email_123"}))
    statuses = notifier(RESEND, server).dispatch(deals(2), {**CONTEXT, "health": {"status": "HEALTHY"}})
    assert statuses == {"telegram": "not_configured", "email": "sent"}
    (req,) = server.requests
    assert str(req.url) == "https://api.resend.com/emails"
    assert req.headers["Authorization"] == "Bearer re_test_key"
    body = server.payloads()[0]
    assert body["from"] == "SkyWatch <onboarding@resend.dev>"
    assert body["to"] == ["me@example.com", "you@example.com"]
    assert body["subject"].startswith("SkyWatch: 2 new flight deals")
    assert "<!DOCTYPE html>" in body["html"] and "Run health: HEALTHY" in body["html"]
    assert "Google Flights:" in body["text"]


def test_resend_custom_from_address():
    secrets = Secrets(resend_api_key="k", alert_email_to="me@example.com", resend_from="Deals <deals@example.com>")
    server = Server(httpx.Response(200, json={"id": "x"}))
    notifier(secrets, server).dispatch(deals(1), CONTEXT)
    assert server.payloads()[0]["from"] == "Deals <deals@example.com>"


def test_resend_retries_429_and_5xx():
    server = Server(
        httpx.Response(429, headers={"Retry-After": "2"}, json={"message": "slow down"}),
        httpx.Response(503, json={"message": "unavailable"}),
        httpx.Response(200, json={"id": "x"}),
    )
    sleeps = Sleeps()
    assert notifier(RESEND, server, sleeps).dispatch(deals(1), CONTEXT)["email"] == "sent"
    assert sleeps == [2.0, 2.0]


def test_resend_rejection_is_an_error_without_smtp():
    server = Server(httpx.Response(422, json={"message": "Invalid `to` field"}))
    n = notifier(RESEND, server)
    assert n.dispatch(deals(1), CONTEXT)["email"] == "error"
    assert "Invalid `to` field" in n.last_results["email"].error
    assert len(server.requests) == 1


# --------------------------------------------------------------------------- email: SMTP


class FakeSMTP:
    instances: list[FakeSMTP] = []

    def __init__(self, host: str, port: int, use_ssl: bool, timeout: float, *, fail_login: bool = False) -> None:
        self.host, self.port, self.use_ssl, self.timeout = host, port, use_ssl, timeout
        self.fail_login = fail_login
        self.calls: list[str] = []
        self.messages = []
        FakeSMTP.instances.append(self)

    def ehlo(self):
        self.calls.append("ehlo")

    def starttls(self, context=None):
        self.calls.append("starttls")

    def login(self, user, password):
        self.calls.append(f"login:{user}")
        if self.fail_login:
            raise smtplib.SMTPAuthenticationError(535, f"bad credentials for {password}".encode())

    def send_message(self, msg):
        self.calls.append("send")
        self.messages.append(msg)

    def quit(self):
        self.calls.append("quit")


@pytest.fixture
def smtp_factory():
    FakeSMTP.instances = []
    return lambda host, port, use_ssl, timeout: FakeSMTP(host, port, use_ssl, timeout)


def test_smtp_port_465_uses_implicit_tls(smtp_factory):
    secrets = Secrets(**SMTP_SECRETS, smtp_port=465, smtp_from="SkyWatch <bot@example.com>")
    n = notifier(secrets, smtp_factory=smtp_factory)
    assert n.dispatch(deals(2), CONTEXT) == {"telegram": "not_configured", "email": "sent"}
    (server,) = FakeSMTP.instances
    assert (server.host, server.port, server.use_ssl) == ("smtp.example.com", 465, True)
    assert server.calls == ["login:bot@example.com", "send", "quit"]
    msg = server.messages[0]
    assert msg["From"] == "SkyWatch <bot@example.com>" and msg["To"] == "me@example.com"
    assert msg.get_content_type() == "multipart/alternative"
    parts = [p.get_content_type() for p in msg.iter_parts()]
    assert parts == ["text/plain", "text/html"]
    assert n.last_results["email"].provider == "smtp"


@pytest.mark.parametrize("port", [587, None, 2525])
def test_smtp_other_ports_use_starttls(smtp_factory, port):
    n = notifier(Secrets(**SMTP_SECRETS, smtp_port=port), smtp_factory=smtp_factory)
    assert n.dispatch(deals(1), CONTEXT)["email"] == "sent"
    (server,) = FakeSMTP.instances
    assert server.port == (port or 587) and server.use_ssl is False
    assert server.calls == ["ehlo", "starttls", "ehlo", "login:bot@example.com", "send", "quit"]
    assert server.messages[0]["From"] == "bot@example.com"  # SMTP_FROM unset -> SMTP_USER


def test_smtp_failure_is_an_error_and_hides_the_password():
    FakeSMTP.instances = []
    factory = lambda host, port, use_ssl, timeout: FakeSMTP(host, port, use_ssl, timeout, fail_login=True)  # noqa: E731
    n = notifier(Secrets(**SMTP_SECRETS, smtp_port=465), smtp_factory=factory)
    assert n.dispatch(deals(1), CONTEXT)["email"] == "error"
    assert "hunter2-pass" not in n.last_results["email"].error
    assert FakeSMTP.instances[0].calls[-1] == "quit"


def test_resend_failure_falls_back_to_smtp(smtp_factory):
    secrets = Secrets(resend_api_key="re_x", **SMTP_SECRETS, smtp_port=465)
    server = Server(httpx.Response(401, json={"message": "API key is invalid"}))
    n = notifier(secrets, server, smtp_factory=smtp_factory)
    assert n.dispatch(deals(1), CONTEXT)["email"] == "sent"
    assert len(server.requests) == 1 and len(FakeSMTP.instances) == 1
    assert n.last_results["email"].provider == "smtp"


def test_send_email_directly_reports_not_configured():
    content = EmailContent(subject="s", html="<p>h</p>", text="t")
    assert send_email(content, Secrets(alert_email_to="me@example.com")).status == "not_configured"
    assert send_email(content, Secrets(resend_api_key="k")).status == "not_configured"


def test_parse_recipients():
    assert parse_recipients(" a@x.com, b@y.com;c@z.com ,") == ["a@x.com", "b@y.com", "c@z.com"]
    assert parse_recipients(None) == []


def test_both_channels_together(smtp_factory):
    secrets = Secrets(telegram_bot_token=TOKEN, telegram_chat_id="42", resend_api_key="re_x", alert_email_to="me@example.com")

    def route(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.telegram.org":
            return httpx.Response(200, json=OK)
        return httpx.Response(200, json={"id": "x"})

    server = Server(route)
    assert notifier(secrets, server).dispatch(deals(2), CONTEXT) == {"telegram": "sent", "email": "sent"}
    assert [r.url.host for r in server.requests] == ["api.telegram.org", "api.telegram.org", "api.resend.com"]
