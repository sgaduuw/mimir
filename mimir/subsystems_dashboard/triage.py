"""Per-subsystem triage queues: "needs attention" + "quiet for 30+
days." Sibling of `reads.py`, separate file because the queries are
structurally different (NOT EXISTS predicates against article_trailers
+ mainline_commits; the same-series later-version test runs per page,
not in the SQL) and the maintainer-pickup exclusion is a triage-only
concern.

Both helpers ORDER BY `articles.date ASC` so the oldest concerning
entries surface first. A bounded raw-path probe selects path-index seeks
for sparse subsystems on known medium/large inboxes. Otherwise they retain
the date-index or inbox-membership walk selected by `_inbox_first`.
The query shape does not change candidate page sizes or post-filtering.
Both are cached for `SUBSYSTEM_DASHBOARD_CACHE_TTL_SEC` to ride out repeat
dashboard hits within a refresh window.
"""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from pydantic import BaseModel
from sqlalchemy import DateTime, bindparam, func, select, text, tuple_
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import TextClause

from mimir import cache, dashboard
from mimir.config import settings
from mimir.dashboard import (
    RECENT_INBOX_FIRST_BELOW_ARTICLES,
    _inbox_first,
)
from mimir.datetime_utils import coerce_dt
from mimir.models import (
    Article,
    ArticleTrailer,
    Inbox,
    Subsystem,
    SubsystemMaintainer,
)
from mimir.patch_series import (
    newer_revision_sql,
    representative_key,
    series_head,
    series_head_sql,
    version_number_sql,
)
from mimir.subsystems import SUBSYSTEM_DASHBOARD_CACHE_TTL_SEC
from mimir.subsystems_dashboard._path_filter import (
    _path_seek_is_bounded,
    _subsystem_path_filter_exists_sql,
    _subsystem_path_filter_sql,
)
from mimir.trailers import REVIEW_TRAILER_ROLES


class PatchAttention(BaseModel):
    """One entry in a triage queue (needs-attention or quiet)."""

    article_id: int
    message_id: str
    subject: str | None
    author: str | None
    date: datetime | None
    inbox_name: str
    # The posting's other patches (same series key and version, other
    # positions), shown as "+N more in this series". A posting is one
    # row, not one per patch, so a long series cannot fill the list
    # (#686).
    series_more: int = 0


cache.register("PatchAttention", PatchAttention)


# Trailer role that signals a maintainer pickup. Distinct from the
# shared review-trailer set: a maintainer's Reviewed-by is feedback,
# but a maintainer's Acked-by is "I'll merge this." Exclude only on
# Acked-by; a patch with just maintainer-Reviewed-by is still
# arguably needs-attention until the maintainer Acks it.
_MAINTAINER_PICKUP_ROLE = "Acked-by"


def _filter_maintainer_acked(
    session: Session,
    article_ids: list[int],
) -> set[int]:
    """Return the subset of `article_ids` whose `article_trailers`
    include an Acked-by from any address that's also a maintainer
    in `subsystem_maintainers` (`M` or `R`). The needs-attention
    list excludes these on the principle that a maintainer Ack is
    the pickup signal, even when the Ack came from a maintainer of
    a different subsystem the patch touches.

    Approximation: cross-references against `subsystem_maintainers`
    globally rather than path-resolving each article back to its
    subsystem set. Random reviewers don't appear in
    `subsystem_maintainers`, and a maintainer-Ack from any
    subsystem usually does mean pickup, so the looser global check
    matches the operational intent. The strict per-article path-
    walk variant is `subsystems_for_article(...)` but that's a
    Python-side glob match against ~10k rules per article, an N+1
    waiting to happen for a triage list.
    """
    if not article_ids:
        return set()
    # Single batched query joining trailers to maintainer addresses.
    # `address_normalized` on the trailer side is already lowercased
    # at ingest; the maintainer side stores `address` as the
    # MAINTAINERS-file source string, so lowercase it in SQL for the
    # join to be index-friendly on the trailer side and tolerant of
    # case drift on the maintainer side.
    rows = session.execute(
        select(ArticleTrailer.article_id)
        .distinct()
        .join(
            SubsystemMaintainer,
            SubsystemMaintainer.address.collate("NOCASE")
            == ArticleTrailer.address_normalized,
        )
        .where(
            ArticleTrailer.role == _MAINTAINER_PICKUP_ROLE,
            SubsystemMaintainer.role.in_(("M", "R")),
            ArticleTrailer.article_id.in_(article_ids),
        )
    ).scalars()
    return set(rows)


def _filter_superseded(session: Session, article_ids: list[int]) -> set[int]:
    """Return the subset of `article_ids` that have a later revision
    (`newer_revision_sql`, the lifecycle pill's rule). One batched
    query over the page, not a per-candidate test inside the
    candidate SELECT."""
    if not article_ids:
        return set()
    stmt = text(
        f"""SELECT a.id FROM articles a
        WHERE a.id IN :ids
          AND EXISTS (
              SELECT 1 FROM articles later
              WHERE {newer_revision_sql("a", "later")}
          )"""
    ).bindparams(bindparam("ids", expanding=True))
    return set(session.execute(stmt, {"ids": article_ids}).scalars())


# Ceiling for the doubling page in `_run_triage`.
MAX_PAGE = 2000
# First page of an inbox-first walk: it costs the inbox scan plus the
# sort whatever its size, so a small page only buys more round trips.
INBOX_FIRST_PAGE = 200
# Measured 2026-11-16: 5,675/13,458/23,068 raw include matches for
# KASAN/PROC FILESYSTEM/THERMAL made path-first triage take 10-103 ms,
# versus 330-640 ms walking dates/inbox history. Broad rules retain
# their existing plan; the covering-index probe stops at this budget.
TRIAGE_PATH_MATCH_BUDGET = 25_000


def _page_size(limit: int, *, inbox_first: bool = False) -> int:
    """Candidates fetched per round trip. Over 2x the list size, so
    the maintainer-Ack drop and the per-series fold (#686) usually
    fill the list from one page; `_run_triage` fetches more pages
    when they do not."""
    page = max(limit * 2, limit + 5)
    return max(page, INBOX_FIRST_PAGE) if inbox_first else page


def _triage_sql(
    *,
    inbox_first: bool,
    path_predicate: str,
    engagement_predicates: str,
    path_first: bool = False,
) -> str:
    """The one candidate SELECT behind both lists and all three driving
    shapes, so the predicates cannot drift apart.

    Date-first walks `ix_articles_date` ASC over the bounded window
    across every list and tests inbox membership per row. Inbox-first
    seeks this inbox's `article_lists` rows and fetches each article by
    primary key, so a small list does not pay for the whole archive's
    window. Both end in `ORDER BY a.date, a.id` with the same keyset
    bind; the inbox-first sort covers only rows that survive the WHERE.
    The superseded test is not here: it walks the candidate's whole
    series key, and a stable-review posting holds thousands of rows, so
    in the WHERE it ran on every survivor before the LIMIT (#785). It
    runs on the fetched page instead, `_filter_superseded`.
    """
    if inbox_first and not path_first:
        source = (
            "article_lists al_in INDEXED BY ix_article_lists_inbox_id\n"
            "        CROSS JOIN articles a ON a.id = al_in.article_id"
        )
        in_inbox = "al_in.inbox_id = :inbox_id"
        where = f"""AND {in_inbox}
          AND {path_predicate}
          AND {engagement_predicates}"""
    else:
        source = "articles a"
        in_inbox = """EXISTS (
              SELECT 1 FROM article_lists al
              WHERE al.article_id = a.id
                AND al.inbox_id = :inbox_id
          )"""
        # The engagement checks need the article row; membership is
        # index-only. CASE keeps the cheap tests first (#1156).
        where = f"""AND CASE WHEN {in_inbox} AND {path_predicate}
          THEN ({engagement_predicates}) ELSE 0 END"""
        if path_first:
            # IN must be outside CASE to drive primary-key seeks from the
            # bounded path set. Keep engagement behind inbox membership.
            where = f"""AND {path_predicate}
              AND CASE WHEN {in_inbox}
                THEN ({engagement_predicates}) ELSE 0 END"""
    return f"""
        SELECT a.id AS article_id, a.message_id, a.subject,
               a.author, a.date AS art_date,
               a.patch_series_key, a.patch_series_version,
               {series_head_sql("a")} AS series_head,
               {version_number_sql("a.patch_series_version")} AS series_rev
        FROM {source}
        WHERE a.date BETWEEN :min_date AND :cutoff_date
          AND NOT (a.date = :min_date AND a.id <= :after_id)
          {where}
        ORDER BY a.date ASC, a.id ASC
        LIMIT :page
    """


def _candidate_path_filter(subsystem: Subsystem, prefix: str, path_first: bool):
    if not path_first:
        return _subsystem_path_filter_exists_sql(subsystem, prefix)
    built = _subsystem_path_filter_sql(subsystem, prefix)
    return (f"a.id IN ({built[0]})", built[1]) if built is not None else None


def _candidate_query_needs_attention(
    inbox: Inbox,
    subsystem: Subsystem,
    cutoff_date: datetime,
    limit: int,
    *,
    inbox_first: bool = False,
    path_first: bool = False,
) -> tuple[str, dict] | None:
    """SQL for needs-attention candidates (before the superseded and
    maintainer-Ack post-filters). Returns `(sql, params)` or `None` when the
    subsystem has no matchable paths.

    Shape: `_triage_sql`, date-first by default or inbox-first for a
    small inbox (#775), ordered oldest first, stopping at a page of
    matches. EXISTS-shaped path filter so the planner doesn't
    materialise the full subsystem's article_id set before LIMIT. The
    bounded date range (`min_date <= a.date <= cutoff_date`) is
    load-bearing for the cold-miss latency: an unbounded date-first
    walk scans the full date index back to the dawn of lkml (~6M
    rows), bounded to the triage window it's a few hundred thousand.
    """
    path_filter = _candidate_path_filter(subsystem, "na", path_first)
    if path_filter is None:
        return None
    path_predicate, path_params = path_filter
    review_roles = {f"review_role_{i}": r for i, r in enumerate(REVIEW_TRAILER_ROLES)}
    review_role_params = ", ".join(f":{name}" for name in review_roles)
    sql = _triage_sql(
        inbox_first=inbox_first,
        path_first=path_first,
        path_predicate=path_predicate,
        engagement_predicates=f"""EXISTS (
              SELECT 1 FROM article_trailers t
              WHERE t.article_id = a.id
                AND t.role IN ({review_role_params})
          )
          AND NOT EXISTS (
              SELECT 1 FROM mainline_commits mc
              WHERE mc.message_id = a.message_id
          )""",
    )
    return sql, {
        "inbox_id": inbox.id,
        "cutoff_date": cutoff_date,
        "min_date": cutoff_date
        - timedelta(
            days=settings.subsystem_triage_max_age_days,
        ),
        "page": _page_size(limit, inbox_first=inbox_first),
        "after_id": 0,
        **review_roles,
        **path_params,
    }


def _candidate_query_quiet(
    inbox: Inbox,
    subsystem: Subsystem,
    cutoff_date: datetime,
    limit: int,
    *,
    inbox_first: bool = False,
    path_first: bool = False,
) -> tuple[str, dict] | None:
    """SQL for the quiet list. Patches with no engagement: no
    trailers AND no replies, and no newer revision (the pill's
    superseded rule, #688, applied per page by `_run_triage`). Returns `(sql, params)` or `None`.
    Same `_triage_sql` shapes as `_candidate_query_needs_attention`."""
    path_filter = _candidate_path_filter(subsystem, "qt", path_first)
    if path_filter is None:
        return None
    path_predicate, path_params = path_filter
    sql = _triage_sql(
        inbox_first=inbox_first,
        path_first=path_first,
        path_predicate=path_predicate,
        engagement_predicates="""NOT EXISTS (
              SELECT 1 FROM article_trailers t
              WHERE t.article_id = a.id
          )
          AND NOT EXISTS (
              SELECT 1 FROM articles child
              WHERE child.thread_parent = a.message_id
          )""",
    )
    return sql, {
        "inbox_id": inbox.id,
        "cutoff_date": cutoff_date,
        "min_date": cutoff_date
        - timedelta(
            days=settings.subsystem_triage_max_age_days,
        ),
        "page": _page_size(limit, inbox_first=inbox_first),
        "after_id": 0,
        **path_params,
    }


def _triage_stmt(sql: str) -> TextClause:
    """Wrap a candidate query with typed date binds. A bare datetime in
    text() goes through sqlite3's deprecated default adapter and lands
    as '...+00:00', while the ORM stores articles.date without an
    offset (#700)."""
    return text(sql).bindparams(
        bindparam("min_date", type_=DateTime),
        bindparam("cutoff_date", type_=DateTime),
    )


def _run_triage(
    session: Session,
    inbox: Inbox,
    subsystem: Subsystem,
    cutoff_date: datetime,
    limit: int,
    build_query: Callable[..., tuple[str, dict] | None],
    *,
    drop_maintainer_acked: bool,
) -> list[PatchAttention]:
    """Shared post-processing across the two triage queries: run
    the candidate SELECT a page at a time, drop superseded rows (a
    newer revision exists), optionally drop maintainer-Acked rows,
    and fold every patch of one posting (series, meaning key and head
    (#816), and revision number, so an unversioned `resend` or `rfc` joins `v1`) into one
    row, the `representative_key` winner: a stored `vN` over `rfc` and
    `resend`, then the oldest (#686, #691), until `limit` rows are built
    or the candidates run out."""
    total = dashboard.cached_archive_total(inbox)
    path_first = (
        total is not None
        and total >= RECENT_INBOX_FIRST_BELOW_ARTICLES
        and _path_seek_is_bounded(session, subsystem, TRIAGE_PATH_MATCH_BUDGET)
    )
    built = build_query(
        inbox,
        subsystem,
        cutoff_date,
        limit,
        inbox_first=_inbox_first(inbox),
        path_first=path_first,
    )
    if built is None:
        return []
    sql, params = built
    out: list[PatchAttention] = []
    # Per folded posting: the listed row, its rank and its stored version.
    by_series: dict[tuple[str, int, int | None], tuple[tuple, PatchAttention, str]] = {}
    while True:
        rows = session.execute(_triage_stmt(sql), params).all()
        candidate_ids = [r.article_id for r in rows]
        drop_ids = _filter_superseded(session, candidate_ids)
        if drop_maintainer_acked:
            drop_ids |= _filter_maintainer_acked(session, candidate_ids)
        for r in rows:
            if r.article_id in drop_ids:
                continue
            series = (
                (r.patch_series_key, r.series_head, r.series_rev)
                if r.patch_series_key
                else None
            )
            rank = representative_key(
                r.patch_series_version, coerce_dt(r.art_date), r.article_id
            )
            if series in by_series and rank >= by_series[series][0]:
                continue
            if series not in by_series and len(out) >= limit:
                continue
            row = PatchAttention(
                article_id=r.article_id,
                message_id=r.message_id,
                subject=r.subject,
                author=r.author,
                date=coerce_dt(r.art_date),
                inbox_name=inbox.name,
            )
            if series in by_series:
                # Rows arrive in date order: the replacement is newer, so it
                # moves to the end to keep the list oldest first.
                out.remove(by_series[series][1])
            out.append(row)
            if series is not None:
                by_series[series] = (rank, row, r.patch_series_version)
        if len(out) >= limit or len(rows) < params["page"]:
            break
        # Keyset, not OFFSET: the next page starts in the date index
        # where this one ended, so k pages cost k walks, not k^2/2. The
        # page doubles: superseded rows take slots, and an inbox-first
        # page re-reads the inbox, so a dense run must not cost a round
        # trip per 20 rows.
        params = {
            **params,
            "page": min(params["page"] * 2, MAX_PAGE),
            "min_date": coerce_dt(rows[-1].art_date),
            "after_id": rows[-1].article_id,
        }
    # Counted, not tallied while paging: the list can fill before a
    # posting's later patches are fetched. Every other patch of the
    # listed row's own posting (series and stored version, so "+N more"
    # matches the row clicked) counts, listed or not. Positions, not
    # rows: the cover (position 0) is not a patch, and a `RESEND` of the
    # same version stores every patch twice.
    if by_series:
        own = {(s[0], s[1], v): row for s, (_, row, v) in by_series.items()}
        posting = (
            Article.patch_series_key,
            series_head(),
            Article.patch_series_version,
        )
        counts = session.execute(
            select(*posting, func.count(Article.patch_series_position.distinct()))
            .where(tuple_(*posting).in_(list(own)), Article.patch_series_position > 0)
            .group_by(*posting)
        ).all()
        for key, head, version, n in counts:
            own[(key, head, version)].series_more = max(n - 1, 0)
    return out


# Rows the dashboard's needs-attention queue shows, shared by the route,
# the slow warm (the limit is in the cache key) and the meta description,
# which quotes a full queue as a lower bound rather than as the total.
NEEDS_ATTENTION_LIMIT = 10


def needs_attention_patches_in_subsystem(
    session: Session,
    inbox: Inbox,
    subsystem: Subsystem,
    days: int | None = None,
    limit: int = NEEDS_ATTENTION_LIMIT,
    *,
    force: bool = False,
) -> list[PatchAttention]:
    """Patches that have gathered review trailers but haven't
    landed in mainline, haven't been superseded by a later
    revision, aren't already Acked by a (subsystem) maintainer,
    and have been waiting at least `days` days. Oldest first.

    `days=None` defers to `Settings.subsystem_needs_attention_days`
    (default 14)."""
    age_days = days if days is not None else settings.subsystem_needs_attention_days
    cutoff = datetime.now(UTC) - timedelta(days=age_days)

    def compute() -> list[PatchAttention]:
        return _run_triage(
            session,
            inbox,
            subsystem,
            cutoff,
            limit,
            _candidate_query_needs_attention,
            drop_maintainer_acked=True,
        )

    return cache.get_or_compute(
        session,
        f"needs_attention:{inbox.name}:{subsystem.id}:{age_days}:{limit}",
        SUBSYSTEM_DASHBOARD_CACHE_TTL_SEC,
        compute,
        force=force,
    )


def quiet_patches_in_subsystem(
    session: Session,
    inbox: Inbox,
    subsystem: Subsystem,
    days: int | None = None,
    limit: int = 10,
    *,
    force: bool = False,
) -> list[PatchAttention]:
    """Patches with no engagement at all: no review trailers and
    no replies. At least `days` days old. Oldest first.

    `days=None` defers to `Settings.subsystem_quiet_days` (default
    30). Wording in the rendered surface is "Quiet for 30+ days",
    not "Stalled": authors who didn't get review are often just
    busy or working on something else, not stalled."""
    age_days = days if days is not None else settings.subsystem_quiet_days
    cutoff = datetime.now(UTC) - timedelta(days=age_days)

    def compute() -> list[PatchAttention]:
        return _run_triage(
            session,
            inbox,
            subsystem,
            cutoff,
            limit,
            _candidate_query_quiet,
            drop_maintainer_acked=False,
        )

    return cache.get_or_compute(
        session,
        f"quiet_patches:{inbox.name}:{subsystem.id}:{age_days}:{limit}",
        SUBSYSTEM_DASHBOARD_CACHE_TTL_SEC,
        compute,
        force=force,
    )


__all__ = [
    "PatchAttention",
    "NEEDS_ATTENTION_LIMIT",
    "needs_attention_patches_in_subsystem",
    "quiet_patches_in_subsystem",
]
