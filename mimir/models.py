from datetime import datetime
from types import SimpleNamespace

from sqlalchemy import (
    JSON,
    DateTime,
    ForeignKey,
    Index,
    String,
    Text,
    event,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from mimir.extensions import Base


class Inbox(Base):
    """A public-inbox archive (e.g. lkml, linux-fsdevel). Bootstrapped
    from `Settings.inboxes` (env) and, eventually, managed via an
    admin UI."""

    __tablename__ = "inboxes"
    __table_args__ = (
        # One list address resolves to one inbox, so a second holder
        # pins cross-posts to the wrong list (#644). NULL means "not
        # detected yet" and stays shared.
        Index(
            "ix_inboxes_list_address",
            "list_address",
            unique=True,
            sqlite_where=text("list_address IS NOT NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    # URL slug; matches the dict key in Settings.inboxes.
    name: Mapped[str] = mapped_column(String, unique=True, index=True)
    mirror_path: Mapped[str] = mapped_column(String)
    upstream_url: Mapped[str] = mapped_column(String)

    # The list address as it appears in To/Cc on this inbox's messages
    # (e.g. "linux-fsdevel@vger.kernel.org"). Used to resolve canonical
    # inbox for cross-posted articles. Auto-detected from observed
    # message headers once an inbox crosses the promotion threshold;
    # operator can override via the admin CLI for non-standard lists.
    list_address: Mapped[str | None] = mapped_column(
        String,
        nullable=True,
    )

    # Per-inbox tracker tiles on the dashboard. NULL = no tracker
    # section rendered; a dict of {label: email_substring} drives one
    # tile per entry. Managed via `admin inbox trackers`.
    tracked_authors: Mapped[dict[str, str] | None] = mapped_column(
        JSON,
        nullable=True,
    )

    # Cached "max article date in this inbox", bumped on every
    # successful ingest commit. Exists so the front-page "Last
    # activity" string doesn't ride the 24h `archive_stats` cache
    # row (the slow COUNT(*) is what justifies that TTL; MAX(date)
    # rode along and inherited the same staleness window, see #216).
    # NULL on inboxes that haven't ingested anything yet; otherwise
    # monotonic non-decreasing.
    last_article_date: Mapped[datetime | None] = mapped_column(
        DateTime,
        nullable=True,
    )

    # IngestState rows are tiny (one per epoch, ≤50 total per inbox);
    # safe to lazy-load. ArticleList rows are millions per inbox, no
    # reverse collection on purpose; admin queries should COUNT(*) by
    # inbox_id directly.
    ingest_states: Mapped[list[IngestState]] = relationship(
        back_populates="inbox", cascade="all, delete-orphan"
    )


class Article(Base):
    __tablename__ = "articles"

    id: Mapped[int] = mapped_column(primary_key=True)
    message_id: Mapped[str] = mapped_column(String, unique=True, index=True)
    subject: Mapped[str | None] = mapped_column(Text)
    author: Mapped[str | None] = mapped_column(Text)
    date: Mapped[datetime | None] = mapped_column(index=True)
    # Best-guess parent: non-self In-Reply-To, else last non-self reference,
    # computed at ingest time. The raw headers are read
    # back from the git blob on demand.
    thread_parent: Mapped[str | None] = mapped_column(String, index=True)
    # Subject with reply/forward prefixes stripped (lowercased,
    # whitespace collapsed) for JWZ-style grouping of orphan threads.
    subject_normalized: Mapped[str] = mapped_column(String, default="", index=True)

    # Patch-series identity for cover letters (`[PATCH ... 0/N]`
    # subjects). NULL on every non-cover-letter article. Indexed
    # so the timeline render, "v1 (date) → v2 (date) → v3 (this)"
    # , can fetch siblings in one query.
    # `patch_series_key` is a SHA-1 hex digest over
    # (author-address, normalised-title), opaque on purpose so a
    # query or log line doesn't leak the author's email. See
    # `mimir.patch_series.series_key`.
    # `patch_series_version` is a short marker like `v1`, `v2`,
    # `rfc`. The unversioned-but-cover-letter case is materialised
    # as `v1`.
    # `patch_series_position` (#212): NULL = not a series patch;
    # 0 = cover letter; positive = in-series patch position (the
    # `M` of `[PATCH M/T]`). Position is set by the subject parser
    # alone, no cross-article lookup; key + version follow the
    # cover-letter linkage and may lag (NULL until backfill walks
    # the thread parent).
    patch_series_key: Mapped[str | None] = mapped_column(
        String,
        nullable=True,
        index=True,
    )
    patch_series_version: Mapped[str | None] = mapped_column(
        String,
        nullable=True,
    )
    patch_series_position: Mapped[int | None] = mapped_column(
        nullable=True,
    )
    # `patch_series_head_id` (#816): splits one key into the separate
    # series a sender posted under one cover title. NULL for the chain
    # holding the key's oldest cover; otherwise the id of the first
    # cover of its chain. A series is (key, COALESCE(head, 0)); read it
    # through `mimir.patch_series.same_series` and friends, never the
    # key alone. Not indexed: every read also matches the indexed key.
    patch_series_head_id: Mapped[int | None] = mapped_column(
        nullable=True,
    )
    # `canonical_patch` (#1221): `mimir.patch_subjects.is_canonical_patch`
    # over subject, position and key, stored because SQL must not call
    # Python. Inserts fill it through the default below, ORM updates
    # through `_recompute_canonical_patch`; the one Core UPDATE that
    # writes these inputs (`_submit_patch_series_batch`) sets it itself.
    canonical_patch: Mapped[bool] = mapped_column(
        default=lambda context: _canonical_patch_of(context.get_current_parameters()),
        server_default=text("0"),
    )

    # Author's intended primary list, derived from the first list-shaped
    # address in `To:` (then `Cc:`) at ingest time. NULL when no
    # list-shaped address matched a known inbox, render-time falls back
    # to the alphabetically-first inbox among `lists`. SET NULL on inbox
    # delete so removing an inbox doesn't strand or drop articles.
    canonical_inbox_id: Mapped[int | None] = mapped_column(
        ForeignKey("inboxes.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    canonical_inbox: Mapped[Inbox | None] = relationship(
        foreign_keys=[canonical_inbox_id],
    )

    # Cross-posted messages share one Article + multiple ArticleList
    # rows (one per inbox they appeared in).
    lists: Mapped[list[ArticleList]] = relationship(
        back_populates="article",
        cascade="all, delete-orphan",
        foreign_keys="ArticleList.article_id",
    )

    # Diff-touched paths for articles whose body parses as a patch.
    # Populated at ingest time only when extraction finds any
    # `diff --git` headers; non-patch articles have zero rows here.
    # Used by the patch-page subsystem header and the "other recent
    # patches touching X" sidebar (issue #67 slices 2+3).
    files: Mapped[list[ArticleFile]] = relationship(
        back_populates="article", cascade="all, delete-orphan"
    )

    # Review-attestation trailers extracted from the body (Reviewed-by,
    # Acked-by, Tested-by, ...). Populated at ingest time. Empty for
    # articles with no such trailers. Indexed for cross-reference
    # surfaces (issue #97 slices 2+3: per-subsystem active reviewers,
    # per-author "reviewed by this person").
    trailers: Mapped[list[ArticleTrailer]] = relationship(
        back_populates="article", cascade="all, delete-orphan"
    )


_CANONICAL_PATCH_INPUTS = ("subject", "patch_series_position", "patch_series_key")


def _canonical_patch_of(values) -> bool:
    # Imported here: mimir.patch_subjects imports this module.
    from mimir import patch_subjects

    return patch_subjects.is_canonical_patch(
        SimpleNamespace(**{name: values.get(name) for name in _CANONICAL_PATCH_INPUTS})
    )


@event.listens_for(Article, "before_update")
def _recompute_canonical_patch(mapper, connection, target) -> None:
    from mimir.patch_subjects import is_canonical_patch

    target.canonical_patch = is_canonical_patch(target)


class ArticleList(Base):
    """Per-inbox presence of an Article. (epoch, commit_sha) point at
    the blob in *this* inbox's mirror, different mirrors commit the
    same message under different SHAs."""

    __tablename__ = "article_lists"
    __table_args__ = (
        # Every consumer asks an inbox-scoped question: the roots in
        # this inbox, whether this article is one, how many rows share
        # a root here.
        Index("ix_article_lists_thread_root", "inbox_id", "thread_root_id"),
    )

    article_id: Mapped[int] = mapped_column(
        ForeignKey("articles.id", ondelete="CASCADE"), primary_key=True
    )
    inbox_id: Mapped[int] = mapped_column(
        ForeignKey("inboxes.id", ondelete="CASCADE"), primary_key=True, index=True
    )
    epoch: Mapped[str] = mapped_column(String)
    commit_sha: Mapped[str] = mapped_column(String)
    # Materialised thread root for this article IN THIS INBOX. Roots
    # point at themselves, so `thread_root_id == article_id` is the
    # root test. NULL means "not yet computed" (the column predates the
    # backfill for a given row), NOT "is a root"; readers fall back to
    # `threading.find_thread_root`'s recursive CTE while it is NULL.
    # Per-inbox rather than on `articles` because threading is
    # inbox-scoped: a cross-posted reply can hang off a root that
    # exists in only one of its inboxes and be its own root in the
    # other.
    thread_root_id: Mapped[int | None] = mapped_column(
        ForeignKey("articles.id", ondelete="SET NULL"), nullable=True
    )

    article: Mapped[Article] = relationship(
        back_populates="lists", foreign_keys=[article_id]
    )
    inbox: Mapped[Inbox] = relationship()


class IngestState(Base):
    __tablename__ = "ingest_state"

    inbox_id: Mapped[int] = mapped_column(
        ForeignKey("inboxes.id", ondelete="CASCADE"), primary_key=True
    )
    epoch: Mapped[str] = mapped_column(String, primary_key=True)
    last_commit_sha: Mapped[str | None] = mapped_column(String)

    inbox: Mapped[Inbox] = relationship(back_populates="ingest_states")


class BackfillRun(Base):
    """One run of a chunked backfill, so an interrupted run resumes
    where it stopped. Owned by `mimir.backfill_runs`.

    `cursor` is the lowest article id whose batch has committed (NULL
    until the first batch does); the walk continues at `id < cursor`.
    It is written in the same WriteOp as that batch, the pattern
    `IngestState.last_commit_sha` uses. `examined` counts across every
    session of the run. A run with `finished_at` set walked to the
    oldest article and is never resumed.
    """

    __tablename__ = "backfill_runs"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String)
    params_key: Mapped[str] = mapped_column(String)
    cursor: Mapped[int | None] = mapped_column(nullable=True)
    examined: Mapped[int] = mapped_column(default=0)
    started_at: Mapped[datetime] = mapped_column(DateTime)
    updated_at: Mapped[datetime] = mapped_column(DateTime)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    __table_args__ = (
        # At most one unfinished run per backfill and parameter set;
        # finished runs accumulate as history.
        Index(
            "ux_backfill_runs_unfinished",
            "name",
            "params_key",
            unique=True,
            sqlite_where=text("finished_at IS NULL"),
        ),
        # Never reuse an id. `--restart` deletes the newest row and
        # inserts another, which a plain INTEGER PRIMARY KEY would give
        # the same id, so a chunk of the discarded run still in flight
        # (more than one long worker) could advance or finish the new
        # one.
        {"sqlite_autoincrement": True},
    )


class CacheEntry(Base):
    """Cross-process cache for slow dashboard queries. JSON values
    only, see `mimir.cache` for the encoder/decoder."""

    __tablename__ = "cache"

    key: Mapped[str] = mapped_column(String, primary_key=True)
    value: Mapped[str] = mapped_column(Text)
    expires_at: Mapped[int] = mapped_column(index=True)


class InboxAddressObservation(Base):
    """Per-(inbox, address) tally of list-shaped addresses observed in
    To/Cc of messages archived in this inbox. Used to auto-promote
    `Inbox.list_address` once an inbox accumulates a clear modal
    address, bootstraps canonical resolution without hardcoding
    name→address mappings.

    Conservative filter (`canonical.is_list_address`) keeps personal
    addresses, vendor auto-replies, and bot accounts out of the tally.
    """

    __tablename__ = "inbox_address_observations"

    inbox_id: Mapped[int] = mapped_column(
        ForeignKey("inboxes.id", ondelete="CASCADE"), primary_key=True
    )
    address: Mapped[str] = mapped_column(String, primary_key=True)
    count: Mapped[int] = mapped_column(default=0)
    last_seen: Mapped[datetime] = mapped_column()


class ArticleFile(Base):
    """One (article, file-path) pair extracted from a patch body's
    `diff --git a/<path> b/<path>` headers. Composite PK so each
    pair is unique; backfill / re-ingest stays idempotent without
    a UNIQUE constraint song-and-dance.

    Why only diffs and not free-text path mentions in cover letters:
    `diff --git` is a strong signal (machine-generated, unambiguous),
    whereas prose-shaped mentions like "we should touch fs/foo/" are
    high-noise. The cost of missing those is that the "other
    patches touching X" sidebar under-represents discussion-only
    threads, acceptable trade for high-precision matches."""

    __tablename__ = "article_files"

    article_id: Mapped[int] = mapped_column(
        ForeignKey("articles.id", ondelete="CASCADE"), primary_key=True
    )
    # Path as it appears after `b/` in the `diff --git` line. We
    # store the literal string; downstream glob-matching against
    # MAINTAINERS' `F:` patterns interprets directory semantics.
    # Indexed for the "other patches touching <path>" reverse query.
    path: Mapped[str] = mapped_column(String, primary_key=True, index=True)
    # Lines the patch adds and removes in this file, from its diff hunks
    # (#939). NULL is "not counted": a row stored before the counts
    # existed, or a malformed hunk. 0 is a real count (a binary file, a
    # pure rename, a mode change).
    insertions: Mapped[int | None] = mapped_column(default=None)
    deletions: Mapped[int | None] = mapped_column(default=None)

    article: Mapped[Article] = relationship(back_populates="files")


class ArticleTrailer(Base):
    """One review-attestation trailer (Reviewed-by, Acked-by, Tested-by,
    ...) extracted from a message body. Multiple rows per article when
    a patch carries several trailers; an own primary key (rather than a
    composite (article_id, role, address)) because the same person can
    appear under more than one role on the same patch (Reported-by +
    Tested-by) and we want both rows.

    `address_normalized` is the lowercased address; the original casing
    is preserved in `address` for display fidelity. Indexed on
    `(role, address_normalized)` so the per-author "Reviewed by this
    person" query (slice 3) is a tight index scan, and on `article_id`
    for the per-message lookup the cascade already implies.

    Redaction is a render-time concern, not a storage one: the address
    is stored verbatim and the allowlist is consulted only when
    rendering. See CONTEXT.md "Redaction is a display-time decision"."""

    __tablename__ = "article_trailers"

    id: Mapped[int] = mapped_column(primary_key=True)
    article_id: Mapped[int] = mapped_column(
        ForeignKey("articles.id", ondelete="CASCADE"),
        index=True,
    )
    # Canonical capitalisation per `parser.INDEXED_TRAILER_ROLES`
    # (e.g. "Reviewed-by"). The body's original casing is lost here;
    # the rendered trailer in the message body keeps it.
    role: Mapped[str] = mapped_column(String)
    name: Mapped[str] = mapped_column(String, default="")
    address: Mapped[str] = mapped_column(String)
    address_normalized: Mapped[str] = mapped_column(String)

    article: Mapped[Article] = relationship(back_populates="trailers")

    __table_args__ = (
        # Per-person reverse lookup ("everything Reviewed-by alice@x"):
        # role first because slice 3 always knows the role from the URL
        # ("/reviewers/<addr>" filters role IN (Reviewed-by, Acked-by, …)),
        # then equality on address_normalized.
        Index(
            "ix_article_trailers_role_addr",
            "role",
            "address_normalized",
        ),
    )


class Subsystem(Base):
    """One MAINTAINERS section (e.g. "BCACHEFS"). Replaced wholesale
    when MAINTAINERS changes or a reload is forced. The upstream file
    is the source of truth; mimir's table is a cached projection. The broker
    runs `DELETE FROM subsystems` (cascades to paths, maintainers and lists)
    then re-inserts; idempotent and avoids drift if the upstream file
    renames or removes entries.

    `name` is the section title verbatim, which means uppercase ASCII
    in current usage but the schema permits arbitrary Unicode. `status`
    is the `S:` field (`Supported`, `Maintained`, `Odd Fixes`, `Orphan`,
    `Obsolete`); NULL for sections that omit it (rare but legal)."""

    __tablename__ = "subsystems"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String, index=True)
    status: Mapped[str | None] = mapped_column(String, nullable=True)

    paths: Mapped[list[SubsystemPath]] = relationship(
        back_populates="subsystem", cascade="all, delete-orphan"
    )
    maintainers: Mapped[list[SubsystemMaintainer]] = relationship(
        back_populates="subsystem", cascade="all, delete-orphan"
    )
    lists: Mapped[list[SubsystemList]] = relationship(
        back_populates="subsystem", cascade="all, delete-orphan"
    )


class SubsystemPath(Base):
    """One `F:` (include) or `X:` (exclude) glob from a MAINTAINERS
    section. The literal MAINTAINERS-shaped string is stored
    (trailing slash, brace expansion, etc.), interpretation lives
    in the future glob-matcher, not in the schema."""

    __tablename__ = "subsystem_paths"

    id: Mapped[int] = mapped_column(primary_key=True)
    subsystem_id: Mapped[int] = mapped_column(
        ForeignKey("subsystems.id", ondelete="CASCADE"), index=True
    )
    glob: Mapped[str] = mapped_column(String)
    # True for `X:` (exclude) lines, False for `F:` (include).
    is_exclude: Mapped[bool] = mapped_column(default=False)

    subsystem: Mapped[Subsystem] = relationship(back_populates="paths")


class SubsystemMaintainer(Base):
    """One personal `M:` (maintainer) or `R:` (reviewer) entry.
    `L:` list contacts live separately in SubsystemList and do not
    contribute to the personal-address display allowlist."""

    __tablename__ = "subsystem_maintainers"

    id: Mapped[int] = mapped_column(primary_key=True)
    subsystem_id: Mapped[int] = mapped_column(
        ForeignKey("subsystems.id", ondelete="CASCADE"), index=True
    )
    # `M` or `R`. Indexed because the "maintainers only" filter on a
    # subsystem page is the common read.
    role: Mapped[str] = mapped_column(String, index=True)
    # Display name from the entry; empty string when the source had a
    # bare address (rare but legal).
    name: Mapped[str] = mapped_column(String, default="")
    address: Mapped[str] = mapped_column(String, index=True)

    subsystem: Mapped[Subsystem] = relationship(back_populates="maintainers")


class SubsystemList(Base):
    """One normalized MAINTAINERS `L:` contact per subsystem.

    A list can serve several sections, and a section can name several
    lists. Address-first lookup supports inbox ownership; the separate
    subsystem index supports the replace-all delete cascade.
    """

    __tablename__ = "subsystem_lists"

    address: Mapped[str] = mapped_column(String, primary_key=True)
    subsystem_id: Mapped[int] = mapped_column(
        ForeignKey("subsystems.id", ondelete="CASCADE"), primary_key=True, index=True
    )
    subsystem: Mapped[Subsystem] = relationship(back_populates="lists")


class Mailmap(Base):
    """One `.mailmap` email pair from the kernel tree: a retired or
    alternate address and the canonical address it maps to, both
    lowercased. Replaced wholesale with the subsystems projection in
    the same transaction, so the two never disagree. One hop only: a
    value is never looked up again as a key."""

    __tablename__ = "mailmap"

    old_address: Mapped[str] = mapped_column(String, primary_key=True)
    address: Mapped[str] = mapped_column(String)


class MainlineState(Base):
    """Tracks which version of the mainline tree (Linus's `linux.git`)
    we last interacted with. One row keyed by tree_name so the
    schema permits future mirroring of multiple trees (linux-stable,
    linux-next) without a migration.

    Two independent cursors:
    - `last_commit_sha`, the git object id of the MAINTAINERS BLOB at
      the last load, plus `:<mailmap blob id>` when the tree has a
      `.mailmap`, `:<blob id of mainline.LOCAL_MAILMAP>` when that is
      non-empty, and `:p<maintainers.PARSER_REVISION>` (built by
      `mainline.compose_rules_key`). Lets `update-mainline` skip the parse step, and
      the ~15k-row replace it drives, unless one input's CONTENT
      changed. A `.mailmap`-only change therefore reruns the replace
      and rotates the message-page ETags. It held the tree HEAD until 2026-07-29, which meant
      every push to Linus's tree triggered a full reparse and rewrote
      the subsystems triple to identical values. The name is kept
      (avoiding a migration for a column whose shape is unchanged: a
      40-hex sha either way, and a stale head sha simply mismatches
      once and self-corrects on the next load).
    - `commits_walked_to_sha`, the most recent commit the
      `Link:`-trailer walker has processed. Independent of the
      MAINTAINERS cursor because MAINTAINERS only changes when
      that one file does, but the commit walker has new work on
      almost every tick. Walker is incremental: the next run
      starts after this SHA.

    The distinction is load-bearing beyond the reparse cost: the web
    tier reads `last_commit_sha` as the subsystem-rule version in its
    page ETags (`web.routes._validators`), so a cursor that tracked
    HEAD rotated every message page's validator on every push.
    """

    __tablename__ = "mainline_state"

    tree_name: Mapped[str] = mapped_column(String, primary_key=True)
    last_commit_sha: Mapped[str | None] = mapped_column(String, nullable=True)
    commits_walked_to_sha: Mapped[str | None] = mapped_column(
        String,
        nullable=True,
    )
    last_walked_at: Mapped[datetime | None] = mapped_column(
        DateTime,
        nullable=True,
    )
    # A rebasing tree's last rebuild: non-merge commits it walked (for
    # linux-next, everything beyond Linus's HEAD) and how many of them
    # link a message. Written in the rebuild's own transaction, so they
    # always describe the rows /merge-window shows (#703). NULL until
    # the first rebuild after the migration, and for non-rebasing trees.
    walked_commits: Mapped[int | None] = mapped_column(nullable=True)
    walked_linked: Mapped[int | None] = mapped_column(nullable=True)


class MainlineCommit(Base):
    """One (commit, referenced message-id) pair extracted from a
    `Link:` (any URL `msgid_from_url` resolves) or `Message-ID:` trailer in a
    mainline-tree commit message.

    Composite PK so a commit can carry multiple `Link:` trailers
    (rare but legal, a fix referencing two prior reports, say), and
    so each tree keeps its own row for the same commit. A patch is
    normally applied in a subsystem tree, then merged into Linus's
    tree with the same SHA; without `tree_name` in the key the first
    tree to record it owned the row and the Linus insert was ignored,
    so the patch never showed as landed (#673).
    `message_id` is indexed because the patch-page lookup is "given
    this article's message_id, do we have any commits that applied
    it?", the read of record.

    `tree_name` is also indexed on its own for the per-tree reads
    and the linux-next delete, which do not lead with `commit_sha`.

    `committed_at` is the commit's commit-time in UTC, what we
    render as "Applied as <sha> on <date>" on the patch page.
    """

    __tablename__ = "mainline_commits"

    commit_sha: Mapped[str] = mapped_column(String, primary_key=True)
    message_id: Mapped[str] = mapped_column(
        String,
        primary_key=True,
        index=True,
    )
    tree_name: Mapped[str] = mapped_column(String, primary_key=True, index=True)
    committed_at: Mapped[datetime] = mapped_column()


class RobotsRule(Base):
    """One row per `User-agent:` stanza in the rendered `/robots.txt`.
    The `*` stanza is the structural default. Migrations seed its
    policy; `mimir.robots.reset_rules` restores the current defaults.
    Per-bot rows added via
    `admin robots add <ua>` produce additional stanzas (e.g. a
    `User-agent: GPTBot` block).

    `disallow_paths` is a JSON list of strings; each renders as one
    `Disallow:` line. NULL or `[]` plus NULL `crawl_delay` plus NULL
    `content_signals` is a no-op row (skipped at render time so a row
    never produces a stanza with only `User-agent:` and nothing else).

    `content_signals` is a JSON dict of `key: "yes" | "no"` over the
    Cloudflare-proposed Content-Signal keys (`search`, `ai-input`,
    `ai-train`). Rendered as one `Content-Signal: k=v, k=v` line
    between `User-agent:` and `Crawl-delay:`/`Disallow:`. Operators
    set per stanza via `admin robots {add,update} <ua>
    --content-signal …`.
    """

    __tablename__ = "robots_rules"

    user_agent: Mapped[str] = mapped_column(String, primary_key=True)
    crawl_delay: Mapped[int | None] = mapped_column(nullable=True)
    disallow_paths: Mapped[list[str] | None] = mapped_column(
        JSON,
        nullable=True,
    )
    content_signals: Mapped[dict[str, str] | None] = mapped_column(
        JSON,
        nullable=True,
    )


class TrafficRule(Base):
    """One operator-defined request class (`mimir admin traffic`), applied
    by `mimir.web.traffic_gate` to requests that present as browsers.

    Every match column is optional and the set ones are ANDed; a rule with
    none is refused by `mimir.traffic_rules.validate_rule`. Matching is
    equality or substring only, never a regex, because every value is
    compared against attacker-chosen header text.

    `slot` is the rule's fixed bucket in the shared rules file: the file
    layout is fixed by `mimir.traffic_rules.SLOTS` and must not change as rules
    come and go. Times are Unix seconds (UTC by definition), which keeps
    the lifecycle arithmetic in `mimir.traffic_rules.rule_state` free of
    timezone handling.
    """

    __tablename__ = "traffic_rules"
    # Never reuse a removed rule's id: (id, created_at) is the owner tag
    # of its bucket slot, so a reused id could inherit the old tokens.
    __table_args__ = {"sqlite_autoincrement": True}

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String, unique=True)
    slot: Mapped[int] = mapped_column(unique=True)
    enabled: Mapped[bool] = mapped_column(default=True)
    # observe | budget | deny
    mode: Mapped[str] = mapped_column(String)
    per_minute: Mapped[int | None] = mapped_column(nullable=True)
    ua_exact: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)
    ua_contains: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)
    accept_language: Mapped[str | None] = mapped_column(String, nullable=True)
    sec_fetch_site: Mapped[str | None] = mapped_column(String, nullable=True)
    sec_fetch_mode: Mapped[str | None] = mapped_column(String, nullable=True)
    sec_fetch_dest: Mapped[str | None] = mapped_column(String, nullable=True)
    # absent | present | NULL (either)
    referrer: Mapped[str | None] = mapped_column(String, nullable=True)
    path_prefix: Mapped[str | None] = mapped_column(String, nullable=True)
    path_not: Mapped[str | None] = mapped_column(String, nullable=True)
    disable_at: Mapped[int | None] = mapped_column(nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[int] = mapped_column()
    updated_at: Mapped[int] = mapped_column()


class ParseFailure(Base):
    """One row per (inbox, epoch, commit_sha) whose `m` blob couldn't
    be parsed. Persisted so the operator can enumerate them and replay
    after a parser fix instead of scanning ingest logs.

    Cleared automatically when the same commit later parses cleanly
    (via `flask --app mimir admin failures replay` or a re-walk).
    """

    __tablename__ = "parse_failures"

    inbox_id: Mapped[int] = mapped_column(
        ForeignKey("inboxes.id", ondelete="CASCADE"), primary_key=True
    )
    epoch: Mapped[str] = mapped_column(String, primary_key=True)
    commit_sha: Mapped[str] = mapped_column(String, primary_key=True)
    # Exception type name (e.g. "MessageTooLarge", "ValueError"). Indexed
    # so `failures list --error-class X` is cheap even at 10k+ rows.
    error_class: Mapped[str] = mapped_column(String, index=True)
    error_message: Mapped[str] = mapped_column(Text)
    first_seen: Mapped[datetime] = mapped_column()
    last_attempt: Mapped[datetime] = mapped_column()
    attempts: Mapped[int] = mapped_column(default=1)
