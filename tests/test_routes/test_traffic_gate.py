"""The request-class gate (`mimir.web.traffic_gate`) and its hook.

Clocks are injected; nothing sleeps. Values in the access log are parsed
as JSON and compared, never substring-matched."""

import json
import logging
import time
from types import SimpleNamespace

import pytest

from mimir import traffic_rules as tr
from mimir.config import Settings
from mimir.traffic_rules import SLOTS
from mimir.web import crawler_budget, hooks
from mimir.web.crawler_budget import CrawlerBudget
from mimir.web.traffic_gate import (
    ADMITTED,
    DENIED,
    HOMEPAGE_LINK_ENDPOINTS,
    OBSERVED,
    REFUNDED_REDIRECT_ENDPOINTS,
    REFUSED,
    TrafficGate,
    _refers_to_home,
    _refers_to_itself,
    _Rule,
)

UA = "Mozilla/5.0 (X11; Linux x86_64) ExampleBrowser/1.0"
NAV = {"Sec-Fetch-Site": "none", "Sec-Fetch-Mode": "navigate"}
WALL = 1_800_000_000


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def _row(id=1, name="r", slot=0, mode="observe", per_minute=None, **match):
    fields = dict.fromkeys(tr.FIELDS)
    fields.update(mode=mode, per_minute=per_minute, enabled=True, **match)
    return SimpleNamespace(
        id=id, name=name, slot=slot, created_at=WALL - 10, updated_at=WALL, **fields
    )


def _v(gate, *args):
    """`check` as (rule name, action), for comparing against literals."""
    v = gate.check(*args)
    return None if v is None else (v[0].name, v[1])


def _gate(rows, clock=None, path=None, refresh=30, **kw):
    rows_box = {"rows": rows}
    gate = TrafficGate(
        enabled=True,
        refresh_sec=refresh,
        shared_path=path,
        loader=lambda: [_Rule.from_row(r) for r in rows_box["rows"]],
        clock=clock or Clock(),
        wall=lambda: WALL,
        **kw,
    )
    gate.rows = rows_box  # lets a test swap the table under the gate
    return gate


# ----- matching -----------------------------------------------------------


@pytest.mark.parametrize(
    "match,headers,path,hit",
    [
        ({"sec_fetch_site": "none"}, NAV, "/", True),
        ({"sec_fetch_site": "none"}, {"Sec-Fetch-Site": "None"}, "/", True),
        ({"sec_fetch_site": "none"}, {}, "/", False),
        ({"referrer": "absent"}, NAV, "/", True),
        ({"referrer": "absent"}, {**NAV, "Referer": "https://x/"}, "/", False),
        ({"referrer": "present"}, {**NAV, "Referer": "https://x/"}, "/", True),
        ({"referrer": "present"}, NAV, "/", False),
        ({"accept_language": "xx"}, {"Accept-Language": "xx"}, "/", True),
        ({"accept_language": "xx"}, {"Accept-Language": "xx,yy"}, "/", False),
        ({"ua_exact": [UA]}, NAV, "/", True),
        ({"ua_exact": [UA + " "]}, NAV, "/", False),
        ({"ua_contains": ["Nope", "ExampleBrowser/"]}, NAV, "/", True),
        ({"ua_contains": ["Nope"]}, NAV, "/", False),
        ({"sec_fetch_site": "none", "path_prefix": "/lkml/"}, NAV, "/lkml/x", True),
        ({"sec_fetch_site": "none", "path_prefix": "/lkml/"}, NAV, "/netdev/", False),
        ({"sec_fetch_site": "none", "path_not": "/static/"}, NAV, "/static/a", False),
        # Every field is ANDed: one miss is a miss.
        ({"sec_fetch_site": "none", "sec_fetch_mode": "cors"}, NAV, "/", False),
    ],
)
def test_match(match, headers, path, hit):
    rule = _Rule.from_row(_row(**match))
    assert rule.matches(UA, headers, path) is hit


SELF = {"referrer": "self"}
HOST = "archive.example"
ORIGIN = "https://" + HOST


@pytest.mark.parametrize(
    "referer,path,query,hit",
    [
        (ORIGIN + "/lkml/2026/1/2", "/lkml/2026/1/2", "", True),
        ("https://ARCHIVE.example/lkml/", "/lkml/", "", True),
        # Another site's page at the same address is a link, not a reload.
        ("https://other.example/lkml/2026/1/2", "/lkml/2026/1/2", "", False),
        # Browsers cut a cross-origin Referer to the origin by default.
        ("https://other.example/", "/", "", False),
        (ORIGIN + "/", "/", "", True),
        (ORIGIN + "/lkml/2026/1/2", "/lkml/2026/1/3", "", False),
        (ORIGIN + "/lkml/?page=2", "/lkml/", "page=2", True),
        (ORIGIN + "/lkml/?page=2", "/lkml/", "page=3", False),
        (ORIGIN + "/lkml/?page=2", "/lkml/", "", False),
        (ORIGIN + "/lkml/", "/lkml/", "page=2", False),
        # Werkzeug hands the hook a decoded path; the Referer stays encoded.
        (ORIGIN + "/lkml/a%20b", "/lkml/a b", "", True),
        (ORIGIN + "/lkml/a%20b", "/lkml/a%20b", "", False),
        # The query is raw on both sides: never decoded.
        (ORIGIN + "/s?q=a%20b", "/s", "q=a%20b", True),
        (ORIGIN + "/s?q=a%20b", "/s", "q=a b", False),
        # Unparseable (an unclosed IPv6 bracket): no match, fail open.
        ("https://[::1/lkml/", "/lkml/", "", False),
        ("", "/lkml/", "", False),
        (None, "/lkml/", "", False),
    ],
)
def test_refers_to_itself(referer, path, query, hit):
    assert _refers_to_itself(referer, HOST, path, query) is hit


def test_refers_to_itself_needs_a_site_host():
    # Without SITE_BASE_URL there is no host to compare: fail open.
    assert _refers_to_itself(ORIGIN + "/x", HOST, "/x", "") is True  # precondition
    assert _refers_to_itself(ORIGIN + "/x", "", "/x", "") is False
    # A host-less (relative) Referer would otherwise equal the empty host.
    assert _refers_to_itself("/x", "", "/x", "") is False


@pytest.mark.parametrize(
    "base,host",
    [
        ("https://Archive.example/", HOST),
        ("https://archive.example \n", HOST),
        # The port stays: a Referer names it whenever the URL has one.
        ("http://localhost:5000", "localhost:5000"),
        ("", ""),
    ],
)
def test_site_host_comes_from_site_base_url(base, host):
    assert TrafficGate.from_settings(Settings(site_base_url=base))._site_host == host


def test_ported_site_host_needs_the_port():
    ref = "http://localhost:5000/x"
    assert _refers_to_itself(ref, "localhost:5000", "/x", "") is True
    assert _refers_to_itself(ref, "localhost", "/x", "") is False


def test_enabled_gate_warns_when_self_cannot_match(monkeypatch, caplog):
    monkeypatch.setattr(crawler_budget, "shared_dir", lambda: "/nonexistent-dir")
    with caplog.at_level(logging.WARNING, logger="mimir.web.traffic_gate"):
        TrafficGate.from_settings(Settings(traffic_rules_enabled=True))
    assert any(
        "referrer=self or referrer=origin match nothing" in r.message
        for r in caplog.records
    )
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="mimir.web.traffic_gate"):
        TrafficGate.from_settings(
            Settings(traffic_rules_enabled=True, site_base_url=ORIGIN)
        )
    assert not any("referrer=self" in r.message for r in caplog.records)


@pytest.mark.parametrize("self_ref", [True, False])
def test_match_referrer_self(self_ref):
    rule = _Rule.from_row(_row(**SELF))
    assert rule.matches(UA, NAV, "/", self_ref) is self_ref


def test_hook_matches_a_self_referrer_with_its_query(client, monkeypatch, access_lines):
    tr.add_rule("retry", {"mode": "deny", "referrer": "self"})
    _install(monkeypatch)
    page = "/lkml/?page=2"
    ua = {"User-Agent": UA}
    assert client.get(page, headers={**ua, "Referer": ORIGIN + page}).status_code == 403
    other = {**ua, "Referer": ORIGIN + "/lkml/?page=3"}
    assert client.get(page, headers=other).status_code != 403
    seen = [(line["rule"], line["rule_action"]) for line in access_lines]
    assert seen == [("retry", DENIED), (None, None)]


@pytest.mark.parametrize(
    "referer,host,hit",
    [
        (ORIGIN + "/", HOST, True),
        (ORIGIN, HOST, True),
        ("https://ARCHIVE.example/", HOST, True),
        # Any path or query on the Referer is a page other than the front.
        (ORIGIN + "/lkml/", HOST, False),
        (ORIGIN + "/?page=2", HOST, False),
        # Browsers cut a cross-origin Referer to the bare origin.
        ("https://other.example/", HOST, False),
        ("https://[::1/", HOST, False),
        ("", HOST, False),
        (None, HOST, False),
        # Without SITE_BASE_URL there is no host to compare: fail open.
        (ORIGIN + "/", "", False),
        ("/", "", False),
    ],
)
def test_refers_to_home(referer, host, hit):
    assert _refers_to_home(referer, host) is hit


@pytest.mark.parametrize("origin_ref", [True, False])
def test_match_referrer_origin(origin_ref):
    rule = _Rule.from_row(_row(referrer="origin"))
    # Each flag answers only its own value: self_ref never stands in.
    assert rule.matches(UA, NAV, "/", not origin_ref, origin_ref) is origin_ref


def test_hook_matches_origin_only_off_the_front_pages_links(
    client, monkeypatch, access_lines, inbox_name
):
    tr.add_rule("home", {"mode": "deny", "referrer": "origin"})
    _install(monkeypatch)
    home = {"User-Agent": UA, "Referer": ORIGIN + "/"}
    # A thread address that does not exist: routed, but not an endpoint
    # the front page links, so it stands in for a message page.
    deep = f"/{inbox_name}/2026/01/999999999/t"
    linked = f"/{inbox_name}/"
    assert "web.inbox_dashboard" in HOMEPAGE_LINK_ENDPOINTS  # precondition
    assert client.get(deep, headers=home).status_code == 403
    assert client.get(linked, headers=home).status_code != 403
    other = {"User-Agent": UA, "Referer": ORIGIN + "/inboxes/"}
    assert client.get(deep, headers=other).status_code != 403
    seen = [(line["rule"], line["rule_action"]) for line in access_lines]
    assert seen == [("home", DENIED), (None, None), (None, None)]


# Written by the whole-diff reviewer, red against the first cut: the front
# page's form and the icons in its <head> carry the bare-origin Referer too.
@pytest.mark.parametrize(
    "path",
    [
        "/m/?id=nobody-home@example.com",  # the front page's GET <form>
        "/favicon.svg",  # <link rel="icon">
        "/apple-touch-icon.png",  # <link rel="apple-touch-icon">
    ],
)
def test_origin_spares_front_page_subresources_and_form(
    client, monkeypatch, access_lines, path
):
    tr.add_rule("home", {"mode": "deny", "referrer": "origin"})
    _install(monkeypatch)
    home = {"User-Agent": UA, "Referer": ORIGIN + "/"}
    assert (
        client.get("/no-such-page/x", headers=home).status_code == 403
    )  # precondition
    assert client.get(path, headers=home).status_code != 403, path


def test_message_id_lookup_redirect_drops_the_referer(client, tmp_path):
    # A browser keeps the form page's Referer across the redirect unless the
    # redirect's own Referrer-Policy says otherwise; from `/` that Referer
    # would make the message page look like a forged front-page click.
    from tests.test_routes._helpers import _ingest_one_article

    _ingest_one_article(tmp_path, "alpha", "lookup-ref@example.com")
    r = client.get("/m/?id=lookup-ref@example.com", headers={"Referer": ORIGIN + "/"})
    assert r.status_code == 301  # precondition: the redirect leg
    assert r.headers["Referrer-Policy"] == "no-referrer"
    # Other pages keep the site-wide policy.
    assert (
        client.get("/").headers["Referrer-Policy"] == "strict-origin-when-cross-origin"
    )


# Elements whose URL a browser on the page requests or navigates to.
_REQUEST_ATTRS = {"a": "href", "form": "action", "img": "src", "script": "src"}
# <link> rels a browser fetches by itself (`alternate`, `canonical` are not).
_FETCHED_RELS = {"icon", "apple-touch-icon", "stylesheet", "preload", "manifest"}


def test_homepage_link_endpoints_cover_every_front_page_request(
    client, monkeypatch, tmp_path
):
    """Every URL the front page makes a browser request, with every linking
    section populated (real seeded subsystem activity; the cache-only
    sections fed through the view's own path helpers), maps to an endpoint
    `referrer=origin` spares."""
    from datetime import UTC, datetime, timedelta
    from urllib.parse import urljoin, urlsplit

    from sqlalchemy import select
    from werkzeug.exceptions import NotFound
    from werkzeug.routing import RequestRedirect

    from mimir.config import settings
    from mimir.dashboard import daily_volume
    from mimir.extensions import SessionLocal
    from mimir.models import Article, Inbox
    from mimir.subsystems_dashboard import most_active_subsystems_global
    from mimir.web.crawler_budget import EXEMPT_ENDPOINTS
    from mimir.web.routes import dashboards
    from tests._dom import parse
    from tests.test_routes._helpers import _ingest_one_article, _seed_subsystem

    _seed_subsystem(
        "BCACHEFS",
        "Supported",
        files=["fs/bcachefs/"],
        maintainers=[("M", "Kent Overstreet", "kent@kernel.org")],
    )
    body = b"diff --git a/fs/bcachefs/a.c b/fs/bcachefs/a.c\n@@ -1 +1 @@\n-x\n+y\n"
    art_id, _ = _ingest_one_article(
        tmp_path, "alpha", "home-guard@example.com", body=body
    )
    with SessionLocal() as s:
        s.get(Article, art_id).date = datetime.now(UTC) - timedelta(hours=2)
        s.commit()
        most_active_subsystems_global(s, days=7, limit=12, force=True)
        for inbox in s.execute(select(Inbox)).scalars():
            daily_volume(s, inbox, 30, force=True)  # the busiest-inbox cards
    monkeypatch.setattr(
        dashboards,
        "most_active_maintainers",
        lambda *a, **k: [
            {
                "address": "kent@kernel.org",
                "name": "Kent Overstreet",
                "message_count": 3,
                "review_count": 1,
            }
        ],
    )
    monkeypatch.setattr(dashboards, "front_releases", lambda: [("v6.18", "2026-11-30")])
    # Set, so a link written absolute to our own site is resolved below.
    monkeypatch.setattr(settings, "site_base_url", ORIGIN)

    page = parse(client.get("/").data.decode())
    # Fixture precondition: every section that links is on the page.
    # (The maintainer list also carries the `front-subsystems` class.)
    lists = page.find_all("ul", cls="front-subsystems")
    assert len(lists) == 2 and all(ul.find_all("a") for ul in lists)
    assert page.find("ul", cls="front-maintainers").find_all("a")
    assert page.find("ul", cls="front-releases").find_all("a")
    assert page.find_all("a", cls="front-card")
    assert page.find_all("form")

    urls = []
    for node in page.iter():
        if node.tag == "link":
            if _FETCHED_RELS & set((node.attrs.get("rel") or "").split()):
                urls.append(node.attrs.get("href"))
        elif node.tag in _REQUEST_ATTRS:
            urls.append(node.attrs.get(_REQUEST_ATTRS[node.tag]))
        urls.extend(v for k, v in node.attrs.items() if k.startswith("hx-get"))
    adapter = client.application.url_map.bind("localhost")
    endpoints = {}
    for url in filter(None, urls):
        # Resolved as the browser does, against the page: relative links
        # and absolute links to our own host both count.
        target = urlsplit(urljoin(ORIGIN + "/", url))
        if target.netloc not in (HOST, "localhost"):
            continue  # another site: its Referer is not ours to judge
        try:
            endpoint, _ = adapter.match(target.path, method="GET")
        except RequestRedirect, NotFound:
            # The gate runs before routing redirects, so it sees no
            # endpoint for a URL Werkzeug would redirect: the front page
            # must emit canonical URLs, and anything else fails here.
            endpoint = None
        endpoints.setdefault(endpoint, url)
    # Count, not just subset: the sections above produced several kinds.
    assert len(endpoints) >= 10, endpoints
    spared = HOMEPAGE_LINK_ENDPOINTS | EXEMPT_ENDPOINTS
    missing = {e: u for e, u in endpoints.items() if e not in spared}
    assert not missing, sorted(missing.items())


def test_homepage_link_endpoints_all_exist(client):
    names = {r.endpoint for r in client.application.url_map.iter_rules()}
    assert HOMEPAGE_LINK_ENDPOINTS <= names, HOMEPAGE_LINK_ENDPOINTS - names


def test_match_is_linear_on_hostile_user_agents():
    # The needle almost matches everywhere, at the longest needle and the
    # most of them the validator allows (512 bytes, 32). A naive search
    # costs needle length times UA length and takes seconds here; the gate's
    # `in` is linear and takes milliseconds. Measured 2026-12-25 on a laptop:
    # 0.009 s for these 2 rounds against 2.2 s for a slice-compare search.
    # CI ran an earlier form of this test about 11x slower, hence the bound.
    needles = ["a" * 511 + "b"] * tr._MAX_LIST
    assert len(needles[0]) == tr._MAX_UA  # precondition: the real worst case
    rule = _Rule.from_row(_row(ua_contains=needles))
    ua = "a" * 400_000
    start = time.perf_counter()
    for _ in range(2):
        assert not rule.matches(ua, {}, "/")
    assert time.perf_counter() - start < 1


# ----- modes, order, lifecycle -------------------------------------------


def test_modes_and_first_match_wins():
    gate = _gate(
        [
            _row(1, "watch", 0, sec_fetch_site="none", path_prefix="/w/"),
            _row(2, "block", 1, mode="deny", sec_fetch_site="none"),
        ]
    )
    assert _v(gate, UA, NAV, "/w/x") == ("watch", OBSERVED)
    assert _v(gate, UA, NAV, "/other") == ("block", DENIED)
    assert gate.check(UA, {}, "/other") is None


def test_inactive_rules_do_not_apply():
    disabled = _row(1, "off", 0, sec_fetch_site="none")
    disabled.enabled = False
    retired = _row(2, "old", 1, sec_fetch_site="none", disable_at=WALL)
    later = _row(3, "live", 2, sec_fetch_site="none", disable_at=WALL + 1)
    gate = _gate([disabled, retired, later])
    assert _v(gate, UA, NAV, "/") == ("live", OBSERVED)


def test_budget_refuses_past_rate_and_refills():
    clock = Clock()
    gate = _gate([_row(mode="budget", per_minute=60, sec_fetch_site="none")], clock)
    # 60/min holds 10 s of burst: ten admitted, then refused.
    verdicts = [gate.check(UA, NAV, "/")[1] for _ in range(11)]
    assert verdicts == [ADMITTED] * 10 + [REFUSED]
    clock.now += 1  # one token back
    assert gate.check(UA, NAV, "/")[1] == ADMITTED
    assert gate.check(UA, NAV, "/")[1] == REFUSED


def test_disabled_gate_never_reads_rules():
    def boom():
        raise AssertionError("loader called")

    gate = TrafficGate(enabled=False, refresh_sec=30, loader=boom)
    assert gate.check(UA, NAV, "/") is None


# ----- refresh ------------------------------------------------------------


def test_refresh_picks_up_edits_and_keeps_last_good_set(caplog):
    clock = Clock()
    gate = _gate([_row(sec_fetch_site="none")], clock)
    assert _v(gate, UA, NAV, "/") == ("r", OBSERVED)

    gate.rows["rows"] = [_row(mode="deny", sec_fetch_site="none")]
    clock.now += 29
    assert _v(gate, UA, NAV, "/") == ("r", OBSERVED)  # not yet re-read
    clock.now += 1
    assert _v(gate, UA, NAV, "/") == ("r", DENIED)

    def broken():
        raise RuntimeError("database is locked")

    gate._loader = broken
    clock.now += 30
    with caplog.at_level(logging.WARNING, "mimir.web.traffic_gate"):
        assert _v(gate, UA, NAV, "/") == ("r", DENIED)
    assert any("refresh failed" in r.getMessage() for r in caplog.records)


def test_rate_edit_keeps_tokens_and_new_owner_starts_full():
    clock = Clock()
    gate = _gate([_row(mode="budget", per_minute=60, sec_fetch_site="none")], clock)
    for _ in range(10):
        gate.check(UA, NAV, "/")
    assert gate.check(UA, NAV, "/")[1] == REFUSED

    # Same rule, new rate: the drained bucket stays drained.
    gate.rows["rows"] = [_row(mode="budget", per_minute=120, sec_fetch_site="none")]
    clock.now += 30
    gate.check(UA, NAV, "/")  # refresh, charges the 30 s of refill
    drained = gate._buckets[0].tokens
    assert drained < gate._buckets[0].capacity

    # A different rule in the same slot starts with a full bucket.
    gate.rows["rows"] = [
        _row(9, "new", 0, mode="budget", per_minute=120, sec_fetch_site="none")
    ]
    clock.now += 30
    gate._refresh()
    assert gate._buckets[0].tokens == gate._buckets[0].capacity


def test_workers_share_one_budget(tmp_path):
    # Two gates on one file stand in for two workers.
    path = str(tmp_path / "rules")
    clock = Clock()
    rows = [_row(mode="budget", per_minute=60, sec_fetch_site="none")]
    a, b = _gate(rows, clock, path), _gate(rows, clock, path)
    verdicts = [g.check(UA, NAV, "/")[1] for g in (a, b) * 6]
    assert verdicts.count(ADMITTED) == 10
    assert verdicts[-2:] == [REFUSED, REFUSED]


def test_split_buckets_hold_their_share():
    # Per-worker fallback: each of 4 workers holds a quarter of 240/min,
    # i.e. 60/min with 10 tokens of burst, so the host total still holds.
    rows = [_row(mode="budget", per_minute=240, sec_fetch_site="none")]
    gate = _gate(rows, split=4)
    verdicts = [gate.check(UA, NAV, "/")[1] for _ in range(11)]
    assert verdicts == [ADMITTED] * 10 + [REFUSED]


def test_from_settings_falls_back_to_split_buckets(monkeypatch, caplog):
    monkeypatch.setattr(crawler_budget, "shared_dir", lambda: "/nonexistent-dir")
    s = Settings(traffic_rules_enabled=True, WORKERS=4)
    with caplog.at_level(logging.WARNING):
        gate = TrafficGate.from_settings(s)
    assert gate.enabled and gate._split == 4
    assert TrafficGate.from_settings(Settings()).enabled is False


# ----- the hook -----------------------------------------------------------


@pytest.fixture
def access_lines():
    captured = []

    class Capture(logging.Handler):
        def emit(self, record):
            captured.append(json.loads(record.getMessage()))

    # Production condition: root at WARNING with no handler; the access
    # logger is the dedicated one with its own INFO handler.
    root = logging.getLogger()
    prior = root.level
    root.setLevel(logging.WARNING)
    logger = logging.getLogger("mimir.request")
    handler = Capture()
    logger.addHandler(handler)
    try:
        yield captured
    finally:
        logger.removeHandler(handler)
        root.setLevel(prior)


def _install(monkeypatch, crawler_total=0, **crawler_kw):
    # The real loader against the test database: the read path is in scope.
    gate = TrafficGate(enabled=True, refresh_sec=30, site_host=HOST)
    monkeypatch.setattr(hooks, "_traffic_gate", gate)
    monkeypatch.setattr(
        hooks,
        "_crawler_gate",
        CrawlerBudget(crawler_total, {"Applebot": 10}, 1, 120, **crawler_kw),
    )
    return gate


def test_hook_denies_budgets_and_logs(client, monkeypatch, access_lines):
    tr.add_rule("blocked", {"mode": "deny", "path_prefix": "/lkml/"})
    tr.add_rule("capped", {"mode": "budget", "per_minute": 6, "sec_fetch_site": "none"})
    _install(monkeypatch)

    r = client.get("/lkml/", headers={"User-Agent": UA})
    assert r.status_code == 403
    assert r.headers["Cache-Control"] == "no-store"

    statuses = [
        client.get("/", headers={"User-Agent": UA, **NAV}).status_code for _ in range(2)
    ]
    assert statuses == [200, 429]

    plain = client.get("/", headers={"User-Agent": UA})
    assert plain.status_code == 200

    seen = [(line["path"], line["rule"], line["rule_action"]) for line in access_lines]
    assert seen == [
        ("/lkml/", "blocked", DENIED),
        ("/", "capped", ADMITTED),
        ("/", "capped", REFUSED),
        ("/", None, None),
    ]


@pytest.mark.parametrize("crawler_total", [0, 100])
def test_hook_leaves_declared_crawlers_and_exempt_endpoints(
    client, monkeypatch, crawler_total
):
    # Crawler budget off (the default) and on: a declared crawler is the
    # crawler gate's either way.
    tr.add_rule("everything", {"mode": "deny", "ua_contains": ["Mozilla/"]})
    _install(monkeypatch, crawler_total=crawler_total)
    bot = "Mozilla/5.0 (compatible; Applebot/0.1)"
    assert client.get("/", headers={"User-Agent": bot}).status_code == 200
    assert client.get("/robots.txt", headers={"User-Agent": UA}).status_code == 200
    assert client.get("/", headers={"User-Agent": UA}).status_code == 403


def test_hook_is_inert_when_disabled(client, monkeypatch):
    tr.add_rule("everything", {"mode": "deny", "ua_contains": ["Mozilla/"]})
    monkeypatch.setattr(
        hooks, "_traffic_gate", TrafficGate(enabled=False, refresh_sec=30)
    )
    assert client.get("/", headers={"User-Agent": UA}).status_code == 200


def test_header_bucket_request_is_charged_once(client, monkeypatch):
    tr.add_rule(
        "fake-click",
        {
            "mode": "budget",
            "per_minute": 600,
            "sec_fetch_site": "none",
            "referrer": "present",
        },
    )
    gate = _install(monkeypatch, crawler_total=100, impossible_headers_pct=100)
    crawler = hooks._crawler_gate
    headers = {
        "User-Agent": UA,
        "Sec-Fetch-Site": "none",
        "Referer": "https://example.invalid/",
    }
    assert client.get("/", headers=headers).status_code == 200
    imp = crawler._impossible
    # Precondition: the crawler gate charged it.
    assert imp.tokens < imp.capacity
    # The rule never saw it, so its bucket was never even built.
    assert gate._buckets.get(0) is None or (
        gate._buckets[0].tokens == gate._buckets[0].capacity
    )


def test_client_hint_contradiction_is_charged_once(client, monkeypatch):
    # The hook must hand the hint to both owns() and check(): a request the
    # crawler gate charged and a rule also charged would pay twice.
    tr.add_rule(
        "android-shape",
        {"mode": "budget", "per_minute": 600, "ua_contains": ["Android"]},
    )
    gate = _install(monkeypatch, crawler_total=100, impossible_headers_pct=100)
    crawler = hooks._crawler_gate
    headers = {
        "User-Agent": "Mozilla/5.0 (Linux; Android 14) ExampleBrowser/1.0",
        "Sec-CH-UA-Platform": '"Windows"',
    }
    assert client.get("/", headers=headers).status_code == 200
    imp = crawler._impossible
    assert imp.tokens < imp.capacity  # precondition: the crawler gate charged it
    assert gate._buckets.get(0) is None or (
        gate._buckets[0].tokens == gate._buckets[0].capacity
    )
    # And a consistent one goes to the rule, not the crawler gate.
    before = imp.tokens
    headers["Sec-CH-UA-Platform"] = '"Android"'
    assert client.get("/", headers=headers).status_code == 200
    assert imp.tokens >= before
    assert gate._buckets[0].tokens < gate._buckets[0].capacity


def test_stale_worker_charges_nothing_into_a_reused_slot(tmp_path):
    path = str(tmp_path / "rules")
    clock = Clock()
    x = [_row(1, "x", 0, mode="budget", per_minute=60, sec_fetch_site="none")]
    a, b = _gate(x, clock, path), _gate(x, clock, path)
    a.check(UA, NAV, "/")
    b.check(UA, NAV, "/")
    y = [_row(2, "y", 0, mode="budget", per_minute=60, path_prefix="/y/")]
    clock.now += 30
    b.rows["rows"] = y
    b._refresh()  # b sees Y first and fills the slot
    a._next_refresh = float("inf")  # a has not reached its refresh yet
    assert a.check(UA, NAV, "/") is None  # stale: no verdict, no charge
    assert b._buckets[0].tokens == b._buckets[0].capacity
    assert a._next_refresh <= clock.now  # a re-reads on its next request
    a.rows["rows"] = y  # what that re-read finds in the real table
    for _ in range(10):
        assert a.check(UA, NAV, "/") is None  # X's class matches no rule now
    assert _v(b, UA, {}, "/y/p") == ("y", ADMITTED)
    assert b._buckets[0].tokens >= b._buckets[0].capacity - 1


def _stale_pair(tmp_path, extra=()):
    path = str(tmp_path / "rules")
    clock = Clock()
    x = [_row(1, "x", 0, mode="budget", per_minute=60, sec_fetch_site="none"), *extra]
    a, b = _gate(x, clock, path), _gate(x, clock, path)
    a.check(UA, NAV, "/")
    b.rows["rows"] = [
        _row(2, "y", 0, mode="budget", per_minute=60, path_prefix="/y/"),
        *extra,
    ]
    b._refresh()
    a._next_refresh = clock.now + 30  # a is inside its refresh period
    return a, clock


def test_failing_refresh_is_not_retried_on_every_stale_request(tmp_path):
    a, _ = _stale_pair(tmp_path)
    calls = 0

    def broken():
        nonlocal calls
        calls += 1
        raise RuntimeError("table unreadable")

    a._loader = broken
    for _ in range(20):
        a.check(UA, NAV, "/")
    # Precondition met (the stale path brought one read forward), and a
    # failing read still costs one per period, not one per request.
    assert calls == 1


def test_stale_budget_rule_does_not_hide_a_later_deny(tmp_path):
    z = _row(3, "z", 1, mode="deny", sec_fetch_mode="navigate")
    a, _ = _stale_pair(tmp_path, extra=(z,))
    assert a._rules[0].name == "x" and a._rules[1].matches(UA, NAV, "/")
    a._loader = lambda: (_ for _ in ()).throw(RuntimeError("down"))
    assert _v(a, UA, NAV, "/") == ("z", DENIED)


def test_unbudgeted_rule_does_not_hide_a_later_deny(tmp_path, caplog):
    rows = [
        _row(1, "x", SLOTS + 5, mode="budget", per_minute=60, sec_fetch_site="none"),
        _row(3, "z", 1, mode="deny", sec_fetch_mode="navigate"),
    ]
    gate = _gate(rows, path=str(tmp_path / "r"))
    with caplog.at_level(logging.WARNING, "mimir.web.traffic_gate"):
        assert _v(gate, UA, NAV, "/") == ("z", DENIED)
    assert any("not budgeted" in r.getMessage() for r in caplog.records)


def test_stale_charge_after_install_keeps_the_new_set(tmp_path):
    a, _ = _stale_pair(tmp_path)
    old = a._rules[0]
    a._loader = lambda: [
        _Rule.from_row(_row(2, "y", 0, mode="budget", per_minute=60, path_prefix="/y/"))
    ]
    a._refresh()
    new, due = list(a._rules), a._next_refresh
    assert old not in new  # precondition: the in-flight copy is gone
    assert a._charge(old) is None
    assert a._rules == new
    assert a._next_refresh == due  # no extra re-read forced


# ----- redirects ------------------------------------------------------------


def _legacy_message(tmp_path):
    from tests.test_routes._helpers import _ingest_one_article

    _, url = _ingest_one_article(tmp_path, "alpha", "refund@example.com")
    inbox, year, month, article = url.strip("/").split("/")
    return f"/{inbox}/{year}-{int(month)}-{article}", 301, url


@pytest.mark.parametrize(
    "case",
    [
        # A route's own canonicalising 301 (an old-style date URL).
        _legacy_message,
        # The favicon's 301 to the SVG icon.
        lambda _: ("/favicon.ico", 301, "/favicon.svg"),
    ],
)
def test_permanent_redirect_does_not_spend_the_budget(
    client, monkeypatch, access_lines, tmp_path, case
):
    legacy, code, target = case(tmp_path)
    # 2/min holds one token: without the refund the redirect spends it and
    # the browser's follow-up, same headers, is refused.
    tr.add_rule("tight", {"mode": "budget", "per_minute": 2, "sec_fetch_site": "none"})
    gate = _install(monkeypatch)
    headers = {"User-Agent": UA, **NAV}

    r = client.get(legacy, headers=headers)
    assert (r.status_code, r.headers.get("Location")) == (code, target)  # precondition
    # The page the redirect led to is served, not just "not refused".
    assert client.get(target, headers=headers).status_code == 200
    # The bucket really holds one token, so the budget still bites after.
    assert client.get(target, headers=headers).status_code == 429
    assert gate._buckets[0].capacity == 1

    seen = [(line["status"], line["rule_action"]) for line in access_lines]
    assert seen == [(code, ADMITTED), (200, ADMITTED), (429, REFUSED)]


@pytest.mark.parametrize(
    "legacy,target",
    [
        ("/alpha/2026", "/alpha/2026/"),
        ("/m", "/m/"),
        # A doubled slash, folded by the router's merge_slashes.
        ("/alpha//2026/", "/alpha/2026/"),
    ],
)
def test_routing_slash_redirect_does_not_spend_the_budget(
    client, monkeypatch, access_lines, legacy, target
):
    # Werkzeug's own trailing-slash 308, raised while routing: no view
    # runs, so `request.endpoint` is None and no endpoint list can name it.
    tr.add_rule("tight", {"mode": "budget", "per_minute": 2, "sec_fetch_site": "none"})
    gate = _install(monkeypatch)
    headers = {"User-Agent": UA, **NAV}
    r = client.get(legacy, headers=headers)
    assert r.status_code == 308  # precondition: router redirect, no view
    assert r.headers["Location"].endswith(target)
    assert access_lines[-1]["rule_action"] == ADMITTED
    assert gate._buckets[0].capacity == 1
    follow = client.get(target, headers=headers)
    assert follow.status_code != 429
    # The one token went to the follow-up: the budget still bites.
    assert client.get(target, headers=headers).status_code == 429


def test_refund_is_capped_at_capacity():
    clock = Clock()
    gate = _gate([_row(mode="budget", per_minute=2, sec_fetch_site="none")], clock)
    rule, action = gate.check(UA, NAV, "/")
    assert action == ADMITTED
    gate.refund(rule)
    gate.refund(rule)  # a second refund must not bank a token past capacity
    assert gate._buckets[0].tokens == gate._buckets[0].capacity == 1


def test_refund_into_a_reused_slot_credits_nothing(tmp_path):
    a, clock = _stale_pair(tmp_path)
    y = _gate(
        [_row(2, "y", 0, mode="budget", per_minute=60, path_prefix="/y/")],
        clock,
        str(tmp_path / "rules"),
    )
    assert _v(y, UA, {}, "/y/p") == ("y", ADMITTED)
    spent = y._buckets[0].tokens
    assert spent < y._buckets[0].capacity  # precondition: room to gain one
    a.refund(a._rules[0])  # x's slot now belongs to y: y must not gain a token
    assert y._buckets[0].tokens == spent


@pytest.mark.parametrize(
    "path,code",
    [
        ("/m/loop@example.com", 301),  # a Message-ID lookup
        ("/alpha", 308),  # the bare inbox path checks the inbox exists
    ],
)
def test_lookup_redirect_loop_is_still_budgeted(
    client, monkeypatch, tmp_path, path, code
):
    from tests.test_routes._helpers import _ingest_one_article

    _ingest_one_article(tmp_path, "alpha", "loop@example.com")
    tr.add_rule("tight", {"mode": "budget", "per_minute": 2, "sec_fetch_site": "none"})
    _install(monkeypatch)
    headers = {"User-Agent": UA, **NAV}
    codes = [client.get(path, headers=headers).status_code for _ in range(5)]
    assert codes[0] == code  # precondition: a redirect that reads the database
    assert 429 in codes, codes


def test_refunded_redirect_endpoints_all_exist(client):
    names = {r.endpoint for r in client.application.url_map.iter_rules()}
    assert REFUNDED_REDIRECT_ENDPOINTS <= names, REFUNDED_REDIRECT_ENDPOINTS - names


def test_refund_after_same_name_recreate_credits_nothing():
    clock = Clock()
    gate = _gate(
        [_row(1, "r", 0, mode="budget", per_minute=60, sec_fetch_site="none")], clock
    )
    old, action = gate.check(UA, NAV, "/")
    assert (old.name, action) == ("r", ADMITTED)
    new = _row(2, "r", 1, mode="budget", per_minute=60, sec_fetch_site="none")
    new.created_at = WALL - 5
    gate.rows["rows"] = [new]
    gate._refresh()
    assert _v(gate, UA, NAV, "/") == ("r", ADMITTED)
    spent = gate._buckets[1].tokens
    assert spent < gate._buckets[1].capacity  # precondition
    gate.refund(old)
    assert gate._buckets[1].tokens == spent


def test_observed_request_refund_credits_nothing():
    clock = Clock()
    gate = _gate(
        [_row(1, "r", 0, mode="budget", per_minute=60, sec_fetch_site="none")], clock
    )
    gate.check(UA, NAV, "/")
    gate.rows["rows"] = [_row(1, "r", 0, mode="observe", sec_fetch_site="none")]
    gate._refresh()
    observed, action = gate.check(UA, NAV, "/")
    assert (observed.name, action) == ("r", OBSERVED)
    gate.rows["rows"] = [
        _row(1, "r", 0, mode="budget", per_minute=60, sec_fetch_site="none")
    ]
    gate._refresh()
    spent = gate._buckets[0].tokens
    assert spent < gate._buckets[0].capacity  # precondition
    gate.refund(observed)
    assert gate._buckets[0].tokens == spent


def test_refunded_endpoint_refunds_only_its_redirect(client, monkeypatch):
    # The same endpoint answers 404 for a month that does not exist: only
    # the redirect gives the token back.
    tr.add_rule("tight", {"mode": "budget", "per_minute": 2, "sec_fetch_site": "none"})
    _install(monkeypatch)
    headers = {"User-Agent": UA, **NAV}
    codes = [
        client.get("/alpha/2026-13-5/t", headers=headers).status_code for _ in range(2)
    ]
    assert codes == [404, 429]
