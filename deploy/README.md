# Deployment

[README](../README.md) · [Operations](../docs/operations.md) · [Managing the archive](../docs/archive.md)

The [Compose example](../compose.yaml) runs Mimir on one host with a shared
`/data` directory. It builds the image locally; release automation also publishes
images to `ghcr.io/sgaduuw/mimir`. Pin a release when deploying published images.

## Start with Compose

You need Docker with Compose, Git, and Python 3 to generate a secret. From a fresh
checkout:

```sh
python3 -c 'import secrets; from pathlib import Path; Path(".env").open("x").write("SECRET_KEY=" + secrets.token_hex(32) + "\n")'
mkdir -p data/db data/Inboxes
sudo chown -R 1001:1001 data
```

Keep the generated secret. If `.env` already exists, edit it rather than replacing
it. Before starting, edit [compose.yaml](../compose.yaml) for your deployment:

- Set `SITE_BASE_URL` to the public origin on all three services.
- Set `TRUSTED_PROXY_HOPS` on the web service to match your proxy chain.
  The example has `2`; use `1` for one proxy, or `0` for direct local access.
- Set `INBOXES` consistently if you want a different initial list set.
  The scheduler will download and ingest configured lists automatically.
- Check the broker's `LD_PRELOAD` path: the example names an x86-64 Linux
  mimalloc library. Adapt the image and path if using another architecture.

```sh
docker compose up --build -d
docker compose ps
docker compose logs -f mimir-broker
```

The web app listens on port **5000**. Put a TLS reverse proxy in front for a
public site. First startup can take longer while migrations and backfills run.
The local Flask server in the main README is for development.

## Services and persistent data

| Service | Role |
| --- | --- |
| `mimir-broker` | Owns database writes, migrations, bootstrap, and cache workers |
| `mimir` | Gunicorn web server; SQLite connections are read-only |
| `mimir-tasks` | Scheduler; syncs mirrors and submits database work to the broker |

The broker is mandatory. It sets `MIMIR_IS_BROKER=true`; the web and task services
do not. `MIMIR_DEPLOY=true` enables deployment safeguards. All clients use the
shared UNIX socket `/data/.broker.sock`.

| Location | Contents |
| --- | --- |
| `/data/db/` | SQLite database, WAL, and shared-memory files |
| `/data/Inboxes/` | public-inbox Git mirrors |
| `/data/Mainline/` | Tracked kernel Git trees |
| `/data/.broker.sock` | Broker socket |
| `/data/.last_*` | Scheduler timestamps |
| `/data/diagnostics/` | Optional memory snapshots |

The image runs as UID/GID 1001. Host bind mounts must be writable by that user.
Keep the database and mirrors together in your backup plan; messages are read
from mirrors at request time. For a filesystem copy of SQLite, stop all services
first and retain its WAL alongside the database. Restore into a stopped deployment.
Also back up configuration and any tracked-tree directories mounted separately.

## Startup and health checks

The broker runs `alembic upgrade head` on every start, bootstraps inboxes when
needed, analyzes after schema changes, and fills missing thread roots before
accepting RPCs. Thread-root verification runs afterward in the background.

Startup markers live beside the broker socket. They track completed work;
`.migrated` does **not** cause future migrations to be skipped. A remaining
unrooted row also triggers another backfill even if a prior marker exists.
Check broker logs for `backfill complete` and `remaining=0`, or investigate
`backfill incomplete`.

```sh
docker compose exec mimir-broker mimir-broker-ping --socket /data/.broker.sock
```

`mimir-broker-ping` is the broker health check in the example Compose file.
It does not load the application, so it stays fast on a busy host.
`mimir broker-ping` gives the same answer but loads the whole application
first, which can take longer than the check's timeout under load. If your
own Compose file still calls `mimir broker-ping`, change its `test:` line.

Both other services wait for broker health. Allow the startup health-check
budget to cover migrations and backfills on your actual dataset. The socket
can exist before requests are served, so early pings may time out.
`/healthz` checks web liveness; `/readyz` checks database access.

For a manually managed systemd or Podman deployment, align its startup timeout
with the same work. Changing Compose does not change another deployment's timeout.
To request a fresh startup analysis, remove `/data/.broker_initial_analyze`
while managing a broker restart; migrations already trigger analysis themselves.

## Diagnosing a stuck broker

A caller's RPC timeout ends its wait, not the broker's job. When a job is still
running past its op's client timeout, the broker logs
`broker stuck job [<queue>] on <thread>` naming the op and its target, and
repeats it every `BROKER_STUCK_JOB_WARN_INTERVAL_SEC` (default 300) until the
job ends. The caller's `rpc timed out` error names the request the same way,
so the two lines can be matched.

Cache sets acknowledge writer admission without waiting for commit. A full
writer queue returns `writer busy`; active VACUUM returns `vacuum`. Internal
invalidation runs on the active writer and waits for commit before its broker
flow warms or returns. There is no separate cache completion worker.

Scheduled expired-row cleanup runs inside the broker, independently of
`warm-cache`. It attempts its first purge on a background thread after the
writer starts, without delaying the accept loop, and waits 60 seconds after
each completed attempt. It skips attempts during active VACUUM or when the
writer queue is full. Only one scheduled purge can be outstanding; shutdown
leaves an admitted purge to the writer's drain. Nonzero counts are logged as
`broker purge: N expired rows deleted`. Cleanup failures are logged and the
next interval retries. Expired values are filtered on reads even if physical
cleanup is delayed.

The `cache_delete`, `cache_delete_for_inbox` and `cache_purge_expired` RPCs
are removed and return `UnknownOp`. Operator probes should use `cache_set`
with a short TTL and observe background cleanup. During a rolling update,
task containers older than 3.51.0 may still send the trailing purge operation;
update those containers along with the broker. Tasks running 3.51.0 or later
already leave cleanup to the broker.

Ordinary replies serialize complete frames under the connection's send lock,
with a 30-second socket-send timeout. RPC timing records include dispatch and
delivery, with a terminal `delivery=sent|failed` outcome. A failed transmission
closes the connection to protect frame boundaries and fails all its in-flight
RPCs. Caller timeout cleanup does not cancel server work. If cache work remains
after the bounded shutdown joins, `incomplete cache reply drain` reports surviving
cache workers and pending requests. Its `cache_pending` count includes requests
still queued for dispatch when SIGTERM stopped the cache workers.

The first `broker stuck job` warning for a job also dumps every thread's
Python stack to the broker's log, once per job. If that dump is missing (a
broker older than 4.1.0, or a hang the watchdog has not reported yet), take one
by hand before restarting. The broker keeps running:

```sh
docker compose kill -s SIGUSR1 mimir-broker
docker compose logs --tail 400 mimir-broker
```

A restart discards the stacks, and they are the only record of where a hung
thread was blocked.

## Scheduled tasks

The task service runs [scheduler.sh](scheduler.sh). Configure these on
`mimir-tasks`; values are seconds.

| Variable | Default | Task |
| --- | --- | --- |
| `WARM_CACHE_EVERY` | 60 | Fast per-inbox cache warming |
| `WARM_CACHE_SLOW_EVERY` | 3600 | Slow warming, including sitemap targets when configured |
| `UPDATE_EVERY` | 300 | Discover/fetch mirrors and ingest |
| `UPDATE_MAINLINE_EVERY` | 600 | Refresh tracked trees and MAINTAINERS |
| `ANALYZE_FULL_EVERY` | 604800 | Planner statistics refresh |
| `VACUUM_EVERY` | 604800 | Database compaction |
| `TRAFFIC_PRUNE_EVERY` | 3600 | Remove request-class rules past retention |

Successful task times persist under `/data/.last_*`, so restarts do not reset
long cadences. Failures remain eligible for retry. Set `SCHEDULER_VERBOSE=-v`
for more detail. Only the fast warm runs as the initial background pre-flight;
slow warming follows the periodic loop. See [maintenance and pausing](../docs/operations.md#pause-scheduled-work).

TERM and INT request a normal scheduler stop with exit status zero. The scheduler
forwards TERM to its active CLI command and background warm wrappers. An
interrupted run does not advance its success sentinel. Work already accepted
by the separate broker can continue; stopping the scheduler does not cancel it.

## Access logs

Mimir emits one JSON access record per request, including unmatched routes.
A successful `/healthz` is the one exception, so health checks do not fill the
log; a failing one is still recorded. Alongside timestamp, request ID, method,
path, status, duration, client IP, user agent and referrer, it records:

| Field | Source |
| --- | --- |
| `query` | Raw encoded query string, or `null` when absent or on an inbox search |
| `sec_fetch_mode` | `Sec-Fetch-Mode` |
| `sec_fetch_site` | `Sec-Fetch-Site` |
| `sec_fetch_dest` | `Sec-Fetch-Dest` |
| `sec_fetch_user` | `Sec-Fetch-User` |
| `sec_ch_ua` | `Sec-CH-UA` |
| `sec_ch_ua_mobile` | `Sec-CH-UA-Mobile` |
| `sec_ch_ua_platform` | `Sec-CH-UA-Platform` |
| `accept` | `Accept` |
| `accept_language` | `Accept-Language` |
| `hx_request` | `HX-Request` |
| `purpose` | `Purpose` |
| `sec_purpose` | `Sec-Purpose` |
| `country` | `CF-IPCountry` |
| `rule` | Name of the [request class](#request-classes) that matched, or `null` |
| `rule_action` | What that class did: `observed`, `admitted`, `refused` (429) or `denied` (403) |
| `response_bytes` | Known response body length before proxy compression |

The `query` field preserves parameter order, repeated parameters and percent
encoding, separately from `path`. Inbox search queries are omitted, including
failed search requests. Search-page referrers keep their path but lose query
strings and fragments; malformed referrer URLs are omitted. Other referrers
are unchanged. These exclusions apply to Mimir's application access log, not
separate proxy or CDN logs.

Header values are raw strings, with JSON escaping; absent headers are `null`.
They are observations, not verified identities or automatic bot classifications.
Chromium browsers send the three `sec_ch_ua*` Client Hints by default over HTTPS.
Together they add about 150 bytes to a Chromium request's record and about 70
bytes of `null`s to every other record.
Country requires upstream enrichment; mimir performs no IP lookup.
Only treat them as IP metadata when a trusted proxy overwrites incoming values
and direct access to the origin is restricted. `TRUSTED_PROXY_HOPS` configures
forwarded IP handling; it does not authenticate these additional headers.

Each request can add up to about 8 KB per logged header to its access
record, so a client can make single lines large. Cap the container log
size on the host, for example Docker's `json-file` driver with
`max-size` and `max-file`, or the equivalent for your log driver.

Cloudflare can supply `CF-IPCountry` through
[IP geolocation](https://developers.cloudflare.com/network/ip-geolocation/).
Ensure intervening proxies forward it. Without that setup `country` remains `null`.

`response_bytes` is `0` for HEAD and bodyless responses, and `null` when no
content length is known. Logging does not read streamed bodies or measure
bytes actually delivered, and downstream compression can change wire size.
Requests served entirely by a CDN cache do not reach this access log.

The web container's other log records (warnings such as the `crawler budget:`
lines, and tracebacks) are JSON lines in the same stream, with `ts`, `level`,
`logger`, `msg` and, for an exception, `exc`: an access record is a line with
`method`, an application record a line with `level`. gunicorn's own lines
(worker start, worker timeout) keep gunicorn's plain format.

## Crawler budgets

One crawler can take most of the web tier, and a CDN limit cannot single it
out: it counts per client IP, and a crawl spread over thousands of IPs stays
under any limit that would not also hit readers. The web tier can instead
answer `429` with `Retry-After` and `Cache-Control: no-store` to a crawler
over its budget, with no database or render work. It is off by default.

| Variable | Default | Meaning |
| --- | --- | --- |
| `CRAWLER_BUDGET_PER_MINUTE` | `0` | Requests per minute for all configured crawlers combined; `0` turns the whole gate off |
| `CRAWLER_BUDGET_SHARED_DIR` | unset | Optional absolute path to one trusted local directory shared by same-host web containers; unset keeps per-instance buckets |
| `CRAWLER_UA_BUDGETS` | `{}` (defaults below) | JSON map of crawler name to a percentage (1 to 100) of the global budget, merged over the defaults; `0` drops a default |
| `CRAWLER_UA_EXEMPT` | `["The Lounge IRC Client"]` | JSON array of case-insensitive UA substrings exempt from crawler classification; replaces the default, and `[]` disables UA exemptions |
| `CRAWLER_DEFAULT_UA_PCT` | `10` | Share for a recognised crawler with no entry in `CRAWLER_UA_BUDGETS` |
| `CRAWLER_UNLISTED_POOL_PCT` | `30` | Percentage of the global budget that all unlisted crawlers share between them, on top of their own share |
| `CRAWLER_UA_MARKERS` | `["bot", "crawler", "spider", "curl", "wget", "python-requests", "undici", "node-fetch", "axios", "go-http-client", "okhttp", "lightpanda", "search", "crawl"]` | JSON array; a product token ending in one of these plus a slash, or a whole `User-Agent` equal to one, marks a crawler |
| `CRAWLER_IMPOSSIBLE_HEADERS_PCT` | `1` | Percentage of the global budget for the one shared bucket of requests whose headers no browser sends (`Sec-Fetch-Site: none` with a `Referer`, or client hints naming a different OS than the `User-Agent`); `0` turns it off |
| `CRAWLER_RETRY_AFTER_SEC` | `120` | Seconds sent in `Retry-After` |

The defaults are the heavy known crawlers that name themselves in the
User-Agent, each at 10%: Applebot, Bytespider, PetalBot, meta-externalagent,
facebookexternalhit, Slurp, msnbot and Baiduspider. Googlebot and bingbot are
also listed, at 80% (#848): search crawlers back off on `429` and visit a few
times a day, so a small share split over many workers refused them.
`CRAWLER_UA_BUDGETS` is merged over them, not a replacement:
`CRAWLER_UA_BUDGETS='{"Applebot": 50}'` changes only Applebot, and
`{"Bytespider": 0}` drops Bytespider. New keys are added after the defaults,
and an overridden default keeps its position. Each key is a plain
case-insensitive substring of the `User-Agent` header, first match in that
order wins, so pick distinctive names. Blank keys, and keys equal to a marker
(`bot` would match the `CUBOT` browser), are refused at startup. With a global
budget of 120 a minute, `{"Applebot": 10}` gives Applebot 12 a minute. A
request needs a token in every bucket it draws on; a refused request spends
none.

UA exemptions are checked before listed names and marker tokens. The Lounge's
user-triggered IRC link previews therefore do not spend Facebook's budget even
though their User-Agent includes `facebookexternalhit`. To replace that default,
set `CRAWLER_UA_EXEMPT='["Another Preview Client"]'`; include The Lounge explicitly
if both should be exempt. Blank entries are rejected. This is a courtesy budget,
not authentication: clients already choose their own User-Agent. An exemption
does not bypass the independent impossible-headers check below. No new mount
or environment setting is needed to activate the default after upgrading.

A crawler's percentage is also its priority on the global bucket: it may take
a global token only while that bucket is more than `100 - pct` percent full.
Googlebot at 80% can draw it down to 20%, Applebot at 10% only gets the top
tenth, so a busy low-share crawler can no longer take the token a search
crawler needs. The percentage still caps the crawler's own rate, which is why
the shares do not have to add up to 100. Unlisted crawlers rank at
`CRAWLER_DEFAULT_UA_PCT` (by default level with the 10% listed crawlers) and
the impossible-headers bucket at its own percentage.

A crawler you did not list is still recognised by a product token: a name
ending in a marker, followed by a slash, such as `GPTBot/1.0`,
`AhrefsBot/7.0`, `Epochal-Search/1.0` or `curl/8.5.0`. A token that is just a
marker (`bot/1.0`) counts too, and so does a whole `User-Agent` that is just a
marker with no version (Node's `fetch` sends a bare `undici`). Two more signs mark a crawler when no listed
name or token matched: a contact URL (`+http://` or `+https://`) after a
`Name/` token, keyed by the nearest such token before it, and a bare `bot`, `crawl` or `search` anywhere
in a `User-Agent` that does not start with `Mozilla/`, keyed by its first word.
Only the first 512 characters of a `User-Agent` are classified. Each gets the
default share, so **with the global budget set, every recognised crawler is
held to 10% unless you give it its own percentage**. The marker token needs its
slash and the bare-word rule skips `Mozilla/`, so a browser on a device called
`CUBOT X30` is never gated; an app `User-Agent` that does not start with
`Mozilla/` (a `Dalvik/` one, for example) can be. Unlisted crawlers
also share one pool at `CRAWLER_UNLISTED_POOL_PCT` of the global budget
(default 30%), so invented names cannot together starve real crawlers; listed
crawlers never draw on the pool. The flip side: unlisted real crawlers
(GPTBot, for example) share that pool with any flood of invented names,
so list a crawler to protect it from a flood. Each unlisted crawler has its
own bucket, keyed by its lowercased token; at most 256 are held, idle ones are
dropped after ten minutes, and past 256 new names share one overflow bucket at
the default share. Never gated: robots, sitemaps, `/healthz`, `/readyz`,
static files, and requests that are not a recognised crawler by their
`User-Agent` (the impossible-headers bucket below still applies). The Markdown
pages (`.md`) draw on the same buckets as the HTML pages. An agent fetching a
page on a user's behalf, such as `Claude-User (claude-code/...; +https://...)`,
carries a contact URL, so it is gated as `claude-code` in the default share. At
today's volume it stays well below that share; if a burst ever draws `429`s,
add it to `CRAWLER_UA_EXEMPT` together with The Lounge.

The default markers include `curl`, `wget`, `python-requests` and the default
`User-Agent`s of common HTTP libraries (`undici`, `node-fetch`, `axios`,
`Go-http-client`, `okhttp`), so your own scripts and smoke checks that use
those tools count as a crawler once the global budget is set. Give them their own percentage in `CRAWLER_UA_BUDGETS`
(for example `{"curl/": 20}`; a key equal to a marker is refused, and `curl/` does not match a bare `curl` `User-Agent`, which stays in the default share) or send a different `User-Agent`.

A request that did not name a crawler in its `User-Agent` but sends
`Sec-Fetch-Site: none` together with a `Referer` (#903) is held to
`CRAWLER_IMPOSSIBLE_HEADERS_PCT` of the global budget, in one bucket shared by
all such requests. `none` means a user-initiated navigation (a typed URL or a
bookmark), and a browser sends no `Referer` on one, so a real reader almost
never matches (8 requests in three days outside the crawl pools, #903); the
pair is a client faking a click.

The same bucket holds client hints that contradict the `User-Agent`: an
Android `User-Agent` whose `Sec-CH-UA-Platform` is not `"Android"`, or a
Windows one whose platform is not `"Windows"`. That is a client that rewrote
its `User-Agent` string and kept its real hints. Only those two pairings are
judged, and only when the hint is present: Firefox and Safari send no client
hints, Android's "request desktop site" sends a Linux `User-Agent` with
platform `"Android"`, and Android tablets send `Sec-CH-UA-Mobile: ?0`, so none
of those is a contradiction. On a day of production browser traffic
(2026-12-23, 54,601 requests) the check matched none. Any real reader who does
match is refused nearly every time while the bucket is busy, since the whole
class shares a few requests a minute; a browser extension that rewrites the
`User-Agent` but not the client hints is the likely case. The deferral log line
names the bucket, `rule="(impossible headers)"`, for both cases.

The bucket charges the global bucket but
not the unlisted pool, and a declared crawler keeps its own bucket. Like the
rest of the gate it does nothing while the global budget is `0`.

The global bucket, pool, overflow bucket, impossible-headers bucket and each
listed crawler's bucket are shared by all gunicorn workers of one web instance
through a small mapped file in `/dev/shm` (or the temp directory if absent).
The default name includes the PID namespace, master PID and budget layout.
With multiple instances behind a balancer, split the budget across them:
two instances with `CRAWLER_BUDGET_PER_MINUTE=50` have a combined rate of 100.
A bucket holds ten seconds of its rate, or one token if that is more. In any
window it admits at most the window's share of the rate plus that capacity.

For **one host-wide budget**, set `CRAWLER_BUDGET_SHARED_DIR` on every web
container to a bind mount of the same host directory, and give every replica
the intended whole-host `CRAWLER_BUDGET_PER_MINUTE`. For example:

```text
Host directory: /run/mimir-crawler-budget
Bind mount: /run/mimir-crawler-budget:/run/mimir-crawler-budget:rw
CRAWLER_BUDGET_SHARED_DIR=/run/mimir-crawler-budget
CRAWLER_BUDGET_PER_MINUTE=100
```

Provision that dedicated host directory at boot before either web service,
mode 0700, owned by the common mapped application UID/GID (the image uses
1001:1001). A host tmpfs such as `/run` avoids disk writes. Both containers
must see the **same backing directory**, not two private tmpfs mounts with
the same pathname. Use a local filesystem supporting mmap and POSIX record
locks, not network storage. Parent directories must be trusted. Keep the
directory alive independently of either service, for example with a
systemd-tmpfiles entry rather than per-service RuntimeDirectory cleanup.
Never remove or replace a budget file while any worker has it mapped: that
would split readers across old and new inodes. The app creates files with
mode 0600, refuses leaf symlinks and incompatible nonzero sizes, and does not
unlink them on exit.

Opted-in file names include the Linux host boot UUID, budget layout and
storage/algorithm version. Matching replicas reuse depleted buckets when a
worker or container restarts. A new boot gets new state even if the directory
was accidentally disk-backed. The startup check requires readable Linux
boot/time-namespace metadata, matching current and child time namespaces,
and a zero monotonic offset. These checks happen only at startup; requests
still use the existing mmap and lock. Unsupported or unverifiable clock
scope, missing/unwritable directories, symlinks and incompatible files log
`crawler budget: cannot share buckets` and fall back to private buckets at
`budget / WORKERS`. That preserves per-instance protection but **loses the
host-wide ceiling**: two failed replicas configured 100 can admit 200/minute,
plus their bursts. Monitor startup warnings.

The buckets for arbitrary unlisted names remain per worker, at their share
divided by `WORKERS` (the same setting as gunicorn `--workers`). Their
per-name aggregate can grow across replicas; the shared pool, overflow and
global buckets still cap the combined traffic. Listed percentages, their
order and other fixed-bucket settings must agree across replicas. `WORKERS`
is not part of the shared layout, so changing the worker count does not
reset fixed buckets.

Deploy a release supporting this setting **before activating the mount/env
configuration and whole-host budget**. During a rolling switch, an old
independent 50 and a new shared 100 can temporarily admit 150/minute plus
bursts. Changing the budget layout or storage version also creates separate
groups during overlap. Use a controlled cutover if a strict ceiling is
required throughout the change. Existing default deployments need no mount
or configuration change.

To pick a budget, measure the crawler's request rate in the access log first
(its `ua` field), then set the global budget to about a third of the combined
crawler rate and give each crawler a percentage of it (Applebot at about 9,000
an hour, 150 a minute, is a global 50 with Applebot at 100, or a global 100
with Applebot at 50). Watch its request rate and the `crawler budget:`
warnings (logger `mimir.web.crawler_budget`, at most one line a minute per
bucket per worker, with the deferred count split by the bucket that refused:
`own=` the crawler's own share, `global=` the global bucket at its priority,
`pool=` the unlisted pool; the header bucket's line reads `matched on request
headers, not User-Agent` instead of `crawler=<name>`) and adjust. Crawlers slow down on
`429`, so the rate should settle near the budget.

## Request classes

The crawler budget keys on a declared User-Agent. A client that presents as
a browser and spreads its requests over many addresses passes it, and a
per-address limit cannot see it either. It usually still sends one fixed
header shape, which a request class names:

```sh
mimir admin traffic add night-shape --sec-fetch-site none --referrer absent \
    --accept-language xx --path-not /static/            # observe (default)
mimir admin traffic list                                 # state, mode, expiry
mimir admin traffic update night-shape --mode budget --per-minute 120
mimir admin traffic update night-shape --mode deny
mimir admin traffic update night-shape --lifetime 7d     # re-arm from now
mimir admin traffic disable night-shape
```

Set fields are ANDed and compared as exact values (`Sec-Fetch-*` ignoring
case, `--ua-contains` and the path options as substring and prefix); there are
no regexes. The first
matching rule in creation order wins. A new rule observes, so start there and
read the access log's `rule` and `rule_action` fields before budgeting or
denying. A budget is one bucket shared by every web worker on the host through
the same directory as the crawler budget (`CRAWLER_BUDGET_SHARED_DIR`), with
the same per-worker fallback. Declared crawlers (whether or not the crawler
budget is on), requests the crawler budget's header bucket takes,
`/robots.txt`, sitemaps, health checks and static files never reach a rule.

`--referrer` takes `absent`, `present`, `self` or `origin`. `self` matches a
`Referer` naming the requested page itself: the host of `SITE_BASE_URL` with
the same path and query string, which is what a reload or an in-place retry
sends and a link click does not. `origin` matches a `Referer` that is exactly
the front page (the host of `SITE_BASE_URL`, path `/` or empty, no query) on a
request for a page the front page does not lead to, such as a message or a
thread. A browser on the front page sends that `Referer` to its links, its
Message-ID form and its icons, so those are spared; the form's redirect drops
the `Referer` for the message it opens. Without `SITE_BASE_URL`, `self` and `origin`
match nothing, and an enabled gate logs a warning saying so at startup.
Before 5.20.0 an unknown `--referrer` value reads as `absent`, so add an
`origin` rule only once every web container runs 5.20.0 or later, and
disable it before rolling back past it.

A rule stops applying at its `disable_at`, 7 days after `add` by default, and
the scheduler deletes it 7 days after that; until then `update --lifetime`
revives it. `--no-expiry` keeps a rule indefinitely. At most 16 rules exist at
once. Changing a budget rule's mode drops its rate.

| Variable | Default | Effect |
| --- | --- | --- |
| `TRAFFIC_RULES_ENABLED` | `false` | Master switch, on the web tier |
| `TRAFFIC_RULES_REFRESH_SEC` | 30 | How often each worker re-reads the rules; an edit applies within this |

## Reverse proxy

`TRUSTED_PROXY_HOPS` controls forwarded client address, scheme, and host handling.
Count only trusted proxies in front of the app. Restrict direct access to the
origin when relying on proxy headers; an exposed origin lets callers supply them.
This setting does not authenticate the country header.

### Caddy

```caddy
mimir.example.com {
    reverse_proxy 127.0.0.1:5000
    encode gzip zstd
}
```

See [the Caddy example](caddy/Caddyfile.example). For a single Caddy proxy,
set `TRUSTED_PROXY_HOPS=1`.

### nginx

The [nginx example](nginx/mimir.conf.example) includes TLS, compression, and
forwarded headers. Supply your certificate paths and hostname, then set the
proxy-hop count for your network.

## Routine operation

Use `docker compose exec mimir-tasks mimir <command>` for ad-hoc archive and
maintenance commands. The broker must be running. See
[archive administration](../docs/archive.md) and [operations](../docs/operations.md)
for reindexing, failure replay, cache warming, crawler policy, and diagnostics.
