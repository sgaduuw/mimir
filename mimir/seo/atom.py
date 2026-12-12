"""Atom 1.0 feed renderer.

Uses stdlib ElementTree, no extra dep. Emits redacted authors via the
same allowlist gate the HTML side uses so private email addresses
don't leak via feed readers: `<author><name>` is the display name, and
`<author><email>` is added only for senders whose address is already
visible on the rendered HTML page (see CONTEXT.md "Redaction is a
display-time decision"). Without a display name an allowlisted sender
is named by its address; any other sender gets no entry `<author>`,
and the feed-level `<author>` (the site name) stands in, as RFC 4287
requires an author on every entry or on the feed. The `<id>` tag URI uses the
canonical inbox name so cross-posted entries collapse to a single id
across feeds (readers that key on `<id>` won't show duplicates).

Lazy-imports `mimir.web` display helpers inside the function body to
avoid an import-time cycle.
"""

import re
from datetime import UTC, datetime
from time import time
from urllib.parse import urlsplit
from xml.etree.ElementTree import Element, SubElement, tostring

from flask import Response, request

from mimir.config import settings
from mimir.dashboard import ArticleSummary

# XML 1.0 forbids these anywhere in a document and ElementTree writes them
# raw, so one ESC from pasted coloured terminal output in a subject or body
# would make the whole feed unparseable. Markup never contains them, so
# stripping the serialised document covers every text node at once.
_XML_INVALID_RE = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]")


def atom_response(
    *,
    feed_id: str,
    feed_title: str,
    self_url: str,
    alternate_url: str,
    entries: list[ArticleSummary],
    inbox_name: str,
    base_url: str,
    canonical_inbox_by_article: dict[int, str] | None = None,
    entry_urls: dict[int, str],
    link_expires_at: int,
    summaries: dict[int, str],
) -> Response:
    """Render an Atom 1.0 feed from a list of `ArticleSummary`. Uses
    stdlib ElementTree, no extra dep. Emits redacted authors via the
    same `safe_from` rule the HTML side uses, so private email
    addresses don't leak via feed readers either.

    `canonical_inbox_by_article` maps article.id → canonical inbox name.
    Cross-posts keep their `<id>` in the canonical inbox. `<link>` names
    the resolved thread page and message anchor
    so feed readers that key on `<id>` deduplicate across feeds (the
    same article appearing in lkml's and linux-fsdevel's feeds renders
    as one entry, not two). The ETag covers the rendered bytes, saving
    transfer without extending the link snapshot's lifetime."""
    # Lazy imports break the `web → seo → web` cycle (see module
    # docstring).
    from mimir.web.filters import _allowlisted_email, _usable_display_name

    # A reindex can remove memberships while the listing cache remains live.
    # Unaddressable entries must not produce stale links or fail the whole feed.
    entries = [a for a in entries if a.id in entry_urls]
    feed_updated = max(
        (e.date for e in entries if e.date), default=None
    ) or datetime.now(UTC)
    canonical_map = canonical_inbox_by_article or {}
    # RFC 4151 wants a domain the publisher controls: the configured host,
    # not the request's, so IDs do not follow whatever proxy served them.
    # `mimir` only where no base URL is configured (local dev, tests).
    tag_authority = urlsplit(settings.site_base_url).hostname or "mimir"

    feed = Element("feed", xmlns="http://www.w3.org/2005/Atom")
    SubElement(feed, "id").text = feed_id
    SubElement(feed, "title").text = feed_title
    # RFC 4287: an entry without its own <author> inherits this one.
    SubElement(SubElement(feed, "author"), "name").text = settings.site_name
    SubElement(feed, "updated").text = feed_updated.strftime("%Y-%m-%dT%H:%M:%SZ")
    SubElement(feed, "link", rel="self", type="application/atom+xml", href=self_url)
    SubElement(feed, "link", rel="alternate", type="text/html", href=alternate_url)
    SubElement(feed, "generator").text = "mimir"

    msg_base = base_url.rstrip("/")
    for a in entries:
        entry = SubElement(feed, "entry")
        # RFC 4151 tag URI. Use the canonical inbox name in the tag so
        # cross-posted entries collapse to a single id across feeds
        # readers that key on <id> won't show duplicates.
        date_str = a.date.strftime("%Y-%m-%d") if a.date else "1970-01-01"
        canonical_inbox_name = canonical_map.get(a.id, inbox_name)
        SubElement(
            entry, "id"
        ).text = f"tag:{tag_authority},{date_str}:{canonical_inbox_name}/{a.id}"
        SubElement(entry, "title").text = a.subject or "(no subject)"
        if summary := summaries.get(a.id):
            SubElement(entry, "summary").text = summary
        if a.date is not None:
            SubElement(entry, "updated").text = a.date.strftime("%Y-%m-%dT%H:%M:%SZ")
        SubElement(
            entry,
            "link",
            rel="alternate",
            type="text/html",
            href=f"{msg_base}{entry_urls[a.id]}#m{a.id}",
        )
        # Same rule as JSON-LD `_person`: display name, else the
        # allowlisted address, else no <author> (never an invented
        # name, never a hidden address).
        display = _usable_display_name(a.author)
        author_email = _allowlisted_email(a.author)
        if display or author_email:
            author_el = SubElement(entry, "author")
            SubElement(author_el, "name").text = display or author_email
            # `<email>` rides along only for allowlisted senders,
            # whose address is already on the rendered HTML page and
            # in the public git blob. Same gate as `_safe_from_filter`
            # on the visible side.
            if author_email:
                SubElement(author_el, "email").text = author_email

    body = '<?xml version="1.0" encoding="utf-8"?>\n' + _XML_INVALID_RE.sub(
        "", tostring(feed, encoding="unicode")
    )
    response = Response(body, mimetype="application/atom+xml; charset=utf-8")
    # Downstream caches get only the link snapshot's remaining lifetime.
    response.cache_control.public = True
    response.cache_control.max_age = max(0, int(link_expires_at - time()))
    response.add_etag()
    return response.make_conditional(request)
