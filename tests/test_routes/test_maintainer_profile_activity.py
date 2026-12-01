"""Profile recent activity: warmed 30-day rows, body-digest ETag, sitemap lastmod."""

import re
from datetime import UTC, datetime, timedelta
from xml.etree import ElementTree as ET

import pytest

from mimir import cache
from mimir.models import ArticleTrailer, Mailmap, Subsystem
from tests._dom import parse
from tests.test_routes._helpers import _json_ld_blocks
from tests.test_routes.test_maintainer_feeds import (
    ADDRESS,
    NS,
    PATH,
    _maintainer,
    _message,
)
from tests.test_routes.test_maintainers import _add_subsystem

PROFILE = "/maintainers/" + ADDRESS
BASE = "http://localhost"
SITEMAP_NS = {"s": "http://www.sitemaps.org/schemas/sitemap/0.9"}


def _warm(session):
    from mimir.maintainer_recent import warm_maintainer_recent

    warm_maintainer_recent(session, sitemap_base=BASE)


def _forbid_compute(monkeypatch):
    from mimir import maintainer_recent
    from mimir.web import urls

    def forbidden(*args, **kwargs):
        pytest.fail("Profile attempted cold activity computation")

    monkeypatch.setattr(maintainer_recent, "compute_recent", forbidden)
    monkeypatch.setattr(urls, "_canonical_destinations_for", forbidden)


def _review(session, title, reviewer=ADDRESS, roles=("Reviewed-by",), age=30):
    # The window is [now - 30 days, now): a frozen-clock article at age 0
    # sits on the open bound and is excluded, as future-dated mail is.
    article = _message(session, title, "patch@person.example", age=age)
    for role in roles:
        session.add(
            ArticleTrailer(
                article_id=article.id,
                role=role,
                name="Foo",
                address=reviewer,
                address_normalized=reviewer,
            )
        )
    session.commit()
    return article


def _sections(response):
    dom = parse(response.get_data(as_text=True))
    return (
        dom,
        dom.find_all("section", id="recent-messages"),
        dom.find_all("section", id="recent-reviews"),
    )


def test_warmed_profile_renders_postings_reviews_and_dates(
    client, session, frozen_clock, monkeypatch
):
    _maintainer(session)
    posting = _message(session, "own-posting", ADDRESS, inboxes=("beta",), age=60)
    reviewed = _review(session, "reviewed-patch", roles=("Acked-by", "Reviewed-by"))
    feed = client.get(PATH)
    expected = ET.fromstring(feed.data).find("a:entry", NS).find("a:link", NS)
    _warm(session)
    _forbid_compute(monkeypatch)
    response = client.get(PROFILE)
    assert response.status_code == 200
    dom, messages, reviews = _sections(response)
    assert len(messages) == 1 and len(reviews) == 1
    link = messages[0].find("a")
    # Same canonical predicate as the feed, byte for byte.
    assert link.attrs["href"] == expected.attrib["href"].removeprefix(BASE)
    assert link.text() == "own-posting" and "beta" in messages[0].text()
    review_row = reviews[0].find("li")
    assert review_row.find("a").text() == "reviewed-patch"
    assert "Acked-by, Reviewed-by" in review_row.text()
    assert "patch@person.example" not in response.get_data(as_text=True)
    times = [t.attrs["datetime"] for t in dom.find_all("time")]
    assert any(t.startswith(posting.date.isoformat()[:19]) for t in times)
    payload = _json_ld_blocks(response.get_data(as_text=True))[0]
    assert payload["dateModified"].startswith(reviewed.date.isoformat()[:19])
    assert payload["mainEntity"]["knowsAbout"] == ["feed owner"]
    assert "email" not in payload["mainEntity"]
    description = dom.find("meta", name="description").attrs["content"]
    counts = re.search(r"\b(\d+) messages? and (\d+) review trailers?", description)
    assert counts and counts.groups() == ("1", "2")
    assert len(description) <= 160


def test_cold_profile_omits_activity_without_computing(
    client, session, frozen_clock, monkeypatch
):
    _maintainer(session)
    _message(session, "unwarmed", ADDRESS)
    _forbid_compute(monkeypatch)
    response = client.get(PROFILE)
    assert response.status_code == 200
    _dom, messages, reviews = _sections(response)
    assert not messages and not reviews
    payload = _json_ld_blocks(response.get_data(as_text=True))[0]
    assert "dateModified" not in payload


def test_quiet_month_is_distinct_from_cold(client, session, frozen_clock, monkeypatch):
    _maintainer(session)
    # Outside the window: a quiet month, not a cold row.
    _message(session, "old-news", ADDRESS, age=31 * 86400)
    _warm(session)
    _forbid_compute(monkeypatch)
    response = client.get(PROFILE)
    _dom, messages, reviews = _sections(response)
    assert "No messages in the last 30 days" in messages[0].text()
    assert "No review trailers in the last 30 days" in reviews[0].text()
    assert "old-news" not in response.get_data(as_text=True)
    assert "dateModified" not in _json_ld_blocks(response.get_data(as_text=True))[0]


def test_limit_keeps_newest_and_counts_the_whole_window(client, session, frozen_clock):
    from mimir.maintainer_recent import RECENT_ITEM_LIMIT

    _maintainer(session)
    total = RECENT_ITEM_LIMIT + 3
    for index in range(total):
        _message(session, f"activity-{index}", ADDRESS, age=index * 60 + 30)
    _warm(session)
    _dom, messages, _reviews = _sections(client.get(PROFILE))
    assert [a.text() for a in messages[0].find_all("a")] == [
        f"activity-{i}" for i in range(RECENT_ITEM_LIMIT)
    ]
    assert f"Newest of {total} in the last 30 days" in messages[0].text()


def test_retired_mailmap_address_folds_into_the_profile(client, session, frozen_clock):
    _maintainer(session)
    session.add(Mailmap(old_address="old@bar.org", address=ADDRESS))
    session.commit()
    _message(session, "under-old-address", "Foo <OLD@bar.org>", age=30)
    _review(session, "old-review", reviewer="old@bar.org")
    _warm(session)
    body = client.get(PROFILE).get_data(as_text=True)
    assert "under-old-address" in body and "old-review" in body


def test_etag_revalidates_and_moves_with_new_mail(client, session, frozen_clock):
    _maintainer(session)
    _message(session, "first", ADDRESS, age=120)
    _warm(session)
    first = client.get(PROFILE)
    etag = first.headers["ETag"]
    assert first.headers["Cache-Control"] == "public, no-cache"
    again = client.get(PROFILE, headers={"If-None-Match": etag})
    assert again.status_code == 304
    assert again.headers["Cache-Control"] == "public, no-cache"
    # Prime normally, never clear: the change must reach the body and tag.
    _message(session, "second", ADDRESS, age=30)
    _warm(session)
    changed = client.get(PROFILE, headers={"If-None-Match": etag})
    assert changed.status_code == 200
    assert "second" in changed.get_data(as_text=True)
    assert changed.headers["ETag"] != etag


def test_etag_moves_with_env_knobs(client, session, frozen_clock, monkeypatch):
    from mimir.config import settings

    _maintainer(session)
    _review(session, "allowlisted-author")
    _warm(session)
    before = client.get(PROFILE)
    assert "patch@person.example" not in before.get_data(as_text=True)
    with monkeypatch.context() as knob:
        knob.setattr(
            settings, "email_allowlist", [*settings.email_allowlist, "@person.example"]
        )
        after = client.get(PROFILE, headers={"If-None-Match": before.headers["ETag"]})
        assert after.status_code == 200
        assert "patch@person.example" in after.get_data(as_text=True)
        assert after.headers["ETag"] != before.headers["ETag"]
    # The stored thread URLs follow the render cap: the row is cold, not stale.
    monkeypatch.setattr(
        settings, "thread_view_render_cap", settings.thread_view_render_cap + 1
    )
    capped = client.get(PROFILE, headers={"If-None-Match": before.headers["ETag"]})
    assert capped.status_code == 200
    assert not _sections(capped)[2]


def _lastmods(client):
    root = ET.fromstring(client.get("/sitemap-maintainers.xml").data)
    return {
        url.find("s:loc", SITEMAP_NS).text: getattr(
            url.find("s:lastmod", SITEMAP_NS), "text", None
        )
        for url in root.findall("s:url", SITEMAP_NS)
    }


def test_sitemap_lastmod_is_the_profile_date_modified(client, session, frozen_clock):
    _maintainer(session)
    _add_subsystem(session, "QUIET", "Maintained", [("M", "Quiet", "quiet@bar.org")])
    _message(session, "dated", ADDRESS, age=2 * 86400)
    _warm(session)
    payload = _json_ld_blocks(client.get(PROFILE).get_data(as_text=True))[0]
    lastmods = _lastmods(client)
    assert lastmods[BASE + PROFILE] == payload["dateModified"][:10]
    assert lastmods[BASE + "/maintainers/quiet@bar.org"] is None
    # A request-path rebuild reads the same rows back from the cache.
    cache.delete("sitemap:maintainers")
    assert _lastmods(client) == lastmods


def test_pull_requests_are_filtered_to_this_maintainer(
    client, session, frozen_clock, monkeypatch
):
    from mimir.linus_pulls import LinusPull, LinusPulls
    from mimir.web.routes import maintainers

    _maintainer(session)
    now = datetime.now(UTC)
    rows = [
        LinusPull(
            subject="[GIT PULL] feed owner fixes",
            url="/alpha/own-pull",
            author="Foo Maintainer <FOO@bar.org>",
            date=now,
            state="merged",
        ),
        LinusPull(
            subject="[GIT PULL] someone else",
            url="/alpha/other-pull",
            author="Other <other@bar.org>",
            date=now - timedelta(hours=1),
            state="pending",
        ),
    ]
    calls = []

    def cached_only(session, state=None, *, compute_on_miss=True):
        calls.append(compute_on_miss)
        return LinusPulls(anchor="v6.18", rows=rows)

    monkeypatch.setattr(maintainers, "linus_pulls", cached_only)
    body = client.get(PROFILE).get_data(as_text=True)
    section = parse(body).find("section", id="pull-requests")
    assert section is not None and "Since v6.18" in section.text()
    hrefs = [a.attrs["href"] for a in section.find_all("a")]
    assert "/alpha/own-pull" in hrefs and "/alpha/other-pull" not in hrefs
    assert calls == [False]


def test_co_maintainers_link_addressable_peers_only(client, session):
    _add_subsystem(
        session,
        "SHARED",
        "Maintained",
        [
            ("M", "Foo Maintainer", ADDRESS),
            ("M", "Peer One", "Peer@bar.org"),
            ("M", "Bad", "bad/peer@bar.org"),
            ("R", "Reviewer Only", "reviewer@bar.org"),
        ],
    )
    section = parse(client.get(PROFILE).get_data(as_text=True)).find(
        "section", id="co-maintainers"
    )
    links = section.find_all("a")
    assert [a.attrs["href"] for a in links] == ["/maintainers/peer@bar.org"]
    assert links[0].text() == "Peer One"
    assert client.get(links[0].attrs["href"]).status_code == 200


def test_subsystem_activity_comes_from_the_warmed_row(client, session, frozen_clock):
    from mimir.mailmap import rules_version
    from mimir.subsystems_dashboard.activity import (
        SubsystemActivity,
        global_subsystem_activity_key,
    )

    _maintainer(session)
    subsystem = session.query(Subsystem).filter_by(name="FEED OWNER").one()
    ranking = [
        SubsystemActivity(
            id=subsystem.id,
            name="FEED OWNER",
            inbox_name="beta",
            message_count=42,
            last_activity=datetime(2024, 6, 14, 9, tzinfo=UTC),
        )
    ]
    cache.set(global_subsystem_activity_key(rules_version(session)), ranking, 3600)
    _warm(session)
    line = parse(client.get(PROFILE).get_data(as_text=True)).find(
        "small", cls="maintainer-subsystem-activity"
    )
    assert "42 messages in 7 days, busiest on beta, last 2024-06-14" in line.text()


def test_plans_use_the_date_index_and_section_index(session, seeded_db):
    from mimir import maintainer_recent
    from mimir.maintainer_directory import co_maintainers
    from tests._helpers import PRODUCTION_STATS, plan_of, planner_stats

    _add_subsystem(
        session, "PLAN", "Maintained", [("M", "A", "a@x.org"), ("M", "B", "b@x.org")]
    )
    with planner_stats(seeded_db, PRODUCTION_STATS):
        author_plan = plan_of(
            session,
            lambda: maintainer_recent.compute_recent(session),
            "SELECT id, author, date FROM articles",
            required_sql=("INDEXED BY ix_articles_date",),
        )
        trailer_plan = plan_of(
            session,
            lambda: maintainer_recent.compute_recent(session),
            "SELECT a.id, a.date, t.address_normalized",
            required_sql=("CROSS JOIN article_trailers",),
        )
        peer_plan = plan_of(
            session,
            lambda: co_maintainers(session, "a@x.org"),
            "AS shared",
        )
    assert "SEARCH articles USING INDEX ix_articles_date (date>? AND date<?)" in (
        author_plan
    )
    assert "SEARCH a USING COVERING INDEX ix_articles_date (date>? AND date<?)" in (
        trailer_plan
    )
    assert "SEARCH t USING INDEX ix_article_trailers_article_id (article_id=?)" in (
        trailer_plan
    )
    assert "SCAN" not in author_plan + trailer_plan
    assert "USING INDEX ix_subsystem_maintainers_subsystem_id (subsystem_id=?)" in (
        peer_plan
    )
