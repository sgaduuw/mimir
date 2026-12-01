"""Year and month archive enrichment (#1288): the year page's busiest
threads, subsystems and releases, data-derived descriptions on both
pages, and long-lived edge lifetimes for closed years."""

import html
import re
import time
from datetime import UTC, datetime
from itertools import count

import pytest
from freezegun import freeze_time
from sqlalchemy import select

from mimir import cache
from mimir.extensions import SessionLocal
from mimir.models import Article, ArticleFile, ArticleList, Inbox, MainlineState
from tests._helpers import PRODUCTION_STATS, _cache_total, plan_of, planner_stats
from tests.test_routes._helpers import _meta_value, _seed_subsystem

_ids = count(1)


def _add(subject, when, *, parent=None, root=None, inbox="alpha", paths=()):
    """One article in `inbox`, threaded under `parent` (an Article) with
    `root` its materialised thread root. Returns the Article."""
    n = next(_ids)
    with SessionLocal() as s:
        ix = s.execute(select(Inbox).where(Inbox.name == inbox)).scalar_one()
        art = Article(
            message_id=f"enrich-{n}@example.com",
            subject=subject,
            author="Erin <erin@example.com>",
            date=when,
            thread_parent=parent.message_id if parent else None,
            subject_normalized=subject.lower(),
        )
        s.add(art)
        s.flush()
        s.add(
            ArticleList(
                article_id=art.id,
                inbox_id=ix.id,
                epoch="0.git",
                commit_sha=f"{n:040x}",
                thread_root_id=(root or parent or art).id,
            )
        )
        for p in paths:
            s.add(ArticleFile(article_id=art.id, path=p))
        s.commit()
        s.refresh(art)
        s.expunge(art)
        return art


def _thread(subject, size, when, *, paths=()):
    """A root plus `size - 1` replies, all at `when`."""
    root = _add(subject, when, paths=paths)
    for _ in range(size - 1):
        _add("Re: " + subject, when, parent=root, root=root)
    return root


def _desc(body):
    return html.unescape(_meta_value(body, "description"))


def _set_rules_version(version):
    with SessionLocal() as s:
        row = s.get(MainlineState, "linus")
        if row is None:
            s.add(MainlineState(tree_name="linus", last_commit_sha=version))
        else:
            row.last_commit_sha = version
        s.commit()


# --- month description ---


def test_month_description_is_built_from_the_data(client, frozen_clock):
    """alpha seeds January 2024 as one thread of two messages
    ("hello alpha"); the description names counts and the subject."""
    body = client.get("/alpha/2024/01/").get_data(as_text=True)
    assert _desc(body) == (
        "2 messages in 1 thread on alpha in January 2024. Top threads: hello alpha."
    )


def test_month_description_leads_with_the_busiest_threads_and_fits(
    client, frozen_clock
):
    when = datetime(2024, 5, 10, 12, tzinfo=UTC)
    _thread("quiet one", 2, when)
    _thread("the busiest thread", 6, when)
    _thread("second busiest", 4, when)
    _thread("third " + "z" * 80, 3, when)
    desc = _desc(client.get("/alpha/2024/05/").get_data(as_text=True))
    # Busiest first and whole; the list stops at the first subject that
    # does not fit, so a quieter short one never jumps the queue.
    assert desc == (
        "15 messages in 4 threads on alpha in May 2024. "
        "Top threads: the busiest thread; second busiest."
    )


def test_filtered_month_description_names_only_matching_threads(client, frozen_clock):
    when = datetime(2024, 5, 10, 12, tzinfo=UTC)
    _thread("busy talk", 5, when)
    _add("lonely question", when)
    desc = _desc(client.get("/alpha/2024/05/?filter=unanswered").get_data(as_text=True))
    assert desc == (
        "1 matching thread on alpha in May 2024. Top threads: lonely question."
    )


def test_month_description_clips_an_overlong_busiest_subject(client, frozen_clock):
    _thread("w" * 50 + " " + "v" * 200, 3, datetime(2024, 5, 10, tzinfo=UTC))
    desc = _desc(client.get("/alpha/2024/05/").get_data(as_text=True))
    assert desc.startswith("3 messages in 1 thread on alpha in May 2024. Top threads: ")
    assert desc.endswith("...")
    assert len(desc) <= 160


def test_month_description_hides_addresses_the_page_hides(
    client, frozen_clock, monkeypatch
):
    from mimir.config import settings

    monkeypatch.setattr(settings, "email_allowlist", [])
    _thread("question from leak@private.example", 3, datetime(2024, 5, 3, tzinfo=UTC))
    desc = _desc(client.get("/alpha/2024/05/").get_data(as_text=True))
    assert "question from" in desc
    assert "leak@private.example" not in desc
    assert "<redacted>" in desc


def test_month_etag_moves_and_body_changes_on_an_allowlist_change(
    client, frozen_clock, monkeypatch
):
    """The description's redaction reads the allowlist, a config knob.
    Caches are primed by a normal request first, never cleared."""
    from mimir.config import settings

    monkeypatch.setattr(settings, "email_allowlist", [])
    _thread("ask ok@visible.example", 3, datetime(2024, 5, 3, tzinfo=UTC))
    first = client.get("/alpha/2024/05/")
    assert "ok@visible.example" not in _desc(first.get_data(as_text=True))
    assert (
        client.get(
            "/alpha/2024/05/", headers={"If-None-Match": first.headers["ETag"]}
        ).status_code
        == 304
    )

    monkeypatch.setattr(settings, "email_allowlist", ["ok@visible.example"])
    second = client.get(
        "/alpha/2024/05/", headers={"If-None-Match": first.headers["ETag"]}
    )
    assert second.status_code == 200
    assert second.headers["ETag"] != first.headers["ETag"]
    assert "ok@visible.example" in _desc(second.get_data(as_text=True))


def test_empty_month_description(client, frozen_clock):
    desc = _desc(client.get("/alpha/2024/04/").get_data(as_text=True))
    assert desc == "No messages on alpha in April 2024."


def test_description_subject_redaction_is_linear_on_hostile_input():
    """A sender writes the subject; the redaction scans it."""
    from mimir.seo.descriptions import archive_description, description_subject

    hostile = "a@" * 300_000 + " b@c " * 100_000
    started = time.perf_counter()
    subject = description_subject(hostile, lambda e: "<redacted>")
    desc = archive_description("1 message on x in 2024", [subject])
    assert time.perf_counter() - started < 5
    assert len(desc) <= 160


# --- year page ---


def _section(body, heading):
    m = re.search(
        r"<section[^>]*>\s*<h2>" + re.escape(heading) + r"</h2>(.*?)</section>",
        body,
        re.DOTALL,
    )
    return m.group(1) if m else None


def test_year_lists_the_busiest_threads_with_thread_links(client, frozen_clock):
    from mimir.web.urls import thread_page_url

    big = _thread("big discussion", 5, datetime(2024, 2, 1, tzinfo=UTC))
    body = client.get("/alpha/2024/").get_data(as_text=True)
    threads = _section(body, "Busiest threads")
    assert threads is not None, body
    rows = re.findall(r'<a href="([^"]+)">([^<]+)</a>\s*<span[^>]*>(\d+)', threads)
    # art1 (2 messages) follows; art3 is a single message and is no
    # "busy thread", so it is left out.
    assert rows == [
        (thread_page_url(big.id, big.date, "alpha"), "big discussion", "5"),
        (rows[1][0], "hello alpha", "2"),
    ]
    assert "cross-posted note" not in threads


def test_year_threads_count_only_that_years_messages(client, frozen_clock):
    root = _thread("spans years", 2, datetime(2023, 12, 30, tzinfo=UTC))
    for _ in range(3):
        _add(
            "Re: spans years", datetime(2024, 1, 3, tzinfo=UTC), parent=root, root=root
        )
    body = client.get("/alpha/2024/").get_data(as_text=True)
    assert re.search(r">spans years</a>\s*<span[^>]*>3\b", body), body
    body = client.get("/alpha/2023/").get_data(as_text=True)
    assert re.search(r">spans years</a>\s*<span[^>]*>2\b", body), body


def test_year_lists_the_busiest_subsystems(client, frozen_clock):
    from mimir.subsystems import subsystem_path

    _seed_subsystem("NETWORKING", "Maintained", ["net/"])
    _seed_subsystem("BCACHEFS", "Supported", ["fs/bcachefs/"])
    _seed_subsystem("THE REST", "Buried alive", ["*"])
    when = datetime(2024, 2, 1, tzinfo=UTC)
    for i in range(3):
        _add(f"[PATCH] net {i}", when, paths=["net/core/a.c", "net/core/b.c"])
    _add("[PATCH] bcachefs", when, paths=["fs/bcachefs/super.c"])
    body = client.get("/alpha/2024/").get_data(as_text=True)
    subs = _section(body, "Busiest subsystems")
    assert subs is not None, body
    rows = re.findall(r'<a href="([^"]+)">([^<]+)</a>\s*<span[^>]*>(\d+)', subs)
    # Counted per patch, not per file; the catch-all is no subsystem.
    assert rows == [
        (subsystem_path("alpha", "NETWORKING"), "networking", "3"),
        (subsystem_path("alpha", "BCACHEFS"), "bcachefs", "1"),
    ]


def test_year_lists_the_releases_tagged_that_year(client, frozen_clock):
    from mimir.release_history import (
        LISTED_RELEASES_KEY,
        release_history_path,
    )

    cache.set(
        LISTED_RELEASES_KEY,
        [["v6.12", "2024-11-17"], ["v6.8", "2024-03-10"], ["v6.7", "2023-12-31"]],
        3600,
    )
    body = client.get("/alpha/2024/").get_data(as_text=True)
    releases = _section(body, "Linux releases in 2024")
    assert releases is not None, body
    assert re.findall(r'<a href="([^"]+)">(v[\d.]+)</a>', releases) == [
        (release_history_path("v6.8"), "v6.8"),
        (release_history_path("v6.12"), "v6.12"),
    ]


def test_year_without_a_release_row_renders_no_release_section(client, frozen_clock):
    body = client.get("/alpha/2024/").get_data(as_text=True)
    assert "Linux releases in" not in body


def test_year_description_is_built_from_the_data(client, frozen_clock):
    """alpha 2024: Jan 2 + Mar 1 messages; one thread with replies."""
    desc = _desc(client.get("/alpha/2024/").get_data(as_text=True))
    assert desc == (
        "3 messages on alpha in 2024, the most in January. Top threads: hello alpha."
    )


def test_year_etag_moves_and_body_changes_on_a_maintainers_reload(client, frozen_clock):
    """Subsystem attribution is the product of the rules and the paths.
    The year row is primed by a normal request, never cleared."""
    _set_rules_version("rules-1")
    _seed_subsystem("NETWORKING", "Maintained", ["net/"])
    _add("[PATCH] net", datetime(2024, 2, 1, tzinfo=UTC), paths=["net/core/a.c"])
    first = client.get("/alpha/2024/")
    assert ">networking</a>" in first.get_data(as_text=True)

    # A MAINTAINERS reload renames the section.
    with SessionLocal() as s:
        from mimir.models import Subsystem

        s.execute(
            select(Subsystem).where(Subsystem.name == "NETWORKING")
        ).scalar_one().name = "NETWORKING [CORE]"
        s.commit()
    _set_rules_version("rules-2")

    second = client.get(
        "/alpha/2024/", headers={"If-None-Match": first.headers["ETag"]}
    )
    assert second.status_code == 200
    assert second.headers["ETag"] != first.headers["ETag"]
    assert ">networking [core]</a>" in second.get_data(as_text=True)


@pytest.mark.parametrize(
    ("year", "edge"),
    [
        ("2026", None),  # open year: current rules, no edge override
        ("2025", 3600),  # just closed
        ("2024", 30 * 86400),
        ("2015", 30 * 86400),
    ],
)
@freeze_time("2026-01-15 12:00:00")
def test_closed_years_get_a_long_edge_lifetime(client, year, edge):
    response = client.get(f"/alpha/{year}/")
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "public, max-age=600"
    if edge is None:
        assert "Cloudflare-CDN-Cache-Control" not in response.headers
    else:
        assert response.headers["Cloudflare-CDN-Cache-Control"] == f"max-age={edge}"


# --- plans, under production statistics ---


@pytest.mark.parametrize(
    ("total", "fragments", "expected"),
    [
        # lkml-sized: walk the year by date, probe membership by key.
        (
            6_400_000,
            ("INDEXED BY ix_articles_date",),
            (
                r"^SEARCH a USING (COVERING )?INDEX ix_articles_date "
                r"\(date>\? AND date<\?\)",
                r"^SEARCH al USING (COVERING )?INDEX "
                r"sqlite_autoindex_article_lists_1 \(article_id=\? AND inbox_id=\?\)",
            ),
        ),
        # A small inbox drives from its own rows.
        (
            50_000,
            (),
            (
                r"^SEARCH al USING (COVERING )?INDEX "
                r"ix_article_lists_(inbox_id|thread_root) \(inbox_id=\?",
                r"^SEARCH a USING INTEGER PRIMARY KEY",
            ),
        ),
    ],
)
@pytest.mark.parametrize("match", ["thread_root_id AS root_id", "group_concat(af.path"])
def test_year_highlight_plans(total, fragments, expected, match):
    from mimir.archive_year import year_highlights

    with SessionLocal() as s:
        inbox = s.execute(select(Inbox).where(Inbox.name == "alpha")).scalar_one()
        _cache_total(inbox, total)
        with planner_stats(SessionLocal, PRODUCTION_STATS):
            plan = plan_of(
                s,
                lambda: year_highlights(s, inbox, 2024, force=True),
                match,
                required_sql=fragments,
            )
    for pattern in expected:
        assert re.search(pattern, plan, re.MULTILINE), plan
    if match.startswith("group_concat"):
        assert re.search(
            r"^SEARCH af USING COVERING INDEX sqlite_autoindex_article_files_1 "
            r"\(article_id=\?\)",
            plan,
            re.MULTILINE,
        ), plan
    assert not re.search(r"^SCAN (a|al|af)\b", plan, re.MULTILINE), plan
