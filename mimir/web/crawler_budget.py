"""Token buckets that throttle declared crawlers (#761, #1026, #1028).

One well-behaved crawler can take most of the web tier, and a CDN rate
limit cannot tell it from readers (it counts per IP, and the crawl is
spread over thousands of IPs). The origin is the one place that sees
the whole crawl, so the budget lives here: a configured crawler over
budget gets `429` + `Retry-After`, which search crawlers read as "slow
down". Humans are never gated.

The global budget (`CRAWLER_BUDGET_PER_MINUTE`) is the master switch:
0 gates nothing. A request is a crawler when its User-Agent contains a
listed name (case-insensitive substring, first listed wins) or carries
a product token such as `Googlebot/2.1`, `GPTBot/1.0` or `curl/8.5.0`: a
name ending in one of the configured markers (by default `bot`,
`crawler`, `spider`, `curl`, `wget`, `python-requests`, `undici`,
`node-fetch`, `axios`, `go-http-client`, `okhttp`, `lightpanda`, `search`,
`crawl`) followed by a slash. A token that is just the marker
(`bot/1.0`, `curl/8.5.0`) counts
too, on purpose, and so does a whole UA that is just a marker with no
version: Node's `fetch` sends a bare `undici` (#1303). The slash is required so a browser on a device called
`CUBOT X30` is never gated. Script tools are markers, so an operator's
curl smoke check is a crawler once the global budget is set.

#1263 adds three signs of a crawler: `search` and `crawl` join the default
markers, and, when no listed name or token matched:
 * a contact URL, `+http://` or `+https://`, is how a crawler declares
   itself and a browser never sends one. The key is the nearest
   `Name/version` token before the `+`, lowercased (`epochal-search`, for
   a Chrome string ending `Epochal-Search/1.0; +https://crawler.epochal.com`).
   The name is any run of letters, digits, `_`, `.` and `-`, so `008/0.83`
   keys as `008`; each such key lands in the default share like any other.
 * a bare `bot`, `crawl` or `search` anywhere in a UA that does not start
   with `Mozilla/` (`Brightbot 1.0`, `research-client`). The key is the
   first token, lowercased, without a `/version`. The `Mozilla/` exclusion
   is the browser guarantee once more: every browser UA, a phone sold as
   `CUBOT X30` included, starts with it, so a bare-word match there would
   gate readers. The cost is a miss on `Mozilla/5.0 (compatible;
   FirecrawlSearchEval/1.0)`, left alone on purpose. A non-browser app UA
   that lacks the prefix, such as a Dalvik one from that phone, is gated
   when it contains one of the words: a known edge, accepted because the
   gate refuses only above the default share. A contact URL whose nearest
   `Name/` token is `Mozilla/` keys as `mozilla`: browsers never send
   `+http`, so that bucket holds only unnamed crawlers. With no `Name/`
   token at all, only this rule can match. `search` also matches
   "research"; in access logs that was only scripts. A misclassified
   client gets a 429 only above its bucket's rate, while a miss can take
   the site's capacity, so these lean broad.
Every rule scans attacker-chosen text, so none may take more than linear
time: the new rules use one fixed regex search, `in` and a backwards walk,
the product-token match cuts out one run of name characters per slash
before it applies the regex, and only the first `UA_CLASSIFY_MAX` (512)
characters are classified.

`CRAWLER_UA_EXEMPT` takes precedence over all of those UA checks, defaulting to
`The Lounge IRC Client`, whose user-triggered link previews include Facebook
and Twitter crawler tokens. These case-insensitive substrings exempt the UA
classification only; the separate impossible-headers check still applies.

A listed crawler holds its own percentage of the global budget,
`global * pct / 100`; any other recognised crawler holds the default
percentage, in a bucket keyed by its lowercased token, and also draws on
one shared pool bucket (`crawler_unlisted_pool_pct` of the global), so
a flood of invented crawler names cannot drain the global bucket and
starve real crawlers. Listed crawlers never touch the pool. A request is
charged against every bucket it needs, and only when ALL admit it.
A refused request charges none, so a crawler that hits a wall does not
also drain the share left for its neighbours.

A crawler's share is also its priority on the global bucket (#1026): a
crawler holding `pct` may take a global token only while the bucket is
more than `(100 - pct)%` full. Googlebot at 80% can draw it down to
20%; Applebot at 10% is served only from the top tenth, i.e. when nobody
ranked above it is using the bucket. Without this the global bucket was
first come, first served, and a busy low-share crawler took the token a
search crawler needed: Googlebot got 429s from a full own bucket. The
share still caps the crawler's own rate, so shares need not add up to
100 (the defaults add up to 260): they are ranks plus caps, not
reservations. Unlisted crawlers rank at the default percentage (with
the defaults, level with the 10% listed crawlers) and the
impossible-headers bucket at its own 1%, below everything.

Shared across workers, and its error bound: gunicorn runs sync workers,
one request per process, so a concurrency cap degenerates and a counter
in the broker would put an RPC on every crawler request. The fixed
buckets (global, pool, overflow, impossible-headers and one per listed
crawler) instead live in one small file mapped into every worker
(`/dev/shm` where it exists), each a `(tokens, stamp)` pair updated
under a POSIX record lock (`lockf`). By default its name includes the PID
namespace, gunicorn master's pid and budget layout hash. Opting in with
CRAWLER_BUDGET_SHARED_DIR instead uses host boot ID, layout hash and a
storage/algorithm version, so matching containers share one budget without
reusing a previous boot's monotonic stamps. The first worker fills the
buckets, and the kernel
drops a dead worker's lock. If the file cannot be created, the gate
logs a warning and falls back to per-worker buckets rather than fail
the import. These buckets therefore hold the whole
server's share (global 120, Applebot 10%: 12 a minute), however many
workers there are. Before #1026 they were per worker at `budget /
web_workers`, which at production settings left each worker's global
bucket about one token: nothing to rank, and nothing for one worker to
lend another. The clock is read again once the file lock is held, and a
stamp never moves back, so time a worker spent waiting is never
credited twice. Over any window a bucket admits at most that window's
share of its rate plus its capacity, and capacity is `BURST_SECONDS`
(10) seconds of rate, or one token if that is more, so a share below one
request every ten seconds still admits one request every `60 / rate`
seconds instead of never. Without host sharing, split the budget across
instances. With host sharing, each specifies the whole host budget. A
config-layout change starts a separate group during a rolling update.
Unverifiable Linux clock scope or inaccessible storage warns and falls
back to budget / WORKERS per process, losing the host-wide ceiling.

Memory bound: the token is attacker-chosen text, so buckets for unlisted
crawlers stay in each worker (a fixed shared layout cannot hold them, so
each holds `budget * pct / 100 / web_workers`) and are capped at
`MAX_UNLISTED_BUCKETS`. A name can therefore receive more than its share
across multiple replicas, but the shared pool and global buckets still
cap their combined traffic. A bucket that has been
idle for ten minutes and has refilled holds no state and is dropped. At
the cap, a further new token shares ONE overflow bucket at the default
percentage, so a flood of invented crawler names is throttled together
instead of each getting a fresh bucket.

A request that did not identify a crawler in its User-Agent but sends a
header set no browser sends is held in ONE small shared bucket,
`crawler_impossible_headers_pct` of the global. Two cases. `Sec-Fetch-Site:
none` with a `Referer` (#903): `none` marks a user-initiated navigation
(typed URL, bookmark), and a browser sends no Referer on one, so the pair
is a client faking a click. And client hints that contradict the
User-Agent: an Android or Windows UA whose `Sec-CH-UA-Platform` names
another OS is a client that rewrote its UA string and kept its real
hints. `impossible_headers` decides both, for `owns` and `check`. It charges the
global bucket like a listed crawler, not the unlisted pool. A declared
crawler keeps its own bucket. Its log line says the match was on request
headers, not the User-Agent.

No database, blob or render work happens on any path through here.
"""

import fcntl
import hashlib
import logging
import mmap
import os
import re
import struct
import tempfile
import threading
import time
import uuid
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path

from mimir.config import IMPOSSIBLE_KEY, OVERFLOW_KEY, Settings

logger = logging.getLogger(__name__)

# Endpoint names, not paths, so a route rename cannot silently un-exempt
# one (a test asserts each name exists in the url_map). Cheap or
# structural routes a crawler needs to behave well: robots, sitemaps,
# probes, static files. Conditional requests are NOT exempt on purpose.
EXEMPT_ENDPOINTS = frozenset(
    {
        "static",
        "web.robots_txt",
        "web.sitemap",
        "web.meta_sitemap",
        "web.maintainers_sitemap",
        "web.inbox_sitemap",
        "web.archive_sitemap",
        "web.messages_sitemap_gone",
        "web.healthz",
        "web.readyz",
    }
)

_LOG_EVERY_SEC = 60

# `+http://` or `+https://` is how a crawler gives its contact page; a
# browser never sends it (#1263).
_CONTACT_URL = re.compile(r"\+https?://")
_BARE_WORDS = ("bot", "crawl", "search")

# crawler_key classifies only this many leading characters of a User-Agent.
# It bounds the work of every rule, and no real UA comes near it. A crawler
# that pads its UA to push a marker past it could as easily send a plain
# browser UA, which is out of scope here.
UA_CLASSIFY_MAX = 512

# A bucket holds this many seconds of its rate. A full minute (the
# textbook choice) lets a bucket admit a whole minute's budget at once
# at start and after any idle minute, so a 60 s window could see twice
# the budget (measured: 239 for a budget of 120). Ten seconds keeps a
# crawler's natural bursts while bounding that to ten seconds' worth.
BURST_SECONDS = 10

# Distinct unlisted crawler tokens held at once. Each bucket is a few
# floats, so this bounds memory at a trivial size while being far above
# the handful of real crawlers a site sees.
MAX_UNLISTED_BUCKETS = 256
# A bucket idle this long (and refilled) carries no state: drop it.
_IDLE_DROP_SEC = 600

# Shared memory layout: a header marking the slots initialised, then
# one (tokens, stamp) pair per fixed bucket.
_HEADER = struct.Struct("d")
_SLOT = struct.Struct("dd")
_READY = 1026.0
# Which bucket refused a request, in the order they are checked.
REFUSALS = ("own", "global", "pool")


def _self_described_key(ua: str) -> str | None:
    """The key for a UA that names itself without a marker token (#1263),
    given the lowercased UA. Built from one fixed regex search and a
    backwards walk, with no regex that can backtrack, so attacker-chosen
    text cannot make it slow."""
    contact = _CONTACT_URL.search(ua)
    if contact:
        # The nearest Name/version token before the `+`: a non-empty run of
        # letters, digits, `_`, `.` and `-`, so it can never equal a reserved
        # key (those hold spaces and brackets) and a digit-led name keys too.
        slash = ua.rfind("/", 0, contact.start())
        end = start = slash
        while start > 0 and (ua[start - 1].isalnum() or ua[start - 1] in "_.-"):
            start -= 1
        if slash > 0 and start < end:
            return ua[start:end]
    # Every browser UA starts with Mozilla/, `CUBOT X30` included, so
    # the bare words only count outside that prefix.
    if not ua.startswith("mozilla/") and any(w in ua for w in _BARE_WORDS):
        return re.split(r"[\s/]", ua.lstrip(), maxsplit=1)[0] or None
    return None


# The OS a User-Agent names, and the one `Sec-CH-UA-Platform` must then
# report. Only pairings no real browser breaks: Android's "request desktop
# site" sends a Linux UA with platform "Android", so Linux is not judged,
# and Sec-CH-UA-Mobile is not either (Android tablets send ?0).
_UA_PLATFORMS = (("Android", "android"), ("Windows NT", "windows"))


def impossible_headers(
    sec_fetch_site: str | None,
    referer: str | None,
    *,
    user_agent: str | None = None,
    platform: str | None = None,
) -> bool:
    """A header set no real browser sends: `Sec-Fetch-Site: none` (a
    user-initiated navigation) with a Referer, or client hints naming a
    different OS than the User-Agent (a client that rewrote its UA string
    and left the hints alone). Firefox and Safari send no client hints, so
    an absent or empty platform is never judged. `in` is linear, and
    gunicorn caps a header line, so the UA needs no truncation here."""
    if referer and (sec_fetch_site or "").lower() == "none":
        return True
    reported = (platform or "").strip().strip('"').lower()
    if not reported or not user_agent:
        return False
    for token, expected in _UA_PLATFORMS:
        if token in user_agent:
            return reported != expected
    return False


def shared_dir() -> str:
    # tmpfs where there is one, so the file never touches a disk.
    return "/dev/shm" if os.path.isdir("/dev/shm") else tempfile.gettempdir()


def _host_boot_id() -> str:
    """Only share monotonic stamps when their host clock domain is known."""
    # timens_offsets describes time_for_children, which need not be the
    # caller's current namespace after unshare. Check both before trusting it.
    current = os.stat("/proc/self/ns/time")
    children = os.stat("/proc/self/ns/time_for_children")
    if (current.st_dev, current.st_ino) != (children.st_dev, children.st_ino):
        raise OSError("current and child time namespaces differ")
    try:
        offsets = {}
        for line in Path("/proc/self/timens_offsets").read_text().splitlines():
            name, seconds, nanoseconds = line.split()
            if name in offsets or name not in ("monotonic", "boottime"):
                raise ValueError("unexpected time namespace offset")
            offsets[name] = (int(seconds), int(nanoseconds))
            if not 0 <= int(nanoseconds) < 1_000_000_000:
                raise ValueError("invalid time namespace nanoseconds")
        if set(offsets) != {"monotonic", "boottime"} or offsets["monotonic"] != (0, 0):
            raise ValueError("host sharing requires zero monotonic offset")
        boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
        if str(uuid.UUID(boot)) != boot:
            raise ValueError("invalid host boot UUID")
    except ValueError as exc:
        raise OSError(f"unverified host clock: {exc}") from exc
    return boot


def shared_file_path(s: Settings, stem: str, digest: str) -> str:
    """Where a gate's shared bucket file lives. Raises OSError when the
    configured directory cannot be trusted. Every gate names its file
    here, so the clock-domain and isolation rules cannot drift apart."""
    if s.crawler_budget_shared_dir is not None:
        path = s.crawler_budget_shared_dir
        if not os.path.isabs(path):
            raise OSError("shared crawler budget directory must be absolute")
        boot = _host_boot_id()
        # v1 identifies this storage/algorithm contract; boot scopes
        # monotonic stamps even if /run was accidentally disk-backed.
        return os.path.join(path, f"{stem}-v1-{boot}-{digest}")
    # Preserve per-master/PID-namespace isolation by default.
    try:
        pidns = os.stat("/proc/self/ns/pid").st_ino
    except OSError:
        pidns = 0
    return os.path.join(shared_dir(), f"{stem}-{pidns}-{os.getppid()}-{digest}")


class _Shared:
    """The fixed buckets' state in one mmap. With a path, every process
    opening the same file shares it; without, it is private to this
    instance (tests, and the gate when it is off)."""

    def __init__(self, slots: int, path: str | None):
        size = _HEADER.size + slots * _SLOT.size
        self._fd: int | None = None
        self.mem: mmap.mmap | bytearray
        if path is None:
            self.mem = bytearray(size)
            return
        # O_NOFOLLOW: the name is predictable, so never write through a
        # symlink someone else planted there.
        self._fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            with self.lock():
                existing = os.fstat(self._fd).st_size
                if existing == 0:
                    os.ftruncate(self._fd, size)
                elif existing != size:
                    # Never resize a file another worker may still have mapped.
                    raise OSError(f"incompatible crawler budget file size: {existing}")
                self.mem = mmap.mmap(self._fd, size)
        except OSError:
            os.close(self._fd)
            raise

    @contextmanager
    def lock(self) -> Iterator[None]:
        # A POSIX record lock, not flock: flock belongs to the open file
        # description, which a fork shares, so a gate built before the
        # workers fork (gunicorn --preload) would have every worker
        # "holding" it at once. lockf is per process and not inherited.
        # It does not exclude threads of one process, which is why
        # callers also hold a threading.Lock. Closing ANY fd on the file
        # in this process drops it, and mmap holds a dup of ours, so
        # there must be one gate per path per process (production builds
        # exactly one, at import). The kernel drops it when a process
        # dies, so a killed worker cannot wedge the rest.
        if self._fd is None:
            yield
            return
        fcntl.lockf(self._fd, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.lockf(self._fd, fcntl.LOCK_UN)

    def ready(self) -> bool:
        return _HEADER.unpack_from(self.mem, 0)[0] == _READY

    def mark_ready(self) -> None:
        _HEADER.pack_into(self.mem, 0, _READY)


class _Bucket:
    def __init__(
        self,
        per_minute: float,
        now: float,
        mem: mmap.mmap | bytearray | None = None,
        slot: int = 0,
    ):
        self.rate = per_minute / 60  # tokens per second
        self.capacity = max(per_minute * BURST_SECONDS / 60, 1.0)
        # An unlisted bucket gets a private buffer of its own; the same
        # pack/unpack then serves both kinds.
        self._mem = bytearray(_HEADER.size + _SLOT.size) if mem is None else mem
        self._off = _HEADER.size + slot * _SLOT.size
        if mem is None:
            self.fill(now)
        self.last_used = now
        self.deferred = dict.fromkeys(REFUSALS, 0)  # since the last log line
        self.last_log: float | None = None

    def _get(self) -> tuple[float, float]:
        return _SLOT.unpack_from(self._mem, self._off)

    def _set(self, tokens: float, stamp: float) -> None:
        _SLOT.pack_into(self._mem, self._off, tokens, stamp)

    @property
    def tokens(self) -> float:
        return self._get()[0]

    def fill(self, now: float) -> None:
        self._set(self.capacity, now)

    def take(self) -> None:
        tokens, stamp = self._get()
        self._set(tokens - 1, stamp)

    def give_back(self) -> None:
        tokens, stamp = self._get()
        self._set(min(self.capacity, tokens + 1), stamp)

    def refill(self, now: float) -> None:
        tokens, stamp = self._get()
        # A stamp never moves back: a clock read that lands behind one
        # another worker already wrote would credit that interval twice.
        gained = max(now - stamp, 0) * self.rate
        self._set(min(self.capacity, tokens + gained), max(now, stamp))

    def has_token(self) -> bool:
        return self.tokens >= 1

    def admits_at(self, pct: int) -> bool:
        """A token for a crawler holding `pct` of the budget: only while
        the bucket is more than (100 - pct)% full, so a higher share
        draws it lower and a low share is served from what is left. A
        full bucket admits anyone, so a lone crawler is never starved."""
        tokens = self.tokens
        return tokens >= 1 and tokens > self.capacity * (1 - pct / 100)


class CrawlerBudget:
    def __init__(
        self,
        total_per_minute: int,
        ua_percent: dict[str, int],
        web_workers: int,
        retry_after_sec: int,
        clock: Callable[[], float] = time.monotonic,
        markers: Sequence[str] | None = None,
        default_ua_pct: int = 10,
        unlisted_pool_pct: int = 30,
        impossible_headers_pct: int = 1,
        shared_path: str | None = None,
        split: int = 1,
        ua_exempt: Sequence[str] | None = None,
    ):
        self.retry_after_sec = retry_after_sec
        self._clock = clock
        self._lock = threading.Lock()
        self._workers = web_workers
        self._total = total_per_minute
        self._default_pct = default_ua_pct
        self._impossible_pct = impossible_headers_pct
        # The fixed buckets hold the instance's share divided by this:
        # 1 when shared, the worker count when each worker keeps its own.
        self._split = split
        now = clock()
        use_impossible = total_per_minute > 0 and impossible_headers_pct > 0
        # global, pool, overflow, one per listed crawler, impossible.
        slots = 3 + len(ua_percent) + use_impossible
        self._shared = _Shared(slots, shared_path)
        mem = self._shared.mem
        self._global = _Bucket(total_per_minute / split, now, mem, 0)
        self._pool = self._bucket(unlisted_pool_pct, now, 1)
        self._overflow = self._bucket(default_ua_pct, now, 2)
        # Dict order is match order: the first configured crawler found
        # in the User-Agent wins.
        self._listed = {
            name: (name.lower(), self._bucket(pct, now, 3 + i), pct)
            for i, (name, pct) in enumerate(ua_percent.items())
        }
        self._impossible = (
            self._bucket(impossible_headers_pct, now, slots - 1)
            if use_impossible
            else None
        )
        fixed = [self._global, self._pool, self._overflow]
        fixed += [b for _, b, _ in self._listed.values()]
        if self._impossible:
            fixed.append(self._impossible)
        with self._shared.lock():
            # The first worker in starts every bucket full; the rest
            # find them already running.
            if not self._shared.ready():
                for b in fixed:
                    b.fill(now)
                self._shared.mark_ready()
        if markers is None:
            markers = Settings.model_fields["crawler_ua_markers"].default
        if ua_exempt is None:
            ua_exempt = Settings.model_fields["crawler_ua_exempt"].default
        self._ua_exempt = tuple(value.lower() for value in ua_exempt)
        self._markers = tuple(m.lower() for m in markers)
        alternatives = "|".join(re.escape(m) for m in markers)
        self._token = (
            re.compile(rf"\b((?:[A-Za-z][\w.-]*)?(?:{alternatives}))/", re.IGNORECASE)
            if alternatives
            else None
        )
        self._unlisted: dict[str, _Bucket] = {}
        self._last_sweep = now

    def _bucket(self, pct: int, now: float, slot: int) -> _Bucket:
        # A fixed bucket in shared memory, at its share of the whole
        # server's budget: every worker draws on the same tokens.
        per_minute = self._total * pct / 100 / self._split
        return _Bucket(per_minute, now, self._shared.mem, slot)

    @classmethod
    def from_settings(cls, s: Settings) -> CrawlerBudget:
        uas = s.effective_crawler_ua_budgets
        layout = (
            s.crawler_budget_per_minute,
            tuple(uas.items()),
            s.crawler_default_ua_pct,
            s.crawler_unlisted_pool_pct,
            s.crawler_impossible_headers_pct,
        )
        path = None

        def build(shared_path: str | None, split: int = 1) -> CrawlerBudget:
            return cls(
                s.crawler_budget_per_minute,
                uas,
                s.web_workers,
                s.crawler_retry_after_sec,
                markers=s.crawler_ua_markers,
                default_ua_pct=s.crawler_default_ua_pct,
                unlisted_pool_pct=s.crawler_unlisted_pool_pct,
                impossible_headers_pct=s.crawler_impossible_headers_pct,
                shared_path=shared_path,
                split=split,
                ua_exempt=s.crawler_ua_exempt,
            )

        try:
            if s.crawler_budget_per_minute > 0:
                digest = hashlib.sha256(repr(layout).encode()).hexdigest()[:12]
                path = shared_file_path(s, "mimir-crawler-budget", digest)
            return build(path)
        except OSError as exc:
            # The gate is built at import in every process, so a missing
            # or read-only directory must not stop the app from booting.
            # Per-worker buckets at budget / WORKERS are the pre-#1026
            # behaviour; a whole share in every worker would multiply the
            # budget by the worker count.
            logger.warning(
                "crawler budget: cannot share buckets through %s (%s); "
                "each worker keeps its own at budget / %d",
                path,
                exc,
                s.web_workers,
            )
            return build(None, split=s.web_workers)

    def crawler_key(self, user_agent: str | None) -> str | None:
        """The bucket key for a crawler request, None for anything else:
        the dict key of a listed crawler, else the lowercased product
        token. Total 0 is the master switch, so nothing is a crawler."""
        if self._total <= 0:
            return None
        return self.classify(user_agent)

    def owns(
        self,
        user_agent: str | None,
        sec_fetch_site: str | None,
        referer: str | None,
        platform: str | None = None,
    ) -> bool:
        """Whether this request belongs to the crawler gate: a declared
        crawler whatever the budget switch says, or the header bucket's
        case while that bucket is on. Request classes take what it does
        not own, so no request is charged by both."""
        return self.classify(user_agent) is not None or bool(
            self._impossible
            and impossible_headers(
                sec_fetch_site, referer, user_agent=user_agent, platform=platform
            )
        )

    def classify(self, user_agent: str | None) -> str | None:
        """`crawler_key` without the master switch: does the UA declare
        a crawler at all."""
        if not user_agent:
            return None
        user_agent = user_agent[:UA_CLASSIFY_MAX]
        ua = user_agent.lower()
        if any(needle in ua for needle in self._ua_exempt):
            return None
        for name, (needle, _, _) in self._listed.items():
            if needle in ua:
                return name
        # A UA that is only a marker, with no version (#1303).
        if (bare := ua.strip()) in self._markers:
            return bare
        return self._token_key(user_agent) or _self_described_key(ua)

    def _token_key(self, user_agent: str) -> str | None:
        """The first `name<marker>/` product token. Searching the whole UA
        with the regex rescans the rest of a long `a.-a.-` run from every
        word boundary (quadratic), so cut out each run of name characters
        before a slash, keep only those ending in a marker, and run the
        regex on that one window. Runs never overlap, so the total is linear."""
        if not self._token:
            return None
        slash = user_agent.find("/")
        while slash != -1:
            # A marker may hold any character, but the name before it is
            # word characters, dots and hyphens.
            start = slash
            for marker in self._markers:
                begin = slash - len(marker)
                if begin >= 0 and user_agent[begin:slash].lower() == marker:
                    while begin > 0 and (
                        user_agent[begin - 1].isalnum()
                        or user_agent[begin - 1] in "_.-"
                    ):
                        begin -= 1
                    start = min(start, begin)
            if start < slash:
                match = self._token.search(user_agent[start : slash + 1])
                if match:
                    return match.group(1).lower()
            slash = user_agent.find("/", slash + 1)
        return None

    def check(
        self,
        user_agent: str | None,
        sec_fetch_site: str | None = None,
        referer: str | None = None,
        platform: str | None = None,
    ) -> str | None:
        """Return the bucket key when the request must be refused; None
        when it passes (not gated, or admitted and charged)."""
        key = self.crawler_key(user_agent)
        if (
            key is None
            and self._impossible
            and impossible_headers(
                sec_fetch_site, referer, user_agent=user_agent, platform=platform
            )
        ):
            key = IMPOSSIBLE_KEY
        with self._lock:
            now = self._clock()
            # Unlisted buckets are this process's own, so the sweep needs
            # no cross-process lock, and readers never take it.
            self._sweep(now)
            if key is None:
                return None
            with self._shared.lock():
                # Read the clock again once the lock is ours: the wait for
                # another worker can be longer than the gap between stamps.
                return self._charge(key, self._clock())

    def _charge(self, key: str, now: float) -> str | None:
        # Caller holds both locks.
        if key == IMPOSSIBLE_KEY:
            own, pct, pool = self._impossible, self._impossible_pct, None
        elif key in self._listed:
            _, own, pct = self._listed[key]
            pool = None
        else:
            own, pct, pool = self._bucket_for(key, now), self._default_pct, self._pool
        own.last_used = now
        for b in (own, self._global, pool):
            if b is not None:
                b.refill(now)
        if not own.has_token():
            refused = "own"
        elif not self._global.admits_at(pct):
            refused = "global"
        elif pool is not None and not pool.has_token():
            refused = "pool"
        else:
            for b in (own, self._global, pool):
                if b is not None:
                    b.take()
            return None
        label = OVERFLOW_KEY if own is self._overflow else key
        self._note_deferred(label, own, now, refused)
        return label

    def _bucket_for(self, key: str, now: float) -> _Bucket:
        # Caller holds the lock. Unlisted buckets stay per process: the
        # keys are attacker-chosen text, which a fixed shared layout
        # cannot hold.
        # ponytail: per-process unlisted buckets each hold budget/workers;
        # they also draw on the shared pool and global, so the server
        # totals still hold. A shared hash table if that ever matters.
        bucket = self._unlisted.get(key)
        if bucket is None:
            if len(self._unlisted) >= MAX_UNLISTED_BUCKETS:
                return self._overflow
            per_minute = self._total * self._default_pct / 100 / self._workers
            bucket = self._unlisted[key] = _Bucket(per_minute, now)
        return bucket

    def _sweep(self, now: float) -> None:
        # Caller holds the lock. At most once a minute: a few hundred
        # buckets at most, so a plain scan is fine.
        if now - self._last_sweep < _LOG_EVERY_SEC:
            return
        self._last_sweep = now
        for key, b in list(self._unlisted.items()):
            if now - b.last_used >= _IDLE_DROP_SEC:
                b.refill(now)
                if b.tokens >= b.capacity:
                    del self._unlisted[key]

    def _note_deferred(
        self, key: str, bucket: _Bucket, now: float, refused: str
    ) -> None:
        # Caller holds the lock. First deferral logs at once so an
        # operator sees the throttle start; then at most once a minute
        # per bucket and worker, with the count since the previous line
        # split by the bucket that refused.
        bucket.deferred[refused] += 1
        if bucket.last_log is not None and now - bucket.last_log < _LOG_EVERY_SEC:
            return
        counts = bucket.deferred
        # The bucket holds every impossible_headers case and logs once a
        # minute for all of them, so it names itself, not one case.
        what = (
            f'matched on request headers, not User-Agent: rule="{IMPOSSIBLE_KEY}"'
            if key == IMPOSSIBLE_KEY
            else f"crawler={key}"
        )
        logger.warning(
            "crawler budget: %s deferred=%d %s pid=%d",
            what,
            sum(counts.values()),
            " ".join(f"{name}={counts[name]}" for name in REFUSALS),
            os.getpid(),
        )
        bucket.deferred = dict.fromkeys(REFUSALS, 0)
        bucket.last_log = now

    def _find(self, key: str) -> _Bucket:
        return self._listed[key][1] if key in self._listed else self._unlisted[key]
