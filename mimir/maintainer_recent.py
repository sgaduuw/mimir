"""Thirty days of each current maintainer's own postings and review trailers.

Backs the profile page's recent-activity sections, its `dateModified`, and the
per-URL `<lastmod>` in `/sitemap-maintainers.xml`. One hourly slow-tier pass
reads the window twice through `ix_articles_date` (authors, then trailers),
the same shape as `maintainer_activity` over seven days, and writes one cache
row per addressable current `M:` address. Requests only read those rows.

Measured on production 2026-11-30 (sqlite3, read-only): the 30-day window held
216,643 articles (author query 0.07 s) and 61,860 review trailers (trailer
query 0.46 s), across 2,071 distinct `M:` addresses. Python-side `parseaddr`
over the authors is the larger cost: about 1.7 s for 216k calls on a laptop,
not measured on the host. The window only grows with list traffic.
"""

import hashlib
import heapq
import json
from collections import Counter, defaultdict
from datetime import UTC, datetime, timedelta
from email.utils import parseaddr
from itertools import batched

from sqlalchemy import DateTime, bindparam, func, select, text
from sqlalchemy.orm import Session

from mimir import cache, mailmap
from mimir.config import settings
from mimir.dashboard import ArticleSummary
from mimir.datetime_utils import aware_utc, coerce_dt
from mimir.maintainer_activity import fold_to_maintainer
from mimir.maintainer_directory import (
    all_maintainers,
    is_addressable_maintainer_address,
)
from mimir.models import Article, Mailmap, Subsystem, SubsystemMaintainer
from mimir.subsystems_dashboard.activity import _most_active_subsystems_global_full
from mimir.trailers import REVIEW_TRAILER_ROLES

RECENT_WINDOW_DAYS = 30
# Per list (postings, reviews). Enough to change with every few messages for
# an active maintainer without turning the profile into a listing page.
RECENT_ITEM_LIMIT = 15
# Two slow warms: one missed hourly run leaves the sections in place.
RECENT_CACHE_TTL_SEC = 2 * 3600
_ID_BATCH = 500


class _RulesChanged(Exception):
    """Abort publication when identity inputs changed during computation."""


def _now() -> datetime:
    return datetime.now(UTC)


def _link_policy() -> str:
    """The knobs the stored thread URLs depend on: the render cap picks the
    page a message is on, the demoted inboxes pick its canonical inbox."""
    demoted = json.dumps(sorted(settings.canonical_demoted_inboxes))
    digest = hashlib.blake2s(demoted.encode(), digest_size=4).hexdigest()
    return f"{settings.thread_view_render_cap}:{digest}"


def recent_key(version: str, address: str) -> str:
    """One maintainer's row. Carries every input of the stored content, so a
    MAINTAINERS or mailmap reload, or a link-policy change, reads cold until
    the next warm instead of serving rows computed under other rules."""
    return (
        f"maintainer_recent:v1:{RECENT_WINDOW_DAYS}:{RECENT_ITEM_LIMIT}:"
        f"{version}:{_link_policy()}:{address.lower()}"
    )


def cached_recent(session: Session, address: str) -> dict | None:
    """Request path: None is cold, a row with empty lists is a quiet month."""
    return cache.get(recent_key(mailmap.rules_version(session), address))


def last_activity(row: dict | None) -> datetime | None:
    """Newest dated item the profile renders. The ONE date both the page's
    `dateModified` and the sitemap `<lastmod>` derive from. It dates new
    activity; it does not track an item ageing out of the window."""
    if not row:
        return None
    dates = [item["date"] for item in row["messages"] + row["reviews"]]
    return max((aware_utc(d) for d in dates), default=None)


def _keep(heaps: dict, address: str, date: datetime, article_id: int) -> None:
    """Bounded newest-N per address without retaining the whole window."""
    heap = heaps[address]
    entry = (date, article_id)
    if len(heap) < RECENT_ITEM_LIMIT:
        heapq.heappush(heap, entry)
    elif entry > heap[0]:
        heapq.heapreplace(heap, entry)


def _window_sql(sql: str, **extra):
    return text(sql).bindparams(
        bindparam("since", type_=DateTime),
        bindparam("until", type_=DateTime),
        **extra,
    )


def compute_recent(session: Session) -> dict[str, dict] | None:
    """Every addressable current maintainer's row, or None when the rules
    moved under the computation. Quiet maintainers get empty rows, so the
    page can tell a quiet month from a cold cache."""
    version = mailmap.rules_version(session)
    until = _now()
    bounds = {"since": until - timedelta(days=RECENT_WINDOW_DAYS), "until": until}
    names = {
        address
        for address, _name in all_maintainers(session)
        if is_addressable_maintainer_address(address)
    }
    aliases = dict(session.execute(select(Mailmap.old_address, Mailmap.address)).all())

    message_counts: Counter = Counter()
    message_heaps: dict = defaultdict(list)
    authors = session.execute(
        _window_sql("""
            SELECT id, author, date FROM articles INDEXED BY ix_articles_date
            WHERE date >= :since AND date < :until
        """),
        bounds,
        execution_options={"yield_per": 1000},
    )
    try:
        for article_id, author, date in authors:
            address = parseaddr(author or "")[1].strip().lower()
            local, _, domain = address.rpartition("@")
            if not local or not domain:
                continue
            address = fold_to_maintainer(address, aliases, names)
            if address in names:
                message_counts[address] += 1
                _keep(message_heaps, address, coerce_dt(date), article_id)
    finally:
        authors.close()

    review_counts: Counter = Counter()
    review_heaps: dict = defaultdict(list)
    roles_by: dict = defaultdict(set)
    trailers = session.execute(
        # CROSS JOIN keeps the date seek outer, as in maintainer_activity.
        _window_sql("""
            SELECT a.id, a.date, t.address_normalized, t.role
            FROM articles AS a INDEXED BY ix_articles_date
            CROSS JOIN article_trailers AS t ON t.article_id = a.id
            WHERE a.date >= :since AND a.date < :until
              AND t.role IN :roles
        """).bindparams(bindparam("roles", expanding=True)),
        {**bounds, "roles": REVIEW_TRAILER_ROLES},
    )
    try:
        for article_id, date, address, role in trailers:
            address = fold_to_maintainer(address.strip().lower(), aliases, names)
            if address not in names:
                continue
            # Event count, matching the directory: two roles count twice.
            review_counts[address] += 1
            key = (address, article_id)
            if key not in roles_by:
                _keep(review_heaps, address, coerce_dt(date), article_id)
            roles_by[key].add(role)
    finally:
        trailers.close()

    owned = _owned_activity(session, names)

    kept = {aid for heap in message_heaps.values() for _d, aid in heap}
    kept |= {aid for heap in review_heaps.values() for _d, aid in heap}
    summaries = _summaries(session, kept)
    destinations = _destinations(session, summaries)
    # Broker read sessions pin no snapshot; never publish a mixed generation.
    if mailmap.rules_version(session) != version:
        raise _RulesChanged

    def items(heap, address=None):
        out = []
        for date, aid in sorted(heap, reverse=True):
            if aid not in destinations or aid not in summaries:
                continue
            url, inbox_name = destinations[aid]
            summary = summaries[aid]
            item = {
                "id": aid,
                "date": aware_utc(date),
                "subject": summary.subject,
                "url": url,
                "inbox": inbox_name,
            }
            if address is not None:
                item["author"] = summary.author
                item["roles"] = sorted(roles_by[(address, aid)])
            out.append(item)
        return out

    return {
        address: {
            "message_count": message_counts[address],
            "review_count": review_counts[address],
            "messages": items(message_heaps.get(address, [])),
            "reviews": items(review_heaps.get(address, []), address),
            "subsystems": owned.get(address, {}),
        }
        for address in sorted(names)
    }


def _owned_activity(session: Session, names: set[str]) -> dict[str, dict]:
    """Seven-day activity of each maintainer's sections, copied from the
    warmed global ranking so a profile request reads one row rather than
    decoding the whole ranking. Cold ranking: no figures, never computed.
    Runs after `warm_subsystem_targets` in the slow tier; a write that has
    not landed yet leaves last hour's figures, which is the ranking's own
    freshness anyway."""
    ranking = _most_active_subsystems_global_full(session, compute_on_miss=False)
    if not ranking:
        return {}
    by_name = {row.name: row for row in ranking}
    owned: dict[str, dict] = defaultdict(dict)
    for address, name in session.execute(
        select(func.lower(SubsystemMaintainer.address), Subsystem.name)
        .join(Subsystem, Subsystem.id == SubsystemMaintainer.subsystem_id)
        .where(SubsystemMaintainer.role == "M")
    ):
        row = by_name.get(name)
        if address in names and row is not None:
            owned[address][name] = {
                "message_count": row.message_count,
                "inbox": row.inbox_name,
                "last_activity": row.last_activity,
            }
    return owned


def _summaries(session: Session, ids: set[int]) -> dict[int, ArticleSummary]:
    out = {}
    for chunk in batched(sorted(ids), _ID_BATCH):
        for row in session.execute(
            select(Article.id, Article.subject, Article.author, Article.date).where(
                Article.id.in_(chunk)
            )
        ):
            out[row.id] = ArticleSummary(
                id=row.id,
                subject=row.subject,
                author=row.author,
                date=coerce_dt(row.date),
            )
    return out


def _destinations(
    session: Session, summaries: dict[int, ArticleSummary]
) -> dict[int, tuple[str, str]]:
    """The message's canonical location, through the predicate the message
    page's own canonical uses, so the link and the canonical agree byte for
    byte. Articles in no configured inbox get none and are dropped."""
    # The web package imports SEO while registering routes.
    from mimir.web.urls import _canonical_destinations_for

    out = {}
    for chunk in batched(sorted(summaries), _ID_BATCH):
        found = _canonical_destinations_for(session, [summaries[aid] for aid in chunk])
        for aid, destination in found.items():
            out[aid] = (f"{destination.url}#m{aid}", destination.inbox_name)
    return out


def warm_maintainer_recent(session: Session, *, sitemap_base: str = "") -> None:
    """Slow global target. Writes every row, then, given a base, rebuilds the
    maintainers sitemap from the same in-memory rows: broker cache writes are
    fire-and-forget, so reading them back in this run could see last hour's."""
    version = mailmap.rules_version(session)
    try:
        rows = compute_recent(session)
    except _RulesChanged:
        return
    if rows is None:
        return
    for address, row in rows.items():
        cache.set(recent_key(version, address), row, RECENT_CACHE_TTL_SEC)
    if sitemap_base:
        # sitemaps imports this module for the shared date and key.
        from mimir.seo.sitemaps import maintainers_sitemap_xml

        maintainers_sitemap_xml(session, sitemap_base, force=True, recent=rows)
