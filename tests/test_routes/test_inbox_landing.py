"""Inbox landing page `/<inbox>/`: weekly meta description, body-digest ETag."""

import html
import re
from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from mimir.models import Article, ArticleList, Inbox
from tests.test_routes._helpers import _meta_value

PAGE = "/alpha/"
DAY = 86400


def _post(session, subject, *, age, root=None, author="Dev <dev@example.org>"):
    """One `alpha` message `age` seconds before now, as a reply to `root`
    when given. Not frozen: the active-thread score reads SQLite's own
    clock."""
    article = Article(
        message_id=f"{subject}-{age}@landing-test",
        subject=subject,
        subject_normalized=subject,
        author=author,
        date=datetime.now(UTC) - timedelta(seconds=age),
        thread_parent=root.message_id if root else None,
    )
    session.add(article)
    session.flush()
    inbox = session.scalar(select(Inbox).where(Inbox.name == "alpha"))
    session.add(
        ArticleList(
            article_id=article.id,
            inbox_id=inbox.id,
            epoch="0.git",
            commit_sha="a" * 40,
            thread_root_id=root.id if root else article.id,
        )
    )
    session.commit()
    return article


def _description(response) -> str:
    assert response.status_code == 200
    desc = _meta_value(response.get_data(as_text=True), "description")
    assert desc is not None
    return html.unescape(desc)


def _week(session, *, busy_subject="Busy thread about writeback", replies=3):
    root = _post(session, busy_subject, age=3 * DAY)
    for i in range(replies):
        _post(session, "Re: " + busy_subject, age=DAY // 2 - i, root=root)
    _post(session, "Quiet thread", age=DAY)
    _post(session, "[GIT PULL] alpha fixes for 6.19-rc1", age=4 * DAY)
    _post(session, "Linux 6.18.1", age=5 * DAY)
    # Outside the window: counted nowhere in the description.
    _post(session, "[GIT PULL] stale", age=9 * DAY)
    return 1 + replies + 1 + 1 + 1


def test_description_says_what_happened_this_week(client, session):
    expected = _week(session)
    desc = _description(client.get(PAGE))
    assert len(desc) <= 160, desc
    count = re.search(r"\blast 7 days: ([\d,]+) messages\b", desc)
    assert count is not None, desc
    assert int(count.group(1).replace(",", "")) == expected
    assert "Busiest thread: Busy thread about writeback (3 replies)" in desc
    # The newer of the latest pull and the latest release, labelled as the
    # page's sidebar labels it.
    assert "Latest pull: alpha fixes for 6.19-rc1" in desc
    assert "stale" not in desc
    assert desc.startswith("alpha archive")


def test_description_names_a_newer_release_over_an_older_pull(client, session):
    _post(session, "Some thread", age=DAY)
    _post(session, "[GIT PULL] older pull", age=5 * DAY)
    _post(session, "Linux 6.18.2", age=2 * DAY)
    desc = _description(client.get(PAGE))
    assert "Latest release: 6.18.2" in desc
    assert "older pull" not in desc


def test_description_fits_with_long_subjects(client, session):
    long = "[PATCH v9 00/42] " + "an extremely long subject line " * 10
    _week(session, busy_subject=long)
    _post(session, "[GIT PULL] " + "another very long pull title " * 10, age=60)
    desc = _description(client.get(PAGE))
    assert len(desc) <= 160, desc
    assert "Busiest thread: [PATCH v9 00/42] an extremely" in desc
    assert "Latest pull: another very long" in desc


def test_description_hides_addresses_the_page_would_hide(client, session):
    _week(session, busy_subject="Question from someone@private.example")
    desc = _description(client.get(PAGE))
    assert "someone@private.example" not in desc
    assert "Question from <redacted>" in desc


def test_quiet_week_keeps_the_all_time_description(client, session):
    desc = _description(client.get(PAGE))
    assert "last 7 days" not in desc
    assert desc.startswith("alpha archive: ")


def test_etag_revalidates_and_moves_with_new_mail(client, session):
    _week(session)
    # Prime every cache with a normal request; never clear them.
    first = client.get(PAGE)
    etag = first.headers.get("ETag")
    assert etag
    assert first.headers["Cache-Control"] == "public, no-cache"
    again = client.get(PAGE, headers={"If-None-Match": etag})
    assert again.status_code == 304
    assert again.headers["ETag"] == etag
    assert again.headers["Cache-Control"] == "public, no-cache"

    _post(session, "Fresh arrival on the list", age=30)
    changed = client.get(PAGE, headers={"If-None-Match": etag})
    assert changed.status_code == 200
    assert "Fresh arrival on the list" in changed.get_data(as_text=True)
    assert changed.headers["ETag"] != etag


def test_etag_moves_with_config_knobs(client, session, monkeypatch):
    from mimir.config import settings

    _week(session, busy_subject="Question from someone@private.example")
    before = client.get(PAGE)
    etag = before.headers["ETag"]

    with monkeypatch.context() as knob:
        knob.setattr(settings, "site_base_url", "https://archive.example")
        moved = client.get(PAGE, headers={"If-None-Match": etag})
        assert moved.status_code == 200
        assert "https://archive.example/alpha/" in moved.get_data(as_text=True)
        assert moved.headers["ETag"] != etag

    with monkeypatch.context() as knob:
        knob.setattr(
            settings,
            "email_allowlist",
            [*settings.email_allowlist, "@private.example"],
        )
        allowed = client.get(PAGE, headers={"If-None-Match": etag})
        assert allowed.status_code == 200
        assert "someone@private.example" in _description(allowed)
        assert allowed.headers["ETag"] != etag
