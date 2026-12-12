"""Short body excerpts for Atom `<summary>` elements.

The body lives in the git mirror, never in SQLite, so each summary is
a blob read and a parse. A feed carries up to `FEED_ENTRY_LIMIT`
entries, which is far too many reads for one request, so only the
newest `SUMMARY_ENTRY_LIMIT` get one and each excerpt is cached by
article id: a message body never changes once ingested.
"""

from sqlalchemy import select
from sqlalchemy.orm import Session

from mimir import cache
from mimir.dashboard import FEED_WINDOW_DAYS, ArticleSummary
from mimir.models import Article, ArticleList, Inbox
from mimir.seo.descriptions import DESCRIPTION_MAX, _clip, body_excerpt
from mimir.store import read_messages

# ponytail: older entries stay title-only. A cold render costs at most
# this many blob reads plus one cache write each; raise it only with a
# batched cache write.
SUMMARY_ENTRY_LIMIT = 50
# An entry leaves every feed once it ages out of the feed window.
_SUMMARY_TTL_SEC = FEED_WINDOW_DAYS * 86400


def _always_redact(_address: str) -> str:
    """`body_excerpt` drops trailer lines, the only lines it would ask a
    redactor about, so this never changes the text in practice. It makes
    sure a cached excerpt cannot hold an address that the MAINTAINERS-derived
    allowlist shows today and hides after the next reload."""
    return "<redacted>"


def entry_summaries(session: Session, entries: list[ArticleSummary]) -> dict[int, str]:
    """Article id to plain-text excerpt for the newest feed entries.

    An entry whose body is unreadable (a mirror gap) or has no opening
    prose (a bare patch) is simply absent, and renders without
    `<summary>`."""
    keys = {a.id: f"atom_summary:v1:{a.id}" for a in entries[:SUMMARY_ENTRY_LIMIT]}
    cached = cache.get_many(list(keys.values()))
    out = {aid: cached[key] for aid, key in keys.items() if key in cached}
    missing = [aid for aid in keys if aid not in out]
    if not missing:
        return out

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

    for inbox_id, ids in by_inbox.items():
        parsed = read_messages(session, session.get(Inbox, inbox_id), list(ids))
        for message_id, article in parsed.items():
            aid = ids[message_id]
            excerpt = _clip(body_excerpt(article.body, _always_redact), DESCRIPTION_MAX)
            # Empty excerpts are cached too, so a bare patch is not re-read.
            cache.set(keys[aid], excerpt, _SUMMARY_TTL_SEC)
            out[aid] = excerpt
    return {aid: text for aid, text in out.items() if text}
