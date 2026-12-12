"""Short body excerpts for Atom `<summary>` elements.

The body lives in the git mirror, never in SQLite, so each summary is
a blob read and a parse. A feed carries up to `FEED_ENTRY_LIMIT`
entries, which is far too many reads for one request, so only the
newest `SUMMARY_ENTRY_LIMIT` get one and each excerpt is cached by
article id: a message body never changes once ingested. Bump the `v1`
in the cache key when `body_excerpt` or the clip length changes, or
feeds mix old and new excerpts until the rows expire.

A summary is decoration: no failure in this path may cost the feed.
"""

import logging
from time import monotonic

from sqlalchemy import select
from sqlalchemy.orm import Session

from mimir import cache
from mimir.dashboard import FEED_WINDOW_DAYS, ArticleSummary
from mimir.models import Article, ArticleList, Inbox
from mimir.seo.descriptions import DESCRIPTION_MAX, _clip, body_excerpt
from mimir.store import read_messages

logger = logging.getLogger(__name__)

# ponytail: older entries stay title-only. A cold render costs at most
# this many blob reads plus one cache write each; raise it only with a
# batched cache write.
SUMMARY_ENTRY_LIMIT = 50
# ponytail: wall-clock cap on filling misses in one render. Each cache
# write is a broker RPC with a 5 s timeout, so a broker that accepts but
# never answers would otherwise hold the request for 50 x 5 s. Past the
# budget the rest render without a summary and fill on a later request.
# It bounds the fan-out and the writes; a single inbox's read runs whole.
_FILL_BUDGET_SEC = 2.0
# An entry leaves every feed once it ages out of the feed window.
_SUMMARY_TTL_SEC = FEED_WINDOW_DAYS * 86400


def _always_redact(_address: str) -> str:
    """`body_excerpt` drops trailer lines, the only lines it would ask a
    redactor about, so this never changes the text in practice. It makes
    sure a cached excerpt cannot hold an address that the MAINTAINERS-derived
    allowlist shows today and hides after the next reload."""
    return "<redacted>"


def entry_summaries(
    session: Session, entries: list[ArticleSummary], entry_urls: dict[int, str]
) -> dict[int, str]:
    """Article id to plain-text excerpt for the newest rendered entries.

    Only entries with a link in `entry_urls` are rendered by
    `atom_response`, so only those count toward the cap. An entry whose
    body is unreadable or has no opening prose (a bare patch) is simply
    absent, and renders without `<summary>`."""
    rendered = [a for a in entries if a.id in entry_urls][:SUMMARY_ENTRY_LIMIT]
    keys = {a.id: f"atom_summary:v1:{a.id}" for a in rendered}
    cached = cache.get_many(list(keys.values()))
    out = {aid: cached[key] for aid, key in keys.items() if key in cached}
    missing = [aid for aid in keys if aid not in out]
    if not missing:
        return {aid: text for aid, text in out.items() if text}

    # Any inbox holding the message serves the same bytes; the lowest id
    # keeps the choice deterministic.
    rows = session.execute(
        select(Article.id, Article.message_id, ArticleList.inbox_id)
        .join(ArticleList, ArticleList.article_id == Article.id)
        .where(Article.id.in_(missing))
        .order_by(ArticleList.inbox_id)
    ).all()
    first: dict[int, tuple[str, int]] = {}
    for aid, message_id, inbox_id in rows:
        first.setdefault(aid, (message_id, inbox_id))
    by_inbox: dict[int, dict[str, int]] = {}
    for aid, (message_id, inbox_id) in first.items():
        by_inbox.setdefault(inbox_id, {})[message_id] = aid

    deadline = monotonic() + _FILL_BUDGET_SEC
    for inbox_id, ids in by_inbox.items():
        if monotonic() > deadline:
            break
        try:
            parsed = read_messages(session, session.get(Inbox, inbox_id), list(ids))
        except Exception:
            # `read_messages` skips mirror gaps but lets an unparseable
            # message or a damaged pack raise. Nothing is cached, so it
            # is retried, at the cost of a summary, never the feed.
            logger.warning(
                "atom summaries: read failed in inbox %d", inbox_id, exc_info=True
            )
            continue
        for message_id, aid in ids.items():
            article = parsed.get(message_id)
            # A message this mirror lacks caches as empty too, so neither
            # a gap nor a bare patch is re-read on every request.
            excerpt = (
                _clip(body_excerpt(article.body, _always_redact), DESCRIPTION_MAX)
                if article is not None
                else ""
            )
            out[aid] = excerpt
            if monotonic() <= deadline:
                cache.set(keys[aid], excerpt, _SUMMARY_TTL_SEC)
    return {aid: text for aid, text in out.items() if text}
