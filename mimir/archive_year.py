"""The year archive's highlights (#1288): the year's busiest threads and
the subsystems its patches touched most, one cached row per inbox-year.

Cost, measured read-only on production 2026-11-30 for lkml 2025 (496k
lkml articles, 1.18M across the archive in that year): the thread pass
0.63 s and the path pass 0.81 s in SQL, both driven by
`ix_articles_date`; the planner's own choice for the thread pass walks
all of lkml's `article_lists` and took 5.8 s. Matching the year's 47,748
distinct paths (464k article/path rows) to subsystems took 2.0 s of
Python on a laptop, unmeasured on the host. A small inbox drives both
passes from its own rows (`dashboard._inbox_first`). That is a few
seconds once per closed year per TTL on the biggest list, next to the
existing `monthly_volume` pass (0.73 s for the same year).
"""

from collections import Counter
from dataclasses import dataclass
from datetime import UTC, date, datetime

from sqlalchemy import text
from sqlalchemy.orm import Session

from mimir import cache
from mimir.dashboard import DAILY_VOLUME_CACHE_TTL_SEC, _inbox_first
from mimir.datetime_utils import coerce_dt
from mimir.mailmap import rules_version
from mimir.models import Inbox
from mimir.subsystems import CATCH_ALL_SUBSYSTEM, _rules_index
from mimir.threading import articles_in_inbox_from, unmaterialised_roots

YEAR_TOP_THREADS = 10
# Candidates read past the cap, so dropping an unmaterialised thread
# (below) still leaves a full list in the usual case.
_THREAD_CANDIDATES = 2 * YEAR_TOP_THREADS
YEAR_TOP_SUBSYSTEMS = 10
# A closed year can still gain a late-ingested message or a backfilled
# path, but rarely; a month bounds how long such a correction waits.
CLOSED_YEAR_TTL_SEC = 30 * 86400


@dataclass
class YearThread:
    id: int
    message_id: str
    subject: str | None
    date: datetime | None
    # Messages in this thread dated in the year, in this inbox.
    count: int


@dataclass
class YearSubsystem:
    name: str
    # Distinct patches in the year touching the subsystem's files.
    count: int


@dataclass
class YearHighlights:
    threads: list[YearThread]
    subsystems: list[YearSubsystem]


# Cached as plain JSON lists, not registered types: a new tag would move
# the registry digest and need a `NAMESPACE_VERSION` bump, which turns every
# cached row cold on deploy. A new key holding untagged values needs neither.


def _pack(h: YearHighlights) -> dict:
    return {
        "threads": [
            [
                t.id,
                t.message_id,
                t.subject,
                t.date.isoformat() if t.date else None,
                t.count,
            ]
            for t in h.threads
        ],
        "subsystems": [[s.name, s.count] for s in h.subsystems],
    }


def _unpack(payload: dict) -> YearHighlights:
    return YearHighlights(
        threads=[
            YearThread(i, mid, subj, coerce_dt(d), n)
            for i, mid, subj, d, n in payload["threads"]
        ],
        subsystems=[YearSubsystem(name, n) for name, n in payload["subsystems"]],
    )


def _bounds(year: int) -> dict:
    return {
        "start": f"{year:04d}-01-01 00:00:00",
        "end": f"{year + 1:04d}-01-01 00:00:00",
    }


def _busiest_threads(session: Session, inbox: Inbox, year: int, date_first: bool):
    # A thread needs two messages in the year to be "busy"; that also
    # means its root has replies, so its thread page exists. The count
    # reads `thread_root_id`, so a thread with unrooted members would be
    # undercounted and linked to a /t page that does not hold them;
    # `unmaterialised_roots` is the one predicate for that, and such a
    # thread is left out, as every other thread surface leaves it.
    rows = session.execute(
        text(
            f"""
            SELECT r.id, r.message_id, r.subject, r.date AS root_date, t.n
            FROM (
                SELECT al.thread_root_id AS root_id, COUNT(*) AS n
                FROM {articles_in_inbox_from(date_first=date_first)}
                  ON al.article_id = a.id
                WHERE al.inbox_id = :inbox_id
                  AND a.date >= :start AND a.date < :end
                  AND al.thread_root_id IS NOT NULL
                GROUP BY al.thread_root_id
                HAVING COUNT(*) >= 2
                ORDER BY n DESC, root_id
                LIMIT :limit
            ) t
            JOIN articles r ON r.id = t.root_id
            ORDER BY t.n DESC, t.root_id
            """
        ),
        {"inbox_id": inbox.id, "limit": _THREAD_CANDIDATES, **_bounds(year)},
    ).all()
    stale = unmaterialised_roots(session, inbox.id, [r.id for r in rows])
    return [
        YearThread(r.id, r.message_id, r.subject, coerce_dt(r.root_date), r.n)
        for r in rows
        if r.id not in stale
    ][:YEAR_TOP_THREADS]


def _busiest_subsystems(session: Session, inbox: Inbox, year: int, date_first: bool):
    # One row per patch with its paths joined, so the Python pass holds a
    # path memo and a counter, not a set of patch ids per subsystem
    # (182k patches on lkml in 2025). A diff path never holds a newline.
    rows = session.execute(
        text(
            f"""
            SELECT group_concat(af.path, char(10)) AS paths
            FROM {articles_in_inbox_from(date_first=date_first)}
              ON al.article_id = a.id
            JOIN article_files af ON af.article_id = a.id
            WHERE al.inbox_id = :inbox_id
              AND a.date >= :start AND a.date < :end
            GROUP BY a.id
            """
        ),
        {"inbox_id": inbox.id, **_bounds(year)},
    )
    index = _rules_index(session)
    names = {
        sid: sub.name
        for sid, sub in index.subsystems.items()
        if sub.name != CATCH_ALL_SUBSYSTEM
    }
    memo: dict[str, tuple[str, ...]] = {}
    counts: Counter[str] = Counter()
    for (paths,) in rows:
        touched: set[str] = set()
        for path in paths.split("\n"):
            hit = memo.get(path)
            if hit is None:
                hit = memo[path] = tuple(
                    names[sid] for sid in index.match([path]) if sid in names
                )
            touched.update(hit)
        counts.update(touched)
    ranked = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
    return [YearSubsystem(n, c) for n, c in ranked[:YEAR_TOP_SUBSYSTEMS]]


def year_highlights(
    session: Session,
    inbox: Inbox,
    year: int,
    *,
    today: date | None = None,
    force: bool = False,
) -> YearHighlights:
    """The year's busiest threads and subsystems in `inbox`, computed on a
    miss. The key carries the rules version, so a MAINTAINERS reload
    reads cold rather than serving names from the replaced rules, and
    the display caps, so changing one never serves a row cut to the old
    one. The open year expires hourly like `monthly_volume`."""
    today = today or datetime.now(UTC).date()
    version = rules_version(session)
    key = (
        f"year_highlights:v1:{inbox.name}:{year}:{version}"
        f":{YEAR_TOP_THREADS}:{YEAR_TOP_SUBSYSTEMS}"
    )
    ttl = CLOSED_YEAR_TTL_SEC if year < today.year else DAILY_VOLUME_CACHE_TTL_SEC

    def compute() -> dict:
        date_first = not _inbox_first(inbox)
        return _pack(
            YearHighlights(
                threads=_busiest_threads(session, inbox, year, date_first),
                subsystems=_busiest_subsystems(session, inbox, year, date_first),
            )
        )

    return _unpack(cache.get_or_compute(session, key, ttl, compute, force=force))
