"""Per-request hooks (timer, request-id mint, JSON access log,
Cache-Control + security headers) and the one app-context processor
that injects site-wide template globals.

`_CACHE_CONTROL_BY_ENDPOINT` is the per-endpoint cache rule table the
`_add_cache_headers` after-request hook applies; `_SECURITY_HEADERS`
is the defense-in-depth set every response gets.

`before_app_request` / `after_app_request` (not the blueprint-scoped
forms) so unmatched-route 404s still go through the same hooks; the
audit (2026-05-15) flagged that blueprint-scoped hooks let those
404s bypass security headers and the structured log.
"""

import json
import logging
import secrets
import time
from datetime import UTC, datetime
from urllib.parse import unquote, urlsplit

from flask import Response, g, request
from werkzeug.routing import RequestRedirect

from mimir.config import settings
from mimir.web._blueprint import bp_web
from mimir.web.crawler_budget import EXEMPT_ENDPOINTS, CrawlerBudget
from mimir.web.routes.static_meta import OG_IMAGE_ALT
from mimir.web.traffic_gate import (
    DENIED,
    REFUNDED_REDIRECT_ENDPOINTS,
    REFUSED,
    TrafficGate,
)
from mimir.web.urls import _site_base


@bp_web.app_context_processor
def _inject_template_globals() -> dict:
    """Globals every template may read. `current_inbox` is set per-view
    (None on the meta-index `/`). `site_name` is the configurable brand;
    "mimir" stays as the page generator.

    `default_canonical_url` is the https-safe fallback for og:url on
    routes that don't pin their own canonical (search, daily, year,
    month, author …). Built from `_site_base()` so SITE_BASE_URL
    forces correctness even when ProxyFix isn't in scope.
    """
    from flask import has_request_context

    from mimir import __version__ as mimir_version

    site_base = ""
    default_canonical = ""
    if has_request_context():
        site_base = _site_base()
        default_canonical = site_base + request.path
    return {
        "site_name": settings.site_name,
        "mimir_version": mimir_version,
        "site_base": site_base,
        "default_canonical_url": default_canonical,
        "og_image_alt": OG_IMAGE_ALT,
        # `noindex` is True on error pages so base.html suppresses
        # the canonical link + emits a `<meta name="robots"
        # content="noindex">` (a canonical pointing at the error URL
        # would tell search engines "this 404 is authoritative,"
        # which is exactly the wrong signal). Default False keeps
        # every other route's canonical contract unchanged.
        "noindex": False,
    }


# Cache-Control per endpoint. Lets edge caches (Cloudflare, an nginx in
# front, the browser) absorb scraper traffic on the high-volume endpoints
# without pinning stale content for too long. Attachments are
# byte-stable per (message_id, n), so they're cached aggressively;
# listings are cached briefly so new messages don't take more than ~1
# minute to surface; pagination and 404s/redirects skip caching.
_CACHE_CONTROL_BY_ENDPOINT = {
    "web.index": "public, max-age=300",
    # The directories set a body-digest ETag (#1289), so revalidate.
    "web.inboxes_page": "public, no-cache",
    "web.subsystem_directory": "public, no-cache",
    "web.maintainer_directory": "public, no-cache",
    "web.release_history_index": "public, max-age=300",
    "web.release_history_detail": "public, max-age=300",
    # The route sets a body-digest ETag (#1287), so revalidate every time.
    "web.inbox_dashboard": "public, no-cache",
    "web.daily_today": "public, max-age=60",
    "web.daily_yesterday": "public, max-age=600",
    "web.threads_since_view": "public, max-age=600",
    # The route sets a body-digest ETag, so revalidate every time (#1286).
    "web.subsystem_dashboard": "public, no-cache",
    "web.subsystem_index": "public, max-age=600",
    "web.year_archive": "public, max-age=600",
    "web.month_archive": "public, max-age=600",
    "web.search": "public, max-age=300",
    "web.author_view": "public, max-age=300",
    "web.reviewer_view": "public, max-age=600",
    # /robots.txt is now operator-tunable at runtime (see
    # `admin robots`). Keep the edge cache short so an
    # `admin robots add GPTBot --disallow /` propagates within
    # minutes rather than a day. Matches the sitemap.xml cadence
    # for the same reason (the underlying state is mutable).
    "web.robots_txt": "public, max-age=300",
    # Restates robots.txt's Content-Signal, so the same short window.
    "web.llms_txt": "public, max-age=300",
    "web.security_txt": "public, max-age=3600",
    "web.privacy": "public, max-age=3600",
    "web.favicon_svg": "public, max-age=604800",
    "web.favicon_ico": "public, max-age=604800",
    "web.apple_touch_icon": "public, max-age=604800",
    "web.og_image_png": "public, max-age=604800",
    "web.sitemap": "public, max-age=300",
    "web.meta_sitemap": "public, max-age=300",
    "web.inbox_sitemap": "public, max-age=300",
    # Archive month/year pages are computed on demand, so shield them
    # at the edge just like the warmed sitemap surfaces.
    "web.archive_sitemap": "public, max-age=300",
    "web.maintainers_sitemap": "public, max-age=300",
    # Profiles follow MAINTAINERS, review trailers and hourly warmed activity.
    # The route sets a body-digest ETag, so revalidate every time.
    "web.maintainer_view": "public, no-cache",
    "web.message_id_lookup": "public, max-age=3600",
    "web.message_id_lookup_alias": "public, max-age=3600",
    "web.message_id_lookup_all_alias": "public, max-age=3600",
    "web.message_id_lookup_form": "public, max-age=3600",
    "web.message_id_lookup_inbox": "public, max-age=3600",
    # web.message uses ETag-based conditional revalidation (set inside
    # the route handler). `no-cache` directs browsers + edges to ALWAYS
    # revalidate via If-None-Match before reusing a cached body; matched
    # ETags resolve as 304 with no body, so the bandwidth cost is small
    # while the within-window stale-after-deploy problem (a code change
    # leaving cached pages mis-rendered up to max-age) goes away.
    "web.message": "public, no-cache",
    # Same ETag-revalidation posture as web.message, and the payoff is
    # larger here: a 304 skips up to `thread_view_render_cap` git blob
    # fetches and parses, which is the whole cost of this page.
    "web.thread_view": "public, no-cache",
    # The Markdown forms (#884) carry their own ETag on the same
    # content inputs, so the same posture.
    "web.message_md": "public, no-cache",
    "web.thread_view_md": "public, no-cache",
    # The thread view's "more lines" fragment: ETag-validated in the
    # route, so revalidate every time.
    "web.api_message_body": "public, no-cache",
    # The thread page's per-patch related list (#989): no validator, so a
    # short max-age matching its 300 s cache.
    "web.api_related_patches": "public, max-age=300",
    # Independent per-message details, with live derived state (#990).
    "web.api_message_metadata": "no-store",
    # Same ETag-revalidation posture: the validator moves with each
    # linux-next or Linus walk.
    "web.merge_window_page": "public, no-cache",
    "web.merge_window_subsystem": "public, no-cache",
    "web.attachment_download": "public, max-age=3600, immutable",
    "web.attachment_preview": "public, max-age=3600, immutable",
}


# Defense-in-depth response headers. Applied to every response so 404s
# and error pages also get them.
#
# CSP: HTML escaping is correct, but a CSP narrows the blast radius of
#   any future bug. Scripts and styles are served from this origin only.
#   `style-src` no longer carries `'unsafe-inline'`: every inline
#   `<style>` block moved to `mimir/static/css/mimir.css` under #228,
#   and every per-element `style="..."` attribute moved to a CSS class
#   in the security pass (the thread-tree depth ladder is enumerated
#   as `data-depth="N"` rules so a dynamic value still works). Any
#   regression that re-introduces inline styles will fail to render
#   instead of silently widening the attack surface.
#   Vendored HTMX and Pico assets need no third-party allowance. Keep
#   `script-src` and `style-src` at 'self' when updating their versions.
#   Pygments is configured `noclasses=False` (both inline-renderer in
#   `mimir/rendering/diff.py` and attachment-preview in
#   `mimir/web/routes/attachments.py`) so it emits class names, not
#   inline `style="color:..."`.
# Permissions-Policy: deny every powerful feature mimir doesn't use,
#   the page is a read-only archive browser, none of the listed
#   features have a legitimate use case here. Empty allowlist `()`
#   on every directive means "deny in both this document and any
#   embedded subframe."
# Referrer-Policy: don't leak full URLs (which include Message-IDs and
#   inbox names) to outbound links.
# X-Content-Type-Options: forces browsers to honor the Content-Type we
#   send rather than sniffing.
# X-Frame-Options: trivial anti-clickjacking. mimir has no embed use
#   case.
_SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; "
        "style-src 'self'; "
        "script-src 'self'; "
        "img-src 'self' data:; "
        "frame-ancestors 'none'; "
        "base-uri 'self'"
    ),
    "Permissions-Policy": (
        "accelerometer=(), "
        "ambient-light-sensor=(), "
        "autoplay=(), "
        "battery=(), "
        "camera=(), "
        "display-capture=(), "
        "document-domain=(), "
        "encrypted-media=(), "
        "fullscreen=(), "
        "geolocation=(), "
        "gyroscope=(), "
        "keyboard-map=(), "
        "magnetometer=(), "
        "microphone=(), "
        "midi=(), "
        "payment=(), "
        "picture-in-picture=(), "
        "publickey-credentials-get=(), "
        "screen-wake-lock=(), "
        "sync-xhr=(), "
        "usb=(), "
        "web-share=(), "
        "xr-spatial-tracking=()"
    ),
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
}


# One JSON object per request to stdout. Doesn't propagate to root,
# so it doesn't double-log via app.logger if anyone reconfigures it.
_request_logger = logging.getLogger("mimir.request")
_request_logger.propagate = False
if not _request_logger.handlers:
    _h = logging.StreamHandler()
    _h.setFormatter(logging.Formatter("%(message)s"))
    _request_logger.addHandler(_h)
    _request_logger.setLevel(logging.INFO)


@bp_web.before_app_request
def _start_request_timer():
    # `before_app_request` (not `before_request`) so this fires for
    # EVERY request the app handles, not just routes that matched
    # this blueprint. A URL with no matching pattern (Flask's
    # built-in 404) still needs `g._request_id` populated for the
    # access-log line and for `_add_cache_headers` to set
    # `X-Request-Id` on the response. The audit (2026-05-15) flagged
    # the blueprint-scoped form as letting unmatched-route 404s
    # bypass security headers, cache rules, and the structured log.
    g._request_t0 = time.perf_counter()
    # Honor an upstream-supplied request id (typical reverse-proxy
    # pattern) so multi-hop traces stay correlatable; otherwise mint
    # a fresh short id.
    g._request_id = request.headers.get("X-Request-Id") or secrets.token_hex(8)


# Built once per worker process; every budget defaults to 0 (off).
_crawler_gate = CrawlerBudget.from_settings(settings)
# Off unless TRAFFIC_RULES_ENABLED; reads its rules from the database.
_traffic_gate = TrafficGate.from_settings(settings)


def _refusal(status: int, text: str, retry_after: int | None = None) -> Response:
    headers = {"Cache-Control": "no-store"}
    if retry_after is not None:
        headers["Retry-After"] = str(retry_after)
    return Response(text, status=status, mimetype="text/plain", headers=headers)


@bp_web.before_app_request
def _crawler_budget_gate():
    """Registered after `_start_request_timer` on purpose: a refused
    request still gets a request id and an access-log line. A refusal is
    built without touching the database or rendering anything (#761); the
    traffic gate's rule refresh, one small SELECT per worker every
    TRAFFIC_RULES_REFRESH_SEC, is its only database read.
    `no-store` keeps a CDN from serving it to readers; `_add_cache_headers`
    only rewrites Cache-Control on 200/301/302/304, so it stays."""
    if request.endpoint in EXEMPT_ENDPOINTS:
        return None
    h = request.headers
    ua = h.get("User-Agent")
    # One tuple for both calls: owns() and check() must judge the same
    # headers, or a request could be charged by both gates or by neither.
    seen = (ua, h.get("Sec-Fetch-Site"), h.get("Referer"), h.get("Sec-CH-UA-Platform"))
    if _crawler_gate.check(*seen) is not None:
        return _refusal(429, "Too Many Requests\n", _crawler_gate.retry_after_sec)
    # A declared crawler (budget on or off) and the header bucket's cases
    # answer to the crawler gate only; request classes take the rest.
    if not _traffic_gate.enabled or _crawler_gate.owns(*seen):
        return None
    # latin-1 maps the raw bytes one to one, as the access line does, so a
    # Referer's query compares byte for byte.
    query = request.query_string.decode("latin-1")
    verdict = _traffic_gate.check(ua, h, request.path, query, request.endpoint)
    if verdict is None:
        return None
    g._traffic_matched, action = verdict
    g._traffic_rule = g._traffic_matched.name
    g._traffic_action = action
    if action == DENIED:
        return _refusal(403, "Forbidden\n")
    if action == REFUSED:
        return _refusal(429, "Too Many Requests\n", _crawler_gate.retry_after_sec)
    return None


@bp_web.after_app_request
def _refund_permanent_redirect(response):
    """The gate charges before the view runs, so it cannot know the answer
    will be a redirect; REFUNDED_REDIRECT_ENDPOINTS says which ones give the
    token back, and so do the router's own 308s (a missing trailing slash,
    or a doubled slash folded by `merge_slashes`): Werkzeug raises them
    before any view runs (so `request.endpoint` is None), and they read
    nothing. A refused or denied request never gets here as a redirect
    (it is the 429 or 403 itself), and `refund` ignores a rule that was
    not budgeting when it matched."""
    if (
        response.status_code in (301, 308)
        and (
            request.endpoint in REFUNDED_REDIRECT_ENDPOINTS
            or isinstance(request.routing_exception, RequestRedirect)
        )
        and g.get("_traffic_matched") is not None
    ):
        _traffic_gate.refund(g._traffic_matched)
    return response


@bp_web.after_app_request
def _add_cache_headers(response):
    # 200 OK and 301/302 redirects (Message-ID lookup) are cacheable;
    # 304 Not Modified (web.message conditional revalidation) must
    # carry the same Cache-Control as the would-be 200 per RFC 7232
    # so the client knows when to revalidate again. 4xx/5xx skip,
    # error responses shouldn't be pinned in upstream caches.
    if response.status_code in (200, 301, 302, 304):
        rule = _CACHE_CONTROL_BY_ENDPOINT.get(request.endpoint)
        # A route's own `no-store` is never weakened: the fragments' 301 to
        # the message page (#1302) must not be cached, or the browser would
        # also redirect the page's htmx fetch of the same URL.
        if rule and "no-store" not in response.headers.get("Cache-Control", ""):
            response.headers["Cache-Control"] = rule
    # These routes return a partial under `HX-Request: true`
    # and the full page otherwise. Without Vary, caches (browser
    # bfcache, Cloudflare, Chrome's prerender cache for sites with
    # speculation rules) can serve a full-page response to an HTMX
    # request, which then swaps the entire <body>'s children into the
    # target and visibly duplicates the page chrome, or the reverse:
    # a bare fragment rendered as a page.
    #
    # `web.thread_view` was MISSING here when it gained its HTMX path
    # in 3.8.0, while two comments in that route asserted this header
    # was being set for it. Divergent ETags rescue any cache that
    # revalidates, which is why nothing failed; the exact cases
    # enumerated above are the ones that do not revalidate.
    if request.endpoint in (
        "web.message",
        "web.thread_view",
        "web.merge_window_subsystem",
    ):
        response.headers["Vary"] = "HX-Request"
    for k, v in _SECURITY_HEADERS.items():
        response.headers.setdefault(k, v)
    # HSTS only when we know the request came in over HTTPS. We gate
    # on `request.is_secure` rather than the raw `X-Forwarded-Proto`
    # header so the trust is consistent with `TRUSTED_PROXY_HOPS`:
    # with ProxyFix wired up, `is_secure` honours the trusted
    # forwarded header; with it unwired (the default), `is_secure`
    # falls back to the actual connection scheme and a forged header
    # can't pin HSTS into a casual browser cache. An http://localhost
    # dev session stays HSTS-less; the production path through Caddy
    # (with ProxyFix=2) sets is_secure True and gets the header.
    # `preload` opts the site into the browser-bundled HSTS preload
    # list once submitted via hstspreload.org; submission is a one-way
    # door (un-preloading takes months), and the site is HTTPS-only
    # via Caddy + Tailscale Funnel so the commitment is consistent
    # with the current posture. The directive alone doesn't auto-
    # submit; it signals readiness.
    if request.is_secure:
        response.headers.setdefault(
            "Strict-Transport-Security",
            "max-age=31536000; includeSubDomains; preload",
        )
    response.headers.setdefault("X-Request-Id", getattr(g, "_request_id", "-"))
    return response


def _is_search_path(path: str) -> bool:
    # Routing errors have no endpoint; keep their search terms private too.
    return path.rstrip("/").endswith("/search")


@bp_web.after_app_request
def _log_request(response):
    """Emit one JSON-line access record per request. Runs after the
    cache + security headers are set so duration covers the full
    response-build path."""
    # Balancer and container probes outnumbered all other requests in
    # production (2026-11-06, #1110), and a passing one says nothing. A
    # failing one is the line an incident needs, so it stays.
    if request.endpoint == "web.healthz" and response.status_code == 200:
        return response
    search = request.endpoint == "web.search" or _is_search_path(request.path)
    referrer = request.referrer
    if referrer:
        try:
            parsed = urlsplit(referrer)
            if _is_search_path(unquote(parsed.path)):
                referrer = parsed._replace(query="", fragment="").geturl()
        except ValueError:
            referrer = None
    t0 = getattr(g, "_request_t0", None)
    duration_ms = round((time.perf_counter() - t0) * 1000, 1) if t0 else None
    _request_logger.info(
        json.dumps(
            {
                "ts": datetime.now(UTC).isoformat(timespec="milliseconds"),
                "request_id": getattr(g, "_request_id", None),
                "method": request.method,
                "path": request.path,
                "query": None
                if search
                else request.query_string.decode("latin-1") or None,
                "status": response.status_code,
                "duration_ms": duration_ms,
                "remote": request.remote_addr,
                # Read the header directly: Werkzeug's request.user_agent is a
                # UserAgent wrapper whose __bool__ depends on the bundled UA
                # parser detecting a known browser, which makes legitimate
                # values like "curl/8.20.0", and, with this Werkzeug, plain
                # Firefox, evaluate falsy and silently turn into null. The
                # raw header is what we actually want to log.
                "ua": request.headers.get("User-Agent"),
                "referrer": referrer,
                "sec_fetch_mode": request.headers.get("Sec-Fetch-Mode"),
                "sec_fetch_site": request.headers.get("Sec-Fetch-Site"),
                "sec_fetch_dest": request.headers.get("Sec-Fetch-Dest"),
                "sec_fetch_user": request.headers.get("Sec-Fetch-User"),
                "sec_ch_ua": request.headers.get("Sec-CH-UA"),
                "sec_ch_ua_mobile": request.headers.get("Sec-CH-UA-Mobile"),
                "sec_ch_ua_platform": request.headers.get("Sec-CH-UA-Platform"),
                "accept": request.headers.get("Accept"),
                "accept_language": request.headers.get("Accept-Language"),
                "hx_request": request.headers.get("HX-Request"),
                "purpose": request.headers.get("Purpose"),
                "sec_purpose": request.headers.get("Sec-Purpose"),
                # Observed header, not independently verified IP metadata.
                "country": request.headers.get("CF-IPCountry"),
                # The request class that matched, and what the gate did.
                "rule": getattr(g, "_traffic_rule", None),
                "rule_action": getattr(g, "_traffic_action", None),
                # Never consume a stream to calculate its size. HEAD and
                # bodyless statuses transmit no body despite Content-Length.
                "response_bytes": 0
                if request.method == "HEAD"
                or 100 <= response.status_code < 200
                or response.status_code in (204, 304)
                else response.content_length,
            }
        )
    )
    return response
