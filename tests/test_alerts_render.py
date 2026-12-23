"""Alert texts (ARCHITECTURE.md §8): the Telegram cards and digest, and the email with its plain-text alternative."""

from __future__ import annotations

import re
from dataclasses import replace
from datetime import timedelta, timezone
from html import escape, unescape
from html.parser import HTMLParser
from typing import Any

import pytest

from skywatch.alerts.render import (
    DealView,
    build_deal_view,
    email_subject,
    number_word,
    render_email,
    telegram_card,
    telegram_digest,
    telegram_messages,
)
from skywatch.colors import TIER_COLORS
from skywatch.models import Offer
from tests.fixtures.core import NOW, make_flight, make_offer, make_settings, small_catalog
from tests.fixtures.engine.factory import make_scored

SETTINGS = make_settings()
CATALOG = small_catalog()
DASH = "https://example.github.io/SkyWatch/"
KIWI = "https://www.kiwi.com/en/booking?token=abc&currency=usd"
REK = "REK:long_weekend"

LATAM, JAPAN = ("LATAM Airlines",), ("Japan Airlines",)
OVERNIGHT = Offer(
    price_usd=598,
    outbound=make_flight("JFK", "LIM", "2027-03-05T22:15", "2027-03-06T06:05", 470, (), LATAM),
    inbound=make_flight("LIM", "JFK", "2027-03-11T23:30", "2027-03-12T07:10", 460, (), LATAM),
    bags=None,
    link=KIWI,
)
DATE_LINE = Offer(
    price_usd=900,
    outbound=make_flight("JFK", "HND", "2027-05-20T13:00", "2027-05-21T16:05", 845, (), JAPAN),
    inbound=make_flight("HND", "JFK", "2027-06-06T00:05", "2027-06-05T23:50", 765, (), JAPAN),
    bags=None,
    link=KIWI,
)
WITH_STOPS = Offer(
    price_usd=1900,
    outbound=make_flight(
        "EWR", "FUN", "2027-05-20T23:25", "2027-05-22T14:50", 1405, ("LAX", "NAN"), ("Delta Air Lines", "Fiji Airways")
    ),
    inbound=make_flight("FUN", "JFK", "2027-06-06T15:40", "2027-06-06T23:40", 1440, ("NAN",), ("Fiji Airways",)),
    bags=None,
    link=KIWI,
)
# (trip, offer, usual price). Funafuti is one of the cities of kiwi.self_transfer.
DEALS: dict[str, tuple[str, Offer, float]] = {
    "example": (REK, make_offer(338, "2027-06-03", "2027-06-06", link=KIWI), 458.0),
    "overnight": ("LIM:break_8@spring-2027", OVERNIGHT, 800.0),
    "date-line": ("TYO:break_11@postgrad-2027", DATE_LINE, 1200.0),
    "stops": ("FUN:break_11@postgrad-2027", WITH_STOPS, 2500.5),
    "no-airlines": (REK, make_offer(338, "2027-06-03", "2027-06-06", airlines=((), ()), link=KIWI), 458.0),
    "no-booking-link": (REK, make_offer(338, "2027-06-03", "2027-06-06"), 458.0),
}
# The cards as the reader sees them.
CARDS = {
    "example": """\
🔥 GREAT DEAL · Reykjavik, Iceland
Long weekend · cheapest of your six home airports
$338 (usually $458, −26%)
Thu Jun 3 → Sun Jun 6 · 4 days
Out: Thu Jun 3, JFK 11:10 PM → KEF 8:55 AM (+1) · nonstop · 5 h 45 min · Icelandair
Back: Sun Jun 6, KEF 7:50 PM → JFK 10:05 PM · nonstop · 6 h 15 min · Icelandair
Kiwi.com · Google Flights · SkyWatch""",
    "overnight": """\
🔥 GREAT DEAL · Lima, Peru
Spring break, 8+ days · cheapest of your six home airports
$598 (usually $800, −25%)
Fri Mar 5 → Fri Mar 12 · 8 days
Out: Fri Mar 5, JFK 10:15 PM → LIM 6:05 AM (+1) · nonstop · 7 h 50 min · LATAM Airlines
Back: Thu Mar 11, LIM 11:30 PM → JFK 7:10 AM (+1) · nonstop · 7 h 40 min · LATAM Airlines
Kiwi.com · Google Flights · SkyWatch""",
    "date-line": """\
🔥 GREAT DEAL · Tokyo, Japan
After graduation, 11+ days · cheapest of your six home airports
$900 (usually $1,200, −25%)
Thu May 20 → Sat Jun 5 · 17 days
Out: Thu May 20, JFK 1:00 PM → HND 4:05 PM (+1) · nonstop · 14 h 5 min · Japan Airlines
Back: Sun Jun 6, HND 12:05 AM → JFK 11:50 PM (−1) · nonstop · 12 h 45 min · Japan Airlines
Kiwi.com · Google Flights · SkyWatch""",
    "stops": """\
🔥 GREAT DEAL · Funafuti, Tuvalu
After graduation, 11+ days · cheapest of your six home airports
$1,900 (usually $2,501, −24%)
Thu May 20 → Sun Jun 6 · 18 days
Out: Thu May 20, EWR 11:25 PM → FUN 2:50 PM (+2) · 2 stops · 23 h 25 min · Delta Air Lines, Fiji Airways
Back: Sun Jun 6, FUN 3:40 PM → JFK 11:40 PM · 1 stop · 24 h · Fiji Airways
Self-transfer possible
Kiwi.com · Google Flights · SkyWatch""",
}
CARDS["no-airlines"] = CARDS["example"].replace(" · Icelandair", "")
CARDS["no-booking-link"] = CARDS["example"].replace("Kiwi.com · ", "")

LATENCY = {"n": 25, "avg": 2312, "p50": 2280, "p95": 4790, "max": 6100}
CONTEXT = {
    "now": NOW,
    "run_day": "2027-01-20",
    "mode": "live",
    "dashboard_url": DASH,
    "health": {"status": "HEALTHY", "reasons": [], "requests": {"total": 25}, "latency_ms": LATENCY},
    "coverage": {"nations_total": 119, "live": 84},
    "baseline_maturity_pct": 71.3,
    "candidates_total": 2,
}
FOOTER = [
    "Run health: HEALTHY · 25 requests · latency avg 2312 ms / p95 4790 ms",
    "Coverage: 84/119 nations live · baseline maturity 71.3%",
]


def view(name: str = "example", *, dashboard_url: str | None = DASH, **changes: Any) -> DealView:
    """The view of one of DEALS; `offer` and `median` go into the trip, any other change into the view."""
    key, offer, median = DEALS[name]
    trip = make_scored(key, offer=changes.pop("offer", offer), median=changes.pop("median", median))
    trip.baseline["p25"] = 1.0  # no text names it
    return replace(build_deal_view(trip, CATALOG, SETTINGS, dashboard_url), **changes)


def shown(message: str) -> list[str]:
    """The lines of a Telegram message as the reader sees them."""
    return unescape(re.sub(r"<[^>]*>", "", message)).splitlines()


def units(message: str) -> int:
    return len(message.encode("utf-16-le")) // 2


class Page(HTMLParser):
    """The text of an HTML email, one line per block or link, and its links as (text, address)."""

    def __init__(self, document: str) -> None:
        super().__init__()
        self.lines, self.links = [""], []
        self.feed(document)
        self.close()
        self.lines = [line.strip() for line in self.lines if line.strip()]

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in ("title", "body", "div", "td", "br", "a"):
            self.lines.append("")
        if tag == "a":
            self.links.append(("", dict(attrs)["href"]))

    def handle_data(self, data: str) -> None:
        self.lines[-1] += data
        if self.lasttag == "a" and data.strip():
            self.links[-1] = (data, self.links[-1][1])


# ---- the Telegram card ------------------------------------------------------------------------------------------


@pytest.mark.parametrize("name", CARDS)
def test_the_card(name):
    assert "\n".join(shown(telegram_card(view(name)))) == CARDS[name]


def test_the_card_has_bold_marks_and_links():
    deal = view()
    first, _, price, *rest, links = telegram_card(deal).splitlines()
    assert first == "🔥 <b>GREAT DEAL</b> · <b>Reykjavik, Iceland</b>"
    assert price == "<b>$338</b> (usually $458, −26%)"
    assert rest == CARDS["example"].splitlines()[3:6]
    assert links.split(" · ") == [
        '<a href="https://www.kiwi.com/en/booking?token=abc&amp;currency=usd">Kiwi.com</a>',
        f'<a href="{escape(deal.google_flights_link)}">Google Flights</a>',
        '<a href="https://example.github.io/SkyWatch/#nation/IS">SkyWatch</a>',
    ]
    assert deal.google_flights_link.startswith("https://www.google.com/travel/flights?tfs=")


def test_without_a_dashboard_the_card_has_no_link_to_it():
    assert shown(telegram_card(view(dashboard_url=None)))[-1] == "Kiwi.com · Google Flights"
    assert shown(telegram_card(view("no-booking-link", dashboard_url=None)))[-1] == "Google Flights"


def out_line(**changes: Any) -> list[str]:
    """The parts of the line of the flight out."""
    card = telegram_card(view(offer=make_offer(338, "2027-06-03", "2027-06-06", **changes)))
    return shown(card)[4].removeprefix("Out: ").split(" · ")


@pytest.mark.parametrize(
    ("departs", "arrives", "text"),
    [
        ("00:00", "00:59", "JFK 12:00 AM → KEF 12:59 AM"),
        ("01:05", "11:59", "JFK 1:05 AM → KEF 11:59 AM"),
        ("12:00", "12:30", "JFK 12:00 PM → KEF 12:30 PM"),
        ("13:00", "23:59", "JFK 1:00 PM → KEF 11:59 PM"),
    ],
)
def test_times_have_a_twelve_hour_clock(departs, arrives, text):
    assert out_line(out_times=(departs, arrives, 0))[0] == f"Thu Jun 3, {text}"


@pytest.mark.parametrize(
    ("stops", "text"),
    [((), "nonstop"), (("LHR",), "1 stop"), (("LGW/LHR",), "1 stop"), (("ORD", "LAX", "NAN"), "3 stops")],
)
def test_a_change_of_airport_is_one_stop(stops, text):
    assert out_line(stops=(stops, ()))[1] == text


@pytest.mark.parametrize(
    ("minutes", "text"), [(50, "50 min"), (60, "1 h"), (61, "1 h 1 min"), (360, "6 h"), (1765, "29 h 25 min")]
)
def test_a_travel_time_leaves_out_what_is_zero(minutes, text):
    assert out_line(minutes=(minutes, 375))[2] == text


@pytest.mark.parametrize(
    ("tier", "emoji", "label"),
    [("STEAL", "🚨", "STEAL"), ("GREAT_DEAL", "🔥", "GREAT DEAL"), ("GOOD_DEAL", "✅", "GOOD DEAL")],
)
def test_every_deal_tier_has_its_emoji_label_and_color(tier, emoji, label):
    deal = view(tier=tier)
    assert telegram_card(deal).startswith(f"{emoji} <b>{label}</b> · ")
    assert deal.color == TIER_COLORS[tier]


@pytest.mark.parametrize(
    ("price", "median", "drop", "line"),
    [
        (1234, 1500.5, 17.7, "$1,234 (usually $1,501, −18%)"),
        (338, 458.0, 34.5, "$338 (usually $458, −35%)"),
        (338, 458.0, 0.4, "$338 (usually $458, 0%)"),
        (338, 458.0, -3.0, "$338 (usually $458, +3%)"),
    ],
)
def test_prices_are_whole_dollars_and_the_drop_is_a_whole_percent(price, median, drop, line):
    assert shown(telegram_card(view(median=median, price_usd=price, drop_pct=drop)))[2] == line


def test_the_home_airports_are_counted_as_a_word():
    two = {"origins": ["JFK", "EWR"], "home_areas": [["EWR", "JFK"]], "trips": {"class_day_from_hour": None}}
    assert build_deal_view(make_scored(), CATALOG, make_settings(two), DASH).home_airports == 2
    counts = {1: "one home airport", 2: "two home airports", 10: "ten home airports", 12: "12 home airports"}
    for count, text in counts.items():
        assert shown(telegram_card(view(home_airports=count)))[1] == f"Long weekend · cheapest of your {text}"
    words = ["one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten"]
    assert [number_word(n) for n in range(12)] == ["0", *words, "11"]


def test_a_single_day_is_not_plural():
    assert shown(telegram_card(view(days=1)))[3] == "Thu Jun 3 → Sun Jun 6 · 1 day"


def test_a_gateway_city_stands_with_the_nation_it_is_watched_for():
    trip = make_scored("NCE:break_8@spring-2027", 500, median=800.0)
    card = telegram_card(build_deal_view(trip, CATALOG, SETTINGS, "https://me.github.io/SkyWatch"))
    assert shown(card)[0] == "🚨 STEAL · Nice, Monaco"
    assert '<a href="https://me.github.io/SkyWatch/#nation/MC">SkyWatch</a>' in card


def test_a_trip_without_a_fare_or_scores_has_no_view():
    for trip in (make_scored(REK, None), make_scored(REK, 338, sample_days=2)):
        with pytest.raises(ValueError):
            build_deal_view(trip, CATALOG, SETTINGS, DASH)
    with pytest.raises(KeyError):
        build_deal_view(replace(make_scored(), city="XXX"), CATALOG, SETTINGS, DASH)


# ---- escaping and the length limit ------------------------------------------------------------------------------


def hostile_link(site: str) -> str:
    return f'https://{site}/"<b>&x'


def hostile_view() -> DealView:
    """Names and links with everything that HTML gives a meaning."""
    airlines, link = (("<i>Air</i> & Co",), ('"Sky"',)), hostile_link("kiwi.com")
    offer = make_offer(338, "2027-06-03", "2027-06-06", airlines=airlines, link=link)
    names = {"city_name": "<script>x</script>", "nation": "Bosnia & Herzegovina", "trip_label": "Break <u>8</u>"}
    links = {"google_flights_link": hostile_link("google.test"), "dashboard_link": hostile_link("nation.test")}
    return view(offer=offer, **links, **names)


def test_every_telegram_message_escapes_names_and_links():
    deal = hostile_view()
    card, digest = telegram_card(deal), telegram_digest([deal], total=6, dashboard_url=hostile_link("home.test"))
    for message, sites in ((card, ("kiwi.com", "google.test", "nation.test")), (digest, ("kiwi.com", "home.test"))):
        assert set(re.findall(r"</?([a-z]+)", message)) == {"a", "b"}
        assert "&lt;script&gt;x&lt;/script&gt;, Bosnia &amp; Herzegovina" in message
        assert "Break &lt;u&gt;8&lt;/u&gt; · " in message
        assert re.findall('href="([^"]*)"', message) == [f"https://{site}/&quot;&lt;b&gt;&amp;x" for site in sites]
    assert "5 h 45 min · &lt;i&gt;Air&lt;/i&gt; &amp; Co\n" in card and "· &quot;Sky&quot;\n" in card


def test_the_email_escapes_names_and_links():
    context = {**CONTEXT, "dashboard_url": hostile_link("home.test"), "health": {"status": "<u>DEGRADED</u>"}}
    mail = render_email([hostile_view()], context, min_drop_pct=20)
    page = Page(mail.html)
    place, label = "<script>x</script>, Bosnia & Herzegovina", "Break <u>8</u> · cheapest of your six home airports"
    assert not re.search("<(script|i|u)>", mail.html)
    assert {place, label, "Run health: <u>DEGRADED</u>"} <= set(page.lines)
    sites = ("kiwi.com", "google.test", "nation.test", "home.test")
    assert [address for _, address in page.links] == [hostile_link(site) for site in sites]
    assert place in mail.text and label in mail.text  # plain text needs no escapes


@pytest.mark.parametrize(("city", "nation"), [("X" * 3000, "Y & Z " * 300), ("&" * 2000, "Iceland"), ("🏝" * 2100, "&")])
def test_a_card_never_exceeds_the_limit_of_telegram(city, nation):
    card = telegram_card(view(city_name=city, nation=nation))
    assert 4000 < units(card) <= 4096
    assert "<" not in card and re.fullmatch(r"(?:[^&]|&amp;)*…", card)  # no tag and no entity is cut in half


def test_a_card_at_the_limit_stays_whole():
    room = 4096 - units(telegram_card(view(city_name="")))
    assert units(telegram_card(view(city_name="X" * room))) == 4096
    assert telegram_card(view(city_name="X" * (room + 1))) == f"🔥 GREAT DEAL · {'X' * (room + 1)}, Iceland"


# ---- the digest -------------------------------------------------------------------------------------------------


def test_more_deals_than_cards_go_into_one_digest():
    views = [view(name) for name in DEALS] + [view("no-booking-link")] * 2
    *cards, digest = telegram_messages(views, max_cards=1, dashboard_url=DASH)
    assert cards == [telegram_card(views[0])]
    assert shown(digest) == [
        "📋 SkyWatch digest · 7 more deals this run (8 total) · cheapest of your six home airports",
        "🔥 Lima, Peru · Spring break, 8+ days · $598 (−25%) · Mar 5 → Mar 12 · from JFK · Kiwi.com",
        "🔥 Tokyo, Japan · After graduation, 11+ days · $900 (−25%) · May 20 → Jun 5 · from JFK · Kiwi.com",
        "🔥 Funafuti, Tuvalu · After graduation, 11+ days · $1,900 (−24%) · May 20 → Jun 6 · from EWR · Kiwi.com",
        "🔥 Reykjavik, Iceland · Long weekend · $338 (−26%) · Jun 3 → Jun 6 · from JFK · Kiwi.com",
        *["🔥 Reykjavik, Iceland · Long weekend · $338 (−26%) · Jun 3 → Jun 6 · from JFK · Google Flights"] * 3,
        "Open the SkyWatch dashboard",
    ]
    links = [KIWI] * 4 + [views[-1].google_flights_link] * 3 + [DASH]
    assert re.findall(r'href="([^"]*)"', digest) == [escape(link) for link in links]
    assert digest.startswith("📋 <b>SkyWatch digest</b> · ") and "8+ days · <b>$598</b> (−25%) · " in digest


def test_as_many_deals_as_cards_need_no_digest():
    views = [view(name) for name in DEALS]
    assert telegram_messages(views, max_cards=6, dashboard_url=DASH) == [telegram_card(deal) for deal in views]
    assert telegram_messages([], max_cards=5, dashboard_url=DASH) == []


def test_the_best_deal_always_gets_a_card():
    card, digest = telegram_messages([view(), view("overnight")], max_cards=0, dashboard_url=None)
    assert card == telegram_card(view())
    assert shown(digest)[0].startswith("📋 SkyWatch digest · 1 more deal this run (2 total) · ")
    assert "dashboard" not in digest


def test_a_long_digest_ends_with_the_number_of_deals_it_leaves_out():
    many = [view(city_name=f"Somewhere With A Long Name {i}") for i in range(300)]
    digest = telegram_digest(many, total=305, dashboard_url=DASH)
    lines = shown(digest)
    listed = sum(line.startswith("🔥 Somewhere With A Long Name") for line in lines)
    assert 3700 < units(digest) <= 4096 and 5 < listed < 300
    assert lines[-2:] == [f"… and {300 - listed} more deals", "Open the SkyWatch dashboard"]
    three = [view(city_name="C" * 1200 + str(i)) for i in range(3)]  # only two of these lines fit
    assert shown(telegram_digest(three, total=8, dashboard_url=None))[-1] == "… and 1 more deal"


# ---- the email --------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("name", CARDS)
def test_the_email_holds_the_lines_of_the_card(name):
    deal = view(name)
    head, label, price, dates, *travel, links = CARDS[name].splitlines()
    addresses = [link for link in (DEALS[name][1].link, deal.google_flights_link, deal.dashboard_link) if link]
    mail = render_email([deal], CONTEXT, min_drop_pct=20)

    text = [line.strip() for line in mail.text.splitlines()]
    named_links = [f"{to}: {address}" for to, address in zip(links.split(" · "), addresses, strict=True)]
    assert text[text.index(head) : text.index("--") - 1] == [head, label, price, dates, *travel, *named_links]

    page = Page(mail.html)
    tier, place = head.split(" · ")
    amount, usual, drop = re.fullmatch(r"(\S+) \((usually \S+), (\S+)\)", price).groups()
    buttons = ["Book at Kiwi.com →", "Google Flights", "Open in SkyWatch"][-len(addresses) :]
    lines = page.lines[page.lines.index(tier) : page.lines.index(FOOTER[0])]
    assert lines == [tier, place, label, dates, *travel, amount, usual, drop, *buttons]
    assert page.links == [*zip(buttons, addresses, strict=True), ("Open the SkyWatch dashboard", DASH)]


def test_the_subject_names_the_best_deal():
    views = [view("overnight", median=1000.0), view()]
    assert email_subject([view()]) == "SkyWatch: 1 new flight deal · best −26% Reykjavik, Long weekend"
    subject = "SkyWatch: 2 new flight deals · best −40% Lima, Spring break, 8+ days"
    for mode, prefix in (("live", ""), ("mock", "[MOCK] "), ("demo", "[DEMO] ")):
        assert render_email(views, {**CONTEXT, "mode": mode}, min_drop_pct=20).subject == prefix + subject
    with pytest.raises(ValueError):
        render_email([], CONTEXT, min_drop_pct=20)


def test_the_deals_stand_in_groups_by_their_drop():
    views = [view("overnight", median=1000.0), view("date-line", median=1285.7), view()]  # 40.2, 30.0 and 26.2
    mail = render_email(views, CONTEXT, min_drop_pct=20)
    expected = [
        "30% or more below the usual price · 2 deals",
        "Lima, Peru",
        "Tokyo, Japan",
        "20 to 30% below the usual price · 1 deal",
        "Reykjavik, Iceland",
    ]
    assert [line for line in Page(mail.html).lines if line in expected] == expected
    order = [mail.text.index(part) for part in expected]
    assert order == sorted(order)
    assert "30% or more" not in render_email(views[2:], CONTEXT, min_drop_pct=20).text
    high = Page(render_email(views, CONTEXT, min_drop_pct=35).html).lines
    assert "35% or more below the usual price · 3 deals" in high and not any("to 30%" in line for line in high)


def test_the_email_starts_with_the_run_and_ends_with_its_health():
    mail = render_email([view()], {**CONTEXT, "now": NOW.astimezone(timezone(timedelta(hours=-5)))}, min_drop_pct=20)
    assert mail.text.splitlines()[:2] == ["SkyWatch · 1 new flight deal", "Wed Jan 20, 2027 · 16:17 UTC"]
    assert mail.text.endswith("\n--\n" + "\n".join([*FOOTER, f"Dashboard: {DASH}"]) + "\n")
    lines = Page(mail.html).lines
    assert lines[-3:] == [*FOOTER, "Open the SkyWatch dashboard"]
    assert "Wed Jan 20, 2027 · 16:17 UTC" in lines and "[LIVE]" not in mail.html + mail.text
    mock = render_email([view()], {**CONTEXT, "mode": "mock"}, min_drop_pct=20)
    assert "SKYWATCH [MOCK]" in Page(mock.html).lines and mock.text.startswith("SkyWatch [MOCK] · 1 new flight deal\n")


def test_the_footer_names_only_what_the_run_knows():
    degraded = {"status": "DEGRADED", "reasons": ["the source refused 1 request"], "requests": {"total": 1}}
    degraded["latency_ms"] = {"n": 0, "avg": 0, "p50": 0, "p95": 0, "max": 0}
    one = {**CONTEXT, "health": degraded, "coverage": {"nations_total": 1, "live": 0}, "baseline_maturity_pct": None}
    text = render_email([view()], one, min_drop_pct=20).text
    assert "\n--\nRun health: DEGRADED · the source refused 1 request · 1 request\nCoverage: 0/1 nation live\n" in text
    bare = render_email([view(dashboard_url=None)], {}, min_drop_pct=20)
    assert bare.text.endswith("\n--\nRun health: not available\n")
    assert Page(bare.html).lines[-1] == "Run health: not available" and "dashboard" not in bare.html


def test_the_email_is_a_dark_page_with_inline_styles():
    document = render_email([view()], CONTEXT, min_drop_pct=20).html
    assert document.startswith("<!DOCTYPE html>") and "<style" not in document and "<script" not in document
    assert '<meta name="color-scheme" content="dark">' in document and "background-color:#060A12" in document
    assert f"background-color:{TIER_COLORS['GREAT_DEAL']}" in document  # the first button has the color of the tier
