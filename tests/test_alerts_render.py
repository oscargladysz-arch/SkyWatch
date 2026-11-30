"""Alert rendering (ARCHITECTURE.md §8): Telegram cards/digest and the email digest."""

from __future__ import annotations

import re
from dataclasses import replace

import pytest

from skywatch.alerts.render import (
    TELEGRAM_MAX_CHARS,
    DealView,
    build_deal_view,
    drop_bands,
    fmt_carrier,
    fmt_drop,
    fmt_health,
    fmt_trip,
    fmt_usd,
    render_email,
    telegram_card,
    telegram_digest,
    telegram_messages,
    utf16_len,
)
from skywatch.links import google_flights_link
from tests.fixtures.engine.factory import NOW, make_scored, small_catalog

DASH = "https://me.github.io/SkyWatch/"
HEALTH = {
    "status": "HEALTHY",
    "success_pct": 98.4,
    "requests": {"total": 380, "ok": 374, "errors": 6, "http_429": 0, "retries": 3},
    "latency_ms": {"n": 380, "avg": 312, "p50": 280, "p95": 790, "max": 2100},
}


def view(**overrides) -> DealView:
    base = DealView(
        key="JFK-BCN", origin="JFK", city="BCN", city_name="Barcelona", nation="Spain", iso2="ES", tier="STEAL",
        price_usd=512, median=780.0, drop_pct=34.4, depart_date="2027-01-14", return_date="2027-01-18", nights=4,
        window="strict", airline="TP", airline_name="TAP Air Portugal", stops=1,
        google_flights_link=google_flights_link("JFK", "BCN", "2027-01-14", "2027-01-18"),
        dashboard_link=f"{DASH}#nation/ES",
    )
    return replace(base, **overrides)


# --------------------------------------------------------------------------- formatting


def test_formatters():
    assert fmt_trip("2027-01-14", "2027-01-18", 4) == "Thu Jan 14 → Mon Jan 18 · 4 nights"
    assert fmt_trip("2027-03-05", "2027-03-06", 1).endswith("1 night")
    assert fmt_usd(512) == "$512" and fmt_usd(1234.5) == "$1,235" and fmt_usd(780.4) == "$780"
    assert fmt_drop(34.4) == "−34%" and fmt_drop(34.5) == "−35%" and fmt_drop(-3.0) == "+3%" and fmt_drop(0.2) == "0%"
    assert fmt_carrier(view()) == "TAP Air Portugal (TP) · 1 stop"
    assert fmt_carrier(view(airline_name=None, stops=0)) == "TP · nonstop"
    assert fmt_carrier(view(airline=None, airline_name=None, stops=None)) == "Airline n/a"
    assert fmt_carrier(view(stops=2)).endswith("2 stops")


def test_health_line_from_interim_snapshot():
    assert fmt_health(HEALTH) == (
        "Run health: HEALTHY · 98.4% success over 380 requests · latency avg 312 ms / p95 790 ms"
    )
    assert fmt_health(None) == "Run health: n/a (telemetry unavailable)"
    assert fmt_health({"status": "ERROR"}) == "Run health: ERROR"
    empty = {"status": "ERROR", "success_pct": 0.0, "requests": {"total": 0}, "latency_ms": {"n": 0, "avg": 0, "p95": 0}}
    assert fmt_health(empty) == "Run health: ERROR · no provider requests recorded"


# --------------------------------------------------------------------------- Telegram


def test_telegram_card_exact_content():
    gf = google_flights_link("JFK", "BCN", "2027-01-14", "2027-01-18")
    assert telegram_card(view()) == "\n".join(
        [
            "\U0001f6a8 <b>STEAL</b> · <b>JFK → Barcelona, Spain</b>",
            "<b>$512</b> (was $780 median, −34%)",
            "Thu Jan 14 → Mon Jan 18 · 4 nights",
            "TAP Air Portugal (TP) · 1 stop",
            f'<a href="{gf}">Google Flights</a> · <a href="{DASH}#nation/ES">SkyWatch</a>',
        ]
    )


@pytest.mark.parametrize(("tier", "emoji"), [("STEAL", "\U0001f6a8"), ("GREAT_DEAL", "\U0001f525"), ("GOOD_DEAL", "✅")])
def test_tier_emoji(tier, emoji):
    assert telegram_card(view(tier=tier)).startswith(emoji)


def test_card_without_dashboard_url_omits_the_deep_link():
    card = telegram_card(view(dashboard_link=None))
    assert "SkyWatch</a>" not in card and "Google Flights</a>" in card


def test_telegram_html_is_escaped():
    nasty = view(city_name='<script>alert("x")</script>', nation="Bosnia & Herzegovina", airline_name="A&B <Air>")
    card = telegram_card(nasty)
    assert "<script>" not in card
    assert "&lt;script&gt;alert(&quot;x&quot;)&lt;/script&gt;" in card
    assert "Bosnia &amp; Herzegovina" in card and "A&amp;B &lt;Air&gt;" in card
    # Only the whitelisted tags remain.
    assert set(re.findall(r"</?([a-z]+)", card)) <= {"b", "a"}


def test_hostile_link_is_escaped_inside_href():
    card = telegram_card(view(google_flights_link='https://x.test/?a=1&b="2"'))
    assert 'href="https://x.test/?a=1&amp;b=&quot;2&quot;"' in card


def test_card_never_exceeds_telegram_limit():
    card = telegram_card(view(city_name="X" * 5000, nation="Y" * 3000))
    assert utf16_len(card) <= TELEGRAM_MAX_CHARS
    assert not re.search(r"&[a-z#0-9]*$", card.rstrip("…"))  # no dangling entity


def test_more_than_five_deals_gives_five_cards_and_one_digest():
    views = [view(key=f"JFK-C{i:02d}", city_name=f"City {i}", drop_pct=40 - i) for i in range(8)]
    messages = telegram_messages(views, max_cards=5, dashboard_url=DASH)
    assert len(messages) == 6
    assert "City 0" in messages[0] and "City 4" in messages[4]
    digest = messages[5]
    assert "3 more deals this run (8 total)" in digest
    assert all(f"City {i}" in digest for i in (5, 6, 7))
    assert "City 4" not in digest
    assert f'<a href="{DASH}">Open the SkyWatch dashboard</a>' in digest


def test_five_or_fewer_deals_are_cards_only():
    assert len(telegram_messages([view()] * 5, max_cards=5, dashboard_url=None)) == 5
    assert len(telegram_messages([view()], max_cards=5, dashboard_url=None)) == 1


def test_digest_is_truncated_to_the_limit():
    rest = [view(key=f"JFK-C{i:03d}", city_name=f"Somewhere Quite Long Named {i}") for i in range(300)]
    digest = telegram_digest(rest, total=305, dashboard_url=DASH)
    assert utf16_len(digest) <= TELEGRAM_MAX_CHARS
    listed = sum(1 for line in digest.splitlines() if "Somewhere Quite Long Named" in line)
    assert 0 < listed < 300
    assert f"… and {300 - listed} more" in digest
    assert digest.endswith("Open the SkyWatch dashboard</a>")


def test_build_deal_view_resolves_names_and_links():
    catalog = small_catalog()
    route = make_scored("JFK-BCN", 560, median=800.0, depart="2027-01-14", airline="TP", stops=0)
    v = build_deal_view(route, catalog, DASH)
    assert (v.city_name, v.nation, v.iso2, v.tier) == ("Barcelona", "Spain", "ES", "STEAL")
    assert (v.price_usd, v.median, v.drop_pct, v.nights) == (560, 800.0, 30.0, 4)
    assert v.airline_name == "TAP Air Portugal"
    assert v.dashboard_link == f"{DASH}#nation/ES"
    assert v.google_flights_link == route.fare.google_flights_link
    assert build_deal_view(route, catalog, None).dashboard_link is None
    gateway = build_deal_view(make_scored("EWR-NCE", 500, median=800.0, iso2="MC"), catalog, DASH)
    assert gateway.nation == "Monaco" and gateway.dashboard_link.endswith("#nation/MC")
    with pytest.raises(ValueError):
        build_deal_view(make_scored("JFK-BCN", 500, status="WARMING_UP", median=None), catalog, DASH)


# --------------------------------------------------------------------------- email


def test_drop_bands():
    assert [b.label for b in drop_bands(20)] == ["30%+ below median", "20–30% below median"]
    assert [b.label for b in drop_bands(35)] == ["35%+ below median"]


def _email(views, **ctx):
    context = {"now": NOW, "mode": "live", "dashboard_url": DASH, "health": HEALTH,
               "coverage": {"nations_total": 167, "live": 120}, "baseline_maturity_pct": 71.3, **ctx}
    return render_email(views, context, min_drop_pct=20)


def test_email_digest_groups_by_drop_band():
    views = [view(), view(key="EWR-LIS", city_name="Lisbon", nation="Portugal", tier="GREAT_DEAL", drop_pct=22.0)]
    mail = _email(views)
    assert mail.subject == "SkyWatch: 2 new flight deals · best −34% JFK → Barcelona"
    html = mail.html
    assert "best −34% JFK → Barcelona, Spain" in html  # hidden preheader
    steal_at = html.index("30%+ below median")
    great_at = html.index("20–30% below median")
    assert steal_at < html.index("Barcelona", steal_at) < great_at < html.index("Lisbon", great_at)
    assert "Lisbon" not in html[steal_at:great_at]
    assert html.count("Google Flights →</a>") == 2
    assert html.count("Open in SkyWatch</a>") == 2
    assert 'name="color-scheme" content="dark"' in html and "#060A12" in html
    assert "<style" not in html  # inline CSS only
    assert 'role="presentation"' in html  # table layout
    assert "Run health: HEALTHY · 98.4% success over 380 requests · latency avg 312 ms / p95 790 ms" in html
    assert "Coverage: 120/167 nations live · baseline maturity 71.3%" in html


def test_email_plain_text_alternative():
    mail = _email([view()])
    text = mail.text
    assert "SkyWatch · 1 new flight deal" in text
    assert "JFK → Barcelona, Spain" in text
    assert "$512 (was $780 median, −34%)" in text
    assert "Thu Jan 14 → Mon Jan 18 · 4 nights" in text
    assert f"Google Flights: {view().google_flights_link}" in text
    assert f"SkyWatch: {DASH}#nation/ES" in text
    assert "latency avg 312 ms / p95 790 ms" in text
    assert "<" not in text


def test_email_escapes_and_handles_missing_telemetry():
    mail = _email([view(city_name="<img src=x onerror=alert(1)>")], health=None, mode="mock")
    assert "<img" not in mail.html and "&lt;img src=x onerror=alert(1)&gt;" in mail.html
    assert "Run health: n/a" in mail.html
    assert mail.subject.startswith("[MOCK] ")


def test_email_requires_a_deal():
    with pytest.raises(ValueError):
        render_email([], {}, min_drop_pct=20)
