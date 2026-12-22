"""Alert delivery (ARCHITECTURE.md §8): the notifier over Telegram, Resend and SMTP. Offline: every request goes to
an httpx MockTransport and every SMTP session to a fake factory."""

from __future__ import annotations

import json
import logging
import smtplib
from collections.abc import Callable
from dataclasses import replace
from typing import Any

import httpx
import pytest

from skywatch.alerts import ChannelNotifier, build_notifier
from skywatch.alerts.email import parse_recipients, send_email
from skywatch.alerts.render import EmailContent
from skywatch.config import Secrets
from skywatch.engine import ScoredTrip
from skywatch.run import _configure_logging
from tests.fixtures.core import NOW, make_settings, small_catalog
from tests.fixtures.engine.factory import make_scored

TOKEN = "123456:SECRET-token"
TG = Secrets(telegram_bot_token=TOKEN, telegram_chat_id="42")
RESEND = Secrets(resend_api_key="re_test_key", alert_email_to="me@example.com, you@example.com")
BOTH = Secrets(telegram_bot_token=TOKEN, telegram_chat_id="42", resend_api_key="re_x", alert_email_to="me@example.com")
SMTP_SECRETS: dict[str, Any] = dict(
    smtp_host="smtp.example.com", smtp_user="bot@example.com", smtp_pass="hunter2-pass", alert_email_to="me@example.com"
)
DASH = "https://me.github.io/SkyWatch/"
CONTEXT: dict[str, Any] = {
    "now": NOW,
    "run_day": "2027-01-20",
    "mode": "live",
    "dashboard_url": DASH,
    "health": {"status": "HEALTHY", "reasons": [], "requests": {"total": 25}},
    "coverage": {"nations_total": 5, "live": 1},
    "baseline_maturity_pct": 50.0,
    "candidates_total": 8,
}
OK = {"ok": True, "result": {"message_id": 1}}
KEYS = (
    "REK:long_weekend",
    "LIM:break_8@spring-2027",
    "NCE:break_11@postgrad-2027",
    "TYO:break_11@spring-2027",
    "FUN:break_11@postgrad-2027",
    "REK:break_8@spring-2027",
    "LIM:break_11@postgrad-2027",
    "NCE:break_8@spring-2027",
)


class Server:
    """A scripted MockTransport handler: one response (or handler) per request, the last one repeats."""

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

    def payloads(self) -> list[dict[str, Any]]:
        return [json.loads(r.content) for r in self.requests]


def connect_error(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("connection refused", request=request)


def no_network(request: httpx.Request) -> httpx.Response:
    raise AssertionError(f"unexpected HTTP call to {request.url.host}")


class FakeSMTP:
    """A mail server that takes every message; `errors` are raised at the steps they name."""

    instances: list[FakeSMTP] = []
    errors: dict[str, Exception] = {}

    def __init__(self, host: str, port: int, use_ssl: bool, timeout: float) -> None:
        self.host, self.port, self.use_ssl, self.timeout = host, port, use_ssl, timeout
        self.calls: list[str] = []
        self.messages: list[Any] = []
        FakeSMTP.instances.append(self)
        self._step("connect")

    def _step(self, name: str, detail: str = "") -> None:
        self.calls.append(name + detail)
        if name in FakeSMTP.errors:
            raise FakeSMTP.errors[name]

    def ehlo(self) -> None:
        self._step("ehlo")

    def starttls(self, context: Any = None) -> None:
        self._step("starttls")

    def login(self, user: str, password: str) -> None:
        self._step("login", f":{user}")

    def send_message(self, msg: Any) -> None:
        self._step("send")
        self.messages.append(msg)

    def quit(self) -> None:
        self._step("quit")


@pytest.fixture
def smtp_factory(monkeypatch) -> type[FakeSMTP]:
    monkeypatch.setattr(FakeSMTP, "instances", [])
    monkeypatch.setattr(FakeSMTP, "errors", {})
    return FakeSMTP


class Sleeps(list):
    def __call__(self, seconds: float) -> None:
        self.append(seconds)


def deals(n: int) -> list[ScoredTrip]:
    return [make_scored(key, 400 + 10 * i, median=900.0) for i, key in enumerate(KEYS[:n])]


def notifier(
    secrets: Secrets, server: Server | None = None, sleeps: Sleeps | None = None, **kw: Any
) -> ChannelNotifier:
    transport = (server or Server(no_network)).transport
    sleep = sleeps if sleeps is not None else Sleeps()
    return build_notifier(make_settings(), secrets, small_catalog(), transport=transport, sleep=sleep, **kw)


# ---- not configured, skipped, not renderable --------------------------------------------------------------------


def test_missing_secrets_are_not_configured_and_make_no_calls(caplog):
    caplog.set_level(logging.INFO)
    assert notifier(Secrets()).dispatch(deals(2), CONTEXT) == {"telegram": "not_configured", "email": "not_configured"}
    assert "Telegram is not configured" in caplog.text and "email is not configured" in caplog.text


def test_recipients_that_parse_to_nothing_are_not_configured():
    secrets = Secrets(resend_api_key="re_test_key", alert_email_to=" ; , ")
    assert notifier(secrets).dispatch(deals(1), CONTEXT)["email"] == "not_configured"


def test_without_a_deal_to_send_a_configured_channel_is_skipped():
    assert notifier(TG).dispatch([], CONTEXT) == {"telegram": "skipped", "email": "not_configured"}
    assert notifier(RESEND).dispatch([], CONTEXT) == {"telegram": "not_configured", "email": "skipped"}


def test_a_deal_that_cannot_be_rendered_is_left_out(caplog):
    caplog.set_level(logging.WARNING)
    server = Server(httpx.Response(200, json=OK))
    unknown_city = replace(make_scored(), key="XXX:long_weekend", city="XXX")
    warming = make_scored("LIM:break_8@spring-2027", 400, sample_days=2)
    statuses = notifier(TG, server).dispatch([unknown_city, warming, *deals(1)], CONTEXT)
    assert statuses == {"telegram": "sent", "email": "not_configured"}
    assert len(server.requests) == 1 and "Reykjavik, Iceland" in server.payloads()[0]["text"]
    assert "cannot render XXX:long_weekend" in caplog.text and "cannot render LIM:break_8@spring-2027" in caplog.text
    assert notifier(TG).dispatch([warming], CONTEXT) == {"telegram": "skipped", "email": "not_configured"}


def test_the_dashboard_link_comes_from_the_context_else_from_the_settings():
    server = Server(httpx.Response(200, json=OK))
    settings = make_settings({"dashboard": {"url": "https://settings.example/SkyWatch/"}})
    n = build_notifier(settings, BOTH, small_catalog(), transport=server.transport, sleep=Sleeps())
    n.dispatch(deals(1), {**CONTEXT, "dashboard_url": None})
    n.dispatch(deals(1), {key: value for key, value in CONTEXT.items() if key != "dashboard_url"})
    card, mail, second_card, second_mail = (payload["text"] for payload in server.payloads())
    assert "SkyWatch</a>" not in card and "Dashboard:" not in mail
    assert 'href="https://settings.example/SkyWatch/#nation/IS"' in second_card
    assert "Dashboard: https://settings.example/SkyWatch/\n" in second_mail


# ---- Telegram ---------------------------------------------------------------------------------------------------


def test_telegram_sends_html_cards_spaced_apart():
    server, sleeps = Server(httpx.Response(200, json=OK)), Sleeps()
    statuses = notifier(TG, server, sleeps).dispatch(deals(3), CONTEXT)
    assert statuses == {"telegram": "sent", "email": "not_configured"}
    assert len(server.requests) == 3
    assert str(server.requests[0].url) == f"https://api.telegram.org/bot{TOKEN}/sendMessage"
    body = server.payloads()[0]
    assert body["chat_id"] == "42" and body["parse_mode"] == "HTML" and body["disable_web_page_preview"] is True
    assert body["text"].splitlines()[:2] == [
        "🚨 <b>STEAL</b> · <b>Reykjavik, Iceland</b>",
        "Long weekend · cheapest of your six home airports",
    ]
    assert f'href="{DASH}#nation/IS"' in body["text"]
    assert sleeps == [1.1, 1.1]


def test_telegram_more_than_five_deals_sends_five_cards_plus_digest():
    server, sleeps = Server(httpx.Response(200, json=OK)), Sleeps()
    assert notifier(TG, server, sleeps).dispatch(deals(8), CONTEXT)["telegram"] == "sent"
    texts = [p["text"] for p in server.payloads()]
    assert len(texts) == 6
    assert texts[-1].startswith("📋 <b>SkyWatch digest</b> · 3 more deals this run (8 total) · ")
    assert sleeps == [1.1] * 5
    assert all(len(t.encode("utf-16-le")) // 2 <= 4096 for t in texts)


def test_telegram_cards_follow_telegram_max_cards():
    server = Server(httpx.Response(200, json=OK))
    settings = make_settings({"alerts": {"telegram_max_cards": 2}})
    n = build_notifier(settings, TG, small_catalog(), transport=server.transport, sleep=Sleeps())
    assert n.dispatch(deals(4), CONTEXT)["telegram"] == "sent"
    assert len(server.requests) == 3
    assert "2 more deals this run (4 total)" in server.payloads()[2]["text"]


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


def test_telegram_partial_delivery_counts_as_sent(caplog):
    caplog.set_level(logging.INFO)
    bad = httpx.Response(400, json={"ok": False, "description": "Bad Request: can't parse entities"})
    server = Server(httpx.Response(200, json=OK), bad, httpx.Response(200, json=OK))
    assert notifier(TG, server).dispatch(deals(3), CONTEXT)["telegram"] == "sent"
    assert "alerts: Telegram sent (2 sent, 1 failed)" in caplog.text


def test_telegram_counts_only_an_answer_that_says_ok_as_delivered():
    for answer in (httpx.Response(200, json={"ok": False}), httpx.Response(200, text="<html></html>")):
        assert notifier(TG, Server(answer)).dispatch(deals(1), CONTEXT)["telegram"] == "error"


def test_telegram_network_errors_never_leak_the_token(caplog):
    caplog.set_level(logging.DEBUG)
    server, sleeps = Server(connect_error), Sleeps()
    assert notifier(TG, server, sleeps).dispatch(deals(1), CONTEXT)["telegram"] == "error"
    assert len(server.requests) == 3 and sleeps == [1.0, 2.0]
    assert "network error (ConnectError)" in caplog.text and TOKEN not in caplog.text


# ---- email: Resend ----------------------------------------------------------------------------------------------


def test_resend_posts_the_digest():
    server = Server(httpx.Response(200, json={"id": "email_123"}))
    statuses = notifier(RESEND, server).dispatch(deals(2), CONTEXT)
    assert statuses == {"telegram": "not_configured", "email": "sent"}
    (req,) = server.requests
    assert str(req.url) == "https://api.resend.com/emails"
    assert req.headers["Authorization"] == "Bearer re_test_key"
    body = server.payloads()[0]
    assert body["from"] == "SkyWatch <onboarding@resend.dev>"
    assert body["to"] == ["me@example.com", "you@example.com"]
    assert body["subject"] == "SkyWatch: 2 new flight deals · best −56% Reykjavik, Long weekend"
    assert "<!DOCTYPE html>" in body["html"] and "Run health: HEALTHY · 25 requests" in body["html"]
    assert "Long weekend · cheapest of your six home airports" in body["text"]


def test_resend_marks_a_mock_run_in_the_subject():
    server = Server(httpx.Response(200, json={"id": "x"}))
    notifier(RESEND, server).dispatch(deals(1), {**CONTEXT, "mode": "mock"})
    assert server.payloads()[0]["subject"].startswith("[MOCK] SkyWatch: 1 new flight deal · ")


def test_the_groups_of_the_email_follow_min_drop_pct():
    server = Server(httpx.Response(200, json={"id": "x"}))
    settings = make_settings({"alerts": {"min_drop_pct": 25}})
    n = build_notifier(settings, RESEND, small_catalog(), transport=server.transport, sleep=Sleeps())
    n.dispatch([make_scored()], CONTEXT)  # 26.2% below the usual price
    assert "25 to 30% below the usual price · 1 deal" in server.payloads()[0]["text"]


def test_resend_custom_from_address():
    secrets = Secrets(resend_api_key="k", alert_email_to="me@example.com", resend_from="Deals <deals@example.com>")
    server = Server(httpx.Response(200, json={"id": "x"}))
    notifier(secrets, server).dispatch(deals(1), CONTEXT)
    assert server.payloads()[0]["from"] == "Deals <deals@example.com>"


def test_resend_retries_429_and_5xx():
    server = Server(
        httpx.Response(429, headers={"Retry-After": "3"}, json={"message": "slow down"}),
        httpx.Response(503, headers={"Retry-After": "900"}, json={"message": "unavailable"}),
        httpx.Response(200, json={"id": "x"}),
    )
    n = notifier(RESEND, server, sleeps := Sleeps())
    assert n.dispatch(deals(1), CONTEXT)["email"] == "sent"
    assert len(sleeps) == 2 and sleeps[0] == 3.0 and 3.0 < sleeps[1] <= 60.0  # a long wait must not stall the run
    n.dispatch(deals(2), CONTEXT)
    first, second, third, other_digest = (request.headers["Idempotency-Key"] for request in server.requests)
    assert first == second == third != other_digest  # Resend delivers one digest once


def test_resend_gives_up_after_three_attempts():
    for failure in (connect_error, httpx.Response(500, json={"message": "internal error"})):
        server, sleeps = Server(failure), Sleeps()
        assert notifier(RESEND, server, sleeps).dispatch(deals(1), CONTEXT)["email"] == "error"
        assert len(server.requests) == 3 and sleeps == [1.0, 2.0]


def test_resend_rejection_is_an_error_without_smtp(caplog):
    server = Server(httpx.Response(422, json={"message": "Invalid `to` field"}))
    assert notifier(RESEND, server).dispatch(deals(1), CONTEXT)["email"] == "error"
    assert "alerts: email error (resend: HTTP 422: Invalid `to` field)" in caplog.text
    assert len(server.requests) == 1


# ---- email: SMTP ------------------------------------------------------------------------------------------------


def test_smtp_port_465_uses_implicit_tls(smtp_factory, caplog):
    caplog.set_level(logging.INFO)
    secrets = Secrets(**SMTP_SECRETS, smtp_port=465, smtp_from="SkyWatch <bot@example.com>")
    n = notifier(secrets, smtp_factory=smtp_factory)
    assert n.dispatch(deals(2), CONTEXT) == {"telegram": "not_configured", "email": "sent"}
    (server,) = FakeSMTP.instances
    assert (server.host, server.port, server.use_ssl) == ("smtp.example.com", 465, True)
    assert server.calls == ["connect", "login:bot@example.com", "send", "quit"]
    msg = server.messages[0]
    assert msg["From"] == "SkyWatch <bot@example.com>" and msg["To"] == "me@example.com"
    assert msg["Subject"] == "SkyWatch: 2 new flight deals · best −56% Reykjavik, Long weekend"
    assert msg.get_content_type() == "multipart/alternative"
    assert [p.get_content_type() for p in msg.iter_parts()] == ["text/plain", "text/html"]
    assert "alerts: email sent via smtp" in caplog.text


@pytest.mark.parametrize("port", [587, None, 2525])
def test_smtp_other_ports_use_starttls(smtp_factory, port):
    n = notifier(Secrets(**SMTP_SECRETS, smtp_port=port), smtp_factory=smtp_factory)
    assert n.dispatch(deals(1), CONTEXT)["email"] == "sent"
    (server,) = FakeSMTP.instances
    assert server.port == (port or 587) and server.use_ssl is False
    assert server.calls == ["connect", "ehlo", "starttls", "ehlo", "login:bot@example.com", "send", "quit"]
    assert server.messages[0]["From"] == "bot@example.com"  # SMTP_FROM unset: SMTP_USER


def test_smtp_failure_is_an_error_and_ends_the_session(smtp_factory, caplog):
    smtp_factory.errors["login"] = smtplib.SMTPAuthenticationError(535, b"authentication failed")
    n = notifier(Secrets(**SMTP_SECRETS, smtp_port=465), smtp_factory=smtp_factory)
    assert n.dispatch(deals(1), CONTEXT)["email"] == "error"
    assert "alerts: email error (smtp: SMTPAuthenticationError: (535, b'authentication failed'))" in caplog.text
    assert FakeSMTP.instances[0].calls == ["connect", "login:bot@example.com", "quit"]


def test_a_mail_that_was_taken_counts_as_sent_when_the_session_ends_badly(smtp_factory):
    smtp_factory.errors["quit"] = smtplib.SMTPServerDisconnected("Connection unexpectedly closed")
    n = notifier(Secrets(**SMTP_SECRETS), smtp_factory=smtp_factory)
    assert n.dispatch(deals(1), CONTEXT)["email"] == "sent" and len(FakeSMTP.instances[0].messages) == 1


def test_resend_failure_falls_back_to_smtp(smtp_factory, caplog):
    caplog.set_level(logging.INFO)
    secrets = Secrets(resend_api_key="re_x", **SMTP_SECRETS, smtp_port=465)
    server = Server(httpx.Response(401, json={"message": "API key is invalid"}))
    n = notifier(secrets, server, smtp_factory=smtp_factory)
    assert n.dispatch(deals(1), CONTEXT)["email"] == "sent"
    assert len(server.requests) == 1 and len(FakeSMTP.instances[0].messages) == 1
    assert "alerts: email sent via smtp" in caplog.text


def test_send_email_directly_reports_not_configured():
    content = EmailContent(subject="s", html="<p>h</p>", text="t")
    assert send_email(content, Secrets(alert_email_to="me@example.com")).status == "not_configured"
    assert send_email(content, Secrets(resend_api_key="k")).status == "not_configured"


def test_parse_recipients():
    assert parse_recipients(" a@x.com, b@y.com;c@z.com ,") == ["a@x.com", "b@y.com", "c@z.com"]
    assert parse_recipients(None) == []


# ---- both channels ----------------------------------------------------------------------------------------------


def test_both_channels_together():
    def route(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.telegram.org":
            return httpx.Response(200, json=OK)
        return httpx.Response(200, json={"id": "x"})

    server = Server(route)
    assert notifier(BOTH, server).dispatch(deals(2), CONTEXT) == {"telegram": "sent", "email": "sent"}
    assert [r.url.host for r in server.requests] == ["api.telegram.org", "api.telegram.org", "api.resend.com"]


def test_one_failing_channel_does_not_stop_the_other(caplog):
    def blocked(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.telegram.org":
            return httpx.Response(403, json={"ok": False, "description": "Forbidden: bot was blocked by the user"})
        return httpx.Response(200, json={"id": "x"})

    def broken(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.telegram.org":
            raise RuntimeError("kaboom")
        return httpx.Response(200, json={"id": "x"})

    for route in (blocked, broken):
        assert notifier(BOTH, Server(route)).dispatch(deals(1), CONTEXT) == {"telegram": "error", "email": "sent"}
    assert "alerts: the telegram channel crashed" in caplog.text
    unreadable = {**CONTEXT, "health": {"requests": {"total": "many"}}}  # only the email shows the health
    server = Server(httpx.Response(200, json=OK))
    assert notifier(BOTH, server).dispatch(deals(1), unreadable) == {"telegram": "sent", "email": "error"}
    assert "alerts: the email channel crashed" in caplog.text


# ---- failures and the log ---------------------------------------------------------------------------------------

CHAT_ID = "-1009876543210"
EVERY_SECRET = Secrets(
    telegram_bot_token=TOKEN,
    telegram_chat_id=CHAT_ID,
    resend_api_key="re_test_key",
    alert_email_to="me@example.com, you@example.com",
    smtp_host="smtp.example.com",
    smtp_user="bot@example.com",
    smtp_pass="hunter2-pass",
)


@pytest.fixture
def run_log(caplog) -> pytest.LogCaptureFixture:
    """The log of a run with `--log-level DEBUG`."""
    for name in (None, "skywatch", "httpx", "httpcore"):
        caplog.set_level(logging.DEBUG, logger=name)  # caplog gives every logger its level back after the test
    _configure_logging("DEBUG")
    return caplog


def accept(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, json=OK)


def refuse_and_repeat(request: httpx.Request) -> httpx.Response:
    """A refusal that repeats what it was sent, and the address of the account at Resend."""
    if request.url.host == "api.telegram.org":
        text = f"Bad Request: bot {TOKEN} cannot write to {json.loads(request.content)['chat_id']}"
        return httpx.Response(400, json={"ok": False, "description": text})
    key = request.headers["Authorization"]
    text = f"{key}: You can only send testing emails to your own email address (owner@example.org), not me@example.com."
    return httpx.Response(403, json={"message": text})


def unreachable(request: httpx.Request) -> httpx.Response:
    """The errors of an HTTP client can name the address or a header of the request."""
    if request.url.host == "api.telegram.org":
        raise httpx.ConnectTimeout(f"timed out: {request.url}", request=request)
    raise httpx.LocalProtocolError(f"Illegal header value {request.headers['Authorization']!r}", request=request)


@pytest.mark.parametrize(
    ("handler", "step", "error"),
    [
        pytest.param(accept, None, None, id="sent"),
        pytest.param(
            refuse_and_repeat,
            "login",
            smtplib.SMTPAuthenticationError(535, b"no user bot@example.com with hunter2-pass"),
            id="login-refused",
        ),
        pytest.param(
            refuse_and_repeat,
            "send",
            smtplib.SMTPRecipientsRefused({"you@example.com": (550, b"<you@example.com>: unknown user")}),
            id="recipient-refused",
        ),
        pytest.param(
            refuse_and_repeat,
            "login",
            smtplib.SMTPException("x" * 190 + " hunter2-pass"),
            id="password-where-the-error-text-ends",
        ),
        pytest.param(unreachable, "connect", ConnectionRefusedError(61, "Connection refused"), id="unreachable"),
        pytest.param(
            refuse_and_repeat,
            "login",
            UnicodeEncodeError("ascii", "hunter2-p\u00e4ss", 9, 10, "ordinal not in range(128)"),
            id="password-that-smtplib-cannot-send",
        ),
    ],
)
def test_no_failure_raises_and_no_secret_reaches_the_log(run_log, smtp_factory, handler, step, error):
    if step:
        smtp_factory.errors[step] = error
    n = notifier(EVERY_SECRET, Server(handler), smtp_factory=smtp_factory)
    status = "error" if step else "sent"
    assert n.dispatch(deals(2), CONTEXT) == {"telegram": status, "email": status}
    assert "alerts: " in run_log.text
    for secret in (TOKEN, CHAT_ID, "re_test_key", "hunter2", "@example."):
        assert secret not in run_log.text
