"""HTMX backend endpoints: `/api/<inbox>/recent` for the dashboard's
"Load more" trigger, and `/api/<inbox>/body/<id>` for the thread view's
"more lines" link.

Lives separately so adding more HTMX endpoints doesn't grow the
route-rich `dashboards.py` further.
"""

import hashlib

from flask import Response, abort, redirect, render_template, request
from sqlalchemy import select

import mimir
from mimir import maintainer_allowlist
from mimir.config import settings
from mimir.extensions import SessionLocal
from mimir.models import Article, ArticleList
from mimir.rendering import render_body
from mimir.store import MessageNotFound, read_message
from mimir.subsystems import related_patches
from mimir.web._blueprint import bp_web
from mimir.web.filters import _redact_trailer_address
from mimir.web.routes._message_metadata import message_metadata
from mimir.web.routes._validators import allowlist_tag
from mimir.web.routes.dashboards import RECENT_PAGE_SIZE, _fetch_recent
from mimir.web.routes.thread import _revision_hrefs
from mimir.web.urls import (
    _abort_404_unless_linked,
    _get_inbox_or_404,
    _msg_url,
    _not_modified,
)

# Hard ceiling on `?offset=` for the load-more endpoint. SQLite's
# OFFSET walks `offset` rows on the date index before returning
# anything, so an unbounded query lets a crawler at `?offset=5000000`
# burn a gunicorn worker walking 5 M index entries per request.
# 100 pages back is far past any realistic "Load more" click rate
# (a real reader would have scrolled away long before). Past the
# cap we 404, which HTMX's `hx-swap-oob` handles cleanly. A future
# cursor-pagination shape (`?after_article_id=...`) would obviate
# the ceiling and also fix the duplicates-on-new-ingest gap that
# OFFSET pagination always has; punted as out of scope here.
_MAX_RECENT_OFFSET = RECENT_PAGE_SIZE * 100


@bp_web.route("/api/<inbox_name>/recent")
def api_recent(inbox_name: str):
    """HTMX load-more endpoint for the Recent messages list, scoped to
    one inbox. Returns the `_recent_items.html` partial: the next page
    of <li>s plus a fresh 'Load more' trigger (or nothing, if exhausted)."""
    offset = max(0, request.args.get("offset", default=0, type=int))
    if offset > _MAX_RECENT_OFFSET:
        abort(404)
    with SessionLocal() as session:
        inbox = _get_inbox_or_404(session, inbox_name)
        recent, recent_has_more = _fetch_recent(
            session, inbox, offset, RECENT_PAGE_SIZE
        )
    return render_template(
        "_recent_items.html",
        inbox_name=inbox.name,
        recent=recent,
        recent_has_more=recent_has_more,
        recent_next_offset=offset + RECENT_PAGE_SIZE,
    )


def _page_for_a_navigation(session, inbox, article_id: int) -> Response | None:
    """A 301 to the message page when a reader opened a fragment URL as a
    page (#1302): search engines listed these fragments and sent readers to
    a bare, unstyled piece of HTML. Only a top-level navigation is sent on
    (`Sec-Fetch-Dest: document`, no `HX-Request`); htmx, scripts and the
    test client get the fragment as before. The target is the message page
    in this inbox, the URL the thread page's own links use (`_msg_url`).

    `no-store` because browsers share one cache between navigations and
    fetches: a cached 301 would also redirect the page's own htmx request
    for this URL. Call it after the inbox-membership check, so a URL the
    route would 404 still 404s."""
    if (
        request.headers.get("Sec-Fetch-Dest") != "document"
        or "HX-Request" in request.headers
    ):
        return None
    article = session.get(Article, article_id)
    if article is None:
        abort(404)
    if article.date is None:
        # A dateless message has no message page (the route 404s it on
        # purpose), so the fragment is the best there is.
        return None
    response = redirect(_msg_url(article, inbox.name), 301)
    response.headers["Cache-Control"] = "no-store"
    return response


def _fragment_headers(response: Response) -> Response:
    """A fragment's response depends on the two headers that decide the
    redirect above, so caches must key on them."""
    response.vary.update(("Sec-Fetch-Dest", "HX-Request"))
    # A fragment is not a page, and /api/ is robots-disallowed already.
    response.headers["X-Robots-Tag"] = "noindex"
    return response


@bp_web.route("/api/<inbox_name>/related/<int:article_id>")
def api_related_patches(inbox_name: str, article_id: int):
    """The thread page's per-patch "Other recent patches touching these
    files" (#989), fetched when a reader opens that patch in the Patches
    index. Not rendered on `/t`: the list follows other threads' activity,
    which `/t`'s validator cannot carry, and it costs up to about 0.5 s a
    patch (a full 180-day scan, measured 2026-10-30), 57 s for a
    517-patch thread inline.

    Same data and cache key as the message page's list, `msg_related`, a
    documented exception (CONTEXT.md): cached by id, not validated. 404
    unless the article is linked to this inbox."""
    with SessionLocal() as session:
        inbox = _get_inbox_or_404(session, inbox_name)
        _abort_404_unless_linked(session, inbox, article_id)
        if (moved := _page_for_a_navigation(session, inbox, article_id)) is not None:
            return moved
        related = related_patches(session, article_id)
        response = Response(
            render_template(
                "_related_patch_list.html", related_patches=related, heading=True
            )
        )
    return _fragment_headers(response)


@bp_web.route("/api/<inbox_name>/body/<int:article_id>")
def api_message_body(inbox_name: str, article_id: int):
    """The thread view's "more lines" fragment: one message's whole body
    in the thread view's compact rendering, uncut.

    404 unless the article is linked to this inbox, the same
    `ArticleList` row `read_message` resolves its blob through.

    The ETag carries every input the output has: the blob (its epoch
    and commit are immutable per inbox and article, so they identify
    the bytes), the render code (`mimir.__version__`), and the two
    address-redaction inputs, the static `email_allowlist` and the
    MAINTAINERS-derived address set. The set is hashed by value because
    it moves on a reparse without a release.
    """
    with SessionLocal() as session:
        inbox = _get_inbox_or_404(session, inbox_name)
        link = session.execute(
            select(Article.message_id, ArticleList.epoch, ArticleList.commit_sha)
            .join(ArticleList, ArticleList.article_id == Article.id)
            .where(Article.id == article_id, ArticleList.inbox_id == inbox.id)
        ).one_or_none()
        if link is None:
            abort(404)
        if (moved := _page_for_a_navigation(session, inbox, article_id)) is not None:
            return moved
        etag = hashlib.blake2s(
            "|".join(
                (
                    "body",
                    mimir.__version__,
                    link.epoch,
                    link.commit_sha,
                    allowlist_tag(),
                    "\0".join(sorted(maintainer_allowlist.maintainer_addresses())),
                )
            ).encode(),
            digest_size=8,
        ).hexdigest()
        if (response := _not_modified(etag)) is None:
            try:
                parsed = read_message(session, inbox, link.message_id)
            except MessageNotFound:
                abort(404)
            body = render_body(
                parsed.body,
                address_redactor=_redact_trailer_address,
                compact=True,
            )
            response = Response(f'<div class="message-body">{body}</div>')
    response.set_etag(etag)
    return _fragment_headers(response)


@bp_web.route("/api/<inbox_name>/metadata/<int:article_id>")
def api_message_metadata(inbox_name: str, article_id: int):
    """Per-message status and related content, requested from `/t`.

    HTTP caching is disabled: related threads and wall-clock activity are
    deliberately outside the parent page's validator. Real links keep this
    available without JavaScript and for single-message threads too.

    `?context=thread`, which `/t` puts on its disclosures, links each
    revision to the thread page that holds it, as the page's own folds do.
    Any other value keeps the message-page links. That adds no validator
    input: the response is `no-store`, so nothing caches the links.
    """
    with SessionLocal() as session:
        inbox = _get_inbox_or_404(session, inbox_name)
        article = session.scalar(
            select(Article)
            .join(ArticleList, ArticleList.article_id == Article.id)
            .where(
                Article.id == article_id,
                ArticleList.inbox_id == inbox.id,
            )
        )
        if article is None:
            abort(404)
        if (moved := _page_for_a_navigation(session, inbox, article_id)) is not None:
            return moved
        context = message_metadata(session, inbox, article)
        if request.args.get("context") == "thread":
            state = context["patch_state"]
            context["revision_hrefs"] = _revision_hrefs(
                session,
                state.series if state else [],
                cap=settings.thread_view_render_cap,
                current=None,
                ordered_rows=[],
            )
        response = Response(render_template("_message_metadata.html", **context))
    response.headers["Cache-Control"] = "no-store"
    return _fragment_headers(response)
