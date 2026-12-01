"""Tests for mimir/cli/cache.py: `warm-cache` (worker plumbing,
verbose vs default output, per-key dashboard / reviewer /
atom-feed / sitemap targets), `analyze`, and `vacuum`
(post-vacuum size reporting)."""

from datetime import UTC, datetime, timedelta

import pytest
from click.testing import CliRunner
from sqlalchemy import select

from mimir.broker import _context
from mimir.broker.pools import ReadSessionPool
from mimir.broker.writes import WriterThread
from mimir.cli.cache import warm_cache_command
from mimir.cli.maintenance import analyze_command, vacuum_command
from mimir.inboxes import set_tracked_authors
from mimir.models import Article, ArticleList, Inbox


@pytest.fixture
def _active_broker_context():
    """Register an active pool + writer for the duration of each test.

    warm_cache_command dispatches warm_inbox / warm_global RPCs to the
    session broker; those handlers call _context.get_active_pool() and
    _context.get_active_writer(). Without a registration here, the warm
    handlers raise "No active broker; call set_active() first". The
    session-scoped _session_broker fixture provides the socket but does
    NOT register a pool+writer (that is per-test scope, owned here).

    Used as an explicit fixture argument on the tests that invoke
    warm_cache_command (not autouse, to avoid polluting tests that
    call cache.set() + cache.get() directly and need synchronous
    commit semantics). Saves and restores the pre-test context so any
    outer registration (from broker_running in other test modules) is
    not silently lost."""
    saved_pool = _context._active_pool
    saved_writer = _context._active_writer
    pool = ReadSessionPool.from_settings()
    writer = WriterThread.from_settings()
    writer.start()
    try:
        _context.set_active(pool, writer)
        yield
    finally:
        writer.stop(timeout=5)
        pool.close()
        if saved_pool is not None and saved_writer is not None:
            _context.set_active(saved_pool, saved_writer)
        else:
            _context.clear_active()


def _drain_writer(timeout: float = 10.0) -> None:
    """FIFO barrier against the active WriterThread.

    Warm handlers submit their cache writes fire-and-forget
    (`cache.set` drops the WriteFuture on a handler thread, matching its
    best-effort posture), so a warm-cache CLI exit means "writes
    submitted", not "writes committed". The writer queue is FIFO:
    awaiting a sentinel op guarantees every write submitted before
    it has committed. Call between the CliRunner invocation and any
    assertion that reads cache rows, or the assertion races the
    writer thread (the #465 flake: on a loaded CI runner the last-
    submitted key was still queued when the test's SELECT ran)."""
    from mimir.broker.writes import WriteOp

    writer = _context.get_active_writer()
    writer.submit(WriteOp(label="test:drain", fn=lambda conn: None)).result(
        timeout=timeout
    )


def test_warm_cache_parallel_refreshes_near_expiry_rows(
    seeded_db, _active_broker_context
):
    """The CLI fans requests out to broker workers, which enter their
    own warm scope. A fresh-but-near-expiry row must be recomputed
    there rather than skipped as an ordinary request-path hit."""
    from sqlalchemy import delete as sql_delete

    from mimir.cache import _ns
    from mimir.extensions import SessionLocal
    from mimir.models import CacheEntry

    # active_threads target for alpha; key matches dashboard helper.
    key = "active_threads:alpha:7:10"
    near_expiry = int(datetime.now(UTC).timestamp()) + 30  # 30 s left
    with SessionLocal() as s:
        s.execute(sql_delete(CacheEntry).where(CacheEntry.key == _ns(key)))
        s.add(CacheEntry(key=_ns(key), value="[]", expires_at=near_expiry))
        s.commit()

    result = CliRunner().invoke(warm_cache_command, ["--workers", "4"])
    assert result.exit_code == 0
    _drain_writer()

    with SessionLocal() as s:
        row = s.execute(
            select(CacheEntry).where(CacheEntry.key == _ns(key))
        ).scalar_one()
    # Without the broker worker's warm scope, the still-live
    # 30s-remaining row would have short-circuited and `expires_at`
    # would still be near `near_expiry`. Successful refresh pushes
    # it out by the full TTL.
    assert row.expires_at > near_expiry + 60, (
        f"expected refresh to extend expires_at well past {near_expiry}, "
        f"got {row.expires_at}; broker worker may not have "
        f"entered its warm scope"
    )


def test_warm_cache_default_emits_only_summary(seeded_db, _active_broker_context):
    """Default verbosity collapses per-key timings into one summary
    line so the scheduler log doesn't scale with inbox count."""
    result = CliRunner().invoke(warm_cache_command, [])
    assert result.exit_code == 0
    lines = result.output.strip().splitlines()
    assert any(
        line.startswith("warm-cache:") and "ms total" in line for line in lines
    ), result.output
    # No per-key timing lines (those end with "<n> ms" without "total").
    per_key = [
        line for line in lines if line.endswith(" ms") and "ms total" not in line
    ]
    assert per_key == [], f"unexpected per-key lines at default verbosity: {per_key}"


def test_warm_cache_subsystem_dashboards_populate_cache(
    seeded_db, _active_broker_context
):
    """When an inbox has at least one most-active subsystem, the warm
    target writes cache rows for all four per-subsystem helpers. A
    silent regression in the helper composition (one helper dropped,
    wrong argument shape) wouldn't fail the timing-line assertion
    above but would leave a cold page; this asserts the actual rows."""
    from sqlalchemy import select as sa_select

    from mimir.extensions import SessionLocal
    from mimir.models import (
        ArticleFile,
        CacheEntry,
        Subsystem,
        SubsystemPath,
    )

    # Seed: one subsystem with one matching article, in 'alpha'.
    # Use a *relative* date so the article stays inside the
    # `most_active_subsystems_in_inbox` 7-day window regardless of
    # when the test runs. Hardcoded dates (the original shape) drift
    # past the window as wall-clock advances; we hit that on
    # 2026-05-20 when CI started failing the very test that had been
    # green the day before.
    recent = datetime.now(UTC) - timedelta(days=2)
    with SessionLocal() as s:
        sub = Subsystem(name="BCACHEFS", status="Supported")
        s.add(sub)
        s.flush()
        s.add(SubsystemPath(subsystem_id=sub.id, glob="fs/bcachefs/", is_exclude=False))
        art = Article(
            message_id="warm-sub@x",
            subject="patch",
            author="A",
            date=recent,
            thread_parent=None,
            subject_normalized="patch",
        )
        s.add(art)
        s.flush()
        alpha = s.execute(sa_select(Inbox).where(Inbox.name == "alpha")).scalar_one()
        s.add(ArticleFile(article_id=art.id, path="fs/bcachefs/super.c"))
        s.add(
            ArticleList(
                article_id=art.id,
                inbox_id=alpha.id,
                epoch="0.git",
                commit_sha="ab" * 20,
            )
        )
        s.commit()
        sub_id = sub.id

    # `--workers 1` keeps the CLI-side RPC dispatch serial so the
    # broker processes one warm job at a time (deterministic write
    # submission order). It does NOT close the visibility race the
    # earlier version of this comment claimed it did: warm handlers
    # submit cache writes fire-and-forget to the WriterThread, so
    # CLI exit means "submitted", not "committed". `_drain_writer()`
    # below is what makes the assertions safe (#465).
    #
    # `--tier slow` because that's the only tier that now dispatches
    # per-(inbox, subsystem) warm_subsystem RPCs (Option A,
    # 2026-06-01). `--tier all` / `--tier fast` deliberately skip the
    # subsystem fan-out.
    result = CliRunner().invoke(
        warm_cache_command, ["--workers", "1", "--tier", "slow"]
    )
    assert result.exit_code == 0
    _drain_writer()

    # All four per-subsystem dashboard helpers must have cached a row
    # for this subsystem.
    expected_keys = [
        f"recent_postings_v1:alpha:{sub_id}:30:30",
        f"active_threads_in_subsystem:alpha:{sub_id}:7:10",
        f"daily_volume_in_subsystem:alpha:{sub_id}:30",
        # Trailing segment is the rules version, empty here (no load).
        f"active_reviewers_in_subsystem:alpha:{sub_id}:30:10:",
    ]
    from mimir.cache import _ns

    with SessionLocal() as s:
        present = {
            row.key
            for row in s.execute(
                sa_select(CacheEntry).where(
                    CacheEntry.key.in_([_ns(k) for k in expected_keys])
                )
            )
            .scalars()
            .all()
        }
    for k in expected_keys:
        assert _ns(k) in present, (
            f"warm-cache did not populate {k}; per-subsystem dashboard "
            f"will be cold on first visit"
        )


def test_warm_cache_warms_reviewer_pages_from_per_subsystem_dashboards(
    seeded_db,
    _active_broker_context,
):
    """Per-reviewer page (`/<inbox>/reviewer/<addr>`) is reached via
    each per-subsystem dashboard's "Active reviewers" list. warm-cache
    must collect those addresses across the top-N subsystems it
    warms, dedup, and pre-warm `articles_reviewed_by` for each so
    the page is instant on first click. #195. Arguments must match
    the route's `articles_reviewed_by` call site
    (limit=REVIEWS_PER_PAGE_LIMIT = 100) or the cache key diverges."""
    from sqlalchemy import select as sa_select

    from mimir.extensions import SessionLocal
    from mimir.models import (
        ArticleFile,
        ArticleTrailer,
        CacheEntry,
        Subsystem,
        SubsystemPath,
    )

    # Seed: one subsystem, one recent in-subsystem article with one
    # review trailer. The address is what active_reviewers_in_subsystem
    # will surface and what we expect warm-cache to look up via
    # articles_reviewed_by. Relative date (see companion test above)
    # so the article stays inside the 7-day "most active" window
    # regardless of when the test runs.
    recent = datetime.now(UTC) - timedelta(days=2)
    with SessionLocal() as s:
        sub = Subsystem(name="BCACHEFS", status="Supported")
        s.add(sub)
        s.flush()
        s.add(
            SubsystemPath(
                subsystem_id=sub.id,
                glob="fs/bcachefs/",
                is_exclude=False,
            )
        )
        alpha = s.execute(sa_select(Inbox).where(Inbox.name == "alpha")).scalar_one()
        art = Article(
            message_id="reviewer-warm@x",
            subject="patch with reviewer",
            author="A",
            date=recent,
            thread_parent=None,
            subject_normalized="patch with reviewer",
        )
        s.add(art)
        s.flush()
        s.add(ArticleFile(article_id=art.id, path="fs/bcachefs/super.c"))
        s.add(
            ArticleList(
                article_id=art.id,
                inbox_id=alpha.id,
                epoch="0.git",
                commit_sha="cd" * 20,
            )
        )
        s.add(
            ArticleTrailer(
                article_id=art.id,
                role="Reviewed-by",
                name="David Reviewer",
                address="david@kernel.org",
                address_normalized="david@kernel.org",
            )
        )
        s.commit()

    # `--workers 1` for serial RPC dispatch, same as the sibling test.
    # The visibility race (#465: this key was missing on a loaded CI
    # runner because the WriterThread hadn't committed it yet — it's
    # the LAST write the alpha warm chain submits) is closed by
    # `_drain_writer()` below, not by the worker count.
    # `--tier slow` because per-(inbox, subsystem) warm_subsystem RPCs
    # (which surface the reviewers list and warm articles_reviewed_by)
    # only dispatch on the slow tier per Option A (2026-06-01).
    result = CliRunner().invoke(
        warm_cache_command, ["--workers", "1", "--tier", "slow"]
    )
    assert result.exit_code == 0
    _drain_writer()

    from mimir.cache import _ns
    from mimir.mailmap import rules_version

    with SessionLocal() as s:
        expected_key = (
            f"articles_reviewed_by:alpha:david@kernel.org:100:{rules_version(s)}"
        )
        present = s.execute(
            sa_select(CacheEntry).where(CacheEntry.key == _ns(expected_key))
        ).scalar_one_or_none()
    assert present is not None, (
        f"warm-cache did not populate {expected_key}; the reviewer page "
        f"will be cold on first visit"
    )


def test_warm_cache_includes_atom_feed_sources(seeded_db, _active_broker_context):
    """The atom routes use `feed_articles(limit=FEED_ENTRY_LIMIT)`
    for inboxes and tracked authors, a different
    cache key from the dashboard's `limit=5/10` calls. Warm both so
    the first feed poll per hour returns a cache-hit too."""
    from mimir import cache

    set_tracked_authors("alpha", {"Examples": "example.com"})
    result = CliRunner().invoke(warm_cache_command, [])
    assert result.exit_code == 0
    # CLI exit means "submitted", not "committed"; see `_drain_writer`.
    # Missed by the #465 sweep and the most exposed test of the set,
    # because the `author_recent:*` keys below are submitted late in
    # the warm cycle, so they are the ones still queued when a loaded
    # runner reaches the assertions (#583).
    _drain_writer()
    # Feed-flavour and tracker rows must actually land in the cache
    # (the legacy per-target verbose echo went into broker logs).
    assert cache.get("feed_articles:alpha:5:1000:") is not None
    assert cache.get("feed_articles:beta:5:1000:") is not None
    # author_recent key uses the email substring directly, not the label.
    assert cache.get("author_recent:alpha:example.com:5") is not None
    assert cache.get("feed_articles:alpha:5:1000:example.com") is not None


def test_warm_cache_skips_sitemap_when_site_base_url_unset(
    seeded_db, monkeypatch, _active_broker_context
):
    """Without SITE_BASE_URL, sitemap renders rely on `request.url_root`
    which isn't available from the CLI. Warm-cache skips them rather
    than poison the cache with relative-looking URLs."""
    from mimir.config import settings

    monkeypatch.setattr(settings, "site_base_url", "")
    result = CliRunner().invoke(warm_cache_command, ["-v"])
    assert result.exit_code == 0
    assert "sitemap:index" not in result.output
    assert "sitemap:meta" not in result.output
    assert "sitemap:inbox:" not in result.output


def test_warm_cache_includes_sitemap_when_site_base_url_set(
    seeded_db, monkeypatch, _active_broker_context
):
    """With SITE_BASE_URL set, warm-cache pre-renders the sitemap
    surfaces, both indexes, meta, and per-inbox, so the first crawler
    hit per hour gets a cache-hit. The `sitemap:index` target fills one
    row holding both indexes (#964)."""
    from sqlalchemy import delete

    from mimir import cache
    from mimir.config import settings
    from mimir.extensions import SessionLocal
    from mimir.models import CacheEntry

    monkeypatch.setattr(settings, "site_base_url", "https://example.test")
    # Clean slate so we can assert the entries exist post-run.
    with SessionLocal() as s:
        s.execute(delete(CacheEntry))
        s.commit()

    # `--workers 1` for serial RPC dispatch. The write-visibility
    # race (warm handlers submit cache writes fire-and-forget; CLI
    # exit doesn't imply commit, see #465) is closed by
    # `_drain_writer()` below, not by the worker count.
    result = CliRunner().invoke(warm_cache_command, ["--workers", "1"])
    assert result.exit_code == 0
    _drain_writer()

    # Cache rows actually landed and decode to well-formed XML with
    # the right schema-namespaced root element. A "<?xml" prefix
    # check alone would pass on a malformed document.
    import xml.etree.ElementTree as ET

    ns = "http://www.sitemaps.org/schemas/sitemap/0.9"
    cap = settings.thread_view_render_cap
    from mimir.directories import directory_sitemap_entries
    from mimir.mailmap import rules_version
    from mimir.release_history import recorded_history, release_catalog
    from mimir.seo.sitemaps import meta_sitemap_key

    with SessionLocal() as session:
        meta_key = meta_sitemap_key(
            [r.tag for r, _f, _l in recorded_history(release_catalog()).listed],
            directory_sitemap_entries(session),
            rules_version(session),
        )
    index = cache.get(f"sitemap:index:{cap}")
    assert index is not None, "missing cache row for the index"
    expected_root = {
        "sitemap index": (index, f"{{{ns}}}sitemapindex"),
        "sitemap:meta": (cache.get(meta_key), f"{{{ns}}}urlset"),
        **{
            key: (cache.get(key), f"{{{ns}}}urlset")
            for key in ("sitemap:inboxhubs3:alpha", "sitemap:inboxhubs3:beta")
        },
    }
    assert "messages-sitemap" not in index.body
    for key, (payload, expected_tag) in expected_root.items():
        assert payload is not None, f"missing cache row for {key}"
        # The cache now stores SitemapPayload (body + last_modified);
        # the body field carries the XML the route serves.
        assert "example.test" in payload.body, (
            f"cache row for {key} doesn't carry the SITE_BASE_URL prefix; "
            f"warm-cache may have run with the wrong base"
        )
        root = ET.fromstring(payload.body)
        assert root.tag == expected_tag, (
            f"cache row for {key} has wrong root element: {root.tag!r} "
            f"(expected {expected_tag!r})"
        )


def test_warm_cache_sitemap_helpers_force_recompute(seeded_db):
    """Passing force=True to the sitemap helpers must overwrite the
    cached value, even when a live (unexpired) row exists. Without
    this, warm-cache after a fresh ingest wouldn't see the new
    article URLs until the 1h TTL elapsed."""
    from sqlalchemy import select

    from mimir import cache
    from mimir.extensions import SessionLocal
    from mimir.seo import inbox_sitemap_xml

    key = "sitemap:inboxhubs3:alpha"
    cache.set(key, "STALE", ttl=3600)
    assert cache.get(key) == "STALE"
    with SessionLocal() as s:
        alpha = s.execute(select(Inbox).where(Inbox.name == "alpha")).scalar_one()
        payload = inbox_sitemap_xml(s, alpha, "https://example.test", force=True)
    assert "<?xml" in payload.body
    # The cache now stores the full SitemapPayload (body + last_modified);
    # `force=True` recomputed it, so the cached value equals the returned
    # payload exactly.
    assert cache.get(key) == payload


def test_analyze_command_runs(seeded_db):
    """`ANALYZE` is a no-op-shaped command on tiny DBs, but the CLI's
    contract is: runs, returns 0, prints the timing line."""
    result = CliRunner().invoke(analyze_command, [])
    assert result.exit_code == 0, result.output
    assert "ANALYZE complete" in result.output


def test_vacuum_command_runs_and_reports_sizes(seeded_db):
    """`vacuum` rebuilds the DB and checkpoints the WAL. On a tiny
    test DB the reclamation is negligible, but the before/after/
    reclaimed lines must all emit and the DB must still be openable
    afterwards."""
    from sqlalchemy import select

    from mimir.extensions import SessionLocal

    result = CliRunner().invoke(vacuum_command, [])
    assert result.exit_code == 0, result.output
    assert "before:" in result.output
    assert "after:" in result.output
    assert "reclaimed" in result.output

    # The DB is still usable after the engine.dispose() inside vacuum.
    with SessionLocal() as s:
        names = s.execute(select(Inbox.name)).scalars().all()
    assert "alpha" in names


# `admin failures list` / `replay` -- CLI wrappers around the service
# layer (which has its own coverage in test_ingest.py).


# Fast/slow tier split (Task 3 of 2026-06-01-warm-cache-fast-slow-
# tier-split). The combined `_build_inbox_targets` /
# `_build_global_targets` are partitioned into fast + slow halves
# so the scheduler can fire fast targets every minute and slow
# targets every hour; the combined builders survive as wrappers
# so `mimir warm-cache --tier all` (operator one-off) and any
# not-yet-migrated callers see today's full target list.


def test_build_fast_inbox_targets_excludes_the_sitemap(seeded_db):
    """Sitemaps are slow-tier now, and the fast tier must not pull one
    back in.

    The fast tier is the per-minute tick, budgeted at sub-100 ms per
    target. A sitemap cannot be fresher than its `<lastmod>`, which is
    a date, and edges cache it for 300 s, so a minute cadence bought
    nothing; it only decided which tick paid the rebuild. Since
    `sitemap:index` grew to ~36 s across 203 inboxes, that mattered.
    """
    from mimir.cli.cache import _build_fast_inbox_targets, _build_slow_inbox_targets
    from mimir.extensions import SessionLocal

    with SessionLocal() as s:
        alpha = s.execute(select(Inbox).where(Inbox.name == "alpha")).scalar_one()
    fast = [label for label, _fn in _build_fast_inbox_targets(alpha)]
    assert not any("sitemap" in label for label in fast), fast

    import datetime

    today = datetime.date(2024, 3, 1)
    slow = [
        label
        for label, _fn in _build_slow_inbox_targets(
            alpha, today, today, sitemap_base="https://example.test"
        )
    ]
    assert "sitemap:inbox:alpha" in slow, slow


def test_slow_inbox_targets_omit_the_sitemap_without_a_base(seeded_db):
    """The empty-base gate follows the target to the slow tier.

    The body is keyed implicitly on the base URL, so warming with an
    empty base would poison the cache against what the live route
    emits.
    """
    import datetime

    from mimir.cli.cache import _build_slow_inbox_targets
    from mimir.extensions import SessionLocal

    today = datetime.date(2024, 3, 1)
    with SessionLocal() as s:
        alpha = s.execute(select(Inbox).where(Inbox.name == "alpha")).scalar_one()
    labels = [
        label
        for label, _fn in _build_slow_inbox_targets(
            alpha, today, today, sitemap_base=""
        )
    ]
    assert not any("sitemap" in label for label in labels), labels


def test_build_slow_inbox_targets_includes_expected_labels(seeded_db):
    """Slow tier per-inbox after Option A (2026-06-01): per-tracker +
    daily_volume + threads_for_day + active_threads +
    most_active_subsystems_in_inbox + this_day_in_history. The
    `"subsystem dashboards"` target moved out into separate
    warm_subsystem RPCs dispatched by the slow-tier CLI fan-out, so
    it's NOT present here (see
    `test_build_slow_inbox_targets_excludes_subsystem_dashboards`
    for the dedicated guard)."""
    import datetime

    from mimir.cli.cache import _build_slow_inbox_targets
    from mimir.extensions import SessionLocal

    today = datetime.date(2024, 3, 1)
    yesterday = today - datetime.timedelta(days=1)
    with SessionLocal() as s:
        alpha = s.execute(select(Inbox).where(Inbox.name == "alpha")).scalar_one()
    targets = _build_slow_inbox_targets(alpha, today, yesterday)
    labels = [label for label, _fn in targets]
    assert any("daily_volume" in label for label in labels)
    assert any("threads_for_day (today)" in label for label in labels)
    assert any("threads_for_day (yesterday)" in label for label in labels)
    assert any("active_threads" in label for label in labels)
    assert any("most_active_subsystems_in_inbox" in label for label in labels)
    assert any("this_day_in_history" in label for label in labels)


def test_build_inbox_targets_concatenates_fast_then_slow(seeded_db):
    """Legacy combined builder = fast + slow union by label
    (set-equality). The fast and slow halves partition cleanly
    (no overlap, no drops); total count == fast + slow."""
    import datetime

    from mimir.cli.cache import (
        _build_fast_inbox_targets,
        _build_inbox_targets,
        _build_slow_inbox_targets,
    )
    from mimir.extensions import SessionLocal

    today = datetime.date(2024, 3, 1)
    yesterday = today - datetime.timedelta(days=1)
    with SessionLocal() as s:
        alpha = s.execute(select(Inbox).where(Inbox.name == "alpha")).scalar_one()
    full = _build_inbox_targets(
        alpha, today, yesterday, sitemap_base="https://example.test"
    )
    fast = _build_fast_inbox_targets(alpha)
    slow = _build_slow_inbox_targets(
        alpha, today, yesterday, sitemap_base="https://example.test"
    )
    full_labels = {label for label, _ in full}
    union_labels = {label for label, _ in fast} | {label for label, _ in slow}
    assert full_labels == union_labels
    # No duplicates (fast and slow partition cleanly).
    assert len(full) == len(fast) + len(slow)


def test_sitemap_index_is_fast_tier_other_sitemap_globals_slow(seeded_db):
    """`sitemap:index` takes ~41 s cold (measured in production
    2026-10-07, 3542 entries). On the hourly slow tier it is warmed
    last and can expire before the refresh window reaches it, so a
    crawler pays the rebuild on a web worker (#589). The per-minute
    fast tier refreshes it inside the window and warms it within a
    minute of boot. The other sitemap globals stay slow."""
    from mimir.cli.cache import _build_fast_global_targets, _build_slow_global_targets

    base = "https://example.test"
    fast = [label for label, _fn in _build_fast_global_targets(base)]
    assert fast == [
        "recent_message_total (30d)",
        "merge_window",
        "linus_pulls",
        "front_releases",
        "sitemap:index",
    ], fast
    # The total and the merge-window rows need no SITE_BASE_URL.
    assert [label for label, _ in _build_fast_global_targets("")] == [
        "recent_message_total (30d)",
        "merge_window",
        "linus_pulls",
        "front_releases",
    ]

    slow = [label for label, _fn in _build_slow_global_targets(sitemap_base=base)]
    assert "sitemap:index" not in slow, slow
    for key in ("sitemap:meta", "maintainer_recent (30d)"):
        assert key in slow, (key, slow)
    assert any("most_active_subsystems" in label for label in slow), slow


def test_slow_global_targets_omit_sitemaps_without_a_base(seeded_db):
    """Same gate, global tier: no SITE_BASE_URL means no sitemap
    targets, but the non-sitemap global target still runs."""
    from mimir.cli.cache import _build_slow_global_targets

    labels = [label for label, _fn in _build_slow_global_targets(sitemap_base="")]
    assert not any("sitemap" in label for label in labels), labels
    assert any("most_active_subsystems" in label for label in labels), labels


def test_build_slow_global_targets_includes_aggregator(seeded_db):
    """Global slow tier: just most_active_subsystems_global (7d)."""
    from mimir.cli.cache import _build_slow_global_targets

    targets = _build_slow_global_targets()
    labels = [label for label, _fn in targets]
    assert any("most_active_subsystems_global" in label for label in labels)
    assert not any("sitemap" in label for label in labels)


# `--tier {fast,slow,all}` CLI dispatch (Task 4 of 2026-06-01-warm-
# cache-fast-slow-tier-split). The flag drives `targets=` filtering on
# the warm_inbox / warm_global broker RPCs: targets=None means "broker
# picks the full set" (today's shape, back-compat); an explicit list
# narrows the dispatch to just the named labels.
#
# These tests intercept the broker client by monkeypatching
# `mimir.broker.client.get_broker_client` (the in-function import in
# `warm_cache_command` reads through the module attribute, so the
# patch lands). The FakeClient stubs `warm_inbox` / `warm_global` to
# record the targets passed by the CLI. A purge RPC is unexpected:
# expired-row cleanup belongs to the broker independently of warming.


class _FakeBrokerClient:
    """Routes `call(req)` to the method named after `req.op`, passing
    the request's fields, so each test stubs only the ops it watches."""

    def call(self, req, timeout=None):
        return getattr(self, req.op)(**req.model_dump(exclude={"rpc_id", "op"}))


def test_warm_cache_command_tier_fast_dispatches_fast_targets_only(
    seeded_db, monkeypatch
):
    """`warm-cache --tier fast` ends up dispatching each warm_inbox
    RPC with only fast-tier target labels (sitemap + archive_stats
    + latest_pull_requests + latest_stable_releases + feed_articles).
    Slow-tier labels (subsystem dashboards, threads_for_day, etc.)
    don't appear."""
    from mimir.broker import client as _client_module
    from mimir.cli.cache import warm_cache_command
    from mimir.config import settings

    captured: list[tuple[str, list[str] | None, int]] = []
    global_captured: list[tuple[list[str] | None, int]] = []
    subsystem_captured: list[tuple[str, int, int]] = []

    class FakeClient(_FakeBrokerClient):
        def warm_inbox(self, inbox_name, *, targets=None, priority=1, **kwargs):
            captured.append((inbox_name, targets, priority))
            return {"warmed": targets or [], "errors": [], "elapsed_ms": 0}

        def warm_subsystem(self, inbox_name, subsystem_id, *, priority=1, **kwargs):
            subsystem_captured.append((inbox_name, subsystem_id, priority))
            return {"warmed": [], "errors": [], "elapsed_ms": 0}

        def warm_global(self, *, targets=None, priority=1, **kwargs):
            global_captured.append((targets, priority))
            return {"warmed": targets or [], "errors": [], "elapsed_ms": 0}

    monkeypatch.setattr(_client_module, "get_broker_client", lambda: FakeClient())
    monkeypatch.setattr(settings, "site_base_url", "https://example.test")

    result = CliRunner().invoke(warm_cache_command, ["--tier", "fast"])
    assert result.exit_code == 0, result.output
    assert captured, "no warm_inbox dispatches captured"
    for inbox_name, targets, priority in captured:
        assert targets is not None, (
            f"tier=fast must pass explicit targets, got None for {inbox_name}"
        )
        # Task 5: tier=fast dispatches MUST carry priority=0 so
        # they jump ahead of queued slow-tier items on the broker's
        # warm PriorityQueue.
        assert priority == 0, (
            f"tier=fast must pass priority=0; got {priority} for {inbox_name}"
        )
        # Each fast-tier label must be one of the documented fast set.
        for label in targets:
            assert any(
                fragment in label
                for fragment in (
                    "archive_stats",
                    "latest_pull_requests",
                    "latest_stable_releases",
                    "feed_articles",
                )
            ), f"non-fast label leaked into tier=fast dispatch: {label!r}"
        # No slow-tier label appears.
        assert not any(
            fragment in label
            for fragment in (
                "subsystem dashboards",
                "threads_for_day",
                "daily_volume",
                "active_threads",
                "this_day_in_history",
                "most_active_subsystems_in_inbox",
                "tracker:",
            )
            for label in targets
        )
    # Global fast tier: the front page's 30-day total and sitemap:index, at
    # priority=0 (same tier-mapping as the per-inbox fan-out).
    assert global_captured, "no warm_global dispatch captured"
    for targets, priority in global_captured:
        assert priority == 0, (
            f"tier=fast warm_global must pass priority=0; got {priority}"
        )
    assert [targets for targets, _ in global_captured] == [
        [
            "recent_message_total (30d)",
            "merge_window",
            "linus_pulls",
            "front_releases",
            "sitemap:index",
        ]
    ]
    # Option A (2026-06-01): per-(inbox, subsystem) warm_subsystem RPCs
    # are slow-tier-only; fast tier must NOT dispatch them.
    assert subsystem_captured == [], (
        f"fast tier dispatched warm_subsystem RPCs unexpectedly: {subsystem_captured}"
    )


def test_warm_cache_command_tier_slow_dispatches_slow_targets_only(
    seeded_db, monkeypatch
):
    """Mirror: `warm-cache --tier slow` dispatches only slow-tier
    target labels."""
    from mimir.broker import client as _client_module
    from mimir.cli.cache import warm_cache_command
    from mimir.config import settings

    captured: list[tuple[str, list[str] | None, int]] = []
    global_captured: list[tuple[list[str] | None, int]] = []
    subsystem_captured: list[tuple[str, int, int]] = []

    class FakeClient(_FakeBrokerClient):
        def warm_inbox(self, inbox_name, *, targets=None, priority=1, **kwargs):
            captured.append((inbox_name, targets, priority))
            return {"warmed": targets or [], "errors": [], "elapsed_ms": 0}

        def warm_subsystem(self, inbox_name, subsystem_id, *, priority=1, **kwargs):
            subsystem_captured.append((inbox_name, subsystem_id, priority))
            return {"warmed": [], "errors": [], "elapsed_ms": 0}

        def warm_global(self, *, targets=None, priority=1, **kwargs):
            global_captured.append((targets, priority))
            return {"warmed": targets or [], "errors": [], "elapsed_ms": 0}

    monkeypatch.setattr(_client_module, "get_broker_client", lambda: FakeClient())
    monkeypatch.setattr(settings, "site_base_url", "https://example.test")

    result = CliRunner().invoke(warm_cache_command, ["--tier", "slow"])
    assert result.exit_code == 0, result.output
    assert captured
    for inbox_name, targets, priority in captured:
        assert targets is not None
        # Task 5: tier=slow dispatches MUST carry priority=1 so
        # they take the slow lane on the broker's warm PriorityQueue.
        assert priority == 1, (
            f"tier=slow must pass priority=1; got {priority} for {inbox_name}"
        )
        # No fast-tier label appears.
        assert not any(
            fragment in label
            for fragment in (
                "archive_stats",
                "latest_pull_requests",
                "latest_stable_releases",
                "feed_articles",
            )
            for label in targets
        ), f"fast label leaked into tier=slow dispatch for {inbox_name}: {targets}"
    # Global slow tier also dispatches with priority=1.
    assert global_captured, "no warm_global dispatch captured"
    for _targets, priority in global_captured:
        assert priority == 1, (
            f"tier=slow warm_global must pass priority=1; got {priority}"
        )
    # Option A (2026-06-01): any per-(inbox, subsystem) RPCs that did
    # dispatch must carry priority=1 (slow lane). On the tiny seeded
    # corpus most_active_subsystems_in_inbox may return zero rows for
    # `alpha`, so we don't require non-zero count; we just pin priority
    # for whatever did fire.
    for _name, _sub_id, priority in subsystem_captured:
        assert priority == 1, (
            f"tier=slow warm_subsystem must pass priority=1; got {priority}"
        )


def test_warm_cache_command_default_tier_all_passes_no_targets(seeded_db, monkeypatch):
    """Default (no --tier) preserves today's behaviour: targets=None
    on every dispatch, so the broker handler uses its full target
    list. Task 5 maps tier=all to priority=1 so the operator
    ad-hoc invocation matches today's slow-lane FIFO behaviour
    rather than racing ahead of any other slow item already
    queued."""
    from mimir.broker import client as _client_module
    from mimir.cli.cache import warm_cache_command
    from mimir.config import settings

    captured: list[tuple[str, list[str] | None, int]] = []
    global_captured: list[tuple[list[str] | None, int]] = []
    subsystem_captured: list[tuple[str, int, int]] = []

    class FakeClient(_FakeBrokerClient):
        def warm_inbox(self, inbox_name, *, targets=None, priority=1, **kwargs):
            captured.append((inbox_name, targets, priority))
            return {"warmed": [], "errors": [], "elapsed_ms": 0}

        def warm_subsystem(self, inbox_name, subsystem_id, *, priority=1, **kwargs):
            subsystem_captured.append((inbox_name, subsystem_id, priority))
            return {"warmed": [], "errors": [], "elapsed_ms": 0}

        def warm_global(self, *, targets=None, priority=1, **kwargs):
            global_captured.append((targets, priority))
            return {"warmed": [], "errors": [], "elapsed_ms": 0}

    monkeypatch.setattr(_client_module, "get_broker_client", lambda: FakeClient())
    monkeypatch.setattr(settings, "site_base_url", "https://example.test")

    result = CliRunner().invoke(warm_cache_command, [])
    assert result.exit_code == 0, result.output
    assert captured, "no warm_inbox dispatches captured"
    for inbox_name, targets, priority in captured:
        assert targets is None, (
            f"tier=all should pass targets=None for {inbox_name}; got {targets}"
        )
        assert priority == 1, (
            f"tier=all should pass priority=1 for {inbox_name}; got {priority}"
        )
    for targets, priority in global_captured:
        assert targets is None
        assert priority == 1
    # Option A follow-up (2026-06-01): tier=all DOES dispatch
    # per-(inbox, subsystem) warm_subsystem RPCs, same as tier=slow,
    # so ad-hoc operator runs (`mimir warm-cache` with no flag) keep
    # warming subsystem dashboards. The architectural-parallelism win
    # applies equally; there's no reason to deny ad-hoc invocations
    # the same fan-out. Priority stays at 1 (slow-lane), matching the
    # tier=all queue ordering convention.
    for inbox_name, subsystem_id, priority in subsystem_captured:
        assert priority == 1, (
            f"tier=all should dispatch warm_subsystem at priority=1 for "
            f"{inbox_name}/{subsystem_id}; got {priority}"
        )


# Option A (2026-06-01) follow-up tests: per-(inbox, subsystem) warm
# fan-out at the slow-tier CLI dispatch site. The slow tier no longer
# warms subsystem dashboards inside one warm_inbox worker thread;
# instead the CLI fans out separate warm_subsystem RPCs that the
# broker's N warm workers parallelise across. These tests pin the
# dispatch shape (mix of warm_inbox + warm_subsystem + one warm_global
# on slow; warm_inbox + warm_global with NO warm_subsystem on fast)
# and the structural shape of `_build_slow_inbox_targets` post-split
# (no longer carries a `"subsystem dashboards (top 20)"` entry).


def test_warm_cache_command_tier_slow_dispatches_per_subsystem_rpcs(
    seeded_db, monkeypatch
):
    """`warm-cache --tier slow` dispatches not just per-inbox warm_inbox
    RPCs but ALSO per-(inbox, subsystem) warm_subsystem RPCs for the
    top-N most-active subsystems in each inbox. Exactly one warm_global
    fires per cycle. All slow-tier dispatches carry priority=1."""
    from mimir.broker import client as _client_module
    from mimir.cli.cache import warm_cache_command
    from mimir.config import settings

    captured: list[tuple[str, object, object, int]] = []

    class FakeClient(_FakeBrokerClient):
        def warm_inbox(self, inbox_name, *, targets=None, priority=1, **kwargs):
            captured.append(("warm_inbox", inbox_name, targets, priority))
            return {"warmed": targets or [], "errors": [], "elapsed_ms": 0}

        def warm_subsystem(self, inbox_name, subsystem_id, *, priority=1, **kwargs):
            captured.append(("warm_subsystem", inbox_name, subsystem_id, priority))
            return {"warmed": [], "errors": [], "elapsed_ms": 0}

        def warm_global(self, *, targets=None, priority=1, **kwargs):
            captured.append(("warm_global", targets, None, priority))
            return {"warmed": [], "errors": [], "elapsed_ms": 0}

    monkeypatch.setattr(_client_module, "get_broker_client", lambda: FakeClient())
    monkeypatch.setattr(settings, "site_base_url", "https://example.test")

    result = CliRunner().invoke(warm_cache_command, ["--tier", "slow"])
    assert result.exit_code == 0, result.output

    inbox_calls = [c for c in captured if c[0] == "warm_inbox"]
    subsystem_calls = [c for c in captured if c[0] == "warm_subsystem"]
    global_calls = [c for c in captured if c[0] == "warm_global"]

    assert len(inbox_calls) > 0, "expected per-inbox warm_inbox RPCs"
    # subsystem_calls may be 0 in the test seed if `alpha` has no
    # most-active subsystem rows; accept >= 0 and assert the dispatch
    # shape stayed intact (priority lane + the kind set).
    assert len(global_calls) == 1, "exactly one warm_global per cycle"
    # All slow-tier dispatches use priority=1 (the priority is the
    # last element of every captured tuple).
    for call in inbox_calls + subsystem_calls + global_calls:
        assert call[-1] == 1


def test_warm_cache_command_tier_fast_does_not_dispatch_subsystem_rpcs(
    seeded_db, monkeypatch
):
    """Per-(inbox, subsystem) RPCs are slow-tier-only; --tier fast must
    NOT dispatch any warm_subsystem RPCs. Pinning so a refactor of the
    dispatch loop doesn't accidentally widen the fan-out to the fast
    cadence (which would re-introduce the warm_inbox-inside-warm-cycle
    serialisation the split was meant to eliminate)."""
    from mimir.broker import client as _client_module
    from mimir.cli.cache import warm_cache_command
    from mimir.config import settings

    captured: list[tuple[str, object]] = []

    class FakeClient(_FakeBrokerClient):
        def warm_inbox(self, inbox_name, *, targets=None, priority=1, **kwargs):
            captured.append(("warm_inbox", inbox_name))
            return {"warmed": targets or [], "errors": [], "elapsed_ms": 0}

        def warm_subsystem(self, inbox_name, subsystem_id, *, priority=1, **kwargs):
            captured.append(("warm_subsystem", inbox_name, subsystem_id))
            return {"warmed": [], "errors": [], "elapsed_ms": 0}

        def warm_global(self, *, targets=None, priority=1, **kwargs):
            captured.append(("warm_global",))
            return {"warmed": [], "errors": [], "elapsed_ms": 0}

    monkeypatch.setattr(_client_module, "get_broker_client", lambda: FakeClient())
    monkeypatch.setattr(settings, "site_base_url", "https://example.test")

    result = CliRunner().invoke(warm_cache_command, ["--tier", "fast"])
    assert result.exit_code == 0, result.output

    assert not any(c[0] == "warm_subsystem" for c in captured), (
        f"--tier fast dispatched warm_subsystem unexpectedly: {captured}"
    )


def test_build_slow_inbox_targets_excludes_subsystem_dashboards(seeded_db):
    """Post-Option-A: `_build_slow_inbox_targets` no longer includes
    the `"subsystem dashboards (top 20)"` label, because that work
    is dispatched as separate warm_subsystem RPCs at the CLI fan-
    out. Pinning the structural change so a future refactor that
    re-adds the in-handler target doesn't silently double the work."""
    import datetime

    from sqlalchemy import select as _select

    from mimir.cli.cache import _build_slow_inbox_targets
    from mimir.extensions import SessionLocal
    from mimir.models import Inbox

    today = datetime.date(2024, 3, 1)
    yesterday = today - datetime.timedelta(days=1)
    with SessionLocal() as s:
        alpha = s.execute(_select(Inbox).where(Inbox.name == "alpha")).scalar_one()
    targets = _build_slow_inbox_targets(alpha, today, yesterday)
    labels = [label for label, _fn in targets]
    assert not any("subsystem dashboards" in label for label in labels), (
        f"subsystem-dashboards label still present in slow inbox targets: {labels}"
    )


def _add_late_inboxes(seeded_db):
    """Two inboxes that sort after the seeded `alpha` and `beta`, so a
    pinned order can only come from `pinned_inboxes`, not the name."""
    from mimir.models import Inbox

    with seeded_db() as s:
        for name in ("yy-pin", "zz-pin"):
            s.add(Inbox(name=name, mirror_path="/x", upstream_url=f"https://x/{name}"))
        s.commit()


def _warm_order(monkeypatch) -> list[str]:
    """The inbox order `warm-cache` submits warm_inbox RPCs in, with one
    CLI worker so submission order is the capture order."""
    from mimir.broker import client as _client_module
    from mimir.cli.cache import warm_cache_command

    captured: list[str] = []

    class FakeClient(_FakeBrokerClient):
        def warm_inbox(self, inbox_name, **kwargs):
            captured.append(inbox_name)
            return {"warmed": [], "errors": [], "elapsed_ms": 0}

        def warm_global(self, **kwargs):
            return {"warmed": [], "errors": [], "elapsed_ms": 0}

    monkeypatch.setattr(_client_module, "get_broker_client", lambda: FakeClient())
    result = CliRunner().invoke(
        warm_cache_command, ["--tier", "fast", "--workers", "1"]
    )
    assert result.exit_code == 0, result.output
    return captured


def test_warm_cache_submits_pinned_inboxes_first(seeded_db, monkeypatch):
    """Pinned inboxes are warmed first, in `pinned_inboxes` order (#763):
    within a tier the broker's queue keeps submission order, so on a slow
    cycle the most-read dashboards no longer wait behind every inbox that
    sorts before them."""
    from mimir.config import settings

    _add_late_inboxes(seeded_db)
    monkeypatch.setattr(settings, "pinned_inboxes", ["zz-pin", "yy-pin"])
    order = _warm_order(monkeypatch)
    assert set(order) >= {"alpha", "beta", "yy-pin", "zz-pin"}
    assert order[:2] == ["zz-pin", "yy-pin"]
    assert order[2:] == sorted(order[2:])


def test_warm_cache_order_unchanged_without_pins(seeded_db, monkeypatch):
    from mimir.config import settings

    _add_late_inboxes(seeded_db)
    monkeypatch.setattr(settings, "pinned_inboxes", [])
    order = _warm_order(monkeypatch)
    assert len(order) >= 4
    assert order == sorted(order)


def test_warm_cache_and_front_page_share_one_order(seeded_db, monkeypatch, client):
    """`pinned` means the same thing on `/inboxes/` and in warm-cache:
    both come from `mimir.inboxes.pinned_first`."""
    import re

    from mimir.config import settings

    _add_late_inboxes(seeded_db)
    monkeypatch.setattr(settings, "pinned_inboxes", ["zz-pin", "yy-pin"])
    page = client.get("/inboxes/").get_data(as_text=True)
    names = re.findall(r'<a class="inbox-link" href="/([^/"]+)/"', page)
    assert names[:2] == ["zz-pin", "yy-pin"]
    assert names == _warm_order(monkeypatch)


def test_maintainer_counts_warm_only_on_slow_and_all_global_targets(session):
    from mimir import cache
    from mimir.cli.cache import (
        _build_fast_global_targets,
        _build_global_targets,
        _build_slow_global_targets,
    )
    from mimir.maintainer_directory import cached_maintainer_review_counts
    from mimir.models import Subsystem, SubsystemMaintainer

    sub = Subsystem(name="OWNER", status="Maintained")
    sub.maintainers.append(
        SubsystemMaintainer(role="M", name="Owner", address="owner@kernel.org")
    )
    session.add(sub)
    session.commit()
    for base in ("", "https://example.test"):
        assert "maintainer_review_counts" not in dict(_build_fast_global_targets(base))
        slow = dict(_build_slow_global_targets(base))
        combined = [label for label, _ in _build_global_targets(base)]
        assert combined.count("maintainer_review_counts") == 1
        # Exercise the actual target and the ordinary cache writer path.
        with cache.warm_window(7200):
            slow["maintainer_review_counts"](session)
        assert cached_maintainer_review_counts(session, "owner@kernel.org") == {}


def test_recent_message_total_warms_on_the_fast_tier_only(session):
    """The front page reads the 30-day total from the cache and never
    computes it (#994): the per-minute fast tier fills it, and the slow tier
    must not repeat it."""
    from mimir import cache
    from mimir.cli.cache import (
        _build_fast_global_targets,
        _build_global_targets,
        _build_slow_global_targets,
    )
    from mimir.dashboard import cached_recent_message_total

    label = "recent_message_total (30d)"
    assert cached_recent_message_total() is None  # cold, and distinct from 0
    for base in ("", "https://example.test"):
        assert label not in dict(_build_slow_global_targets(base))
        assert [lbl for lbl, _ in _build_global_targets(base)].count(label) == 1
    # Run the real target through the ordinary cache writer.
    with cache.warm_window(7200):
        dict(_build_fast_global_targets(""))[label](session)
    assert cached_recent_message_total() == 0  # the seed is dated 2024


def test_the_slow_tier_fills_release_subsystems_last(monkeypatch):
    """The fill reads the ID lists the per-release targets write, so it
    follows them, and it is the last slow target: sitemaps and aggregators
    never wait behind it, and an overrun costs only the fill."""
    from mimir import release_history as history
    from mimir.cli.cache import _build_slow_global_targets

    releases = [
        history.Release(f"v9.{n}", None, "0" * 40, None, None, (), f"k{n}")
        for n in (2, 1)
    ]
    monkeypatch.setattr(history, "release_catalog", lambda: releases)
    names = [name for name, _ in _build_slow_global_targets("http://x")]
    assert names[:2] == ["release_history:v9.2", "release_history:v9.1"]
    assert names[-2] == "release_history:subsystems"
    assert len(names) > 3


def test_slow_inbox_targets_warm_the_open_years_archive(seeded_db, monkeypatch):
    """The open year's highlights expire hourly and cost seconds on a big
    list, so the slow tier fills them; a request after the warm must read
    the row rather than compute it."""
    import datetime

    from mimir import archive_year
    from mimir.cli.cache import _build_slow_inbox_targets
    from mimir.extensions import SessionLocal

    today = datetime.date(2024, 3, 1)
    with SessionLocal() as s:
        alpha = s.execute(select(Inbox).where(Inbox.name == "alpha")).scalar_one()
        targets = dict(
            _build_slow_inbox_targets(alpha, today, today - datetime.timedelta(days=1))
        )
        targets["alpha year archive (current year)"](s)

        def cold(*_args):
            raise AssertionError("year highlights recomputed after the warm")

        monkeypatch.setattr(archive_year, "_busiest_threads", cold)
        monkeypatch.setattr(archive_year, "_busiest_subsystems", cold)
        archive_year.year_highlights(s, alpha, today.year, today=today)
