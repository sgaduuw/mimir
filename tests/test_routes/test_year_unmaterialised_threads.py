"""the year page's busiest threads must consult
`unmaterialised_roots` (AGENTS.md / threading.py: every surface that makes
a claim about a thread asks it) instead of counting only the rows whose
`thread_root_id` is set."""

import re
from datetime import UTC, datetime

from sqlalchemy import select, update

from mimir.extensions import SessionLocal
from mimir.models import ArticleList, Inbox
from mimir.threading import unmaterialised_roots
from tests.test_routes.test_archive_enrichment import _add


def test_partly_unrooted_thread_is_not_ranked_with_an_undercount(client, frozen_clock):
    when = datetime(2024, 3, 1, tzinfo=UTC)
    root = _add("half rooted", when)
    replies = [_add("Re: half rooted", when, parent=root, root=root) for _ in range(4)]
    # Two replies lose their materialised root, as `reindex --from-scratch`
    # or an exhausted `drive_passes` budget leaves them.
    with SessionLocal() as s:
        s.execute(
            update(ArticleList)
            .where(ArticleList.article_id.in_([r.id for r in replies[:2]]))
            .values(thread_root_id=None)
        )
        s.commit()
        inbox = s.execute(select(Inbox).where(Inbox.name == "alpha")).scalar_one()
        # Precondition: the one predicate says this thread is unmaterialised.
        assert unmaterialised_roots(s, inbox.id, [root.id]) == {root.id}

    body = client.get("/alpha/2024/").get_data(as_text=True)
    shown = re.search(r">half rooted</a>\s*<span[^>]*>(\d+)", body)
    # Either left out (no claim about an unrankable thread) or counted whole.
    assert shown is None or int(shown.group(1)) == 5, shown.group(0)
