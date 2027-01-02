# Changelog

All notable user-facing changes to mimir.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

Entries describe behaviour, schema, config, and CLI/route shape
changes, not internal refactors. Categories: **Added**,
**Changed**, **Deprecated**, **Removed**, **Fixed**, **Security**.

## [Unreleased]

## [5.20.1], 2027-01-02

### Fixed

- A request class in budget mode gives its token back when the request is answered with a permanent redirect that needs no database read: an old-style date URL (`/<inbox>/YYYY-MM-N`, with or without `/t`), `/favicon.ico`, and the router's own 308s (a year or month URL typed without its trailing slash, `/m`, or a URL with a doubled slash). A browser follows a redirect with the same headers, so with a low budget the page it led to used to be refused 429 even though the redirect had been admitted. The page behind the redirect is still charged. Redirects that look something up (Message-ID lookups, case or inbox canonicalisation, the bare inbox path) stay charged, so a client that never follows them still gets no free lookups. A declared crawler's budget is unchanged. No migration, no config.

## [5.20.0], 2026-12-31

### Added

- Request classes can match `--referrer origin`: a `Referer` that is exactly the front page (the host of `SITE_BASE_URL`, path `/` or empty, no query) on a request for a page the front page does not lead to. A browser on the front page sends that `Referer` to its links, its Message-ID form and the icons in its `<head>`, so those are never matched; a message or thread page claiming to come from the front page is. They are listed once, by endpoint, and a test fails if the front page's markup starts linking to, submitting to or loading anything outside that list (it reads markup, including htmx `hx-get` attributes; a request a script starts by itself is not covered, and the front page's scripts start none). Without `SITE_BASE_URL`, `origin` matches nothing, and the existing startup warning now names it. No migration. **Deploy order:** add an `origin` rule only once every web container runs 5.20.0, and disable it before rolling back. 5.19.0 reads an unknown `referrer` value as `absent`, so an `origin` rule there matches every request without a `Referer`. Wait an hour after the deploy too (or purge `/m/` at the CDN): lookup redirects cached before it lack the new header below.

### Changed

- The Message-ID form's redirect (`/m/?id=`) now sends `Referrer-Policy: no-referrer`, so a browser that applies a redirect's policy (Chrome and Firefox do) requests the message it opens without a `Referer`. Before, a lookup made from the front page reached the message page with the front page as its `Referer`, which is the shape `--referrer origin` matches. Other pages keep `strict-origin-when-cross-origin`.

## [5.19.0], 2026-12-29

### Added

- Request classes can match `--referrer self`, alongside `absent` and `present`: a `Referer` naming the requested page itself, meaning the host of `SITE_BASE_URL` and the same path and query string. It tells a page reloaded or retried in place apart from a click on a link to it. The host is checked because browsers cut a cross-origin `Referer` to the bare origin, which would otherwise read as a reload of the home page. Without `SITE_BASE_URL`, or with a `Referer` that cannot be parsed, `self` matches nothing. No migration.

## [5.18.0], 2026-12-25

### Changed

- The crawler gate's impossible-headers bucket (`CRAWLER_IMPOSSIBLE_HEADERS_PCT`) now also holds requests whose client hints contradict their `User-Agent`: an Android `User-Agent` whose `Sec-CH-UA-Platform` is not `"Android"`, or a Windows one whose platform is not `"Windows"`. A client that rewrites only its `User-Agent` string can no longer escape the bucket by picking an Android or Windows one; other operating systems are not judged. Requests without the hint (Firefox, Safari) are never judged, and Android's "request desktop site" and Android tablets do not match. No new setting; the bucket stays off while the global crawler budget is `0`. Request classes no longer see these requests, since the crawler gate owns them. The bucket's deferral log line now reads `rule="(impossible headers)"` for both cases instead of naming the `Sec-Fetch-Site` one.

## [5.17.0], 2026-12-25

### Added

- Operator-defined request classes, `mimir admin traffic {list,show,add,update,enable,disable,remove,prune}`, backed by a new `traffic_rules` table (migration `d4f1a7c2e9b3`). A rule matches requests that present as browsers on exact or substring header values (User-Agent, Accept-Language, the `Sec-Fetch-*` trio, Referer present or absent, path prefix) and observes them (log only), budgets them (429 past a per-minute rate shared by every web worker on the host) or denies them (403). Declared crawlers, whether or not the crawler budget is on, never reach a rule. A rule stops applying at its `disable_at`, 7 days after `add` unless `--lifetime` or `--no-expiry` says otherwise, and the scheduler removes it 7 days later (`TRAFFIC_PRUNE_EVERY`, hourly). Off unless `TRAFFIC_RULES_ENABLED=true` on the web tier; `TRAFFIC_RULES_REFRESH_SEC` (30) sets how soon an edit applies. At most 16 rules exist at once. Access log lines gain `rule` and `rule_action` (`observed`, `admitted`, `refused`, `denied`).

## [5.16.0], 2026-12-12

### Added

- Atom feed entries carry a `<summary>`: the opening prose of the message, skipping greetings, quotes, diffs and trailers, built the same way as the thread page's meta description excerpt. Only the newest 50 entries of a feed get one, because each is a read from the git mirror; the excerpt is cached per message for the feed window. A message that cannot be read costs its summary, never the feed. Entries were title-only before.

### Changed

- Atom entry IDs use the `SITE_BASE_URL` host as their RFC 4151 tag authority (`tag:ratatoskr.run,2026-12-11:lkml/18143676`) instead of the fixed word `mimir`, which named no domain. Every entry ID changes once, so feed readers that key on `<id>` show the current entries as new one time after the upgrade. A deployment without `SITE_BASE_URL` keeps `mimir`.

### Fixed

- Atom feeds strip the control characters XML 1.0 forbids. A subject carrying one (an encoded-word decoding to `\x01`, say) was written out raw and made the whole feed unparseable for strict readers; the new summaries would have made the same failure common, since kernel mail often pastes coloured build output with ESC sequences.

## [5.15.0], 2026-12-03

### Changed

- A message page whose thread page holds it is now `noindex` (a `<meta name="robots">` tag, and `X-Robots-Tag` on its `.md` form), and it no longer names a canonical, so the noindex cannot be read as applying to the thread page. The thread (`/t`) page is the one document asking to be indexed. Search Console listed about 45,000 of the site's URLs as "crawled, currently not indexed" on 2026-12-03, with 3 indexed. A message in a thread that cannot be ranked yet has no thread page, so it stays indexable with its own canonical. Message pages were already out of the sitemaps (#1089); links between pages are unchanged (#1310).

## [5.14.0], 2026-12-03

### Changed

- The crawler budget recognises the default `User-Agent`s of common HTTP libraries: `undici` (Node's `fetch`, which sends the bare name), `node-fetch`, `axios`, `Go-http-client` and `okhttp` join the default `CRAWLER_UA_MARKERS`, and a whole `User-Agent` that is just a marker with no version now counts like a `marker/version` token. On 2026-12-03 one `undici` client fetched a single page 45,112 times in under three hours with no limit applied. With the global budget set, these clients now draw on the default share like other unlisted crawlers; a deployment that sets `CRAWLER_UA_MARKERS` itself keeps its own list. A `CRAWLER_UA_BUDGETS` key equal to one of the new markers (`okhttp`, for example) is now refused at startup like any marker key; spell it with the slash (`okhttp/`) to give those clients their own percentage (#1303).
- The revision links carry accessible names that stand alone, so a screen reader listing a page's links no longer hears a run of identical "[diff against previous]" or bare "v3" entries: "Diff against previous for v3", "Go to revision v3", "Go to this post: re-post of v3 from 2026-10-30", and on a superseded revision's status line "Go to v8, which supersedes this revision". Each label starts with the link's visible words, so speech input still matches what is on screen. The visible text and the links are unchanged (#1306).

### Fixed

- A long last breadcrumb, such as a maintainer's name or a long subject, now wraps instead of pushing the page wider than a phone screen. A new browser layout test checks the maintainer profile at phone and desktop width with long values in every section (#1307).
- Thread pages no longer link the per-message `/api/<inbox>/metadata/<id>` and per-patch `/api/<inbox>/related/<id>` fragments as their no-JavaScript fallbacks; both now link the message page, which shows the same content. A search engine had listed those fragment URLs, and in the week to 2026-12-03 about 240 readers landed on a bare, unstyled fragment, most of them from Brave Search. A reader who still opens an article-id fragment (`metadata`, `body` or `related`) as a page (`Sec-Fetch-Dest: document`, no `HX-Request`) is sent to the message page with an uncached 301 (a dateless message, which has no message page, keeps its fragment and gets no fallback link); htmx and scripts get the fragment as before, now with `Vary: Sec-Fetch-Dest, HX-Request`. The per-endpoint Cache-Control policy no longer overrides a response's own `no-store` (#1302).

## [5.13.3], 2026-12-02

### Fixed

- Maintainer names written in quotes in MAINTAINERS (`"David S. Miller" <davem@davemloft.net>`, 83 `M:` and `R:` lines in the current file) no longer show the quotes in maintainer profile headings and page titles, the co-maintainer list, the thread page's maintainer card or structured data. The MAINTAINERS parser revision is now part of the rules version, so the first MAINTAINERS check after the upgrade reloads the rows by itself, with no forced reparse; like a MAINTAINERS change, that moves the rules version once, so cached counts and message-page ETags keyed by it refresh.

## [5.13.2], 2026-12-02

### Fixed

- On a thread page, a superseded revision's status line (`Superseded by vN ... [go to vN]`) now links vN's thread page, the same link the revisions fold gives it, instead of vN's message page. The same holds for the per-message details a thread page loads. Message details loaded outside a thread view keep the message-page link.

## [5.13.1], 2026-12-01

### Fixed

- Trailers written with `torvalds@linuxfoundation.org`, a misspelling of Linus Torvalds's address, now fold into his identity, so their Acked-by count toward his maintainer profile, front-page review count and reviewer page. Production held 148 such trailers on 2026-12-01, 12 of them Acked-by. Mimir reads a short list of its own `.mailmap` lines after the kernel's, for public aliases upstream does not carry, and this is the first. The pairs reload on the first MAINTAINERS check after the upgrade, which also moves the rules version, so cached counts and message-page ETags keyed by it refresh once.

## [5.13.0], 2026-12-01

### Added

- Maintainer profiles (`/maintainers/<address>`) show the last 30 days of activity: the newest 15 messages the maintainer sent and the newest 15 messages carrying their Reviewed-by, Acked-by or Tested-by, with window totals. They also show the maintainer's pull requests to Linus this cycle with their state, a seven-day message count, busiest inbox and last activity for each maintained subsystem, and links to co-maintainers. A new hourly slow-tier target, `maintainer_recent (30d)`, computes all of it except the co-maintainer list; requests only read the cache, and compute only that list on a miss (one indexed query, cached with the MAINTAINERS rules version). On production (2026-11-30) the window held 216,643 articles and 61,860 review trailers; its two queries took about half a second, with author parsing in Python on top.
- Year archives (`/<inbox>/<YYYY>/`) list the year's ten busiest threads (by messages that year, in that inbox), the ten subsystems its patches touched most, and the Linux releases tagged that year, linked to their release history pages. Threads and subsystems come from one row per inbox-year, cached for 30 days once the year is closed and hourly while it is open, keyed by the MAINTAINERS rules version. The hourly slow warm keeps the open year's row (and its monthly counts) filled under a new `year archive (current year)` target; a closed year's cold row is computed on the request. A thread whose `thread_root_id` is only partly materialised is left out of the busiest threads rather than counted short and linked to a thread page that lacks its unrooted messages. Measured on production for lkml 2025 (2026-11-30): 0.63 s and 0.81 s of SQL plus about 2 s of path matching (laptop figure), next to the existing 0.73 s monthly count. Releases are read from a new row the existing `front_releases` fast-tier target fills (#1288).
- Each `/sitemap-maintainers.xml` entry carries a `<lastmod>`: the date of the profile's newest 30-day posting or review, the same date as the page's structured-data `dateModified`. Profiles with no activity in the window stay undated.

### Changed

- Subsystem dashboards (`/<inbox>/subsystems/<name>/`) describe their own data in the meta description (patches this week, reviewed patches awaiting pickup, quoted as "10+" when the ten-row queue is full, the most active reviewers, by display name only) instead of a fixed sentence, carry `CollectionPage` structured data whose `dateModified` is the same date as the inbox sitemap's `<lastmod>`, and are served `public, no-cache` with an ETag over the rendered body (was `public, max-age=600` with no validator), so conditional requests get a 304 until the page changes. No new queries: the weekly figure and the date come from the activity row the sitemap already reads (#1286).
- Maintainer profiles are served `public, no-cache` with an ETag over the rendered body (was `public, max-age=600` with no validator), so conditional requests get a 304 until the page changes. The meta description leads with the 30-day message and review totals, and the structured data names the maintained subsystems as `knowsAbout`. The recent-messages section no longer depends on someone having fetched the maintainer's Atom feed.
- Month and year archive meta descriptions are built from the page's data: message and thread counts, the busiest month for a year, and the busiest thread subjects, within 160 characters, with addresses hidden as the page's redactor hides them. They were fixed templates ("Threads on netdev for November 2026."). A closed year archive sends `Cloudflare-CDN-Cache-Control` with its sitemap entry's origin TTL (up to 30 days); the open year is unchanged (#1288).
- The `sitemap:maintainers` slow warm target is folded into `maintainer_recent (30d)`, which writes the sitemap from the rows it computes.
- `/inboxes/`, `/subsystems/` and `/maintainers/` have their own meta descriptions instead of the home page's: the inbox count and the busiest lists over 30 days, or this week's active count and the busiest subsystems or most active reviewers. Their letter and search pages count their own slice, and attachment previews name the file (#1289). The three directories are served `public, no-cache` with an ETag over the rendered body (was `public, max-age=300` with no validator). A test now fails if any page template other than the home page falls back to the default description.
- Inbox landing pages (`/<inbox>/`) describe the last seven days in their meta description: the message count, the busiest thread with its reply count, and the newer of the latest pull request and release announcement, within 160 characters and with hidden addresses redacted. A quiet week keeps the all-time sentence. The page is served `public, no-cache` with an ETag over the rendered body (was `public, max-age=60` with no validator), so a revalidation is a 304 until the page changes (#1287).
- dulwich 1.2.21 to 1.2.22 (patch release, #1283).
- Internal refactor, no change in behaviour: checks that were repeated in several places now each live in one shared helper. These are the page count shared by the thread pager and the sitemaps, the inbox-membership 404 and the conditional-GET 304 used by the message, thread, attachment and API routes, the subsystem path-glob SQL predicates, the daily-volume sparkline query, and the broker error text in the `admin` CLI (#1282).

## [5.12.0], 2026-11-30

### Changed

- Thread page titles name the inbox: `<subject> | <inbox> | <site>`. A thread cross-posted to several lists has its own page in each, and those pages shared one title, which Bing reports as duplicate titles. The subject is shortened so the whole title stays within 65 characters, page numbers included. Message page titles are unchanged.
- Thread and message page meta descriptions are longer, up to 160 characters. A thread description now gives the participant count and date span, and page 1 adds the opening prose of the first message. A message description adds the opening prose of that message. Quotes, patches, trailers and signatures are left out, and addresses are hidden as they are on the page. Bing Webmaster Tools had flagged thread descriptions as too short: the 50 pages in its report measured 53 to 99 characters.

## [5.11.0], 2026-11-27

### Changed

- Inbox page titles now say "mailing list archive". Year and month titles put the list name first. Open Graph and Twitter titles use the same wording (#1276).

## [5.10.0], 2026-11-27

### Changed

- The front page title now reads "Linux kernel mailing list archives, subsystems and merge window" (the social-card title follows). The merge-window section ends in a "Full merge-window view" link, and a "Latest mainline releases" list shows the five newest releases with their dates and an "All releases" link. The list comes from one cache row the per-minute warm step fills, so a request never opens the Linux repository, and the list is absent until the first warm run. It lists the releases the release history page lists, so a new release appears once its history is recorded, within about an hour (#1273).

## [5.9.0], 2026-11-26

### Changed

- Before upgrading, check inbox names. An inbox called `inboxes`, configured or stored, stops 5.9.0 from starting. Run `tools/check_inbox_namespace.py` from the new checkout as described in docs/operations.md (Check inbox names before upgrading directory routes). Rename any conflict on 5.8.0, before upgrading, with `mimir admin inbox update inboxes --rename <name>` and change the matching `INBOXES` key; 5.9.0 will not start with that name, and its admin commands refuse it even as a rename source. The inbox's old URLs are not redirected (#1267).
- The front page shows cached Linux merge-window status, queued patches and subsystem totals, merged and waiting pull requests to Linus, and linux-next freshness. Cold cache rows omit their figures without running computations on a request; a per-minute background step fills them within about a minute of each tree walk or new pull-request mail (#1266, #1270).

- The front page no longer lists every inbox: the list, with its find and sort controls, moved to the new `/inboxes/`, linked from the front page's inbox count and from a line under the busiest cards. At 203 inboxes it was 203 of the front page's 243 links, and with the inbox `ItemList` in its JSON-LD (which moves to `/inboxes/` too) about 60% of its 115 KB (measured 2026-11-26). Busiest this month shows 8 inboxes instead of 6, laid out one, two or four to a row by width (four from 1024px), so eight cards fill whole rows; before, a 1024px to 1535px window showed six as 3+3. `/inboxes/` is in `/meta-sitemap.xml`. `inboxes` is now a reserved root name, so an inbox can no longer be called that (#1267).

## [5.8.0], 2026-11-26

### Changed

- The crawler budget now gates a User-Agent that carries a contact URL (`+http://` or `+https://`) after a `Name/` token, that has a product token ending in `search` or `crawl` (`Epochal-Search/1.0`), or that has a bare `bot`, `crawl` or `search` and does not start with `Mozilla/`. A Chrome-looking crawler with `+https://crawler.epochal.com` sent about 52,000 requests a day, all answered, and was missed before. Each gets its own bucket in the default share and the unlisted pool; browsers, `CUBOT X30` included, stay ungated, and `CRAWLER_UA_EXEMPT` still wins. Client-triggered fetchers such as `Claude-User` and `ChatGPT-User` are gated now too, well below one share at today's volume. Before upgrading: `search` and `crawl` join the default `CRAWLER_UA_MARKERS`, so a `CRAWLER_UA_BUDGETS` key equal to either is now refused and no service starts; rename such a key (for example to `crawl/`). A custom `CRAWLER_UA_MARKERS` replaces the default, so add `search` and `crawl` to it; the contact-URL and bare-word rules apply whatever it lists, and only `CRAWLER_UA_EXEMPT` excludes a User-Agent from them (#1263).
- `/merge-window` lists a larger subsystem's newest 10 postings, and a smaller subsystem's disclosure holds only a link; both link to the subsystem's new page, `/merge-window/subsystems/<anchor>` (noindex), which lists every posting. With JavaScript the links load the rows in place instead. The page measured 1.28 MB of HTML at v7.4-rc4, close to the 2 MB Googlebot reads; the same data comes to an estimated 650 KB. The counting note now comes before the list, and the front page has a described link to the merge window (#1259).

### Fixed

- A User-Agent of a few thousand characters such as `a.-a.-a.-` repeated could keep a web worker busy for a good part of a second, because the crawler product-token match rescanned it from every word boundary. The match is now linear in the User-Agent, and only its first 512 characters are classified (#1263).

### Removed

- `/sitemap.xml` no longer lists the sixteen `/sitemap-series-diffs-<h>.xml` urlsets (#846), and those URLs return 404. The cached index can still list them for up to an hour after the deploy. About 200,000 generated diff pages were competing with thread pages for crawl attention. The diff pages themselves are unchanged: still served, self-canonical and linked from the revisions fold (#1260).

## [5.7.0], 2026-11-24

### Added

- Atom feeds and year/month archive pages use content-based ETags for conditional GET and HEAD responses, preserving feed link deadlines and archive cache lifetimes (#1256).

- Sitemap responses carry content-based ETags and return empty 304 responses for matching `If-None-Match` requests. Date-only conditional requests remain full responses because content and release dates do not track every sitemap change (#1254).

## [5.6.0], 2026-11-24

### Added

- Directory roots show up to 50 linked maintainers or subsystems with positive seven-day activity, ranked by review trailers or messages. Unavailable activity leaves the roots as letter indexes (#1251).

- Message and thread sender names link to servable profiles for exact current maintainer addresses, preserving display redaction and keeping reviewer-only senders unlinked (#1249).

- Maintainer profiles show up to 15 recent messages from the cached cross-inbox feed, with richer titles, descriptions and activity dates in structured data. Cold profiles keep their existing metadata without running the feed query (#1250).

### Changed

- Runtime dependency refresh: SQLAlchemy 2.1.8 to 2.1.9 and pydantic 2.14.3 to 2.14.4 (pydantic-core 2.50.5), both patch releases (#1248).

## [5.5.1], 2026-11-23

### Changed

- Remove `/llms.txt` from the search sitemap. Its route and `robots.txt` discovery remain available to agents (#1243).
- Meta-sitemap subsystem targets use cached activity dates from their selected inbox. Activity date changes, cache fills and expiry update the origin sitemap immediately, while missing or ambiguous activity stays undated (#1242).

## [5.5.0] - 2026-11-22

### Added

- Cross-inbox Atom feeds for current maintainers include mailmap sender aliases and are advertised on their profiles. Feeds contain up to 1,000 messages sent in the last five days, with cross-posts shown once (#1237).

### Fixed

- Cyclic message parents no longer expand the thread tree through the recursion limit or corrupt reply indentation. Ingest and replay ignore self-parent references, and a one-off broker startup migration clears existing exact self-parent edges without changing inbox membership or thread roots (#1238).

## [5.4.0] - 2026-11-21

No migration, no backfill and no cache version bump.

### Added

- Maintainer profile subsystem labels link to the same dashboard selected by the directory and sitemap when warmed targets are available. Missing or expired activity keeps labels as plain text (#1227).

### Changed

- Subsystem and maintainer directories show all 27 initial buckets in a stable grid. Empty buckets are muted text, while occupied buckets remain links (#1208).
- Inbox and author feeds reuse their canonical links for up to five minutes, including when warmed by the scheduler. New listing entries and thread page-size changes refresh the links immediately, while expired entries still leave the five-day window on each request. HTTP caches receive only that snapshot's remaining lifetime (#1230).

### Fixed

- Reduced historical subsystem-posting query work by testing the stored patch flag directly and choosing between path and inbox reads using bounded work estimates (#1215).

## [5.3.0] - 2026-11-21

### Changed

- Inbox and author Atom feeds contain the newest 1,000 messages from the last five days. Each entry links directly to the canonical thread page holding that message, with its message anchor. Entry IDs remain unchanged (#1226).

## [5.2.0] - 2026-11-19

### Fixed

- The subsystem pages no longer call Python from inside a database query, which is what let two background jobs deadlock (5.1.2 worked around it). Whether an article counts as a patch in recent postings is now stored with the article: `articles` gains a `canonical_patch` column, filled at ingest and by `backfill-patch-series`. The migration fills it for every stored article before the broker starts serving, so the first start after this deploy takes longer: about a minute for the migration on the production archive, extrapolated from a measured 24 s read on production and a 1M-row synthetic run, so treat it as a floor, plus the usual full ANALYZE after a migration. The fill commits per batch, so the WAL stays small. The 5.1.2 workaround stays until production has run without the Python call. Rolling back needs `alembic downgrade a3c1e5f7b9d2`, run from this image in the broker service (with `MIMIR_IS_BROKER=true`, while the broker itself is stopped) before the older image starts (the older broker does not know the new revision and refuses to start). The downgrade drops the column, which rewrites the `articles` table in one transaction: roughly 50 to 75 s on the production archive (extrapolated from a synthetic run), with the WAL growing to about the size of that table. Closes #1221.

## [5.1.2] - 2026-11-19

### Fixed

- Warming the subsystem pages could hang two background jobs for hours, which stalled database maintenance and slowed the whole site until the broker was restarted. The broker's read connections no longer keep a statement cache, which removes the deadlock at the cost of preparing each query again. Refs #1221.

## [5.1.1] - 2026-11-17

### Fixed

- The front page of a large inbox such as lkml computes its most active threads and 30-day volume in a fraction of the time. Both used to read every message of the inbox; above 100,000 articles they now start from the date index, as the subsystem pages already did. Tracked authors, the per-author feed and the author search view do the same for inboxes of a million articles or more: faster for prolific authors, slightly slower (about 0.3 s) for authors with few recent messages. Smaller inboxes, and inboxes whose size is not yet known, read as before, and the figures and their order do not change. Closes #1218.

## [5.1.0] - 2026-11-17

No migration, no backfill and no cache version bump.

### Added

- The Releases pages share a Merge window and History tab bar. A release's page links the neighbouring releases the history lists, labelled Older and Newer, above its heading and again after its messages; it skips releases the history leaves out, and the newest links on to the current merge window. The merge window and release pages open with a short list of links to their sections.
- The directories, maintainer profiles, release pages and subsystem dashboards carry a breadcrumb. The `h` key goes to the page's parent there and on the merge window and release history, which rely on their tabs instead of a breadcrumb. It used to do nothing outside an inbox.

### Changed

- The site navigation is two rows. The top row links Subsystems, Maintainers and Releases on every page, so readers who land on a thread can reach the directories; before, the directories were linked only from the front page. Inside an inbox a second row holds the list's dashboard, today, yesterday and its subsystems menu, now labelled "subsystems in <list>" and listing both the list's active subsystems and the site-wide directory. The "Merge window" nav link is now "Releases". The phone menu toggle is gone: the section links take their own line on a phone.
- Dependencies move up: gunicorn 27.0.1 and pydantic-settings 2.16.3. Gunicorn 27 parses requests more strictly: it answers 400 to a request whose `Transfer-Encoding` does not end with `chunked`, or whose `Content-Length` is not plain digits, and 414 to an over-long request line.

### Fixed

- Sparse subsystem triage queues avoid scanning the inbox history or the whole date window on a cold dashboard request. A bounded path-index check retains the existing query plan for broad subsystems; recent-posting eligibility callbacks also skip unrelated and excluded paths. Queue contents, paging and cache lifetimes are unchanged (#1215).
- Subsystem dashboards use date-index reads for their seven- and thirty-day sections on medium-sized inboxes, avoiding repeated scans of the entire inbox history. Recent postings on known-small inboxes use inbox membership to bound path matching. Posting contents and cache lifetimes are unchanged.
- The subsystem and maintainer directory breadcrumbs named a hard-coded site instead of the configured `SITE_NAME`.

## [5.0.0] - 2026-11-16

### Added

- Global subsystem and maintainer directories link from the front page, include quiet entries, and offer directory-wide search, per-letter filtering and alphabetical or activity sorting. Search matches names and visible maintainer addresses across all initials, with up to 200 results. Subsystem rows choose the busiest mirrored inbox or a mirrored MAINTAINERS list; maintainer rows show subsystem ownership and weekly review trailers, including reviewers who authored no messages (#1206).

### Changed

- Per-inbox subsystem URLs use `/subsystems/`; the old `/subsystem/` paths redirect permanently while preserving query strings. Root route names are reserved for the application, so operators must check configured and stored inbox names before upgrading. The pre-upgrade checker, `tools/check_inbox_namespace.py` (see the operations guide), reports collisions without changing them (#1206).
- Weekly subsystem activity caches retain every match instead of truncating each inbox and the global ranking at 100. Front-page display limits stay unchanged; aggregate message totals now include contributions previously excluded by that cutoff. The new activity cache keys start empty, so run a slow cache warm right after upgrading; otherwise activity stays unavailable until the next scheduled slow warm. Per-inbox subsystem indexes show the busiest 100 with the full active count and a link to the global directory (#1206).

### Fixed

- Activity caches refill after a MAINTAINERS reload instead of leaving subsystem and maintainer activity unavailable until the next scheduled slow warm (#1206).

## [4.2.1] - 2026-11-16

### Fixed

- The front page's maintainer activity section sat flush against the subsystem list above it. It now uses the same bar rows and spacing as "Active subsystems this week", with the review-trailer count beside each name.

## [4.2.0] - 2026-11-16

### Added

- The front page shows up to twelve current maintainers with the most messages authored in the past seven days, alongside counts of Reviewed-by, Acked-by and Tested-by trailers carried by messages in that window. Cross-posts count once, kernel mailmap aliases fold into current maintainer identities, and names link to maintainer profiles. The section appears after slow cache warming (#1202).

## [4.1.0] - 2026-11-15

### Fixed

- `CRAWLER_UA_BUDGETS` and `CRAWLER_UA_MARKERS` now refuse `(impossible headers)` and `(other crawlers)` case-insensitively, the labels of the crawler gate's own shared buckets. A crawler with such a key was charged to the impossible-header bucket, or caused HTTP 500 responses when that bucket was disabled; such a configuration now fails at startup (#1196).

### Changed

- The broker now writes every thread's stack to its log the first time it reports a job as stuck, the same dump SIGUSR1 gives, so a hang is on record without an operator signalling the broker before a restart. Repeat reports for the same job do not dump again (#1195).

## [4.0.2] - 2026-11-14

### Fixed

- MAINTAINERS-only `update-mainline --skip-commits` runs no longer restart any tree's commit-walk interval, including forced reloads. Successful commit walks still advance their timestamp even when no new commits are found (#1192).

## [4.0.1] - 2026-11-14

### Fixed

- Routine slow cache warming now emits one handler timing line at INFO instead of duplicate WARNING lines. Target failures still warn, including fast failures; slow failed warm replies, failed delivery and non-warm RPC warnings remain visible (#1187).
- Successful MAINTAINERS reloads now log their tree, HEAD, subsystem count and forced status at INFO in the broker after both derived-cache invalidations commit. Unchanged loads stay silent (#1188).
- `update-mainline --force` now bypasses every tree's walk interval as well as the unchanged MAINTAINERS check, without rewinding commit cursors and while honoring phase skip flags. With `-v`, ordinary runs log cadence-skipped trees at INFO with their last-walk age and interval (#1186).

## [4.0.0] - 2026-11-14

### Removed

- Retired the external `cache_delete`, `cache_delete_for_inbox` and `cache_purge_expired` broker operations and their deferred completion machinery. Old requests return `UnknownOp`; cache sets and ping remain supported. Invalidation within broker operations still waits for commit and returns actual deletion counts, and background expiry cleanup keeps its startup and 60-second schedule. Operator probes must use supported operations; rolling upgrades must also update task containers older than 3.51.0 that still send the trailing purge (#1180).

## [3.51.0] - 2026-11-13

### Changed

- The broker now attempts expired-cache cleanup on startup in the background and every 60 seconds after the previous attempt completes, independently of cache warming. Cleanup defers while VACUUM is active or the writer queue is full, and keeps at most one admitted purge pending. `warm-cache` no longer requests or reports expired-row purges; nonzero cleanup counts appear in the broker log instead. Existing cache deletion and purge RPCs remain available (#1174).

## [3.50.3] - 2026-11-13

### Fixed

- Cache deletion and expired-row purge RPCs no longer hold up page cache writes or health checks while the database writer is busy and its queue has room. Deletion replies still wait for commit and retain their row counts. Saturated invalidations wait for admission so deletes are not lost; slow clients cannot monopolize deferred reply delivery, and an incomplete shutdown drain is logged (#1169).

## [3.50.2] - 2026-11-12

### Changed

- Cold subsystem dashboards on very large inboxes (lkml-sized, 1M articles or more) load faster. Active threads, daily volume and active reviewers now walk the date window instead of every message of the inbox, and the needs-attention and quiet lists test inbox and path membership before the engagement checks. Smaller inboxes keep their current queries. The unused trailer summary is removed from the cached triage lists; the new cache namespace starts cold and background warm-cache runs repopulate it. On lkml, those three sections went from seconds to tens of milliseconds in a read-only A/B (#1156).

- Cold subsystem dashboards find the newest postings in a bounded date window before looking through the full archive. Selected series keep their complete matching counts and previews, and quiet subsystems fall back to older postings (#1165).

## [3.50.1] - 2026-11-12

### Fixed

- A cache miss no longer makes the viewer wait while the database writer is busy (for example during ANALYZE). The cache write is still queued and committed, but the page does not wait for it. If the writer queue is full the write is dropped and logged as `cache_set dropped: writer queue full`; that line shows how often it happens. A write that fails after the page was served is logged as `cache_set failed` (#1157).

## [3.50.0] - 2026-11-11

### Changed

- Serve the pinned HTMX 4.0.1 and Pico CSS 2.1.1 files locally, so visiting a page no longer contacts unpkg or jsDelivr for scripts or styles. Content Security Policy permits only same-origin scripts and styles, and the privacy notice reflects the removed frontend CDN requests (#1149).

- Cold subsystem dashboards load activity, volume, and reviewers without scanning matching paths across the entire archive. Patch series status also looks up the latest revision once per selected series and patch position (#1150).

- The front page uses the last warmed inbox volumes while the slow cache warmer refreshes them, so requests skip expensive volume queries (#1150).

- The web container writes its other log records (such as crawler budget deferrals and tracebacks) as one JSON object per line, with `ts`, `level`, `logger`, `msg` and, for an exception, `exc`, so every application line parses like the access log. The image's gunicorn command uses the new `mimir:create_web_app()` factory; the CLI's log format is unchanged.

## [3.49.2] - 2026-11-10

### Removed

- `mimir doctor` no longer prints the `SECRET_KEY` row. It could only ever report `ok`, because startup already fails on a missing or short key (#1145).

## [3.49.1] - 2026-11-10

### Fixed

- Commits whose trailer reads `Link: http://lkml.kernel.org/r/<msgid>` (or `https`) now count as message references, like the lore and patch.msgid.link forms. The tip tree and Andrew Morton's scripts used that form from about 2011, so older release history pages showed few or no references. Other `lkml.kernel.org` paths are not Message-IDs and are still skipped, including `/n/tip-...@git.kernel.org`, tip-tree tags that match no posted message. `Link: https://msgid.link/<msgid>` (b4's alias of patch.msgid.link, also with `/r/`) and `Link: https://patchwork.freedesktop.org/patch/msgid/<msgid>` (used by i915, xe and other drm commits) count too; `/patch/<number>` and `/series/<number>` links on that host name no Message-ID and are still skipped. Trailers that write `@` as `%40` count too. In a message body these URLs now get a `(local)` link; the message lookup already accepted them (#1142).

### Upgrade notes

- After deploying, run `update-mainline --rewalk` once. The walker's cursor only moves forward, so commits already walked keep missing these references until it reads them again; existing rows are kept. A rewalk walks every tree and takes a long time (the Linus tree alone took about 13 minutes on production in 2026-10); past the CLI's 600 s timeout the command exits with `rpc timed out` while the broker keeps walking, so judge completion from the broker log. Nothing else is needed: each release's recorded references and subsystem grouping are cached for 24 hours, and the hourly background warm recomputes them from the new rows as they expire, so release history pages pick them up within a day.

## [3.49.0] - 2026-11-09

### Added

- Release history pages group a release's archived references by primary subsystem, on page 1, with the same rows, bars and "N smaller subsystems" group as `/merge-window`. Bars are relative to the release's largest subsystem and say so; a release with only a handful of references gets a one-line note instead of a table. The grouping is cached with the release's recorded references and refreshes with them. A request never computes it: the hourly background warm fills missing ones, newest release first, within a time budget, and until a release has one its page shows no subsystem section (#1136).
- Release history pages list the release's pull requests to Linus, on page 1, with the same cards as `/merge-window`: Merged, Not merged in vN, Unclear and Rejected. They are classified with the live page's rules, from 14 days before the previous release (merge-window pulls are often sent in its last rc week) to the release; pull requests sent in the 14 days before a release count for it only if they made it in or Linus rejected them by the tag, otherwise for the next release, so each is on exactly one page. A muted note says how they are counted and, decided from the release's own data, why many are Unclear where pull requests name no commit (before about 2012) or pr-tracker-bot never replied (before late 2018). The hourly background warm classifies each release once, a day after its tag, newest first, within a time budget, and keeps the result; a page view never reads a mail, and until a release is classified its page shows no pull-request section (#1135).

### Changed

- The "Not merged in vN" card on a release history page is grey, like the superseded badge in both colour schemes, so a pull request that only missed that release does not read like a failure. Merged, Unclear and Rejected look as before, and `/merge-window` is unchanged (#1139).
- The release history index and `/meta-sitemap.xml` list only releases with a Git range and at least one recorded mailing-list reference or classified pull request to Linus (#1135), chosen by one shared rule so the two always agree. Releases not yet calculated are left out until the background warm fills them in, instead of showing "Not calculated yet" rows; a note above the table gives how many releases are shown and checked. Detail pages for other releases stay reachable by URL (#1130).

### Fixed

- Correcting the lower tag of a preceding release's Git range invalidates the affected pull-request classification, without discarding unrelated release statistics. Historical pull cards also omit messages whose current metadata no longer supplies a valid date, preventing dead links after reindexing.
- Concurrent requests for a release history page whose Git range is not cached yet now share one `git rev-list` walk across the web workers of a container, instead of each starting its own. Waiting and walking share the 30 s Git budget, so a request still fails with a retryable 503 rather than reaching the worker timeout (#1130).

## [3.48.0] - 2026-11-08

### Added

- Linux release history at `/merge-window/history`, with release dates, merge-window and stabilization durations, observed RC tags, Git commit counts and recorded mailing-list references. Release detail pages link to the current archived conversations. Missing historical metadata is shown as unavailable; cold calculations fill in the background (#1126).

## [3.47.0] - 2026-11-08

### Added

- Sending `SIGUSR1` to the broker writes every thread's Python stack to its log and leaves it running, so a hung worker can be located before a restart discards the evidence. See `deploy/README.md` (#1123).
- The broker logs a WARNING for any job still running past its op's client timeout (300 s for warm ops), naming the worker thread, the op and its target. It repeats every `BROKER_STUCK_JOB_WARN_INTERVAL_SEC` (default 300) until the job ends. Before this, a job that never finished never logged (#1123).

### Changed

- A broker RPC timeout error now names the request, for example `rpc timed out after 300.0s: warm_subsystem rpc_id=7 inbox_name=lkml subsystem_id=42`, instead of only the timeout (#1123).

## [3.46.0] - 2026-11-07

### Added

- A 180x180 PNG touch icon cropped from the existing Ratatoskr illustration is linked from every page and served at both `/apple-touch-icon.png` and `/apple-touch-icon-precomposed.png`, with the same one-week cache lifetime as the other icons (#1117).
- `CRAWLER_UA_EXEMPT` configures case-insensitive User-Agent substrings excluded from crawler classification. The default exempts The Lounge IRC Client's user-triggered link previews before their embedded Facebook or Twitter tokens match, without spending crawler tokens. An environment JSON list replaces the default; `[]` disables UA exemptions. The separate impossible-headers check still applies (#1116).

### Changed

- Routine broker idle-connection closes log at DEBUG instead of WARNING. Oversized requests still warn, and connection handling and timeout limits are unchanged (#1115).
- Access records include the raw query string separately from the path, so diff parameters, filters and paging can be reproduced. Inbox search queries are omitted even on failed requests; search-page referrers lose query strings and fragments. The privacy notice now describes these application-log exclusions (#1114).

## [3.45.0] - 2026-11-07

### Changed

- Month archive pages send an age-based Cloudflare edge TTL: 10 minutes for the current or a future month, one hour for the previous month, and one week for older months. Browser caching stays at 10 minutes. A month-only Cloudflare Cache Rule must enable HTML caching and honor the origin TTL; cached old months can lag replies or late mail by up to a week and must be purged after template changes (#1109).
- The access log no longer records successful `/healthz` requests, which outnumbered all other requests combined in production. A failing `/healthz` is still recorded (#1110).

## [3.44.0] - 2026-11-06

### Changed

- Upgrade HTMX to 4.0.1. Back and forward navigation refetch pages instead of keeping page copies in browser session storage; the privacy notice now describes that behavior. Message and series navigation retain partial swaps, keyboard controls, and native links and forms. Failed requests preserve the current page and URL.

- SQLite writer connections, including VACUUM's raw connection, limit retained journal allocation to 64 MiB at a safe WAL reset. An oversized post-VACUUM WAL can shrink after blocking transactions release, checkpointing finishes and writing resumes, without closing idle connections. This does not cap peak WAL growth or guarantee immediate reclamation; busy checkpoint warnings now describe that distinction (#1103).

### Fixed

- Conditional requests accept weak ETags on message, thread, message-body and merge-window responses, avoiding full renders when a matching validator was weakened by compression at the edge. Full HTML, HTMX and Markdown validators remain distinct (#1104).

## [3.43.0] - 2026-11-06

### Changed

- Refresh Dulwich to 1.2.21, SQLAlchemy to 2.1.8, Pydantic to 2.14.3 and its core to 2.50.4, typing-inspection to 0.4.5, and Ruff to 0.17.4. The patches include Dulwich pack-index validation and SQLAlchemy's Python 3.15 connection-pool cleanup fix.

### Added

- `CRAWLER_BUDGET_SHARED_DIR` lets same-host web containers share one fixed crawler budget through a common local directory. Matching replicas retain depleted buckets across worker/container replacement; unset preserves per-instance isolation. Provision the mount before opting in and specify the whole-host budget on each replica. Unverifiable Linux clock metadata or inaccessible storage logs a warning and falls back to per-worker buckets, which cannot guarantee a host-wide ceiling (#1028).

### Fixed

- Archive listings, yearly sitemaps, subsystem path matches and reviewer pages retain bounded index seeks on SQLite 3.54 as well as 3.53. Reviewer lookups start from matching trailers instead of walking every message in the inbox; yearly sitemap roots remain inbox-driven while monthly roots stay date-driven (#1093).

## [3.42.0] - 2026-11-05

### Removed

- `/messages-sitemap.xml` and every `messages-sitemap*.xml` archive file now return 410 Gone. All 3,339 files were empty once the thread-root backfill finished. robots.txt and `/llms.txt` no longer name them, and a thread whose backfill has not reached it is in no sitemap until it is ranked. The sitemap cache keys were renamed, so the cache starts cold for the sitemap and its archive files until warm-cache refills them (#1089).

  **Operator step:** remove `messages-sitemap.xml` from Google Search Console and, if it was submitted, from Bing Webmaster Tools.

### Added

- Old `/maintainers/<retired address>` URLs now redirect with a 301 to the maintainer's current profile, using the kernel's `.mailmap` to find it. Addresses that do not map to an addressable current maintainer profile still return 404. The first MAINTAINERS reload after the upgrade also loads the `.mailmap` (#1069).

### Changed

- `/sitemap.xml` lists the site files first, then the inbox files, then the archive files with the newest period first, so crawlers that read only the first part of it reach the pages that matter. Files for a year after today, from mis-dated mail, go last. Each `/<inbox>/sitemap.xml` lists its highest-priority entries first. No URL or `<lastmod>` changes (#1085).

- Archive sitemap files now stay cached by the age of the period they cover, not for an hour: the open and previous period keep one hour, a period that ended up to 2 months ago gets a week, up to a year two weeks, and older a month. The year file, the month file and the month's root list share that TTL. `/sitemap.xml` therefore keeps its `<lastmod>` for old files instead of losing it an hour after the last crawler fetch. Each archive file also sends `Cloudflare-CDN-Cache-Control: max-age=<that TTL, at most one week>`; `Cache-Control: public, max-age=300` is unchanged, and the index, the hub, meta, maintainers and series-diff sitemaps are untouched (#1088).

  **Operator step:** the Cloudflare Cache Rule for these XML paths must take its Edge TTL from the origin ("Use cache-control header if present"), not a fixed override, or the new header is ignored. A future release that changes what archive files contain (URL shapes, the render cap) must purge the sitemap paths at the edge: a cache-key bump drops origin rows but cannot drop an edge copy, which can live up to a week.

### Fixed

- The subsystem dashboard's "Active reviewers" list shows one row per person when the kernel's `.mailmap` maps several of their addresses together, with the attestation counts added up. The row shows the canonical address (or its hidden placeholder), never a retired one. The reviewer page, maintainer profile review activity and lifecycle pill counts are covered below (#986).
- The reviewer page for an address now includes the attestations made under every retired address the kernel's `.mailmap` maps to it, so it matches the dashboard row that links there. The maintainer profile's review activity (inboxes and counts) does the same, and the lifecycle pill counts a review under a retired address as a maintainer's when the address it maps to is one, or when the address itself is listed. Nothing shows a retired address. Cached counts and reviewer lists are keyed by the rules version, so a `.mailmap` reload replaces them; the pill's per-article cache on listing pages still expires on its 5-minute TTL (#1087).
- `/<inbox>/reviewer/<retired address>` redirects with a 301 to the canonical address's reviewer page in the same inbox, but only when that address is one the site links to. Otherwise the old address's own page is served as before, so a redirect never names a hidden address. Each reviewer page request adds a few small reads: a primary-key lookup for the mapping, one for the rules version, and, when the page is not cached, a scan of the small `.mailmap` table for retired addresses (#1087).
- Hyphenated message and thread URLs redirect with canonical month padding. Invalid years and months return 404 directly (#1083).
- Archive count prose uses thousands separators, search highlights stay joined inside identifiers, and lifecycle chips use a middle-dot separator with matching Markdown wording. Listing headers keep consistent typography, year totals align with their rows, and message overviews show subjects only for changed topics while preserving safe sender display and navigation. Rapid series-diff navigation keeps using HTMX instead of reloading the document (#1081).

## [3.41.0] - 2026-11-04

### Added

- Store normalized MAINTAINERS `L:` list contacts separately from personal maintainer addresses, in the same atomic subsystem replacement. The additive migration requires an explicit forced MAINTAINERS reload to populate an unchanged blob (#1068).

### Changed

- Subsystem status pills share one macro, and all status and merge-window pills use the same styles. Unused activity sparkline data is removed from the cache payload; the new cache namespace starts cold and background warm-cache runs repopulate it (#1057, #1060).

### Fixed

- Subsystem triage rows state their review-event and maintainer counts once, in the shared lifecycle chip, while keeping the date and author below. Series-diff history restores no longer raise JavaScript errors from missing request-only event details (#1078).
- Search, live-filter, Message-ID lookup and series-position fields share labelled controls, joined submit buttons and consistent sizing in both themes. Inbox search no longer squeezes its input, and the enhanced series picker hides its redundant Go button while retaining native submission without JavaScript (#1067).
- Thread subsystem and maintainer cards lead with all attributed subsystems whose MAINTAINERS list contacts match the inbox address. Traffic rankings no longer determine ownership; missing contacts retain the usual attribution order. Address and contact changes revalidate both HTML and Markdown immediately (#1068).
- Thread tabs and the Patches index count only patches besides the root. Empty tabs link to the next page with matching content, including after loading more messages. Message pages initially show a compact thread tree, preserve saved fold choices, and label their Summary, Compact and Expanded controls; the collapsed summary identifies the last reply (#1068).
- Shared listing columns now fit compact dates, count labels and complete trailer roles, day headings align left, and author pages omit the empty Details column. Allowlisted address-only senders retain their address, review badges spell out counts, and archive counts, subsystem bars, maintainer avatars and message cards follow the shared presentation (#1068).
- Merge-window series rows display lowercase subsystem names. The privacy notice's displayed update date is corrected to 3 November 2026; its approved wording is unchanged (#1068).
- Pasted lore-shaped `/r/<id>` and `/all/<id>/` URLs now use the existing canonical Message-ID lookup. Their input-only prefixes are disallowed for crawlers; exact inbox names `r` and `all` are reserved, with an old-version inventory/remediation prerequisite before upgrading (#1053).
- Hyphenated year-month message and thread URLs now redirect to their existing slash-form routes. The destination retains date validation and inbox-specific behavior (#1046).
- Incomplete series-diff URLs redirect to an existing cover conversation instead of returning a 404. A robots data migration blocks only bare diff paths while preserving query-bearing sitemap comparisons and operator rules (#985).
- Fresh-install and reset robots defaults now omit `Crawl-delay` and allow `ai-input`, matching the operator policy. Already-migrated installations keep their configured rules (#1009).
- The task scheduler exits successfully on TERM or INT during idle waits and running tasks, forwarding termination to its owned CLI processes and background warm wrappers without recording interrupted runs as successful (#1007).
- Cache writes from web requests are skipped immediately during VACUUM instead of queueing for repeated five-second timeouts. The broker logs one skipped-write summary, and expected maintenance rejections no longer warn for every cache key (#1043).

## [3.40.0] - 2026-11-03

### Added

- The front page has a Message-ID lookup form that works without JavaScript, and a header with the inbox count, how many inboxes had a message in the last 24 hours, and the messages of the last 30 days, each counted once even when cross-posted. The 30-day total is refreshed by the fast warm tier and left out until the first run (#994).

- `/m/?id=` opens a message from what you paste: a bare Message-ID, `<id>`, `mid:<id>`, a lore.kernel.org link, or a path such as `/all/<id>/` or `/r/<id>`. `/m/<id>` and `/<inbox>/m/<id>` read the ID the same way, so `<id>` in angle brackets now resolves there too (#984).

- Series comparisons have Previous/Next controls, a native position selector, a scrollable position overview and links to other adjacent revision pairs. The selector works without JavaScript; HTMX changes comparisons in place while preserving browser history, and `j` and `k` move between comparable positions (#999).

- A System / Light / Dark theme selector remembers your browser preference and applies it to page and badge colours (#991).

- Daily archives have 100-thread pages with Previous and Next links. Daily, month and catch-up listings can filter patches, pull requests and threads with no replies in the selected window (#991).


### Changed

- The 404 page names the address it could not find and offers a way forward: the front page, the Message-ID lookup form (prefilled from a failed lookup, or from a path segment that holds an `@`), and, for an address like `/lkml/2026/10/1`, the inbox dashboard and the month, each only when that page exists. A message-shaped address says "This message isn't in the archive". The page stays noindex, uncached and cheap: an address that cannot be an inbox costs no query, and a database error still gives a plain 404 (#1002, #984).

- The front page is much shorter: it shows the six busiest inboxes this month as cards with a 30-day sparkline, the active subsystems of the week as rows with a bar and count, and every inbox on one line with its message total and last activity, instead of a sparkline card for every inbox. With JavaScript, a box filters the inboxes and "A to Z" or "Most active" reorders them. Pinned inboxes stay first and say "pinned". Subsystem rows no longer show a maintainer or a status (#994).

- The privacy notice has an "In short" summary, a contents list, a reading column of about 68 characters, and its browser-storage lists as tables (Cloudflare cookies, local storage, session storage). The notice now also names `htmx-history-cache`, the sessionStorage entry htmx keeps for the back button (up to ten page copies, cleared when the tab closes); it was in use before and not listed. The rest of the wording is unchanged. The summary says there are two local preferences, theme and thread fold; it is new text, so this entry records the change to the notice (#1001).

- The merge window page states whether the window is open, with a three-step release cycle, and shows pull requests to Linus as cards that lead with their count: "Waiting" (was Pending), "Merged", "Unclear" (was Unknown) and "Rejected". Each card lists its four newest subjects and keeps the rest in an "All N" disclosure. The queued patches are one list of subsystems with a proportional bar and a count, each opening to its series; a "Find a subsystem" box filters it when JavaScript is on. Subsystem names are lowercase, and the note on how patches are counted moves below the list. The fold-box controls and their script are gone (#1000).

- `robots.txt` disallows `/m/` and `/*/m/`, which hold only redirects. A data migration adds both paths to an existing `*` stanza and keeps any path an operator added (#984).

- Series diffs show a clean series heading, dated revision links, a patch heading and added/removed line totals. Added, removed and hunk lines have themed backgrounds and marker gutters; long lines scroll inside the diff. Navigation uses current metadata without reading the other patches' bodies (#999).

- Maintainer profiles show initials, subsystem and inbox totals, lowercase subsystem cards with status pills, and responsive review-activity chips. Cached all-time trailer counts order the chips by activity; cold pages retain alphabetical links without counts (#997).

- Active subsystem indexes use aligned activity counts and proportional bars, maintainer summaries and last-activity dates. Rows stack on phones, and totals count only subsystems with valid dashboard links (#996).

- Subsystem dashboards lead with reviewed patches awaiting pickup, followed by active threads and recent postings. Recent patches group by exact series posting before the 30-row limit, with at most 30 matching patch positions per disclosure and explicit truncation. Full-posting lifecycle progress stays separate from subsystem counts. Ownership, file rules and reviewer activity move to a responsive sidebar; quiet patches start collapsed (#995).

- Inbox dashboards pair active threads and compact badge-free recent messages with pull requests, release chips, configured author lists, subsystem activity bars and history in a sidebar. The header summarizes existing cached archive and 30-day activity data (#993).

- Search groups the 100 newest matching messages by inbox thread root, with safe subject highlights, matching sender names and counts, and posting-specific patch positions (#992).

- Daily, catch-up, month, author and reviewer listings share accessible timestamp, subject and count columns, sender names and meaningful lifecycle badges. Daily archives and filtered listings are noindex with no canonical (#991).

- The message page leads with its mail header and body, with the windowed thread overview below them (#990). A context bar inside each swapped message links to the whole thread at that message and offers Previous, Next and Reply to navigation. HTMX navigation scrolls back to the message header. Lifecycle, status, subsystem ownership, revisions and related content move to the thread view; each thread message has a details disclosure with a link that works without JavaScript, including standalone patches. Revision and series-diff links remain server-rendered, including nested series.

- On the thread page, a revision link (in the root's Revisions and in each patch's in the Patches index) opens the revision on the thread page that holds it, at that message, instead of on its message page, so switching revisions stays in the thread view. A revision whose thread cannot be ranked yet still links its message page.

### Fixed

- Daily, catch-up and month listings say "1 thread" and "1 message" instead of "1 threads" and "1 messages", and an empty daily page no longer says "Showing 0–0". The message page heading collapses a folded subject onto one line again, as the page title does.

- On the thread page, the revision links in a message's details disclosure open the revision on the thread page that holds it, like the root's Revisions fold and the Patches index. All three scroll in place when that page is already loaded.

## [3.39.0] - 2026-11-01

### Added

- The thread page has an outline for a thread of five or more messages (#989): a "Jump to a message" list of the first 200 messages. The cover is one row, the patches are one row, and each reply is a row with its author and date, indented by how deep it sits among the listed replies. A last row says how many are not listed. Each row links to the page and message that hold it. On a phone it is a disclosure above the messages; on a wide screen it is a sidebar where the browser supports it, and the same disclosure elsewhere.

### Changed

- Each message on the thread page leads with its author (#989): an initials avatar, the name, "replied to" the author of the message it answers (a link to that message, on this page or the page that holds it), the date (a link to the message's own page, with the year when it is not the year the thread started) and a `#` permalink. The subject heading shows only where it differs from the thread's after stripping `Re:`. The "N patches" tag is gone; the Series card has the count. The structured-data breadcrumb now follows the visible one: inbox, year, month, thread.
- On the thread page, a reply whose subject starts with `AW:`, `SV:`, `Antw:` or another localised reply prefix, or a forward of the thread's subject, no longer repeats the thread's title as a heading (#1034). Subjects are compared the way related threads are matched. A forward of something else keeps its heading.
- Message bodies on the thread and message pages sit on the page instead of a grey box (#1033): monospace text at about 13.5 px with a line height of 1.6, no wider than 80 characters. Quoted text is muted behind a 3 px rule, and the "N more lines" link under a cut block is smaller.

### Fixed

- On the thread page, a "replied to" link, an outline row, a Patches-index link or a message's `#` permalink whose message is already on screen (because "Next" appended the page that holds it) now scrolls to that message instead of loading its page in full, and the address bar names the page that holds it (#1035). A message's permalink and "replied to" link name that page too, so a copied link or one opened in a new tab lands on it. Without JavaScript the link loads the page as before.
- Stripping reply prefixes from a subject (ingest's `subject_normalized`, and the thread page's heading check) took time quadratic in the number of prefixes: a subject of 300,000 `re: ` took several seconds (4.8 s on one laptop). It is now one pass. The result is unchanged, so no backfill is needed.
- The header of a thread whose first message has no author says "Started by unknown sender", as that message's card does, instead of "Started on".

## [3.38.0] - 2026-10-31

### Changed

- The thread page's header is rebuilt (#989). A breadcrumb (inbox, year, month, thread) leads. The subject's prefix (`[LSF/MM/BPF TOPIC]`, `RFC`, `v4`, and the patch count) shows as small tags over a title without it, for patches. One byline gives who started the thread, when, and how many messages from how many authors it has, and when the last reply came. Three cards follow: the series (patches, files, an added and removed bar), its subsystems (three shown, the rest behind "Show more") and its maintainers (four shown, the rest behind "Show more"). This inbox's busiest subsystem of the last 7 days comes first in both lists. The page title, the structured data and the Markdown page keep the whole subject.

### Fixed

- Each patch's revisions on the thread page no longer pick up the patch list's row borders and monospace links, and the timeline dot no longer sits on the date (#989). The patch list's styles now reach only its own rows.
- A patch's "Other recent patches touching these files" on the thread page no longer opens to a heading over an empty box without JavaScript (#989). The heading now arrives with the list, and a `<noscript>` link points at the list.
- The test suite no longer reads the developer's `.env` (#1023). A setting there, such as `WARM_CACHE_EVERY`, changed the settings built at import and failed the doctor tests. `MIMIR_ENV_FILE` now names the file settings are read from: it defaults to the project `.env`, and an empty value reads no file.

## [3.37.0] - 2026-10-31

### Changed

- A crawler's budget percentage is now also its priority on the global crawler budget (#1026). A crawler holding `pct` may take a global token only while the global bucket is more than `100 - pct` percent full, so Googlebot and bingbot (80%) are served ahead of Applebot and the other 10% crawlers, and unlisted crawlers and the impossible-headers bucket rank at their own small percentages. The percentage still caps the crawler's own rate.
- The crawler budget's global, pool, overflow, impossible-headers and listed-crawler buckets are shared by all gunicorn workers of a web instance, through a small file in `/dev/shm` (#1026). They hold the instance's whole share instead of the budget divided by `WORKERS`; unlisted crawlers' buckets stay per worker. Each web instance still holds its own budget. If the file cannot be created, the gate logs a warning and keeps per-worker buckets.
- The `crawler budget:` warning splits its deferred count by the bucket that refused: `own=`, `global=` and `pool=` (#1026).

### Fixed

- Googlebot got `429` from the crawler budget while its own share was untouched (#1026). Every crawler request also needs a token from the global bucket, which held about one token per worker at production settings, so whichever crawler asked first took it, usually Applebot or ClaudeBot. Google slows its crawl on `429`.

## [3.36.1] - 2026-10-30

### Fixed

- The thread tabs (Discussion, Patches, Everything) were near-black on
  the dark background, a regression in 3.36.0 (#989). Inactive tabs are
  muted, the selected tab uses the page text colour.
- The Revisions fold on a patch showed two disclosure markers; it now
  shows one.

## [3.36.0] - 2026-10-30

### Changed

- The thread page (`/t`) of a patch series has Discussion, Patches and
  Everything tabs (#989). They only show or hide messages already on the
  page, so every message is still on the page its canonical names; the
  tab is kept in the URL fragment (`#patches`), and without JavaScript the
  page shows every message as before, plus the Patches index. A thread with no replies opens on
  Everything. The Patches tab lists every patch in the thread, linking
  the page that holds it. Opening a patch shows other recent patches
  touching the same files, loaded from the new `/api/<inbox>/related/<id>`
  partial, and, when the thread starts with a cover letter, each patch's
  revisions with links to the diff against each previous revision.
- On a phone, hard-wrapped prose in a message reads as normal text instead
  of a staircase of short lines (#989), on the message page and the thread
  page. Only plain paragraphs are joined: quotes, diffs, code, lists,
  trailers, tables, commit lists, paths and indented lines keep their line
  breaks, and desktop is unchanged. The stored message is untouched.

### Fixed

- `mimir doctor`'s warm-cadence warnings now tell you to set
  `WARM_CACHE_EVERY`, the variable the scheduler reads (#1006). They named
  `WARM_CACHE_FAST_EVERY`, which the scheduler ignored. Doctor now ignores
  it too.

## [3.35.0] - 2026-10-30

### Changed

- A single-message thread's message page now names its thread page (`/t`)
  as canonical, like every other thread's (#1003). `/sitemap.xml`,
  IndexNow, the inbox page's structured data and the message page's
  thread link point at that page too, and it shows the whole message
  body. Operators: search engines see millions of canonical changes at
  once. On 2026-10-30 production had 2,857,252 single-message thread roots
  (of 6,253,896 roots, 46%, across 211 inboxes). Each one's message page
  changes its canonical to its `/t`, and each URL moves from the
  `/messages-sitemap.xml` files to the `/sitemap.xml` files, one for one.
  `/messages-sitemap.xml` now lists only threads still being backfilled,
  so it is empty once the backfill has completed, as on 2026-10-30. No
  Search Console action is needed.

## [3.34.0] - 2026-10-30

No migration, no backfill and no cache version bump.

### Changed

- Badge policy (#988). The activity chip (HOT, WARM, COOLING, STALE, DORMANT)
  is gone from the lists ordered by recency or activity (the inbox dashboard,
  today, yesterday, since, month and search), where every row carried the same
  one; the thread and message headers keep it. "DORMANT no replies" now needs
  a post at least 14 days old; a younger post with no replies has no chip.
- The site nav fits a phone screen (#988). Below 768 px it shows the site
  name and inbox, plus a "menu" button that opens today, yesterday,
  subsystems and Merge window. It works without JavaScript, and every link
  in it is at least 44 px tall. The nav link to the page you are on is
  marked `aria-current="page"`.

### Fixed

- The year archive (`/<inbox>/<year>/`) is twelve rows of month, bar and
  count instead of twelve columns whose text wrapped letter by letter (#998).
  Months with no messages are plain text: in the current year, "not yet" for
  the current month and later ones; everywhere else, "none". The link to the
  next year only shows when that year has messages, and the heading is a
  breadcrumb plus the year.

## [3.33.1] - 2026-10-30

No migration, no backfill and no cache version bump.

### Changed

- Dependencies and the image move up: CPython 3.15.2 on
  python-build-standalone `20261026`, sqlalchemy 2.1.6, alembic 1.20.1,
  dulwich 1.2.20, pydantic 2.14.2 and pydantic-settings 2.16.2 (#983).

## [3.33.0] - 2026-10-28

No migration, no backfill and no cache version bump.

### Added

- `/llms.txt` is a map: a `## Lists` section with one line per list that
  has messages (name, list address, upstream), and `## Pages mimir adds over
  lore` for the home page, the merge window, the subsystem index and the
  maintainer profile. The sitemaps and `/privacy` move under `## Optional`
  (#980).

## [3.32.0] - 2026-10-27

No migration, no backfill and no cache version bump.

### Added

- The access log records the default User-Agent Client Hints, `Sec-CH-UA`,
  `Sec-CH-UA-Mobile` and `Sec-CH-UA-Platform`, as `sec_ch_ua`,
  `sec_ch_ua_mobile` and `sec_ch_ua_platform`. Every record gains the three
  keys, `null` when the header is absent. Logging only (#977).

### Fixed

- The Markdown thread page's status line keeps the space before the middle
  dot on a cover's progress: `PENDING · 2 of 5 reviewed`, as the page's pill
  reads, not `PENDING· 2 of 5 reviewed` (#974).
- The privacy notice lists every field the access log records, not only
  IP address, User-Agent, path, status and time, and is dated 27 October
  2026 (#977).

## [3.31.0] - 2026-10-27

### Added

- `/messages-sitemap.xml`, a second sitemap index, lists message pages:
  single-message threads, and threads still being backfilled. Each year
  and month sitemap file now has a `messages-sitemap.xml` sibling (and
  `messages-sitemap-2.xml` and later pages) with the same page numbers.
  `/sitemap.xml` keeps the pages mimir adds over lore.kernel.org, and its
  year and month files now list thread pages only. robots.txt names
  both indexes. A year or month whose threads are all single messages
  serves an empty thread file. Submit `/messages-sitemap.xml` in Search
  Console after the deploy (#964).
- robots.txt names `/llms.txt` with an `LLM-Context:` record (the field
  proposed by draft-arsentev-llm-context-discovery); crawlers that do not
  know it ignore it (#969).

### Changed

- The sitemaps now give every URL a `<priority>`: 1.0 for `/`,
  `/merge-window` and `/llms.txt`, 0.9 for thread pages, series diffs
  and subsystem pages, 0.7 for inbox dashboards and maintainer pages,
  0.3 for message pages, 0.2 for month archives and 0.1 for year
  archives. Google ignores it; it is our own signal. `/meta-sitemap.xml`
  also lists `/llms.txt`, without a `<lastmod>`. Month and year archive
  pages in `/<inbox>/sitemap.xml` now carry a `<lastmod>`: the last day
  of a closed period, and for the current one the inbox's newest message
  date, never later than the period's last day or than today. An edge
  cache can serve the old sitemaps for up to five minutes after the
  deploy (#964).
- A cover letter's pill states what every patch of its posting reached,
  with a count when they differ: "Queued · 3 of 5 landed", or "Pending ·
  3 of 5 landed" where a cover used to show nothing. The cover's declared
  total is the denominator, so a patch missing from the archive counts as
  pending, and a patch posted twice counts once. A cover names no tree,
  since its patches may sit in several, and a cover superseded by a newer
  one stays "Superseded" and adds the landed count only when it is above
  0. It shows on the thread view, the cover's message page, its Markdown
  form, listings and triage, and the status line gains the same count. A
  patch landing, or a newer revision of one patch, moves the cover's
  ETag. The roll-up is computed on read in the listing statement, so
  there is no backfill and no new statement (#938).
- The lifecycle pill's "Superseded by vN" tooltip and the status line's
  "(posted <date>)" now name the copy of vN the revisions list shows: a
  copy with a diff first, then the lowest id (the series slot rule, #861),
  not the newest re-post. They show when vN was first posted with a diff.
  The status line's link goes to that revision's entry, so the pill, the
  list and the line name one article (#949).
- A cover letter's series totals add the lines its patches insert and
  delete: "2 patches touching 3 files, +14/-3", on the thread view and in
  its Markdown view. Ingest counts the lines from each patch's diff
  hunks, so binary files, pure renames and mode changes count 0, and a
  patch posted twice counts once (the series slot rule, #861). The
  "+14/-3" part shows only once every file of the posting has a count,
  so a posting stored before this release shows it after the backfill in
  the upgrade notes reaches it. It stays hidden for a series with a file
  whose diff mimir cannot read. The totals now count only the patches'
  files: a cover's own diff, such as an interdiff, is left out of the
  file count too. `article_files` gains nullable `insertions` and
  `deletions` columns (the migration only adds them, so it is quick on a
  full archive). Rolling back needs `alembic downgrade 4c1d816a0b2e`, run
  from this image before the older image starts (the older broker does
  not know the new revision and refuses to start). The downgrade drops
  both columns, which rewrites the `article_files` table; its time on a
  full archive is unmeasured (#939).

### Removed

- `/<inbox>/sitemap.xml` no longer lists the 5,000 most recent threads.
  It keeps its hub pages: the inbox dashboard, its year and month
  archive pages, and its subsystem pages. Every thread is in the year and
  month sitemap files, which the slow warm-cache tier now builds for the
  current and the previous year or month of each inbox, so the newest
  threads carry a `<lastmod>` in both indexes. The 5,000 was a code
  constant, not a setting, so no configuration changes (#964).
- `mimir backfill-series-chains` and its broker request (#927). Ingest,
  `admin failures replay` and `backfill-patch-series` re-chain every
  series title they touch, so the command only repaired history, which
  the 3.27.0 upgrade steps did. An archive that skipped those steps
  should run them with a 3.30.0 image before upgrading. A 3.30.0 CLI that
  sends the request gets `UnknownOp` from the broker. A
  `backfill_series_chains` row in `backfill_runs` stays, and nothing
  reads it. Rolling back to 3.30.0 brings the command back.

### Fixed

- A patch orphaned by #862 is now also linked to its own revision's cover
  when that cover has another title or sender, so another series key
  (#941). The cover must still be a direct reply of the old cover, name
  the patch's version, have its total and sit within a day of the patch.
  A cover under the old cover's key is still preferred, then the earliest
  wins. A retitled cover, a changed address or both no longer leave the
  posting's patches orphaned. Measured read-only on production
  2026-10-26: 416 orphans on 71 postings; all 71 were judged by hand to
  belong to the sibling's posting, and none of the 116,427 existing
  links in that population moves.
  5 of the 416 land in an occupied slot (#861), measured 2026-10-26: in
  two (one posting) the pick moves to the orphan, an earlier send than
  the resend that holds the slot; in two (one posting) a 2018 and a 2020
  posting already collide and the pick moves to the 2018 orphan; one
  stays as it is (the same patch sent twice, 3 minutes apart).

### Upgrade notes

Before upgrading: an archive that skipped the 3.27.0 upgrade steps runs
them with a 3.30.0 image first, since this release removes
`backfill-series-chains` (#927). There is one migration, which only adds
two nullable columns.

After deploying, in this order, one at a time, not alongside another long
backfill:

1. Run `mimir warm-cache --tier slow` once the services are up, and time
   it. The scheduler's first slow run waits a full `WARM_CACHE_SLOW_EVERY`
   (an hour by default) after boot. Until a warm runs, the newest threads'
   sitemap files are built on a crawler's first request, and the index
   lists them without `<lastmod>`. Each slow run now also reads every
   inbox's month counts (9.7 s across 203 inboxes, measured 2026-10-07,
   which the index already pays) and rebuilds each inbox's current and
   previous year or month files. Compare its duration with a 3.30.0 slow
   run (#964).
2. Run a plain `backfill-patch-series` (no `--reprocess`) to link the
   #862 orphans whose sibling cover has another title or sender (#941).
   It links the stored orphans, and its re-chain gives them their head.
   About 16 minutes on 2026-10-26 (the archive then held 416 such
   orphans); that figure was measured once and grows with the archive.
3. Run `backfill-article-files --patch-subjects --reprocess` to count the
   lines of patches stored before this release. Until the run reaches a
   posting, its cover shows its totals without "+N/-M". A run without
   `--reprocess` skips articles that already have file rows, so it counts
   nothing. If a `--patch-subjects --reprocess` run started before this
   release is unfinished, add `--restart --yes`: resuming it would leave
   the articles it already passed uncounted. The run resumes across
   broker restarts. It reads the body of every in-series patch, rewrites
   their file rows and pages every article by subject: several hours,
   likely half a day (estimated from 4.5M in-series patches counted
   2026-10-26). Cover thread pages get a new ETag as their patches are
   rewritten; patch pages keep theirs (#939).
4. Submit `/messages-sitemap.xml` in Search Console. robots.txt already
   names it, so Google finds it either way; submitting adds the
   per-sitemap coverage report the split exists for (#964).

The cache version moves from 3 to 4 (the lifecycle pill gains a field), so
the cache starts cold once on deploy: the first requests after it
recompute pills, thread state and sitemaps. Nothing to backfill (#938).

Rolling back to 3.30.0: run `alembic downgrade 4c1d816a0b2e` from the
3.31.0 image before the 3.30.0 image starts; a 3.30.0 broker does not know
5d7e2a1c9f40 and refuses to start. The downgrade drops the line counts and
rewrites `article_files` (time unmeasured), so upgrading again needs step
3 again. The older release reads no version-4 cache row: it finds its own
version-3 rows from before this deploy, serves those still within their
TTL (up to a day) and recomputes the rest. Invalidations made while this
release ran (a MAINTAINERS reload, an inbox change) did not reach them.
`backfill-series-chains` returns.

## [3.30.0] - 2026-10-26

Upgrade steps, after deploying, in this order, one at a time. Do not run
them alongside another long backfill. There is no migration.

1. Run `backfill-article-files --patch-subjects` once, unless a full
   `backfill-article-files` run has completed since 3.27.0. It gives file
   rows to stored in-series patches whose diff is in quilt, `diff -u` or
   `Index:` format (#869), reading only the bodies of in-series patches
   (#874). Its duration on a full archive is unmeasured.
2. Run a plain `backfill-patch-series` once (no `--reprocess`). It
   re-links the patches step 1 gave file rows to, which earlier runs
   cleared as replies (#874), and the patches #862 orphaned under an older
   revision's cover to their own revision's cover, with that cover's
   series head (#871). A plain run reaches both: neither kind of row
   counts as resolved. It skips every row that already has a key, so it
   is much shorter than a `--reprocess`.
3. Run `backfill-article-trailers --reprocess` once to re-split trailers
   stored before this release (#913). Until the run reaches an article,
   that article keeps the old split. A plain run skips articles that
   already have rows. The run resumes across broker restarts; a full
   `--reprocess` has taken most of two days (3.14.0 figure, not
   re-measured for this command). Message and thread pages get a new
   ETag as each article is rewritten; subsystem dashboards and the
   maintainer directory follow within their one-hour cache.

#923 needs no run of its own: stale file rows are cleared by the next
`backfill-article-files --reprocess`, whenever one is run.

Rolling back to 3.29.0 needs no migration, and every row these runs
rewrite is valid under 3.29.0. For up to five minutes after a rollback,
pages that list patches with lifecycle pills (inbox dashboards, day,
month and year views, search) can return 500: 3.29.0 cannot read the
pill cache rows 3.30.0 wrote, which carry new fields (#844). They expire
within five minutes; to avoid the window, stop the broker and delete the
`cache` rows whose key starts with `v3:lifecycle_status:` before starting
3.29.0.

### Added

- `mimir backfill-article-files --patch-subjects` reads the body only of
  articles whose subject is an in-series patch (`[PATCH 2/5]`), and counts every
  other article as `skipped` from its subject alone, without fetching its
  blob. It fills the file rows the reply rule needs for history that predates
  #869's quilt and plain-diff extraction, without the plain run's read of every
  article. It is a run of its own: it never resumes a plain run's position, and
  a plain run never resumes it. With `--reprocess` it re-extracts those patches
  only and leaves every other article's rows alone. To correct history after
  #869, run `backfill-article-files --patch-subjects`, then a plain
  `backfill-patch-series` (it re-checks every patch cleared as a reply;
  `--reprocess` is not needed). Known limit: a solo `[PATCH]` and a
  non-series quilt patch get no file rows from this option, so the per-path
  lookup and subsystem attribution stay incomplete for them until a plain
  `backfill-article-files` run. A CLI with this option sent to a broker that
  predates it is not refused: the broker drops the field and walks every
  article, as a plain run, or as a full `--reprocess` if that was given.
  Upgrade the broker first (#874).
- The inbox nav has a "subsystems" dropdown after "yesterday". It opens on
  hover, or by tap or Enter, and lists the current message's subsystems (at
  most 8) above an "all subsystems" link. On pages with no message or no
  subsystems it holds only "all subsystems". No new query and no JavaScript
  (#892).

### Changed

- Patch pages and the thread view show a status line under the badges:
  "Landed in mainline as <sha> on <date>", "Queued in <tree> as <sha> on
  <date>", "Superseded by v8 (posted <date>)" with a link to that
  revision, or "Reviewed". It reads the same row as the lifecycle pill,
  so the two cannot disagree. The summary sentence no longer carries
  the landing clause, which the status line now holds. The Markdown
  thread view carries the status line too (#844).
- A cover letter's subsystems are now those of its patches. A cover
  carries no diff, so its thread view and its message page showed no
  subsystem line at all. Both now list the subsystems the posting's
  patches touch, its review summary counts the maintainers of those
  subsystems, and the page validator covers those files, so a patch
  that gains a file moves the cover's ETag (#844).
- The thread view shows the subsystem maintainers next to the
  subsystems, as the message page already did: `M:` entries only, each
  linked to its profile page where one exists, no addresses as text.
  For a cover letter it adds the series totals, "2 patches touching 3
  files", across the posting's patches. The Markdown view carries both
  as lines (#844).
- The revisions list links each revision to a diff against the previous
  one, in place of a diff against the current revision. A cover's links
  are the URLs the series diff sitemap lists; a patch's links are not in
  it, the sitemap holds cover diffs only. A re-post is listed under its
  version (#861) and has no diff link of its own. On the thread view the
  list is open by default; the message page keeps it folded (#844).
- The patch summary sentence reads "Revision v7 (5 revisions archived)"
  instead of "Revision v7 of 5 in this series". The number counts the
  versions the archive holds, a re-post once, not the length of the series
  (#844, #861).

### Removed

- `mimir backfill-series-chains --reprocess`. It never had an effect: every run
  chains whole keys afresh. A CLI that still sends it to the broker is not
  refused; the broker ignores the field, as it always pinned it to false (#889).

### Fixed

- A year sitemap's roots query now starts from the inbox's own threads, not
  from every inbox's articles for that year (#947). On a local synthetic
  archive under production planner statistics, an 8k-member inbox's year
  went from 283 ms to 1.4 ms and a 150k-member inbox's from 320 ms to 21 ms.
  A 2.5M-member inbox's year went from 442 ms to 322 ms. Month sitemaps keep
  the old plan: the new one scanned the whole inbox per month and was 7x
  slower on that large inbox. Output is unchanged.
- A patch orphaned by #862 is linked to its own revision's cover when
  that cover is among the old cover's direct replies: same key, same
  total, within a day of the patch (the earliest wins). This is the common
  shape of a v3 sent in reply to the v2 cover. Ingest links new ones; a
  plain `backfill-patch-series` run (no `--reprocess`) links the stored
  ones, and its re-chain gives them their head. A cover that arrives after
  its patches (later in the mirror, in the same batch or a later one) heals
  on that run too. Measured
  read-only on production 2026-10-25: 2,984 orphans on 474 covers, of
  which the rule re-attaches 1,761; 412 sit under a retitled cover and
  stay orphaned (#941). 87 land on an occupied slot, all with a diff on
  both sides, where #861's rule keeps the original; 14 attach to a cover
  typo (#870) and flip its posting back to the version its subject names (#871).
- When two copies of the newer version share the newest date, the pill and
  the status line name the higher id, not whichever the scan met first
  (#871).
- A series slot, the rows sharing a key, series, version and position
  (a version posted again), now has one patch: its lowest-id row with a
  diff, else its lowest-id row. The series diff page, its canonical URL,
  the series diff sitemap, the revisions list, the summary sentence and
  the state card all use it, and the page ETag carries which rows have a
  diff. The revisions list shows one entry per version, with the re-posts
  listed under it, and appears from two versions on. The summary sentence
  counts versions: v1, v2 and a resend of v2 read "Revision v2 (2
  revisions archived)". At a patch position, a reply that repeats the
  bracketed subject, has no diff and shares the slot of a row that has
  one no longer gets a state card. A re-post is not treated as superseded. Measured on
  2026-10-25: 87,354 patch slots and 18,780 cover slots hold more than
  one row, and the rule changes today's pick in 163 patch and 81 cover
  slots, where today's pick has no diff (#861).
- `backfill-article-files --reprocess` now deletes an article's stored file
  rows when its body no longer yields a diff. It used to keep rows an older
  extractor had written. No migration. Stale rows already stored are cleared
  by the next `backfill-article-files --reprocess`; no separate run is needed
  for this fix (#923).
- The fold toggle's first button is a disclosure triangle again: ▶ when the
  box is closed, ▼ when it is open (partial or expanded), on the thread view
  and on `/merge-window`. 3.29.0 always showed ▶. This corrects #890 (#930).
- Review trailers whose address uses `=`, `'` or another character RFC 5322
  allows before the `@` are indexed under the whole address and name.
  `Reviewed-by: X <x=y@example.com>` was stored as the name `X <x=` and the
  address `y@example.com`, so it counted toward the wrong reviewer on reviewer
  and subsystem pages and in the maintainer pickup flag. This closes the 3.29.0
  known gap: the review tooltip and the thread `.md` status line no longer show
  a name fragment such as `Alice <alice.smith=`. A trailer whose address holds
  a character outside that set (such as `"`), or is joined to the name by
  punctuation (`Name:a@example.com`), is now skipped instead of split (#913).
- `backfill-article-trailers --reprocess` now removes an article's trailer rows
  when its body no longer yields any, instead of keeping the old ones (#913).
- `dev-seed-thread` works again. It failed on every path: a read-only
  database outside the broker, and no writer inside it. It now sends the
  inbox and the ingest to the running broker, so it needs one, and stores
  the mirror path as an absolute path (#932).

## [3.29.0] - 2026-10-25

No migration and no backfill. Operators act only if they set `ANALYZE_LIMIT`,
run `mimir analyze --full`, or run `mimir init-db`, all removed (see Removed).

Known gap: a review trailer whose address has a character such as `=` before
the `@` is still split at ingest (`Alice <alice.smith=` / `lkml@example.com`),
so the review tooltip and the thread `.md` status line can show that name
fragment although the trailer line itself now hides the address. 3.28.0 showed
the whole address. #913 fixes the parsing, followed by a trailer backfill.

### Added

- Requests that send `Sec-Fetch-Site: none` with a `Referer`, a pair no browser
  sends on a real navigation, share one small crawler-budget bucket,
  `CRAWLER_IMPOSSIBLE_HEADERS_PCT` of the global (default 1, `0` turns it off).
  Declared crawlers keep their own bucket; its log line names the request
  headers, not a User-Agent (#903).
- `/api/<inbox>/body/<id>`: one message's body as an HTML fragment, for the
  thread view's "more lines" link. It is `noindex`, under the already
  disallowed `/api/` (#814).
- The main navigation links to `/merge-window` on every page, not only from the
  front page (#891).
- Message and thread pages have Markdown versions for AI agents and other
  tools, at the page URL plus `.md`: `/<inbox>/<YYYY>/<MM>/<id>.md`,
  `.../t.md` and `.../t/<page>.md` (#884). Each HTML page links its version
  with `<link rel="alternate" type="text/markdown">`; the format is chosen by
  URL, not by the `Accept` header. The body is the mail as text, under the
  same address hiding as the HTML page, and the Message-ID is left out by
  design, as on the page. Each response carries its own ETag and a
  `Link: rel="canonical"` header naming the HTML page's canonical, and the
  sitemaps do not list `.md` URLs. The crawler budget applies to them as to
  the HTML pages; a user-initiated agent such as `Claude-User` is not a
  recognised crawler and is not gated by its `User-Agent` on either; the
  impossible-headers bucket (#903) still applies.
- `/llms.txt`, for AI agents: what the site is, the page URL shapes with
  their `.md` forms, and pointers to the sitemap and the privacy page
  (#884). It repeats the `Content-Signal` of `robots.txt`'s `*` stanza as
  is, read from the same rule, so the two files cannot disagree; change it
  with `admin robots` as before. Fetches made on a user's behalf are governed
  by that signal, with no separate rule.

### Changed

- The thread view renders lighter (#814). Diffs keep their `+`/`-`/`@@`
  colouring but lose the per-token syntax spans. A plain-text block or a
  quote of more than 40 lines shows its first 40, then an "N more lines" link to the message
  page that loads the rest in place; the rest is no longer in the thread page.
  The message page is unchanged, and so is pagination.
- The series diff page heading names the series, both versions and the
  position, the same text as its title, instead of a generic
  "Inter-revision diff: cover letter" (or "patch N") (#880).

### Removed

- `mimir init-db`. It failed under default settings, and under
  `MIMIR_IS_BROKER=true` it left a database that the broker could not
  migrate. Start the broker instead: it creates and migrates the database at
  startup (#888).
- The front page's own "Linux merge window" line, now that the nav links the
  page (#891).
- The nav's inbox count on the front page and its plain "archive" label inside
  an inbox. The count never rendered in production, because the web process
  never fills the inbox name list it reads (#891).
- The `ANALYZE_LIMIT` setting and the `--full` flag of `mimir analyze`
  (#784). ANALYZE has read every row since #817, so the setting could only
  bring back the capped figures that mislead the planner. A leftover
  `ANALYZE_LIMIT` in an environment or `.env` is ignored and does not stop
  startup; delete it. `mimir analyze --full`, for example in a cron job,
  now fails with "no such option": drop `--full`, the pass is the same.
  The weekly scheduled pass and `ANALYZE_FULL_EVERY` are unchanged; its log
  line now reads `analyze: ok` instead of `analyze --full: ok`.

### Fixed

- Removing a token from `EMAIL_ALLOWLIST` now reaches cached pages. The
  message, thread, Markdown and `/merge-window` pages kept a matching ETag,
  so CDNs and browsers went on showing an address the page now hides until
  the next release (#900).
- A trailer line no longer shows a non-allowlisted address in two shapes the
  rest of the page hides. An address with a character such as `=`, `'` or `!`
  before the `@` (`Signed-off-by: X <x=y@example.com>`) is hidden like any
  other, and so is an address used as the name or written bare
  (`Signed-off-by: joe@example.com <joe@example.com>`). The lifecycle tooltip
  drops such a reviewer name. This covers the HTML pages, the `.md` pages and
  the JSON-LD `text` (#902).
- The thread view no longer repeats the diff line anchors (`h-1`, `h-1-L4`)
  once per message, which made duplicate `id`s on one page and sent a
  `#h-1-L4` fragment to the wrong message. Those anchors now exist only on
  the message page (#814).
- The fold toggle's "closed" button shows ▶ instead of ▼, in a message page's
  thread tree and on `/merge-window`. A downward triangle reads as "open" (#890).
- A backfill that meets the weekly VACUUM now waits and retries its chunk
  instead of exiting with `OperationalError`. It prints one line, retries
  every 30 s for up to 30 minutes, then exits as before. A lock during a
  session's first chunk still exits at once, as before: rerun the command.
  The one VACUUM measured took 198 s on a ~16 GB database (production,
  2026-10-25) (#885).
- Review trailer parsing at ingest and in `backfill-article-trailers` now
  takes linear time. A long trailer line, such as a run of spaces or of
  address characters, took time that grew with the square of its length:
  about 22 s for one 40,000-character line (measured on 3.28.0). Trailers
  parse as before (#921).

### Security

- The JSON-LD `text` on message and thread pages no longer shows addresses the
  page hides (#899). It kept a non-allowlisted address on a reply's "On Mon,
  Joe <joe@example.com> wrote:" line and in a quoted `Signed-off-by:`. It now
  uses the same redaction as the page body.

## [3.28.0] - 2026-10-25

### Changed

- `/merge-window` shows each subsystem section and each pull request column
  in a capped scroll box with the thread view's closed / partial / expanded
  toggle, instead of 20 rows and a "Show all" fold. The page is much shorter.
  Every link is still in the HTML (#881).

## [3.27.0] - 2026-10-25

Upgrade steps, after deploying, in this order. Do not run them alongside
another long backfill, such as an open `admin canonicals backfill`.

1. If `backfill-article-files` never completed on this archive, finish it
   first: the #837 and #860 reply rules read `article_files`. A completed
   earlier run is enough. Stored patches whose diff is in quilt, `diff -u` or
   `Index:` format have no `article_files` rows yet (#869), so the reprocess
   below clears them as replies. That is a few dozen rows on a full archive.
   A full `backfill-article-files --restart` beforehand avoids it, at the cost
   of re-reading most of the archive.
2. Run `backfill-patch-series --reprocess` once. It walks the whole archive
   and writes only the rows it changes. A plain run is not enough: it skips
   every row that already has a key before the rules run. It applies #837,
   #838, #840, #860, #862 and the #870 parser fix together. The counts in
   the entries below were measured per change on production (2026-10-24);
   they overlap, and there is no measured total. #837 alone clears about 168k
   replies.
3. Run `backfill-series-chains` once. It gives chain-reply patches the
   reprocess left untouched their cover's head (#840), and it applies #870's
   cover-typo versions, which the reprocess does not write. It reports
   `heads_planned` and `versions_planned`; expect `versions_planned` near
   2,853 on a full archive, and zero on an archive with no typo covers.
   Pages of series whose heads or versions move get new ETags, so caches
   refetch them once.

If `EMAIL_ALLOWLIST` is set, check it against the new token formats (#863,
under Security): a token that relied on substring or subdomain matching stops
matching. A custom list replaces the defaults, so it also does not get the
new historical addresses.

Rolling back to 3.26.0 is safe: there is no migration, and every row this
release rewrites is valid under 3.26.0. A 3.26.0 plain run then gradually
relinks some cleared replies and #862's unlinked patches; to return fully to
3.26.0's answers, run 3.26.0's `backfill-patch-series --reprocess`, then
`backfill-series-chains`. Rolling back restores the spoofable `torvalds@` and
`gregkh@` allowlist defaults. Upgrading again means repeating the steps
above.

### Added

- A sitemap of series diffs (#846): `/sitemap-series-diffs-0.xml` to
  `-f.xml`, listed in `/sitemap.xml`, one page per first hex character of the
  series key. Each lists the cover-letter diff between adjacent revisions of a
  series, dated by the newest cover in either revision. Measured on 2026-10-24
  that is about 194,000 URLs, at most about 12,500 per page. Pages are built
  on request and cached for an hour.

### Changed

- `/sitemap.xml` year and month entries now carry `<lastmod>` from the child's
  cached copy, so replies to old threads show up (#847). Uncached children
  have none until a crawler fetches them.
- `mimir ingest` and `mimir update` now handle pinned inboxes (`PINNED_INBOXES`)
  first, then the rest by name (#766), so lkml's fresh mail and its cache warm
  no longer wait behind inboxes that sort before it. No action needed.
- A series diff page's title and description now name the series and the two
  versions, instead of the same generic text on every diff (#846).
- The thread page (`/t`) shows the root's revisions fold with its diff links,
  as the message page does (#846). Until now the diffs were linked only from
  message pages, which name `/t` as canonical in a multi-message thread.
- The subsystem index entry in `/<inbox>/sitemap.xml` carries a `<lastmod>`,
  the newest activity among the subsystems it lists, and each subsystem page
  links back to the index (#846).

### Fixed

- A message page's ETag now covers its own series columns when it has no
  series key, so the patch state card (#838) disappears from cached copies
  once the reprocess clears a reply's position.
- A message page's meta description names a nameless allowlisted sender by
  their address, as JSON-LD and Atom do (#845, #850), instead of "unknown
  sender".
- A parenthesised or base-tree tag is no longer read as the series version
  (#870). `[PATCH (v20.08) v3 0/8]` is v3, not v20, and `[PATCH v5.10 v2 1/2]`
  is v2, not v5, and a dotted tag after `-` or `/` (`for-v6.18`,
  `stable/v3.2.x`) is a tree, not a version. A lone dotted tag
  (`[PATCH v4.1 0/3]`) still reads as v4, but `[PATCH-v4.1 0/3]` now reads as v1.
  Stored versions change on the next `backfill-patch-series --reprocess`,
  which is already required above.
- A cover whose version is a typo takes its patches' version (#870). When
  every patch of a posting names one explicit version higher than the
  cover's, such as a v2 cover over v3 patches, the posting is that version. A
  cover naming no version (`[PATCH 0/N]`) keeps v1. On production
  (2026-10-24, read-only) that is 420 postings: 420 cover rows and 2,433
  patch rows. About 2,323 patch rows of earlier postings now show as
  superseded in lifecycle views, and 64 postings share a version with another
  posting of their series. `backfill-series-chains` above applies it (the
  `--reprocess` only where it re-chains a key for another reason); the chain
  pass reports `versions_planned`, expected near 2,853, with heads moving in 2
  keys. Every later `--reprocess` rewrites these rows and re-chains them back
  to the same values, so its counts include them.
- An inbox's first ingest reads its newest 500 messages to detect its list
  address before the walk, unless one is set, so its cross-posts pin to it
  instead of to an inbox ingested earlier, such as lkml (#855). A
  from-scratch ingest no longer needs `admin canonicals backfill --reprocess`
  afterwards, and inboxes that already hold mail are not sampled. When the
  sample cannot settle an address and the full walk can, ingest logs the
  `admin canonicals backfill --reprocess --inbox` command that re-pins that
  inbox.
- Ingest walks an inbox's epochs in number order. It sorted them by name, so
  epochs 10 and up came before 2 to 9. This affected a from-scratch ingest of
  an inbox with ten or more epochs, such as lkml; a steady-state tick is
  unaffected (#855).
- A patch whose diff is in quilt, `diff -u` or `Index:` format (a `---` and
  `+++` pair followed by a hunk header) now records the files it touches
  (#869). Before, it counted as having no diff, so #837 and #860 cleared a
  re-post in that format as a reply. Newly ingested mail is detected. Stored
  patches have no `article_files` rows for such a diff, so the reprocess in
  the upgrade steps clears those re-posts as replies unless a full
  `backfill-article-files --restart` runs first (step 1); #874 tracks a
  cheaper option.
- A patch is no longer linked to a cover of another revision that it was
  posted long after (#862). When the patch and the cover each name a version
  (`v2`, `v3`), the versions differ and the patch is more than an hour newer,
  it is a later revision answering an old thread, so it gets no series, as
  any other non-link does. On production (2026-10-24) this affects 2,568 rows
  on 491 covers; 19 of 20 sampled were real mislinks. The existing
  `backfill-patch-series --reprocess` unlinks them. The dates compared are
  the archive's, the mirror's git commit time stored in `articles.date`, not
  the `Date` header. A pair posted within the hour stays linked, which keeps
  covers with a typo in the version and per-patch versions (#870); giving the
  patch its own revision's series is #871.
- An in-series patch sent as a reply to the patch before it
  (`git send-email --chain-reply-to`) is linked to its series the same way by
  ingest, a plain `backfill-patch-series` run and `--reprocess` (#840). All
  three walk up the thread through patches of the same total and version to
  the cover. Before, `--reprocess` unlinked what ingest had linked, and a
  plain run linked such a chain only one patch per run. On production
  (2026-10-24) this links 55,925 rows and refuses 7,201 that answer another
  version or total of their patch. The series chain pass now reads these
  patches too: it gives them their cover's head and counts their titles when
  telling two postings apart.
- A no-diff reply that repeats its parent patch's subject from the parent's
  own sender (a maintainer's "Applied" note, a reviewer following up their own
  reply) is no longer stored as a second patch at that position (#860). The
  #837 rule now holds whoever sends the reply: it must repeat its direct
  parent patch and touch no files. Covers keep #820's different-sender rule.
  On production (2026-10-24) it clears 7,213 rows; 49 of a 50-row sample were
  replies, the rest a re-post whose diff is not in git format (#869). The
  existing `backfill-patch-series --reprocess` clears them.
- The merge window now names a sender whose display name is an address after
  the commit author, as it does a sender with no name (#864).
- A reply that repeats a patch or cover subject without "Re:" no longer shows
  the patch state card on its message page (#838). The card now follows the
  stored series columns: a cover or numbered patch subject with no position and
  no key is a reply. A solo `[PATCH]` and a real patch keep the card. Rows
  stored before #837's reprocess still look like patches until
  `backfill-patch-series --reprocess` runs.
- A reply that repeats a patch's subject without "Re:" is no longer stored as
  a patch of the series (#837). It is a reply when it answers a patch with the
  same position, patch count, title and version from another sender, both or
  neither a RESEND, and carries no diff. About 99% of the rows this matches
  are replies (production, 2026-10-24); a re-post whose patch is an
  attachment is cleared too, and a reply that carries a diff stays a patch.
  The backfill counts them as `reply_patch`. A reply that arrives before its
  patch, or through replay, keeps its position until the next
  `backfill-patch-series`.
- Googlebot and bingbot now have their own crawler budget share, 80% of the
  global budget, instead of the 10% default plus a draw on the shared pool of
  unlisted crawlers (#848). Split over many workers, the default share refilled
  too slowly, so a search crawler visiting a few times a day got `429`. A fake
  "Googlebot" User-Agent gets the same allowance at the origin unless the CDN in
  front verifies bots; lower or drop it with `CRAWLER_UA_BUDGETS` (`0` drops a
  default).
- JSON-LD no longer names a sender without a display name "unknown sender"
  (#845). An allowlisted sender is named by its address; any other gets a
  `Person` with no `name`, so no address is exposed and `author` stays present.
- Atom feeds no longer name a sender without a display name "unknown sender"
  (#850). An allowlisted sender is named by its address; any other gets no entry
  `<author>`, so no address is exposed. Every feed now carries a feed-level
  `<author>` with the site name, which entries without their own author inherit,
  as RFC 4287 requires.

### Security

- A sender whose display name is an address no longer exposes it (#852). A
  non-allowlisted address in the name, its own or another (`"a@x.org via list"`),
  now counts as no display name on the page, in JSON-LD and in Atom, and in
  meta descriptions. An allowlisted sender stays named by its address.
- `EMAIL_ALLOWLIST` tokens now match an address by structure, not as a
  substring (#863). `@kernel.org` allowed `a@kernel.org.evil.example`, so anyone
  could opt out of redaction. Now `@domain` (or a bare `domain`) is exactly that
  domain. Subdomains are not included: they would newly show addresses the old
  rule hid, while every visible kernel.org address is exactly `kernel.org`.
  `local@` is that local part at any domain (spoofable, avoid it), and
  `local@domain` is that exact address. The defaults drop `torvalds@` and
  `gregkh@`, which matched any domain and so showed spoofed addresses; the
  current addresses of both come from MAINTAINERS, and `gregkh@suse.de`,
  `torvalds@osdl.org` and `torvalds@transmeta.com` are added for their
  historical mail. Operators with custom tokens should check them against these
  formats: a token that relied on substring or subdomain matching stops
  matching.

## [3.26.0] - 2026-10-24

No migration. After deploying, run `backfill-patch-series --reprocess` once
(it applies #819 and #820 to stored rows and re-chains what it changes,
#824), then `mimir analyze --full` once (#817), since a release without a
migration fires no post-migrate pass; `--full` is right even if the
deployment still sets `ANALYZE_LIMIT`. Rolling back to 3.25.0 is safe; after
a rollback, run 3.25.0's `backfill-patch-series` only with
`backfill-series-chains` after it.

### Changed

- Planner statistics are now full-sample on every ANALYZE, and the daily
  sampled run is gone (#817). A capped `analysis_limit` is not a random
  sample: SQLite reads the first key values and stops, so every index with
  more rows per key than the cap recorded the cap plus one (4001), and the
  daily pass overwrote the weekly full figures within a day. `ANALYZE_LIMIT`
  now defaults to 0 (no cap), and the scheduler's daily `analyze` and
  `ANALYZE_EVERY` are removed; the weekly `analyze --full` stays. A full pass
  holds the writer lock for about 17 s (16.7 s measured on the production
  corpus, 2026-10-22), and a deploy that migrates runs one before the broker
  serves. If you set `ANALYZE_LIMIT`, unset it.

### Fixed

- A reviewer's reply that repeats a cover letter's subject without "Re:" is
  no longer stored as a separate patch series (#820). It is a reply when it
  answers a cover with the same title, version and patch count from another
  sender, and both or neither are a RESEND. 26,673 stored covers are such
  replies (counted on production, 2026-10-23), and 112 patches sent under
  28 of them lose their series. The reprocess counts them as `reply_cover`.
  A reply that arrives before its cover, or through replay, stays a cover
  until the next reprocess.
- Cover letters with a version glued to RFC, RESEND, PATCHES or PATCHSET
  (`[RFCv4 ...]`, `[PATCH RFCv9 ...]`) are read at that version, and a
  dotted base tree such as `v2019.04-aspeed` or `v6.12-rc1` is no longer
  taken for the revision (#819). 514 stored covers change.
- `backfill-patch-series` no longer leaves patch series in the wrong chain
  (#824; patches threaded under another patch excepted, #840). It wrote each row's series head from its own read, so an ingest
  batch landing between the read and the write could be undone, and the
  titles it changed stayed unchained until `backfill-series-chains` ran
  again. Each batch now re-chains the titles its rows leave or join, and
  rows that do not change are no longer rewritten. `backfill-series-chains`
  is needed only once, for history ingested before 3.25.0. A `--reprocess`
  spends about 25 s re-chaining, estimated from a read-only measurement on
  production data (2026-10-24).
- Reviewer pages and subsystem dashboard warms on large lists are faster:
  the reviewer lookup now seeks the trailer index instead of walking every
  article of the list, and the maintainer profile's review-inbox list no
  longer depends on planner statistics to use it (#831). On lkml one
  reviewer lookup went from about 2.5 s to under 20 ms.
- Related discussions on large lists really pin the date walk now (#835).
  The pin added in #785 used SQLAlchemy's `with_hint`, which renders
  nothing on SQLite, so the fast plan depended on the planner's choice;
  the query now carries `INDEXED BY ix_articles_date` itself.
- The crawler budget recognises Lightpanda, a headless scraper that sends
  `Lightpanda/1.0` without any of the default crawler markers (#828).
  `lightpanda` joins the default `CRAWLER_UA_MARKERS`.
- A request for an unknown name at the site root (`/llms.txt`,
  `/apple-touch-icon.png`, `/search`) gets a 404 straight away, instead of a
  redirect to a trailing-slash URL that then 404s (#827). A real inbox name
  still redirects to its dashboard, query string included.

## [3.25.0] - 2026-10-22

### Added

- Patch series that one sender posted under the same cover title are now
  told apart (#816). Before, every posting with that title, such as a
  recurring pull request, counted as one series, so a new posting could be
  marked superseded by an old, unrelated v2 and drop out of triage.
  Articles gain a nullable `patch_series_head_id` column (the migration only
  adds the column, so it is quick on a full archive), and a series diff link
  for a series split off its title takes an `s=<id>` parameter; existing
  links stay the same. Rolling back to 3.24.0 needs `alembic downgrade
  9b2878b4f911`, run from this image before the older image starts (the
  older broker does not know the new revision and refuses to start). The
  downgrade drops the column, which rewrites the `articles` table; its time
  on a full archive is unmeasured.
- `backfill-series-chains` chains the archived history into series, and is
  resumable like the other backfills. Ingest and `admin failures replay`
  chain new postings as they land, re-chaining the whole title a batch
  touches in the same transaction. After deploying, run
  `backfill-patch-series --reprocess` (it picks up the `PATCHv2` fix), then
  `backfill-series-chains`. Run `backfill-series-chains` again after any
  later `backfill-patch-series` run, with or without `--reprocess`: linking
  orphaned patches changes their covers' patch titles without re-chaining
  the title (until #824). Until both backfills have run, ingest chains the
  titles it touches from versions stored before the `PATCHv2` fix, and the
  merge window keeps its old grouping until linux-next's next walk.

### Fixed

- Cover letters written `[PATCHv2 ...]` are read as version 2 (#816).
  Patches and covers headed `[PATCHv2 ...]` behind another bracket or tag are
  now found too. Stored versions change only when
  `backfill-patch-series --reprocess` is run.
- Subsystem triage lists on large patch archives load faster: the
  newer-revision check runs on the page being listed, not on every candidate
  (#785).
- Related discussions on very large lists walk by date, so the lkml query no
  longer reads the whole list on every render (#785).

## [3.24.0] - 2026-10-21

### Changed

- Message pages in very long threads (longer than one thread-view page, 75
  messages by default) show the part of the thread around the message, with
  links to the thread view, instead of every message. A page in the longest
  thread listed all 12,342 messages in 4.9 MB; its tree is now under 50
  rows (#798). The thread root is also found by identity, so a dateless
  reply is no longer taken for it.

### Fixed

- Status pills no longer walk the whole thread to find the thread's latest
  reply; in very long threads every first visit to a message page did (#798).
- The today, yesterday and since pages no longer count a list's whole history
  to show their message total; on lkml that took 2 to 3 seconds per page
  (#801).
- The series diff no longer tries to compare very large patches (over 20,000
  lines), which could hold a worker for many seconds; it links to both
  revisions instead (#801). Rolling back to an earlier release makes
  series diffs cached by this one fail to load until they expire (24
  hours).

## [3.23.0] - 2026-10-20

### Added

- `/merge-window` sorts pull requests to Linus into pending, merged, unknown
  (no commit named) and rejected (Linus replied he won't pull it, or
  unpulled it) columns (#803).

### Fixed

- `/<list>/since/<date>` shows at most the 200 most recently active
  threads, with a note saying so, instead of trying to list every thread
  in up to 90 days (#799).
- Author pages and feeds no longer read the whole archive for a rarely seen
  sender, which took seconds. The front page of smaller lists (latest pull
  requests, stable releases) and of small, quiet ones (recent messages)
  loads faster for the same reason (#796).
- Review counts on patch status pills no longer count a reviewer once for
  every MAINTAINERS section they are listed in; some pills showed several
  times the real number (#800).
- Pages that list many senders no longer re-read the maintainer address
  list for every sender: about 12,000 reads on a message page in the longest
  thread (#797).

## [3.22.1] - 2026-10-19

### Fixed

- Search no longer scans the whole archive: on smaller lists it now takes
  well under a second instead of tens of seconds. On lkml, a search for a
  common term now takes about two seconds where it was instant (#791).
- `/favicon.ico` redirects to `/favicon.svg` instead of to `/favicon.ico/`,
  which returned 404 (#792).
- `/merge-window` rows from senders without a display name show the patch
  author's name from the linux-next commit instead of "unknown sender"
  (#787).
- A tree-wide series on `/merge-window` is no longer listed under one
  deeply nested driver it happens to touch. A subsystem now has to cover at
  least half as many of the series' files as the best-covering one to be
  chosen; among those, the most specific wins (#786).

## [3.22.0] - 2026-10-19

### Added

- `/merge-window` lists the pull requests sent to Linus: `[GIT PULL]`
  messages with Linus in To or Cc, newest first, each marked merged or
  pending. They count from Linus's latest tag, or while the merge window is
  open from the tag before the release (normally the last rc), so pull
  requests sent in the last rc week are listed. Merged means the commit
  named in the message ("up to <sha>") is in Linus's tree after that same
  tag, or a pr-tracker-bot reply says it was merged (the bot replies once
  the merge is in Linus's tree, which also covers a pull whose named commit
  never appears there). The list comes first while the merge window is
  open and after the queue otherwise. Measured on production on
  2026-10-18 since `v7.3-rc7`: 106 `[GIT PULL]` messages, 57 to Linus, 46
  naming a commit; reading them from git took 0.5 s, and one `git rev-list`
  over 20,259 commits took 0.19 s. New pull requests move the page's ETag
  without recomputing the queue (#703).

### Changed

- The "needs attention" and "quiet" triage lists load faster for
  smaller mailing lists (#775). A list under one million articles is
  now read from its own articles instead of walking the whole
  archive's last 180 days. Measured on production on 2026-10-18, first
  page, same rows either way: u-boot 14.02 s to 0.49 s, linux-fsdevel
  13.7 s to 0.35 s, alsa-devel 14.06 s to 0.28 s. lkml and netdev keep
  the old walk, which is faster for them (lkml 0.60 s against 5.58 s).
  A sparse subsystem on netdev is still slow (14.09 s).

- The database now refuses a second inbox with the same list address
  (#658). A partial unique index on `inboxes.list_address` (NULL stays
  shared) backs up the checks in `admin inbox update` and in
  auto-promotion. The broker applies it at startup. If two inboxes
  still share an address, the broker refuses to start, names each
  address and its inboxes, and changes nothing: clear the extra holders
  on the previous release with `admin inbox update NAME --list-address
  ""`, then deploy again. Rolling back needs `alembic downgrade
  1496642cb923`, run from this image before the older image starts
  (the older broker does not know the new revision and refuses to
  start).

### Fixed

- Cache values over the size cap are now dropped inside the broker too
  (#779), as the web tier's already were. The warm and ingest writes
  skipped the check.

## [3.21.0] - 2026-10-18

### Changed

- More patch series are recognised (#711). Measured on production on
  2026-10-18 with this rule, counting articles with no series position:
  651,247 subjects with a list tag before the PATCH bracket (`[U-Boot]
  [PATCH 0/3] title`, 347 distinct tags, led by `[U-Boot]`,
  `[Qemu-devel]` and `[Buildroot]`), and 119,684 brackets without a
  PATCH token (`[RFC 0/6]`, `[net-next v7 02/10]`, `[v2 0/1]`), slightly
  fewer with the position check below. For a list-tagged subject the
  second bracket decides and the series title, and so the series key,
  excludes the tag. A bracket without PATCH counts only with an `N/M`
  whose position does not exceed its total (so a date like `[report
  2024/11]` is out), another word, no PULL or ANNOUNCE and no colon,
  which keeps out build-robot reports (`[linux-next:master 1000/2056]`),
  pull requests and a bare `[0/1]`. The PATCH token is now matched in
  any case (`[patch #1/11]`). Cover letters and in-series patches share
  one predicate for all of this. Existing rows are not touched by the
  deploy: run `backfill-patch-series --reprocess` afterwards. It walks
  every article, and only one session may drive it at a time (#745).
- The patch-state card on a message page follows the same rule, so a
  list-tagged solo patch (`[U-Boot] [PATCH] fix`) now gets one too. It
  used its own check for solo patches, which only read the first
  bracket. A subject that is only a PATCH bracket with no title
  (`[PATCH]`) no longer gets a card (#711).

## [3.20.0] - 2026-10-18

### Added

- A crawler budget in the web tier: a crawler over its budget gets `429
  Too Many Requests` with `Retry-After` and `Cache-Control: no-store`,
  without any database, blob or render work. It is off by default, so
  deploying this release changes nothing until you set a budget.
  Motivation, measured on production from 2026-10-17 19:41 to 2026-10-18
  09:31 UTC (13.8 hours, 8-core host): Applebot made 124,026 requests
  (about 9,000 an hour), 1,828 of 2,041 requests in a 10-minute sample,
  from 4,199 IPs in one /16 with at most 3 requests per IP per 10
  seconds, so no per-IP limit at the CDN can touch it without hitting
  readers first, and Apple documents that Applebot ignores
  `Crawl-delay`. `CRAWLER_BUDGET_PER_MINUTE` is the budget for all
  crawlers combined and the master switch (0 gates nothing).
  `CRAWLER_UA_BUDGETS` (JSON) is merged over a default list of Applebot,
  Bytespider, PetalBot, meta-externalagent, facebookexternalhit, Slurp,
  msnbot and Baiduspider, each at 10% of the global budget:
  `{"Applebot": 50}` changes only Applebot, `{"Bytespider": 0}` drops
  it, a new key adds a crawler. Keys are case-insensitive substrings of
  the User-Agent (pick distinctive names; a key equal to a marker is
  refused): a global 120 with Applebot at 10 is 12 a minute for
  Applebot. A crawler with no entry is recognised by a product token
  ending in `bot`, `crawler`, `spider`, `curl`, `wget` or
  `python-requests` followed by a slash (`Googlebot/2.1`, `GPTBot/1.0`,
  `curl/8.5.0`; set `CRAWLER_UA_MARKERS` to change the list) and gets
  `CRAWLER_DEFAULT_UA_PCT` (default 10) of the global budget, so once
  the global budget is set every recognised crawler, Googlebot and
  Bingbot included, is held to 10% unless it is listed with its own
  percentage. All unlisted crawlers together are also capped at
  `CRAWLER_UNLISTED_POOL_PCT` (default 30) of the global budget, so a
  flood of invented crawler names cannot starve listed ones; unlisted
  real crawlers share that pool with the flood, so list a crawler to
  protect it. The slash is required so a browser on a device named
  `CUBOT X30` is not gated. Your own scripts and smoke checks that use
  curl, wget or python-requests count as crawlers once the global budget
  is set: give them a percentage in `CRAWLER_UA_BUDGETS` or a different
  User-Agent. `CRAWLER_RETRY_AFTER_SEC` (default 120) sets the header.
  Buckets are per worker process at budget divided by `WORKERS`, which
  mimir now reads, and hold ten seconds of their rate, so in any window
  the web tier admits at most that window's share of the budget plus ten
  seconds' worth. Never gated: `/robots.txt`, the sitemaps, `/healthz`,
  `/readyz`, static files, and any request that is not a recognised
  crawler. A deferred-count warning is logged at most once a minute per
  crawler per worker (#761).

### Changed

- `warm-cache` now refreshes the inboxes in `PINNED_INBOXES` first, in
  that order, then the rest by name. It used to go alphabetically, so on
  a slow cycle the most-read dashboards (lkml) waited behind every inbox
  that sorts before them, and a short-lived key could expire before its
  turn. The front page and `warm-cache` now share one definition of
  pinned order (#763).
- The broker health check is now `mimir-broker-ping`, a separate command
  that does not load the application. `mimir broker-ping` loads all of
  mimir before it pings, and on a busy production host (8 cores, load
  average about 17, measured 2026-10-18) that took 3.5 to 8.3 seconds,
  so the broker was reported unhealthy while it answered every ping. A
  ping without the application import took 0.44 to 0.78 seconds there.
  `mimir broker-ping` still works and gives the same answer. If your
  own Compose file calls `mimir broker-ping` in its `test:` line, change
  it to `mimir-broker-ping` (#758).

## [3.19.0] - 2026-10-17

### Changed

- An `INBOXES` key that is not a slug (lowercase letters, digits and
  hyphens, 1 to 64 characters, no hyphen at either end) now stops
  startup with an error naming the key. Since 3.18.0 such an inbox
  loaded, then made `mimir ingest` and `mimir warm-cache` stop at it.
  The nested env form keeps underscores (`INBOXES__linux_arm_kernel__...`
  is the inbox `linux_arm_kernel`), so spell such a list with hyphens
  in JSON `INBOXES` instead (#747). On a deployment that already
  bootstrapped such an inbox, a renamed key starts a new inbox and
  leaves the old row and its articles under the old name; check before
  upgrading.
- `--restart` on `backfill-article-files`, `backfill-article-trailers`,
  `backfill-patch-series` and `admin canonicals backfill` now reports
  what it discards and no longer discards a run that has examined
  articles unless `--yes` is also given. Without `--yes` it prints the
  run (id, start time, cursor, examined count) and the command that
  resumes it, and exits non-zero without walking anything. A run with no
  progress is still discarded without asking, and a discarded run is
  printed (`discarding run N ...`) and logged by the broker at WARNING.
  Anything scripting `--restart` against a run with progress must now
  add `--yes`, or better, resume without `--restart`.
- The four chunked backfills now drive a run from one session at a
  time. A second invocation on a run whose last committed batch is
  under 300 seconds old exits non-zero (`run N is in progress ... Stop
  it first, or wait S s if it was just killed.`) and changes nothing;
  before, it joined the run and both sessions walked the same articles.
  `--restart` and `--restart --yes` refuse a live run too, so they can
  no longer delete a run another session is driving. A run left by a
  killed session becomes takeable after the wait; there is no override.
  A session that ends on its `--limit` releases the run, so the next
  invocation continues it at once.

### Fixed

- `admin canonicals backfill` no longer ends a chunk with a
  `TimeoutError` when the writer is slow to reach the list-address
  promotion sweep. The walk now logs a warning once per chunk and
  carries on; the sweep still runs when the writer gets to it.

## [3.18.0] - 2026-10-15

### Removed

- The deprecated `MAINLINE_TREE_URL` / `MAINLINE_TREE_PATH` settings.
  They seeded only the `linus` tree; an env that still sets them is
  now ignored and gets the curated default tree set. Set
  `TREES__linus__URL` / `TREES__linus__PATH` to override `linus`
  alone (any `TREES__*` key replaces the whole default set).

### Changed

- The broker now rejects an inbox name that is not a slug (lowercase
  alphanumeric and hyphens, 1 to 64 characters) on `ingest_inbox`,
  `reindex`, `backfill_canonicals`, `backfill_thread_roots`,
  `warm_inbox` and `warm_subsystem`, as it already did on the inbox
  admin ops. Inboxes created through `admin inbox` are always slugs,
  but `INBOXES` config keys are not checked: a key with an underscore,
  capital or dot now makes `mimir ingest` and `mimir warm-cache` stop
  at that inbox. Check your `INBOXES` keys before upgrading.

### Fixed

- The subsystem triage lists and `/merge-window` now show a series and its
  unversioned `RESEND` or `RFC` repost as one row. They were stored as
  `resend` and `rfc` beside `v1` and listed twice, though all three are
  revision 1. The row is the real submission (`v1`) when there is one, not
  an RFC that came first, and "+N more" counts that posting's patches only.
  The revisions panel and the series diff still keep them apart (#691).
- The subsystem activity and active-reviewer lists now count messages
  from the first day of their window, which were left out (#740).
- Warm-cache keys whose TTL is shorter than twice the refresh window
  were refreshed from a wider band than the configured cap allows
  (a 300s key under a 600s window from 300s out instead of 150s).
  The band is now computed from the key's own TTL.
- The subsystem triage queues no longer pass dates to SQLite through Python's
  deprecated default datetime adapter, which a future Python removes. The
  date bounds are now sent in the same format the database stores.

## [3.17.1] - 2026-10-14

### Fixed

- With more than one long worker, two inboxes ingesting the first copy of the
  same message at the same time no longer lose the second inbox's link. The
  second insert was a no-op and its link was dropped, so the message stayed
  missing from that inbox until a reindex. The link is now added, and the
  canonical pin is re-picked over the links as they stand when the batch is
  written, for this case, for cross-post links and for `admin canonicals
  backfill`, so parallel ingest ends on the same pin as serial ingest and a
  backfill chunk no longer overwrites a pin that ingest wrote while it ran
  (#722).
- A message page's ETag now changes when a sibling revision of its patch is
  cross-posted to another inbox. The revisions fold links each revision
  through its canonical inbox, so before this a conditional request could get
  a 304 for a page whose fold link had since moved. The thread page's ETag
  also rotates in this case, though that page does not show the fold (#687).
- A message's pinned canonical inbox is now always one of the inboxes it is
  filed in. The pin was picked from every inbox named in To/Cc, so about 1.5%
  of stored pins (107,269 in the measured production range) named an inbox
  with no copy of the message. A cross-post arriving from another inbox now
  re-picks the pin, so a topical list's copy still takes over from the
  firehose copy that landed first. Stored rows are fixed by one more
  `admin canonicals backfill --reprocess --restart`, run after the deploy:
  since #680 plain `--reprocess` resumes an unfinished run from its old
  cursor and would skip the ids above it (#675).
- The activity chip counts replies in the list you are viewing only. A reply
  that landed in another list moved the chip on message and thread pages
  without moving the ETag, so a cached page kept the old chip behind a 304.
  A cross-posted patch can now show a different chip in each list (#676).
- A Subject header the sender folded across lines is stored on one line.
  Folded subjects kept their line break, so both series parsers missed them:
  about a million numbered patches (production, 2026-10-12) had no series
  key, position or version, so they showed as one row per patch in the
  triage lists and were missed by the revisions fold and SUPERSEDED. New
  mail is unfolded at ingest. For stored rows, run `backfill-patch-series
  --restart` once (`--reprocess` is not needed): it rewrites folded
  subjects, in every mode, then finds their series, and reports
  `subjects_unfolded`. Without `--restart` an unfinished earlier run resumes
  from its old cursor and skips the rows above it. If this run is
  interrupted, run it again without `--restart` to resume (#710).
- Closing a broker client while its reader thread was waiting no longer logs
  an unhandled `ValueError` traceback; the reader ends as it does when the
  socket drops (#699).

## [3.17.0] - 2026-10-12

### Added

- `/merge-window`: the patches in linux-next that Linus's tree does not have
  yet, linked to their threads, with the tag Linus's tree is at. Grouped by
  kernel subsystem: each patch appears once, under the most specific
  MAINTAINERS subsystem it touches, with its list and the other subsystems it
  touches on the row; subsystems with 25 or more queued patches get their own
  section (with a stable anchor), the rest are under "Smaller subsystems". A
  series shows once, by its cover letter. Only commits with a `Link:` trailer
  are counted; queued messages not archived here are counted, not listed.
  Linked from the front page and listed in `/meta-sitemap.xml` (#672). It
  says whether the merge window is open (after a release tag) or when it
  opens (at an rc tag), folds each section after 20 rows behind "Show all",
  and says how many commits in linux-next link their mailing-list patch, from
  the walk that built the list (#703). That count is stored on
  `mainline_state` (migration at broker startup, two new nullable columns)
  and appears after the next linux-next walk.

### Changed

- Resolving a patch's subsystems (the subsystem line on every patch's message
  and thread page) indexes the MAINTAINERS rules by directory and keeps the
  index per process until the rules change, instead of decoding and walking
  all ~10k rules per call. Same results; locally about 65 times faster on a
  production-sized rule set (median 23 ms to 0.35 ms), and production measured
  75 ms per patch before (#705).

### Fixed

- The curated `pci` tree now follows what linux-next pulls,
  `pci/pci.git` branch `next`. It used `helgaas/pci.git` at HEAD (`main`),
  which holds nothing beyond Linus's tree, so it never produced a row and
  patches queued in pci never showed "also in pci" (#713). Rows fill in at the
  next pci walk after deploy.
- Changing a tree's URL in config now reaches a mirror that already exists:
  before fetching, mimir points the mirror at the configured URL (logged as a
  warning). Before, the mirror kept fetching from the URL it was cloned from
  (#713).
- Lifecycle pills no longer show "pending" for patches that are only in
  linux-next while its daily rebuild runs. The rebuild used to delete all of
  linux-next's rows before walking it again, so readers saw an almost empty
  tree for the length of the walk. It now applies the difference in one
  transaction at the end: readers see the previous set or the new one, a walk
  that fails part-way changes nothing, and an unchanged tree writes no rows
  (#671).

## [3.16.0] - 2026-10-12

### Changed

- mimir now runs on Python 3.15, free-threaded (3.15t) in the image, and
  requires it (`requires-python = ">=3.15"`). The image builds from
  python-build-standalone `20261009`. pydantic moves to 2.14.1
  (pydantic-core 2.50.1), the first release with free-threaded 3.15 wheels
  for Linux. Parsing 25,837 real messages (lkml and workflows) gave identical
  results on 3.14 and 3.15 (#689).

## [3.15.0] - 2026-10-12

### Changed

- A subsystem's needs-attention and quiet lists show each posting of a series
  once, as its oldest patch with "+N more in this series" (the posting's other
  patches), instead of one row per patch. A long series no longer fills a
  list, and a `RESEND` that names its version (`[PATCH RESEND v2]`) folds into
  the original (#686).
- The quiet list leaves out patches with a newer revision, using the same
  rule as the SUPERSEDED pill and the needs-attention list (#688).

## [3.14.1] - 2026-10-11

### Fixed

- The SUPERSEDED pill now shows when a newer revision of a patch exists. It
  never showed before: versions are stored as `v2`, and the query read them
  as 0. `rfc` and `resend` count as revision 1 (#677).
- The SUPERSEDED tooltip names the newest revision with that revision's own
  date, and the LANDED tooltip shows one real Linus commit (the earliest, as
  the card does). Each used to take its two values from different rows when
  there were several (#678).
- Message and thread pages now get a new ETag when a reviewer's name or
  address is rewritten in place (for example by `backfill-article-trailers
  --reprocess`), and when a tree's `TREES__<name>__DISPLAY_NAME` changes.
  Before, caches kept the old tooltip or "Queued in" label (#678).
- The page ETag also moves when `backfill-patch-series --reprocess` renumbers
  a revision in place, which can flip the SUPERSEDED pill or change its
  tooltip at the same revision count.
- The QUEUED tooltip and the "Queued in" sentence name the same commit when
  one tree holds two at the same time.
- A subsystem's needs-attention list now uses the same "superseded" rule as
  the pill: same patch position and a higher revision. Before, any later post
  with the same series key counted, so in a multi-patch series every patch
  but the last posted dropped off the list.

## [3.14.0] - 2026-10-11

### Added

- `admin canonicals backfill`, `backfill-article-files`,
  `backfill-article-trailers` and `backfill-patch-series` now resume an
  interrupted run where it stopped, instead of starting again at the newest
  article. A broker restart (every deploy), a dropped SSH session or a killed
  CLI used to cost a `--reprocess` run all its progress, and a full
  `--reprocess` takes most of two days. The broker keeps each run's cursor in
  a new `backfill_runs` table (migration at broker startup, new empty table),
  written in the same transaction as each batch. Re-run the same command to
  continue; it prints `resuming run started <time> UTC at id N`. A run is keyed
  by the command plus `--reprocess` and `--inbox`, so a different `--inbox`
  starts its own run. `--limit` still caps one session: a run stopped by it
  stays open and the next invocation continues it. A run that reaches the
  oldest article is finished and never resumed. New `--restart` flag on all
  four commands discards an unfinished run and starts again at the newest
  article; use it after changing an inbox's `--list-address`. The summary now
  labels its counts as this session's and adds the run's start time, its
  examined count across all sessions, and whether the run is finished or still
  open; it starts `this session:` where it used to start `backfill complete:`,
  so update any script matching the old prefix (#680).

## [3.13.0] - 2026-10-10

### Fixed

- Patches that reach Linus's tree through a subsystem tree (net-next, tip,
  mm, pci, bpf-next) or linux-next now show as landed. The subsystem tree
  recorded the commit first and the Linus walk's row for the same commit was
  dropped, so the pill stayed "queued" after the merge. A migration adds
  `tree_name` to the `mainline_commits` key so each tree keeps its own row;
  it rebuilds the table at broker startup, copying every row (325,761 on
  production, 2026-10-10; copy time unmeasured). Run
  `update-mainline --rewalk` once after deploying to recover the missing
  Linus rows; on production on 2026-10-09 the Linus tree's part of a rewalk
  (1,484,900 commits) took about 13 minutes. linux-next's daily walk now
  skips commits already in Linus's tree, like the subsystem trees, instead
  of walking its whole history. The tree a queued pill names no longer flips
  between a subsystem tree and linux-next when both hold the commit (#673).
- Message and thread pages no longer keep a stale lifecycle pill or patch
  card ("Queued in linux-next" when the patch has landed, an old revisions
  fold) behind a 304. Their ETag counted landing rows and took the newest
  date, which stays the same when a patch moves from linux-next to Linus's
  tree, and the pill and card came from 5-minute caches the ETag did not
  see, so a cache could hold old content under a current validator for
  good. The ETag now carries every landing row (tree, commit and date), and
  both caches are keyed by the ETag's content part (the ETag without the
  page number and the full/htmx choice), so a cached pill or card is reused
  only while the page content is unchanged, and every page of a thread
  shares one entry. They stay cached because computing them on
  every request walks the whole thread: about 120 ms per uncached compute
  on the largest thread (12,342 messages, measured on production
  2026-10-10). Two
  known exceptions remain: the activity chip is relative to the current time
  and ages within the 5-minute cache, and a reply that lands only in another
  list still moves the chip without moving the ETag (#676).

### Upgrade notes

- The deploy restarts the broker, which ends any running
  `admin canonicals backfill --reprocess`; that command cannot resume and
  starts again from the newest article. Let it finish first.
- Run `update-mainline --rewalk` straight after the deploy, before
  linux-next's next daily walk. Patches that linux-next recorded before
  Linus did were stored only under linux-next; that walk now skips
  commits Linus has and drops those rows, and until the rewalk restores
  the Linus rows those patches show as pending and appear in triage.
- Rolling back to 3.12.x needs `alembic downgrade 1072ad1fae96`, run from
  the 3.13.0 image (the 3.12 image does not know the new revision and its
  broker refuses to start), before the old image starts. Without it the
  3.12 walker's insert also fails, because it names the old two-column
  key. The downgrade keeps one row per commit, preferring Linus's.

## [3.12.0] - 2026-10-09

### Added

- `update-mainline --rewalk` walks each tree again from the start, ignoring
  the cursor and the walk interval; subsystem trees still skip commits already
  in Linus's tree, as on their first walk. Run it once after deploying the
  trailer fix below; existing rows are kept. Its cost on a full Linus tree is
  unmeasured. Past the CLI's 600 s RPC timeout the command exits with
  `rpc timed out` while the broker keeps walking: judge completion from the
  broker log rather than rerunning (#668).

### Fixed

- The tree walker now recognises `Link: https://patch.msgid.link/<msgid>`
  trailers, b4's default since 2024, and `Message-ID:` trailers from
  `git am --message-id` (in the final trailer paragraph only, so a quoted mail
  header in the body is not taken for one). On Linus's tree since 2025-10-01 that is about 41,500
  `patch.msgid.link` and 1,500 `Message-ID:` trailers missed, against 12,000
  lore links recognised, so most applied patches never showed as queued or
  landed. Commits already walked need `update-mainline --rewalk`. Message bodies
  quoting a `patch.msgid.link` URL now get a `(local)` link too (#668).

- A message page's ETag now changes whenever its `rel=canonical` does. It
  missed two cases: a change in the other inbox's copy of the thread when the
  canonical points there, and a `thread_root_id` repair that switches the
  canonical between the message and its thread page. Edges and crawlers kept
  getting 304s for the old canonical. A 304 now costs the canonical lookup a
  full render already did (#656).

- Nine more list hosts count as mailing-list hosts, so the inboxes for
  intel-wired-lan, cocci, u-boot, buildroot, dpdk-dev, linux-f2fs-devel,
  linux-m68k, openvpn-devel and the OpenEmbedded and Yocto lists can be picked
  as canonical. Set each inbox's address with
  `admin inbox update --list-address`, then run
  `admin canonicals backfill --reprocess`: articles already pinned keep their
  canonical until then. Deployments that already list these hosts in
  `LIST_HOST_SUFFIX_OVERRIDES` can drop them (#645).

## [3.11.1] - 2026-10-09

### Fixed

- `backfill-article-files` and `backfill-article-trailers` no longer skip an
  article whose stored canonical inbox is not one it is filed in. They read it
  from the canonical inbox when it is filed there, else from another inbox it
  is filed in. Such articles were skipped on every run. They have no rows yet,
  so a plain re-run picks them up; `--reprocess` is not needed (#662).

- Series diff links no longer 404 when a revision was not sent to the list in
  the URL. Each side is now read from an inbox the message is filed in, and
  the diff page links to each message at its canonical address. A resend
  with the same version as the current one no longer gets a "[diff vs
  current]" link, since that diff can never exist. The diff page now names
  one canonical address, query string included, for its canonical and
  `og:url`: the same address as the revision panel's link. It used to name
  the bare `/series/<key>/diff`, which 404s. The 404 page now shows the reason a route
  gives, such as the revisions that do exist (#661).

## [3.11.0] - 2026-10-08

### Added

- `mimir admin inbox update NAME --list-address ADDR` sets an inbox's list
  address and refuses one another inbox already holds. It warns when the host
  is not a known list host, since such an address never matches. `''` clears
  it and hands the inbox back to auto-detection, which can promote a
  cross-post address again. Run `admin canonicals backfill --reprocess`
  afterwards to recompute canonicals (#645).

### Changed

- Build the sitemap index in about 10 s instead of 41 s, and the meta
  sitemap almost instantly. The newest date per inbox now comes from the
  inbox record, and one query per inbox counts both roots and thread pages
  (#640).

- Warm the sitemap index on the per-minute fast tier instead of the hourly
  slow tier. On the slow tier it could expire before being refreshed, so a
  crawler waited for the rebuild. It is now also warmed within a minute of
  startup (#589).

- `THREAD_VIEW_RENDER_CAP` below 1 now stops startup with a validation
  error. It used to be raised to 1 silently, which showed one message per
  thread page (#612).

- Answer a message URL whose article exists but is filed under the wrong
  list with a 301 to its canonical message URL instead of a 404, so links
  already collected from the wrong-list bug consolidate. A wrong date or an
  unknown id still returns 404 (#648).

### Removed

- Drop the `asnum` access-log field. No proxy sets `X-ASN`, so the field
  held `null` or a value the client sent, not IP metadata (#615).

### Fixed

- Only render subsystem reviewer links for addresses accepted by the reviewer
  route (#611).

- Reviewer pages no longer link a message under a list that does not hold
  it, which returned 404. Subsystem dashboards now link a cross-posted
  message under the same list its page names as canonical (#646).

- Message pages now revalidate when an article's canonical inbox or its
  list of inboxes changes, so caches and crawlers stop receiving a stale
  canonical or "Also in:" line (#645).

- List-address auto-promotion no longer gives an inbox an address another
  inbox already holds. A small list whose mail is mostly cross-posted to a
  bigger one used to take the bigger list's address, which pointed canonical
  links at inboxes that do not hold the message. The list hosts of op-tee,
  xen-devel, cip-dev, b.a.t.m.a.n and kernelnewbies are now recognised, so
  a new install can promote those inboxes to their own address. An address
  already set is kept; correct it by hand, see #645 (#647).

## [3.10.1] - 2026-10-06

### Changed

- Update HTMX to 2.0.11 for message navigation and load-more controls (#623).

- Refresh SQLAlchemy to 2.1.3, Dulwich to 1.2.17, and compatible runtime
  dependencies (#621).

- Development and container runtimes use Python 3.14.8. The container uses
  Astral’s 20261003 free-threaded build (#620).

### Fixed

- Preserve page navigation and thread controls when browser history must reload
  a page missing from the HTMX cache (#629).

- Restore the message page’s flat-view link to the appropriate thread page (#628).

- Thread controls and keyboard navigation keep working after browser Back/Forward
  restores a cached page, including the active-message marker (#623).

## [3.10.0] - 2026-10-02

### Added

- JSON access logs include fetch metadata, accepted content and language,
  HTMX and prefetch headers, optional proxy-supplied country and ASN, and
  known response body size to help investigate automated traffic (#604).

### Changed

- SQLAlchemy moves from 2.0.54 to 2.1.1. It ships a C extension, so
  confirm the broker is still running GIL-free after deploying this
  release.

### Fixed

- Sitemap caches follow changes to the thread render cap, so origin responses
  stop advertising obsolete thread pages without waiting for cache expiry (#567).

- The message page's ETag now carries the thread render cap, which its
  canonical URL already depended on. Changing the cap is an environment
  edit on an unchanged image, so no other part of the validator moved:
  caches and conditional-GET crawlers kept a page whose canonical named
  a thread page that no longer held the message, and that URL 404s once
  the cap grows. The thread view already folded the cap in; this makes
  the two surfaces agree.

- Maintainer sitemaps and page links now use the profile route's address
  validation. Unsupported addresses remain visible as text but no longer
  produce links to 404 pages (#565).

## [3.9.0] - 2026-10-01

### Fixed

- `mimir reindex` works against a deployed instance again. It
  resolved its writer through the broker context, which only
  `serve()` ever sets, so a Click command run from `mimir-tasks` or
  `podman exec` raised `RuntimeError("No active broker")` the moment
  the re-walk started. Broken since the single-writer migration
  rather than a regression, and invisible to the suite because
  conftest installs a broker context session-wide. Now dispatched as
  a broker RPC. (#547)
- `mimir reindex --from-scratch` releases the single writer between
  rebuild passes instead of holding it for the whole thread-root
  rebuild, so concurrent cache writes drain between passes rather
  than queueing behind the entire operation. (#546)
- Patch badges, the revisions fold and the synthesis line now
  refresh when navigating between messages inside a thread. They
  lived outside the htmx-swapped region, so an intra-thread swap
  left the previous message's patch metadata on screen. (#536)

- The sitemap index groups inbox-years with at most 20,000 thread roots
  into yearly sitemaps when their expanded thread-page URLs also fit
  the 50,000-URL limit, adding index headroom (#551). Other years retain
  monthly pages. Existing monthly sitemap URLs keep working, and yearly
  URLs support paging after growth.

- A message whose body carries extremely deep quote nesting no longer
  returns 500. Rendering a quote recurses once per level, so the depth
  was the sender's to choose and the stack was the only limit
  (`RecursionError` at roughly 497 levels, lower inside a request).
  The message view is public and unauthenticated, and the body is
  re-derived from the mirror on every read, so one crafted post made
  its own page permanently unavailable. Quoting past
  `MAX_QUOTE_DEPTH` (64) now renders flat, with a summary line
  naming the depth in place of the markers, so no text is dropped.
  The flattened lines keep DCO trailer redaction and linkification,
  which required stripping the remaining `>` prefixes: the trailer
  match is anchored at line start, so leaving them on would have
  silently disabled redaction past the cap. Deepest quoting measured
  across 1,000 messages from two inboxes on 2026-09-29 was 7.

  A companion `MAX_QUOTE_LEVELS_PER_RENDER` (512) bounds the total
  quote levels one message may render, across all its quote blocks.
  The depth cap alone bounds a single block, and a body may hold
  unboundedly many, so quote rendering still amplified a body by
  about 89x into HTML: measured 1.05 MB in to 93 MB out, linearly,
  which at the 50 MB message ceiling reached the gigabytes on a
  public uncached page. Now about 3x, and a 4 MB adversarial body
  renders in 1.2 s with a 46 MB peak instead of 9.6 s and 1.1 GB.
  Worst observed in real mail is 44 total levels, p99 is 14.

- Quoted patch hunks now keep their syntax highlighting past the first
  chunk. A reviewer who quotes a patch in pieces with commentary
  between them leaves every piece after the first with no `---` or
  `@@` to open a diff, so those pieces rendered as plain text. They
  are now recognised by shape: three or more lines, all diff-shaped,
  with an addition or deletion among them and an added or context
  line, scoped to quoted content. A `- item` bullet list, uniformly
  indented prose, and any run containing a prose line all stay prose.
  Measured on the 400 most recent linux-wireless messages
  (2026-09-28): 29 of them gain highlighting, none lose any.

  Known limit, since the shape is genuinely ambiguous: a bullet list
  whose items have indented continuation lines is indistinguishable
  from a hunk of deletions and context, and is rendered as a diff.

### Removed

- The unused systemd deployment path under `deploy/systemd/`.
  Production runs podman quadlets from its own deployment config;
  these units documented an arrangement nothing used, and kept a second,
  diverging description of the deploy alongside the real one.
  (#558)

### Changed

- `mimir warm-cache --tier` help no longer tells operators that
  `fast` covers sitemaps. The sitemap surfaces moved to the slow
  (hourly) tier, whose cadence is all their date-grained `<lastmod>`
  can express, and `--tier fast` now dispatches no global targets at
  all. The same stale claim was corrected in three other places.

- A quoted patch hunk now renders an email address embedded in patch
  content (a `MODULE_AUTHOR` line, a MAINTAINERS `M:` entry) verbatim,
  where it previously showed `[off-list ref]`. That text was never a
  redaction policy: it is the Message-ID linkifier failing to resolve
  a `<local@domain>` token, and the same patch sent to the list rather
  than quoted already rendered the address verbatim. Quoted and
  unquoted hunks now agree. Measured at 4 of 400 recent
  linux-wireless messages. DCO trailer redaction is unaffected and
  cannot be reached this way; see CONTEXT.md "Redaction is a
  display-time decision".
- `text/plain; format=flowed` bodies (RFC 3676) are now decoded at
  parse time: space-stuffing is removed and soft line breaks re-join.
  Undecoded, a stuffed quote arrives as `' > text'`, which the quote
  matcher (anchored at the start of the line) does not see at all, so
  the whole message rendered as one literal text block with no quote
  structure, no fold, and no diff detection inside the quoted hunks.
  Flowed is ~8% of recent lkml and ~4% of recent linux-wireless
  messages, though the stuffed variant that causes the visible damage
  is much rarer.

  Note for operators: `article_files` and `article_trailers` are
  derived at ingest from the same parsed body, so those rows could in
  principle differ for a flowed message re-ingested after this
  release. Patches are effectively never sent flowed, so no backfill
  is proposed.

## [3.8.1] - 2026-09-27

### Changed

- Dependency refresh: sqlalchemy 2.0.54, alembic 1.20.0, dulwich 1.2.15,
  pydantic 2.13.5, pydantic-settings 2.15.0, pygments 2.21.0, gunicorn
  floor 26.2.0. sqlalchemy and dulwich carry C extensions, so the
  post-deploy smoke for this release includes confirming the broker is
  still running GIL-free (3.14t re-enables the GIL when a C extension
  lacking `Py_GIL_DISABLED` is imported, and `PYTHON_GIL=0` is what
  holds it off).
- Lint is now governed by an explicit ruff rule set rather than the
  tool's defaults, which moved from 59 enabled rules to 413 between
  0.15.21 and 0.16.x. No runtime change; recorded because it is why this
  release touches 130-odd files with mechanical import-order and
  `datetime.UTC` rewrites.

### Fixed

- The subsystem dashboard no longer 500s when two MAINTAINERS sections
  differ only in case. The URL form is lowercased and `subsystems.name`
  carries no unique constraint, so such sections collapse onto one URL
  and the lookup raised rather than resolving. It now serves the first
  by a stable order, which beats a 404 because the two are
  near-duplicates and a reader wants the content. No occurrences on
  production; one upstream edit away.
- `VACUUM` reports whether it could collapse the WAL, and no longer
  reports a compaction as a loss. The post-VACUUM
  `wal_checkpoint(TRUNCATE)` is a silent no-op whenever another
  connection holds the database open, which on a live deployment is
  always, because the web and tasks containers hold read connections
  continuously. The WAL therefore stays at roughly database size until
  every connection closes, so the data volume needs room for about
  twice the database rather than once. `mimir vacuum` now says so.

  The size figures also move to one basis: all three are the database's
  logical size (`page_count * page_size`), so `before - after` is
  exactly `reclaimed`. Summing the on-disk files reported -16.7 GB for a
  compaction, because the WAL had just been inflated by the rebuild;
  diffing the main file alone reports 0, because with any reader
  connected a checkpoint cannot advance and the main file never moves.
  The logical size is unaffected by checkpoint timing, and the on-disk
  footprint is logged for whoever is chasing disk.
- `import mimir.web` could have started raising `ImportError` after the
  import-order sweep. `mimir/seo` deliberately keeps its `mimir.web`
  imports inside function bodies to avoid an import-time cycle, which
  only holds while `mimir.web` is the package entered first; the sweep
  hoisted a `mimir.seo` import above the side-effect imports that
  guarantee it. Latent rather than live (no module-level `mimir.web`
  import exists under `mimir/seo/` today), and now fenced and pinned by
  a test that reads the real `sys.modules` entry order.
- The test suite can no longer trigger a ~3.6 GB `git clone` of
  torvalds/linux. `mainline._ensure_tree` clones whenever its target
  path is absent, and `--skip-fetch` does not prevent that (it skips
  the fetch on an existing clone only), so a fresh checkout downloaded
  a kernel while every machine that already had the tree passed
  silently. Any route to a clone now fails the test immediately, naming
  the URL it would have fetched, via `pytest.fail` rather than an
  assertion: `update_mainline` isolates per-tree failures behind
  `except Exception`, which would have swallowed an `AssertionError` on
  the one production path that reaches the clone.


## [3.8.0] - 2026-08-03

### Changed

- The whole-thread view is paginated, at
  `/<inbox>/<YYYY>/<MM>/<root-id>/t/<page>`, with page 1 staying at the
  bare `/t` so no existing URL moves. It renders
  `THREAD_VIEW_RENDER_CAP` messages per page (default raised from 50 to
  75) and nothing is truncated at any value, which is what the cap
  used to control; it is now purely a page-weight budget. The
  "N further messages" list it replaces is gone. The next-page control
  is an ordinary link that HTMX upgrades into an in-place append, so a
  conversation reads without page reloads while still working without
  JavaScript and remaining a path a crawler can follow.
- Messages in the thread view are ordered by arrival rather than
  depth-first through the reply tree. The page never drew the
  hierarchy, and reconstructing that order required walking the whole
  reply graph, which is the cost this release removes. A flat view in
  arrival order is what a mailbox is.
- A message in a multi-message thread canonicalises to the thread page
  that contains it, rather than only when it fell inside the render
  cap. Each page is self-canonical and every page is listed in the
  sitemap.
- The render cap default is 75. It bounds one thing: how much HTML a
  single page can be. Measured on the production archive, a message is
  about 11 KB of HTML on an ordinary inbox and about 101 KB on syzbot,
  whose CI reports carry kernel logs and reproducers, so a 200-message
  page is roughly 2.2 MB in the common case and over 20 MB there. At 75
  the sitemap cost does not constrain the choice in either direction:
  16,726 of 6,074,908 thread roots hold more than 75 messages and so
  paginate, adding 24,753 URLs, or +0.41%.

### Fixed

- The whole-thread view no longer rebuilds an entire thread to render
  one page of it. It reconstructed membership by walking the reply
  graph, then discarded everything past the render cap, so every
  message in a conversation was visited to show fifty. On the largest
  thread in the production archive (12,342 messages) that walk was 14.4
  seconds of a 15.5 second response, and it was paid even when the
  answer was a 304, because the validator is derived from the thread's
  shape. Membership now comes from the per-inbox thread-root column
  added in 3.7.0: on that same production thread, 6 ms against
  14,424 ms for the walk it replaces.
- A thread deeper than 1000 replies no longer renders short *in the
  thread view*, which reads the root column directly instead of walking
  the reply graph. The recursive walk stopped at that depth and
  silently returned a partial conversation; it still backs the message
  page's thread tree and the fallback path, so the limit is narrowed
  rather than gone. The deepest thread in production is 63, so this was
  latent either way.
- Structured data on the thread view nests each reply under the message
  it answers. Every reply was previously attached directly to the
  thread root, which told search engines that a reply to a reply was an
  answer to the original post.
- A thread whose root-pointer column is incomplete for any of its
  messages is rendered in full from the recursive walk and makes no
  page claims at all: its messages keep their own canonical, and its
  root is listed in the sitemap as a message URL. Previously the parts
  of the system that count and rank messages could disagree with the
  part that renders them, which put a message's canonical on a page
  that did not contain it.

## [3.7.1] - 2026-08-01

### Fixed

- Broker log lines now carry a timestamp, including the migration
  output the broker emits on startup. This is what an operator watches
  during a deploy, where one migration can run for well over a minute
  and the thread-root backfill for several, and without a timestamp per
  line there is no way to tell which step is running or whether
  anything is progressing at all. `podman logs --timestamps` is not a
  substitute: it records when the runtime captured the line rather than
  when the event happened, and the skew is worst across exactly the
  long steps worth timing. Separately, `alembic.ini` declared a date
  format its format string never referenced, so direct `alembic` CLI
  runs also logged untimed; that is fixed too, though it is a different
  surface from the broker's (the broker builds its alembic config
  programmatically and never loads that file).
- The startup thread-root backfill no longer reports success when it
  failed. An incomplete run logged its error and then fell through to
  an unconditional "backfill complete" line, so it emitted both, and
  grepping for the ordinary success line returned a false positive on
  precisely the run that needed attention. The outcome is now decided
  by whether rows were actually left unrooted, rather than only by
  whether a pass budget was hit or an inbox raised: a run could finish
  with neither of those and still leave rows behind, and it reported
  itself complete.
- The backfill's completion line now reports how many rows remain
  unrooted. Its other counters are per-run, and because the backfill
  only touches rows it has not filled yet, a resumed run reports the
  remainder alone, which reads like a partial fill and is not one.
- Thread-root verification now announces that it started and states its
  result, including when that result is zero. It previously logged only
  on failure, so a clean sweep, a sweep still in progress, and a sweep
  killed by a restart were indistinguishable, and confirming the column
  was still correct meant running the check by hand against production.
  It stays silent when it dies partway through, where the absence of a
  completion line is the accurate signal
  ([#560](https://github.com/sgaduuw/mimir/issues/560)).

## [3.7.0] - 2026-07-31

### Added

- A subsystem index at `/<inbox>/subsystem/`, listing the subsystems
  with patch activity on that list in the last 7 days and linking each
  to its own dashboard. Those dashboards are the most distinctive pages
  mimir has, and until now they were reachable only from a chip on a
  message that happened to match, so finding one meant finding a patch
  first. The index is linked from the inbox dashboard, and it plus the
  active subsystem dashboards now appear in the per-inbox sitemap with
  a real `<lastmod>`.

  It lists the active set rather than every MAINTAINERS section on
  purpose. The dashboards are per-inbox, so advertising all ~3,300
  sections from all ~200 inboxes would mean roughly 660,000 URLs,
  almost every one a page for a subsystem no patch in that inbox has
  touched.
- Maintainer names and addresses now link to their profile pages, on
  both the subsystem dashboards and the subsystem line of a patch page.
  Those profiles were listed in `/sitemap-maintainers.xml` but linked
  from nowhere at all, so the sitemap was their only route in.
- Thread views now have inbound links. The reply count on the inbox
  dashboard and the daily views links to the whole-thread view, which
  is what every message in a multi-message thread already names as its
  canonical, what the sitemaps list, and what IndexNow announces. Until
  now a single conditional link on the message page was the only one
  pointing there, so the consolidated page was reachable mainly through
  the pages that disclaim themselves.
- Per-month sitemaps at `/<inbox>/<YYYY>/<MM>/sitemap.xml` put the
  historical archive into a sitemap for the first time. The per-inbox
  sitemap caps at the 5,000 most recent threads, so on the production
  corpus everything older was undiscoverable by sitemap-driven
  crawling. A month that exceeds 20,000 URLs pages into
  `sitemap-2.xml` and so on; the index enumerates every page. Two
  ceilings apply and the protocol's is not the tighter one: sitemaps.org
  caps a urlset at 50,000, but a page slice is passed whole to three
  queries as an expanding `IN` list and SQLite's bind-parameter limit is
  32,766. On this corpus one bucket (`git` 2016-06, 89,679 thread
  roots, measured against production 2026-07-31) exceeds the width and
  pages, into five pages. The flat
  `/<inbox>/sitemap.xml` stays as the recent-activity view, so no URL
  crawlers already hold stops resolving.
- Each message now records its thread's root per inbox
  (`article_lists.thread_root_id`), so the sitemap can list one entry
  per conversation with a truthful `<lastmod>` instead of re-deriving
  the root on every read. Threading is inbox-scoped, so the column is
  too: a cross-posted message legitimately has different roots in
  different inboxes. Ingest, `reindex` and `admin failures replay` all
  maintain it, including the case where a reply arrives before the
  parent it belongs to and has to be re-rooted once that parent lands.
- `mimir backfill-thread-roots [--verify]` fills the column for messages
  that predate it, and re-verifies a random sample against an
  independent recomputation. Operators do not normally need to run it:
  the broker fills the column itself at startup, before it opens its
  socket and therefore before the web tier is allowed to serve. A run
  that cannot complete withholds its sentinel so the next restart
  retries, and logs `backfill incomplete` for the post-deploy smoke to
  grep.

  The broker also verifies the column on every start, not only on the
  deploy that first fills it, and logs any disagreement at ERROR. Two
  checks run: a sampled recomputation against an independent oracle,
  which catches a thread rooted at the wrong article, and a complete
  structural check that every message and its in-inbox parent name the
  same root, which is what actually catches a thread materialised in two
  pieces. Neither subsumes the other, and the sample alone is 200 rows
  per inbox against 28.8M.
- The schema migration adding the column is safe to retry. Adding a
  foreign key forces SQLite into a table rebuild via a scratch table,
  and while the copy itself is transactional, the scratch table's
  creation is not: an interrupted attempt leaves it behind, and every
  later attempt then failed outright on `table
  _alembic_tmp_article_lists already exists`. Under `Restart=always`
  that is a crash-loop, not a failed command. Retrying now clears the
  debris, except in the one state where the scratch table is the only
  copy of the data, which it refuses to touch and explains instead.
  Measured against a snapshot of the production database (28.8M
  `article_lists` rows, 2026-07-30), the rebuild takes 79 s and runs
  before the broker accepts connections, so budget the deploy window
  accordingly. Treat that as a floor: the corpus only grows.
- `mimir reindex --from-scratch` now rebuilds the inbox's thread roots
  after the re-walk. Dropping one epoch's rows breaks the parent chain
  for replies living in other epochs, which previously left them
  pointing at a root no longer reachable: a permanent redirect from a
  reply's thread view to a thread that no longer contained it. The
  rebuild also runs when the re-walk fails, so an interrupted run
  cannot leave an inbox unrooted, and the command exits non-zero if it
  could not finish.
- Whole-thread view at `/<inbox>/<YYYY>/<MM>/<root-id>/t`: every message
  in one conversation rendered on a single page, with the reply tree's
  full text inline. Additive, the per-message reading model is
  unchanged. Rendering is capped at `THREAD_VIEW_RENDER_CAP` messages
  (default 50) and the remainder is linked rather than inlined. `/t`
  on a reply 301s to its thread's root, so a conversation has exactly
  one URL. Carries `DiscussionForumPosting` JSON-LD with every reply as
  a `comment`, the forum-thread shape a single message page cannot
  express.
- Patch pages carry a one-line plain-text summary of the patch's
  lifecycle under the status badges ("Revision v3 of 3 in this series;
  4 review trailers (2 from subsystem maintainers); landed in net-next
  as deadbeefcafe on 2026-06-01"). The badges already encoded this as
  pills, which read well for a human but are opaque to a search engine;
  the prose restatement is indexable text for the long-tail queries
  ("did $series land", "who reviewed $patch") no other LKML mirror
  answers.
- Message-page `DiscussionForumPosting` JSON-LD gains
  `interactionStatistic` (replies to that message), plus `about` and
  `keywords` carrying the matched subsystem names, so the structured
  data reflects the same mimir-derived signals the rendered page shows.
  Reply counts are per-message rather than per-thread, and all three
  fields are omitted when empty rather than emitted as zero / `[]`.

### Changed

- The whole-thread view fetches its message bodies in one pass,
  opening the mirror's git repo once per epoch instead of once per
  message. Measured on the production mirror at the default 50-message
  cap, the blob work drops by 31% to 79% depending on inbox. This is
  the page the sitemap points crawlers at, and it is served
  `no-cache`, so an arriving crawler always paid the full cost.
- A thread's `<lastmod>` in the sitemap is now the date of its newest
  message rather than the root's own date, so a thread that gains a
  reply announces that it changed. Previously the date never moved
  after the thread started, which meant the consolidated page had no
  freshness signal on the one channel Google reads: it does not
  consume IndexNow, so the sitemap is all it has.
- The broker's healthcheck `start_period` rises from 60 s to 1200 s.
  A deploy that runs a schema migration also runs the one-time
  thread-root backfill before accepting RPCs, and on the real corpus
  (28.8M `article_lists` rows, measured 2026-07-28) that alone
  extrapolates to about 4.6 minutes. Both other containers gate on
  this healthcheck and compose aborts the whole `up` when a
  `depends_on` dependency goes unhealthy, so an under-budgeted window
  fails the deploy outright. An intermediate 180 s value never
  shipped; it was derived, like the original 60 s, from a corpus
  figure that turned out to be the largest single inbox rather than
  the whole archive.

- Message pages in a multi-message thread now canonicalise to their
  thread view, and the per-inbox sitemap lists one thread URL per
  conversation instead of one URL per message. Most replies are a line
  or two, so a 60-message thread presented as 60 thin near-duplicate
  URLs competing with each other; consolidating gives search engines
  one substantial document per thread. Three cases deliberately keep
  their own canonical, because the thread view would not contain them
  or would be the poorer page: messages past the render cap,
  single-message threads (the message page already IS the whole
  conversation, and carries the patch surfaces), and thread views
  themselves, which stay self-canonical per inbox since threading is
  inbox-scoped and each inbox's copy of a conversation can have
  different membership.
- `robots.txt` now disallows `/api/` and `/*/search` in the default
  `*` stanza. `/api/` serves htmx load-more partials (one URL per
  offset, never a page) and `/*/search` is internal search results
  (one URL per query, a thin duplicate slice of content already
  indexed at its own URL); crawling either spends budget that should
  reach archive content. Existing deploys are updated by migration
  `e3aa78c72a8d`, which appends only the missing entries so an
  operator's curated disallow list is preserved.
- The `/<inbox>/since/<date>` catch-up view is now `noindex`. Every
  date inside the 90-day cap is a distinct URL over heavily
  overlapping thread sets, so indexing them put ~90 near-duplicate
  pages per inbox in competition with the thread pages they link to.
  `noindex` implies follow, so those outbound links remain a crawl
  path into real content.

### Fixed

- A schema migration that rebuilds a table no longer leaves the query
  planner blind. SQLite has no `ADD CONSTRAINT`, so adding a foreign key
  makes alembic copy the table and `DROP` the original, which deletes
  that table's `sqlite_stat1` rows. The compensating `ANALYZE` was gated
  on a once-ever sentinel that has existed on production since
  2026-05-22, so it could not run; it now also runs whenever the applied
  revision moves. Bad stats on this table previously turned a
  15-message thread read into 400 seconds. The post-backfill re-sample
  also no longer sits behind a success branch that one erroring inbox
  could skip.
- Recovering an interrupted schema migration by hand no longer costs an
  index. The migration named only the index it was adding and left the
  pre-existing `ix_article_lists_inbox_id` to alembic's batch mode,
  which rebuilds indexes by reflecting the table it replaces. A
  hand-renamed scratch table carries no indexes, so re-running against
  one dropped that index permanently while alembic exited 0 and stamped
  the revision, leaving a 28.8M-row table with no index on the column
  every query filters by. Both indexes are now created explicitly and
  idempotently, which also unsticks the opposite case: an operator who
  recreated them by hand before restarting used to hit `index ... already
  exists`. The documented recovery is correspondingly now a single
  `ALTER TABLE ... RENAME`, with no index or `alembic stamp` step.
- Subsystem links are no longer emitted for names the dashboard route
  refuses. MAINTAINERS section titles are free text and three on
  production contain a literal tab, so the inbox dashboard, front page,
  message page and thread view were each linking a guaranteed 404, from
  pages that are themselves sitemap entries. The addressability check
  had been added in the previous change but applied at only two of the
  six places that emit these links.
- The message page's ETag now covers the derived state it renders:
  subsystem attribution, lifecycle badge, review roll-up and the
  revisions fold. It previously covered only the article id, the
  release version and the thread's newest date, so a patch landing in
  mainline, a MAINTAINERS reparse (every 10 minutes), a new review
  trailer or a v2 posting left the page pinned at the CDN and in every
  crawler until an unrelated reply happened to land in its thread.
  Same class as the 3.6.1 sitemap incident.
- `update-mainline` no longer re-parses MAINTAINERS on every push to
  Linus's tree. It gated on the tree HEAD, so most ticks re-read an
  unchanged file and rewrote the whole ~15,000-row subsystems triple to
  identical values on the single-writer broker. It now gates on the
  MAINTAINERS blob itself, so the work happens when that file actually
  changes. No migration: the existing cursor column holds the blob id
  instead, and a stale head sha mismatches once and self-corrects. One
  consequence for operators: a subsystems table emptied out-of-band is
  no longer rebuilt by the next ordinary tick, since nothing about the
  file changed. `mimir update-mainline --force` rebuilds it, and now
  also moves the rule version so the rebuilt attribution reaches the
  CDN and crawlers rather than sitting behind an unchanged validator.
- A `backfill-article-files --reprocess`, or a re-ingest after a parser
  fix, changes which subsystems claim a patch. Both the message page
  and the thread view now version that: the subsystem line is derived
  from MAINTAINERS rules *and* the article's touched paths, and only
  the rules half moved the validator before.
- IndexNow now announces the thread view for a conversation with
  replies, rather than each new message's own URL. Since message pages
  in a multi-message thread canonicalise to their thread view, the old
  push told search engines about a page that disclaims itself, and the
  consolidated page that actually grew was never announced at all. A
  batch of replies to one thread now pushes one URL instead of one per
  reply.
- Cross-posted articles could resolve to a canonical inbox they are
  not actually archived in, because the batch resolver used
  `canonical_inbox_id` without checking the article is linked there,
  diverging from the shared rule every other caller uses.
  `canonical_inbox_id` is assigned from To:/Cc: list addresses at
  ingest and does not imply a copy exists in that inbox, so atom feed
  entry links could point at a URL that 404s. Now delegates to
  `fallback_canonical_name` like the rest.
- The "most active threads" structured data on `/<inbox>/` links each
  discussion to its thread view rather than to its root message, so
  the `ItemList` handed to search engines agrees with the canonical of
  the page it names.
- `mimir reindex` now fails immediately with an explanation instead of
  partway through. It needs an active broker writer, which only the
  broker's own serve loop establishes, so against a deployed instance
  it could not complete either form of the command
  ([#547](https://github.com/sgaduuw/mimir/issues/547)). Previously
  `--from-scratch` deleted an epoch's links before hitting that wall.

## [3.6.3] - 2026-07-22

### Fixed

- SEO markup: message, daily, month, year, since, series-diff, and
  attachment-preview pages now lead with an `<h1>` (the subject /
  page heading) instead of `<h2>`, so every page carries the single
  top-level heading crawlers expect. Message-page `<title>` drops the
  redundant inbox segment and truncates the subject shorter
  (`<subject> | <site>`), keeping titles under the ~65-char SERP
  budget. Both surfaced by Bing Webmaster Tools recommendations.

## [3.6.2] - 2026-07-14

### Changed

- Dependency refresh: `dulwich` 1.2.8 -> 1.2.10 (the git-backed blob
  read path) and `ruff` 0.15.20 -> 0.15.21 (dev tooling). No behaviour,
  schema, config, or route change.

## [3.6.1] - 2026-07-10

### Fixed

- Sitemaps no longer send a `Last-Modified` header or honour
  `If-Modified-Since`; every sitemap surface now returns an
  unconditional 200. The previous conditional GET used the max
  article date as its validator, which does not change when the
  sitemap's *structure* changes via a deploy, so after 3.6.0 shipped
  the new `/sitemap-maintainers.xml` entry, Cloudflare's edge (and any
  crawler issuing `If-Modified-Since`) kept getting 304 and served the
  pre-deploy sitemap index that omitted it. Per-URL `<lastmod>` inside
  the XML and `Cache-Control: max-age=300` are unchanged.
- `/sitemap-maintainers.xml` now carries `Cache-Control: max-age=300`
  like the other sitemap surfaces (it was missing from the per-endpoint
  table since 3.6.0). With the conditional GET gone, an explicit
  `Cache-Control` is what keeps it off CDN heuristic caching.

## [3.6.0] - 2026-07-10

### Added

- Global maintainer profile pages at `/maintainers/<address>`: a
  cross-inbox surface for each MAINTAINERS `M:` maintainer showing
  the subsystems they maintain plus links to every inbox with
  indexed review-trailer activity from them. The address is
  lowercased to a single canonical URL; a non-maintainer address
  returns 404.
- `/sitemap-maintainers.xml`, a urlset listing every maintainer
  profile page, and a matching entry in the `/sitemap.xml` index
  (alongside `/meta-sitemap.xml` and the per-inbox sitemaps). Warmed
  in the fast tier by `warm-cache`.

### Changed

- Message-page thread tree now always renders as a box stacked above
  the message body, at every thread length and viewport width.
  Previously, threads of 20+ messages were promoted to a sticky
  right-rail layout on wide viewports while shorter threads stacked,
  which made the page jump around depending on thread length and
  window size. The three-state fold (`closed` / `partial` /
  `expanded`) is unchanged.

## [3.5.1] - 2026-06-21

Internal cleanup release from a repo-wide dead-code audit. No
user-facing behaviour, schema, config, or CLI/route changes; the
deployed image just carries less dead code.

### Removed

- Dead internal code with no remaining caller: the ingest
  `_flush_observations` / `_maybe_promote_list_address` ORM helpers
  (the live paths are the `_submit_*` WriteOps), the broker
  `WARM_REFRESH_WITHIN_SEC` constant, the uncalled CLI
  `_warm_subsystem_dashboards` helper, `maintainers.iter_subsystem_paths`,
  `cache_warm.stored_ttl_for`, the unused `SubsystemHit.lists` field,
  and the `mainline._BATCH` constant. Also dropped the unused
  `_json_ld_text_snippet` re-export from the `seo` package surface.

## [3.5.0] - 2026-06-14

### Changed

- Broker single-writer cleanup complete (two-pool Phase 6b): removed
  the `write_transaction()` helper, the BEGIN-IMMEDIATE event listener,
  and the slow-write logging now that every steady-state write funnels
  through the single WriterThread (VACUUM and the pre-serve startup
  bootstrap remain the two documented exceptions). De-duplicated the
  cache-write SQL behind shared statement-builders; the `_direct_*`
  cache helpers are retained as test-only scaffolding. The cache worker
  thread is kept deliberately for dispatch-level concurrency.

### Removed

- Removed the unused `SQLITE_BUSY_TIMEOUT_MS_WRITES` and
  `WRITE_TRANSACTION_SLOW_LOG_MS` env knobs (they tuned the now-removed
  `write_transaction` mechanism). `SQLITE_BUSY_TIMEOUT_MS` is unchanged;
  `Settings` uses `extra="ignore"`, so any leftover values in a deploy
  env are harmless.

## [3.4.0] - 2026-06-14

### Changed

- Broker single-writer cleanup (two-pool Phase 6a): the last
  steady-state shared-engine writers now funnel through the single
  WriterThread. `cache.delete` / `cache.delete_for_inbox`,
  `run_analyze`, `load_maintainers`, the `update_mainline`
  `last_walked_at` cadence write, and the steady-state
  `bootstrap_inboxes` RPC dispatch via the writer when a broker context
  is active, with a shared-engine fallback for the pre-serve startup
  bootstrap and non-broker callers. VACUUM and the pre-serve startup
  phase remain documented exceptions. No config or interface change.

## [3.3.1] - 2026-06-13

### Fixed

- Related-discussions instrumentation (`related-discussions: ...`
  lines, the #71 escalation-decision inputs) now actually reaches the
  container log. It was emitted via the `mimir.related` module logger,
  which has no INFO handler in the gunicorn web tier, so every line was
  silently dropped in production (the panel rendered, but nothing was
  logged). Now emitted through a dedicated `mimir.related.metric`
  logger configured like the `mimir.request` access logger. No
  behaviour change to the panel itself.

## [3.3.0] - 2026-06-13

### Changed

- Related-discussions panel now excludes automated/bot senders
  (syzbot, the kernel test robot, tip-bot by default; configurable
  via `RELATED_DISCUSSIONS_BOT_SENDERS`). Bot-authored threads no
  longer appear as related candidates and never count as a shared
  participant, and the panel is suppressed entirely on bot-authored
  roots. Production sampling showed the non-patch population is
  dominated by these reports, where matches were low-value. The
  instrumentation line gains a `bot_filtered=N` field. (#71)

## [3.2.0] - 2026-06-12

### Added

- "Related discussions" panel on non-patch thread pages: up to 5
  prior threads from the same inbox ranked by subject-token overlap,
  shared participants, and recency. Zero new dependencies; candidates
  bounded by `RELATED_DISCUSSIONS_WINDOW_DAYS` (default 365). Cold
  computes log an instrumentation line (`related-discussions: ...`)
  recording empty-rate and weak-match-rate inputs for #71's
  escalation decision.

## [3.1.3] - 2026-06-12

### Fixed

- **`mimir.inboxes` thread-safety under free-threaded Python.** Two
  fixes from the 2026-06-12 threading audit:
  - **`_INBOX_NAMES` nav cache now uses a `threading.Lock`** for
    slice-assignment and reads. The doc comment claiming "atomic via
    list slice-assignment" was GIL-era and incorrect under
    `PYTHON_GIL=0`: the underlying resize + copy loop runs without
    the GIL and a reader could observe partial state. Lock held
    microseconds per call; no contention concern. Closes #469.
  - **`update_inbox` and `delete_inbox` closures return tuples**
    instead of side-channelling through captured dicts (`_rename_info`,
    `_mirror_path`). The previous shape relied on undocumented
    `Future.set_result` / `.result()` memory-ordering. The new shape
    propagates rename-old-name and mirror-path via the WriteFuture's
    return value, which has a well-defined boundary via the future's
    internal Condition. Closes #479.

- **`mimir.ingest.epoch._walk_epoch` now context-manages its dulwich
  Repo.** Same shape as the v3.1.2 `mainline.py` fix: the generator
  now wraps its body in `with Repo(...) as repo:` so the Repo's
  pack-file mmaps release when the generator exhausts or when the
  consumer abandons it (Python's `generator.close()` raises
  `GeneratorExit` into the suspended frame, triggering `__exit__`).
  Previously the Repo survived until GC, holding mmaps in VmData
  across concurrent multi-inbox ingests. Closes #470.

- **`mimir.broker.writes.WriterThread` thread-safety + connect-failure
  cleanup.** Two fixes from the 2026-06-12 threading audit:
  - **`submit()` and `stop()` are now atomic with respect to each
    other** via `_stop_lock`: `submit()` holds the lock for the
    check-and-put, `stop()` holds it for set-and-put-sentinel. The
    previous shape could enqueue an op AFTER the shutdown sentinel,
    leaving the future unresolved and the caller hung on `.result()`.
    `_stopped` is now a `threading.Event` rather than a bool.
    Closes #473.
  - **`_run()` uses `with engine.connect() as conn:`** so a
    `connect()` raise (wrong `database_url`, missing `/data/db`
    mount, permission error) propagates cleanly instead of dying on
    `UnboundLocalError` inside the bare-assignment `finally`. The
    old shape killed the writer thread silently; every subsequent
    `submit()` blocked forever on the full queue while the broker
    still advertised itself as healthy. Closes #481.

- **`mimir.cache` `_TYPES` / `_TAGS` import-time invariant is now
  documented.** The two module-level dicts are mutated only at
  import time via `cache.register()` calls at module top level, so
  no runtime synchronisation is needed despite multi-threaded reads
  after startup. Spelled out in comments + the `register()`
  docstring so a future maintainer who adds a runtime
  `cache.register()` call inside a handler can spot the regression
  before it ships. Doc-only; no behaviour change. Closes #471.

- **`mimir.broker.handlers.warm._SITEMAP_GAP_LOGGED` is now a
  `threading.Event`** guarded by a `threading.Lock` with a
  double-checked-locking pattern. The previous bare-`bool` flag
  was a data race under free-threading: two warm workers landing
  the misconfig WARNING at the same moment could each see the
  flag as False and both log, or worse, observe a torn write on
  the lock-free write. Fast path stays lock-free via the Event's
  memory-barrier semantics. Closes #474.

- **Broker shutdown reliability: three audit fixes bundled in
  `mimir/broker/server.py`.**
  - **`_worker_loop` wraps the per-item body in an outer
    `try/except`** so an unhandled exception from `dispatch()` or
    `sendall()` no longer silently kills the worker thread.
    Previously the affected queue (cache / long / warm) stopped
    draining and clients timed out with no alert; the only signal
    was a traceback in the broker log. The inner `try/finally`
    still fires `q.task_done()`. Closes #478.
  - **The tracemalloc snapshotter takes a `stop_event`** and uses
    `stop_event.wait(interval)` instead of `time.sleep(interval)`,
    so `serve()` can join the snapshotter cleanly on shutdown
    rather than abandoning it mid-`pickle.dump` and leaving
    orphaned `.pkl.tmp` files in `/data/diagnostics/`. Closes #477.
  - **`serve()`'s finally now joins each worker thread list
    (cache, long, warm) and the tracemalloc snapshotter** with
    bounded 5 s timeouts, giving in-flight replies a chance to land
    before process exit. Daemon-thread reclamation still backs the
    join timeouts. Closes #476.

- **`mimir.ingest.replay._replay_loop` opens dulwich `Repo` per
  row instead of accumulating `dict[str, Repo]` for the function
  lifetime.** Two concurrent `Repo` instances over the same `.git`
  path race on dulwich's shared pack-index C-state under
  free-threading; replay vs warm-handler, or two concurrent
  `admin failures replay` RPCs, can co-occupy the same epoch
  directory. Per-row `with Repo(...) as repo:` scopes the Repo to
  the blob fetch and closes it immediately. Replay is a low-volume
  admin path; the per-row open is microseconds. Closes #480.

- **`mimir.broker.pools.ReadSessionPool.close()` drains in-flight
  sessions before disposing the engine.** Previously `close()`
  released `_closed_lock` and went straight into
  `engine.dispose()`; any warm handler still inside
  `with pool.session() as session:` had its connection invalidated
  mid-query and raised `OperationalError` on the next statement.
  An in-flight counter under `_closed_lock` + a
  `threading.Condition` lets `close()` wait up to `drain_timeout`
  (default 30 s) for live sessions to drain; on timeout it logs a
  WARNING and disposes anyway so a stuck handler can never block
  broker shutdown. Closes #472.

- **`_purge_loop` submits its expired-row DELETE via the
  WriterThread** instead of opening its own `SessionLocal()` with
  DEFERRED `BEGIN` semantics. Every write inside the broker now
  funnels through the single-writer invariant; the snapshot-race
  class of bug is closed for this path. The 30 s `.result()`
  timeout matches the existing handler-side patterns; on timeout
  the periodic-task try/except still logs and continues. Closes
  #475.

- **`serve()` registers a SIGTERM/SIGINT handler that fires
  `server.shutdown()` exactly once.** Previously two signals in
  quick succession would spawn two anonymous shutdown threads; the
  second would hang on `socketserver.BaseServer.shutdown()`'s
  internal one-shot Event, dangling the thread (though daemon
  status still let the process exit). The handler is now built via
  `_make_signal_handler(server)` which returns `(handler, state)`;
  state carries the spawned shutdown thread so `serve()`'s finally
  can join it. Closes #484.

- **`BrokerClient._ensure_alive` joins the old demux thread before
  spawning its replacement.** `threading.Thread.is_alive()` can
  flip to False before the thread's `finally` clause has run to
  completion; without the explicit join, a tiny window opens where
  two demux threads briefly hold the same `_rfile` and garble
  reply parsing under free-threaded Python. 100 ms timeout is
  generous (the finally only does `_fail_all_pending` +
  `_close_socket`, microseconds). Closes #485.

- **`mimir.cache._HANDLER_TLS` thread-local landmine is now
  documented.** A future handler that spawns helper threads (e.g.
  a `ThreadPoolExecutor` inside a warm target) would see those
  threads inherit no `_HANDLER_TLS.active = True` flag, falling
  through to a self-RPC that deadlocks through the broker's queue.
  Today no handler spawns helper threads; the comment block at the
  TLS declaration spells out the trap and the two acceptable fixes
  if a future handler ever needs to. Doc-only. Closes #486.

- **`except OSError, ConnectionError:` in `mimir/broker/server.py`
  is correctly using PEP 758's canonical tuple-of-exceptions form
  for Python 3.14, not a Python-2 holdover.** Audit #482 mis-read
  the syntax against a pre-3.14 mental model; `ast.parse` confirms
  the AST is `ExceptHandler(type=Tuple(elts=[OSError,
  ConnectionError]))` (a true tuple catch), and `ruff format` on
  3.14 rewrites parenthesised forms to this shape. Inline comments
  at both sites pin the audit number so the question doesn't get
  re-asked. Closes #482.

- **`mimir.broker._context._lock` overhead is now documented as
  measured, not speculated.** Audit #483 proposed replacing the
  per-call lock with a single immutable tuple read. Microbenchmark
  (`_claude/bench-483-context-lock.py`) measured both shapes on
  GIL-on and GIL-off (3.14t) interpreters at N in {1, 2, 4, 8, 16}
  threads. Under free-threading the proposed lockless shape is
  **1.6 to 2.3 x slower** under contention because two
  module-attribute loads + tuple subscripts per call trip atomic
  refcount increments harder than the lock's own backoff. At the
  default N=8 warm workers the baseline costs ~131 ns / lookup ×
  2 lookups / dispatch = 0.003 % of dispatch wall-time. Comment
  block on `_lock` captures the numbers; lock stays. Closes #483.

## [3.1.2] - 2026-06-12

### Fixed

- **`mimir.mainline` Repo lifecycle: three bare-assignment Repo
  opens now use `with Repo(...) as repo:`.** `walk_commits` wraps
  its body in `with`; `load_maintainers` wraps just the MAINTAINERS
  read (releasing the Repo before the SQL writes); the
  `update_mainline` linus-head probe is extracted into a private
  `_read_linus_head` helper that owns the `with` and the
  `try/except`. dulwich's `__exit__` now fires deterministically at
  function exit instead of relying on GC to invoke `__del__`.
  Addresses the walker-state retention signal from the v3.1.0
  tracemalloc investigation (`dulwich/walk.py:208/225/240` showed
  2 persistent walker states across all observation windows).
  See issue #461.

## [3.1.1] - 2026-06-11

### Fixed

- **Broker no longer accumulates dead reader threads in
  `_BrokerServer._reader_threads`.** Each reader thread now self-
  removes from the list in `_reader_loop`'s `finally:` block, so
  the list size tracks live connections instead of growing
  monotonically with connection churn over the broker's lifetime.
  Modest memory impact (~200-500 B per leaked Thread shell), but
  the list growing without bound was an obvious latent footgun.
  Diagnosed via the 3.1.0 tracemalloc instrumentation on prod
  2026-06-11; see issue #460.

## [3.1.0] - 2026-06-11

### Added

- **`mimir tracemalloc-diff` CLI + broker tracemalloc snapshotter.**
  New env-gated diagnostic for the broker:
  `TRACEMALLOC_INTERVAL_SECONDS` (default unset = off) enables a
  daemon thread that writes `tracemalloc` snapshots to
  `/data/diagnostics/tracemalloc-<ISO>.pkl` every N seconds, and
  logs a top-25-by-current-bytes summary to stderr. Pair with
  `mimir tracemalloc-diff <a.pkl> <b.pkl> [--top N]
  [--filter-prefix /app/mimir]` to rank growers offline. Zero
  cost when disabled. Intended to identify the Python-side
  retention that mimalloc didn't move (per
  `_claude/specs/2026-06-11-broker-tracemalloc-diagnostic-design.md`).

### Changed

- **CI image-tag emission aligned with sibling projects.** The
  `docker-publish` workflow now emits a literal `v$X.Y.Z` tag in
  addition to the unprefixed `$X.Y.Z` and `latest` tags on tag
  pushes, matching the johnny / johnny-callback shape. Operators
  pinning to either form continue to resolve; no compose change
  needed.

## [3.0.2] - 2026-06-09

### Changed

- **Build tooling: Poetry replaced with uv across pyproject,
  lockfile, Dockerfile, CI, and docs.** `pyproject.toml` uses
  PEP 735 `[dependency-groups]` for dev deps and the `hatchling`
  build backend; `poetry.lock` is gone and `uv.lock` is the new
  source of truth. The `builder` stage in the Dockerfile copies
  `uv` from `ghcr.io/astral-sh/uv:latest` and pins the project
  venv via `UV_PROJECT_ENVIRONMENT=/app/.venv`; the PBS 3.14t
  base stage and the runtime stage are structurally unchanged.
  The three CI jobs (`lint`, `test`, `test-ft`) install
  dependencies via `astral-sh/setup-uv@v7` with the lockfile-
  keyed cache; the free-threaded job additionally pins
  `python-version: '3.14t'` on setup-uv so uv honours the
  freethreaded interpreter that setup-python provisions rather
  than downloading its own (GIL-enabled) default. README,
  deploy/README, and the dev scripts swap every `poetry run X`
  invocation to `uv run X`, including the operator cron
  snippets. No runtime behaviour change; image contents and
  CLI surface are identical.
- **CI test-ft job: GIL assertion moved before `uv sync`.**
  `uv run --no-project --no-sync python -c "..."` runs the
  free-threaded interpreter check immediately after setup-uv,
  so a misconfigured Python (the class of regression fixed by
  the `python-version: '3.14t'` pin) fails the job in seconds
  rather than after wheel install. Cosmetic CI hygiene; no
  effect on what the job actually verifies.

### Added

- **`.github/dependabot.yml`**, matching the johnny + johnny-
  callback sibling shape now that uv is in place. Three
  ecosystems on a weekly Monday cadence: `github-actions`
  (grouped), `uv` (grouped minor+patch vs major; reads
  `pyproject.toml` + `uv.lock` together), and `docker` (tracks
  the `debian:trixie-slim` FROM line). The Astral
  python-build-standalone tarball is `ARG`-pinned and stays
  out of scope for the docker scanner; PBS bumps remain
  manual until a custom updater becomes worth wiring up.

## [3.0.1] - 2026-06-08

### Changed

- **`compose.yaml`: `PYTHON_GIL=0` on mimir-tasks.** Suppresses
  the RuntimeWarning that fired on every Flask CLI subprocess
  spawned by `scheduler.sh` (~one per tick) when SQLAlchemy's
  cyextension import re-enabled the GIL under Python 3.14t.
  Cosmetic log-hygiene only; tasks is single-thread (RPC-shell),
  so free-threading itself buys nothing here. Broker already had
  the same setting since 2.14.1 where it actually pays off.
- **broker: replace glibc malloc with mimalloc.** Installs
  `libmimalloc3` in the runtime image and `LD_PRELOAD`s it on
  the `mimir-broker` service via compose, with
  `MIMALLOC_PURGE_DELAY=200` to release freed segments back to
  the kernel promptly after a warm cycle. glibc's default
  `arena_max = 8 * nproc` (128 arenas on a 16-core host)
  fragments under free-threaded Python's many-threads contention
  and only opportunistically returns memory to the kernel.
  mimalloc's segment-based design uses `madvise(MADV_DONTNEED)`
  proactively. Free-threaded CPython 3.14 already uses a
  vendored mimalloc internally for Python object allocation;
  this puts C-extension allocations (dulwich, OpenSSL, libuv,
  etc.) onto the same allocator. Broker only; app and tasks stay
  on glibc malloc. Issue #447; spec at
  `_claude/specs/2026-06-08-broker-mimalloc-allocator-design.md`.

## [3.0.0] - 2026-06-03

### Breaking changes

- **Wire-protocol bump**: every broker Request and Reply now
  carries a required `rpc_id: int` field. The BrokerClient
  pipelines RPCs over one socket: multiple caller threads can
  have requests in flight concurrently, and a daemon demux
  thread resolves replies by `rpc_id`. Mixed-version broker /
  web / tasks containers fail with `pydantic.ValidationError`
  on the first message. Atomic compose deploy required; the
  standard `podman compose up -d` flow handles this correctly
  via `depends_on`.

  The previous CLI-side `_rpc_lock` (a single per-process lock
  held across every send-plus-receive round-trip) and the
  retry-once-across-reconnect logic are removed. Callers that
  need retry handle it at their layer: `mimir.cache.cache_set`
  logs at warning and swallows `BrokerUnavailable`; long-op CLI
  wrappers raise `ClickException`.

### Changed

- `mimir warm-cache --tier slow` wall time drops from O(263 s) to
  a fraction of that on production-scale corpora; the 8 broker
  warm workers can now actually run concurrently when the slow
  tier fans out per-(inbox, subsystem) RPCs.

### Internal

- Broker per-connection `_send_lock` serialises concurrent
  worker replies on the same client connection at the byte
  level (microsecond hold).
- New `_BrokerRequest` base class in `mimir.broker.protocol`
  carries `rpc_id`; every concrete Request inherits from it.
- New daemon demux thread inside `BrokerClient`; per-RPC
  timeout lives on the caller's `Future` (no socket-level
  read timeout).

## [2.19.0], 2026-06-01

### Changed

- **Slow tier fans out per-(inbox, subsystem) warm RPCs.**
  `mimir warm-cache --tier slow` no longer serializes the
  20-subsystem dashboard sweep inside a single warm_inbox
  worker thread. The CLI pre-computes top-N subsystems per
  inbox and dispatches one `warm_subsystem` RPC per (inbox,
  subsystem) pair via the broker's warm queue. With 8 warm
  workers, hotspot inboxes (linux-arm-kernel,
  linux-devicetree, linux-doc) drop from ~100 s slow-tier wall
  time to ~14 s. Same total compute; just moved from per-thread
  serialization to per-RPC parallelism. New protocol op:
  `warm_subsystem` (`WarmSubsystemRequest`).

### Fixed

- **Scheduler dual-timer: slow tier no longer blocks fast tier
  ticks, and no longer fires on cold boot.** Two related
  scheduler.sh changes:
  - The in-loop slow-tier dispatch (`mimir warm-cache --tier
    slow`) is now backgrounded with `&`, so the scheduler loop
    continues firing fast-tier ticks while the slow tier runs.
    A `kill -0 "$slow_pid"` check guards against overlapping
    cycles when the corpus grows past `WARM_CACHE_SLOW_EVERY`.
    Production observation 2026-06-01: with the slow tier
    taking 30 to 50 min per cycle, fast-tier ticks were stalled
    for the whole window, so sitemap rows could expire (TTL
    4200 s) without being refreshed.
  - `/data/.last_warm_slow` is stamped at boot if missing, so
    the slow tier waits a full `WARM_CACHE_SLOW_EVERY` before
    its first fire after a fresh deploy. Spec §Risk #3
    explicitly said slow tier shouldn't fire on cold boot
    (subsystem dashboards being cold for the first hour is
    acceptable), but missing-sentinel-reads-as-0 made the
    first tick fire slow immediately.

### Added

- **Config-drift guards: broker startup WARNING, warm handler
  WARNING, and `mimir doctor` CLI.** Three layered safety nets
  for env-var misconfig:
  - Broker logs a WARNING at startup when `SITE_BASE_URL` is
    unset, naming the affected feature (sitemap warming).
  - Warm handlers log a once-per-process WARNING when sitemap
    labels arrive in `req.targets` but the broker's own
    `SITE_BASE_URL` is unset, identifying the dropped labels.
  - New `mimir doctor` subcommand prints a structured config-
    health report (or `--json`) with per-check ok/warning/
    error status. Operators run it pre-deploy or when
    investigating drift. Exit code 0 (all ok) / 2 (warnings
    only) / 1 (any error).

  Driven by the 2026-06-01 production incident where
  `SITE_BASE_URL` set on `mimir-tasks` and `mimir-app` but
  missing on `mimir-broker` silently neutered the warm-cache
  sitemap targets in the broker handler. 2.18.0's
  conditional-GET semantics still worked for the boot warm
  but the cached sitemap rows were never refreshed past the
  boot-time warm's TTL, opening a cold-compute cliff
  ~70 min after deploy.

## [2.18.0], 2026-06-01

### Added

- **`BROKER_CACHE_WORKERS` and `BROKER_LONG_WORKERS` env knobs.**
  The broker's cache and long queues each had a hardcoded
  single-worker drain; both are now operator-tunable, mirroring
  the existing `BROKER_WARM_WORKERS` shape. Defaults stay at 1
  (preserves FIFO commit order per submitting client on the
  cache queue; matches the WriterThread funnel on the long
  queue), so steady-state behaviour is unchanged. Bumping
  `BROKER_CACHE_WORKERS` parallelises the cache dispatch step
  for workloads where the single worker is the funnel rather
  than the WriterThread; safe for mimir's cache.set (idempotent
  on key). Bumping `BROKER_LONG_WORKERS` lets independent long
  ops overlap their pre-write compute phases (batch building,
  read fan-outs); the actual SQLite writes still funnel through
  the WriterThread. Tests:
  `test_start_workers_honors_per_queue_settings`,
  `test_start_workers_single_worker_keeps_bare_label`.

### Changed

- **Warm-cache split into fast and slow tiers with priority-queue
  routing.** `mimir warm-cache` gains a `--tier {fast,slow,all}`
  flag; the scheduler invokes fast on the per-minute cadence
  (covering sitemaps + archive_stats + latest_pull_requests +
  latest_stable_releases + recent_articles) and slow on a
  per-hour cadence (covering subsystem dashboards + per-tracker
  queries + the rest). The broker's `warm_queue` migrates from
  `queue.Queue` to `queue.PriorityQueue`: fast-tier RPCs
  (priority=0) dequeue before slow-tier RPCs (priority=1) already
  queued, but in-flight slow ops are not preempted. New
  scheduler env vars: `WARM_CACHE_SLOW_EVERY` (default 3600 s).
  `WARM_CACHE_EVERY` keeps its meaning (drives the fast tier)
  and remains an alias for the new `WARM_CACHE_FAST_EVERY`.
  Pydantic settings: `warm_cache_fast_every` (default 60),
  `warm_cache_slow_every` (default 3600),
  `warm_cache_fast_refresh_window_sec` (default 600),
  `warm_cache_slow_refresh_window_sec` (default 7200).

- **Warm-cache cache rows store extended TTL with probabilistic
  refresh window.** Warm-managed rows now store `TTL = nominal +
  window_sec` (e.g. a sitemap row stores 4200 s rather than the
  nominal 3600 s). `mimir.cache.get_or_compute` learns a
  probabilistic refresh decision via the new
  `mimir.cache_warm.should_refresh` helper: for `remaining > 2 ×
  window` the row is served from cache (skip); for
  `window < remaining ≤ 2 × window` the warm-tick refreshes with
  probability ramping 0 → 1 across the band (spreads load so 204
  sibling keys don't all warm on the same tick); for
  `remaining ≤ window` the warm-tick refreshes deterministically
  every time (the insurance zone, so the cache row is always
  overwritten before it expires). Average cached `Last-Modified`
  staleness on sitemaps goes up by roughly 5 minutes; cold-miss
  windows on the read path effectively disappear. Spec:
  `_claude/specs/2026-06-01-warm-cache-fast-slow-tier-split-design.md`.

## [2.17.0], 2026-06-01

### Fixed

- **Sitemap routes now carry `Last-Modified` and honour
  `If-Modified-Since`.** `/sitemap.xml`, `/meta-sitemap.xml`, and
  `/<inbox>/sitemap.xml` each set a `Last-Modified` header derived
  from the sitemap's most-recent content date (per-inbox latest for
  the per-inbox sitemap; global latest for the index + meta), and
  return `304 Not Modified` on a conditional GET whose
  `If-Modified-Since` covers that date. Without these headers,
  Google had no cheap way to know the sitemap had changed and
  deprioritised re-fetching, so a fresh ingest could sit
  un-reindexed for hours. The cached payload now carries
  `(body, last_modified)` together via a new `SitemapPayload`
  dataclass so the body and the header date stay in sync across
  cache reads. Test coverage:
  `test_sitemap_xml_carries_last_modified_header`,
  `test_meta_sitemap_xml_carries_last_modified_header`,
  `test_inbox_sitemap_xml_carries_last_modified_header`,
  `test_sitemap_xml_returns_304_when_if_modified_since_matches`,
  `test_inbox_sitemap_xml_returns_304_when_if_modified_since_matches`,
  `test_sitemap_xml_returns_200_when_if_modified_since_is_older`.

- **WriterThread engine now inherits the shared `_sqlite_pragmas`
  registration.** `mimir/broker/writes.py::WriterThread._run`
  creates its own engine via `create_engine(self._database_url)`;
  until this fix, that engine had no `connect`-event listener
  attached, so every PRAGMA the shared engine sets up
  (`foreign_keys=ON`, `synchronous=NORMAL`,
  `analysis_limit=4000`, `busy_timeout`) was missing on writer
  connections. Surfaced during Phase 5 when `delete_inbox`'s
  `DELETE FROM inboxes` quietly stopped cascading to
  `article_lists` and `ingest_state` (FK CASCADE relies on
  `PRAGMA foreign_keys=ON`); a per-closure workaround in
  `delete_inbox` was the temporary fix. This change attaches
  `mimir.extensions._sqlite_pragmas` as a `connect` listener on
  the writer engine and removes the per-closure workaround.
  Latent perf wins on commit fsync (synchronous=NORMAL vs FULL)
  and ANALYZE lock-hold (`analysis_limit=4000` vs unbounded)
  also apply now. Test: `test_writer_thread_engine_has_sqlite_pragmas_set`.

### Changed

- **Broker two-pool restructure, Phase 5 (admin ops migration).**
  The 12 broker admin RPC handlers (3 inbox CRUD, 4 tracker
  mutators, 4 robots CRUD, 1 failures replay) no longer write
  inline via the service layer's `SessionLocal()` (and
  `write_transaction()` for the four robots functions). Each
  service-layer function in `mimir/inboxes.py`, `mimir/robots.py`,
  and `mimir/ingest/replay.py::replay_failures` now dispatches
  via the active `WriterThread` when a broker context is set;
  falls back to the legacy `SessionLocal()` path for non-broker
  callers (tests, `bootstrap_inboxes`, dev scripts). The
  `_INBOX_NAMES` nav-cache refresh moves outside the writer
  closure (via the existing `refresh_inbox_names()` helper after
  `future.result()`) because the closure receives a Connection
  while `_publish_names` needs a Session. The two-call-chain
  functions (`add_tracked_author`, `remove_tracked_author`) fold
  into a single closure on the writer path. After Phase 5 only
  the broker's periodic purge timer thread still writes outside
  the WriterThread (Phase 6 cleanup). Same RPC contract, same
  `Reply.result` shapes, no env-var or CLI surface change.

## [2.16.0], 2026-05-31

### Changed

- **Revisions fold links non-current version labels.** On a patch
  message page with multiple revisions, each prior revision's
  version label (`v2`, `v3`, ...) in the Revisions fold is now a
  link to that revision's article page. The current revision's
  label stays plain text (no self-link). The data carrier
  (`StateSeriesEntry`) already exposed the per-revision URL via
  its `url` field; this release wires the template to use it.
  The `[diff vs current]` chip beside each prior revision is
  unchanged. The fix also includes a small CSS override so the
  linked variant of `.rev-label` keeps the primary-text weight
  and size, rather than inheriting the dimmed/shrunk treatment
  the generic `.revisions-timeline a` rule applies to the diff
  chip.

## [2.15.1], 2026-05-31

### Fixed

- **Broker cache handlers swallow `TimeoutError` gracefully.** The
  four Phase 4 broker cache handlers
  (`handle_cache_set`, `handle_cache_delete`,
  `handle_cache_delete_for_inbox`, `handle_cache_purge_expired`)
  now catch `TimeoutError` from `.result(timeout=5)` and return
  `Reply(ok=False, error="writer busy")` with a single WARNING
  log line, instead of letting it bubble up to `dispatch`'s outer
  exception handler (which logged each failure as an ERROR with
  full traceback). Same client-visible outcome as before: the web
  tier treats `ok=False` as a transient cache miss and the cached
  value ages out via TTL.
  
  Surfaced on the production 2.15.0 deploy when the first
  successful VACUUM cycle since 2026-05-23 (enabled by 2.14.1's
  `SQLITE_TMPDIR` fix) held the writer lock for 127 seconds and
  produced ~30 `ERROR broker: handler crashed on cache_set`
  traceback lines as cache RPCs from the web tier timed out. The
  failure mode (cache writes degraded during VACUUM) is the
  documented "VACUUM holds the writer lock; accept that" posture
  from CONTEXT.md; the fix is purely log-noise reduction. Pre-Phase-4
  the same window raised `OperationalError("database is locked")`
  which dispatch already handled gracefully as a WARNING.

## [2.15.0], 2026-05-31

### Changed

- **Broker two-pool restructure, Phase 4 (cache handlers
  migration).** The four broker cache RPC handlers
  (`handle_cache_set`, `handle_cache_delete`,
  `handle_cache_delete_for_inbox`, `handle_cache_purge_expired`)
  no longer run `cache._direct_*(...)` inline on the cache worker
  thread wrapped in `write_transaction("broker:cache_*")`. Each
  becomes a thin shim that dispatches a single-statement WriteOp
  through the active WriterThread via
  `cache.<op>_via_writer(writer, ...).result()`. Four new helpers
  in `mimir/cache.py` (`_set_via_writer_for_nskey`,
  `delete_via_writer`, `delete_for_inbox_via_writer`,
  `purge_expired_via_writer`) parallel the `_direct_*` family's
  pre-prepared-inputs signatures. The cache worker thread keeps
  running but the actual SQLite write lands on the WriterThread;
  after Phase 4 every SQLite write inside the broker funnels
  through one WriterThread. Reply shapes preserved exactly: no
  RPC contract change. Supporting change in
  `mimir/broker/writes.py`: `_run_one` now propagates the
  closure's return value into the WriteFuture so handlers can
  return rowcount via `.result()` (backward-compatible; existing
  closures returning `None` continue to behave identically). No
  env-var or CLI surface change.

## [2.14.1], 2026-05-31

### Fixed

- **`compose.yaml`: `SQLITE_TMPDIR=/data/db` on the broker.** SQLite
  VACUUM writes a full temp copy of the live DB during the operation.
  Default temp location is `/tmp`, which inside the broker container
  lives on the overlayfs storage pool (bounded by remaining headroom).
  On the production deploy where mimir.db is ~14 GB and the storage
  pool had ~11 GB free, VACUUM failed with `SQLITE_FULL` (`sqlite3.
  OperationalError: database or disk is full`) and the scheduled
  weekly VACUUM hadn't completed since 2026-05-23. Routing temp to
  `/data/db` (the 92 TB pool where the live DB also lives) eliminates
  the constraint. Broker-only since the broker is the sole VACUUM
  caller.
- **`compose.yaml`: `PYTHON_GIL=0` on the broker.** CPython 3.14t
  auto-re-enables the GIL when any C extension that hasn't declared
  `Py_GIL_DISABLED` is imported. SQLAlchemy's
  `cyextension.collections` is one such module, so the broker (which
  imports SQLAlchemy at startup) was running with the GIL ON despite
  being on the free-threading build, defeating the multi-core
  parallelism story Phases 2/3 depend on. `PYTHON_GIL=0` suppresses
  the re-enable; the import-time RuntimeWarning still fires but the
  runtime stays GIL-free. Broker-only: it is the multi-thread process
  (cache + long + 4 warm workers) where free-threading pays off.

## [2.14.0], 2026-05-30

### Changed

- **Broker two-pool restructure, Phase 3b (`ingest_inbox` long-op
  migration).** `ingest_inbox()` + `ingest_epoch()` no longer hold
  `write_transaction("ingest_inbox:<name>")` for one continuous
  epoch-long window. Per-batch work splits: read/compute phase runs
  on a `query_only` session from the active `ReadSessionPool` and
  builds a `_PendingWrites` accumulator; at each
  `INGEST_BATCH_FLUSH_SECONDS` interval (new env var, default 0.5 s)
  the accumulator is submitted as one composite WriteOp via
  `_submit_ingest_batch` and the walker awaits `.result()` before
  composing the next batch. The Article INSERTs use `RETURNING id`
  so ArticleList / ArticleFile / ArticleTrailer rows land their
  FKs in the same closure. `promote_list_address` and
  `auto_analyze` migrate as small single-statement WriteOps too.
  Resume semantics preserved: the `IngestState.last_commit_sha`
  cursor advance is the FINAL statement of each batch's closure,
  so a crash between two batches leaves the cursor at the prior
  batch and the next tick re-walks from there. Idempotency via
  `articles.message_id` UNIQUE + `article_lists` composite PK on
  `(article_id, inbox_id, epoch, commit_sha)`. Writer-lock hold per
  batch drops from one continuous transaction per epoch (tens of
  seconds on backlogged ingests) to N short bursts (~tens of ms
  each), so concurrent `cache.set` RPCs from the web tier drain
  between batches instead of head-of-line stalling. Phase 3b is
  narrowed to ingest; the four backfills are deferred to Phase 3c.
  New env var: `INGEST_BATCH_FLUSH_SECONDS` (float, default 0.5).
- **`cache.set` writer-path gate.** The in-process WriterThread
  shortcut (Phase 2, 2.11.0) is now gated on
  `_broker_handler_active()` (the thread-local flag the broker's
  worker loops set on entry, clear on exit) rather than on the
  global active-context registration. Production behaviour
  unchanged (broker workers always set the flag, so warm + ingest
  handlers still dispatch via the writer); in-process test setups
  with a session-scoped active context no longer take the writer
  path from test threads. No operator-visible change.
- **Broker two-pool restructure, Phase 3c (the four patch-metadata
  backfills migration).** `backfill_article_files`,
  `backfill_article_trailers`, `backfill_patch_series`, and
  `backfill_canonicals` no longer hold `write_transaction(label)` for
  the full walk. Per-batch work splits: read/compute phase runs on a
  `query_only` session from the active `ReadSessionPool` and
  accumulates per-article pending-writes payloads (`_ArticleFilesPending`
  / `_ArticleTrailersPending` / `_PatchSeriesPending` /
  `_CanonicalPending` in the new `mimir/_pending_backfill.py`); at each
  batch boundary one composite `WriteOp` is submitted through the
  active `WriterThread` and awaited via `.result()` before composing
  the next batch. The three patch-metadata backfills share the
  restructured `mimir/_backfill.py::walk_articles` shell (now takes a
  `flush_batch(writer, payloads)` callable); `backfill_canonicals`
  keeps its own walk because of the interleaved periodic
  `_maybe_promote_list_address` sweep (now its own WriteOp via
  `_submit_promote_list_address_sweep`). Per-batch writer-lock hold
  drops from one continuous transaction per backfill walk (minutes
  on `--reprocess` runs of the full corpus) to N short bursts (~tens
  of ms each); concurrent `cache.set` RPCs drain between batches.
  Idempotency is by predicate (`WHERE NOT EXISTS ...`,
  `WHERE canonical_inbox_id IS NULL`, `WHERE patch_series_position
  IS NULL`), same shape as today. No env-var or CLI surface changes;
  the existing `BROKER_BACKFILL_CHUNK_SECONDS` cooperative-scheduling
  knob keeps its semantics.

## [2.12.0], 2026-05-29

### Changed

- **`deploy/scheduler.sh` no longer blocks the loop on the initial
  warm-cache.** The pre-flight `warm-cache` now runs in the
  background so the periodic loop is responsive from t=0; the
  separate synchronous `update (initial)` block is gone too, the
  loop's first tick fires update immediately because its sentinel
  doesn't exist yet (`now - 0 >= UPDATE_EVERY`). Previously, on a
  container recreate with a populated `/data` volume, the
  synchronous initial warm could run for hours and serialised
  every other loop tick behind it: inbox `update`, `update-mainline`,
  `analyze`, and `vacuum` all sat idle until warm-cache returned.
  This matches the actual compose dependency chain (web depends
  only on the broker's healthcheck, not on tasks), so cold-cache
  exposure for first-wave requests is unchanged. Affects
  containerised deploys; systemd timers in `deploy/systemd/` are
  unaffected.
- **Broker two-pool restructure, Phase 3 (`update_mainline` long-op
  migration).** `update_mainline()`'s per-tree walk no longer holds
  `write_transaction()` for one continuous ~62 s window. The walker
  reads on a `query_only` session from the active `ReadSessionPool`
  and dispatches batched WriteOps through the active `WriterThread`:
  each batch of `MAINLINE_COMMIT_BATCH_SIZE` rows (new env var,
  default 100) goes through `_submit_mainline_batch` and is awaited
  before composing the next; the per-tree cursor
  (`MainlineState.commits_walked_to_sha`) is the FINAL WriteOp via
  `_submit_mainline_cursor_update`; trees configured with
  `rebases=True` also dispatch their pre-walk DELETE as its own
  WriteOp. Resume-from-cursor semantics are preserved: a crash
  between batch N and the cursor submit leaves the cursor at its
  old position so the next tick re-walks from there, and
  `on_conflict_do_nothing` on `mainline_commits` makes that replay
  a no-op for batches that did commit pre-crash. Writer-lock hold
  per batch drops to tens of ms, so concurrent `cache.set` RPCs
  from the web tier drain between bursts instead of head-of-line
  stalling for the full walk. Phase 3 is narrowed to
  `update_mainline()`; ingest + backfills are deferred to a
  later Phase 3b. `load_maintainers()` and the per-tree
  `last_walked_at` cadence write continue to use their original
  paths (out of Phase 3 scope). New env var:
  `MAINLINE_COMMIT_BATCH_SIZE` (int, default 100).

## [2.11.0], 2026-05-30

### Changed

- **Broker two-pool restructure, Phase 2 (warm-cache migration).**
  The warm handlers (`handle_warm_inbox`, `handle_warm_global`)
  now check their read session out of the active
  `ReadSessionPool` (added in 2.10.0). `cache.set()` calls issued
  by warm-target helpers dispatch through the active
  `WriterThread` via the new `cache.set_via_writer()` variant;
  calls from outside the broker (web tier, tests without an
  active broker) still run inline as before. The active broker
  is registered in a small `mimir/broker/_context.py` module by
  `serve()` at startup. With CPython 3.14t free-threading, this
  means up to N read-pool threads can do warm compute work on
  separate cores instead of serialising on the writer lock; the
  observable signal is `broker_cpu` averaging higher (more cores
  in use) while the 100+ s warm-cycle outliers should compress
  toward the writer-lock-bounded floor. Phase 3 (long-ops) and
  Phase 4 (web-tier `cache.set` RPC) still pending. No RPC
  contract change in this release.

## [2.10.0], 2026-05-29

### Changed

- **Broker two-pool restructure, Phase 1 (infrastructure).** The
  broker now constructs a `ReadSessionPool` (query_only=1
  SQLAlchemy sessions, sized by `BROKER_READ_POOL_SIZE`,
  default `os.cpu_count()`) and a `WriterThread` (single-thread
  actor with a bounded queue sized by `BROKER_WRITER_QUEUE_DEPTH`,
  default 256, that commits one `WriteOp` per BEGIN IMMEDIATE
  transaction). No handler is migrated yet, so steady-state
  behaviour is unchanged; the new primitives sit parallel to the
  existing single-writer path. Phases 2 to 6 migrate one write
  surface per release (warm-cache first, then long-ops, web-tier
  `cache.set`, admin ops, cleanup). The motivation is to let the
  broker actually use multiple cores under CPython 3.14t
  free-threading; see `_claude/MEMORY.md` 2026-05-29 for the
  observation that 3.14t alone did not move `broker_cpu` off its
  single-core pin, and
  `_claude/specs/2026-05-29-broker-two-pool-design.md` for the
  full rollout.

## [2.9.0], 2026-05-29

### Changed

- **Container image now runs CPython 3.14t (free-threaded,
  PEP 703 / PEP 779)** so the broker's cache + long-op +
  4-worker warm pool can use multiple cores in parallel
  rather than timesharing on one under the GIL. PEP 779
  lifted free-threading from "experimental" to "supported"
  in 3.14, so this is no longer experimental from CPython's
  side. Observable via `podman exec mimir-broker python -c
  "import sys; print(sys._is_gil_enabled())"` returning
  `False`.

  Sourced from Astral's `python-build-standalone` release
  `20260510` (x86_64-unknown-linux-gnu, install_only) because
  the official `python:3.14t-slim` image doesn't exist on
  Docker Hub yet (PEP 779 is supported in CPython core, but
  docker-library/python is a separate maintenance track that
  hasn't shipped a free-threaded variant).
  python-build-standalone is the runtime uv ships and
  conda-forge consumes; pinned via the `PBS_RELEASE`,
  `PYTHON_VERSION`, and `PBS_ARCH` Dockerfile build args for
  reproducibility.

  Per-thread perf is ~5-15 % slower vs the GIL build, which
  matters less for mimir's broker (multi-thread-CPU-bound,
  pinned single-core pre-migration per `_claude/MEMORY.md`
  2026-05-29) than the multi-core win. CI's new `test-ft`
  job runs pytest under 3.14t alongside the regular 3.14
  `test` job to guard against free-threading-unsafe code at
  PR time. Applies to all three container roles (web,
  broker, tasks) since they share the same image.

## [2.8.1], 2026-05-29

### Fixed

- Revert the subsystem-dashboard EXISTS-shape rewrite shipped
  in [2.8.0]. The new plan regressed warm-cycle cost on inboxes
  the original PR did not measure (observed in production:
  lkml subsystem dashboards 351 s, netdev 107 s,
  linux-arm-kernel 117 s, against a pre-fix worst case of
  ~25 s). `ANALYZE` shifted cost estimates but did not
  eliminate the bad plan because the EXISTS-driver-on-
  `ix_articles_date` shape walks too many candidate rows on
  broad-`F:`-rule subsystems (linux-arm-kernel covers
  `arch/arm/`, `arch/arm64/`, plus a wall of devicetree
  bindings). `cache_set` timeouts remained zero throughout,
  so user-facing impact was nil; the regression was broker-
  internal CPU + warm cycle wall time. The tini fix from
  [2.8.0] is preserved. Reverts 344ae0d.

  Re-attempting the warm-cycle optimisation will require
  measuring against the worst-case inboxes
  (linux-arm-kernel, netdev, dri-devel, kvm, linux-arm-msm)
  rather than only the ones that showed improvement in
  isolation; the original PR's measurements covered lkml,
  linuxppc-dev, linux-tegra, and linux-trace-kernel, none of
  which exhibited the regression pattern.

## [2.8.0], 2026-05-29

### Changed

- **Subsystem-dashboard warm-cycle cost cut 3-7x by rewriting
  three path-filter helpers to the EXISTS shape.** The pre-fix
  shape (`a.id IN (UNION-of-seeks)`) materialised the entire
  archive's subsystem-paths article-id set before intersecting
  with the inbox+date slice, dominating warm-cycle cold misses
  on every medium-traffic inbox. On NETWORKING [GENERAL]
  (1500+ MAINTAINERS rules) that materialisation alone was
  ~1-4 s per call, depending on helper. The rewrite walks
  `ix_articles_date` DESC in the date window and tests inbox +
  path EXISTS per row, so the planner caps work at the
  in-window candidate set instead. Affects:

  1. `recent_articles_in_subsystem` — driver of the per-
     subsystem "Recent patches" panel.
  2. `daily_volume_in_subsystem` — driver of the per-
     subsystem 30-day sparkline.
  3. `active_reviewers_in_subsystem` — driver of the per-
     subsystem "Active reviewers" list (also feeds the
     deduped per-reviewer page warm targets).

  Plans pinned via three sibling tests modelled on
  `test_subsystem_path_filter_uses_index_seeks` /
  `test_triage_queries_use_date_index_no_full_scans`. Combined
  projected cold-cycle impact per the production measurements
  on 2026-05-29: lkml 24.7 s → 3.4 s (7.3x), linux-trace-kernel
  11.4 s → 3.6 s (3.2x), linuxppc-dev 11.2 s → 3.8 s (2.9x).

  Sibling helpers `active_threads_in_subsystem` (recursive-CTE
  shape, different optimisation surface) and the two triage
  queues (`needs_attention_patches_in_subsystem` /
  `quiet_patches_in_subsystem`, already EXISTS-shaped per
  #209 but with a separate flat-baseline issue) are out of
  scope for this PR.

  `SUBSYSTEM_RECENT_MAX_AGE_DAYS` env-tunable (default 180),
  same semantics + shape as `RECENT_PATCHES_MAX_AGE_DAYS` and
  `SUBSYSTEM_TRIAGE_MAX_AGE_DAYS`. Caps the worst-case date-walk
  on `recent_articles_in_subsystem` for sparse subsystems where
  the LIMIT cutoff doesn't trigger; without a bound, a top-N
  subsystem with a handful of historical articles in scope
  would walk the date index back to the dawn of lkml.

### Fixed

- Container image now installs `tini` and uses it as the
  ENTRYPOINT so PID 1 reaps orphaned grandchildren of
  `git fetch` / `git clone` (`git-remote-https` and friends).
  Without an init shim the broker runs as PID 1 and never
  reaps these orphans, accumulating `[git]` zombies for the
  life of the container (observed 2026-05-29: ~30 zombies
  after 35 h uptime on the production broker, clustered in
  groups of 6-7 per `update_mainline` tick matching
  `Settings.trees`). tini is chosen over a `SIGCHLD = SIG_IGN`
  in-process fix because the latter would also defeat
  `subprocess.run(..., check=True)`'s ability to detect git
  failures (`waitpid()` for any direct child returns ECHILD
  under SIG_IGN on Linux, which CPython converts to
  returncode=0 silently). The fix applies to all three
  container roles (web, broker, tasks) since they share the
  same image.

## [2.7.0], 2026-05-28

### Changed

- Footer layout: the Privacy link moves to the right-hand side of
  the footer, separated from the version + source link on the
  left. Same destination (`/privacy`), same per-page placement,
  just visually distinguished from the navigation pair so the
  GDPR notice reads as a footer affordance rather than another
  source link.

## [2.6.0], 2026-05-27

### Changed

- Reviewer-name dedup in the lifecycle pill tooltip. A single
  maintainer filing one `Reviewed-by:` per patch in a multi-patch
  series previously rendered as one tooltip line per trailer (real
  prod case: `REVIEWED: 11 (11M)` showed the same name 11 times).
  First occurrence wins per case-insensitive name; if the same name
  appears as both maintainer and non-maintainer the maintainer
  variant carries the `M ` prefix. Pill counts (`N (XM)`) are
  unchanged: the count reflects the trailer total, the tooltip
  reflects unique people.
- Activity-heat on the message-page badge is now sourced from the
  same SQL recursive CTE that powers listing-row badges (single
  source of truth in `lifecycle_status._BULK_SQL`). `PatchState`
  no longer carries duplicate `activity_heat` / `activity_detail`
  fields. Cache `NAMESPACE_VERSION` bumped 2 → 3 to invalidate
  pre-bump `PatchState` rows so deserialisation can't trip on the
  removed fields; brief cache cold-start window on the next deploy,
  warm-cache cron repopulates on its next tick.

## [2.5.0], 2026-05-27

### Changed

- Patch-page header redesign. The patch-state aside is dissolved
  into two top-row badges (activity heat chip + lifecycle pill
  with inline review counts). The "Lifecycle" timeline section
  is removed; the same per-tree data lives in the lifecycle
  pill's tooltip (commit hash + timestamp on top line, reviewer
  names with `M ` prefix on maintainers one-per-line below).
  The patch-revisions surface moves to a foldable Revisions
  timeline below the From block, summary showing the count.
  Listing rows switch to the same badge primitive; height +
  typography unify across activity and lifecycle badges so the
  row reads as a cohesive metadata pair instead of two competing
  widgets. The trailers line drops; counts live in the pill's
  `: N (XM)` suffix, per-reviewer names in the tooltip.

## [2.4.1], 2026-05-26

### Fixed

- Broker now runs `alembic upgrade head` on every startup instead
  of skipping when `.migrated` exists. Pre-2.4.1, the sentinel acted
  as a "ran once, skip forever" gate, so any release that introduced
  a new alembic revision silently swallowed its migration on the
  upgrade of a long-lived deploy. 2.4.0 surfaced this in production:
  `mimir update-mainline` raised `OperationalError: no such column:
  mainline_state.last_walked_at` because the new migration never
  applied. `alembic upgrade head` is idempotent and cheap when no
  migrations are pending; the sentinel survives only as a first-vs-
  subsequent-run marker for operator log reading.
- Broker `_migrate_if_needed` now constructs `alembic.config.Config`
  programmatically (script_location + sqlalchemy.url) instead of
  reading `alembic.ini`. The ini's `[loggers]` / `[handlers]` /
  `[formatters]` sections cause `logging.config.fileConfig()` to
  fire, which strips every handler off the root logger (including
  pytest's caplog and any operator-attached handlers). The
  programmatic Config bypasses this. Operator-visible: any log
  handlers attached before broker startup now survive the alembic
  call.

## [2.4.0], 2026-05-26

### Added

- Multi-tree mainline tracking. Patches are now tracked through
  subsystem `*-next` trees (`net-next`, `tip`, `pci`, `mm`,
  `bpf-next`), `linux-next`, and Linus's mainline. The `mm` tree
  walks the `mm-stable` branch. The patch-state
  card on message pages labels each landing with its tree; a new
  lifecycle timeline below the card renders the chronological
  journey (post → review trailers → tree pickups → mainline merge).
  Listing rows (recent / daily / inbox / search / subsystem /
  month / author / reviewer / since) carry a status pill:
  Landed / Superseded / Queued / Reviewed / Pending. Operators
  extend the tree set via `TREES__<name>__URL` env. First
  deploy may run a longer `update-mainline` tick as new trees
  clone (`--reference linus.git` keeps marginal disk small).

### Deprecated

- `MAINLINE_TREE_URL` / `MAINLINE_TREE_PATH`. Continue to work
  (auto-seed the `linus` entry); will be removed in the next
  major release. Operators should migrate to
  `TREES__linus__URL` / `TREES__linus__PATH`.

### Changed

- `env_nested_delimiter="__"` is now active on `Settings`, enabling
  `INBOXES__<name>__<field>` and `TREES__<name>__<field>` per-key env
  overrides for both dict settings. Operators with pre-existing
  `INBOXES__*` env var names (previously ignored) will now have
  pydantic-settings parse them; ANY `INBOXES__*` key replaces the
  default `inboxes` dict (no merging). Review env before upgrade.

- `mimir update-mainline` CLI now exits non-zero when any tree's
  walk fails (previously exited 0 with the error logged). Per-tree
  isolation preserved: the operation still attempts every tree;
  the exit code surfaces failures for systemd / cron alerting.

### Fixed

- `mimir-web` container healthcheck no longer shells out to `wget`.
  The base image is `python:3.x`-derived and does not ship `wget`,
  so every probe failed with `executable file not found in $PATH`
  and the container sat at `unhealthy` indefinitely despite gunicorn
  serving normally. Replaced with a `python -c
  urllib.request.urlopen` one-liner against the same `/healthz`
  endpoint; urlopen raises on non-2xx or network failure, mirroring
  `wget --tries=1 --spider` semantics.

## [2.3.0], 2026-05-25

Single operator-facing change: the `mimir-web` container's gunicorn
no longer emits its stock Apache-style access log line. The app's
own JSON access log (already richer; carries `request_id` +
`duration_ms`) becomes the sole per-request record, dropping the
duplicate entry that operators have been parsing around.

### Changed

- Web container / systemd unit no longer pass `--access-logfile -`
  to gunicorn. Every request was being logged twice: once as
  gunicorn's stock Apache-style line, once as the app's own JSON
  line emitted by `mimir.web.hooks._log_request`. The JSON form
  carries the same fields plus `request_id` and `duration_ms`, so
  the gunicorn line was strictly redundant. `--error-logfile -`
  stays, gunicorn-internal errors still surface.

## [2.2.0], 2026-05-25

Adds a GDPR transparency notice (`/privacy`) and fixes two small
renderer / date-window bugs the production deploy surfaced. Also
moves the Ratatoskr logo attribution out of the global footer onto
the landing-page image where the logo actually lives.

### Added

- `/privacy` GDPR Art. 13 transparency notice covering controller
  identity, browser storage (Cloudflare cookies, `mimir.fold.*`
  localStorage), server-side log retention, third parties in the
  request path, redaction posture, data-subject rights, and the
  Dutch supervisory-authority complaint route. Linked from the
  footer on every page.

### Fixed

- `daily_volume_in_subsystem` and `most_active_subsystems` now
  build their date window from `datetime.now(timezone.utc).date()`
  instead of `date.today()`. The local-TZ form silently dropped
  boundary-day articles (the SQL bucket-key landed in UTC while
  the zero-fill range was in local time) on any non-UTC container
  or dev machine. Production deploys default Docker's TZ to UTC so
  the bug was latent there, but it surfaced as a `pytest` failure
  in `test_daily_volume_in_subsystem_counts_matching_articles`
  during late-evening runs on West-Coast machines.
- Body renderer no longer pulls a trailing `---` scissors line into
  the diff block. `b4 send` puts a bare `---` between the last hunk
  and the `base-commit:` / `change-id:` trailers; the
  diff-continuation rule (line starts with " +-") used to swallow
  that line, which Pygments then rendered as a ghost
  deletion-of-`--` at the end of the patch. `parse_blocks` now
  strips a trailing `---` off each diff block (real hunk `---`
  delete-lines are always followed by more diff content, so the
  last-line check distinguishes the two cases safely).

### Changed

- The Ratatoskr logo attribution moved from a global footer line
  (visible on every page, including ones where the logo isn't
  rendered) into the landing-page `<img>`'s `alt` and `title`
  attributes. Hovering the image now reveals the credit, and screen
  readers + image-fallback both surface it where the image actually
  lives.

## [2.1.0], 2026-05-23

Adds an operator-diagnostic surface on the broker's warm path so a
slow `warm_inbox` / `warm_global` RPC can be attributed to a
specific helper without a separate `-v` repro.

### Added

- Broker warm handlers emit a top-5 per-target breakdown WARNING
  when `warm_inbox` / `warm_global` elapsed time crosses
  `broker_slow_rpc_warn_ms`, alongside a new `per_target` key on
  the reply listing every target's elapsed milliseconds (sorted
  desc). Pairs with the server's existing `broker slow rpc` line
  so a slow warm RPC in journalctl carries its own attribution.

## [2.0.1], 2026-05-23

Hotfix for a 2.0.0 cleanup miss: every scheduler `update` tick was
aborting before any inbox was fetched, so LKML (and every other
inbox) stopped updating the moment 2.0.0 deployed. Upgrade
immediately if you're on 2.0.0.

### Fixed

- CLI ingest paths no longer attempt a write on startup. `mimir
  update` / `ingest` / `reindex` / `show` previously called
  `bootstrap_inboxes()` defensively; the broker self-bootstraps
  inboxes on its startup since 2.0.0 and every other process opens
  `PRAGMA query_only=1`, so the defensive call raised
  `OperationalError: attempt to write a readonly database` and
  aborted every scheduler `update` tick before any inbox was
  fetched. The CLI now reads via `list_inboxes()` and the
  orchestrate fallback follows the same shape.

## [2.0.0], 2026-05-22

The broker becomes the sole SQLite writer process. The pre-2.0.0
additive scaffolding that allowed direct + broker paths to
coexist is gone; every other process opens connections with
`PRAGMA query_only=1` and dispatches writes through the broker
over a UNIX socket.

### Breaking changes

- **`Settings.read_only_db` removed.** The maintenance-toggle
  flag is permanently subsumed by `mimir_is_broker`: web + tasks
  containers are unconditionally read-only at the SQLite layer
  now. Operators relying on `READ_ONLY_DB=true` should drop the
  env var.
- **`Settings.mimir_role` removed**, replaced by
  `Settings.mimir_is_broker: bool` (env `MIMIR_IS_BROKER`). The
  previous three-valued role (`web`/`tasks`/`broker`) collapses
  to broker-vs-everyone-else. Set `MIMIR_IS_BROKER=true` on the
  broker container.
- **New `MIMIR_DEPLOY` env**, set `MIMIR_DEPLOY=true` on web +
  tasks + broker containers. Drives the FLASK_DEBUG refusal
  guard that previously keyed off `mimir_role`.
- **`broker_socket_path` default = `/data/.broker.sock`** (was
  `None`). Operators on non-standard layouts override via
  `BROKER_SOCKET_PATH`.
- **Per-CLI direct-path fallbacks removed.** Every CLI mutation
  (`bootstrap-inboxes`, `update`, three patch backfills +
  canonicals backfill, `analyze`, `vacuum`, `update-mainline`,
  `warm-cache`, all `admin inbox` / `admin robots` / `admin
  failures` subcommands) hard-fails with `ClickException` if
  the broker is unavailable. No silent fall-back to direct
  writes.
- **Tasks container is read-only.** `scheduler.sh` no longer
  runs `alembic upgrade head` or `bootstrap-inboxes` or the
  post-migrate `analyze`. The broker container self-bootstraps
  each (sentinel-gated at `/data/.migrated`, `.bootstrapped`,
  `.broker_initial_analyze`) before flipping its healthcheck.

### Migration notes for operators on 1.42.x

1. Drop `READ_ONLY_DB` from your compose / env.
2. Set `MIMIR_IS_BROKER=true` on the broker container.
3. Set `MIMIR_DEPLOY=true` on web + tasks + broker containers.
4. Leave `BROKER_SOCKET_PATH` unset to inherit the new
   `/data/.broker.sock` default.

Pull the new `compose.yaml` as a reference; the three-service
layout (broker + web + tasks) is now the canonical shape, with
`depends_on: mimir-broker (service_healthy)` on web + tasks.

### Rollback

Not supported. Once 2.0.0 is deployed, downgrade to a 1.x
release requires reverting the compose layout and re-enabling
the now-removed env knobs. The 1.x line remains available for
new deploys.

## [1.42.1], 2026-05-22

### Fixed

- **Warm-cache `articles_reviewed_by` fan-out recomputed every
  tick.** The reviewer-attestation helper was wired to
  `ACTIVE_THREADS_CACHE_TTL_SEC = 300 s` (5 min), shorter than
  the warm cycle's 450 s refresh window. Every warm tick
  recomputed the full per-reviewer fan-out for every inbox; on
  the production lkml corpus, that's ~140 reviewers × ~2.4 s per
  query ≈ 6 minutes of broker compute every minute, surfacing in
  the broker log as a `slow rpc [warm-N]` line with a multi-
  hundred-second `dispatch=` figure. Now uses
  `SUBSYSTEM_DASHBOARD_CACHE_TTL_SEC = 3600 s` to match the rest
  of the per-subsystem dashboard helpers the same warm cycle
  drives through this code path. Reviewer pages don't change
  faster than once an hour in practice (a new review only lands
  when an article with that person's trailer is ingested), so the
  hour-long TTL is honest. Regression pinned by
  `test_articles_reviewed_by_caches_for_one_hour`.

## [1.42.0], 2026-05-22

### Added

- **TDM-reservation preamble on `/robots.txt`.** Patterned on
  Cloudflare's AI Crawl Control output but reframed for what a
  mailing-list mirror operator has standing to claim. The header
  comment block now: (a) acknowledges that copyright in individual
  messages belongs to their authors, (b) explains the meaning of
  the `Content-Signal` directives below, and (c) reserves the
  operator's rights in the compilation (index, deduplication,
  threading, cross-list resolution, rendering) under EU Directive
  96/9/EC on the legal protection of databases (the sui generis
  database right, distinct from Article 4 of Directive 2019/790
  which would presume operator ownership of the underlying
  content). Suppressed when no rule carries `Content-Signal` so a
  signal-less file doesn't carry a glossary describing directives
  that don't appear below.

## [1.41.1], 2026-05-22

### Changed

- **`/robots.txt` Cache-Control TTL: 24h → 5min.** The route was
  previously cached for one day at the edge, matching its
  pre-1.40.0 static-file character. Since 1.40.0 it's been
  operator-mutable at runtime via `admin robots`; a 24h edge
  cache made an `admin robots add GPTBot --disallow /`
  invisible to the world for up to a day. 300s matches the
  sitemap.xml TTL for the same reason (underlying state is
  mutable). Operators who already deployed 1.41.0 can purge
  their CDN cache once to get instant propagation; from 1.41.1
  forward, future mutations propagate within 5 minutes
  automatically.

## [1.41.0], 2026-05-22

### Added

- **Content Signals on `robots_rules`.** Operators can now express
  Cloudflare's proposed
  ([blog](https://blog.cloudflare.com/content-signals-policy/))
  `Content-Signal: search=yes, ai-train=no, ai-input=no` semantics
  per User-agent stanza. New JSON column on `robots_rules`; the
  migration backfills the seeded `*` row with
  `search=yes, ai-train=no, ai-input=no` (matching mimir's existing
  redaction-as-friction posture). CLI surface:
  `admin robots add <ua> --content-signal KEY=VALUE` and
  `admin robots update <ua> {--set-content-signal KEY=VALUE,
  --clear-content-signal KEY, --clear-all-content-signals}`. The
  rendered file emits `Content-Signal:` as a sibling line under
  `User-agent:`, before `Crawl-delay:`/`Disallow:`. The
  isitagentready.com `botAccessControl.contentSignals` check now
  passes.

### Fixed

- **`/robots.txt` + `/security.txt` Content-Type duplication.** The
  responses previously carried
  `content-type: text/plain; charset=utf-8; charset=utf-8` because
  the `Response(..., mimetype="text/plain; charset=utf-8")` call
  passed an already-charsetted mimetype that Flask's response
  builder then double-appended. Changed to
  `mimetype="text/plain"` on both routes so Flask appends its
  default charset exactly once.

## [1.40.0], 2026-05-22

### Added

- **Operator-managed `/robots.txt` via `admin robots …`.** The
  file is now rendered from a new `robots_rules` table on every
  request, so operators can add per-bot stanzas, tune Disallow
  paths, and adjust Crawl-delay without a redeploy. Six CLI
  commands (`list`, `show`, `add`, `update`, `remove`, `reset`)
  match the shape of `admin inbox`. Mutations route through the
  broker when `BROKER_SOCKET_PATH` is set; reads stay direct
  under `query_only=1`. The migration seeds the `*` stanza with
  the previous hardcoded values (`Crawl-delay: 5`,
  `Disallow: /*/attachment/`), so fresh deploys serve a
  byte-identical default. `remove '*'` is refused; use
  `reset --yes` to restore defaults if `*` has wandered.

## [1.39.0], 2026-05-21

### Added

- **Write-broker Phase 2.4**: the last admin write ops migrate
  through the broker when `BROKER_SOCKET_PATH` is set. Seven
  split RPCs cover `admin inbox` CRUD (`inbox_create`,
  `inbox_update`, `inbox_delete`, plus the four tracker
  mutators); one more covers `admin failures replay`. Direct
  fallback path preserved on every CLI command. After Phase 2.4
  every periodic + admin writer except the post-migrate ANALYZE
  is on the broker; the post-migrate ANALYZE moves below.
- **Broker self-bootstraps the post-migrate ANALYZE.** On first
  startup the broker checks `/data/.broker_initial_analyze`; if
  absent it runs a bounded `ANALYZE` (the existing
  `analysis_limit=4000` pragma) inline and touches the sentinel.
  Subsequent restarts skip the pass. The web tier's
  `depends_on: mimir-broker (service_healthy)` orders the chain
  so cold requests after a deploy never walk un-ANALYZE'd
  indexes. Replaces `scheduler.sh`'s direct
  `mimir analyze (post-migrate)` call, which was the last
  direct-write code path on the scheduler container.

### Changed

- `mimir/web/urls.py`: `_relative_time` and `_thread_summary`
  moved to `mimir/web/filters.py` (their natural home alongside
  `_relative_time_filter`). External callers see no change;
  `mimir.web` continues to re-export both.
- `scheduler.sh` no longer runs a direct `mimir analyze` after
  `alembic upgrade head`; the broker owns that pass now (see
  Added).
- `compose.yaml` example block for `mimir-broker` documents the
  new `start_period: 30s` healthcheck (covers the post-migrate
  ANALYZE on first cold deploy) and updated commentary on which
  ops the broker handles.
- `cache._should_dispatch_to_broker()` gains a thread-local
  "currently inside a broker handler" check on top of the
  existing `MIMIR_ROLE=broker` env check. Catches in-process
  test setups where broker thread and CLI invocations share
  `settings.mimir_role`; production behaviour unchanged.

### Fixed

- **`/api/<inbox>/recent?offset=` hard ceiling.** Caps offset at
  100 pages back (`RECENT_PAGE_SIZE * 100`); past it the route
  404s. SQLite's OFFSET walks the index N rows before returning
  anything, so an unbounded offset let a crawler at `?offset=5M`
  burn a gunicorn worker. Real readers stop scrolling long before
  the cap.
- **Message-view in-body Message-ID linkifier capped at 100
  distinct refs per render.** Past the cap, additional refs
  render as plain text rather than going through the bulk
  `.in_(...)` SELECT against `articles`. Bounds DB work + memory
  on a pathological body within the parser's body-size budget.
  Typical messages carry <10 refs; the cap is far above any real
  ask.

### Changed (perf)

- **`mainline.load_maintainers` switches to three bulk inserts**
  in place of the prior per-row ORM `session.add()` flush loop.
  The MAINTAINERS file expands to ~1.5k Subsystem + ~10k
  SubsystemPath + ~5k SubsystemMaintainer rows; under the old
  shape SQLAlchemy's unit-of-work flushed one INSERT per row at
  commit time, holding the writer lock for the full round-trip
  count. The bulk-INSERT-with-RETURNING idiom is `sqlite_insert`
  with `sort_by_parameter_order=True` for the parent table,
  then plain `insert(...)` with the returned ids wired in for
  the two child tables.
- **`subsystems.subsystems_for_article` reads from a cached rule
  snapshot.** The ~15k-row rule set + cascaded maintainers used
  to be pulled per message-view render; now it's fetched once,
  cached in the cross-process cache table with a 24 h TTL, and
  invalidated from `mainline.load_maintainers` after every
  MAINTAINERS reload (same pattern as `maintainer_allowlist`).
  Per-article query against `article_files` still hits the DB.

## [1.38.0], 2026-05-21

### Added

- **Write-broker Phase 2.3**: the periodic-maintenance writers
  (`mimir update-mainline`, `mimir analyze`, `mimir vacuum`) route
  through the broker when `BROKER_SOCKET_PATH` is set. Each CLI
  command checks the setting and either RPCs to the broker (which
  calls the same library function inside its single-writer
  process) or falls back to the direct-SQLite path. With Phase
  2.3 landed, every periodic writer except the post-migrate
  ANALYZE in `scheduler.sh` is on the broker; the 2.0.0 cleanup
  will close the last gap.
- New `BROKER_VACUUM` op emits a high-visibility WARNING at start
  so an operator correlating cache-write stalls against the
  broker log can tell "weekly maintenance, not a fault." VACUUM
  holds the SQLite exclusive lock for the duration; every other
  broker worker pauses.
- `LIST_HOST_SUFFIX_OVERRIDES` env var augments the default
  list-host suffix set used by canonical-inbox resolution. Comma-
  separated; the effective set is the union of the baseline and
  the overrides, so operators with archives for lists hosted on
  domains we don't ship as a default can add them without a patch.

### Changed

- **Landing page copy refresh**: the hero tagline + meta description
  + JSON-LD `description` for the meta-index `/` now name the
  distinctive surfaces concretely (cross-list deduplication,
  subsystem dashboards, patch-series timelines, reviewer activity)
  rather than describing the storage layer. Same SEO + link-card
  budget; better hook for first-time visitors.
- `TRUSTED_PROXY_HOPS` example in `compose.yaml` bumped from `"1"`
  to `"2"` (the Caddy-behind-Tailscale-Funnel shape the project
  actually targets); both shapes documented inline.
- Per-inbox author trackers are now managed via the `mimir admin
  inbox trackers` CLI surface; the README no longer documents a
  `TRACKED_AUTHORS` env var (the global env knob was removed in
  the multi-inbox refactor, the README hadn't been updated).
- `/m/<message-id>` is documented as a 301 (was 302 in the README;
  the actual code has long since been 301 to the article's
  canonical inbox URL).

### Fixed

- HSTS and `_site_base()` scheme detection now gate on
  `request.is_secure` rather than the raw `X-Forwarded-Proto`
  header. A directly-exposed mimir (`TRUSTED_PROXY_HOPS=0`) can
  no longer have HSTS pinned into a casual browser cache by a
  forged header; production deploys through ProxyFix are
  unchanged.
- `create_app()` refuses `flask_debug=True` when `MIMIR_ROLE` is
  one of `web`/`tasks`/`broker`. A workspace `.env` that
  accidentally lands in a container env can no longer leak
  verbose tracebacks.

### Security

- **Broker hardening**: socket file mode is now born `0660` via
  an `os.umask` dance around `bind()` (previously relied on a
  trailing `chmod` that races a local connector). Per-connection
  line buffer capped at 16 MiB; an idle peer is closed after 5
  minutes. On Linux, `SO_PEERCRED` is read on every accept and
  connections from a different euid are refused. The
  `cache_delete_for_inbox` request gains slug-regex validation
  at the wire boundary so a buggy or hostile peer can't smuggle
  LIKE metacharacters.
- **Parser / rendering caps**: `parse_message` rejects MIME
  trees with more than 256 leaf parts; `extract_touched_paths`
  caps at 1000 paths per body; oversized code / diff / attachment
  blocks fall back to `TextLexer` past 64 KiB to bound
  pathological-input Pygments cost; `extract_list_addresses`
  strips C0/C1 control bytes and surrogate-range codepoints, and
  caps per-address length at the RFC 5321 254-char path limit.
- **Cache write cap**: `cache.set` refuses payloads larger than
  8 MiB. Below the broker wire cap (16 MiB), well above real
  values today.
- **Attachment Content-Type allowlist**: download route coerces
  any Content-Type outside an allowlist of safe prefixes
  (text/*, image/*, application/pdf, message/rfc822, archive
  families, etc.) to `application/octet-stream`. Same for the
  ASCII-form `filename=` Content-Disposition fallback, clamped
  to 200 characters.
- **`sync.clone_epoch` re-validates the composed clone URL**
  through `validate_outbound_url` so a hostile manifest can't
  smuggle a non-https or RFC1918 destination through the
  origin-plus-key concatenation.
- **External links carry the full rel set**
  (`nofollow noopener noreferrer`) in linkify-rendered URLs.
- **CI actions SHA-pinned** so a moved tag in an upstream
  action publisher can't silently land a new ref on the next
  run. CodeQL coverage (python + actions + javascript) is
  provided by the repo's default-setup CodeQL configuration
  (already enabled before the sweep; no custom workflow needed).
- **Container/systemd hardening**: Dockerfile sets
  `GIT_TERMINAL_PROMPT=0` + `GIT_PROTOCOL_FROM_USER=0`.
  systemd unit gains `ExecStartPre=mimir bootstrap-inboxes` (a
  fresh systemd deploy no longer comes up with an empty
  `inboxes` table) plus `MemoryHigh=2G` and `LimitNOFILE=4096`
  resource ceilings.

### Notes

- The `tests/` tree still carries `--` double-dashes in
  prose-style docstrings. Tests don't flow into release notes,
  so the cleanup was deferred; flagged here for visibility.

## [1.37.0], 2026-05-21

### Added

- **Write-broker Phase 2.2**: the four backfill commands route
  through the broker as a chain of chunked RPCs when
  `BROKER_SOCKET_PATH` is set, with **cooperative scheduling**
  baked in. Each broker handler runs the underlying walker for at
  most `BROKER_BACKFILL_CHUNK_SECONDS` seconds (default 10),
  commits, and returns `partial=True, continuation=<last id>`;
  the CLI loops with a follow-up RPC until completion, summing
  per-chunk counters. Between two chunks the broker's long-op
  worker is free, queued cache writes and other long ops (a
  scheduler `update` tick) get serviced before the next chunk
  arrives. Multi-hour `backfill_canonicals --reprocess` runs no
  longer monopolise the long worker.

  Affected commands:
  `mimir backfill-article-files`,
  `mimir backfill-article-trailers`,
  `mimir backfill-patch-series`,
  `mimir admin canonicals backfill`.

  New protocol message types: `BackfillArticleFilesRequest`,
  `BackfillArticleTrailersRequest`, `BackfillPatchSeriesRequest`,
  `BackfillCanonicalsRequest` (each carrying `limit`,
  `reprocess`, `continuation`; canonicals also carries
  `inbox_filter`). `Reply.result` carries
  `{counters, partial, continuation}` for these ops. New matching
  methods on `BrokerClient` with default per-RPC timeout 3600 s.

  Direct (non-broker) path preserved as the fallback for deploys
  not yet in broker mode. When broker mode is on the CLI's `-v`
  flag becomes a one-line stderr hint pointing at the broker log
  (`podman logs -f mimir-broker`) since the walker is no longer
  running in the CLI's own process.

- **Write-broker Phase 2.2 (warm queue)**: `mimir warm-cache`
  dispatches through the broker as a fan-out of per-inbox
  `warm_inbox` RPCs plus one final `warm_global` when
  `BROKER_SOCKET_PATH` is set. The broker grows a **third queue**
  (`warm_queue`) drained by **N parallel warm-workers** (default
  4, env `BROKER_WARM_WORKERS`) sibling to the cache and long
  queues. Read-heavy warm computes parallelise across inboxes;
  cache.set commits still funnel through the SQLite writer lock
  but the upstream compute overlaps freely.

  New protocol types: `WarmInboxRequest(inbox_name, targets=None)`,
  `WarmGlobalRequest()`. `Reply.result` carries
  `{warmed, elapsed_ms, errors}`. Per-target exceptions are
  captured into `errors` rather than failing the whole RPC,
  mirroring `_warm_after_ingest`'s best-effort posture. New
  matching `BrokerClient.warm_inbox` + `warm_global` methods
  (default per-RPC timeout 300 s).

  `mimir/cli/cache.py` refactored: per-inbox + global target
  lists hoisted into `_build_inbox_targets(inbox, today,
  yesterday, sitemap_base)` and `_build_global_targets(sitemap_base)`
  so the broker handler and the legacy in-process CLI share one
  target list. Direct (non-broker) path preserved as the fallback
  for deploys not yet in broker mode.

- **`BROKER_WARM_WORKERS`** (default 4): number of broker warm-
  worker threads. The warm queue drains with this many concurrent
  workers, parallelising the read-heavy compute phase of warming
  across inboxes. Tune higher for bigger corpora; set to 1 for
  serial behaviour.

- **`BROKER_BACKFILL_CHUNK_SECONDS`** (default 10): per-chunk time
  budget for the Phase 2.2 backfill RPC handlers. Shorter dial
  yields finer interleaving with queued cache writes / ingest
  ticks at the cost of more RPC overhead; longer dial cuts
  overhead at the cost of longer pauses for queued cache writes.

### Changed

- **`backfill_canonicals` ordering**: switched from
  `Article.date DESC NULLS LAST` to `Article.id DESC` so the
  cooperative-scheduling continuation cursor is a single
  integer. Production ingest order is date-monotonic so the
  practical effect is negligible (id-desc ≈ date-desc); the
  former `nullslast()` bucketed NULL-date rows at the very end
  whereas they now fall in their natural id position. NULL-date
  rows are rare and carry no list-address signal anyway.

- **Walker API**: `mimir._backfill.walk_articles` gains
  `max_seconds` + `start_cursor` parameters and now returns
  `(partial, continuation)`. Direct callers that ignore the
  return value see the historical behaviour unchanged.

- **`BackfillResult` shapes**: each of the four backfill result
  classes (`patches.BackfillResult`, `trailers.BackfillResult`,
  `patch_series.BackfillResult`,
  `ingest.backfill.BackfillResult`) gains `partial: bool` and
  `continuation: int | None` fields plus a `merge(other)`
  helper that sums counter fields while carrying `other`'s
  partial/continuation forward. Powers the CLI's per-chunk
  aggregation; direct callers see `partial=False,
  continuation=None`.

- **Scheduler boot sequence**: `warm-cache (initial)` now runs
  before the `/data/.migrated` healthcheck sentinel is touched
  (was: after, between `update (initial)` and the loop). The web
  tier waits 30-60 s longer on every recreate but never serves
  cold-cache requests after `.migrated` lands. `update (initial)`
  now runs after the sentinel, so a backlogged upstream doesn't
  gate web startup behind a multi-minute ingest. Closes the gap
  that triggered the 1.36.0-era dashboard timeouts on every
  container recreate even with 1.36.1's commit-cadence fix in
  place.

## [1.36.4], 2026-05-20

### Fixed

- **Catastrophic recursive-CTE plans on production-scale corpus
  (1.35.1 regression)**: 1.35.1 set `PRAGMA analysis_limit=400` on
  every SQLite connection on the basis that SQLite docs called 400
  "appropriate for typical workloads." On the production 11M-row
  multi-inbox corpus this undersampled the join-driving tables
  (`articles.thread_parent`, the `(article_id, inbox_id)` covering
  index on `article_lists`) so badly that the planner picked
  catastrophically wrong recursive-CTE shapes. Worst confirmed
  case: `get_thread` for a **15-message** thread on lkml took
  **400 seconds** instead of the documented ~2 ms baseline. A
  manual full-scan ANALYZE (`analysis_limit=0; ANALYZE`) on
  production restored 200-1700× speedups instantly across the
  previously-slowest message URLs.

- **`ANALYZE_LIMIT` default bumped 400 → 4000**. SQLite docs hint
  at 1000-1500 for "very large databases"; 4000 is a 10× margin
  on that for an 11M-row corpus and brings the post-migrate
  ANALYZE wall time to ~1-3 s (vs 100 ms at 400 and 25-30 s
  uncapped). Validated end-to-end on the production corpus:
  produces accurate recursive-CTE plans across every read path
  hot enough to matter.

### Added

- **Weekly full ANALYZE** safety net via the scheduler sidecar.
  New `ANALYZE_FULL_EVERY` env (default 604800 = 7 days) drives
  `mimir analyze --full` once a week; the `--full` flag overrides
  `analysis_limit` to 0 for that pass so every row of every index
  is sampled. Holds the writer lock for ~25-30 s once a week in
  exchange for guaranteed-accurate stats catching any tail-heavy
  index that drifts under the bounded daily ANALYZE. Daily
  `analyze` remains the limited fast pass. The two sentinels
  (`/data/.last_analyze` + `/data/.last_analyze_full`) survive
  container restarts so the weekly cadence holds across deploys.

- **`mimir analyze --full` CLI flag**. Per-invocation override of
  the connection's `PRAGMA analysis_limit` for one full-scan
  ANALYZE pass. Used by the scheduler weekly tick; also available
  ad-hoc when an operator wants to refresh stats after a large
  ingest delta or to diagnose a planner regression.

## [1.36.3], 2026-05-20

### Fixed

- **Message-view renders taking 12-300+ seconds, starving gunicorn
  workers**: `recent_patches_touching` (the `msg_related` cache
  compute behind the "Other recent patches touching ..." sidebar
  on every message page) was structured as
  `JOIN article_files ... WHERE path IN (...) GROUP BY article_id
  ORDER BY date DESC LIMIT 5`. When a patch touched a popular
  file (`Makefile`, `include/linux/kernel.h`, anything under
  `arch/x86/`), `path IN (...)` matched millions of rows on the
  7M-row `article_files` table, the GROUP BY + ORDER BY
  materialised + sorted the whole set, and only then LIMITed.
  Result: 5-minute single-message renders. Direct localhost curl
  on `/lkml/2014/01/4189394` returned 200 at TTFB 304 s.

  Compounding factor: gunicorn's default 30 s worker timeout
  SIGKILL'd most of those requests before they could write the
  result back to cache. Production cache held **13** `msg_related`
  rows total against a corpus of millions of message views;
  steady-state cache-hit rate was effectively 0, so every bot
  request to a message page paid the full cold-compute cost. The
  bots retried, workers were continuously killed, and the
  cumulative effect made every other request (including the
  dashboards) wait in gunicorn's request queue. Cloudflare 524 by
  the time anything got served.

  Two-layer fix:

  1. **`recent_patches_touching` rewritten** to the same date-
     bound EXISTS pattern already used by
     `mimir.subsystems_dashboard._path_filter.
     _subsystem_path_filter_exists_sql`. Walks `ix_articles_date`
     DESC over a `RECENT_PATCHES_MAX_AGE_DAYS=180` window, tests
     `EXISTS (SELECT 1 FROM article_files af WHERE af.article_id
     = a.id AND af.path IN (...))` per article via the
     `(article_id, path)` PK on `article_files`, stops at LIMIT.
     Cold miss drops from minutes to milliseconds for any
     touched-path mix. Plan pinned in
     `test_recent_patches_touching_uses_date_index_no_full_scan`.
  2. **Gunicorn `--timeout` raised to 60 s** (env
     `WORKER_TIMEOUT`, default 60). Margin for any single
     genuinely-slow render (cold thread CTE, oversized
     `msg_related` mix) without SIGKILL'ing the worker mid-write.
     The query fix above brings typical renders well under a
     second; this margin only matters for outliers.

  `RECENT_PATCHES_MAX_AGE_DAYS` env-tunable (default 180), same
  semantics + shape as `SUBSYSTEM_TRIAGE_MAX_AGE_DAYS`. A patch
  touching a path with no activity in the last 180 days surfaces
  no "related patches" sidebar; an empty sidebar is the
  conservative answer when there's no recent neighbourhood to
  display, and the bound is the load-bearing piece of the query
  plan.

## [1.36.2], 2026-05-20

### Fixed

- **Front-page 524 timeouts after 1.36.1 deploy (cold-miss on
  `most_active_subsystems_global`)**: on a 200+ inbox corpus
  `warm-cache` takes ~10 min per cycle. The
  `most_active_subsystems_global` Phase B target ran once at the
  end of each cycle with a 5 min TTL, so the cache row was
  expired for ~5 min of every cycle. Front-page renders landing
  in that window fell through to a cross-inbox aggregation that
  iterates every configured inbox's per-inbox subsystem
  aggregation in turn (minutes of CPU on a 200-inbox corpus).
  Multiple gunicorn workers would race the same cold compute,
  Cloudflare's 100 s gateway timeout fired first, and operators
  saw HTTP 524 / TTFB > 100 s even with thousands of valid cache
  rows in the table.

  Two-layer fix:

  1. **`MOST_ACTIVE_SUBSYSTEMS_CACHE_TTL_SEC` 300 → 3600** (5 min
     → 1 h). Comfortably exceeds any plausible `warm-cache` cycle
     time, so the row no longer expires faster than warm-cache
     can refresh it. The cached "active subsystems over the last
     7 days" is allowed to lag by up to 1 h, an acceptable
     trade-off versus the request-path-recompute footgun.
  2. **Request-path `compute_on_miss=False`** on
     `most_active_subsystems_global` and
     `most_active_subsystems_in_inbox`. The meta-index and per-
     inbox dashboard routes now serve an empty "Active
     subsystems" widget on cache miss instead of blocking the
     render on a cold compute. `warm-cache` keeps
     `compute_on_miss=True` so the cache stays populated; only
     the request path opts out.

## [1.36.1], 2026-05-20

### Fixed

- **Dashboard timeouts under broker mode (1.36.0 regression)**: hot
  inboxes (`stable`, `linux-mm`, `linux-arm-kernel`) committing a
  few hundred new messages per scheduler tick held the broker's
  SQLite writer lock for 1.7-2.2 s per `ingest_inbox` commit. The
  broker's cache worker queued behind, so every `cache_set` from
  the web tier waited 1-2 s for the lock. Dashboard renders that
  hit ~8 cached surfaces (front page, per-inbox pages) stacked
  multi-second waits per surface and tripped the gateway timeout
  with HTTP 524 / TTFB > 100 s.

  `ingest_epoch` now commits when **either** `processed %
  COMMIT_EVERY == 0` (the existing message-count side) **or**
  `time.monotonic() - last_commit_at >= COMMIT_EVERY_SECONDS`
  (new, default 0.5 s) is true. The writer-lock hold per commit
  is bounded to ~500 ms regardless of inbox burst size, so the
  cache worker gets the lock back within half a second of any
  long-op commit.

  Direct (non-broker) ingests are unaffected in throughput: same
  total number of inserts, just more commits on hot inboxes;
  commit overhead on SQLite WAL is single-digit ms each.

## [1.36.0], 2026-05-20

### Added

- **Write-broker Phase 2.1**: `mimir ingest` and `mimir update`
  dispatch each per-inbox ingest through the broker when
  `BROKER_SOCKET_PATH` is set. The broker's long worker runs
  `ingest_inbox` against its own writer connection; cache writes
  riding the broker's cache worker no longer compete cross-
  process with scheduler-side ingest commits. New
  `IngestInboxRequest(inbox_name, limit, workers)` long-op RPC.
  Default per-call timeout 3600 s. Direct path is preserved as
  the fallback for deploys not yet in broker mode.

  Cross-inbox `--limit` semantics are unchanged: the CLI
  decrements the limit as inboxes complete and stops once
  exhausted. Per-epoch `IngestResult` rows are reconstructed
  client-side from the JSON payload so output formatting is
  identical between direct and broker paths.

  Hard-fail (no silent fallback) when broker mode is set but
  the broker is unreachable; the Phase 2 architecture was
  built specifically to eliminate scheduler-side direct writes,
  silent fallback would defeat that.

### Changed

- **`handlers.py` split into a package**: `mimir/broker/handlers/`
  now carries `cache.py` (sub-ms ops + ping), `longops.py`
  (`bootstrap_inboxes`, `ingest_inbox`, plus Phase 2.2+ ops as
  they land), and `__init__.py` (dispatch table, queue routing,
  error boundary). Pre-emptive refactor ahead of Phase 2.2's
  backfill family; keeps each file's job sayable in one
  sentence. `server.py`'s import path is unchanged.

### Fixed

- **`cache.set` (and `delete` / `delete_for_inbox` /
  `purge_expired`) skip the self-RPC when called inside the
  broker process** (`MIMIR_ROLE=broker`). Phase 2.1 made this
  load-bearing: now that `ingest_inbox` runs in the broker,
  its post-ingest warm fires three cache writes per inbox; each
  would otherwise round-trip through the broker's own socket
  → cache_queue → cache worker. Direct write inside the broker
  drops the per-write cost from ~ms to microseconds, and
  removes the self-RPC traffic the broker's own log would
  otherwise show.

## [1.35.1], 2026-05-20

### Fixed

- `PRAGMA analysis_limit=400` is now set on every SQLite
  connection, bounding ANALYZE's per-index row sample to
  SQLite's recommended value. On the 11M-row prod corpus that
  drops ANALYZE from ~25 s (full scan) to ~100 ms while still
  producing planner stats good enough for sargable index
  choices. The 25 s lock-hold was the dominant source of
  broker-side cache.set stalls in production (e.g.
  `21545 ms total = 0 ms queued + 21545 ms dispatch` waiting
  for the daily ANALYZE to release the writer lock). Applies
  uniformly to `mimir analyze`, auto-ANALYZE-after-ingest, and
  any ad-hoc session running ANALYZE. Env-tunable via
  `ANALYZE_LIMIT`; set to 0 to restore the previous full-scan
  behaviour.

## [1.35.0], 2026-05-20

### Added

- **Write-broker Phase 2.0 scaffolding**: the broker now serves
  two queues with two dedicated worker threads. Cache ops
  (`cache_set` / `cache_delete` / `cache_delete_for_inbox` /
  `cache_purge_expired` / `ping`) keep flowing through the cache
  worker; new **long ops** (starting with `bootstrap_inboxes`)
  flow through the long worker. The two workers contend for the
  SQLite writer lock at the SQLite level, so cache writes only
  wait for the long worker's *current commit batch*, not the
  whole long op. Cache-op latency under load gains a fast lane.
- **Per-op timeout override on `BrokerClient`**: long ops can
  legitimately take minutes (Phase 2.1 ingest, future backfills);
  the per-RPC client API now accepts a `timeout=` kwarg that
  overrides the default 5s socket timeout for the duration of
  that one RPC and restores the default afterwards. Plan-pinned
  in `test_per_op_timeout_restored_after_rpc`.
- **`bootstrap_inboxes` migrated to long-op RPC**: when
  `BROKER_SOCKET_PATH` is set, `mimir bootstrap-inboxes` (the
  scheduler-tasks startup step) sends an RPC to the broker
  instead of writing the DB directly. Broker handler delegates to
  the same `mimir.inboxes.bootstrap_inboxes()` function. CLI
  echoes `... reconciled (via broker)` in broker mode to make the
  path visible. Direct path is preserved as the fallback for
  unconfigured deploys. This is the canary migration for the long-
  op family; Phase 2.1 migrates `ingest_epoch`, Phase 2.2 the
  backfills, etc., per the broker plan in MEMORY.md.

## [1.34.0], 2026-05-20

### Added

- `write_transaction()` now accepts a `label` argument and logs a
  WARNING when the block holds the SQLite writer lock longer than
  `WRITE_TRANSACTION_SLOW_LOG_MS` (default 1000 ms; set to 0 to
  disable). Operator-facing diagnostic for cross-process writer-
  lock contention: a slow scheduler-side write
  (`label=auto_analyze:lkml held=16234ms`) correlates 1:1 with a
  slow broker dispatch on the cache side, so an operator looking
  at the broker's slow-RPC WARNING can grep the scheduler log for
  the same time window and identify the culprit. Labels added at
  every major write entry point: `ingest_inbox:<inbox>`,
  `promote_list_address:<inbox>`, `auto_analyze:<inbox>` (now also
  wrapped in `write_transaction()` so it shows up),
  `backfill_canonicals[:<inbox>]`, `backfill_article_files`,
  `backfill_article_trailers`, `backfill_patch_series`,
  `update_mainline:maintainers`, `update_mainline:link_trailers`,
  `analyze`, plus `broker:<op>` for each broker handler. Fires on
  both COMMIT and ROLLBACK paths so failures get attributed too.

## [1.33.1], 2026-05-20

### Fixed

- Broker client truncated cache write payloads larger than the
  kernel socket-send buffer (~208 KB on Linux by default),
  causing the broker to log `malformed JSON: Unterminated
  string` and the client to receive
  `cache_set: MalformedJSON`. Hit production for every inbox
  sitemap cache_set on the 1.33.0 deploy. Root cause: the
  client used `makefile('wb', buffering=0).write(...)`, which
  delegates to `SocketIO.write`, which calls `send()` exactly
  once and **returns the number of bytes actually written**;
  for payloads exceeding the socket buffer the short-write
  count was ignored and the leftover bytes silently dropped.
  Server side was already correct (it used `sock.sendall`).
  Switched the client to the same `sock.sendall` shape, which
  loops on partial sends. Regression-pinned with a >1 MB
  payload round-trip
  (`test_client_cache_set_handles_payload_larger_than_socket_buffer`),
  which closes the test-coverage gap that let this slip past
  the 1.33.0 CI (no prior test exercised payloads above a
  handful of bytes).

## [1.33.0], 2026-05-20

### Fixed

- Broker now serves multiple client connections concurrently.
  Replaced the single-threaded
  `socketserver.UnixStreamServer` handler with a queue + worker
  pool: each accepted connection runs on its own reader thread
  that enqueues JSONL request lines onto a shared
  `queue.Queue`, and a single worker thread drains the queue,
  dispatches the RPC, and writes the reply back to the
  originating socket. Fixes the production bug where, with two
  gunicorn workers + scheduler-tasks subprocesses all holding
  persistent connections, the broker only ever served one
  client at a time; the other clients' RPCs sat unread in the
  kernel buffer and timed out at the client's 5 s socket
  timeout. Writes stay serialised at the single worker so
  in-process SQLite contention is unchanged; the queue makes
  backpressure observable too. Slow-RPC WARNING now breaks
  total elapsed into `queued + dispatch` components plus
  current `qsize`, so an operator can tell whether the broker
  is contended at the front of the queue (many clients piling
  on) or at the back (writer lock held by scheduler-side
  ingest). Plan-pinned in
  `test_server_serves_two_clients_concurrently` and
  `test_server_serves_many_clients_concurrently`.

### Added

- Broker daemon now logs a WARNING when an individual RPC takes
  longer than `BROKER_SLOW_RPC_WARN_MS` (default 100 ms; set to
  0 to disable). Useful overload signal: healthy cache writes
  commit in sub-ms, so a sustained stream of slow-RPC warnings
  indicates writer-lock contention (an admin backfill running,
  ingest mid-commit batch) or a genuinely slow operation
  (`cache_delete_for_inbox` on a huge table). Default INFO log
  level surfaces the warnings without needing `-v`; the existing
  DEBUG line that fires on every RPC also gained the elapsed
  duration for ad-hoc latency inspection.

## [1.32.3], 2026-05-20

### Fixed

- Broker client was not thread-safe, producing
  `Errno 11 Resource temporarily unavailable` storms on
  `connect /data/.broker.sock` whenever multiple threads
  shared the process-singleton (notably the scheduler-
  sidecar's `warm-cache`, which fans out across
  `min(cpu_count, 8)` `ThreadPoolExecutor` workers). Concurrent
  RPCs raced on the same socket: interleaved writes broke
  JSONL framing, the broker returned `MalformedJSON` replies,
  the client closed and reconnected, every thread piled into
  fresh connects, and the broker's Python-default listen
  backlog of 5 overflowed. Reported by the operator after
  enabling broker mode on the production deploy with
  warm-cache running.
  - Added per-`BrokerClient` `threading.Lock` wrapping every
    `_rpc` call. Concurrent threads serialize cleanly on this
    client's socket; the broker is single-threaded upstream
    so the lock doesn't reduce achievable throughput, just
    keeps framing intact and avoids connect storms.
  - Bumped `_BrokerServer.request_queue_size` from Python's
    default of 5 to 256 so transient bursts during a slow RPC
    don't surface as EAGAIN to the client even when some
    other code path opens a fresh connection.
  - Regression pinned in
    `test_client_concurrent_rpcs_from_one_singleton`: 8 threads
    each issue 20 unique `cache_set` RPCs through one shared
    client; without the lock the test fails with framing
    errors or connect-storm OSErrors.

## [1.32.2], 2026-05-19

### Fixed

- Broker daemon was silent under default verbosity: `mimir
  broker --socket PATH` called `_configure_logging(0)` which
  sets the root logger to WARNING, suppressing the broker's
  INFO-level startup / shutdown / periodic-purge lines.
  Operators couldn't tell whether the broker container was
  running. Floor at INFO regardless of `-v` so lifecycle
  events are always visible; `-v` now turns on DEBUG (which
  also logs per-RPC: leading bytes of the request line plus
  the reply ok/error flag). Same INFO floor pattern as
  gunicorn's `--access-logfile -` for the web container.

## [1.32.1], 2026-05-19

### Fixed

- Broker daemon crashed per RPC after the first idle window
  longer than the handler's selector poll interval (100 ms),
  logging `OSError: cannot read from timed out object` and
  closing the connection. Root cause: the prior handler used
  `socket.settimeout(0.1)` plus `socket.makefile`'s buffered
  `rfile.readline()`. Python's stdlib `SocketIO` sets a
  permanent `_timeout_occurred=True` flag on the first
  `socket.timeout` and every subsequent buffered read raises
  `OSError` instead of returning to the caller, which my
  `except TimeoutError` clause didn't cover. Replaced with
  `selectors.select(timeout=0.1)` for the wait plus raw
  `socket.recv` for the read, accumulating into a line buffer
  so JSONL framing stays correct without poisoning the socket
  on idle. Functional impact in 1.32.0 was modest (the client
  reconnects on each broken socket and the RPC succeeds via
  retry) but the broker log filled with exceptions and every
  cache.set after the first one on a persistent connection
  paid an extra reconnect round-trip. Regression-pinned in
  `test_client_persistent_connection_survives_idle_window`.

## [1.32.0], 2026-05-19

### Added

- **Write-broker service (Phase 1)**: new `mimir-broker` process
  owns the sole writer connection to the cache table; web tier and
  scheduler-sidecar CLI commands submit `cache.set` / `delete` /
  `delete_for_inbox` / `purge_expired` over a UNIX domain socket
  instead of opening their own DB sessions. Eliminates SQLite
  writer-lock contention between gunicorn workers and the
  scheduler-tier writers, which was the load-bearing cause of
  silently-dropped cache writes and front-page stalls. Opt-in via
  `BROKER_SOCKET_PATH=/data/.broker.sock` on the web + tasks
  containers; broker mode is off when the env var is unset
  (pre-1.32.0 direct-SQLite path). Web tier additionally honours
  `MIMIR_ROLE=web` by issuing `PRAGMA query_only=1` on every
  connection so a non-cache write path that slipped past the
  broker dispatch raises instead of competing for the lock.
  The broker also owns periodic cache-row purge via an internal
  timer thread; the scheduler's `warm-cache` no longer drives
  `purge_expired` when broker mode is on.
  - New CLI commands: `mimir broker --socket PATH` to launch the
    daemon (blocks until SIGTERM/SIGINT), and `mimir broker-ping
    --socket PATH` for the compose healthcheck.
  - New compose service `mimir-broker`. Web `depends_on` it for
    service_healthy ordering; scheduler-tasks `depends_on` it
    transitively (web also depends_on tasks, broker also
    depends_on tasks for the `/data/.migrated` migration gate).
  - Complex writers (ingest, backfill, update-mainline, admin
    inbox CRUD) stay on the scheduler sidecar with direct SQLite
    access for Phase 1. Phase 2+ (deferable) migrates them into
    the broker.
  - `READ_ONLY_DB` continues to work; broker mode subsumes its
    purpose for the web tier (a broker-mode web container is
    already read-only at the SQLite layer), so the flag is
    redundant in compose deploys that adopt broker mode.
  - Plan-pinned in `tests/test_broker/` (protocol round-trips,
    handler dispatch, server lifecycle, client reconnect across
    broker restart).

## [1.31.2], 2026-05-19

### Fixed

- Front-page hangs caused by missing per-inbox cache rows when
  `warm-cache` has fallen behind for some inboxes. `ingest_inbox`
  now runs a lazy post-ingest warm at the end of any tick that
  moved rows (new or linked > 0): calls `archive_stats`,
  `daily_volume`, and `most_active_subsystems_in_inbox` with
  `force=False`, so a present cache row returns instantly (one
  SELECT, ~ms) and only a missing or expired row triggers the
  compute + `cache.set`. Keeps the 24h `archive_stats` TTL
  property intact: a steady-state UPDATE_EVERY=300s tick does
  not re-run the multi-second COUNT(*) on every fire; only
  recovers rows warm-cache failed to refresh. No-op tick
  (moved == 0) skips the warm entirely. Best-effort; a failed
  warm logs at warning and does not crash the ingest tick.

## [1.31.1], 2026-05-19

### Fixed

- Web container no longer crashes at startup with
  `OperationalError: attempt to write a readonly database` when
  `READ_ONLY_DB=true` is set. Hotfix to v1.31.0's `READ_ONLY_DB`
  toggle: `create_app()` used to call `bootstrap_inboxes()`
  directly, so the first env-driven `INSERT ... ON CONFLICT DO
  NOTHING` against the `inboxes` table fired during Flask's
  application factory, before any request was served, and tripped
  the `PRAGMA query_only=1` safety net. Moved inbox bootstrap to
  the scheduler sidecar (new `mimir bootstrap-inboxes` CLI
  command, wired into `deploy/scheduler.sh` right after `alembic
  upgrade head` and before the `/data/.migrated` healthcheck
  sentinel is touched). Web tier is now read-only at startup,
  matching the migration-ownership rule that already governed
  `alembic upgrade head`. Idempotent; admin edits to existing
  rows are never clobbered.

## [1.31.0], 2026-05-19

### Added

- Per-subsystem triage queues on the subsystem dashboard
  (`/<inbox>/subsystem/<name>/`), closing #209. Two new ranked
  lists below the existing widgets:
  - **Needs attention**: patches with one or more review trailers
    (`Reviewed-by` / `Acked-by` / `Tested-by`) that haven't landed
    in mainline, haven't been superseded by a later same-key
    revision, and haven't been Acked by a subsystem maintainer.
    Older than `SUBSYSTEM_NEEDS_ATTENTION_DAYS` (default 14).
  - **Quiet for N+ days**: patches with no trailers and no
    replies, older than `SUBSYSTEM_QUIET_DAYS` (default 30).
  Both ordered oldest-first so the most concerning entries
  surface at the top; both hidden when empty. Backed by
  `needs_attention_patches_in_subsystem` and
  `quiet_patches_in_subsystem` in
  `mimir/subsystems_dashboard/triage.py`; pre-warmed per
  pinned-subsystem by `_warm_subsystem_dashboards`. The
  maintainer-Ack pickup signal cross-references
  `article_trailers.address_normalized` against
  `subsystem_maintainers` (M:/R: roles only); a Reviewed-by from
  a maintainer is treated as feedback, not pickup. Plan-pinned
  in tests to walk `ix_articles_date` ASC over a bounded date
  range (`SUBSYSTEM_TRIAGE_MAX_AGE_DAYS`, default 180) with no
  full scans on `articles` / `article_trailers` /
  `article_files`. ~200 ms cold on NETWORKING [GENERAL] / MM
  CORE against the prod-mirror DB, well under the issue's 1 s
  budget.
- `READ_ONLY_DB` maintenance toggle for the web container. When set
  to `true`, the process quiesces all DB writes: `cache.set` /
  `delete` / `purge_expired` / `delete_for_inbox` short-circuit to
  no-ops, and `PRAGMA query_only=1` is issued on every connection as
  a belt-and-braces safety net. Used to hand the writer lock to a
  long admin operation on the scheduler sidecar (e.g.
  `admin canonicals backfill --reprocess` on the full corpus) without
  taking the site down. The flag is intentionally not persisted; a
  normal container restart without `READ_ONLY_DB` in the env
  restores read-write. The scheduler sidecar must stay un-flagged so
  migrations / ingest / cache hygiene keep working.

### Changed

- `write_transaction()` now raises the SQLite `busy_timeout` on the
  active connection to `Settings.sqlite_busy_timeout_ms_writes`
  (default 60 s, env-tunable via `SQLITE_BUSY_TIMEOUT_MS_WRITES`)
  for the duration of the block, restoring the web-tier default
  (5 s) when the connection is returned to the pool. Closes the
  follow-up gap left by v1.30.1: BEGIN IMMEDIATE itself can still
  fail with the recoverable `SQLITE_BUSY` when another writer is
  active, and on a busy production deploy (cache-write burst
  after an `archive_stats` invalidation, every cold-miss render
  writes its computed value back) the 5 s web-tier default starves
  a concurrent backfill within seconds. Operators no longer need
  to remember `SQLITE_BUSY_TIMEOUT_MS=60000` on the backfill
  command line; the helper does the right thing automatically.
  Web-tier request handlers keep the short timeout (the short
  budget there is intentional, a stuck request shouldn't hang for
  a minute).

## [1.30.1], 2026-05-18

### Fixed

- Long-running CLI write workloads (`admin canonicals backfill`,
  the `backfill-article-*` family, `ingest_inbox`/`update`, the
  `update-mainline` MAINTAINERS reparse + Link-trailer walk) no
  longer crash with
  `OperationalError("database is locked")` on a busy production
  deploy. Diagnosed on coruscant during a `canonicals backfill
  --reprocess` pass that consistently failed within a few seconds
  even with the scheduler paused and `SQLITE_BUSY_TIMEOUT_MS`
  raised to 10 minutes: the error wasn't the timeout-retryable
  `SQLITE_BUSY` but `SQLITE_BUSY_SNAPSHOT`, which fires when a
  transaction that started as a *reader* tries to upgrade to a
  *writer* and another connection committed in between. Snapshot
  upgrade is non-retryable via `busy_timeout` regardless of how
  patient you set it. The gunicorn-side `cache.set` writes
  (every cold-miss page render writes back its computed value)
  were the concurrent committers, so any backfill that read an
  article batch and then tried to write its updates would
  collide. New `mimir.extensions.write_transaction()` context
  manager opts the wrapped block into `BEGIN IMMEDIATE`, which
  acquires the writer lock at transaction start, so the
  read-then-write upgrade can't happen and concurrent writers
  queue politely via `busy_timeout`. Applied to every long-
  running write path; read-only paths (web routes, cache reads)
  keep the default deferred BEGIN, so they don't serialise on
  the writer lock.

## [1.30.0], 2026-05-18

### Added

- Scheduler sidecar honours `/data/.scheduler-paused` as an ad-hoc
  pause sentinel. `touch /data/.scheduler-paused` quiesces the
  loop (no warm-cache / update / update-mainline / analyze /
  vacuum firings) within ~10s; `rm /data/.scheduler-paused`
  resumes. Used during operator maintenance (e.g.
  `admin canonicals backfill`, manual SQL, `reindex` over a large
  epoch) where scheduler write contention would extend the
  ad-hoc work. One log line on each pause/resume transition (not
  per tick). In-flight tasks finish before the pause takes
  effect; the cadence isn't reset, tasks that became due during
  the pause fire on the next tick after resume.

## [1.29.0], 2026-05-18

### Changed

- Canonical-inbox resolution now demotes lkml (and any inbox in the
  new `Settings.canonical_demoted_inboxes` env, default `["lkml"]`)
  to a fallback tier. A cross-post that lands on a topical list +
  lkml canonicalises to the topical list, even when lkml appears
  first in the message's To/Cc walk. Reflects the convention that
  lkml is a firehose CC and the topical list is the conversational
  home, matches Google's observed canonical pick on prod
  cross-posts, and consolidates link equity on the page where
  review actually happens. The render-time alphabetical fallback
  (`canonical_inbox_id IS NULL`) gets the same demoted-to-back
  ordering for consistency. Re-run
  `mimir admin canonicals backfill --reprocess` after deploy to
  rewrite existing rows; the backfill is idempotent.

### Fixed

- Front-page inbox cards no longer stick on "not yet ingested"
  for the rest of the 24h `archive_stats` TTL after a freshly-added
  inbox finishes its first ingest. The race was: between
  `admin inbox add <name>` and the first `update`, the
  scheduler's `warm-cache` tick wrote `archive_stats:<name>` with
  `total=0`, and the subsequent ingest didn't invalidate it; the
  TTL refresh-window logic in `warm-cache` then preserved the
  stale row for ~24h. `ingest_inbox` now calls
  `cache.delete_for_inbox(name)` exactly on the empty-to-non-empty
  transition (`Inbox.last_article_date` was NULL at the start of
  the run AND ingest landed at least one `new`/`linked` row), so
  steady-state ingests of established inboxes don't churn the
  cache.

### Added

- Scheduler sidecar now runs `update-mainline` on a 10-minute
  cadence (env-tunable via `UPDATE_MAINLINE_EVERY`), alongside the
  existing `warm-cache`/`update`/`analyze`/`vacuum` knobs. Previously
  the kernel-tree pull and MAINTAINERS reparse had to be invoked
  manually (`podman exec mimir-tasks mimir update-mainline`), so
  the maintainer-derived half of the From-line allowlist and the
  per-subsystem dashboards drifted from upstream between manual
  runs. The task no-ops cheaply when mainline HEAD hasn't moved
  (the reparse short-circuits on unchanged `state.last_commit_sha`
  and the Link-trailer walk is incremental), so a 10-minute
  cadence is a per-tick `git fetch` + SHA compare at steady
  state. Sentinel: `/data/.last_update_mainline`.

## [1.28.2], 2026-05-18

### Fixed

- `parse_message` no longer drops messages that carry an empty
  first `Message-Id:` header followed by a real `Message-ID: <...>`
  further down. The naive first-match in `_raw_header` returned
  the empty string and the parser raised "message has no
  Message-ID", silently losing the message at ingest. Surfaced
  on a reindex of alsa-devel where Mark Brown's `Applied "..."`
  auto-reply bot emits exactly this shape; 116 commits on the
  `0.git` epoch were affected. `_raw_header` now picks the first
  non-empty matching header (strict improvement: same behaviour
  for the modal single-header case, and `In-Reply-To` /
  `References` only change when their first occurrence is
  empty). Re-run `mimir reindex alsa-devel 0.git` after deploy
  to recover the missed articles, `parse_failures` rows clear
  themselves on successful re-parse.

### Changed

- Ingest now logs a parse failure at `DEBUG` instead of `WARNING`
  when the same commit is already in `parse_failures` from a
  prior run. First-time failures still log `WARNING` (real new
  event). A reindex pass over a long archive with a stable set
  of untriagable blobs (RFC 5322 violators, oversized payloads)
  no longer floods the journal with one WARNING per known-bad
  commit per run.

## [1.28.1], 2026-05-18

### Fixed

- `parse_message` no longer drops the body when the message
  declares a charset Python's codec registry can't resolve (RFC
  1428's `unknown-8bit`, malformed encoded-word charsets, etc.).
  Previously the `LookupError`/`UnicodeDecodeError` catch on
  `body_part.get_content()` silently set `body = None` and the
  message rendered as `(no body)` even though the git blob held
  real text. Now falls back to
  `body_part.get_payload(decode=True).decode("latin-1", errors="replace")`,
  RFC 1428's recommended interpretation, latin-1 is bijective on
  bytes so high-bit content shows as mojibake but structure
  (ASCII tokens, addresses, patch markers) survives. Symmetric
  with the attachment-side recovery introduced in PR #258 / #262.
- `parse_message` now keeps leaf attachments whose declared
  Content-Type IS handled by the stdlib's content manager (e.g.
  `text/plain`) but whose declared charset isn't in Python's codec
  registry (RFC 1428's `unknown-8bit`, malformed encoded-word
  charsets, etc.). PR #258's catch in `_attachment_bytes` covered
  only `KeyError` (the content-type-registry miss); `LookupError`
  from a `codecs.lookup(charset)` failure on the text-content path
  is a *sibling* of `KeyError` in the stdlib's lookup hierarchy,
  not the parent, so attachments like `r8169-getstats.patch` and
  `putty.log` from older list archives kept getting dropped.
  Catch widened to `(LookupError, UnicodeError)`; same fallback to
  raw transfer-decoded payload.
- `_decode_rfc2047` now logs the fallback path at DEBUG instead of
  WARNING. The fallback is the canonical handling for buggy-mailer
  encoded-words (`=?UNKNOWN?...`, `=?unknown-8bit?...`, whitespace
  charset names, single-letter charsets) and the rendered subject /
  author already carries the verbatim `=?UNKNOWN?B?...?=` string as
  the "broken sender mailer" cue. On multi-list ingest the WARN
  volume swamped real signal.

## [1.28.0], 2026-05-18

### Added

- Message bodies linking to `lore.kernel.org/<slug>/<msgid>/...` now
  surface a trailing ` (local)` link routed to the canonical mimir
  URL when mimir has the referenced message indexed in any inbox.
  The lore URL itself is preserved (add, don't replace), readers
  can stay on-site without losing the external reference. Resolved
  globally (cross-inbox), routed via canonical-inbox just like the
  bare-Message-ID redirect at `/m/<id>`. The DCO-trailer renderer
  applies the same suffix when a trailer line carries a lore URL.

### Fixed

- `parse_message` no longer emits a flood of
  `dropping attachment ... (content-type 'multipart/mixed'): KeyError(...)`
  warnings when a message's non-body branch is itself a multipart
  wrapper (e.g. `multipart/signed` alongside `multipart/alternative`).
  Wrappers are containers, not attachments; skip them outright
  rather than round-trip through a KeyError-then-drop path. Pure
  noise reduction, no real attachment was being lost.
- `parse_message` now keeps leaf attachments whose Content-Type is
  unrecognized by the stdlib's content manager (e.g.
  `chemical/x-mopac-input` carrying an `hcidump.dat`, observed in
  the wild on `linux-bluetooth`). Previously a `KeyError` from
  `EmailMessage.get_content()` caused the attachment to be silently
  dropped with a warning; now we fall back to the raw transfer-
  decoded payload (base64/quoted-printable undone, bytes preserved
  verbatim) for any content-type the registry doesn't recognize.

## [1.27.0], 2026-05-18

### Changed

- JSON-LD `Person.email` and Atom `<author><email>` now ride along
  on message metadata for senders in the allowlist union
  (`Settings.email_allowlist` + MAINTAINERS-derived addresses),
  mirroring exactly what `_safe_from_filter` already does on the
  visible HTML side. Non-allowlisted senders' addresses stay
  redacted across both metadata and HTML, unchanged. Closes the
  prior under-attribution gap where allowlisted maintainers' email
  was on the rendered page but absent from machine-readable
  surfaces. The earlier display-name-only-everywhere posture
  (2026-05-12 review) is superseded; see CONTEXT.md "Redaction is
  a display-time decision".

## [1.26.0], 2026-05-17

### Changed

- `mimir admin inbox add <name>` now defaults `--mirror-path` to
  `Inboxes/<name>/git` and `--upstream-url` to
  `https://lore.kernel.org/<name>`, matching the conventional
  lore.kernel.org public-inbox layout (and the shape already used
  by `Settings.inboxes`). Both flags remain available to override
  either side independently. The command also echoes the resolved
  `mirror_path` / `upstream_url` on success so the operator sees
  exactly what got stored.

### Security

- SSRF hardening on the three operator-supplied outbound URL
  knobs (`Inbox.upstream_url`, `Settings.mainline_tree_url`,
  `Settings.indexnow_endpoint`). A new shared
  `validate_outbound_url` (in `mimir/_outbound.py`) rejects any
  IP literal in loopback (`127.0.0.0/8`, `::1`), link-local
  (`169.254.0.0/16` incl. cloud-metadata `169.254.169.254`,
  `fe80::/10`), RFC 1918 (`10/8`, `172.16/12`, `192.168/16`),
  IPv6 ULA (`fc00::/7`), unspecified / multicast / reserved,
  plus the `localhost` hostname. IPv4-mapped IPv6 addresses
  (`::ffff:127.0.0.1`) are unwrapped before the check so the
  IPv4 deny list isn't trivially bypassed. Scheme allowlist is
  `https` only (previously `mainline_tree_url` and
  `indexnow_endpoint` had no validator at all, accepting
  `http://`, `file://`, `git://`). Pydantic `field_validator`s
  on the two `Settings` fields and `InboxConfig.upstream_url`
  fail fast at config-load; `mimir.inboxes.validate_upstream_url`
  delegates to the shared helper for the admin-CLI surface.
- The two `urlopen` outbound call sites (manifest fetch in
  `mimir/sync.py`, IndexNow POST in `mimir/indexnow.py`) now go
  through a shared `OUTBOUND_OPENER` whose `NoRedirectHandler`
  refuses to follow any 3xx. The stdlib default follows up to
  10 redirects across hosts and schemes with no per-target
  inspection; a compromised upstream could 302 fetches into
  internal-only URLs, and for the IndexNow POST the same
  redirect path would exfiltrate the request body (carrying the
  operator's IndexNow key) to attacker hosts. Known limitation,
  not addressed: DNS rebinding (host resolves to an allowed IP
  at validation and to a denied IP at fetch). (#250)

## [1.25.1], 2026-05-17

### Fixed

- Patch-series detection silently dropped zero-padded position
  shapes (`[PATCH v3 00/27]`, `[PATCH v3 01/27]`, ...) produced by
  `git format-patch --numbered` on series with >=10 patches. The
  cover-letter discriminator anchored on `\b0/` (single zero only)
  and the in-series matcher on `\b([1-9]\d*)` (first digit
  non-zero), so any series ingested with column-aligned `NN/MM`
  positions lost both its cover-letter row and every in-series
  patch row. User-visible effect: a v3 cover page rendered without
  the "previous revisions" timeline, and the inter-revision diff
  surface had no positions to compare. The Rust HRT series surfaced
  this on lkml. Fix is two single-character regex relaxations
  (`0+` on the cover side, `0*` prefix on the matcher side); a
  `mimir backfill-patch-series` pass after deploy reindexes the
  affected articles. (#247)

## [1.25.0], 2026-05-17

### Added

- Branded 4xx/5xx error pages. Werkzeug's default plaintext error
  bodies are replaced with `mimir/templates/error.html` extending
  `base.html`, so 404 / 410 / 500 responses now carry the site
  shell (nav, footer, favicon, kbd-help dialog) and the same
  response headers as every other route. Error pages emit
  `<meta name="robots" content="noindex">` and skip the
  `<link rel="canonical">` so crawlers don't index typo URLs or
  treat the error URL as authoritative. (#237)

### Changed

- Page CSS now ships as a single external stylesheet at
  `/static/css/mimir.css` instead of inline `<style>` blocks in
  `base.html`, `index.html`, and `message.html`. Browsers cache
  the sheet across pages (subject to the existing
  `SEND_FILE_MAX_AGE_DEFAULT = 86400` 1-day window); a `?v=`
  query string keyed to `mimir.__version__` busts the cache on
  every release. (#228)
- Dependency refresh: `click 8.3.3 -> 8.4.0`, `ruff 0.15.12 ->
  0.15.13`. Both are minor / patch bumps that pyproject.toml's
  caret constraints already accept; lock-file only. (#236)

### Fixed

- `/readyz` no longer leaks the SQLAlchemy / driver exception
  repr in the 503 body when the DB is unreachable. Connection-
  string fragments, driver type, and any embedded credential leak
  in the URL were previously visible to any unauthenticated
  probe; the body is now a fixed `db unreachable` string and the
  exception goes to the structured access log via
  `logger.exception(...)`. (#233)

### Security

- CSP `style-src` no longer carries `'unsafe-inline'`. Every
  remaining per-element `style="..."` attribute (thread-tree
  depth indent, year-archive month tiles, patch-state aside,
  keyboard-help dialog, subsystem path lists, sparkline SVGs,
  body-text block) moved to a CSS class in `mimir.css`. The
  thread-tree depth case uses a finite `data-depth="N"` ladder
  enumerated 0..20 in the stylesheet; the template clamps deeper
  threads to 20. Pygments output on the attachment-preview route
  switched from `noclasses=True` to `noclasses=False` so token
  theming comes from the existing `.highlight .X` rules instead
  of inline `style="color:..."` per span. A future regression
  that re-introduces inline styles now fails CSP and the page
  refuses to render the offending element, instead of silently
  widening the XSS blast radius. (#230)
- CSP `script-src` pins the specific htmx version path
  (`https://unpkg.com/htmx.org@1.9.12/`) instead of the bare
  `https://unpkg.com` origin. An htmx bump in `base.html` must
  update the CSP entry in lockstep; the bare-origin form would
  have allowed any unpkg package or version to load. (#230)
- Added `Permissions-Policy` response header denying every
  powerful feature mimir doesn't use (camera, microphone,
  geolocation, payment, USB, MIDI, magnetometer, accelerometer,
  and the broader set, with empty allowlists `()`). Caps what an
  injected `<iframe>` / `<embed>` could activate under a future
  XSS-gated bug. (#230)
- HSTS now carries the `preload` directive. The site is
  HTTPS-only behind Caddy + Tailscale Funnel, so opting into the
  browser-bundled HSTS preload list (after submission via
  hstspreload.org) is consistent with the current posture. The
  directive alone doesn't auto-submit; it signals readiness.
  Removing it would walk back the security ratchet without an
  explicit code signal. (#230)
- CI workflow's `GITHUB_TOKEN` is now scoped to `contents: read`
  at workflow level (the docker job's `packages: write` override
  for GHCR push still wins). Narrows the blast radius if a
  workflow step is ever compromised. (#233)

## [1.24.0], 2026-05-17

### Changed

- Footer now links "mimir" to its source repository and credits
  the author with a `rel="me"` link to the author's personal site.
- `<meta name="generator">` now carries the running version
  (`mimir X.Y.Z`) instead of a bare `mimir`.

## [1.23.0], 2026-05-17

### Added

- Inline-rendered patches now carry per-hunk and per-line anchor
  IDs so URL fragments like `/<inbox>/.../<id>#h-2-L15` jump to
  line 15 of hunk 2. Each hunk wraps in
  `<div id="h-N" class="hunk">`; each line within carries
  `id="h-N-LM"` (1-indexed, including the `@@` header itself as
  line 1). Reviewers can deep-link to specific lines of a patch
  from issue trackers, Slack, IRC, etc. Anchors are suppressed on
  diffs nested inside quote blocks (the "quoted hunk" reply
  pattern) to avoid `h-N` collisions on pages where both render.
  (#211)
- Patch context, add, and remove lines pick up per-language
  Pygments highlighting overlaid on the existing add/remove
  prefix colouring. The lexer is detected from each
  `+++ b/<path>` line and stays active until the next `+++`
  switch; multi-file patches transition lexer on each new file.
  Unknown extensions, `/dev/null` (file-deletion targets), and
  binary patches fall back to `TextLexer` cleanly. (#211)
- New `mimir` shell command (Poetry console script) as a first-class
  CLI entry point. `mimir ingest`, `mimir backfill-patch-series`,
  `mimir admin inbox list` etc. work the same as
  `flask --app mimir <cmd>`; both invocations share the underlying
  Click commands via Flask's `FlaskGroup` discovery, so no operator
  retraining or migration window is needed. The scheduler sidecar
  (`deploy/scheduler.sh`) and the systemd one-shot units
  (`deploy/systemd/mimir-{analyze,vacuum,warm-cache}.service`)
  switch to the shorter form; the longer `flask --app mimir` form
  stays available indefinitely. (#221)

## [1.22.0], 2026-05-17

### Added

- New column `articles.patch_series_position` records each
  article's position within its patch series (NULL = not a series
  patch; 0 = cover letter; 1+ = in-series patch position from the
  `M` of `[PATCH M/T]`). Ingest writes it from the subject parser
  on every fresh article; in-series patches additionally inherit
  `patch_series_key + patch_series_version` from their thread
  parent's cover letter when present. `flask --app mimir
  backfill-patch-series` extended to handle in-series patches via
  the same thread-parent walk, with new `in_series_indexed` /
  `in_series_orphan` buckets in the output. The
  `/<inbox>/series/<key>/diff` route now resolves both sides via
  an indexed `(key, version, position)` lookup, falling back to
  the per-render heuristic resolver from #210 only when a side is
  awaiting backfill. The state card's "Series revisions" row now
  renders on `[PATCH N/M]` message pages too (previously cover-
  letter only), with a same-position filter so the timeline shows
  every revision of THIS patch instead of every patch in every
  revision; `[diff vs current]` links carry `pos=N` accordingly.
  (#212)

### Fixed

- Front-page "Last activity" string per inbox card no longer lags
  behind ingest by up to 24 hours. The value previously rode the
  same cache row as `archive_stats`'s `COUNT(*)` (24 h TTL,
  justified by the ~6 s COUNT pass on a 6M-row inbox), so a fresh
  ingest landed but the dashboard stayed pinned to whatever
  `MAX(date)` was when the cache was last refreshed. Materialised
  `Inbox.last_article_date` (bumped on every successful ingest
  commit, including cross-post links) and made `archive_stats`
  overlay it on the cached row at read time. Schema migration adds
  the column and backfills existing inboxes via correlated
  `MAX(a.date)` per row. (#216)

### Changed

- Message pages on patch articles now render a consolidated
  per-patch state card at the top of the body, replacing the
  previous standalone "Applied as" line and "Patch series"
  sidebar. The card has four rows, each rendered only when it has
  data: **Trailers** (per-role tally across `Reviewed-by`,
  `Acked-by`, `Tested-by`, `Reported-by`, `Suggested-by`,
  `Co-developed-by`, `Reported-and-tested-by`, with a
  `(N maintainer)` chip marking the subset attested by an
  M:/R: address on a subsystem this patch touches);
  **Landed** (mainline-commit landings via `Link:`-trailer
  reverse lookup, same surface as the old "Applied as" aside);
  **Series revisions** (cover-letter timeline with
  `[diff vs current]` links per non-current revision, carried
  over from the inter-revision diff route added under #210);
  **Activity** (days since the last reply in the thread). The
  card is gated on the subject reading as `[PATCH …]` so prose
  and `[GIT PULL]` / `[ANNOUNCE]` brackets get no card at all.
  Result round-trips through the existing 5-min cache so the
  render stays cheap on repeated views.
- Message page (`/<inbox>/<year>/<month>/<id>`) now uses ETag-based
  conditional revalidation instead of a 60-second `max-age` window.
  The route emits an ETag computed from `(article.id,
  mimir.__version__, max(thread node date), HX-Request flag)` and
  returns `304 Not Modified` when `If-None-Match` matches. The
  Cache-Control header flips from `public, max-age=60` to
  `public, no-cache`, which directs browsers and edges to always
  revalidate. Matched ETags resolve as a tiny 304 (no body), so the
  bandwidth cost is small; the within-window stale-after-deploy
  problem (a code change leaving cached pages mis-rendered up to a
  minute after release) is eliminated entirely. The thread walk
  moved before the body fetch so 304 responses skip the git-mirror
  read and the template render. HTMX intra-thread swaps get a
  distinct ETag so browsers don't confuse the partial response with
  the full page.

### Added

- New route `/<inbox>/series/<patch_series_key>/diff?from=<vN>&to=<vM>&pos=<pos>`
  surfaces the diff between two revisions of a patch series. `pos=cover`
  diffs the cover-letter bodies (changelog evolution); `pos=N` diffs the
  N-th in-series patch's body across revisions, surfacing both commit-
  message and patch-hunk changes in one view. The cover-letter sidebar
  on `[PATCH 0/N]` message pages gains a `[diff vs current]` link next
  to each non-current revision pointing at the new route. Scope is
  cover-letter+request-time-resolved-in-series-patches: in-series
  patches don't have `patch_series_key` set today, so the resolver
  walks each cover letter's thread children at request time and matches
  positions across revisions by canonical-subject equality with file-
  overlap fallback. Refuses to guess on ambiguous matches (returns a
  "couldn't pick" 404 rather than picking wrong on a review surface).
  Diffs cached 24h, source emails being immutable in the public-inbox
  mirror. Follow-up (#212) will persist `patch_series_position` to
  in-series patches, simplifying the resolver into an indexed lookup.

### Fixed

- Cover-letter patch-series sidebar (`/<inbox>/.../msg/<id>` on a
  `[PATCH 0/N]` view) no longer lazy-loads the inbox row for each
  cross-post inbox the series has touched. The handler eager-loads
  `Article.lists` but the chain stopped there; per-revision
  `al.inbox.name` traversal fell back to lazy fetches, deduped by
  the identity map to one query per distinct inbox above the
  eager-load. Chained the selectinload through `ArticleList.inbox`
  so the worst case is zero extra round-trips. Regression test pins
  that no `WHERE inboxes.id = ?` (per-id lazy form) fires during a
  cross-posted series render.

## [1.21.3] - 2026-05-16

### Fixed

- Scheduled `ANALYZE` and `VACUUM` in `deploy/scheduler.sh` no longer
  reset their cadence clock on every sidecar restart. The previous
  shape initialised `last_analyze`/`last_vacuum` to container start
  time, so a release rollover (or any restart) at a cadence shorter
  than the task's interval pushed the next firing out by another
  full interval. With recent release cadence the daily ANALYZE had
  effectively never run since the `article_files` / `article_trailers`
  indexes were added; `sqlite_stat1` on the prod corpus had zero
  entries for either table, leaving the planner blind for any query
  shape that depended on those indexes for cost estimation (#202).
  Each task's last-run timestamp is now persisted to
  `/data/.last_<task>` and read off the sentinel mtime at boot, so
  the cadence intent survives restarts. Sentinels are only touched
  on successful runs so a transient failure doesn't push the next
  retry out by a full cadence.
- `deploy/scheduler.sh` now runs `ANALYZE` immediately after
  `alembic upgrade head`, before touching the `/data/.migrated`
  healthcheck sentinel. Any new index introduced by the
  just-applied migration starts life with planner stats instead of
  being invisible to the optimiser until the next scheduled
  ANALYZE pass (or, prior to the scheduling fix above, never).

## [1.21.2] - 2026-05-16

### Added

- `warm-cache` now pre-warms the per-reviewer pages each pre-warmed
  per-subsystem dashboard surfaces. The dashboard's "Active reviewers"
  list links to `/<inbox>/reviewer/<address>`; previously that page
  paid a cold-miss on first click. The warm pass collects addresses
  from `active_reviewers_in_subsystem` across the top-N most-active
  subsystems, dedups (Greg KH, david@kernel.org, etc. show up across
  many subsystems), and warms `articles_reviewed_by` for each. TTL-
  aware refresh window is already in scope from the parent call, so
  this composes with the cron cadence cleanly. Companion to the
  `articles_reviewed_by` query rewrite below.

### Fixed

- Per-subsystem dashboard (`/<inbox>/subsystem/<name>/`) cold-miss
  latency: the shared `_subsystem_path_filter_sql` builder (used by
  `recent_articles_in_subsystem`, `daily_volume_in_subsystem`,
  `active_threads_in_subsystem`, `active_reviewers_in_subsystem`) no
  longer emits `path LIKE :prefix ESCAPE '\'` for directory-prefix
  globs. SQLite disables its LIKE-to-range-scan optimisation when
  `ESCAPE` is present, so every prefix branch fell back to a full
  scan of `article_files` (7M rows on prod); on `lkml` with
  NETWORKING [GENERAL] that produced ~10 s cold misses for
  `recent_articles_in_subsystem` and ~9.5 s for
  `active_reviewers_in_subsystem`. Replaced with UNION-of-seeks
  shaped as `path >= lo AND path < hi` per branch, each independently
  sargable against `ix_article_files_path`. Cold misses drop ~10-25×;
  warmer subsystems collapse to sub-100 ms. The literal `_` in
  globs like `arch/x86_64/` is handled correctly by the range
  comparison (no escape machinery needed). `recent_articles_in_subsystem`
  also drops its overfetch + Python X-filter pass since the SQL-side
  X: predicate has the same per-row semantics. Plan pinned in
  `test_subsystem_path_filter_uses_index_seeks`.
- Per-reviewer page (`/<inbox>/reviewer/<address>`) cold-miss latency:
  `articles_reviewed_by` no longer JOINs against an unfiltered
  MATERIALIZE'd derived table to compute the canonical-NULL fallback
  inbox name. The old shape scanned every `article_lists` row in the
  archive (millions) just to provide `MIN(inbox.name)` per article;
  on the prod corpus that blew past gunicorn's worker timeout for
  prolific reviewers (e.g. `david@kernel.org` on `linux-mm`).
  Replaced with a correlated subquery inside the COALESCE that fires
  only when `canon.name` is NULL and only for the (≤100) result
  rows. Same alphabetical-first fallback as before; the cache TTL is
  unchanged. Verified via `EXPLAIN QUERY PLAN`; pinned in
  `test_articles_reviewed_by_plan_drops_materialize`. External
  report 2026-05-16.

## [1.21.1] - 2026-05-16

### Security

- `/<inbox>/subsystem/<name>/`: control bytes in `<name>` (NUL,
  CR, LF, tab, every C0/C1 byte) now 404 at the URL boundary
  rather than being percent-encoded into the case-correction
  Location header. Also: the route now resolves the inbox via
  `_get_inbox_or_404` before the lowercase-correction 301, so a
  request for `/<bogus>/subsystem/UPPER/` 404s directly instead
  of wasting a 301 hop on the case fix first.
- CLI input validation at two boundaries:
  - `reindex` rejects EPOCH arguments that don't match
    `<N>.git` before joining onto `inbox.mirror_path`. Catches
    typos like `0` (missing `.git`) and refuses traversal
    shapes like `../../etc`.
  - `dev-seed-thread --inbox <name>` validates the name against
    the admin service's slug regex. The name flows into both a
    filesystem path and the synthesised RFC 5322 `To:` header
    bytes, so CR/LF in the value would inject a second header
    line. Local-dev-only command, but the cheap guard is worth it.
- Web tier: defense-in-depth response headers (CSP,
  X-Frame-Options, X-Content-Type-Options, Referrer-Policy,
  X-Request-Id), Cache-Control, and the structured access log
  now fire on URLs that don't match any route. The hooks moved
  from blueprint scope (`@bp_web.before_request` /
  `@bp_web.after_request`) to app scope (`before_app_request` /
  `after_app_request`); previously, Flask's built-in 404 for
  unmatched paths bypassed all of them.
- `admin inbox remove --remove-inbox-data`: parent-directory
  promotion is now gated on the parent's basename equalling the
  inbox name. Previously, any `mirror_path` ending in a `git/`
  segment (e.g. an operator-supplied `/some/dir/git`) would have
  the parent `rm -rf`'d along with the mirror. The audit flagged
  this as the worst data-loss vector in the codebase. Now only
  the documented `<root>/<name>/git` layout triggers promotion;
  every other shape removes the literal `mirror_path` only. The
  resolved target is logged at WARNING level before deletion.
- `sync`: enforce wall-clock timeouts on the `manifest.js.gz`
  fetch (60 s) and on `git clone` (30 min) / `git fetch` (10 min),
  plus a 16 MiB cap on the manifest body. A hostile or misbehaving
  upstream can no longer stall the scheduler tick indefinitely or
  OOM the ingest sidecar via a giant response. `sync_epochs`
  catches `subprocess.SubprocessError` so a timeout on one epoch
  surfaces in `SyncResult.failed` and the tick continues.
### Fixed

- Front page (`/`): `<title>` now follows the established
  `<page-specific> | <site>` pattern as
  `indexed mailing list archives | ratatoskr.run` instead of just
  the site name. Bare site name was too short to be useful in
  SERPs and didn't tell crawlers / shared-link previews what the
  page is about. Cascades through `og:title` and `twitter:title`
  via the captured-block plumbing in `base.html`. External review
  2026-05-16.
- Front page (`/`): the Ratatoskr hero image now carries a
  substantive `alt` (`Ratatoskr, the messenger squirrel of Norse
  mythology`) instead of the previous empty alt. The squirrel is
  the brand identity beside the wordmark, not pure decoration;
  the prior rationale (rely on `og:image:alt` + footer credit)
  doesn't help, og:image:alt only reaches link-card crawlers and
  the footer credit covers attribution, not what the image
  depicts. External review 2026-05-16.
- `daily_volume` and `this_day_in_history` now derive 'today' from
  `datetime.now(timezone.utc).date()` instead of `date.today()`.
  `Article.date` stores public-inbox commit times in UTC; using
  the local date slid the window by the server's UTC offset (on
  Coruscant: CEST = 2 hours), slipping edge messages in/out
  around UTC midnight. The `this_day_in_history` cache key was
  also keyed on the local date while the SQL window was UTC, so
  the same request hit a stale key inside the offset window. The
  result is visible on the landing-page daily-volume sparkline
  and the "this day, 5 years ago" tile.
- Patch-metadata backfills (`backfill-article-files`,
  `backfill-article-trailers`) now read the body via
  `article.canonical_inbox` before falling back to
  `article.lists[0]`. The old behaviour was order-dependent on the
  SQLA loader: which mirror got read for a cross-posted article
  was non-deterministic across two runs, so on a partial-mirror
  host (one inbox available, the other not) the backfill could
  flip between "indexed" and "skipped" between ticks. Falling
  back to `lists[0]` only when canonical is NULL matches the
  render-time canonical-inbox rule. The shared walker
  (`mimir._backfill.walk_articles`) now eager-loads
  `Article.canonical_inbox` alongside `Article.lists` so the
  per-row decision doesn't N+1.
- `most_active_subsystems_global` now propagates `force=True`
  through to the per-inbox `_most_active_subsystems_in_inbox_full`
  call inside its `compute()` closure. Previously the outer cache
  wrap bypassed correctly but the inner per-inbox cache silently
  read stale rows, so a `warm-cache --force` recomputed the global
  aggregator off whatever the per-inbox caches happened to hold.
- `search_articles` cache key now case-folds the query so `Foo`
  and `foo` share one cache row instead of writing distinct
  rows for each casing. SQLite `ilike()` is case-insensitive so
  the underlying SQL would return identical results either way;
  the per-casing cache rows just wasted space and made cache
  hits less likely for the next visitor's query.
- `mimir.cache.delete` and `cache.delete_for_inbox` now swallow
  `OperationalError("database is locked")` and log a warning,
  matching `cache.set`'s best-effort posture. Admin CRUD callers
  (inbox rename / delete) would otherwise 500 on a successfully-
  completed DB change because the cache invalidation lost the
  lock race against a long-running VACUUM. Cached values still
  age out via TTL, so a missed invalidation is recoverable
  without operator intervention.
- `mimir.parser`: `In-Reply-To` headers carrying multiple
  msg-ids (broken senders sometimes emit `<a@x> <b@y>`) now
  resolve to the first msg-id rather than being stored as the
  literal `a@x> <b@y` string that never joined to any real
  Message-ID. `References:` and `In-Reply-To:` both also strip
  RFC 5322 CFWS comments `(...)` before splitting, so
  `<a@x> (comment) <b@x>` extracts `["a@x", "b@x"]` instead of
  surfacing the comment text as a junk reference.
- `_daily_view` and `threads_since_view` now compare `Article.date`
  against `datetime` bind parameters rather than
  `start.strftime(...)` / `end.strftime(...)` strings. SQLite is
  lax today, but the strftime form drops tz info on a tz-aware UTC
  column and is brittle on SQLAlchemy 2.x typing; the helper layer
  (`mimir.dashboard`) already uses the datetime form, so this just
  brings the route layer in line.
- `mimir.store._read_blob`: context-manage the dulwich `Repo`
  and surface `KeyError` from a stale commit_sha / GC'd blob as
  `MessageNotFound`. Previously the `Repo` instance kept packfile
  file descriptors open until GC (every message-page render
  reopened the repo, so the FD count grew over time), and a
  real-but-stale `article_lists.commit_sha` row would bubble out
  as a `KeyError` 500 instead of the 404 every caller already
  handles via `MessageNotFound`. Web / CLI / ingest call sites
  recover transparently.
- Canonical-inbox resolution and the off-list-parent hint now
  read `To:` / `Cc:` headers case-insensitively. RFC 5322 field
  names are case-insensitive and `mimir.parser` preserves the
  wire casing; some ML re-mailers downcase headers, so a strict
  `headers.get("To")` silently returned `None` and dropped the
  list addresses on the floor. Both `extract_list_addresses`
  callers (canonical-inbox pinning at ingest and the off-list
  list-host hint on the message page) recover transparently.
- `active_threads` decay score now clamps the recency exponent at
  zero. `pow(0.5, julianday('now') - julianday(date))` blows up to
  astronomically large values when `date` is in the future, letting
  a single mis-ingested or typoed row dominate the ranking. The
  clamp (`MAX(diff, 0)`) caps a future-dated row's contribution at
  `pow(0.5, 0) = 1.0`. `articles.date` is the public-inbox commit
  time per CONTEXT.md so future dates shouldn't arise, but the
  defensive clamp is the right shape for the silent-bug surface
  the audit flagged.

## [1.21.0], 2026-05-15

Per-subsystem dashboard latency pass. A real-world cold load on
`/linux-devicetree/subsystem/open firmware and flattened device
tree bindings/` was clocking ~10 s. Three reasons stacked up:
`recent_articles_in_subsystem` (the article_files × article_lists
× articles join with one OR per F: glob and a Python X: pass) was
the only one of the four dashboard helpers without a cache wrap;
the two trailer / threads helpers ran on a 5-min TTL that fit the
front-page real-time feel but was overkill for a per-subsystem
page; and the top-N most active subsystems weren't pre-warmed at
all.

This release caches the missing helper, raises the two short TTLs
to 1 h to match the other dashboard surfaces, and warms the top-20
most active subsystems per inbox so steady-state visitors land on
warmed cache. Long-tail subsystems (not in any inbox's top-20)
still eat a single cold load per hour; subsequent visitors in
that hour get the cached payload.

### Added

- `recent_articles_in_subsystem` is now cache-backed (1h TTL,
  matching the other per-subsystem dashboard helpers). Previously
  uncached: every cold subsystem-dashboard hit re-ran the
  article_files × article_lists × articles join with one OR clause
  per F: glob plus a Python X: filter pass, which on a busy
  subsystem like "open firmware and flattened device tree
  bindings" added ~10 s to the cold load.
- `warm-cache` now pre-warms the top-20 most active subsystems
  per inbox across all four per-subsystem dashboard helpers
  (`recent_articles_in_subsystem`, `active_threads_in_subsystem`,
  `daily_volume_in_subsystem`, `active_reviewers_in_subsystem`).
  Reuses the already-cached `most_active_subsystems_in_inbox`
  ranked list. Long-tail subsystems (not in any inbox's top-20)
  still eat one cold load per hour; subsequent visitors land on
  warmed cache.
- `mimir.cache` now round-trips Pydantic `BaseModel` types in
  addition to `@dataclass` ones. Required for caching
  `RelatedPatch`, which is the return shape of
  `recent_articles_in_subsystem`. Iterates `model_fields` + `getattr`
  rather than `model_dump()` so nested registered types keep their
  type tags through the encode pass.

### Changed

- `active_threads_in_subsystem` and `active_reviewers_in_subsystem`
  TTLs raised from 5 min to 1 h, matching the other per-subsystem
  dashboard helpers. The 5-min cadence fit the front-page
  real-time feel but was overkill for a per-subsystem page; the
  recursive CTE and trailer scans don't need to refresh every
  five minutes for a surface readers visit, not watch.

## [1.20.0], 2026-05-15

A focused warm-cache pass. The 1.19.3 hotfix dropped the heavy
subsystem aggregator from three cache keys to one per inbox, but
the prod tick (28 inboxes / 365 keys) was still ~185 s. Profiling
showed two unrelated culprits: `latest_stable_releases` was paying
~3 s per inbox to prove a negative across the full per-inbox date
index (only `stable` actually has matches), and every key was
being force-recomputed on every 5-minute cron tick regardless of
its TTL headroom.

This release bounds the offending queries, replaces unconditional
recompute with TTL-aware refresh, and parallelises the remaining
target loop across a thread pool. Combined effect on a typical
tick: ~185 s → roughly 15-25 s, with sub-linear scaling as new
inboxes are added.

### Added

- `warm-cache --workers N` flag controls the size of the worker
  pool that fans out the per-inbox target loop. Defaults to
  `min(cpu_count, 8)`. Pass `--workers 1` to force the serial
  path when debugging a slow target.

### Changed

- `latest_pull_requests` and `latest_stable_releases` are now
  scoped to the last 180 days. Without the floor, an inbox with
  fewer than `limit` matches forced SQLite to walk the full
  per-inbox date index proving the negative, costing ~3 s per
  inbox in warm-cache and dominating wall time on quiet inboxes.
  Inboxes with no matching activity in the window render an
  empty panel.
- `warm-cache` no longer force-recomputes every key on every
  tick. A new `cache.refresh_window(...)` context manager makes
  `get_or_compute` recompute only rows whose remaining TTL is
  below the window. With the cron firing every 5 minutes and a
  window of 450 s, 5-min-TTL keys still refresh every tick (no
  change), 1-hour-TTL keys refresh on the tick that lands in the
  last ~7.5 min of the hour, and 24h-TTL keys (`archive_stats`)
  refresh once per day instead of 288 times. Behavior at the
  request path is unchanged.
- `warm-cache` runs per-inbox and sitemap targets in parallel
  across a thread pool, each worker on its own SQLAlchemy
  session. The cross-inbox subsystem aggregator runs after a
  barrier so it consumes the just-warmed per-inbox cache rows.
  The `refresh_window` contextvar is propagated to workers via
  `contextvars.copy_context()`. Per-key `-v` lines may
  interleave; the summary line is unchanged.

## [1.19.3], 2026-05-15

Third PATCH on top of 1.19.0. The 1.19.1 and 1.19.2 hotfixes
eliminated the two fan-out shapes inside one
`most_active_subsystems_in_inbox` call; the warm-cache tick on
prod (28 inboxes / 393 keys) was still spending ~210 s, because
each inbox warmed three distinct cache keys for the same
aggregation (`limit=10` for the inbox dashboard, `limit=30` for
the cross-inbox aggregator's hedge, plus the global helper's
`limit*3=36` cold-miss path against an unwarmed key). Three
identical bulk-SQL + inverted-index walks per inbox per tick.

### Fixed

- `most_active_subsystems_in_inbox` and `most_active_subsystems_global`
  now cache a single limit-less full ranked list (internally
  capped at 100) per `(inbox, days)` resp. `(days)`, and callers
  slice from there for their specific `limit`. The public
  function signatures are unchanged; the cache key drops `:limit`.
  Warm-cache collapses to one target per inbox plus one global
  target, cutting the heavy subsystem work to a third of the
  previous tick.

## [1.19.2], 2026-05-15

Second PATCH on top of 1.19.0. The 1.19.1 hotfix addressed the
per-subsystem COUNT fan-out but left a second fan-out in place:
the front-page subsystem cards still called
`daily_volume_in_subsystem` per surviving top-N entry for the
inline sparkline. On prod that meant `limit*3 = 36` calls per
inbox cold (the global aggregator pulls the top-30 plus a hedge
to get a clean global top-10), each running its own per-
subsystem path-scoped GROUP BY against the articles table.
Cold call exceeded the worker timeout again.

### Fixed

- Inline sparkline buckets are now built in-memory from the
  same `(article_id, path, date)` tuples the bulk SQL already
  fetches for the activity ranking; no per-subsystem fan-out
  remains in `most_active_subsystems_in_inbox`. The window
  also switches from rolling 168 hours to a calendar 7-day
  span (today + 6 prior days) so the inline spark buckets line
  up with what `daily_volume_in_subsystem` would have queried.

## [1.19.1], 2026-05-15

PATCH on top of 1.19.0 fixing a fan-out blowup in the front-
page and per-inbox subsystem surfaces. The 1.19.0 deploy
returned 500 on `/` and `/<inbox>/` against the production
corpus when the cache was empty: `most_active_subsystems_in_inbox`
ran one COUNT query per MAINTAINERS subsystem (~1500 on lkml),
and the resulting cold call exceeded gunicorn's 30s worker
timeout. The cache-namespace bump in 1.19.0 forced exactly that
cold path on every request immediately after deploy.

### Fixed

- `most_active_subsystems_in_inbox` and the downstream
  `most_active_subsystems_global` rewritten to one bulk SQL plus
  a Python inverted-index walk: a single SELECT pulls every
  `(article_id, path, date)` tuple for the recent in-window
  articles in the inbox, and `subsystem_paths` rules are
  bucketed into `dir_prefix → {subsystem_id}` and
  `exact_path → {subsystem_id}` lookup maps so each path-row
  resolves to its matching subsystems in O(path_components).
  Sparkline fetch is deferred to the surviving top-N rather
  than every matching subsystem. Cold call drops from ≈30s
  (timeout) to ≈1-2s on the lkml corpus. The cached value
  shape is unchanged (`list[SubsystemActivity]`); no schema or
  namespace bump.

## [1.19.0], 2026-05-15

MINOR release. UX-focused pass: the front page and per-inbox
dashboards trade flat lists for a card-shaped layout, the per-
subsystem dashboards become navigable from every surface (front
page, inbox dashboard, patch page), and subsystem URLs get a
canonical lowercase form. No schema changes; no migrations
required.

### Added

- **Subsystem discoverability** across three surfaces. The per-
  subsystem dashboards (`/<inbox>/subsystem/<name>/`) were
  previously reachable only by direct URL; mimir now exposes a
  navigation path from every entry point a reader is likely to
  start at.
  - **Front page** (`/`) carries an "Active subsystems (last 7
    days)" card grid below the inbox cards. Each card links to
    the per-subsystem dashboard on whichever inbox saw the most
    activity for that subsystem in the window, surfacing the
    busiest variant. Cards carry the top `M:` maintainer's
    display name ("maintained by Kent Overstreet", with
    "et al." when MAINTAINERS lists more than one M: row), a
    status badge in the top-right for non-default `S:` values
    (`Supported`, `Orphan`, `Obsolete`, `Odd Fixes`;
    `Maintained` is suppressed since most subsystems sit at
    that value), a "Last activity: N{m,h,d} ago" relative-time
    line, and a 7-day daily-volume sparkline. Sizing matches
    the inbox cards above (same `minmax(18rem, 1fr)` grid +
    padding) for a shared vertical rhythm.
  - **Per-inbox dashboard** (`/<inbox>/`) carries a "Most active
    subsystems (last 7 days)" list below "Most active threads".
    Plain `<ul>` matches the surrounding section layouts on this
    page; the cards are reserved for the front-page surface
    where they have something to anchor against.
  - **Patch pages** linkify the "Subsystem: bcachefs" header so
    each subsystem name acts as a launch pad into the broader
    subsystem context.
  - New helpers in `mimir.subsystems`:
    `most_active_subsystems_in_inbox` (per-inbox) and
    `most_active_subsystems_global` (cross-inbox aggregator with
    busiest-inbox attribution). Both cached for 5 min;
    `warm-cache` pre-populates them. New `relative_time` Jinja
    filter.

### Changed

- **Subsystem dashboard URLs are now lowercase**. MAINTAINERS
  stores subsystem names in upper-case ASCII (`BCACHEFS`,
  `BTRFS FILE SYSTEM`); the route now treats lowercase as the
  canonical URL form. Uppercase or mixed-case requests return a
  301 redirect to the canonical lowercase URL, consolidating
  bookmarks and search-engine indexing on one shape. Lookup is
  case-insensitive against the stored row. The visible
  subsystem name is also lowercased everywhere it renders
  (heading, patch-page header, sparkline aria-label, subsystem
  cards): the upstream all-caps reads as shouty in body copy.
  DB rows keep the upstream-verbatim casing; only display
  lowercases.

- **Inbox overview on `/` is now a card grid** rather than a flat
  list. Each card shows the inbox name, a "📌 pinned" badge when
  the inbox is in `Settings.pinned_inboxes`, the message and epoch
  counts, the first-to-last date span, a "Last activity: N{m,h,d}
  ago" relative-time line, and a 30-day daily-volume sparkline.
  The whole card is the click target. CSS Grid auto-fit reflows
  cards from N-up on wide screens to single-column on phones; no
  breakpoint math.

### Internal

- `mimir.cache` `NAMESPACE_VERSION` bumped to v2 so pre-existing
  cached rows for the prior `SubsystemActivity` shape don't get
  decoded against the new fields. Other cached helpers ride on
  the new namespace transparently; warm-cache re-populates on
  the next 5-minute cron tick.

## [1.18.0], 2026-05-15

MINOR release. Three slices of #97 (review-attestation trailer
indexing, per-subsystem active-reviewers section, per-reviewer
page) plus a behaviour change: the email-redaction allowlist now
unions in every `M:` / `R:` address parsed from MAINTAINERS, so
recognised kernel maintainers and reviewers surface verbatim
without operator-side config.

### Added

- **Index review-attestation trailers** at ingest time (slice 1
  of #97). New `article_trailers` table records one row per
  `Reviewed-by:`, `Acked-by:`, `Tested-by:`, `Reported-by:`,
  `Suggested-by:`, `Co-developed-by:`, or
  `Reported-and-tested-by:` line in a message body. Address is
  stored verbatim plus a lowercased `address_normalized` for
  case-insensitive lookups. Indexed on
  `(role, address_normalized)` for the per-author lookup and on
  `article_id` for the per-message lookup. `Signed-off-by:` is
  deliberately not indexed (chain-of-custody, not a review
  signal). Quoted trailer lines from a parent message are
  skipped via the same line-start regex anchor used for diff
  extraction. New CLI subcommand `flask --app mimir
  backfill-article-trailers` walks historical articles to
  populate the table; idempotent and resumable, mirrors
  `backfill-article-files` in shape and flags.
- **Active reviewers** section on per-subsystem dashboards
  (slice 2 of #97). New section between "Most active threads"
  and "Recent patches" lists the people who have been most
  active on review-attestation trailers for patches in the
  subsystem over the last 30 days. Each entry shows total
  attestations, the per-role breakdown, and the date of the
  most recent attestation. Helper:
  `mimir.subsystems.active_reviewers_in_subsystem`. Cached for
  5 min per `(inbox, subsystem, days, limit)` key. Wildcard-
  only F: subsystems and 30-day windows with no attestations
  render no section.
- **Per-reviewer page** at `/<inbox>/reviewer/<address>` (slice
  3 of #97). Lists every patch in the inbox where this person
  appears on a review-attestation trailer, newest-first, with
  role badges and a per-role total in the header. Capped at 100
  most-recent attestations per page; a notice surfaces when
  the cap fires. Address from the URL is lowercased to match
  the `address_normalized` index. The route accepts any
  well-formed address (hostile shapes 404 via a regex defense
  on the URL parameter), but mimir only generates outbound
  links to this surface for allowlisted addresses, mirroring
  the redaction posture used by the From line and inline DCO
  trailers. The per-subsystem dashboard reviewer list renders
  allowlisted entries as clickable links to this page; non-
  allowlisted entries continue to show as `<hidden>` with no
  link. Helper: `mimir.subsystems.articles_reviewed_by`.
  Cached for 10 min per `(inbox, address, limit)` key. New
  template filter `is_allowlisted_address` exposes the
  allowlist check to Jinja.

### Changed

- **Email allowlist now unions the static `email_allowlist`
  setting with addresses parsed from `MAINTAINERS`.** Every
  `M:` (maintainer) and `R:` (reviewer) entry contributes its
  address to a frozenset that the redaction filters
  (`safe_from`, `_redact_trailer_address`,
  `is_allowlisted_address`) consult alongside the static list.
  Net effect: anyone the kernel tree recognises as a maintainer
  or reviewer surfaces verbatim across From lines, DCO trailer
  rendering, and the per-subsystem reviewer list (with
  clickable links to the per-reviewer page) without operator-
  side config. Cached in the `cache` table for 24h with a
  shared key; the `update-mainline` flow invalidates the cache
  after every MAINTAINERS reload so the web tier picks up
  changes on the next request. Degrades cleanly when MAINTAINERS
  hasn't been parsed yet (e.g. fresh deploys without the
  kernel tree mirrored): the dynamic set is empty and only the
  static allowlist applies. `L:` (list) addresses are
  deliberately excluded: they're per-subsystem list addresses,
  not personal contact, and have a separate code path. New
  helper module `mimir.maintainer_allowlist`. New cache
  primitive `cache.delete(key)` for single-key invalidation.

### Migration

After upgrading: run `alembic upgrade head` to create
`article_trailers`, then `flask --app mimir
backfill-article-trailers` to populate it for existing
articles. The dynamic-allowlist effect kicks in automatically
once `update-mainline` has populated `subsystem_maintainers`
(no separate step required).

### Deferred (follow-ups)

- Linkifying allowlisted reviewers in the inline body trailer
  block (the `Reviewed-by:` lines on the message page itself).
  The render-time path through `mimir.rendering` doesn't yet
  consult the allowlist for outbound link decisions.
- Cross-inbox per-reviewer aggregation (`/reviewer/<address>`
  at the root, no inbox scoping). Deferred until there's
  demand.

## [1.17.0], 2026-05-15

MINOR release. Two feature batches: per-subsystem dashboards
(#72) and message-page reader UX (#68). No schema changes;
ships as HTML/JS/CSS additions plus two new helpers in
`mimir.subsystems`.

### Added

- **Per-subsystem dashboards** at `/<inbox>/subsystem/<name>/`
  (closes issue #72). The MAINTAINERS data indexed in 1.15.0
  now powers a dedicated dashboard per subsystem with four
  surfaces: section header (name, status, full `M:`/`R:`
  maintainers, operator-facing with addresses verbatim), F:/X:
  paths list, 30-day daily-volume sparkline scoped to the
  subsystem's paths, and most-active threads (last 7 days,
  decay-weighted). Recent patches list at the bottom for direct
  navigation. Article scoping and active-threads ranking go
  through a new `_subsystem_path_filter_sql` helper that emits a
  parameterised `SELECT article_id FROM article_files WHERE …`
  clause; the existing `_active_threads_query` gains an optional
  `extra_seed_filter_sql` so the same recursive CTE serves both
  the landing page and the per-subsystem variant. Wildcard `F:`
  globs (`fs/*/file.c`-style) are skipped silently; they're a
  small minority of MAINTAINERS rules. Active-reviewers cross-
  ref (the originally-scoped slice 3 of #72) is split out as
  issue #97 since it requires indexing
  `Reviewed-by:` / `Acked-by:` / `Tested-by:` trailers (parser +
  schema change of its own).
- **Hunk-anchored quote rendering** on reply bodies (closes
  issue #68 slice 1). When a first-level `>` quote in a message
  body contains a diff hunk (the patch-review "let me quote this
  chunk of your patch" pattern), the renderer wraps the quote in
  a `<details class="hunk-quote">` so the wall of quoted diff
  doesn't bury the inline commentary. When the parent message is
  in this archive, the `<summary>` carries a "↗ jump to hunk"
  link pointing at it (resolved from `article.thread_parent` via
  the thread's URL map). First-level non-diff quotes stay as
  plain `<blockquote>` so the immediate context of a reply stays
  visible by default; deeper quotes still collapse via the
  existing depth-based rule.
- **Long-thread sidebar layout** on the message page (closes
  issue #68 slice 2). Threads at or above 20 messages render the
  thread tree as a sticky right rail (22rem wide) on viewports
  >= 60rem, with the message body and asides flowing in the main
  column to its left. The above-body box stays the default for
  short threads and on narrow viewports. Tree-on-rail matches
  the canonical desktop mail-client layout (mutt / Thunderbird /
  Discourse) and stops the height-capped box from paginating
  most of a long tree out of view. The fold toggle and
  active-marker scaffolding stay put; the rail's inner box caps
  to viewport height and scrolls inside its own bounds.

## [1.16.0], 2026-05-14

MINOR release adding vim-style keyboard navigation. Single-feature
release on top of the 1.15.x patch chain.

### Added

- **Vim-style keyboard navigation** (issue #70). `h` (back out
  one level), `j` (next message in thread), `k` (previous
  message in thread), `l` (drill in, placeholder that becomes
  useful on list surfaces in a follow-up), `Esc` (close help /
  fold thread tree), `?` (toggle keyboard-help overlay).
  Shortcuts bypass when focus is in an `<input>`, `<textarea>`,
  `<select>`, or `[contenteditable]` element; modifier keys
  (Ctrl/Cmd/Alt) pass through to the browser. `j`/`k` drive the
  existing intra-thread HTMX swap so the thread tree's active
  marker tracks the rendered message without a full page reload.
  Help overlay opens via `?` and closes with `Esc` or backdrop
  click; rendered on every page so the binding is universally
  available.

## [1.15.4], 2026-05-14

PATCH on top of 1.15.3 fixing an HTMX-versus-cache collision on
the message endpoint. The endpoint returns one of two responses
keyed only on the `HX-Request` request header: the full page on
plain navigation, or just the `_message_body.html` partial on
HTMX intra-thread swaps. Without `Vary: HX-Request`, any
intermediary cache (Cloudflare, browser bfcache, Chrome prerender
cache for sites with speculation rules) keyed both responses by
URL alone and could serve either to either request type. Two
visible failure modes were observed on the production deploy:

- A direct navigation rendering just the `<article id="msg">`
  with no surrounding chrome (the cached HTMX partial served to a
  full-page request).
- An HTMX click duplicating the entire page chrome into `#msg`
  (the cached full page served to an HTMX swap request, whose
  `<html>`/`<body>` wrappers the parser strips while keeping
  their `<header>` / `<main>` / `<footer>` children).

### Fixed

- `web.message` now emits `Vary: HX-Request` on every response.
  Caches key partial vs full responses separately, so the wrong
  shape can't be served to either request type. Other endpoints
  don't vary by `HX-Request` and don't carry the header.

## [1.15.3], 2026-05-14

PATCH on top of 1.15.2 fixing a second mainline-walker crash
hit on the production `update-mainline` run. The 1.15.1 fix
covered within-commit duplicate `Link:` trailers; this one
covers the cross-commit case where the same
`(commit_sha, message_id)` pair reaches the insert batch twice
(observed on linux.git, batch starting at commit
`6cd249cfad68`). Symptom is identical (`UNIQUE constraint
failed: mainline_commits.commit_sha, mainline_commits.message_id`);
root cause is in the walker, not the trailer parser.

### Fixed

- `mainline.walk_commits` now inserts via SQLite's
  `INSERT ... ON CONFLICT DO NOTHING` on the
  `(commit_sha, message_id)` UNIQUE, so duplicate observations
  are silently ignored at the DB layer. Three independent paths
  could produce a duplicate: (1) two `Link:` URL variants of one
  Message-ID within one commit (already deduped at the extract
  layer in 1.15.1, kept as defence in depth); (2) dulwich's
  `reverse=True` walker re-emitting the same commit when the
  graph has merge commits; (3) a cursor-missing rewalk
  re-recording rows from a prior successful run. All three
  failure modes are now handled by the same conflict clause.
- A new test (`test_walk_commits_full_rewalk_is_idempotent_via_on_conflict`)
  exercises the rewalk-over-populated-table path so a regression
  would surface in CI.

## [1.15.2], 2026-05-14

PATCH on top of 1.15.1 declaring `/data/Mainline` as a canonical
state subdir in the Dockerfile. No code or schema change; the
running container behaves identically once the directory exists
(which `git clone --bare` would have ensured anyway). The fix
makes the image self-consistent for fresh deploys where the
`/data` volume doesn't pre-exist with operator-created subdirs.

### Fixed

- Dockerfile now creates `/data/Mainline` at build time and
  symlinks `/app/Mainline → /data/Mainline`, matching the
  Inboxes pattern. Without this, `chown -R mimir:mimir /data`
  didn't pre-stage the Mainline subdir, leaving it
  root-owned-on-first-clone on hosts where the volume mount
  was empty at container start. The 1.15.0 first run on
  Coruscant got past it because `git clone --bare` creates the
  parent path, but the image is now self-consistent without
  relying on that side effect.

## [1.15.1], 2026-05-14

PATCH on top of 1.15.0 fixing a mainline-walker crash hit on the
first production `update-mainline` run against linux.git. No
schema, no config, no behaviour change for the happy path; the
walker now survives commits that carry the same Message-ID under
multiple `Link:` URL forms.

### Fixed

- `mainline.extract_message_ids` now dedupes Message-IDs within a
  single commit's `Link:` trailers. Real commits occasionally
  carry the same Message-ID under both the `/r/` and `/all/` lore
  URL forms, or duplicate a `Link:` trailer in a stable
  cherry-pick. Without dedup those collide on the
  `(commit_sha, message_id)` UNIQUE constraint and abort the
  insert batch (observed against linux.git commit
  `9e8e8912b05f` on the 1.15.0 first run). On the next
  `update-mainline` invocation after upgrading, the walker
  resumes from the cursor it had reached before the crash and
  continues cleanly.

## [1.15.0], 2026-05-14

MINOR release with five Tier-1 feature additions, three of them
mimir-specific differentiators against lore.kernel.org:
MAINTAINERS-driven subsystem awareness on patch pages, mainline
correlation (`Link:`-trailer indexing of Linus's tree),
patch-series version timelines on cover letters. Plus a
fenced-code highlighter for non-diff code blocks and a
date-range "what I missed" view.

### Added

- **MAINTAINERS-driven subsystem awareness** (issue #67). Patch
  pages now show subsystem ownership inside the article header
  alongside From / Date: `Subsystem: BCACHEFS · Maintainer: Kent
  Overstreet`. Below the body, a collapsible "Other recent
  patches touching these files" block surfaces up to 5 recent
  articles sharing any touched path. Ingest extracts the
  `b/<path>` from every `diff --git` header into a new
  `article_files` join table; `update-mainline` mirrors Linus's
  `linux.git` locally (configurable via `MAINLINE_TREE_PATH`)
  and parses MAINTAINERS into `subsystems` / `subsystem_paths` /
  `subsystem_maintainers` tables. `--skip-fetch` / `--force` /
  `--skip-maintainers` / `--skip-commits` flags for partial
  passes. `backfill-article-files` CLI fills `article_files` on
  existing deployments (idempotent, newest-first).
- **Mainline correlation** (issue #66). `update-mainline` now
  also walks every commit on the configured tree, extracts
  `Link: https://lore.kernel.org/.../<msgid>` trailers, and
  records them in a new `mainline_commits` table. Patch pages
  whose Message-ID matches a recorded commit surface "Applied
  as `<sha>` in the `<tree>` tree on YYYY-MM-DD" as a
  prominent left-bordered aside above the body. This is the
  user-visible payoff that closes the lore-archive →
  mainline-tree loop. First-run on a fresh deploy walks the full
  ~1.5M-commit Linus history; subsequent ticks resume via a
  second cursor on `MainlineState` and only walk new commits.
- **Patch-series cover-letter timeline** (issue #65 slice 1).
  Cover-letter subjects (`[PATCH ... 0/N] <title>`) are detected
  at ingest and tagged with `patch_series_key` +
  `patch_series_version` columns on Article. Cover-letter pages
  with ≥2 revisions render `Series revisions: v1 (date) → v2
  (date) → **v3**`, each prior revision linked to its own page.
  Series identity is SHA-1 of `(normalised-title, author-address)`
  so a query or log line can't leak the author's email through
  the key. Individual `1/N`+ patches don't attach in this slice
  (subject churn between revisions is a separate heuristic
  problem). `backfill-patch-series` CLI fills the columns on
  existing deployments. Cheap: subject + author only, no body
  re-parse.
- **Fenced-code-block syntax highlighting** (issue #69). Markdown
  triple-backtick fences in patch bodies (common in cover
  letters and design discussions) are now Pygments-highlighted
  with the language from the fence info string. `\`\`\`c` /
  `\`\`\`python` / `\`\`\`bash` use the matching lexer; a bare
  `\`\`\`` defaults to C (kernel-list context); unknown info
  strings fall back to TextLexer rather than crash. Detection is
  fence-anchored (no indent-based heuristics) so prose with
  code-shaped tokens doesn't get false-positive highlighting.
  Fences inside quoted blocks keep the quote structure. The
  Pygments stylesheet was extended with token classes for
  keyword / function / builtin / string / number / comment /
  preprocessor / operator, `light-dark()`-paired for both themes.
- **"What I missed" date-range view** at `/<inbox>/since/<YYYY-MM-DD>`
  (issue #73). Lists every thread with activity from the given
  date to now, ordered by last activity desc. Window clamps to
  90 days below the present so a "since 2010" URL doesn't drag
  a multi-year recursive CTE walk into a synchronous request;
  the template surfaces a notice when the requested date falls
  before the cap. Reuses the active-threads CTE infrastructure
  via a new `threads_since` helper. Cached 10 minutes per
  `(inbox, since)`.

## [1.14.1], 2026-05-14

PATCH on top of 1.14.0 surfacing successful IndexNow pushes in
default scheduler output. UX-only; no schema, no config, no wire
contract change.

### Changed

- `update` now prints `indexnow: pushed N URL(s)` at default
  verbosity on every successful push, mirroring the existing per-
  epoch state-change lines. Previously the only IndexNow signal
  in default scheduler output was failure paths (cap exceeded,
  network error); the success line was an INFO log suppressed at
  default verbosity, so "is IndexNow actually working?" needed
  `-v` to answer. The per-chunk INFO log inside `notify` stays
  put for operators who want the full status detail.

## [1.14.0], 2026-05-14

MINOR release adding off-by-default IndexNow push-notification
support. The `update` scheduler tick now notifies Bing/Yandex/
Naver/Seznam/Yep of newly-ingested article URLs when an operator
sets `INDEXNOW_KEY`. Google does not consume IndexNow, so this
won't accelerate Google discovery (separate JSON-LD fixes in 1.13
.4 handled the Search Console findings).

### Added

- IndexNow (https://www.indexnow.org/) push-notification support.
  Off by default; set `INDEXNOW_KEY` to enable. When enabled, the
  `update` scheduler tick POSTs the canonical URLs of newly-
  ingested articles to `api.indexnow.org`, which fans out to Bing,
  Yandex, Naver, Seznam, and Yep. Google does not consume
  IndexNow. Pre-existing articles are not backfilled to the
  protocol; only articles newly created per tick are pushed.
  `INDEXNOW_MAX_PER_TICK` (default 1000) is a backfill guard:
  ticks that produce more new URLs than this skip the push and
  log a warning, leaving the sitemap as the discovery path for the
  backlog. The ownership-verification file is served at
  `/<key>.txt` (route only registered when the key is set; an
  unconfigured deploy doesn't expose it). All network calls are
  best-effort: failures log and never break the ingest tick.
  Operator setup: see "IndexNow" section in README.

## [1.13.4], 2026-05-14

PATCH on top of 1.13.3 fixing two `DiscussionForumPosting`
structured-data findings Google Search Console flagged against
ratatoskr.run on 2026-05-14. No schema or behaviour change for
human readers; the JSON-LD blob on message pages grows a `text`
snippet and an `author.url`.

### Fixed

- `DiscussionForumPosting` JSON-LD on message pages now carries a
  `text` snippet derived from the parsed body (truncated at the
  last whitespace inside 2000 chars) and an `author.url` pointing
  at the per-inbox author view. Both were flagged by Google Search
  Console on 2026-05-14: missing `text` blocked Discussions
  rich-result eligibility, missing `author.url` was a non-critical
  field. Empty or whitespace-only bodies still omit `text`, and
  fallback "unknown sender" authors omit `url`, so the structured
  data validator stays clean across the corpus.
- Body-text snippet emitted into JSON-LD passes through the same
  DCO trailer redaction the visible HTML applies (new
  `rendering.redact_trailer_addresses` plaintext helper), so
  non-allowlisted `Signed-off-by:` addresses don't leak through
  structured data even though they're redacted on the rendered
  page.

## [1.13.3], 2026-05-13

Dev/CI-only PATCH on top of 1.13.2. No user-visible behaviour
change; the runtime artifact is byte-identical apart from the
footer version string. Bumped to lock in the post-audit suite
state and refresh the GitHub Actions toolchain ahead of the
Node.js 20 deprecation deadline.

### Changed

- GitHub Actions refreshed to Node.js-24-capable majors ahead of
  the 2026-06-02 forced-migration date (`actions/checkout@v6`,
  `actions/setup-python@v6`, `actions/cache@v5`,
  `docker/setup-buildx-action@v4`, `docker/login-action@v4`,
  `docker/metadata-action@v6`, `docker/build-push-action@v7`). No
  workflow behaviour change; the run-output annotations about
  Node.js 20 are gone.
- Test suite hardened against the 2026-05-13 audit findings.
  Net +23 tests (511 → 534): real-path cache round-trips for
  every registered dataclass, SQLite PRAGMA verification (WAL /
  foreign_keys / busy_timeout / synchronous / per-connection
  application), multi-worker ingest (pins `parse_message`
  picklability), `KEPT_HEADERS` filter assertion, surrogate-
  escape range path, `replay_failures` cross-post branch,
  `_INBOX_NAMES` republish after CRUD, URL 4-tuple identity
  (`/<inbox>/<YYYY>/<MM>/<id>` 404s on mismatch, never 301),
  recursive-CTE cycle termination (replaces a tautology),
  out-of-order thread arrival, `init-db` end-to-end,
  `admin failures replay` happy path, pickle-pivot regression
  marker. Five LOW polish items reshaped in place so a regression
  would actually trip them.

## [1.13.2], 2026-05-13

Security PATCH addressing a stored XSS in DCO-trailer rendering
surfaced by a test-suite audit, plus a defense-in-depth strip of
control bytes from the Content-Disposition header on attachment
downloads. No schema or behaviour changes for benign inputs;
deployable as a drop-in replacement on 1.13.x.

### Security

- DCO-trailer rendering (`Signed-off-by:` / `Reviewed-by:` /
  `Acked-by:` / `Tested-by:` / `Reported-by:` lines in message
  bodies) escapes the redactor's return value before splicing into
  HTML output. Previously, the trailer renderer trusted the
  redactor to return safe HTML and spliced its output verbatim;
  combined with a permissive email regex that allowed `"`, `'`,
  `<`, `=` in the local-part, a message body carrying a crafted
  `Signed-off-by: X <a"onmouseover=alert(1)@kernel.org>` line
  could land a live event-handler attribute on the rendered page
  whenever the substring allowlist matched. The fix is
  defense-in-depth: the renderer now `html.escape`s the redactor
  output, and `_EMAIL_ANGLE_RE` is tightened to exclude HTML
  metacharacters so hostile addresses fall through to the default
  escaped-text path. No data migration required; effective on
  every page render after upgrade.
- `_content_disposition` strips control bytes (CR, LF, NUL, tab,
  DEL) from the ASCII `filename="…"` form of the
  Content-Disposition header on attachment downloads. A
  maliciously-crafted attachment filename carrying CR/LF would
  otherwise have permitted HTTP response-header injection (RFC
  7230 header-line splitting) had the WSGI layer not already
  rejected the bytes. Defense in depth at the application layer.

## [1.13.1], 2026-05-13

Polish PATCH on top of 1.13.0, addressing the four nits the
2026-05-13 launch-approval review flagged on the search and
author pages. No behavior changes; pure SEO / a11y / consistency.

### Added

- `SearchResultsPage` JSON-LD on `/<inbox>/search` when the route is
  rendering actual results (skipped on no-query / too-short / zero-
  results forms, those are bare search boxes, not results pages).
  `url` mirrors the `<link rel="canonical">` (bare `/<inbox>/search`,
  no query string), keeping individual `?q=` URLs out of the index
  while still giving crawlers a structured-data signal that this
  page is search results.
- `ProfilePage` JSON-LD on `/<inbox>/author/<sub>` with a `Person`
  mainEntity whose `name` is the sender substring the page indexes
  against. We don't try to resolve the substring to a single
  identity (queries like `@kernel.org` deliberately match many
  people); the structured data describes the page, not a single
  person.

### Changed

- `<h2>` on the search and author pages promoted to `<h1>`, both
  are top-level pages and accessibility / SEO consumers expect a
  single top-level heading per page. The page `<title>` is
  captured separately in `base.html` so this is purely a
  body-content fix.

### Fixed

- `<link rel="canonical">` on `/<inbox>/author/<sub>` now uses
  `urllib.parse.quote` on the `sub` segment, matching the
  `urlencode` filter used by the `<link rel="alternate"
  type="application/atom+xml">` for the author-feed. Pre-fix, a
  query like `torvalds@` rendered the canonical with raw `@` and
  the atom link with `%40`, same target, two encodings.

## [1.13.0], 2026-05-12

Driven by the 2026-05-12 production-page re-review. User-visible
branding on the front page and link-card previews, plus a sweep of
privacy / metadata / scheme correctness fixes flagged by the
review and a few adjacent items the bundles surfaced.

### Added

- Homepage hero on `/`: small (~220px) Ratatoskr figure left of the
  site wordmark and tagline. Manuscript-marginalia layout, stacks on
  narrow viewports. Same source image as the OG card so a link-card
  preview reads as a screenshot of the destination.
- Footer credit line on every page: `Logo: Ratatoskr from a
  17th-century Icelandic Edda manuscript, Árni Magnússon Institute
  (public domain).` Same string reused as the `og:image:alt` value.
- Visible **Search** submit button on `/<inbox>/search` (paired with
  the existing input inside a Pico `[role="group"]` for the inline
  pill look). Enter-to-submit on a hardware keyboard already worked;
  the button matters for phone-thumb usability.

### Changed

- The OG image is now a 1200×630 PNG instead of a templated SVG
  wordmark. Twitter/X doesn't render SVG and LinkedIn is inconsistent
  on it; PNG is the safer baseline. Composition: a 17th-century
  Icelandic Edda manuscript depiction of Ratatoskr (Árni Magnússon
  Institute, public domain) on the left, the `ratatoskr.run`
  wordmark + tagline on the right in Palatino on a sampled
  parchment background. Asset is pre-baked by `bake_og_image.py`
  (Pillow, dev-only dep) and checked in at
  `mimir/static/img/og-image.png`. Route is now `/og-image.png`;
  `/og-image.svg` is removed (was a wordmark-only placeholder, low
  reach). `og:image:width=1200`, `og:image:height=630`, and
  `og:image:alt` (mirrored on `twitter:image:alt`) are now emitted
  for the picky link-card renderers.

### Fixed

- Message-ID no longer leaks via the thread-tree `data-*` attributes.
  Tree `<li>` elements, the `<article id="msg">` wrapper, and the
  `<html>`-level fold-controller hooks previously carried the RFC 822
  Message-ID (which often encodes a sender's email-shaped token), even
  while the visible HTML hid it via `<hidden>`. The attributes now
  carry the integer `Article.id` and have been renamed
  `data-article-id` and `data-thread-root-id` to make the migration
  obvious. Thread-fold pins keyed by Message-ID in `localStorage` will
  miss once and re-establish on next interaction.
- JSON-LD `author.name` on message pages is now the display name
  only, matching the visible page's privacy posture. Previously it
  carried the literal `<hidden>` placeholder for redacted senders
  (reads as broken metadata in structured data) and the full email
  for allowlisted senders (defeats the visible redaction symmetry).
  Both surfaces now consistently render the display name.
- Atom feed `<author><name>` now uses display-name only, matching
  JSON-LD's `author.name`. Previously a redacted sender's byline
  rendered as `David Woodhouse <hidden>` in feed readers, same
  broken-metadata shape the JSON-LD fix already cleaned up.
- `_site_base()` now upgrades the URL scheme to `https` whenever
  `X-Forwarded-Proto: https` is on the request, even if `ProxyFix`
  isn't decoding it (wrong hop count, header outside the trusted
  set). Defends against the canonical / og:url / og:image / JSON-LD
  URLs splitting between `http` and `https` on the same page when
  only one signal is wired up. `SITE_BASE_URL` remains the
  deterministic override.
- `/static/*` assets (currently `thread-fold.js` plus the new
  Ratatoskr image) now carry `Cache-Control: public, max-age=86400`
  instead of Flask's default `no-cache`. Every page load was
  re-fetching the JS controller; with the homepage hero image
  landing in the same release, the cost would have scaled by the
  size of any new static asset. The routed Cache-Control entries
  (favicon, og-image, sitemap, etc.) are unaffected, they're
  applied by the `bp_web` after-request hook, which doesn't see
  `/static/*` traffic. 1-day TTL trades a small bandwidth saving
  for fast deploy-cycle propagation: a JS bug fix lands within 24
  hours rather than the week the routed-asset entries use.
- `<html lang="en">` now renders as a clean single-line tag on every
  route. The pre-fix shape left a stray indented `>` on its own line
  in view-source on every non-message page (the `html_data_attrs`
  block was always empty there). Cosmetic.

## [1.12.3], 2026-05-11

### Fixed

- `dev-seed-thread` would silently no-op when re-run within the same
  second (message-ids stamped with second-precision `%H%M%S` collided
  on the dup-on-ingest check). Stamp now uses microsecond precision
  so re-runs always append fresh messages. Caught by the new
  idempotency test.
- In `expanded` thread-fold state, the box border was dropped
  entirely, breaking the visual connection with the bordered
  toolbar above. The box now keeps its border in `expanded` (just
  loses the height cap), so the toolbar + tree stay a single
  connected unit. The "tree flows inline" was the original intent
  but the half-bordered look made it feel broken.

## [1.12.2], 2026-05-11

### Fixed

- Thread-fold toggle buttons + tree-tab-on-load were dead on the
  v1.12.0/v1.12.1 deploy: the JS was inline in `message.html`, and
  the production CSP (`script-src 'self' https://unpkg.com`) blocks
  inline scripts without an explicit nonce or `'unsafe-inline'`.
  Browsers silently dropped the controller code, so clicks gave
  focus rings but no state change. Moved the controller to a static
  asset at `/static/js/thread-fold.js` (CSP `'self'` allows it).
  Per-page context (`data-thread-root`, `data-thread-context`) now
  rides on `<html>` via Jinja blocks, so the FOUC-free synchronous
  script in `<head>` still has everything it needs without inlining.

## [1.12.1], 2026-05-11

### Fixed

- Thread-fold toolbar visual + interactivity issues spotted on the
  v1.12.0 deploy: the three toggle buttons no longer stretch to
  full-width-thirds (caused by Pico v2's `[role="group"]` pill
  styling forcing `width: 100%` on the wrapper). Restructured the
  toolbar into a single `<header>` flex row sitting flush against
  the top of the thread box in `partial` mode (shared borders, top
  corners squared). Squares-as-list-markers fixed by also setting
  `list-style-type: none` on the `<li>`. In `closed` mode, clicking
  anywhere on the toolbar (not just the summary text) opens the
  tree to `partial`.

## [1.12.0], 2026-05-11

### Changed

- Thread tree on message pages now has three fold states: `closed`
  (one-liner `N messages, M authors, Th ago`), `partial` (the previous
  bordered scrollable box, `min(50vh, 24rem)`), and `expanded` (no
  cap, tree flows inline with the page). Default is context-aware
  (root view → `partial`, deep reply → `closed`) and can be pinned
  per-thread via localStorage; the pin survives across sessions. A
  three-button toggle in the tree heading lets the user switch
  between states without leaving the page. Pin-vs-default mismatch
  is FOUC-free: an inline `<head>` script sets `data-thread-fold`
  on `<html>` before the section paints, so CSS resolves to the
  correct state on first paint.
- Tree-scroll-follows-active in `partial` mode: the currently-viewed
  message's `<li>` is centered in the scrollable box on render and
  after any state change, so the active row is never off-screen on
  long threads.

### Added

- HTMX-driven intra-thread navigation. Clicking a sibling/reply in
  the thread tree fires `hx-get` against the message URL with
  `HX-Request: true`, the server returns just the `<article id="msg">`
  partial, and the client swaps it in place, leaving the tree,
  navigation, and scroll position intact. The active marker in the
  tree follows the new message via class-toggling on
  `htmx:afterSwap`; the URL updates via `hx-push-url` so back/forward
  and share-the-URL still work. Falls back to a full page load when
  JS is off.

## [1.11.0], 2026-05-11

### Added

- Per-author atom feed (`/<inbox>/author/<sub>/feed.atom`) is now
  discoverable: the per-author HTML page emits a
  `<link rel="alternate" type="application/atom+xml">` for feed-reader
  autodiscovery, and the inbox dashboard's tracker tiles surface a
  small `atom` link next to the existing `all →`.

### Changed

- `warm-cache` now also refreshes the three sitemap caches
  (`sitemap:index`, `sitemap:meta`, `sitemap:inbox:<name>`) when
  `SITE_BASE_URL` is set. Closes #14. The first crawler hit per
  hour no longer pays the cold compute on the chunky per-inbox
  sitemap. Skipped silently when `SITE_BASE_URL` is unset (the
  helper has no `request.url_root` to fall back on from the CLI).
- `warm-cache` also refreshes the atom-feed data sources  
  `recent_articles(limit=50)` per inbox (drives
  `/<inbox>/feed.atom`) and `author_recent(..., limit=50)` per
  tracked author (drives `/<inbox>/author/<sub>/feed.atom`).
  Different cache keys from the dashboard's `limit=5/10` flavours,
  so feed polls had been paying the cold compute first-per-hour.

## [1.10.0], 2026-05-11

### Changed

- `/sitemap.xml` is now a sitemap index (`<sitemapindex>`) listing
  one sub-sitemap per inbox plus `/meta-sitemap.xml`, replacing the
  previous single monolithic `<urlset>`. Crawlers fetch sub-sitemaps
  independently and can skip unchanged inboxes via the per-entry
  `<lastmod>`. Each per-inbox sitemap (`/<inbox>/sitemap.xml`) lists
  the dashboard, year and month archives that actually have data,
  and the inbox's 5000 most-recent article URLs. Cross-posted
  articles appear in each linked inbox's sitemap, the canonical
  `<link>` on the page itself remains the deduplication signal.

### Added

- `/meta-sitemap.xml`, one-URL sub-sitemap covering `/`. Lives
  behind the sitemap index so the index can stay pure
  `<sitemapindex>` per the sitemaps.org schema.
- `/<inbox>/sitemap.xml`, per-inbox sub-sitemap. Cached per inbox,
  so an ingest into one inbox doesn't invalidate cached sitemaps
  for the others.

## [1.9.0], 2026-05-11

### Added

- Year-browse list on the inbox dashboard now groups by decade
  (`2020s · 2026 2025 ... · 2010s · 2019 ... · 2000s · ...`) instead
  of a flat row of ~30 inline years that read as a wall on narrow
  viewports. Each decade gets its own line; no bullets, compact
  small-text styling, no JS.
- `SITE_BASE_URL` setting (optional). When set, used verbatim for
  every emitted absolute URL (`<link rel="canonical">`, `og:url`,
  JSON-LD `url`, sitemap, atom feed `id`). Force-corrects the scheme
  on deployments where the proxy chain (Tailscale Funnel + Caddy on
  ratatoskr.run) doesn't reliably set `X-Forwarded-Proto`. Empty
  default falls through to `request.url_root` for local dev.
- `<link rel="canonical">` on the homepage and the per-inbox
  dashboard (previously only message pages carried one). All routes
  now emit one via a fallback computed in a context processor.
- `<link rel="icon" type="image/svg+xml">` pointing at a new
  `/favicon.svg` route, squirrel-adjacent placeholder until a
  proper logo lands. Stops browsers from 404'ing on every page load.
- `<meta name="theme-color">` matching Pico's amber accent
  (`#ffc107`) so mobile browser chrome picks up the brand colour.
- `og:image` + `twitter:image` pointing at a new `/og-image.svg`
  route (1200x630 SVG wordmark). `twitter:card` bumped to
  `summary_large_image` to match. SVG is templated against
  `SITE_NAME` so a forked deploy gets a matching preview without
  per-fork art assets.
- `ItemList` JSON-LD on `/` (configured inboxes as list items) and
  `DiscussionForum` + `ItemList` JSON-LD on `/<inbox>/` (most-
  active threads as list items). Tells search engines these are
  topical hubs rather than flat link lists.
- `display_name` Jinja filter, display-name-only From line, no
  `<hidden>` placeholder. Used in `<meta name="description">`
  on message pages so search snippets and link cards don't carry
  the redaction placeholder as literal text.
- `clean_subject` Jinja filter, collapses RFC 5322 header-folding
  whitespace (`\n  ` continuation lines) into a single space.
  Applied at every subject render site; raw value stays untouched
  in the DB.

### Changed

- Jinja's `trim_blocks` + `lstrip_blocks` are now enabled in the app
  factory. Cosmetic, but the rendered HTML no longer carries the run
  of empty lines that un-rendered `{% if %}` / `{% for %}` blocks
  used to leave behind.
- Nav slot `N inboxes` (when on `/`) is now an anchor link to the
  inbox list (`#inboxes`) instead of bare text. The inbox-list
  heading carries a matching `id="inboxes"`.

### Fixed

- Patch view: a full `git format-patch` payload now renders as one
  highlighted block. The `index ...` metadata line, follow-up
  `diff --git` blocks (multi-file patches), and the trailing
  `-- \n<version>` signature were being chopped into separate
  `<pre>` blocks, which broke copy-paste-to-patch and looked
  visually fragmented.
- Patch view: diff colours use Pygments class-based output instead
  of inline `style=` attributes, so add/remove tones adapt to
  Pico's light/dark theme via `light-dark()`.
- Patch view: DCO trailers (`Signed-off-by:`, `Reviewed-by:`,
  `Tested-by:`, `Acked-by:`, `Co-developed-by:`, `Reported-by:`,
  `Suggested-by:`, `Cc:`, `To:`, `From:`) no longer route through
  the message-ID linkifier, which had been smearing redacted email
  addresses on these lines as `[off-list ref]`, confusingly close
  to broken metadata for DCO chain verification. Allowlisted
  senders surface verbatim; everyone else is replaced with the
  explicit `<redacted>` placeholder.

## [1.8.1], 2026-05-09

### Changed

- Dependency refresh. Notable: dulwich `0.21` → `1.x` major bump
  (our API surface is `Repo`, indexing, `commit.tree`,
  `commit.commit_time`, `repo.head`, `repo.get_walker`, all
  unchanged across the boundary); ruff `0.1` → `0.15`. Within-
  constraint patch/minor updates: markupsafe `2`→`3`, click,
  jinja2, pydantic{,-core,-settings}, urllib3, python-dotenv.

## [1.8.0], 2026-05-08

### Changed

- `update` and `warm-cache` are now terse by default. `update`
  suppresses per-inbox / per-epoch lines on no-op ticks (only
  prints when something was cloned, fetched, ingested, or
  failed); `warm-cache` collapses per-key timings into a single
  `warm-cache: N inboxes, K keys, T ms total` summary line. Pass
  `-v` to either to recover the previous detail.
- `deploy/scheduler.sh` now reads `SCHEDULER_VERBOSE` from env
  (default empty) and splats it into both invocations, so the
  sidecar log is quiet by default and verbose on demand. See the
  commented `SCHEDULER_VERBOSE: "-v"` example in `compose.yaml`,
  or run `podman exec mimir-tasks flask --app mimir warm-cache
  -v` for a one-shot without restarting.

## [1.7.2], 2026-05-08

### Fixed

- `cve@kernel.org`, `gregkh@kernel.org`, and other bare-`kernel.org`
  personal addresses no longer match the "list-shaped address"
  filter. Bare `kernel.org` was in `LIST_HOST_SUFFIXES`, which
  surfaced personal addresses as off-list-parent hints and skewed
  per-inbox address-observation tallies. List traffic lives on the
  subdomains (`vger.kernel.org`, `lists.linux.dev`); those entries
  are unchanged.

## [1.7.1], 2026-05-08

### Fixed

- Off-list-parent hint tooltip now renders below the trigger
  (`data-placement="bottom"`) so it escapes the `.thread-box`
  overflow clip. Default top placement was clipped by the box's
  top edge on the first-row trigger, making the hint unreadable.

## [1.7.0], 2026-05-08

### Added

- Off-list-parent rows in the thread tree now expose a hover
  tooltip listing list-shaped To/Cc addresses on the message that
  don't match any configured inbox. Quick cue for which mailing
  list the operator might want to add to recover the missing
  parent; the line stays compact, the address only appears on
  hover/focus.

## [1.6.1], 2026-05-08

### Added

- `SQLITE_BUSY_TIMEOUT_MS` env var (default 5000) sets SQLite's
  per-connection `busy_timeout` so writers wait through transient
  contention instead of failing instantly.

### Fixed

- Web tier no longer 500s on "database is locked" when a cache
  upsert collides with a scheduler write. Cache writes are now
  best-effort: the contention is logged at warning and the request
  returns successfully; the next request recomputes.
- Alembic no longer silently disables `mimir.*` loggers when it
  runs in-process. `alembic/env.py` now passes
  `disable_existing_loggers=False` to `fileConfig`, so warnings
  emitted by code paths that ran before alembic (typically: any
  caller that imported `mimir` first) actually surface.

## [1.6.0], 2026-05-07

### Added

- Per-inbox author trackers. The tracker tiles on `/<inbox>/` are
  now driven by `Inbox.tracked_authors` (a JSON column) instead of
  a global env var. Manage via
  `flask --app mimir admin inbox trackers {show,set,add,remove,clear}`.
  An inbox with no trackers configured renders no tracker section
  at all. `admin inbox list` gained a `trackers=N` / `trackers=none`
  marker per row.

### Removed

- `TRACKED_AUTHORS` env var (and the `Settings.tracked_authors`
  defaults `Linus Torvalds` / `Greg KH`). Tracker config now lives
  in the database, edited via the new admin CLI. **Post-deploy
  step:** existing operators must re-add desired trackers via
  `admin inbox trackers set <inbox> Linus=torvalds@ Greg=gregkh@`
  (or whatever substrings they previously had); the env var is
  silently ignored after this release.

## [1.5.1], 2026-05-07

### Changed

- Thread list on the message page is now scroll-contained
  (max-height clamped to the smaller of 50vh and 24rem, with a
  border + padding so it reads as a widget). Long threads no
  longer push the message body off-screen; the `»` marker still
  points to the active message inside the scrollable box. Threads
  with more than 12 messages get a pure-CSS expand/collapse
  toggle in the heading to drop the height cap when needed.

## [1.5.0], 2026-05-07

### Added

- Per-page `<meta name="description">` summarising the page  
  inbox dashboards report message count + date range, message
  pages synthesise "Message from <author> on <date> in <inbox>:
  <subject>", search results carry the query, archive/author
  views describe their scope. Replaces Google's auto-generated
  snippets in SERPs and feeds social-preview cards.
- Open Graph + Twitter Card tags on every page: `og:title`,
  `og:description`, `og:url`, `og:site_name`, `og:type` (article
  on message pages, website everywhere else), and the matching
  `twitter:card`/`title`/`description`. URL previews now render
  with title + description when ratatoskr.run links are pasted in
  Slack, Discord, Mastodon, etc. Will gain `og:image` once a
  favicon (#50) lands.
- schema.org JSON-LD on the meta-index (`WebSite`) and message
  pages (`@graph` of `DiscussionForumPosting` + `BreadcrumbList`,
  rendered against the canonical inbox so cross-posts collapse
  correctly). Makes message pages eligible for Google's
  "Discussions and forums" rich-results section and gives search
  engines a clean Site → Inbox → Subject breadcrumb. Author goes
  through the same redaction filter as the rendered page;
  `datePublished` prefers the message's RFC 5322 Date header over
  the public-inbox commit time.

### Changed

- Message-ID lookup redirects (`/m/<id>` and `/<inbox>/m/<id>`) are
  now `301 Moved Permanently` instead of `302 Found`, and the
  unscoped `/m/<id>` redirects directly to the *canonical* inbox's
  URL (using `articles.canonical_inbox_id`, falling back to
  alphabetically-first when canonical is unset). Saves crawlers a
  hop and consolidates link equity on the canonical destination.
  301 + 302 redirects now also pick up `Cache-Control` from the
  per-endpoint rule (was 200/302 only).
- Per-page `<title>` tags now follow the pattern
  `<page-specific> | <inbox> | <site_name>`, replacing the prior
  `· `-separated style and adding the inbox + scope tokens that
  were missing on a few pages (message, search, daily). Search
  results' title now includes the query string. Long subjects on
  patch-series messages truncate at 80 chars so the `<title>` stays
  readable in SERPs. Atom feed `<title>` strings switched to the
  same `|` separator for consistency.
- `/sitemap.xml` entries now carry `<lastmod>` (date-only,
  `YYYY-MM-DD`): per-article entries use the article's own date;
  per-inbox dashboards use the latest article date in that inbox;
  the meta-index uses the global latest. Helps crawlers prioritise
  recheck schedules without affecting cached output (existing 1h
  TTL still applies).

## [1.4.1], 2026-05-07

### Fixed

- Ingest no longer crashes mid-batch when a message's RFC 5322 `Date`
  header carries `-0000` (which `email.utils.parsedate_to_datetime`
  returns as a tz-naive datetime). The Phase 1 observation tally
  used `max(prev_ts, parsed.date)` and raised `TypeError: can't
  compare offset-naive and offset-aware datetimes` the moment a
  `-0000` message landed in the same batch as a tz-aware one,
  rolling back the entire batch, which is why a fresh lkml ingest
  walked all 20 epochs but persisted only 26 articles. Now
  normalised to aware UTC at the entry point, in both `ingest_epoch`
  and `backfill_canonicals`.

## [1.4.0], 2026-05-06

### Changed

- **Schema migration ownership moves entirely to the scheduler
  sidecar.** The web container's `CMD` no longer runs
  `alembic upgrade head`, only `mimir-tasks` does, before its
  loop starts. Single source of DDL truth, no race between two
  parallel `alembic upgrade head` invocations on cold start. The
  example `compose.yaml` now flips `depends_on` so `mimir-web`
  waits on `mimir-tasks` with `condition: service_healthy`; the
  sidecar reports healthy after touching `/data/.migrated`, so a
  fresh volume bootstraps cleanly without gunicorn ever serving
  against an unmigrated DB. systemd deployments are unaffected  
  `mimir.service` still has its own `ExecStartPre=alembic`.

### Added

- **SEO Phase 3: render-side canonical surface.** Each cross-posted
  article is now served at one URL as far as search engines and feed
  readers are concerned:
  - Message pages emit `<link rel="canonical" href="...">` pointing
    at the canonical inbox's URL (`/<canonical-inbox>/YYYY/MM/<id>`).
    Falls back to the alphabetically-first linked inbox when
    `canonical_inbox_id` is NULL, stable across renders so the SEO
    signal doesn't flicker.
  - `/sitemap.xml` now emits one `<url>` per article (the canonical
    URL) instead of per-inbox-recent-N. Walk is global, ordered by
    date desc, capped at `SITEMAP_RECENT_GLOBAL` (1000). Eliminates
    the duplicate-content signal from cross-posts.
  - Atom feed entries' `<id>` and `<link>` use the canonical inbox
    name regardless of which feed served the entry. Feed readers
    that key on `<id>` collapse cross-posts to a single entry across
    feeds.
- **SEO Phase 2: backfill CLI** for resolving canonical_inbox_id on
  pre-existing articles. `flask --app mimir admin canonicals backfill`
  walks articles newest-first, reads each one's RFC 5322 blob via the
  existing read path, accumulates per-inbox address observations, and
  resolves canonicals against the (auto-promoted) list_address map.
  Idempotent + resumable: by default skips already-set canonicals;
  `--reprocess` re-examines them. `--inbox NAME` restricts the walk;
  `--limit N` caps a session. Mid-walk auto-promotion every 200
  articles ensures list_addresses settle early so the bulk of the
  pass resolves canonicals correctly.
- **SEO Phase 1: ingest-time canonical-inbox resolution.** New
  `articles.canonical_inbox_id` (FK → inboxes, ON DELETE SET NULL)
  records the author's intended primary list, derived from the first
  list-shaped address in `To:` then `Cc:` at ingest time. Render-time
  use of this field comes in Phase 3.
- New `inboxes.list_address` column + `inbox_address_observations`
  table (composite PK on `(inbox_id, address)`). On every parse,
  list-shaped addresses from To/Cc are tallied per inbox; once an
  inbox has ≥50 observations and a clear modal address (≥70%
  dominance over the runner-up), `Inbox.list_address` is auto-promoted
  so subsequent ingests resolve canonical correctly. No operator
  configuration needed for kernel-relevant lists.
- `mimir.canonical` module with the conservative list-shape filter
  (suffix-match against a baseline of known list hosts: vger.kernel.org,
  kvack.org, lists.{infradead,freedesktop,ozlabs,linux-foundation,
  linaro,linux.it,debian}.org, lists.linux.dev, alsa-project.org,
  nongnu.org, ffmpeg.org, redhat.com, kernel.org).

## [1.3.0], 2026-05-06

### Added

- Footer now records the running mimir version (e.g. "Generated by
  mimir 1.3.0.") and `mimir.__version__` is exposed for any other
  callers that want to read it. Reads from the installed package
  metadata; falls back to `0.0.0+unknown` in source-tree-only
  checkouts.

### Fixed

- CI now triggers on `v*` tag pushes, not just `main` pushes, so
  released versions actually publish images. Previously `:1.0.0`,
  `:1.1.0`, `:1.1.1`, and `:1.2.0` never reached
  `ghcr.io/sgaduuw/mimir`, and `:latest` (gated on tag pushes) never
  moved, the registry only carried `:main` and `:sha-*` from main
  pushes.

## [1.2.0], 2026-05-06

### Added

- `PINNED_INBOXES` setting (default `["lkml"]`). Inboxes listed here
  surface at the top of the meta-index `/` in config order, with the
  rest following alphabetically. Comma-separated as an env var. Set
  to empty for pure alphabetical.

## [1.1.1], 2026-05-06

### Added

- `TRUSTED_PROXY_HOPS` setting (default `0`). When `> 0`, mimir wraps
  its WSGI app in Werkzeug's `ProxyFix` so `request.remote_addr`,
  `.scheme`, and `.host` reflect the real client through that many
  trusted reverse-proxy hops, fixing the access log showing the
  proxy's address instead of the client's. Off by default because
  enabling it on a directly-exposed app would let anyone spoof those
  values via a forged `X-Forwarded-For`. `compose.yaml` ships
  `TRUSTED_PROXY_HOPS=1` (replacing the earlier `FORWARDED_ALLOW_IPS`,
  which only handled scheme detection, gunicorn doesn't rewrite
  `REMOTE_ADDR` on its own). systemd deployments are unaffected; set
  the env var if you stack a reverse proxy in front.

### Fixed

- Structured access log now records the actual `User-Agent` header.
  Previously every request logged `"ua": null` because the code
  guarded on `request.user_agent`, whose `__bool__` depends on
  Werkzeug's UA parser recognising a known browser, non-browser
  values like `curl/8.20.0` (and, in this Werkzeug, even Firefox)
  evaluated falsy. Now reads the raw header directly.

## [1.1.0], 2026-05-06

### Added

- Auto-ANALYZE at the tail of `ingest_inbox`: when a run lands at least
  `ANALYZE_AFTER_INGEST_ROWS` (default `10000`) new + cross-post-linked
  messages, refresh the SQLite query-planner stats. Catches the
  freshly-added-inbox bootstrap case where the planner stats from the
  post-migration empty-table ANALYZE go stale once millions of rows
  land. Set to `0` to disable.

## [1.0.0], 2026-05-06

First production release. Live at <https://ratatoskr.run> serving
linux-fsdevel and lkml.

### Added

- Persist parse failures: every commit whose `m` blob can't be parsed
  during ingest lands in a new `parse_failures` table keyed by
  `(inbox, epoch, commit_sha)` with `error_class`, `error_message`,
  `first_seen`, `last_attempt`, `attempts`. Cleared automatically when
  a re-walk parses the commit cleanly.
- `flask --app mimir admin failures list`, enumerate persisted failures,
  filter by `--inbox` / `--epoch` / `--error-class`.
- `flask --app mimir admin failures replay <inbox>`, re-fetch each
  failure's blob, re-run the parser, insert the article (or cross-post
  link) on success, bump `attempts` on continued failure. Use after a
  parser fix.
- Scheduled-tasks sidecar: `deploy/scheduler.sh` shipped in the image
  at `/app/scheduler.sh`. Runs `warm-cache`, `update`, `analyze`,
  `vacuum` on env-tunable cadences (`WARM_CACHE_EVERY`,
  `UPDATE_EVERY`, `ANALYZE_EVERY`, `VACUUM_EVERY`, seconds).
  `compose.yaml` adds a `mimir-tasks` service for container
  deployments, replacing the cron / systemd-timer trio for that
  shape.
- CI publishes the Docker image to `ghcr.io/sgaduuw/mimir` on every
  push to `main` (`:main`, `:sha-<short>`) and on `v*` tags
  (`:<version>`, `:<major>.<minor>`, `:latest`). PRs still build
  for verification only.

### Changed

- **Container layout**: consolidated to a single `/data` bind mount
  with `/data/db/mimir.db` (SQLite) and `/data/Inboxes/<name>/git/`
  (mirrors) underneath. `/app/Inboxes` is now a symlink to
  `/data/Inboxes` so the default relative `INBOXES` config still
  resolves cleanly. Default `DATABASE_URL` updated to
  `sqlite:////data/db/mimir.db`.

### Fixed

- Container image now includes `git` and `ca-certificates`, so
  `mimir update` (which shells out to `git clone --mirror` /
  `git fetch`) actually works in the container. The `python:3.14-slim`
  base ships neither.

## [0.1.0]

First tracked release. Summary of what shipped in the public-inbox
indexer line (post-rewrite from the early NNTP/mongo prototype).

### Added

- public-inbox v2 ingest: dulwich walker over per-epoch repos, parallel
  parse via `ProcessPoolExecutor`, per-(inbox, epoch) `IngestState`
  checkpoints, five outcome buckets (`new` / `linked` / `dup_batch` /
  `dup_db` / `failed`).
- Multi-inbox support with cross-post dedup: one `articles` row, one
  `article_lists` row per inbox.
- Read path: `mimir.store.read_message` does SQL lookup + dulwich blob
  fetch + `parse_message`; bodies / full headers / attachment bytes are
  never stored in SQLite.
- Web UI: per-inbox dashboard (active threads, trackers, pulls, releases,
  this-day-in-history, sparkline, archive stats); daily / monthly /
  yearly archive views; subject + author search; per-author chronological
  view; Message-ID lookup at `/m/<id>` and `/<inbox>/m/<id>`; per-message
  view with thread tree and JWZ subject grouping; attachment download +
  Pygments-highlighted preview; HTMX-driven "load more" recents.
- Atom feeds (per-inbox, per-author).
- Admin CLI for inbox CRUD with cache invalidation
  (`flask --app mimir admin inbox …`).
- Sync command (`flask --app mimir update`): manifest discovery,
  `git clone --mirror` + `git fetch --prune`, then ingest.
- Operations CLI: `warm-cache`, `analyze`, `vacuum`, `reindex`, `show`.
- Deployment artifacts: multi-stage Dockerfile, `compose.yaml`,
  systemd units + timers, Caddy and nginx reverse-proxy examples.
- Observability: `/healthz` + `/readyz` probes, structured per-request
  logging with request IDs.
- Standards files: `robots.txt`, `sitemap.xml`, `security.txt`
  (RFC 9116, gated on `SECURITY_CONTACT`).
- DB-backed cache (JSON-encoded with a small dataclass registry) +
  `cache.get_or_compute(session, key, ttl, fn)`; `CACHE_NAMESPACE_VERSION`
  cache-buster.
- GitHub Actions CI.
- Tests: parser contracts, cache encoder/decoder, route smoke,
  rendering pipeline, inbox service layer, threading CTEs, dashboard
  helpers, ingest outcome bucketing, store / web helpers.

### Security

- Response headers: CSP, HSTS, X-Frame-Options, Referrer-Policy,
  X-Content-Type-Options.
- Email-address redaction outside an allowlist (`<hidden>`); referenced
  Message-IDs render as neutral `[ref]` placeholders.
- 50 MB hard cap on `parse_message` input.
- `git clone` argv hardened against manifest-driven injection.
- Pinned CDN assets with SRI hashes.

[Unreleased]: https://github.com/sgaduuw/mimir/compare/v5.20.1...HEAD
[3.11.1]: https://github.com/sgaduuw/mimir/releases/tag/v3.11.1
[3.11.0]: https://github.com/sgaduuw/mimir/releases/tag/v3.11.0
[3.10.1]: https://github.com/sgaduuw/mimir/releases/tag/v3.10.1
[1.5.1]: https://github.com/sgaduuw/mimir/releases/tag/v1.5.1
[1.5.0]: https://github.com/sgaduuw/mimir/releases/tag/v1.5.0
[1.4.1]: https://github.com/sgaduuw/mimir/releases/tag/v1.4.1
[1.4.0]: https://github.com/sgaduuw/mimir/releases/tag/v1.4.0
[1.3.0]: https://github.com/sgaduuw/mimir/releases/tag/v1.3.0
[1.2.0]: https://github.com/sgaduuw/mimir/releases/tag/v1.2.0
[1.1.1]: https://github.com/sgaduuw/mimir/releases/tag/v1.1.1
[1.1.0]: https://github.com/sgaduuw/mimir/releases/tag/v1.1.0
[1.0.0]: https://github.com/sgaduuw/mimir/releases/tag/v1.0.0
