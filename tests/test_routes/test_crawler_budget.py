"""The crawler budget gate (#761): a `before_app_request` hook that
answers 429 + Retry-After to a configured crawler over its budget.

Time is injected through the gate's clock, never slept."""

import concurrent.futures
import json
import logging
import multiprocessing
import os
import re
import time
from pathlib import Path
from unittest.mock import patch

import pytest

from mimir import create_app
from mimir.config import DEFAULT_CRAWLER_UA_BUDGETS, Settings
from mimir.web import crawler_budget, hooks
from mimir.web.crawler_budget import EXEMPT_ENDPOINTS, OVERFLOW_KEY, CrawlerBudget

APPLEBOT = "Mozilla/5.0 (Macintosh) AppleWebKit/605.1.15 Version/17.4 Safari/605.1.15 (Applebot/0.1)"
BINGBOT = "Mozilla/5.0 (compatible; bingbot/2.0)"
GOOGLEBOT = "Mozilla/5.0 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)"
GPTBOT = "Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko); compatible; GPTBot/1.0; +https://openai.com/gptbot"
AHREFS = "Mozilla/5.0 (compatible; AhrefsBot/7.0; +http://ahrefs.com/robot/)"
# A device called CUBOT, no `bot/` product token: must never be gated.
CUBOT_BROWSER = "Mozilla/5.0 (Linux; Android 13; CUBOT X30) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Mobile Safari/537.36"
BROWSER = "Mozilla/5.0 (X11; Linux x86_64) Gecko/20100101 Firefox/130.0"
LOUNGE = "Mozilla/5.0 (compatible; The Lounge IRC Client; +https://github.com/thelounge/thelounge) facebookexternalhit/1.1 Twitterbot/1.0"
FACEBOOK = "facebookexternalhit/1.1"


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def _gate(clock, *, total=100, uas=None, workers=1, retry=120, **kw):
    return CrawlerBudget(
        total_per_minute=total,
        ua_percent={"Applebot": 1} if uas is None else uas,
        web_workers=workers,
        retry_after_sec=retry,
        clock=clock,
        **kw,
    )


@pytest.fixture(autouse=True)
def _shared_files_in_tmp(tmp_path, monkeypatch):
    # from_settings names its file after the parent pid, which in a test
    # run is the shell's: keep each test's file to itself.
    monkeypatch.setattr(crawler_budget, "shared_dir", lambda: str(tmp_path))


def _install(monkeypatch, gate):
    monkeypatch.setattr(hooks, "_crawler_gate", gate)


def _get(client, path, ua):
    return client.get(path, headers={"User-Agent": ua})


def test_over_per_ua_budget_gets_429_then_passes_after_refill(client, monkeypatch):
    clock = Clock()
    # 1% of 1200 = 12 a minute, a 10 s bucket holds 2 tokens
    _install(monkeypatch, _gate(clock, total=1200))
    assert _get(client, "/", APPLEBOT).status_code == 200
    assert _get(client, "/", APPLEBOT).status_code == 200
    r = _get(client, "/", APPLEBOT)
    assert r.status_code == 429
    assert r.headers["Retry-After"] == "120"
    assert r.headers["Cache-Control"] == "no-store"
    # 12 a minute refills one token in 5 s.
    clock.now += 5
    assert _get(client, "/", APPLEBOT).status_code == 200


def test_429_keeps_security_headers_and_request_id(client, monkeypatch):
    _install(monkeypatch, _gate(Clock()))
    _get(client, "/", APPLEBOT)
    r = _get(client, "/", APPLEBOT)
    assert r.status_code == 429
    assert r.headers["X-Content-Type-Options"] == "nosniff"
    assert r.headers["X-Request-Id"] != "-"


def test_global_empty_refuses_without_charging_per_ua_bucket(monkeypatch):
    clock = Clock()
    gate = _gate(clock, total=1, uas={"Applebot": 10, "bingbot": 100})
    assert gate.check(BINGBOT) is None  # drains the global bucket
    before = gate._find("Applebot").tokens
    assert gate.check(APPLEBOT) == "Applebot"
    assert gate._find("Applebot").tokens == before


@pytest.mark.parametrize("ua", [LOUNGE, LOUNGE.lower(), LOUNGE.upper()])
def test_lounge_is_not_classified_as_its_embedded_crawlers(ua):
    gate = _gate(Clock(), uas={"facebookexternalhit": 10})
    assert gate.crawler_key(ua) is None
    assert gate.crawler_key(FACEBOOK) == "facebookexternalhit"
    assert gate.crawler_key(None) is None
    assert gate.crawler_key(BROWSER) is None


@pytest.mark.parametrize("total, admitted", [(120, 2), (1, 1)])
def test_lounge_previews_pass_depleted_buckets_without_charging(
    client, monkeypatch, total, admitted
):
    gate = _gate(Clock(), total=total, uas={"facebookexternalhit": 10})
    _install(monkeypatch, gate)
    for _ in range(admitted):
        assert gate.check(FACEBOOK) is None
    assert gate._find("facebookexternalhit").tokens == 0
    if total == 1:
        assert gate._global.tokens == 0
    before = (gate._global.tokens, gate._find("facebookexternalhit").tokens)
    assert _get(client, "/privacy", FACEBOOK).status_code == 429
    assert _get(client, "/privacy", LOUNGE).status_code == 200
    assert (gate._global.tokens, gate._find("facebookexternalhit").tokens) == before
    assert _get(client, "/privacy", FACEBOOK).status_code == 429


@pytest.mark.parametrize("fallback", [False, True])
def test_ua_exemption_env_replaces_defaults_in_all_build_paths(
    monkeypatch, tmp_path, fallback
):
    assert Settings().crawler_ua_exempt == ["The Lounge IRC Client"]
    monkeypatch.setenv("CRAWLER_BUDGET_PER_MINUTE", "120")
    monkeypatch.setenv("CRAWLER_UA_EXEMPT", '["Preview Helper"]')
    if fallback:
        monkeypatch.setattr(
            crawler_budget, "shared_dir", lambda: str(tmp_path / "missing")
        )
    settings = Settings()
    assert settings.crawler_ua_exempt == ["Preview Helper"]
    gate = CrawlerBudget.from_settings(settings)
    assert gate.crawler_key("PREVIEW HELPER facebookexternalhit/1.1") is None
    assert gate.crawler_key(LOUNGE) == "facebookexternalhit"


def test_empty_ua_exemption_list_disables_lounge_default(monkeypatch):
    monkeypatch.setenv("CRAWLER_BUDGET_PER_MINUTE", "120")
    monkeypatch.setenv("CRAWLER_UA_EXEMPT", "[]")
    assert Settings().crawler_ua_exempt == []
    assert CrawlerBudget.from_settings(Settings()).crawler_key(LOUNGE) == (
        "facebookexternalhit"
    )
    assert (
        _gate(Clock(), uas={"facebookexternalhit": 10}, ua_exempt=[]).crawler_key(
            LOUNGE
        )
        == "facebookexternalhit"
    )


@pytest.mark.parametrize("entry", ["", " ", "\t"])
def test_blank_ua_exemptions_are_rejected(monkeypatch, entry):
    monkeypatch.setenv("CRAWLER_UA_EXEMPT", json.dumps([entry]))
    with pytest.raises(ValueError):
        Settings()


def test_ua_exemption_does_not_disable_impossible_headers_check():
    gate = _gate(Clock(), total=1, uas={"facebookexternalhit": 10})
    assert gate.crawler_key(LOUNGE) is None
    assert gate.check(LOUNGE, "none", "https://example.com/") is None
    assert gate.check(LOUNGE, "none", "https://example.com/") == (
        crawler_budget.IMPOSSIBLE_KEY
    )


def test_ua_empty_refuses_without_charging_global_bucket():
    gate = _gate(Clock(), total=10, uas={"Applebot": 10})
    assert gate.check(APPLEBOT) is None
    before = gate._global.tokens
    assert gate.check(APPLEBOT) == "Applebot"
    assert gate._global.tokens == before


def test_crawlers_share_the_global_budget():
    gate = _gate(Clock(), total=12, uas={"Applebot": 100, "bingbot": 100})
    assert gate.check(APPLEBOT) is None
    assert gate.check(APPLEBOT) is None
    # bingbot is within its own budget but the shared one is gone.
    assert gate.check(BINGBOT) == "bingbot"


def test_browser_never_gated_with_buckets_empty(client, monkeypatch):
    _install(monkeypatch, _gate(Clock(), total=1, uas={"Applebot": 100}))
    _get(client, "/", APPLEBOT)
    assert _get(client, "/", APPLEBOT).status_code == 429
    assert _get(client, "/", BROWSER).status_code == 200
    assert client.get("/").status_code == 200  # no User-Agent override


@pytest.mark.parametrize(
    "path",
    [
        "/robots.txt",
        "/sitemap.xml",
        "/meta-sitemap.xml",
        "/sitemap-maintainers.xml",
        "/healthz",
        "/readyz",
        "/static/css/mimir.css",
    ],
)
def test_exempt_endpoints_pass_with_buckets_empty(client, monkeypatch, path):
    gate = _gate(Clock(), total=1, uas={"Applebot": 100})
    _install(monkeypatch, gate)
    _get(client, "/", APPLEBOT)
    assert _get(client, "/", APPLEBOT).status_code == 429
    assert _get(client, path, APPLEBOT).status_code != 429


def test_exempt_names_all_exist_in_url_map():
    endpoints = {rule.endpoint for rule in create_app().url_map.iter_rules()}
    assert EXEMPT_ENDPOINTS <= endpoints, EXEMPT_ENDPOINTS - endpoints


def test_every_sitemap_endpoint_is_exempt_and_edge_cached():
    """The check above catches a misspelled name, not a missing one: a new
    sitemap route left out of both lists is budgeted like a page and sent
    with no Cache-Control, and nothing failed (#846)."""
    endpoints = {rule.endpoint for rule in create_app().url_map.iter_rules()}
    sitemaps = {e for e in endpoints if "sitemap" in e}
    assert len(sitemaps) >= 6, sitemaps  # precondition: the predicate finds them
    assert sitemaps <= EXEMPT_ENDPOINTS, sitemaps - EXEMPT_ENDPOINTS
    # The retired message sitemaps (#1089) answer 410, and an error response
    # takes no Cache-Control (`_add_cache_headers` sets it on 2xx/3xx only).
    gone = {"web.messages_sitemap_gone"}
    assert sitemaps - gone <= hooks._CACHE_CONTROL_BY_ENDPOINT.keys()


@pytest.mark.parametrize(
    "path", ["/messages-sitemap.xml", "/alpha/2024/06/messages-sitemap-2.xml"]
)
def test_retired_message_sitemaps_answer_410_to_a_crawler_over_budget(
    client, monkeypatch, path
):
    """#1089: a crawler over budget still learns the URL is gone. A 429
    asks it to come back, the retry the 410 exists to stop, and an
    admitted 410 spends a token a real page needed."""
    _install(monkeypatch, _gate(Clock(), total=1, uas={"Applebot": 100}))
    _get(client, "/", APPLEBOT)
    assert _get(client, "/", APPLEBOT).status_code == 429  # precondition
    assert _get(client, path, APPLEBOT).status_code == 410


def test_defaults_gate_nothing(client):
    # The real, unpatched settings: every budget is 0.
    for _ in range(5):
        assert _get(client, "/", APPLEBOT).status_code == 200


def test_global_zero_is_the_master_switch():
    gate = _gate(Clock(), total=0, uas={"Applebot": 10})
    assert all(gate.check(APPLEBOT) is None for _ in range(1000))


def test_429_path_opens_no_db_session_and_reads_no_blob(client, monkeypatch):
    _install(monkeypatch, _gate(Clock()))
    _get(client, "/", APPLEBOT)
    boom = RuntimeError("the gate must not touch the database or the store")
    with (
        patch("mimir.extensions.SessionLocal", side_effect=boom),
        patch("mimir.web.routes.health.SessionLocal", side_effect=boom),
        patch("mimir.store.read_message", side_effect=boom),
        patch("mimir.store.read_messages", side_effect=boom),
    ):
        r = _get(client, "/", APPLEBOT)
    assert r.status_code == 429


def test_shared_buckets_hold_the_whole_share_unlisted_divide_by_workers():
    # Global 120, 8 workers, Applebot 10%: the shared buckets are the
    # server's, 12 a minute for Applebot and a 20-token global bucket.
    # An unlisted crawler's bucket is one worker's: 10% / 8 = 1.5.
    gate = _gate(Clock(), total=120, uas={"Applebot": 10}, workers=8)
    assert gate._find("Applebot").rate * 60 == pytest.approx(12)
    assert gate._global.tokens == pytest.approx(120 * crawler_budget.BURST_SECONDS / 60)
    assert gate.check(GPTBOT) is None
    assert gate._find("gptbot").rate * 60 == pytest.approx(1.5)


def test_sub_one_per_minute_share_admits_one_then_every_60_over_rate_seconds():
    # An unlisted crawler on one of 8 workers: 60 * 10% / 8 = 0.75 a minute.
    clock = Clock()
    gate = _gate(clock, total=60, uas={"Applebot": 10}, workers=8)
    assert gate.check(GPTBOT) is None
    assert gate._find("gptbot").rate * 60 == pytest.approx(0.75)
    assert gate.check(GPTBOT) == "gptbot"
    clock.now += 80  # 60 / 0.75
    assert gate.check(GPTBOT) is None
    assert gate.check(GPTBOT) == "gptbot"


def test_web_workers_reads_the_workers_env_var(monkeypatch):
    monkeypatch.setenv("WORKERS", "8")
    assert Settings().web_workers == 8
    monkeypatch.delenv("WORKERS")
    assert Settings().web_workers == 1


def test_crawler_ua_budgets_env_json(monkeypatch):
    monkeypatch.setenv("CRAWLER_UA_BUDGETS", '{"Applebot": 10, "bingbot": 30}')
    assert Settings().crawler_ua_budgets == {"Applebot": 10, "bingbot": 30}


@pytest.mark.parametrize(
    "name, value",
    [
        ("CRAWLER_BUDGET_PER_MINUTE", "-1"),
        ("CRAWLER_UA_BUDGETS", '{"Applebot": -1}'),
        ("CRAWLER_UA_BUDGETS", '{"Applebot": 101}'),
        ("CRAWLER_RETRY_AFTER_SEC", "0"),
        ("WORKERS", "0"),
    ],
)
def test_invalid_values_are_refused_at_load(monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    with pytest.raises(ValueError):
        Settings()


def test_deferred_log_line_reaches_the_root_logger_at_warning(client, monkeypatch):
    clock = Clock()
    _install(monkeypatch, _gate(clock))
    seen = []

    class Collect(logging.Handler):
        def emit(self, record):
            seen.append(record)

    handler = Collect(level=logging.WARNING)
    root = logging.getLogger()
    root.addHandler(handler)
    try:
        _get(client, "/", APPLEBOT)
        _get(client, "/", APPLEBOT)  # deferred, first line logs at once
        _get(client, "/", APPLEBOT)  # deferred, within the minute: silent
        _get(client, "/", APPLEBOT)
        clock.now += 61
        _get(client, "/", APPLEBOT)  # admitted (refilled)
        _get(client, "/", APPLEBOT)  # deferred again: second line, count 1
    finally:
        root.removeHandler(handler)
    lines = [r for r in seen if r.name == "mimir.web.crawler_budget"]
    assert [r.levelno for r in lines] == [logging.WARNING, logging.WARNING]
    first, second = (r.getMessage() for r in lines)
    assert "Applebot" in first and "deferred=1" in first
    assert f"pid={os.getpid()}" in first
    assert "deferred=3" in second


def test_log_logger_is_not_cut_off_from_the_root():
    logger = logging.getLogger("mimir.web.crawler_budget")
    assert logger.propagate is True
    assert logger.getEffectiveLevel() <= logging.WARNING


def test_ua_match_is_a_case_insensitive_substring():
    gate = _gate(Clock())
    assert gate.check("something APPLEBOT/0.1") is None
    assert gate.check("something applebot/0.1") == "Applebot"


@pytest.mark.parametrize(
    "ua, key",
    [
        (GOOGLEBOT, "googlebot"),
        (BINGBOT, "bingbot"),
        (GPTBOT, "gptbot"),
        (AHREFS, "ahrefsbot"),
        ("curl/8.5.0", "curl"),
        ("PycURL/7.45.2", "pycurl"),
        ("Wget/1.21.4", "wget"),
        ("python-requests/2.31.0", "python-requests"),
        ("Lightpanda/1.0", "lightpanda"),  # headless scraper, no bot marker (#828)
        ("bot/1.0", "bot"),  # a token that IS the marker counts, on purpose
        (APPLEBOT, "Applebot"),  # listed: the dict key, not the token
        (CUBOT_BROWSER, None),
        (BROWSER, None),
        ("Lynx/2.9.0 libwww-FM/2.14", None),
        # A user-initiated agent fetch (#884) was ungated until #1263 made a
        # contact URL a crawler signal; its volume is far below one share.
        (
            "Claude-User (claude-code/2.1.0; +https://support.anthropic.com/)",
            "claude-code",
        ),
        ("", None),
        (None, None),
    ],
)
def test_crawler_key_classification(ua, key):
    assert _gate(Clock()).crawler_key(ua) == key


EPOCHAL = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/149.0.0.0 Safari/537.36 (compatible; Epochal-Search/1.0; +https://crawler.epochal.com)"
DESKTOP_CHROME = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/149.0.0.0 Safari/537.36"
SAFARI = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.4 Safari/605.1.15"


@pytest.mark.parametrize(
    "ua, key",
    [
        # Rule 1: a contact URL, keyed by the nearest Name/version token.
        (EPOCHAL, "epochal-search"),
        (
            "Claude-User (claude-code/2.1.0; +https://support.anthropic.com/)",
            "claude-code",
        ),
        ("firecrawl-search/1.0 (+https://www.firecrawl.dev)", "firecrawl-search"),
        (
            "Mozilla/5.0 (compatible; ExaUser/1.0; +https://exauser.crawler.exa.ai)",
            "exauser",
        ),
        (
            "NotebookLM-Backend/1.0 (+https://lgai.exaone.ai/notebook/; source crawler)",
            "notebooklm-backend",
        ),
        (
            "Mozilla/5.0 AppleWebKit/537.36 (compatible; MistralAI-User/1.0; +https://docs.mistral.ai/robots)",
            "mistralai-user",
        ),
        (
            "Mozilla/5.0 AppleWebKit/537.36 (compatible; ChatGPT-User/1.0; +https://openai.com/bot)",
            "chatgpt-user",
        ),
        ("Iframely/1.3.1 (+https://iframely.com/docs/about) Atlassian", "iframely"),
        (
            "ModelContextProtocol/1.0 (Autonomous; +https://github.com/modelcontextprotocol/servers)",
            "modelcontextprotocol",
        ),
        ("Scrapy/2.17.0 (+https://scrapy.org)", "scrapy"),
        ("Foo/1.0 (+http://foo.example)", "foo"),  # plain http too
        # The nearest token keys, digit-led or punctuation-only included.
        ("Mozilla/5.0 (compatible; 008/0.83; +http://x.example)", "008"),
        ("x -/1 (+http://y)", "-"),
        ("v 1.0/2 (+http://y)", "1.0"),
        # Rule 2: search and crawl are markers, with the slash rule.
        ("Epochal-Search/1.0", "epochal-search"),
        ("websearch/0.1", "websearch"),
        ("web-search-mcp/1.0", "web-search-mcp"),
        ("PHP-Version-Research/1.0", "php-version-research"),
        # Under a Mozilla/ prefix only the marker rule can see these.
        ("Mozilla/5.0 (compatible; Foo-Search/1.0)", "foo-search"),
        ("Mozilla/5.0 (compatible; FooCrawl/1.0)", "foocrawl"),
        ("research-reader/1.0 crawl/2", "crawl"),
        # Rule 3: bare bot, crawl or search outside a Mozilla/ UA.
        ("Brightbot 1.0", "brightbot"),
        ("TelegramBot (like TwitterBot)", "telegrambot"),
        ("h9p3r.fr bot", "h9p3r.fr"),
        ("research-bot", "research-bot"),
        ("search.marginalia.nu", "search.marginalia.nu"),
        ("research", "research"),
        ("research-client/1.0 (x)", "research-client"),  # key drops the version
        # Kept from before: listed names and existing marker tokens.
        (GOOGLEBOT, "googlebot"),
        (AHREFS, "ahrefsbot"),
        ("curl/8.5.0", "curl"),
        # Still ungated.
        (DESKTOP_CHROME, None),
        (SAFARI, None),
        (CUBOT_BROWSER, None),
        (BROWSER, None),
        # Mozilla/ prefix with the word mid-token: left alone on purpose (#1263).
        ("Mozilla/5.0 (compatible; FirecrawlSearchEval/1.0)", None),
    ],
)
def test_contact_url_and_search_crawl_bot_names_are_crawlers(ua, key):
    assert _gate(Clock()).crawler_key(ua) == key


@pytest.mark.parametrize(
    "ua",
    [
        EPOCHAL,
        "Brightbot 1.0",
        "websearch/0.1",
        "Scrapy/2.17.0 (+https://scrapy.org)",
    ],
)
def test_ua_exemption_beats_the_contact_url_and_bare_word_rules(ua):
    gate = _gate(Clock(), ua_exempt=[ua[:8].lower()])
    assert gate.crawler_key(ua) is None


def test_the_new_rules_are_linear_without_the_cap():
    """The rules scan attacker-chosen text (AGENTS.md, hostile input). Called
    on the rule itself, so the 512 cap cannot be what makes it fast."""
    n = 100_000
    start = time.perf_counter()
    for ua in (
        "a" * n + "+http://x",
        "a/" * n + "+https://x",
        "+http://" * n,
        "a/b." * n + "+http://",
        "(+http://" * n,
        "x " * n + "bot",
        "bot" * n,
    ):
        crawler_budget._self_described_key(ua)
    assert time.perf_counter() - start < 5


def test_the_token_match_is_linear_in_the_length_of_a_name_run():
    """`a.-` repeated has a word boundary every few characters, and the
    old regex rescanned the rest of the run from each one. Called on the
    matcher itself, so the 512 cap cannot be what makes it fast. 60k:
    8190 characters ran in 0.6 s on the old code, too fast to guard."""
    n = 60_000
    gate = _gate(Clock())
    start = time.perf_counter()
    for ua in (
        "a.-" * (n // 3),
        "a.-" * (n // 3) + "/",
        "a.-" * (n // 3) + "bot/",
        # A window that fails (no letter at a word boundary) must not
        # rescan the run after it.
        "1bot/" + "a.-" * (n // 3),
    ):
        gate._token_key(ua)
    assert time.perf_counter() - start < 2


def test_the_widest_marker_window_wins():
    # The old regex keys this `gc++`; only the `c++` window reaches the `g`.
    gate = CrawlerBudget(100, {}, 1, 120, Clock(), markers=("c++", "+"))
    assert gate._token_key("gc++/1") == "gc++"


def test_token_key_indexes_the_ua_it_searches():
    # `İ`.lower() is two characters; slicing the UA with indices from its
    # lowercase copy shifts the window. Unreachable over HTTP (latin-1).
    assert _gate(Clock())._token_key("İ bot/1") == "bot"


@pytest.mark.parametrize(
    "ua, key",
    [
        ("a.-" * 100 + "bot/1.0", ("a.-" * 100 + "bot")),
        ("1foo-bot/1.0", "bot"),  # digit-led name: the old regex found `bot`
        ("-bot/1.0", "bot"),
        ("x/ y.crawler/2 z", "y.crawler"),
        ("bot/1 curl/2", "bot"),
        ("Foo ./bot/1", "bot"),
        ("a.-/ b/ x.-spider/2", "x.-spider"),
    ],
)
def test_token_match_keys_do_not_move(ua, key):
    assert _gate(Clock())._token_key(ua) == key


def test_only_the_first_512_characters_are_classified():
    gate = _gate(Clock())
    pad = "x " * 255  # 510 characters
    assert gate.crawler_key(pad + "foo/1.0 (+https://a.example)") is None
    assert gate.crawler_key("foo/1.0 (+https://a.example) " + pad) == "foo"
    assert gate.crawler_key(pad + "Brightbot") is None
    assert gate.crawler_key("Brightbot " + pad) == "brightbot"
    assert gate.crawler_key(pad[:250] + "Googlebot/2.1") == "googlebot"
    assert gate.crawler_key(pad + "Googlebot/2.1") is None


def test_the_cap_applies_before_the_exemption_check():
    gate = _gate(Clock(), ua_exempt=["lounge"])
    ua = "Brightbot " + "x " * 300 + "lounge"
    assert gate.crawler_key(ua) == "brightbot"  # `lounge` is past the cap


def test_every_evidence_ua_is_well_under_the_cap():
    uas = [EPOCHAL, GOOGLEBOT, GPTBOT, AHREFS, LOUNGE, APPLEBOT, CUBOT_BROWSER]
    assert max(map(len, uas)) < crawler_budget.UA_CLASSIFY_MAX // 1.5


def test_markers_are_configurable_and_escaped():
    gate = CrawlerBudget(100, {}, 1, 120, Clock(), markers=("scraper", "c++"))
    assert gate.crawler_key("FooScraper/1.0") == "fooscraper"
    assert gate.crawler_key("Mozilla/5.0 (Googlebot/2.1)") is None


def test_listed_crawler_wins_over_marker_token():
    gate = _gate(Clock(), uas={"bingbot": 50})
    assert gate.crawler_key(BINGBOT) == "bingbot"
    assert gate.crawler_key("x Googlebot/2.1 bingbot/2.0") == "bingbot"


def test_unlisted_crawler_gets_the_default_percentage_listed_gets_its_own():
    gate = _gate(Clock(), total=120, uas={"Applebot": 25}, workers=8)
    assert gate.check(GOOGLEBOT) is None
    assert gate.check(APPLEBOT) is None
    # unlisted: default 10% of 120 = 12 a minute overall = 1.5 per worker;
    # listed and shared: 25% of 120 for the whole server
    assert gate._find("googlebot").rate * 60 == pytest.approx(1.5)
    assert gate._find("Applebot").rate * 60 == pytest.approx(30)


def test_unlisted_crawler_over_default_share_gets_429(client, monkeypatch):
    _install(monkeypatch, _gate(Clock(), total=10, uas={"Applebot": 50}))
    assert _get(client, "/", GOOGLEBOT).status_code == 200
    r = _get(client, "/", GOOGLEBOT)
    assert r.status_code == 429
    assert r.headers["Retry-After"] == "120"


def test_unlisted_crawler_needs_a_global_token_and_refusal_charges_neither():
    gate = _gate(Clock(), total=6, uas={"Applebot": 50})  # global holds 1 token
    assert gate.check(BINGBOT) is None
    assert gate._global.tokens < 1
    before = gate._global.tokens
    assert gate.check(GPTBOT) == "gptbot"  # its own bucket is full
    assert gate._find("gptbot").tokens == gate._find("gptbot").capacity
    assert gate._global.tokens == before


def test_cubot_browser_never_gated_with_buckets_empty(client, monkeypatch):
    _install(monkeypatch, _gate(Clock(), total=1, uas={"Applebot": 100}))
    _get(client, "/", GOOGLEBOT)
    assert _get(client, "/", GOOGLEBOT).status_code == 429
    assert _get(client, "/", CUBOT_BROWSER).status_code == 200


def test_unlisted_buckets_are_capped_and_overflow_shares_one(monkeypatch):
    monkeypatch.setattr(crawler_budget, "MAX_UNLISTED_BUCKETS", 2)
    clock = Clock()
    gate = _gate(clock, total=1000, uas={"Applebot": 100})
    assert gate.check(GOOGLEBOT) is None
    assert gate.check(BINGBOT) is None
    assert len(gate._unlisted) == 2
    clock.now += 1  # the global bucket is full again, the overflow untouched
    # Past the cap, new crawlers share ONE bucket at the default share:
    # 10% of 1000 = 100 a minute, a 10 s bucket holds 16.67 tokens.
    results = [gate.check(f"x{i}bot/1.0 ") for i in range(17)]
    assert len(gate._unlisted) == 2
    assert results[:16] == [None] * 16
    assert results[16] == OVERFLOW_KEY


def test_idle_full_unlisted_bucket_is_dropped_after_ten_minutes(monkeypatch):
    monkeypatch.setattr(crawler_budget, "MAX_UNLISTED_BUCKETS", 2)
    clock = Clock()
    gate = _gate(clock, total=1000, uas={"Applebot": 100})
    gate.check(GOOGLEBOT)
    gate.check(BINGBOT)
    clock.now += 599
    gate.check(GPTBOT)  # too early: both still held, so it overflows
    assert len(gate._unlisted) == 2
    clock.now += 62
    gate.check(GPTBOT)  # sweep drops the two idle, full buckets
    assert len(gate._unlisted) == 1
    assert gate._find("gptbot").tokens < 100


def test_idle_bucket_that_has_not_refilled_is_kept():
    clock = Clock()
    # 1 * 1% = 0.01 a minute: a drained bucket needs 6000 s to refill.
    gate = CrawlerBudget(1, {}, 1, 120, clock, default_ua_pct=1)
    gate.check(GOOGLEBOT)
    clock.now += 700
    gate.check(BROWSER)  # sweeping runs on any check
    assert len(gate._unlisted) == 1
    clock.now += 6000
    gate.check(BROWSER)
    assert len(gate._unlisted) == 0


def test_log_line_names_the_unlisted_bucket_key(client, monkeypatch):
    _install(monkeypatch, _gate(Clock(), total=10, uas={"Applebot": 50}))
    seen = []

    class Collect(logging.Handler):
        def emit(self, record):
            seen.append(record.getMessage())

    handler = Collect(level=logging.WARNING)
    logging.getLogger().addHandler(handler)
    try:
        _get(client, "/", GOOGLEBOT)
        _get(client, "/", GOOGLEBOT)
    finally:
        logging.getLogger().removeHandler(handler)
    assert any("crawler=googlebot" in m for m in seen)


@pytest.mark.parametrize("value", ["0", "101"])
def test_default_ua_pct_is_a_validated_percentage(monkeypatch, value):
    monkeypatch.setenv("CRAWLER_DEFAULT_UA_PCT", value)
    with pytest.raises(ValueError):
        Settings()


def test_marker_and_default_pct_settings(monkeypatch):
    assert Settings().crawler_default_ua_pct == 10
    assert Settings().crawler_ua_markers == [
        "bot",
        "crawler",
        "spider",
        "curl",
        "wget",
        "python-requests",
        "undici",
        "node-fetch",
        "axios",
        "go-http-client",
        "okhttp",
        "lightpanda",
        "search",
        "crawl",
    ]
    monkeypatch.setenv("CRAWLER_UA_MARKERS", '["bot", "scraper"]')
    assert Settings().crawler_ua_markers == ["bot", "scraper"]


def test_first_listed_crawler_in_dict_order_wins():
    both = "Applebot/0.1 bingbot/2.0"
    assert (
        _gate(Clock(), uas={"Applebot": 10, "bingbot": 5}).crawler_key(both)
        == "Applebot"
    )
    assert (
        _gate(Clock(), uas={"bingbot": 5, "Applebot": 10}).crawler_key(both)
        == "bingbot"
    )


@pytest.mark.parametrize("key", ["", " "])
def test_blank_crawler_key_is_refused_at_load(monkeypatch, key):
    monkeypatch.setenv("CRAWLER_UA_BUDGETS", json.dumps({key: 10}))
    with pytest.raises(ValueError):
        Settings()


@pytest.mark.parametrize("marker", ["", " "])
def test_blank_marker_is_refused_at_load(monkeypatch, marker):
    monkeypatch.setenv("CRAWLER_UA_MARKERS", json.dumps(["bot", marker]))
    with pytest.raises(ValueError):
        Settings()


def test_nested_env_form_lowercases_the_key(monkeypatch):
    monkeypatch.setenv("CRAWLER_UA_BUDGETS__Applebot", "10")
    assert Settings().crawler_ua_budgets == {"applebot": 10}


def _admitted_in_window(gate, clock, seconds, step=0.25):
    n = 0
    end = clock.now + seconds
    while clock.now < end:
        while gate.check(APPLEBOT) is None:
            n += 1
        clock.now += step
    return n


def _burst_gate(clock):
    return _gate(clock, total=120, uas={"Applebot": 100})


# Budget 120 a minute is 2 a second, so ten seconds' worth is 20 tokens.
_WINDOW_BOUND = 120 + 10 * 2


def test_first_minute_admits_at_most_rate_plus_ten_seconds():
    clock = Clock()
    assert _admitted_in_window(_burst_gate(clock), clock, 60) <= _WINDOW_BOUND


def test_minute_after_an_idle_minute_admits_at_most_rate_plus_ten_seconds():
    clock = Clock()
    gate = _burst_gate(clock)
    _admitted_in_window(gate, clock, 120)  # steady state
    clock.now += 60  # crawler idle for a minute
    assert _admitted_in_window(gate, clock, 60) <= _WINDOW_BOUND


def test_markers_are_literal_not_regex():
    gate = CrawlerBudget(100, {}, 1, 120, Clock(), markers=("a.b",))
    assert gate.crawler_key("axb/1.0") is None
    assert gate.crawler_key("a.b/1.0") == "a.b"


def test_invented_crawler_names_share_the_unlisted_pool():
    # Global 120, pool 30%: 36 a minute, a 10 s bucket holds 6 tokens. A
    # 100% default share puts unlisted crawlers at the top of the global
    # bucket, so the pool is what binds.
    clock = Clock()
    gate = _gate(
        clock,
        total=120,
        uas={"Applebot": 10},
        unlisted_pool_pct=30,
        default_ua_pct=100,
    )
    admitted = sum(gate.check(f"Mozilla (x{i}-bot/1.0)") is None for i in range(50))
    assert admitted == 6
    # A listed crawler never touches the pool and still gets its share
    # (10% of 120 = 12 a minute, 2 tokens) during the flood, once the
    # global bucket is back above its 90% line.
    clock.now += 4
    pool = gate._pool.tokens
    assert gate.check(APPLEBOT) is None
    assert gate.check(APPLEBOT) is None
    assert gate.check(APPLEBOT) == "Applebot"
    assert gate._pool.tokens == pool


def test_pool_refusal_charges_no_bucket():
    gate = _gate(Clock(), total=120, uas={"Applebot": 10}, unlisted_pool_pct=1)
    assert gate.check(GOOGLEBOT) is None  # pool of 1 token is now empty
    before = (gate._global.tokens, gate._find("googlebot").tokens)
    assert gate.check(BINGBOT) == "bingbot"
    assert (gate._global.tokens, gate._find("googlebot").tokens) == before
    assert gate._find("bingbot").tokens == gate._find("bingbot").capacity


def test_listed_crawlers_do_not_draw_on_the_pool():
    gate = _gate(Clock(), total=120, uas={"Applebot": 100}, unlisted_pool_pct=1)
    pool_before = gate._pool.tokens
    gate.check(APPLEBOT)
    assert gate._pool.tokens == pool_before


@pytest.mark.parametrize("value", ["0", "101"])
def test_unlisted_pool_pct_is_a_validated_percentage(monkeypatch, value):
    monkeypatch.setenv("CRAWLER_UNLISTED_POOL_PCT", value)
    with pytest.raises(ValueError):
        Settings()


def test_unlisted_pool_default_is_30():
    assert Settings().crawler_unlisted_pool_pct == 30


@pytest.mark.parametrize("key", ["bot", "BOT", "Spider", "curl"])
def test_listed_key_equal_to_a_marker_is_refused(monkeypatch, key):
    # A listed key is a plain substring with no slash rule, so "bot"
    # would gate the CUBOT browser.
    monkeypatch.setenv("CRAWLER_UA_BUDGETS", json.dumps({key: 10}))
    with pytest.raises(ValueError):
        Settings()


def test_listed_key_checked_against_configured_markers(monkeypatch):
    monkeypatch.setenv("CRAWLER_UA_MARKERS", '["scraper"]')
    monkeypatch.setenv("CRAWLER_UA_BUDGETS", json.dumps({"Scraper": 10}))
    with pytest.raises(ValueError):
        Settings()


DEFAULT_LISTED = {
    "Bytespider": "Mozilla/5.0 (Linux; Android 5.0) AppleWebKit/537.36 (KHTML, like Gecko) Mobile Safari/537.36 (compatible; Bytespider; spider-feedback@bytedance.com)",
    "PetalBot": "Mozilla/5.0 (compatible;PetalBot;+https://webmaster.petalsearch.com/site/petalbot)",
    "meta-externalagent": "meta-externalagent/1.1 (+https://developers.facebook.com/docs/sharing/webmasters/crawler)",
    "facebookexternalhit": "facebookexternalhit/1.1 (+http://www.facebook.com/externalhit_uatext.php)",
    "Slurp": "Mozilla/5.0 (compatible; Yahoo! Slurp; http://help.yahoo.com/help/us/ysearch/slurp)",
    "msnbot": "msnbot-media/1.1 (+http://search.msn.com/msnbot.htm)",
    "Baiduspider": "Baiduspider+(+http://www.baidu.com/search/spider.htm)",
    "Applebot": APPLEBOT,
}
HUMAN_UAS = [
    BROWSER,
    CUBOT_BROWSER,
    "Mozilla/5.0 (Linux; Android 10; CUBOT_X19 Build/QP1A.190711.020) AppleWebKit/537.36 Chrome/120.0 Mobile Safari/537.36",
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148 [FBAN/FBIOS;FBDV/iPhone14,2;FBMD/iPhone;FBSN/iOS;FBSV/17.0]",
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) Mobile/15E148 Instagram 300.0.0.0",
    "Mozilla/5.0 (X11; Linux x86_64; rv:115.0) Gecko/20100101 Thunderbird/115.10.0",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36 Edg/130.0.0.0",
    "Mozilla/5.0 (Linux; Android 14; SM-S918B) AppleWebKit/537.36 (KHTML, like Gecko) SamsungBrowser/26.0 Chrome/122.0.0.0 Mobile Safari/537.36",
    "Lynx/2.9.0dev.12 libwww-FM/2.14 SSL-MM/1.4.1 GNUTLS/3.7.9",
]


def _default_gate():
    return CrawlerBudget(120, DEFAULT_CRAWLER_UA_BUDGETS, 1, 120)


@pytest.mark.parametrize("key, ua", DEFAULT_LISTED.items())
def test_default_listed_crawlers_are_classified_by_key(key, ua):
    assert _default_gate().crawler_key(ua) == key


def test_default_crawler_list():
    assert DEFAULT_CRAWLER_UA_BUDGETS == {
        **dict.fromkeys(DEFAULT_LISTED, 10),
        "Googlebot": 80,
        "bingbot": 80,
    }
    assert "ChatGPT-User" not in DEFAULT_CRAWLER_UA_BUDGETS


def _production_shaped_gate(clock):
    """Default budgets, global 100 a minute over 16 workers (#848). The
    listed buckets are shared, so they hold each crawler's whole share."""
    return CrawlerBudget(100, DEFAULT_CRAWLER_UA_BUDGETS, 16, 120, clock)


@pytest.mark.parametrize("ua, key", [(GOOGLEBOT, "Googlebot"), (BINGBOT, "bingbot")])
def test_search_crawlers_are_listed_by_default(ua, key):
    gate = _production_shaped_gate(Clock())
    assert gate.crawler_key(ua) == key
    # 80% of 100, shared by every worker. An unlisted crawler has no
    # bucket, so this also fails when the key merely equals the token.
    assert gate._find(key).rate * 60 == 80


def _burst(gate, clock, ua, step=20):
    """Three requests `step` seconds apart."""
    answers = []
    for _ in range(3):
        answers.append(gate.check(ua))
        clock.now += step
    return answers


def test_search_crawler_burst_over_sixteen_workers_is_admitted():
    clock = Clock()
    gate = _production_shaped_gate(clock)
    # 80% of 100 = 80 a minute.
    assert _burst(gate, clock, GOOGLEBOT) == [None, None, None]
    assert _burst(gate, clock, BINGBOT) == [None, None, None]


def test_default_share_crawler_is_still_throttled_by_the_same_burst():
    clock = Clock()
    gate = _production_shaped_gate(clock)
    # 10% of 100 = 10 a minute, 1.67 tokens: three requests half a
    # second apart, the second and third are refused. Keeps the gate on.
    assert _burst(gate, clock, APPLEBOT, step=0.5) == [None, "Applebot", "Applebot"]


@pytest.mark.parametrize("ua", HUMAN_UAS)
def test_default_list_never_matches_a_browser(ua):
    assert _default_gate().crawler_key(ua) is None


def _effective(monkeypatch, budgets=None):
    if budgets is not None:
        monkeypatch.setenv("CRAWLER_UA_BUDGETS", json.dumps(budgets))
    return Settings().effective_crawler_ua_budgets


def test_setting_defaults_to_empty_and_defaults_apply(monkeypatch):
    assert Settings().crawler_ua_budgets == {}
    assert _effective(monkeypatch) == DEFAULT_CRAWLER_UA_BUDGETS


def test_override_changes_one_entry_and_keeps_the_rest(monkeypatch):
    merged = _effective(monkeypatch, {"Applebot": 50})
    assert merged["Applebot"] == 50
    assert {k: v for k, v in merged.items() if k != "Applebot"} == {
        k: v for k, v in DEFAULT_CRAWLER_UA_BUDGETS.items() if k != "Applebot"
    }
    # An overridden default keeps its position.
    assert list(merged) == list(DEFAULT_CRAWLER_UA_BUDGETS)


def test_new_key_is_added_after_the_defaults(monkeypatch):
    merged = _effective(monkeypatch, {"Applebot": 50, "ChatGPT-User": 5})
    assert list(merged) == [*DEFAULT_CRAWLER_UA_BUDGETS, "ChatGPT-User"]
    assert merged["ChatGPT-User"] == 5


def test_zero_drops_a_default_entry(monkeypatch):
    merged = _effective(monkeypatch, {"Bytespider": 0})
    assert "Bytespider" not in merged
    assert len(merged) == len(DEFAULT_CRAWLER_UA_BUDGETS) - 1
    monkeypatch.setenv("CRAWLER_BUDGET_PER_MINUTE", "120")
    gate = CrawlerBudget.from_settings(Settings())
    # No slash token in the Bytespider UA, so it is no longer classified.
    assert gate.crawler_key(DEFAULT_LISTED["Bytespider"]) is None
    assert gate.crawler_key(DEFAULT_LISTED["PetalBot"]) == "PetalBot"


def test_marker_check_runs_on_the_merged_map(monkeypatch):
    # Clashes with a configured marker via an override...
    monkeypatch.setenv("CRAWLER_UA_BUDGETS", json.dumps({"spider": 10}))
    with pytest.raises(ValueError):
        Settings()
    # ...and via a default when a marker is configured to equal one.
    monkeypatch.delenv("CRAWLER_UA_BUDGETS")
    monkeypatch.setenv("CRAWLER_UA_MARKERS", '["msnbot"]')
    with pytest.raises(ValueError):
        Settings()


def test_from_settings_uses_the_merged_map(monkeypatch):
    monkeypatch.setenv("CRAWLER_BUDGET_PER_MINUTE", "120")
    monkeypatch.setenv("CRAWLER_UA_BUDGETS", json.dumps({"Applebot": 50}))
    gate = CrawlerBudget.from_settings(Settings())
    assert gate.crawler_key(DEFAULT_LISTED["Slurp"]) == "Slurp"
    assert gate.crawler_key(APPLEBOT) == "Applebot"
    gate.check(APPLEBOT)
    assert gate._find("Applebot").rate * 60 == pytest.approx(60)


def test_nested_env_form_overrides_a_default_despite_lowercasing(monkeypatch):
    monkeypatch.setenv("CRAWLER_UA_BUDGETS__Applebot", "50")
    merged = Settings().effective_crawler_ua_budgets
    assert merged["Applebot"] == 50
    assert "applebot" not in merged
    assert list(merged) == list(DEFAULT_CRAWLER_UA_BUDGETS)


# Impossible Fetch Metadata / Referer combination (#903): a browser sends
# no Referer on a user-initiated navigation (`Sec-Fetch-Site: none`), so
# that pair is a client faking a click. One shared small bucket.
IMPOSSIBLE = {"sec_fetch_site": "none", "referer": "https://example.org/"}
IMPOSSIBLE_HDRS = {"Sec-Fetch-Site": "none", "Referer": "https://example.org/"}


@pytest.mark.parametrize(
    "site, referer, matches",
    [
        ("none", "https://example.org/", True),
        ("None", "https://example.org/", True),
        ("none", None, False),
        ("none", "", False),
        ("same-origin", "https://example.org/", False),
        ("cross-site", "https://example.org/", False),
        (None, "https://example.org/", False),
        (None, None, False),
    ],
)
def test_impossible_headers_predicate(site, referer, matches):
    assert crawler_budget.impossible_headers(site, referer) is matches


def test_impossible_headers_get_a_one_percent_bucket_that_charges_global():
    gate = _gate(Clock(), total=1200)  # 1% = 12 a minute, capacity 2
    assert gate.check(BROWSER, **IMPOSSIBLE) is None
    assert gate.check(BROWSER, **IMPOSSIBLE) is None
    assert gate.check(BROWSER, **IMPOSSIBLE) == crawler_budget.IMPOSSIBLE_KEY
    assert gate._global.tokens == pytest.approx(200 - 2)
    assert len(gate._unlisted) == 0
    assert gate._pool.tokens == pytest.approx(60)  # 30% of 200, untouched


def test_impossible_bucket_capacity_follows_the_setting():
    gate = _gate(Clock(), total=1200, impossible_headers_pct=50)  # 600/min, cap 100
    admitted = sum(gate.check(BROWSER, **IMPOSSIBLE) is None for _ in range(300))
    assert admitted == 100


def test_impossible_headers_pct_zero_disables_it():
    gate = _gate(Clock(), total=100, impossible_headers_pct=0)
    assert all(gate.check(BROWSER, **IMPOSSIBLE) is None for _ in range(500))


def test_global_zero_disables_impossible_headers():
    gate = _gate(Clock(), total=0)
    assert all(gate.check(BROWSER, **IMPOSSIBLE) is None for _ in range(500))


def test_declared_crawler_keeps_its_own_bucket_when_headers_are_impossible():
    # 50% for the header bucket keeps the global bucket's priority out of
    # the way: Applebot at 1% and the header bucket at 1% would compete
    # for the same top 1% of it.
    gate = _gate(Clock(), total=1200, impossible_headers_pct=50)
    assert gate.check(APPLEBOT, **IMPOSSIBLE) is None
    assert gate.check(APPLEBOT, **IMPOSSIBLE) is None
    assert gate.check(APPLEBOT, **IMPOSSIBLE) == "Applebot"
    # The impossible-header bucket was never touched.
    assert gate.check(BROWSER, **IMPOSSIBLE) is None
    assert gate.check(BROWSER, **IMPOSSIBLE) is None


def test_impossible_refusal_charges_no_bucket():
    gate = _gate(Clock(), total=1200)
    for _ in range(2):
        gate.check(BROWSER, **IMPOSSIBLE)
    before = gate._global.tokens
    assert gate.check(BROWSER, **IMPOSSIBLE) == crawler_budget.IMPOSSIBLE_KEY
    assert gate._global.tokens == before


def test_impossible_headers_route_gets_429_but_real_navigation_never_does(
    client, monkeypatch
):
    _install(monkeypatch, _gate(Clock(), total=1200))
    h = {"User-Agent": BROWSER, **IMPOSSIBLE_HDRS}
    assert client.get("/", headers=h).status_code == 200
    assert client.get("/", headers=h).status_code == 200
    r = client.get("/", headers=h)
    assert r.status_code == 429
    assert r.headers["Retry-After"] == "120"
    # Bucket empty: an in-site click and a direct visit still pass.
    click = {
        "User-Agent": BROWSER,
        "Sec-Fetch-Site": "same-origin",
        "Sec-Fetch-Mode": "navigate",
        "Referer": "https://example.org/",
    }
    direct = {"User-Agent": BROWSER, "Sec-Fetch-Site": "none"}
    for _ in range(5):
        assert client.get("/", headers=click).status_code == 200
        assert client.get("/", headers=direct).status_code == 200


@pytest.mark.parametrize("path", ["/robots.txt", "/sitemap.xml", "/healthz", "/readyz"])
def test_exempt_endpoints_are_never_gated_on_impossible_headers(
    client, monkeypatch, path
):
    _install(monkeypatch, _gate(Clock(), total=1200, impossible_headers_pct=100))
    h = {"User-Agent": BROWSER, **IMPOSSIBLE_HDRS}
    for _ in range(300):  # past the 200 token capacity
        client.get("/", headers=h)
    assert client.get("/", headers=h).status_code == 429
    assert client.get(path, headers=h).status_code != 429


# Client hints that contradict the User-Agent: a UA naming one OS while
# `Sec-CH-UA-Platform` names another is a client that rewrote its UA and
# left the hints alone. Only judged when the hint is present (Firefox and
# Safari send none), and only for the two pairings no real browser breaks.
ANDROID = (
    "Mozilla/5.0 (Linux; Android 14; ExamplePhone) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/150.0.0.0 Mobile Safari/537.36"
)
WINDOWS = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/150.0.0.0 Safari/537.36"
)
LINUX_DESKTOP = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/150.0.0.0 Safari/537.36"
)
MAC = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/150.0.0.0 Safari/537.36"
)


@pytest.mark.parametrize(
    "ua, platform, matches",
    [
        # Contradictions.
        (ANDROID, '"Windows"', True),
        (ANDROID, '"macOS"', True),
        (ANDROID, '"Linux"', True),
        (WINDOWS, '"Android"', True),
        (WINDOWS, '"macOS"', True),
        # Real readers: matching hints, in any casing or quoting.
        (ANDROID, '"Android"', False),
        (ANDROID, "Android", False),
        (ANDROID, ' "android" ', False),
        (WINDOWS, '"Windows"', False),
        # Android "request desktop site": a Linux UA reporting Android.
        (LINUX_DESKTOP, '"Android"', False),
        # OSes this check does not judge.
        (MAC, '"Windows"', False),
        (LINUX_DESKTOP, '"Windows"', False),
        # No hint (Firefox, Safari) or an empty one: nothing to compare.
        (ANDROID, None, False),
        (ANDROID, "", False),
        (ANDROID, '""', False),
        (WINDOWS, None, False),
        (None, '"Windows"', False),
    ],
)
def test_client_hint_contradiction_predicate(ua, platform, matches):
    assert (
        crawler_budget.impossible_headers(None, None, user_agent=ua, platform=platform)
        is matches
    )


def test_fetch_metadata_case_still_holds_without_client_hints():
    assert crawler_budget.impossible_headers(
        "none", "https://example.org/", user_agent=ANDROID, platform=None
    )


CONTRADICTION = {"platform": '"Windows"'}


def test_client_hint_contradiction_shares_the_header_bucket():
    gate = _gate(Clock(), total=1200)  # 1% = 12 a minute, capacity 2
    assert gate.check(ANDROID, **CONTRADICTION) is None
    # A Fetch Metadata case draws on the same bucket, so it is now last.
    assert gate.check(BROWSER, **IMPOSSIBLE) is None
    assert gate.check(ANDROID, **CONTRADICTION) == crawler_budget.IMPOSSIBLE_KEY
    assert gate.check(BROWSER, **IMPOSSIBLE) == crawler_budget.IMPOSSIBLE_KEY
    assert len(gate._unlisted) == 0
    # A consistent Android reader is never charged.
    assert all(gate.check(ANDROID, platform='"Android"') is None for _ in range(50))


@pytest.mark.parametrize(
    "total, pct", [(0, 1), (1200, 0)], ids=["budget-off", "bucket-off"]
)
def test_client_hint_contradiction_follows_the_bucket_switches(total, pct):
    gate = _gate(Clock(), total=total, impossible_headers_pct=pct)
    assert all(gate.check(ANDROID, **CONTRADICTION) is None for _ in range(500))
    assert gate.owns(ANDROID, None, None, '"Windows"') is False


def test_owns_follows_the_client_hint_contradiction():
    gate = _gate(Clock(), total=1200)
    assert gate.owns(ANDROID, None, None, '"Windows"') is True
    assert gate.owns(ANDROID, None, None, '"Android"') is False
    assert gate.owns(ANDROID, None, None, None) is False


def test_declared_crawler_keeps_its_own_bucket_when_hints_contradict():
    gate = _gate(Clock(), total=1200, impossible_headers_pct=50)
    applebot_android = APPLEBOT + " (Linux; Android 14)"
    assert gate.check(applebot_android, **CONTRADICTION) is None
    assert gate.check(applebot_android, **CONTRADICTION) is None
    assert gate.check(applebot_android, **CONTRADICTION) == "Applebot"


def test_client_hint_contradiction_route_gets_429(client, monkeypatch):
    _install(monkeypatch, _gate(Clock(), total=1200))
    bad = {"User-Agent": ANDROID, "Sec-CH-UA-Platform": '"Windows"'}
    good = {"User-Agent": ANDROID, "Sec-CH-UA-Platform": '"Android"'}
    assert client.get("/", headers=bad).status_code == 200
    assert client.get("/", headers=bad).status_code == 200
    r = client.get("/", headers=bad)
    assert r.status_code == 429
    assert r.headers["Retry-After"] == "120"
    for _ in range(5):
        assert client.get("/", headers=good).status_code == 200


def _warnings(fn):
    seen = []

    class Collect(logging.Handler):
        def emit(self, record):
            seen.append(record.getMessage())

    handler = Collect(level=logging.WARNING)
    logging.getLogger().addHandler(handler)
    try:
        fn()
    finally:
        logging.getLogger().removeHandler(handler)
    return seen


def test_header_bucket_log_line_says_headers_not_user_agent():
    clock = Clock()
    gate = _gate(clock, total=1200)

    def run():
        for _ in range(4):  # 2 admitted, 2 deferred: one line, the second silent
            gate.check(BROWSER, **IMPOSSIBLE)
        clock.now += 61  # bucket full again
        for _ in range(3):  # 2 admitted, 1 deferred, plus the silent one
            gate.check(BROWSER, **IMPOSSIBLE)

    pid = os.getpid()
    assert _warnings(run) == [
        "crawler budget: matched on request headers, not User-Agent: "
        f'rule="(impossible headers)" deferred=1 own=1 global=0 pool=0 '
        f"pid={pid}",
        "crawler budget: matched on request headers, not User-Agent: "
        f'rule="(impossible headers)" deferred=2 own=2 global=0 pool=0 '
        f"pid={pid}",
    ]


def test_contradiction_log_line_does_not_name_the_fetch_metadata_rule():
    gate = _gate(Clock(), total=1200)

    def run():
        for _ in range(3):  # capacity 2: the third is deferred and logged
            gate.check(ANDROID, platform='"Windows"')

    assert _warnings(run) == [
        "crawler budget: matched on request headers, not User-Agent: "
        f'rule="(impossible headers)" deferred=1 own=1 global=0 pool=0 '
        f"pid={os.getpid()}"
    ]


def test_ua_log_line_is_unchanged_next_to_the_header_line():
    gate = _gate(Clock(), total=1200)

    def run():
        for _ in range(3):
            gate.check(APPLEBOT, **IMPOSSIBLE)

    assert _warnings(run) == [
        "crawler budget: crawler=Applebot deferred=1 own=1 global=0 pool=0 "
        f"pid={os.getpid()}"
    ]


def test_impossible_headers_pct_setting(monkeypatch):
    assert Settings().crawler_impossible_headers_pct == 1
    monkeypatch.setenv("CRAWLER_IMPOSSIBLE_HEADERS_PCT", "0")
    assert Settings().crawler_impossible_headers_pct == 0
    monkeypatch.setenv("CRAWLER_IMPOSSIBLE_HEADERS_PCT", "7")
    monkeypatch.setenv("CRAWLER_BUDGET_PER_MINUTE", "1200")
    s = Settings()
    assert s.crawler_impossible_headers_pct == 7
    gate = CrawlerBudget.from_settings(s)
    assert gate._impossible.rate * 60 == pytest.approx(84)


@pytest.mark.parametrize("value", ["-1", "101"])
def test_impossible_headers_pct_is_a_validated_percentage(monkeypatch, value):
    monkeypatch.setenv("CRAWLER_IMPOSSIBLE_HEADERS_PCT", value)
    with pytest.raises(ValueError):
        Settings()


# Priority on the global bucket and buckets shared across workers (#1026).
CLAUDEBOT = "Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko; compatible; ClaudeBot/1.0; +claudebot@anthropic.com)"


def _refusals(line):
    """The per-bucket counts on a deferral log line, parsed."""
    return {k: int(v) for k, v in re.findall(r"\b(own|global|pool)=(\d+)", line)}


def test_googlebot_is_admitted_while_applebot_and_an_unlisted_crawler_saturate():
    # The production shape that refused Googlebot: default budgets, 100 a
    # minute, Applebot and ClaudeBot (unlisted) asking ten times a second.
    clock = Clock()
    gate = _production_shaped_gate(clock)
    google = []
    low_refused = 0
    for tick in range(600):  # 60 s in 0.1 s steps
        low_refused += gate.check(APPLEBOT) is not None
        low_refused += gate.check(CLAUDEBOT) is not None
        if tick % 10 == 0:
            google.append(gate.check(GOOGLEBOT))
        clock.now += 0.1
    assert low_refused > 1000  # precondition: they really are saturating
    assert len(google) == 60
    assert google == [None] * 60


def test_a_low_share_crawler_is_served_only_from_the_top_of_the_global_bucket():
    # Global 600 a minute holds 100 tokens. bingbot at 50% draws it to 50.
    gate = _gate(
        Clock(), total=600, uas={"bingbot": 50, "Googlebot": 80, "Applebot": 10}
    )
    assert sum(gate.check(BINGBOT) is None for _ in range(200)) == 50
    assert gate._global.tokens == pytest.approx(50)
    # Applebot's own bucket is full, but 50 is below its 90% line...
    assert gate._find("Applebot").tokens == pytest.approx(10)
    assert gate.check(APPLEBOT) == "Applebot"
    # ...while Googlebot may draw the bucket down to 20%.
    assert gate.check(GOOGLEBOT) is None


def test_a_global_refusal_is_counted_as_one_on_the_log_line():
    gate = _gate(Clock(), total=600, uas={"bingbot": 50, "Applebot": 10})
    for _ in range(60):
        gate.check(BINGBOT)
    lines = _warnings(lambda: gate.check(APPLEBOT))
    applebot = [m for m in lines if "crawler=Applebot " in m]
    assert len(applebot) == 1
    assert _refusals(applebot[0]) == {"own": 0, "global": 1, "pool": 0}


def test_a_high_share_crawler_is_still_capped_by_its_own_share():
    clock = Clock()
    gate = _gate(clock, total=600, uas={"Googlebot": 80})  # 480 a minute
    admitted = 0
    for _ in range(1200):  # 60 s at 20 a second
        admitted += gate.check(GOOGLEBOT) is None
        clock.now += 0.05
    # A minute's share plus its ten-second burst (80 tokens).
    assert 480 <= admitted <= 480 + 80


def test_two_gates_on_one_file_share_their_buckets(tmp_path):
    path = str(tmp_path / "budget")
    clock = Clock()
    a = _gate(clock, total=1200, uas={"Applebot": 1}, shared_path=path)
    b = _gate(clock, total=1200, uas={"Applebot": 1}, shared_path=path)
    assert a.check(APPLEBOT) is None
    assert a.check(APPLEBOT) is None  # 1% of 1200 holds 2 tokens
    assert b.check(APPLEBOT) == "Applebot"
    # The second gate found the slots running and did not refill them.
    assert b._find("Applebot").tokens == pytest.approx(0)


def _hammer(path, deadline):
    """One process's share of the multi-process test: ask until the
    deadline, report (asked, admitted)."""
    gate = CrawlerBudget(600, {"Applebot": 100}, 4, 120, shared_path=path)
    asked = admitted = 0
    while time.monotonic() < deadline:
        asked += 1
        admitted += gate.check(APPLEBOT) is None
    return asked, admitted


def test_worker_processes_share_one_budget(tmp_path):
    path = str(tmp_path / "budget")
    window = 4.0
    deadline = time.monotonic() + window
    ctx = multiprocessing.get_context("spawn")
    with concurrent.futures.ProcessPoolExecutor(4, mp_context=ctx) as pool:
        results = list(pool.map(_hammer, [path] * 4, [deadline] * 4))
    # Precondition: at least two processes really asked at the same time.
    assert sum(asked > 0 for asked, _ in results) >= 2, results
    admitted = sum(n for _, n in results)
    # 600 a minute is 10 a second; the bucket holds 100. Four private
    # buckets would admit over 400.
    assert admitted <= 10 * window + 100 + 1, results


def test_from_settings_creates_one_file_only_when_the_budget_is_on(
    tmp_path, monkeypatch
):
    CrawlerBudget.from_settings(Settings())  # the default budget is 0
    assert list(tmp_path.iterdir()) == []
    monkeypatch.setenv("CRAWLER_BUDGET_PER_MINUTE", "120")
    CrawlerBudget.from_settings(Settings())
    CrawlerBudget.from_settings(Settings())  # a second worker, same file
    files = [p.name for p in tmp_path.iterdir()]
    assert len(files) == 1
    assert files[0].startswith("mimir-crawler-budget-")
    assert f"-{os.getppid()}-" in files[0]


def test_a_worker_whose_clock_read_lags_never_moves_a_stamp_back(tmp_path):
    # Worker B read the clock before waiting for the lock, so its `now`
    # is behind the stamp worker A just wrote. Moving the stamp back
    # would credit 1005..1010 twice.
    path = str(tmp_path / "budget")
    clock_a, clock_b = Clock(), Clock()
    a = _gate(clock_a, total=600, uas={"Applebot": 100}, shared_path=path)
    b = _gate(clock_b, total=600, uas={"Applebot": 100}, shared_path=path)
    clock_a.now = clock_b.now = 1010.0
    for _ in range(50):
        assert a.check(APPLEBOT) is None  # 100 tokens down to 50
    clock_b.now = 1005.0
    assert b.check(APPLEBOT) is None  # 49
    assert a.check(APPLEBOT) is None  # still 1010: nothing to refill
    assert a._find("Applebot").tokens == pytest.approx(48)


# Found by the pre-PR whole-diff review; each was red at dfd2268.


def test_unwritable_shared_dir_does_not_take_down_the_import(tmp_path, monkeypatch):
    missing = tmp_path / "does-not-exist"
    monkeypatch.setattr(crawler_budget, "shared_dir", lambda: str(missing))
    monkeypatch.setenv("CRAWLER_BUDGET_PER_MINUTE", "120")
    lines = _warnings(lambda: CrawlerBudget.from_settings(Settings()))
    assert any("cannot share buckets" in m for m in lines)
    gate = CrawlerBudget.from_settings(Settings())
    assert gate.check(APPLEBOT) is None


def _hammer_inherited(gate, deadline, q):
    asked = admitted = 0
    while time.monotonic() < deadline:
        asked += 1
        admitted += gate.check(APPLEBOT) is None
    q.put((asked, admitted))


def test_gate_built_before_fork_still_excludes_children(tmp_path):
    # gunicorn --preload builds the gate in the master, then forks.
    path = str(tmp_path / "budget")
    gate = CrawlerBudget(600, {"Applebot": 100}, 4, 120, shared_path=path)
    window = 3.0
    deadline = time.monotonic() + window
    ctx = multiprocessing.get_context("fork")
    q = ctx.Queue()
    procs = [
        ctx.Process(target=_hammer_inherited, args=(gate, deadline, q))
        for _ in range(4)
    ]
    for p in procs:
        p.start()
    # A timeout so a child stuck after fork fails the test, never hangs it.
    results = [q.get(timeout=60) for _ in procs]
    for p in procs:
        p.join(timeout=60)
    assert sum(asked > 0 for asked, _ in results) >= 2, results  # precondition
    assert sum(n for _, n in results) <= 10 * window + 100 + 1, results


def test_compose_comment_matches_shared_buckets():
    compose = (Path(__file__).resolve().parents[2] / "compose.yaml").read_text()
    assert "Buckets are per worker" not in compose


# Found by the review round on the fixes; red at 19854fa.


def test_fallback_keeps_pre_3_37_per_worker_totals(tmp_path, monkeypatch):
    monkeypatch.setattr(crawler_budget, "shared_dir", lambda: str(tmp_path / "nope"))
    monkeypatch.setenv("CRAWLER_BUDGET_PER_MINUTE", "120")
    monkeypatch.setenv("WORKERS", "8")
    gate = CrawlerBudget.from_settings(Settings())
    assert gate._find("Applebot").rate * 60 == pytest.approx(120 * 10 / 100 / 8)
    assert gate._global.tokens == pytest.approx(
        120 / 8 * crawler_budget.BURST_SECONDS / 60
    )


@pytest.mark.parametrize(
    "label", [crawler_budget.IMPOSSIBLE_KEY, crawler_budget.OVERFLOW_KEY]
)
@pytest.mark.parametrize("impossible_headers_pct", [0, 10])
@pytest.mark.parametrize("uppercase", [False, True])
@pytest.mark.parametrize("field", ["crawler_ua_budgets", "crawler_ua_markers"])
def test_crawler_name_matching_shared_bucket_is_refused(
    label, impossible_headers_pct, uppercase, field
):
    """Listed names and lowercased marker tokens share the internal namespace."""
    name = label.upper() if uppercase else label
    value = {name: 1} if field == "crawler_ua_budgets" else [name]
    with pytest.raises(ValueError, match="reserved"):
        Settings(
            **{field: value},
            crawler_impossible_headers_pct=impossible_headers_pct,
        )


@pytest.mark.parametrize("label", [crawler_budget.IMPOSSIBLE_KEY, OVERFLOW_KEY])
@pytest.mark.parametrize("impossible_headers_pct", [0, 10])
def test_safe_marker_suffix_cannot_emit_reserved_key(
    client, monkeypatch, label, impossible_headers_pct
):
    # A token prefix must start with a letter, so a reserved label starting
    # with '(' can only be emitted when the whole label is the marker.
    marker = label.split()[-1]
    settings = Settings(
        crawler_ua_markers=[marker.upper()],
        crawler_impossible_headers_pct=impossible_headers_pct,
        crawler_budget_per_minute=60,
    )
    gate = CrawlerBudget.from_settings(settings)
    ua = f"1{label}/1.0"
    assert gate.crawler_key(ua) == marker
    _install(monkeypatch, gate)
    assert _get(client, "/", ua).status_code == 200
    assert _get(client, "/", ua).status_code == 429


@pytest.mark.parametrize(
    ("ua", "key"),
    [
        # Node's fetch sends no version: 45k requests in one loop (#1303).
        ("undici", "undici"),
        ("  Undici ", "undici"),
        ("node-fetch/1.0 (+https://github.com/bitinn/node-fetch)", "node-fetch"),
        ("node-fetch/2.6.7", "node-fetch"),
        ("node-fetch", "node-fetch"),
        ("axios/1.7.2", "axios"),
        ("Go-http-client/1.1", "go-http-client"),
        ("Go-http-client/2.0", "go-http-client"),
        ("okhttp/4.12.0", "okhttp"),
        # A bare marker counts for the older markers too.
        ("curl", "curl"),
    ],
)
def test_default_http_library_user_agents_are_crawlers(ua, key):
    assert _gate(Clock()).crawler_key(ua) == key


@pytest.mark.parametrize(
    "ua",
    [
        DESKTOP_CHROME,
        BROWSER,
        CUBOT_BROWSER,
        # A marker inside a longer bare UA is not a bare marker.
        "undici-based-reader",
        "my undici app",
    ],
)
def test_browsers_and_longer_names_are_not_bare_markers(ua):
    assert _gate(Clock()).crawler_key(ua) is None
