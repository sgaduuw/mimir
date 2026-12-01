"""`warm-cache`: pre-recompute the slow dashboard queries so the web
tier serves them out of the DB-backed `cache` table.

Two phases: Phase A fans out across worker threads (per-inbox
helpers + sitemap caches + per-subsystem dashboard pre-warming);
Phase B runs serially after Phase A's barrier so the cross-inbox
aggregator (`most_active_subsystems_global`) reads the just-warmed
per-inbox cache rows instead of re-doing the underlying SQL.
"""

import os
import time
from datetime import UTC, date, datetime, timedelta

import click

from mimir.archive_year import year_highlights
from mimir.config import settings
from mimir.dashboard import (
    FEED_ENTRY_LIMIT,
    archive_stats,
    author_recent,
    daily_volume,
    latest_pull_requests,
    latest_stable_releases,
    monthly_volume,
    recent_message_total,
    this_day_in_history,
)
from mimir.directories import warm_subsystem_targets
from mimir.extensions import SessionLocal
from mimir.inboxes import list_inboxes, pinned_first
from mimir.listings import listing_for_day as threads_for_day
from mimir.listings import listing_for_month, listing_since, warm_listing
from mimir.maintainer_activity import maintainer_activity_rows
from mimir.maintainer_directory import warm_maintainer_review_counts
from mimir.maintainer_recent import warm_maintainer_recent
from mimir.models import Inbox, Subsystem
from mimir.subsystems_dashboard import (
    NEEDS_ATTENTION_LIMIT,
    REVIEWS_PER_PAGE_LIMIT,
    active_reviewers_in_subsystem,
    active_threads_in_subsystem,
    articles_reviewed_by,
    daily_volume_in_subsystem,
    most_active_subsystems_in_inbox,
    needs_attention_patches_in_subsystem,
    quiet_patches_in_subsystem,
    recent_postings_in_subsystem,
)
from mimir.subsystems_dashboard.recent import (
    RECENT_POSTINGS_LIMIT,
    RECENT_PREVIEW_LIMIT,
    warm_postings,
)
from mimir.threading import THREADS_SINCE_MAX_DAYS, active_threads
from mimir.web import (
    inbox_sitemap_xml,
    meta_sitemap_xml,
    sitemap_index_xml,
    warm_latest_archive_sitemaps,
)

# Number of top-active subsystems whose per-subsystem dashboard
# caches are pre-warmed per inbox. The full per-subsystem dashboard
# fires four cache-backed helpers; on a 1500-subsystem corpus,
# warming every subsystem × every inbox would dominate the run.
# 20 covers the surfaces a reader most plausibly lands on (the
# front-page subsystem teaser and the per-inbox dashboard's
# "most active subsystems" widget both pull from the same ranked
# list). Long-tail subsystems still hit a single cold load per
# hour; subsequent visitors get the cached payload.
WARM_TOP_SUBSYSTEMS_PER_INBOX = 20


def _build_fast_inbox_targets(inbox: Inbox) -> list[tuple[str, object]]:
    """Fast tier per-inbox warm targets: the cheap, freshness-
    sensitive helpers that the front page and crawlers read
    constantly. Sub-100 ms each; the whole list is ~300-500 ms
    per inbox. Designed to fire on the per-minute scheduler tick
    (`mimir warm-cache --tier fast`), independent of the slow
    tier's per-hour cadence.

    Includes: archive_stats, latest_pull_requests,
    latest_stable_releases, and feed_articles (FEED_ENTRY_LIMIT).

    Sitemaps are deliberately NOT here; they moved to the slow tier.
    A sitemap's finest freshness signal is `<lastmod>`, which is a
    DATE, and edges cache the response for 300 s, so warming one on a
    per-minute tick cannot make the output any fresher than warming it
    hourly. It only decided which minute paid the rebuild."""
    from mimir.seo.feed_data import feed_data

    targets: list[tuple[str, object]] = [
        (f"{inbox.name} archive_stats", lambda s, ib=inbox: archive_stats(s, ib)),
        (
            f"{inbox.name} latest_pull_requests",
            lambda s, ib=inbox: latest_pull_requests(s, ib, limit=5),
        ),
        (
            f"{inbox.name} latest_stable_releases",
            lambda s, ib=inbox: latest_stable_releases(s, ib, limit=5),
        ),
        # The rolling feed window has its own key. Dashboard listings
        # deliberately retain their all-history contract.
        (
            f"{inbox.name} feed_articles ({FEED_ENTRY_LIMIT})",
            lambda s, ib=inbox: feed_data(s, ib),
        ),
    ]
    return targets


def _build_slow_inbox_targets(
    inbox: Inbox,
    today: date,
    yesterday: date,
    sitemap_base: str = "",
) -> list[tuple[str, object]]:
    """Slow tier per-inbox warm targets: the heavy queries
    dominated by subsystem-dashboard cost (50-100 s per inbox on
    broad-F: subsystems like linux-arm-kernel). Designed to fire on
    the per-hour scheduler tick (`mimir warm-cache --tier slow`).

    Includes: active_threads, threads_for_day (today + yesterday),
    daily_volume, this_day_in_history, most_active_subsystems_in_inbox,
    and the per-tracker pairs (dashboard tile + per-author atom feed)
    from inbox.tracked_authors. NOT included: the per-subsystem
    dashboard fan-out. That work moved out into separate
    `warm_subsystem` RPCs dispatched at the slow-tier CLI fan-out
    (Option A, 2026-06-01) so the per-(inbox, subsystem) compute
    parallelises across the broker's N warm workers rather than
    serialising inside a single worker thread's `warm_inbox` body.

    `today` / `yesterday` are passed explicitly because the cache key
    for `threads_for_day` includes the date; the scheduler computes
    them once per cycle to keep both inbox-level calls aligned.
    """
    from mimir.seo.feed_data import feed_data

    targets: list[tuple[str, object]] = [
        (
            f"{inbox.name} active_threads (7d, 10)",
            lambda s, ib=inbox: active_threads(s, ib, days=7, limit=10),
        ),
        (
            f"{inbox.name} threads_for_day (today)",
            lambda s, ib=inbox: warm_listing(threads_for_day(s, ib, today)),
        ),
        (
            f"{inbox.name} threads_for_day (yesterday)",
            lambda s, ib=inbox: warm_listing(threads_for_day(s, ib, yesterday)),
        ),
        (
            f"{inbox.name} listing current month",
            lambda s, ib=inbox: warm_listing(
                listing_for_month(s, ib, today.year, today.month)
            ),
        ),
        (
            f"{inbox.name} listing since maximum",
            lambda s, ib=inbox: warm_listing(
                listing_since(s, ib, today - timedelta(days=THREADS_SINCE_MAX_DAYS))
            ),
        ),
        (
            f"{inbox.name} daily_volume (30d)",
            lambda s, ib=inbox: daily_volume(s, ib, days=30),
        ),
        (
            f"{inbox.name} this_day_in_history",
            lambda s, ib=inbox: this_day_in_history(s, ib, years_ago=5, limit=3),
        ),
        # The open year's archive page. Both rows expire hourly, and a
        # cold highlights row costs seconds on lkml (archive_year's
        # docstring), so without this the first visitor after each expiry
        # pays for it on the request, as many times as requests overlap.
        # Closed years are cached for a month and left to the request.
        (
            f"{inbox.name} year archive (current year)",
            lambda s, ib=inbox, day=today: (
                monthly_volume(s, ib, day.year),
                year_highlights(s, ib, day.year, today=day),
            ),
        ),
        # Per-inbox subsystem discoverability widget. One
        # warm target per inbox: the cache key is limit-less
        # since v1.19.3, so every caller (front-page top-12,
        # inbox dashboard top-10, cross-inbox aggregator)
        # slices from the same complete cached payload.
        (
            f"{inbox.name} most_active_subsystems_in_inbox (7d)",
            lambda s, ib=inbox: most_active_subsystems_in_inbox(s, ib, days=7),
        ),
        # The "subsystem dashboards (top 20)" target moved out into
        # per-(inbox, subsystem) `warm_subsystem` RPCs dispatched by
        # the slow-tier CLI fan-out (Option A, 2026-06-01). Keeping
        # it here would double-do the work and re-serialise the
        # inner loop inside a single warm_inbox worker thread, which
        # was the production hotspot
        # (linux-arm-kernel ~107 s out of a ~111 s slow-tier).
    ]
    for label, substr in (inbox.tracked_authors or {}).items():
        # Dashboard tracker tile (limit=5) AND per-author atom
        # feed (limit=FEED_ENTRY_LIMIT) hit different cache
        # keys; warm both so the first feed poll per hour
        # gets a cache-hit just like the dashboard.
        targets.append(
            (
                f"{inbox.name} tracker:{label}",
                lambda s, ib=inbox, sub=substr: author_recent(s, ib, sub, 5),
            )
        )
        targets.append(
            (
                f"{inbox.name} tracker:{label} (feed)",
                lambda s, ib=inbox, sub=substr: feed_data(s, ib, author=sub),
            )
        )
    if sitemap_base:
        # Moved here from the fast tier. The body is keyed implicitly on
        # the base URL, so warming with an empty base would poison the
        # cache against what the live route emits, hence the guard.
        #
        # The same label also warms the archive files of the current and
        # the previous period, where the newest threads are listed (#964).
        # Reusing the label rather than adding one keeps a mid-deploy
        # scheduler and broker in step: the broker builds the work, the
        # scheduler only names it.
        targets.append(
            (
                f"sitemap:inbox:{inbox.name}",
                lambda s, ib=inbox, base=sitemap_base, day=today: (
                    inbox_sitemap_xml(s, ib, base),
                    warm_latest_archive_sitemaps(s, ib, base, day),
                ),
            )
        )
    return targets


def _build_inbox_targets(
    inbox: Inbox,
    today: date,
    yesterday: date,
    sitemap_base: str = "",
) -> list[tuple[str, object]]:
    """All-tier targets in fast-then-slow order."""
    return _build_fast_inbox_targets(inbox) + _build_slow_inbox_targets(
        inbox, today, yesterday, sitemap_base
    )


def _build_fast_global_targets(
    sitemap_base: str = "",
) -> list[tuple[str, object]]:
    """Fast tier global warm targets: the front page's 30-day message
    total (6 ms warm on production, 2026-11-03; #994), the two
    `/merge-window` rows the front page's figures read (#1266, #1270),
    the front page's newest-releases row (#1273), then `sitemap:index`,
    which builds `/sitemap.xml`. The total, the merge-window rows and the
    releases row need no `SITE_BASE_URL`; the sitemap does.

    The releases row is the newest five tags with their cached release dates,
    one hour TTL, refreshed inside the usual window. It is built here, not on
    the slow tier, so the strip is there within a minute of boot rather than
    after the hourly fill; a new release shows within the hour. It reads refs
    and cached facts and never walks Git; `/` reads only the row.

    The merge-window rows are keyed by state: each Linus or linux-next
    walk (about every 25 minutes) makes a new key, and so does each new
    pull-request, pr-tracker-bot or Linus mail for `linus_pulls`. The
    front page never computes (`compute_on_miss=False`), so this tick
    fills the new key. Called WITHOUT `force`, a warm row costs only the
    state lookup. A cold compute of either is unmeasured (no production
    figure is recorded); it runs once per key change, not per tick, and
    sits before the sitemap so it does not wait behind that rebuild.

    `sitemap:index` is the most expensive measured warm target (41 s cold in
    production on 2026-10-07, about 10 s after #640), so it looks out of place
    next to targets budgeted at 100 ms. It is here for freshness, not
    speed. The target calls `sitemap_index_xml` WITHOUT `force=True`,
    so a warm row costs nothing and the per-minute tick refreshes it
    according to `warm_cache_fast_refresh_window_sec` near its one-hour
    TTL. On the slow tier it ran after a 30 to 50
    minute per-inbox fan-out and could expire before the tick reached
    it, so a crawler could pay the rebuild on one of two web workers,
    against a 60 s worker timeout. The fast tier also warms it within
    a minute of boot, of a `cache.NAMESPACE_VERSION` bump and of a
    render-cap change (#589)."""
    # Function-local: both modules reach the web layer, which imports this one.
    from mimir.linus_pulls import linus_pulls
    from mimir.merge_window import merge_window
    from mimir.release_history import warm_front_releases

    targets: list[tuple[str, object]] = [
        ("recent_message_total (30d)", recent_message_total),
        ("merge_window", merge_window),
        ("linus_pulls", linus_pulls),
        ("front_releases", warm_front_releases),
    ]
    if sitemap_base:
        targets.append(
            ("sitemap:index", lambda s, b=sitemap_base: sitemap_index_xml(s, b))
        )
    return targets


def _build_slow_global_targets(
    sitemap_base: str = "",
) -> list[tuple[str, object]]:
    """Slow tier global warm targets: `sitemap:meta`,
    `most_active_subsystems_global (7d)`, per-maintainer review counts and
    the per-maintainer 30-day rows (which also write `sitemap:maintainers`).

    The aggregator reads per-inbox cache rows, so it MUST run after
    the per-inbox slow tier has populated those rows (the broker
    shape: a separate `warm_global` RPC fired after the per-inbox
    fan-out drains). The sitemaps have no such ordering requirement;
    they are here because an hourly cadence is all their date-grained
    `<lastmod>` can express. `sitemap:index` is the exception and
    lives on the fast tier; see `_build_fast_global_targets`."""
    from mimir.release_history import (
        release_catalog,
        warm_release,
        warm_release_pulls,
        warm_release_subsystems,
    )

    releases = release_catalog()

    # Release history first: the meta sitemap lists only releases whose
    # history is cached. Broker writes are fire-and-forget, so this run's
    # sitemap may still miss one; its key carries the listed tags, so the
    # next request after the write lands rebuilds it either way.
    targets: list[tuple[str, object]] = [
        (f"release_history:{release.tag}", lambda s, r=release: warm_release(s, r))
        for release in releases
    ]
    if sitemap_base:
        targets.extend(
            [
                ("sitemap:meta", lambda s, b=sitemap_base: meta_sitemap_xml(s, b)),
            ]
        )
    targets.append(
        (
            "most_active_subsystems_global (7d)",
            warm_subsystem_targets,
        )
    )
    targets.append(("most_active_maintainers (7d)", maintainer_activity_rows))
    targets.append(("maintainer_review_counts", warm_maintainer_review_counts))
    # Also rebuilds `sitemap:maintainers` when there is a base: its lastmods
    # come from these rows, and a broker write may not be readable yet.
    targets.append(
        (
            "maintainer_recent (30d)",
            lambda s, b=sitemap_base: warm_maintainer_recent(s, sitemap_base=b),
        )
    )
    # Last, so nothing else waits behind it and an overrun costs only the
    # fill. It reads the ID lists the per-release targets above write.
    targets.append(
        (
            "release_history:subsystems",
            lambda s, r=releases: warm_release_subsystems(s, r),
        )
    )
    # After it, for the same reasons: it reads the membership the
    # per-release targets write, and has its own time budget.
    targets.append(
        ("release_history:pulls", lambda s, r=releases: warm_release_pulls(s, r))
    )
    return targets


def _build_global_targets(
    sitemap_base: str = "",
) -> list[tuple[str, object]]:
    """All-tier global targets in fast-then-slow order."""
    return _build_fast_global_targets(sitemap_base) + _build_slow_global_targets(
        sitemap_base
    )


def _per_subsystem_warm_call(
    session,
    inbox: Inbox,
    sub: Subsystem,
) -> list[str]:
    """Run the four dashboard helpers + triage queues + reviewer warmups
    for one (inbox, subsystem) pair, returning the list of warmed labels
    for the broker handler's reply payload.

    The helper args mirror the `subsystem_dashboard` route call sites
    (same `RECENT_POSTINGS_LIMIT` / `REVIEWS_PER_PAGE_LIMIT`
    constants, same reviewer dedup) so the warmed cache keys match what
    the route reads. This is the broker handler's entry point for
    `warm_subsystem` (per-(inbox, subsystem) RPC dispatched at the
    slow-tier CLI fan-out); single-sourcing the per-subsystem warm
    shape here keeps the in-handler path and the CLI fan-out path
    consistent.
    """
    warmed: list[str] = []
    recent = recent_postings_in_subsystem(
        session,
        inbox,
        sub,
        limit=RECENT_POSTINGS_LIMIT,
        preview_limit=RECENT_PREVIEW_LIMIT,
    )
    warm_postings(recent)
    warmed.append(f"{inbox.name}/{sub.name} recent_postings_in_subsystem")
    active_threads_in_subsystem(session, inbox, sub, days=7, limit=10)
    warmed.append(f"{inbox.name}/{sub.name} active_threads_in_subsystem")
    daily_volume_in_subsystem(session, inbox, sub, days=30)
    warmed.append(f"{inbox.name}/{sub.name} daily_volume_in_subsystem")
    # Triage queues (#209). Same arg shape as the route call site so
    # the cache key matches; keeping them here preserves what the slow
    # tier warmed pre-Option-A.
    needs_attention_patches_in_subsystem(
        session, inbox, sub, limit=NEEDS_ATTENTION_LIMIT
    )
    warmed.append(f"{inbox.name}/{sub.name} needs_attention_patches_in_subsystem")
    quiet_patches_in_subsystem(session, inbox, sub, limit=10)
    warmed.append(f"{inbox.name}/{sub.name} quiet_patches_in_subsystem")
    reviewers = active_reviewers_in_subsystem(
        session,
        inbox,
        sub,
        days=30,
        limit=10,
    )
    warmed.append(f"{inbox.name}/{sub.name} active_reviewers_in_subsystem")
    for r in reviewers or []:
        # Arguments must match the `reviewer_view` route call site in
        # `mimir/web/routes/search.py` (limit = REVIEWS_PER_PAGE_LIMIT)
        # or the cache key diverges and the warmed row never hits.
        articles_reviewed_by(
            session,
            inbox,
            r.address_normalized,
            limit=REVIEWS_PER_PAGE_LIMIT,
        )
        warmed.append(
            f"{inbox.name}/{sub.name} articles_reviewed_by:{r.address_normalized}"
        )
    return warmed


@click.command("warm-cache")
@click.option(
    "-v",
    "--verbose",
    count=True,
    help="-v: print per-key timings in addition to the summary line.",
)
@click.option(
    "--workers",
    "workers",
    type=int,
    default=None,
    help=(
        "Number of parallel workers (default: min(cpu_count, 8)). "
        "Pass 1 to disable parallelism when debugging."
    ),
)
@click.option(
    "--tier",
    type=click.Choice(["fast", "slow", "all"]),
    default="all",
    help=(
        "Which warm tier to refresh. 'fast' covers a handful of "
        "cheap front-page helpers, suitable for a per-minute "
        "scheduler tick. 'slow' covers the sitemap surfaces, "
        "subsystem dashboards, per-tracker and the rest, suitable "
        "for a per-hour tick. 'all' (the default) preserves today's "
        "single-tier behaviour for ad-hoc operator runs."
    ),
)
def warm_cache_command(verbose: int, workers: int | None, tier: str) -> None:
    """Recompute and cache the slow dashboard queries for every inbox.

    Designed to run from cron or a systemd timer. Refreshes the
    DB-backed `cache` table so the Flask server picks up pre-computed
    results on the next request, avoiding cold-start latency.

    Default output is one summary line per run; pass `-v` for the
    per-key timings.

    Example crontab:

        */5 * * * * cd ~/Projects/python/mimir && poetry run flask --app mimir warm-cache
    """
    from concurrent.futures import ThreadPoolExecutor, as_completed

    # Pinned inboxes first: within a tier the broker's warm queue keeps
    # submission order, so the most-read dashboards are refreshed first
    # on a slow cycle (#763).
    inboxes = {ix.name: ix for ix in pinned_first(list_inboxes())}
    worker_count = workers if workers is not None else min(os.cpu_count() or 1, 8)
    total_start = time.perf_counter()

    # Per-tier target-label resolution. The flag drives `targets=`
    # filtering on each warm_inbox / warm_global RPC: fast = the
    # cheap helpers the per-minute scheduler tick refreshes; slow =
    # the heavy subsystem dashboards + tracker + per-day reads the
    # per-hour tick refreshes; all = no targets= filter, broker
    # handler runs the full target list (today's shape, back-compat
    # for operator ad-hoc invocations). Labels are extracted from
    # the (label, fn) tuples produced by the per-tier builders;
    # only the labels matter on the CLI side because the broker
    # handler re-derives the callables from the inbox name.
    sitemap_base = settings.site_base_url
    if tier == "fast":

        def per_inbox_targets(inbox):
            return [label for label, _ in _build_fast_inbox_targets(inbox)]

        global_targets: list[str] | None = [
            label for label, _ in _build_fast_global_targets(sitemap_base)
        ]
    elif tier == "slow":
        # threads_for_day's cache key includes the date; compute
        # today / yesterday once so both per-inbox labels carry
        # the same cycle's dates.
        #
        # UTC, matching the broker and the read path. Consistency
        # only: this date enumerates target LABELS (date-free strings)
        # for the RPC, and the date that reaches a cache key is computed
        # in `broker/handlers/warm.py`. Flagged by DTZ011.
        today = datetime.now(UTC).date()
        yesterday = today - timedelta(days=1)

        def per_inbox_targets(inbox):
            return [
                label
                for label, _ in _build_slow_inbox_targets(
                    inbox, today, yesterday, sitemap_base
                )
            ]

        global_targets = [
            label for label, _ in _build_slow_global_targets(sitemap_base)
        ]
    else:  # "all"

        def per_inbox_targets(inbox):
            return None  # signal "full list" to the broker handler

        global_targets = None

    # Priority maps directly off the tier: fast=0 jumps ahead of
    # queued slow items on the broker's warm PriorityQueue; slow=1
    # and all=1 preserve today's single-tier FIFO behaviour
    # (Task 5 of the fast/slow tier split, spec §2 §5).
    priority_for_tier = {"fast": 0, "slow": 1, "all": 1}[tier]

    # Slow tier ONLY: pre-compute the top-N most-active subsystems per
    # inbox so the CLI can fan out one `warm_subsystem` RPC per
    # (inbox, subsystem) pair alongside the per-inbox warm_inbox RPCs.
    # This is Option A from the 2026-06-01 design: turn the previously
    # serial per-subsystem warm loop into N parallel broker-queue jobs
    # (one `warm_subsystem` RPC each). With 8 broker warm workers,
    # linux-arm-kernel's
    # slow-tier wall time drops from ~111 s to roughly the per-inbox-
    # cheap targets time + (107 s / 8) ~= 14 s of subsystem work.
    #
    # Read-only query in the CLI's own session; bounded at
    # WARM_TOP_SUBSYSTEMS_PER_INBOX (20). The lookup runs once per
    # warm-cycle, not per RPC, so the cost is amortised.
    per_inbox_subsystem_ids: dict[str, list[int]] = {}
    if tier in ("slow", "all"):
        with SessionLocal() as s:
            for ib in inboxes.values():
                top = most_active_subsystems_in_inbox(
                    s, ib, days=7, limit=WARM_TOP_SUBSYSTEMS_PER_INBOX
                )
                per_inbox_subsystem_ids[ib.name] = [row.id for row in (top or [])]

    # Fan out warm_inbox RPCs (and warm_subsystem RPCs on the slow
    # tier) in parallel, then fire warm_global once the per-inbox fan-
    # out drains. The broker's N warm-workers chew through the jobs
    # concurrently. The CLI-side ThreadPool is just a fan-out + collect
    # pattern; no work runs in this process beyond JSON encode/decode.
    from mimir.broker.client import BrokerUnavailable, get_broker_client
    from mimir.broker.protocol import (
        WarmGlobalRequest,
        WarmInboxRequest,
        WarmSubsystemRequest,
    )

    client = get_broker_client()
    total_keys = 0
    try:
        with ThreadPoolExecutor(max_workers=worker_count) as pool:
            # Each future is tagged with (kind, label) so the result
            # accounting can attribute per-inbox vs per-subsystem
            # outcomes correctly and the verbose output can name what
            # finished.
            futures: dict = {}
            for name, inbox in inboxes.items():
                futures[
                    pool.submit(
                        client.call,
                        WarmInboxRequest(
                            inbox_name=name,
                            targets=per_inbox_targets(inbox),
                            priority=priority_for_tier,
                        ),
                    )
                ] = ("warm_inbox", name)
                if tier in ("slow", "all"):
                    for sub_id in per_inbox_subsystem_ids.get(name, []):
                        futures[
                            pool.submit(
                                client.call,
                                WarmSubsystemRequest(
                                    inbox_name=name,
                                    subsystem_id=sub_id,
                                    priority=priority_for_tier,
                                ),
                            )
                        ] = ("warm_subsystem", f"{name}:{sub_id}")
            for fut in as_completed(futures):
                kind, label = futures[fut]
                result = fut.result()
                warmed = result.get("warmed", [])
                errors = result.get("errors", [])
                elapsed_ms = result.get("elapsed_ms", 0)
                total_keys += len(warmed)
                if verbose:
                    click.echo(
                        f"{kind} {label}: {len(warmed)} keys warmed in "
                        f"{elapsed_ms} ms"
                        + (f" (errors: {len(errors)})" if errors else "")
                    )
        # Global Phase B after the per-inbox fan-out drains. Task 5
        # closed the protocol gap that previously forced a
        # conditional `warm_global(targets=...)` vs `warm_global()`
        # dispatch (WarmGlobalRequest now carries `targets`), so
        # this call is unconditional: tier=all passes targets=None
        # (broker runs the full global list), tier=fast/slow pass
        # an explicit label list.
        global_result = client.call(
            WarmGlobalRequest(targets=global_targets, priority=priority_for_tier)
        )
        total_keys += len(global_result.get("warmed", []))
        if verbose:
            click.echo(
                f"warm_global: {len(global_result.get('warmed', []))} "
                f"keys warmed in {global_result.get('elapsed_ms', 0)} ms"
            )
    except BrokerUnavailable as exc:
        raise click.ClickException(f"broker warm-cache failed: {exc}")
    total_ms = (time.perf_counter() - total_start) * 1000
    click.echo(
        f"warm-cache: {len(inboxes)} inbox{'' if len(inboxes) == 1 else 'es'}, "
        f"{total_keys} keys, {total_ms:.0f} ms total"
    )
