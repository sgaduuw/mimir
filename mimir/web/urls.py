"""URL composition + per-request site-base resolution + small
common 404 helpers used by every route in the package.

The "URL builders" group (`_msg_url`, `_canonical_inbox_name`,
`_canonical_url_for`, `_canonical_inbox_names_for`,
`_year_decade_groups`) is consumed by routes, JSON-LD helpers, atom
feeds, and the IndexNow notifier (via package re-exports).

`_site_base` is memoised on `flask.g` because a single message-page
render calls it from the context processor, the route body, and the
JSON-LD helpers; the settings / X-Forwarded-Proto lookups don't need
to repeat per call.
"""

import re
from dataclasses import dataclass
from datetime import UTC, datetime
from urllib.parse import urlencode

from flask import Response, abort, g, request
from sqlalchemy import select
from sqlalchemy.orm import Session, aliased

from mimir.canonical import fallback_canonical_name
from mimir.config import settings
from mimir.models import Article, ArticleList, Inbox
from mimir.threading import thread_pages_of, unmaterialised_roots

_REVIEWER_ADDR_RE = re.compile(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\Z")


def is_addressable_reviewer_address(address: str | None) -> bool:
    """Whether the reviewer route supports this address's syntax."""
    return _REVIEWER_ADDR_RE.match(address or "") is not None


def _find_inbox(session: Session, name: str) -> Inbox | None:
    """Resolve URL slug → Inbox row, or None. The one lookup behind both
    the routes' 404 (`_get_inbox_or_404`) and the 404 page's links, so a
    link is only ever built to an inbox the routes will serve."""
    return session.execute(select(Inbox).where(Inbox.name == name)).scalar_one_or_none()


def _get_inbox_or_404(session: Session, name: str) -> Inbox:
    """Resolve URL slug → Inbox row. Single source of truth for whether
    a `/<inbox_name>/...` URL is valid."""
    inbox = _find_inbox(session, name)
    if inbox is None:
        abort(404)
    return inbox


# Plausible bounds for an inbox archive: lkml itself goes back to ~1995.
# Outside this range a year URL is almost certainly user error / scraper
# noise; 404 is the right response.
_MIN_ARCHIVE_YEAR = 1995


def _max_archive_year() -> int:
    return datetime.now(UTC).year + 1


def _year_in_range(year: int) -> bool:
    return _MIN_ARCHIVE_YEAR <= year <= _max_archive_year()


def _month_in_range(year: int, month: int) -> bool:
    """Whether `/<inbox>/<year>/<month>/` is a page. The month route and
    the 404 page's month link both ask this, so they cannot disagree."""
    return _year_in_range(year) and 1 <= month <= 12


def _month_path(inbox_name: str, year: int, month: int) -> str:
    """Site-relative URL of a month archive: four-digit year, two-digit
    month, the spelling every canonical and sitemap uses. `url_for` would
    drop the zero (`/2026/9/`), which is a duplicate-URL signal."""
    return f"/{inbox_name}/{year:04d}/{month:02d}/"


def _abort_404_if_url_date_mismatches(article: Article, year: int, month: int) -> None:
    """The URL date is part of the message's identity, not navigation
    state, so a mismatched URL must 404 rather than redirect. The one
    exception, a wrong inbox with the right date, lives in the message
    route (#648). Bumps
    the contract from a "fuzzy lookup" to "exact identity match" so
    a URL is either fully resolvable or fully invalid, important for
    the age-at-a-glance property in browser history and shared links.
    Used by the message route and the attachment routes; one helper
    keeps the rule one-place."""
    if article.date is None or year != article.date.year or month != article.date.month:
        abort(404)


def _abort_404_unless_linked(session: Session, inbox: Inbox, article_id: int) -> None:
    """404 unless the article is linked to this inbox.

    A cross-post has one `article_lists` row per inbox, so the article
    existing is not enough: every route under `/<inbox>/` that names an
    article by id asks this, and one helper keeps it one rule. The
    message route deliberately does not call it, because a wrong inbox
    there redirects to the right one instead of 404ing (#648).
    """
    linked = session.execute(
        select(ArticleList.article_id).where(
            ArticleList.article_id == article_id,
            ArticleList.inbox_id == inbox.id,
        )
    ).scalar_one_or_none()
    if linked is None:
        abort(404)


def _not_modified(etag: str) -> Response | None:
    """A 304 carrying `etag` when the request already holds it, else None.

    Weak comparison, as RFC 9110 requires for If-None-Match.
    """
    if request.if_none_match.contains_weak(etag):
        response = Response(status=304)
        response.set_etag(etag)
        return response
    return None


def _site_base() -> str:
    """Return the absolute base URL for emitted links, no trailing slash.

    Prefers the explicit `SITE_BASE_URL` setting when set; that's the
    deterministic override for production where ProxyFix may or may
    not be wired correctly across the Tailscale Funnel + Caddy chain.
    Falls back to `request.url_root` for local-dev and any deployment
    that doesn't supply the override; if `X-Forwarded-Proto: https` is
    present but ProxyFix didn't translate it (wrong hop count, header
    not in the trusted set), we still upgrade the scheme. Otherwise
    canonical / og:url / og:image / JSON-LD URLs split between http and
    https on the same page when only one of those signals is wired.

    Memoised on `flask.g` so a message-page render calling this from
    the context processor, the route body, and the JSON-LD helpers
    doesn't repeat the settings / header lookups per call. Bypasses
    memoisation when no request context (CLI render-path tests, etc.).
    """
    from flask import has_request_context

    if has_request_context():
        cached: str | None = getattr(g, "_mimir_site_base", None)
        if cached is not None:
            return cached
    if settings.site_base_url:
        base = settings.site_base_url.rstrip("/")
    else:
        base = request.url_root.rstrip("/")
        # Gate the scheme upgrade on `request.is_secure` rather than
        # the raw `X-Forwarded-Proto` header so the trust matches the
        # `TRUSTED_PROXY_HOPS` posture. With ProxyFix wired, is_secure
        # picks up the trusted forwarded scheme; with ProxyFix off
        # (the default), a forged header can no longer flip og:url to
        # `https://` on an HTTP-only deploy.
        if request.is_secure and base.startswith("http://"):
            base = "https://" + base[len("http://") :]
    if has_request_context():
        g._mimir_site_base = base
    return base


def _msg_url(article: Article, inbox_name: str) -> str:
    """Build the canonical /<list>/YYYY/MM/<id> URL for an Article in
    `inbox_name`. With cross-posts, the same article can render at
    multiple URLs (one per inbox it's linked to); the caller picks
    based on context (the URL's inbox)."""
    return _msg_path(article.id, article.date, inbox_name)


def _msg_path(article_id: int, date, inbox_name: str) -> str:
    """The `(id, date)` form of `_msg_url`, for callers that have rows
    rather than Articles. Every message-URL spelling in the codebase
    resolves here, so there is one place that decides how a year and a
    month are written into a path."""
    if date is not None:
        return f"/{inbox_name}/{date.year}/{date.month:02d}/{article_id}"
    return f"/{inbox_name}/0000/00/{article_id}"


def thread_page_url(article_id: int, date, inbox_name: str, page: int = 1) -> str:
    """One page of a thread view, from a root's `(id, date)` rather than
    an Article.

    Exists because the sitemap does not have Article objects: it works
    from `(id, date)` rows and used to hand-build the same path with its
    own f-string. That made the sitemap's `<loc>` and the page's own
    canonical two parallel implementations of one URL, which agreed only
    because both happened to spell the year unpadded and the month
    `:02d`. Nothing forced them to, and the route accepts BOTH
    spellings, so a change to either would have gone unnoticed while
    every advertised URL disagreed with the canonical of the page it
    points at, i.e. exactly the duplicate-URL signal the canonical
    exists to prevent (CONTEXT.md "Emitter and acceptor must share one
    validity rule").

    Page 1 has no suffix: `/t` and `/t/1` are the same page, and `/t` is
    the spelling every other surface uses.
    """
    path = _msg_path(article_id, date, inbox_name) + "/t"
    return path if page <= 1 else f"{path}/{page}"


# The suffix of every Markdown page URL (#884). The route rules and
# `markdown_path` both spell it from here, so a `.md` link and the rule
# that serves it cannot drift apart.
MD_SUFFIX = ".md"


def markdown_path(path: str) -> str:
    """The Markdown form of a message or thread-page path.

    Takes the output of `_msg_url` / `thread_page_url` rather than
    rebuilding one from parts, so the `.md` URL inherits their one
    spelling of the year and month. `url_for` would write the month
    unpadded: a second spelling of the same page."""
    return path + MD_SUFFIX


def _markdown_response(body: str, etag: str, canonical_url: str | None) -> Response:
    """A rendered Markdown page with its own validator and a canonical
    header naming the HTML page's own canonical, the very value
    base.html prints. None when the HTML page prints none (noindex)."""
    response = Response(body, mimetype="text/markdown")
    response.set_etag(etag)
    if canonical_url is not None:
        response.headers["Link"] = f'<{canonical_url}>; rel="canonical"'
    return response


def attachment_path(article: Article, inbox_name: str, n: int) -> str:
    """The download URL of a message's `n`th attachment, for every page
    that links one, so no template spells it by hand."""
    return f"{_msg_url(article, inbox_name)}/attachment/{n}"


def _canonical_inbox_name(
    article: Article,
    links: list[tuple[int, str]],
) -> str | None:
    """Pick the canonical inbox name for `article` from the list of
    `(inbox_id, inbox_name)` tuples it's linked to. Uses
    `article.canonical_inbox_id` when set; falls back to the
    alphabetically-first link with `Settings.canonical_demoted_inboxes`
    sorted to the back (so a cross-post to lkml + a topical list
    canonicalises to the topical list even before auto-promotion
    populates `canonical_inbox_id`). Stable across renders so the
    SEO signal doesn't flicker between equivalent cross-posts.
    Returns None only when `links` is empty (a corrupt row; should
    never happen given FK cascades)."""
    return fallback_canonical_name(article.canonical_inbox_id, links)


def _year_decade_groups(first_year: int, last_year: int) -> list[tuple[int, list[int]]]:
    """Group `[first_year, last_year]` into decade buckets, newest first.

    Returns a list like `[(2020, [2026, 2025, 2024, ...]), (2010, [2019,
    ..., 2010]), ...]`. Each inner list is descending. Drives the year-
    browse footer on the inbox dashboard; reads better than a flat 30-
    item row on narrow viewports.
    """
    if last_year < first_year:
        return []
    groups: dict[int, list[int]] = {}
    for year in range(last_year, first_year - 1, -1):
        decade = (year // 10) * 10
        groups.setdefault(decade, []).append(year)
    return sorted(groups.items(), key=lambda kv: kv[0], reverse=True)


def _canonical_url_for(
    article: Article,
    links: list[tuple[int, str]],
    base: str = "",
) -> str | None:
    """Compose the full canonical URL for `article` using `links`
    (list of `(inbox_id, inbox_name)`). Returns None when no inbox
    can be resolved."""
    inbox_name = _canonical_inbox_name(article, links)
    if inbox_name is None:
        return None
    return base + _msg_url(article, inbox_name)


def _series_diff_url(
    to_winner: Article | None,
    series_key: str,
    from_version: str,
    to_version: str,
    pos: int | None,
    *,
    head_id: int | None,
    fallback_inbox: str,
    base: str = "",
) -> str:
    """The one spelling of an inter-revision diff URL: the revision
    panel links to it and the diff page names it as its own canonical,
    so the two are byte-identical (CONTEXT.md "Emitter and acceptor
    must share one validity rule").

    The diff renders under any inbox name, so the page needs one to
    nominate. It is the canonical inbox of the patch of the `to` slot
    (`to_winner`, `patch_series.slot_rank` over every article at
    `(series_key, to_version, pos)`), chosen by `_canonical_inbox_name`
    like every other page. The slot, not the article being viewed,
    decides: a resend viewed from the panel and the route must agree.
    `fallback_inbox` covers an empty slot (`to_winner` None, a position
    still awaiting backfill). `pos` of None or 0
    is the cover letter and is spelled `cover`.

    `head_id` is the series head (#816), spelled `s=` and omitted when
    NULL, so a link to a key's first series is the same bytes it was
    before heads existed. Required, so no caller can drop it.
    """
    inbox_name = None
    if to_winner is not None:
        inbox_name = _canonical_inbox_name(
            to_winner, [(al.inbox_id, al.inbox.name) for al in to_winner.lists]
        )
    return _spell_series_diff_url(
        inbox_name or fallback_inbox,
        series_key,
        from_version,
        to_version,
        pos,
        head_id=head_id,
        base=base,
    )


def _spell_series_diff_url(
    inbox_name: str,
    series_key: str,
    from_version: str,
    to_version: str,
    pos: int | None,
    *,
    head_id: int | None,
    base: str = "",
) -> str:
    """The spelling half of `_series_diff_url`, for callers that already
    know the inbox and head."""
    params = {
        "from": from_version,
        "to": to_version,
        "pos": "cover" if pos in (None, 0) else str(pos),
    }
    if head_id is not None:
        params["s"] = str(head_id)
    query = urlencode(params)
    return f"{base}/{inbox_name}/series/{series_key}/diff?{query}"


def _canonical_inbox_names_for(
    session: Session,
    article_ids: list[int],
) -> dict[int, str]:
    """Resolve article_id → canonical inbox name for a batch.

    Delegates the rule to `mimir.canonical.fallback_canonical_name`
    rather than re-deriving it. That matters: the rule is "use
    `canonical_inbox_id` when set AND PRESENT IN LINKS, else the
    alphabetically-first linked inbox with demoted names at the back",
    and this function used to drop the present-in-links half. It is not
    a hypothetical difference. `canonical_inbox_id` is assigned at
    ingest by matching To:/Cc: list addresses against every inbox that
    has a `list_address`, with nothing requiring the article to be
    linked to that inbox, so a message archived only in lkml but
    addressed to a topical list carries that list's id and no row
    there. Resolving to it yields a URL that 404s.

    Two queries regardless of batch size.
    """
    if not article_ids:
        return {}
    canonical_ids = {
        art_id: canon_id
        for art_id, canon_id in session.execute(
            select(Article.id, Article.canonical_inbox_id).where(
                Article.id.in_(article_ids)
            )
        ).all()
    }
    links_by_article: dict[int, list[tuple[int, str]]] = {}
    for art_id, ix_id, name in session.execute(
        select(ArticleList.article_id, Inbox.id, Inbox.name)
        .join(Inbox, Inbox.id == ArticleList.inbox_id)
        .where(ArticleList.article_id.in_(article_ids))
    ).all():
        links_by_article.setdefault(art_id, []).append((ix_id, name))

    out: dict[int, str] = {}
    for art_id in article_ids:
        name = fallback_canonical_name(
            canonical_ids.get(art_id), links_by_article.get(art_id, [])
        )
        if name is not None:
            out[art_id] = name
    return out


@dataclass(frozen=True)
class CanonicalDestination:
    url: str
    inbox_name: str
    page: int | None = None


def _advertised_urls_for(
    session: Session, articles: list[Article], base: str = ""
) -> dict[int, str]:
    return {
        aid: destination.url
        for aid, destination in _canonical_destinations_for(
            session, articles, base
        ).items()
    }


def _canonical_destinations_for(
    session: Session,
    articles: list[Article],
    base: str = "",
) -> dict[int, CanonicalDestination]:
    """Resolve the message canonical and advertised URL with one predicate.

    A rankable thread in the article's canonical inbox names its containing
    page. Incomplete or missing roots retain the plain message URL. Root
    validity is inbox-scoped, including when a thread is cross-posted.
    Canonical selection, materialisation and page ranks are batched.
    """
    if not articles:
        return {}
    by_id = {a.id: a for a in articles}
    root = aliased(Article, name="canonical_root")
    memberships: dict[int, list] = {}
    for row in session.execute(
        select(
            Article.id.label("article_id"),
            Article.canonical_inbox_id,
            Inbox.id.label("inbox_id"),
            Inbox.name,
            root.id.label("root_id"),
            root.date.label("root_date"),
        )
        .select_from(Article)
        .join(ArticleList, ArticleList.article_id == Article.id)
        .join(Inbox, Inbox.id == ArticleList.inbox_id)
        .outerjoin(root, root.id == ArticleList.thread_root_id)
        .where(Article.id.in_(by_id))
    ):
        memberships.setdefault(row.article_id, []).append(row)

    canonical_rows = {}
    roots_by_inbox: dict[int, set[int]] = {}
    for art_id, rows in memberships.items():
        # Elect from every membership before inspecting its root. Filtering
        # missing roots first would silently choose a different canonical inbox.
        name = fallback_canonical_name(
            rows[0].canonical_inbox_id, [(r.inbox_id, r.name) for r in rows]
        )
        row = next(r for r in rows if r.name == name)
        canonical_rows[art_id] = row
        if row.root_id is not None:
            roots_by_inbox.setdefault(row.inbox_id, set()).add(row.root_id)

    # A root can be healthy in one inbox and incomplete in another.
    # Keep the validity decision scoped to the same pair as the thread view.
    unrankable = {
        (inbox_id, root_id)
        for inbox_id, roots in roots_by_inbox.items()
        for root_id in unmaterialised_roots(session, inbox_id, list(roots))
    }
    targets = [
        (row.inbox_id, row.root_id, by_id[art_id])
        for art_id, row in canonical_rows.items()
        if row.root_id is not None
        and row.root_date is not None
        and (row.inbox_id, row.root_id) not in unrankable
        and by_id[art_id].date is not None
    ]
    pages = thread_pages_of(session, targets, settings.thread_view_render_cap)
    out = {
        art_id: CanonicalDestination(base + _msg_url(by_id[art_id], row.name), row.name)
        for art_id, row in canonical_rows.items()
        if by_id[art_id].date is not None
    }
    for inbox_id, root_id, article in targets:
        row = canonical_rows[article.id]
        page = pages[inbox_id, article.id]
        out[article.id] = CanonicalDestination(
            base + thread_page_url(root_id, row.root_date, row.name, page),
            row.name,
            page,
        )
    return out


def listing_options(args, *, paging=False):
    """Accept the same listing options emitted by listing_url."""
    from mimir.listings import FILTERS

    selected = args.get("filter", "all")
    raw = args.get("page", "1")
    if (
        selected not in FILTERS
        or not raw.isascii()
        or not raw.isdecimal()
        or len(raw) > 9
    ):
        abort(404)
    page = int(raw)
    if page < 1 or (not paging and page != 1):
        abort(404)
    return selected, page


def listing_url(path: str, selected="all", page=1):
    """Build only option combinations the listing routes accept."""
    listing_options({"filter": selected, "page": str(page)}, paging=True)
    params = {}
    if selected != "all":
        params["filter"] = selected
    if page != 1:
        params["page"] = page
    return path + ("?" + urlencode(params) if params else "")
