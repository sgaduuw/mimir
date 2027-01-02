"""Apply operator-defined request classes (`traffic_rules` rows) to
requests that present as browsers.

The crawler budget keys on a declared User-Agent, and a per-address limit
cannot see a crawl spread over thousands of addresses. Such a crawl still
tends to send one fixed header shape, so a rule names that shape and the
gate observes, caps (429) or refuses (403) the whole class, host-wide.

Each worker keeps a compiled copy of the rules and re-reads the table
every `TRAFFIC_RULES_REFRESH_SEC`; a failed read keeps the last good set.
Budget buckets live in one shared file with `traffic_rules.SLOTS` fixed
slots, so rules come and go without the layout changing. Each slot sits
beside an owner tag (rule id, created_at): the first worker to see a new
owner fills the bucket, and a worker whose copy names the old owner
charges nothing until it re-reads, so a reused slot inherits no debt.
"""

import hashlib
import logging
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import SplitResult, unquote, urlsplit

from mimir.config import Settings
from mimir.traffic_rules import SLOTS, rule_state
from mimir.web.crawler_budget import (
    _HEADER,
    _SLOT,
    _Bucket,
    _Shared,
    shared_file_path,
)

logger = logging.getLogger(__name__)

# What the gate did, as logged in the access line's `rule_action`.
OBSERVED, ADMITTED, REFUSED, DENIED = "observed", "admitted", "refused", "denied"

# Endpoints a browser on the front page may request, by name (as
# EXEMPT_ENDPOINTS): its links, its form, the icons in its <head>, and
# the front page itself. Each of those requests carries the bare origin
# as Referer, so `referrer=origin` must spare these and catch the rest. A
# test renders `/` and maps every URL it makes the browser request back
# to this set (or to EXEMPT_ENDPOINTS), so a new one fails the suite
# instead of budgeting real readers.
HOMEPAGE_LINK_ENDPOINTS = frozenset(
    {
        "web.index",
        "web.apple_touch_icon",
        "web.favicon_ico",
        "web.favicon_svg",
        "web.message_id_lookup_form",
        "web.inbox_dashboard",
        "web.inboxes_page",
        "web.maintainer_directory",
        "web.maintainer_view",
        "web.merge_window_page",
        "web.privacy",
        "web.release_history_detail",
        "web.release_history_index",
        "web.subsystem_dashboard",
        "web.subsystem_directory",
    }
)


# Endpoints whose permanent redirect gives the budget token back. A browser
# follows a redirect with the same headers, so the target matches the same
# rule and a one-token budget would refuse the page the admitted redirect
# pointed at. Listed by name rather than refunding every 301 or 308: each
# of these answers without reading the database, so a client that never
# follows still gets nothing for free. A redirect that looks something up
# (a Message-ID, a case-folded name, a wrong-inbox canonical) stays charged.
REFUNDED_REDIRECT_ENDPOINTS = frozenset(
    {
        "web.favicon_ico",
        "web.hyphen_date_redirect",
    }
)


@dataclass(frozen=True)
class _Rule:
    id: int
    name: str
    slot: int
    created_at: int
    enabled: bool
    disable_at: int | None
    mode: str
    per_minute: int | None
    ua_exact: frozenset[str] | None
    ua_contains: tuple[str, ...] | None
    accept_language: str | None
    sec_fetch_site: str | None
    sec_fetch_mode: str | None
    sec_fetch_dest: str | None
    referrer: str | None
    path_prefix: str | None
    path_not: str | None

    @classmethod
    def from_row(cls, row: Any) -> _Rule:
        return cls(
            id=row.id,
            name=row.name,
            slot=row.slot,
            created_at=row.created_at,
            enabled=row.enabled,
            disable_at=row.disable_at,
            mode=row.mode,
            per_minute=row.per_minute,
            ua_exact=frozenset(row.ua_exact) if row.ua_exact else None,
            ua_contains=tuple(row.ua_contains) if row.ua_contains else None,
            accept_language=row.accept_language,
            # Stored lowercase by validate_rule; headers are lowered below.
            sec_fetch_site=row.sec_fetch_site,
            sec_fetch_mode=row.sec_fetch_mode,
            sec_fetch_dest=row.sec_fetch_dest,
            referrer=row.referrer,
            path_prefix=row.path_prefix,
            path_not=row.path_not,
        )

    @property
    def owner(self) -> tuple[float, float]:
        # The slot's owner tag. AUTOINCREMENT ids are never reused, so a
        # removed rule's tag cannot reappear on a new one.
        return float(self.id), float(self.created_at)

    def matches(
        self,
        ua: str,
        h: Mapping[str, str],
        path: str,
        self_ref: bool = False,
        origin_ref: bool = False,
    ) -> bool:
        """Every set field must hold. Equality, `in` and `startswith`
        only: linear in the header length whatever a client sends."""
        if self.ua_exact is not None and ua not in self.ua_exact:
            return False
        # `in` is linear (CPython's two-way search), and gunicorn already
        # caps a header line at 8190 bytes, so no truncation is needed.
        if self.ua_contains is not None and not any(n in ua for n in self.ua_contains):
            return False
        if (
            self.accept_language is not None
            and h.get("Accept-Language") != self.accept_language
        ):
            return False
        for field, header in (
            (self.sec_fetch_site, "Sec-Fetch-Site"),
            (self.sec_fetch_mode, "Sec-Fetch-Mode"),
            (self.sec_fetch_dest, "Sec-Fetch-Dest"),
        ):
            if field is not None and (h.get(header) or "").lower() != field:
                return False
        if self.referrer == "self":
            if not self_ref:
                return False
        elif self.referrer == "origin":
            if not origin_ref:
                return False
        elif self.referrer is not None and (self.referrer == "present") != bool(
            h.get("Referer")
        ):
            return False
        if self.path_prefix is not None and not path.startswith(self.path_prefix):
            return False
        return not (self.path_not is not None and path.startswith(self.path_not))


def _site_referer(referer: str | None, site_host: str) -> SplitResult | None:
    """The Referer split, when it names this site (the host of
    SITE_BASE_URL, not the Host header, which the proxies in front
    decide); None for no Referer, no SITE_BASE_URL, an unparseable one or
    another host, so every rule built on it fails open."""
    if not referer or not site_host:
        return None
    try:
        ref = urlsplit(referer)
    except ValueError:
        return None
    return ref if ref.netloc.lower() == site_host else None


def _refers_to_itself(
    referer: str | None, site_host: str, path: str, query: str
) -> bool:
    """Whether the Referer names the requested page: this site's host, same
    path and query. `path` is Werkzeug's decoded `request.path` and the
    Referer arrives encoded, so it is unquoted the same way; `query` is
    the raw query string on both sides.

    The host is compared because browsers cut a cross-origin Referer to
    the bare origin by default, which reads as path "/" and so would class
    every outside link to the home page as a reload (`_site_referer`)."""
    ref = _site_referer(referer, site_host)
    return ref is not None and unquote(ref.path) == path and ref.query == query


def _refers_to_home(referer: str | None, site_host: str) -> bool:
    """Whether the Referer is exactly this site's front page: path empty or
    "/", no query. Whether the requested page is one the front page leads
    to is the caller's half (HOMEPAGE_LINK_ENDPOINTS)."""
    ref = _site_referer(referer, site_host)
    return ref is not None and ref.path in ("", "/") and not ref.query


def _tag(slot: int) -> int:
    """Byte offset of a slot's owner tag: bucket at 2i, tag at 2i+1."""
    return _HEADER.size + (2 * slot + 1) * _SLOT.size


def _load_rules() -> list[_Rule]:
    # Function-local: the web tier imports this module at app build time,
    # before tests swap the engine.
    from mimir.extensions import SessionLocal
    from mimir.traffic_rules import list_rules

    with SessionLocal() as session:
        return [_Rule.from_row(r) for r in list_rules(session)]


class TrafficGate:
    def __init__(
        self,
        *,
        enabled: bool,
        refresh_sec: float,
        shared_path: str | None = None,
        split: int = 1,
        site_host: str = "",
        loader: Callable[[], list[_Rule]] = _load_rules,
        clock: Callable[[], float] = time.monotonic,
        wall: Callable[[], float] = time.time,
    ):
        self.enabled = enabled
        self._refresh_sec = refresh_sec
        self._split = split
        self._site_host = site_host
        self._loader = loader
        self._clock = clock
        self._wall = wall
        self._lock = threading.Lock()
        self._refreshing = threading.Lock()
        self._rules: list[_Rule] = []
        self._buckets: dict[int, _Bucket] = {}  # slot -> bucket
        self._next_refresh = float("-inf")
        # Slot i's bucket at 2i, its owner tag (id, created_at) at 2i+1.
        self._shared = _Shared(2 * SLOTS, shared_path) if enabled else None

    @classmethod
    def from_settings(cls, s: Settings) -> TrafficGate:
        # Stripped as the other SITE_BASE_URL readers do. netloc, not
        # hostname: a Referer carries the port whenever the URL has one.
        site_host = urlsplit(s.site_base_url.strip()).netloc.lower()

        def build(path: str | None, split: int = 1) -> TrafficGate:
            return cls(
                enabled=s.traffic_rules_enabled,
                refresh_sec=s.traffic_rules_refresh_sec,
                shared_path=path,
                split=split,
                site_host=site_host,
            )

        if not s.traffic_rules_enabled:
            return build(None)
        if not site_host:
            logger.warning(
                "traffic rules: SITE_BASE_URL has no host; "
                "rules with referrer=self or referrer=origin match nothing"
            )
        path = None
        try:
            digest = hashlib.sha256(repr(SLOTS).encode()).hexdigest()
            path = shared_file_path(s, "mimir-traffic-rules", digest[:12])
            return build(path)
        except OSError as exc:
            # Same fallback as the crawler budget: never stop the app from
            # booting, and split each budget so the host total holds.
            logger.warning(
                "traffic rules: cannot share buckets through %s (%s); "
                "each worker keeps its own at budget / %d",
                path,
                exc,
                s.web_workers,
            )
            return build(None, split=s.web_workers)

    def _refresh(self) -> None:
        # One thread re-reads; the others keep serving the current set.
        if not self._refreshing.acquire(blocking=False):
            return
        try:
            try:
                rules = self._loader()
            except Exception as exc:
                # The last good set stays: a locked or missing table must
                # not switch every rule off (or on) mid-incident.
                logger.warning(
                    "traffic rules: refresh failed, keeping %d: %s",
                    len(self._rules),
                    exc,
                )
                rules = None
            with self._lock:
                self._next_refresh = self._clock() + self._refresh_sec
                if rules is None:
                    return
                wall = int(self._wall())
                self._install([r for r in rules if rule_state(r, wall) == "active"])
        finally:
            self._refreshing.release()

    def _install(self, active: list[_Rule]) -> None:
        # Caller holds self._lock.
        assert self._shared is not None
        mem = self._shared.mem
        buckets: dict[int, _Bucket] = {}
        with self._shared.lock():
            # Read the clock once the lock is ours, as the crawler budget
            # does, so a fill never stamps behind another worker's charge.
            now = self._clock()
            for r in active:
                if r.mode != "budget":
                    continue
                if not 0 <= r.slot < SLOTS:
                    # Only a downgrade that shrank SLOTS gets here.
                    logger.warning(
                        "traffic rules: %s holds slot %d of %d; not budgeted",
                        r.name,
                        r.slot,
                        SLOTS,
                    )
                    continue
                # A new bucket object picks up an edited rate; the tokens
                # and the never-backwards stamp stay in shared memory.
                b = _Bucket(r.per_minute / self._split, now, mem, 2 * r.slot)
                if _SLOT.unpack_from(mem, _tag(r.slot)) != r.owner:
                    b.fill(now)
                    _SLOT.pack_into(mem, _tag(r.slot), *r.owner)
                buckets[r.slot] = b
        self._rules = active
        self._buckets = buckets

    def check(
        self,
        user_agent: str | None,
        headers: Mapping[str, str],
        path: str,
        query: str = "",
        endpoint: str | None = None,
    ) -> tuple[_Rule, str] | None:
        """`(rule, action)` for the first matching active rule, or None. A
        budget rule that admits the request charges its bucket; the rule is
        returned whole so `refund` credits exactly the bucket charged.
        `endpoint` is Flask's; None (no route, a 404) is not linked from
        the front page."""
        if not self.enabled:
            return None
        if self._clock() >= self._next_refresh:
            self._refresh()
        ua = user_agent or ""
        referer = headers.get("Referer")
        self_ref = _refers_to_itself(referer, self._site_host, path, query)
        origin_ref = endpoint not in HOMEPAGE_LINK_ENDPOINTS and _refers_to_home(
            referer, self._site_host
        )
        for rule in self._rules:
            if not rule.matches(ua, headers, path, self_ref, origin_ref):
                continue
            if rule.mode == "observe":
                return rule, OBSERVED
            if rule.mode == "deny":
                return rule, DENIED
            action = self._charge(rule)
            if action is not None:
                return rule, action
        return None

    def refund(self, rule: _Rule) -> None:
        """Give back the token `check` took for `rule` (see
        REFUNDED_REDIRECT_ENDPOINTS). Keyed by the rule object `check`
        returned, not its name, because a refresh in between can hand the
        name to a new rule in another slot. Nothing happens for a rule that
        was not in budget mode when it matched (it took no token), when
        this worker has no bucket for the slot, or when the slot has passed
        to a newer owner."""
        if rule.mode != "budget":
            return
        with self._lock:
            bucket = self._buckets.get(rule.slot)
            if bucket is None:
                return
            shared = self._shared
            assert shared is not None
            with shared.lock():
                if _SLOT.unpack_from(shared.mem, _tag(rule.slot)) != rule.owner:
                    return
                # Refill first so the stamp moves on and the capacity cap
                # applies to the refilled count, not a stale one.
                bucket.refill(self._clock())
                bucket.give_back()

    def _charge(self, rule: _Rule) -> str | None:
        """ADMITTED or REFUSED from the rule's bucket; None when the rule
        has no bucket here (out of range, warned at install) or this
        worker's copy turns out to be stale, so later rules still match."""
        with self._lock:
            bucket = self._buckets.get(rule.slot)
            if bucket is None:
                return None
            shared = self._shared
            assert shared is not None
            with shared.lock():
                if _SLOT.unpack_from(shared.mem, _tag(rule.slot)) != rule.owner:
                    # Another worker already gave this slot to a newer rule,
                    # so ours was removed. Forget it here (charge nothing,
                    # let later rules match) and re-read on the next request.
                    # Dropping the rule makes that happen once, so a failing
                    # read still costs one per refresh period.
                    # A request that iterated an older list may arrive after
                    # a refresh already replaced it: nothing to do then.
                    if rule in self._rules:
                        self._rules = [r for r in self._rules if r is not rule]
                        self._next_refresh = float("-inf")
                    return None
                bucket.refill(self._clock())
                if not bucket.has_token():
                    return REFUSED
                bucket.take()
        return ADMITTED
