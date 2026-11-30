"""The subsystem dashboard's head and validator (#1286).

`/<inbox>/subsystems/<name>/` was the richest page Google crawled and its
head said none of it: a fixed description, no JSON-LD, and
`public, max-age=600` with no validator. These tests pin the description
to the page's own data, the `dateModified` to the sitemap's `<lastmod>`,
and the ETag to what the body shows.
"""

import re

from sqlalchemy import select, update

from mimir.config import settings
from mimir.extensions import SessionLocal
from mimir.models import Article, CacheEntry, Subsystem, SubsystemMaintainer
from tests.test_routes._helpers import (
    _ingest_one_article,
    _json_ld_blocks,
    _meta_value,
    _seed_subsystem,
    warm_subsystem_activity,
)

URL = "/alpha/subsystems/bcachefs/"
PATCH = b"diff --git a/fs/bcachefs/super.c b/fs/bcachefs/super.c\n@@ -1 +1 @@\n-x\n+y\n"


def _patch(tmp_path, message_id, *, subject="bcachefs: fix", trailers=b""):
    # Each call gets its own mirror directory: the helper creates a fresh
    # bare repo and refuses an existing one.
    root = tmp_path / message_id.split("@")[0]
    root.mkdir()
    return _ingest_one_article(
        root,
        "alpha",
        message_id,
        subject=subject,
        author="Pat Author <pat@private.example>",
        body=PATCH + (b"\n" + trailers if trailers else b""),
    )


def _collection_page(html):
    pages = [b for b in _json_ld_blocks(html) if b.get("@type") == "CollectionPage"]
    assert len(pages) == 1, _json_ld_blocks(html)
    return pages[0]


def test_description_is_built_from_the_page_data(client, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "subsystem_needs_attention_days", 0)
    _seed_subsystem("BCACHEFS", "Supported", files=["fs/bcachefs/"])
    _patch(
        tmp_path,
        "d1@example.com",
        trailers=b"Reviewed-by: Rita Reviewer <rita@private.example>\n",
    )
    _patch(tmp_path, "d2@example.com")
    warm_subsystem_activity("alpha")

    html = client.get(URL).get_data(as_text=True)
    description = _meta_value(html, "description")
    assert description is not None
    # Precondition: the page itself shows the figures the description quotes.
    assert "Rita Reviewer" in html
    assert "Reviewed, not picked up <small>(1)</small>" in html

    assert re.search(r"\b2 patches this week\b", description), description
    assert re.search(r"\b1 reviewed patch awaiting pickup\b", description), description
    assert "Rita Reviewer" in description
    assert "bcachefs" in description and "alpha" in description
    assert "@" not in description
    assert len(description) <= 160
    assert "MAINTAINERS subsystem dashboard for" not in description
    # The structured data repeats the same description.
    assert _collection_page(html)["description"] == description


def test_description_omits_figures_it_cannot_read(client, tmp_path):
    """A cold activity row and empty queues leave their clauses out rather
    than claiming zero."""
    _seed_subsystem("BCACHEFS", "Supported", files=["fs/bcachefs/"])
    _patch(tmp_path, "c1@example.com")

    description = _meta_value(client.get(URL).get_data(as_text=True), "description")
    assert description is not None
    assert "this week" not in description
    assert "awaiting pickup" not in description
    assert "bcachefs" in description and "alpha" in description


def test_unnamed_reviewer_never_reaches_the_description(client, tmp_path):
    """The page shows a nameless reviewer as "Unnamed reviewer"; the address
    must not leak into the head instead."""
    _seed_subsystem("BCACHEFS", "Supported", files=["fs/bcachefs/"])
    _patch(
        tmp_path,
        "u1@example.com",
        trailers=b"Reviewed-by: hidden.person@private.example\n",
    )
    html = client.get(URL).get_data(as_text=True)
    assert "Unnamed reviewer" in html
    description = _meta_value(html, "description")
    assert "hidden.person" not in description
    assert "private.example" not in description


def test_date_modified_matches_the_sitemap_lastmod(client, tmp_path):
    _seed_subsystem("BCACHEFS", "Supported", files=["fs/bcachefs/"])
    _patch(tmp_path, "s1@example.com")
    warm_subsystem_activity("alpha")

    xml = client.get("/alpha/sitemap.xml").get_data(as_text=True)
    lastmod = re.search(
        r"<loc>http://localhost/alpha/subsystems/bcachefs/</loc>"
        r"<lastmod>(\d{4}-\d{2}-\d{2})</lastmod>",
        xml,
    )
    assert lastmod, xml[:400]

    page = _collection_page(client.get(URL).get_data(as_text=True))
    assert page["url"] == "http://localhost" + URL
    assert page["dateModified"][:10] == lastmod.group(1)
    with SessionLocal() as s:
        newest = s.scalar(
            select(Article.date).where(Article.message_id == "s1@example.com")
        )
    assert page["dateModified"][:10] == newest.strftime("%Y-%m-%d")


def test_date_modified_is_absent_without_an_activity_row(client, tmp_path):
    """No sitemap date, no structured-data date: the two read one payload."""
    _seed_subsystem("BCACHEFS", "Supported", files=["fs/bcachefs/"])
    _patch(tmp_path, "n1@example.com")
    page = _collection_page(client.get(URL).get_data(as_text=True))
    assert "dateModified" not in page


def test_served_no_cache_with_an_etag_and_a_304(client, tmp_path):
    _seed_subsystem("BCACHEFS", "Supported", files=["fs/bcachefs/"])
    _patch(tmp_path, "e1@example.com")
    first = client.get(URL)
    assert first.status_code == 200
    assert first.headers["Cache-Control"] == "public, no-cache"
    etag = first.headers["ETag"]
    again = client.get(URL, headers={"If-None-Match": etag})
    assert again.status_code == 304
    assert again.headers["ETag"] == etag
    assert again.get_data() == b""


def test_a_live_data_change_moves_the_etag_and_the_body(client, tmp_path):
    """Caches primed by an ordinary request, then a MAINTAINERS change the
    page reads live. The revalidation must be a 200 showing it."""
    _seed_subsystem("BCACHEFS", "Supported", files=["fs/bcachefs/"])
    _patch(tmp_path, "l1@example.com")
    first = client.get(URL)
    assert "Newly Listed" not in first.get_data(as_text=True)

    with SessionLocal() as s:
        sub_id = s.scalar(select(Subsystem.id))
        s.add(
            SubsystemMaintainer(
                subsystem_id=sub_id,
                role="R",
                name="Newly Listed",
                address="new@private.example",
            )
        )
        s.commit()

    again = client.get(URL, headers={"If-None-Match": first.headers["ETag"]})
    assert again.status_code == 200
    assert again.headers["ETag"] != first.headers["ETag"]
    assert "Newly Listed" in again.get_data(as_text=True)


def test_a_cached_section_never_changes_under_an_unchanged_etag(client, tmp_path):
    """The 3.13.0 class: a section rendered from a cache whose row expires
    must not change the body under the ETag the old body was served with.

    Primed by a normal request, a new patch lands. While the section caches
    still hold the old rows the body is unchanged, so a 304 is honest; once
    they expire the new patch shows and the ETag moves with it.
    """
    _seed_subsystem("BCACHEFS", "Supported", files=["fs/bcachefs/"])
    _patch(tmp_path, "k1@example.com", subject="bcachefs: first")
    first = client.get(URL)
    assert "bcachefs: first" in first.get_data(as_text=True)
    etag = first.headers["ETag"]

    _patch(tmp_path, "k2@example.com", subject="bcachefs: second")
    held = client.get(URL)
    # Precondition: the recent-postings cache still holds the old rows, so
    # this test really has a cache the validator could have missed.
    assert "bcachefs: second" not in held.get_data(as_text=True)
    # Body unchanged while the caches hold: the ETag must not move either.
    assert held.headers["ETag"] == etag
    assert client.get(URL, headers={"If-None-Match": etag}).status_code == 304

    # An hour on: every cached row has expired, none was deleted.
    with SessionLocal() as s:
        s.execute(update(CacheEntry).values(expires_at=0))
        s.commit()
    fresh = client.get(URL, headers={"If-None-Match": etag})
    assert fresh.status_code == 200
    assert "bcachefs: second" in fresh.get_data(as_text=True)
    assert fresh.headers["ETag"] != etag


def test_site_base_url_moves_the_etag(client, tmp_path, monkeypatch):
    _seed_subsystem("BCACHEFS", "Supported", files=["fs/bcachefs/"])
    _patch(tmp_path, "b1@example.com")
    first = client.get(URL)
    monkeypatch.setattr(settings, "site_base_url", "https://mirror.example")
    again = client.get(URL, headers={"If-None-Match": first.headers["ETag"]})
    assert again.status_code == 200
    assert again.headers["ETag"] != first.headers["ETag"]
    assert "https://mirror.example" + URL in again.get_data(as_text=True)
