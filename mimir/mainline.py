"""Mainline-tree indexing: end-to-end ownership of the mainline
tree's two derived surfaces.

Two sub-areas, one concern (the mainline tree, end to end):

- **Walker.** `extract_message_ids` + `walk_commits` scan commit
  messages for `Link:` and `Message-ID:` trailers naming a posted
  patch and write them to `mainline_commits` so a patch page can render
  "Applied as `<sha>` on <date>".
- **Orchestration.** `update_mainline` is the operator-facing entry
  point: optionally `git fetch`, reload MAINTAINERS, walk for
  trailers. Called by the `mimir update-mainline` CLI and the
  Phase 2.3 broker handler.

Splitting orchestration off into its own module would scatter
state coupled to the same tree (the `MainlineState` row, the
`tree_path` resolution, the trailer regex) and force every caller
to learn two paths. Keeping it together follows the same shape as
`mimir/inboxes.py` (bootstrap + CRUD + observe in one place).
"""

import io
import logging
import re
import subprocess
from collections.abc import Callable
from concurrent.futures import Future
from datetime import UTC, datetime
from email.utils import getaddresses, parseaddr
from itertools import batched
from pathlib import Path
from typing import TYPE_CHECKING

from dulwich.mailmap import read_mailmap
from dulwich.objects import Blob
from dulwich.repo import Repo
from pydantic import BaseModel, Field
from sqlalchemy import delete, insert, select, tuple_
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from mimir import maintainers
from mimir.broker.writes import WriteFuture, WriteOp
from mimir.canonical import normalize_address
from mimir.config import settings
from mimir.datetime_utils import aware_utc

if TYPE_CHECKING:
    from mimir.config import TreeConfig
from mimir.extensions import SessionLocal
from mimir.models import (
    Mailmap,
    MainlineCommit,
    MainlineState,
    Subsystem,
    SubsystemList,
    SubsystemMaintainer,
    SubsystemPath,
)
from mimir.msgid_url import msgid_from_url

logger = logging.getLogger(__name__)


# A commit names the posted patch it came from in one of two trailers:
#   Link: <URL naming a Message-ID>   (hosts and shapes: `msgid_from_url`)
#   Message-ID: <msgid>               (`git am --message-id`)
# A `Link:` URL is resolved by `msgid_from_url`, the same function the
# body linkifier uses, so the two cannot disagree on a host (#668).
# Other `Link:` targets (GitHub issues, bugzilla) resolve to None.
_TRAILER_RE = re.compile(
    r"^(?:Link:\s+(?P<url>\S+)|Message-ID:\s*<?(?P<msgid>[^<>\s]+@[^<>\s]+?)>?)\s*$",
    re.MULTILINE | re.IGNORECASE,
)


def extract_message_ids(commit_message: bytes) -> list[str]:
    """Return every msgid this commit message names in a `Link:` or
    `Message-ID:` trailer, in source-file order, deduped.
    Returns `[]` when no trailers match. Decoding is UTF-8 with
    surrogate-escape so a non-decodable byte in a commit message
    doesn't crash the walker.

    Real-world commits sometimes carry the same Message-ID twice
    (e.g. one Link with the `/r/` slug and another with `/all/`, or
    a stable-cherry-pick that copies the original trailer alongside
    an Upstream: line that's itself a Link). Without dedup those
    duplicates land as parallel insert rows and trip the
    `(commit_sha, message_id, tree_name)` primary key, aborting the whole
    batch, observed against linux.git commit 9e8e8912b05f."""
    text = commit_message.decode("utf-8", errors="surrogateescape")
    # A bare `Message-ID:` is only a claim inside the trailer block (the
    # final paragraph); higher up it is a quoted mail header, e.g. a
    # bug report pasted into the body. `Link:` keeps matching anywhere,
    # as it always has.
    trailer_block_start = text.rstrip().rfind("\n\n")
    seen: set[str] = set()
    out: list[str] = []
    for m in _TRAILER_RE.finditer(text):
        if m["msgid"] and m.start() < trailer_block_start:
            continue
        mid = m["msgid"] or msgid_from_url(m["url"])
        if mid is None or mid in seen:
            continue
        seen.add(mid)
        out.append(mid)
    return out


class WalkResult(BaseModel):
    """Outcome counters for one `walk_commits` invocation."""

    commits_seen: int = 0
    # Commits with at least one extractable `Link:` trailer.
    linked: int = 0
    # Rows written (a commit with N trailers contributes N rows).
    rows_inserted: int = 0
    last_walked_sha: str | None = None


def walk_commits(
    session: Session,
    tree_path: Path,
    tree_name: str = "linus",
    *,
    writer,
    batch_size: int = 100,
    branch: str = "HEAD",
    rebases: bool = False,
    exclude_from: bytes | None = None,
    rewalk: bool = False,
) -> WalkResult:
    """Walk new commits on `tree_path`, extract `Link:` trailers,
    insert `mainline_commits` rows.

    Phase 3 of the two-pool restructure
    (`_claude/specs/2026-05-29-broker-two-pool-design.md`): writes
    dispatch through `writer` (a `WriterThread`) via
    `_submit_mainline_batch` and `_submit_mainline_cursor_update`.
    `batch_size` is operator-tunable via
    `settings.mainline_commit_batch_size` (default 100); each
    batch's future is waited before composing the next batch so
    the writer lock hold per batch is short (~30-80 ms) rather
    than one continuous multi-minute transaction.

    `session` is a query_only SQLAlchemy session from the active
    ReadSessionPool; it is used for reads only (MainlineState fetch,
    branch-ref resolution) and must not be committed for writes here.

    When `rebases=True`: the full walk collects the tree's rows in
    memory, then one WriteOp applies the difference against the live
    rows (`_submit_mainline_rebuild`). Readers see the previous set
    until that commit and the new set after it, never a partial tree,
    and a walk that raises first changes nothing (#671).

    When `rebases=False` (default): incremental SHA-cursor walk. The
    cursor on `MainlineState.commits_walked_to_sha` is advanced past
    the last seen SHA so the next tick only sees commits since the
    prior run. Missing-cursor defensive rewalk stays in place.

    `branch` selects which ref to walk. Defaults to HEAD; override
    for trees like akpm/mm where the canonical pickup signal lives on
    a non-HEAD branch (e.g. `mm-stable`). Missing branch falls back
    to HEAD with a warning log.

    `exclude_from` (bytes SHA of another tree's HEAD): when set AND
    the SHA is reachable in this repo's
    objectstore (typically via `--reference linus.git`'s alternates),
    the walker also excludes commits reachable from this SHA. The
    intended use is `linus_head`, so non-Linus trees walk only
    commits divergent from Linus instead of the whole shared history.
    Pure perf win on first walks; on subsequent cursor-based walks
    the combined exclude is at least as tight as the cursor alone.

    Applied to `rebases=True` trees too. Their rows for commits Linus
    already has are deleted at the next rebuild, which nothing reads:
    the Linus row decides LANDED, and the per-tree timeline that once
    showed them was dropped in 2.5. Without it linux-next walked its
    whole history daily and, once each tree kept its own rows (#673),
    stored a row for nearly every linked commit in Linus's tree.

    Known trade-off (rebases=False): a patch picked up by Linus first
    and back-merged into a subsystem tree later (e.g. a backport
    into a -stable lane) won't get a row for the subsystem tree
    because `exclude_from` blocks the back-merged commit. Acceptable
    for the curated subsystem-tree set where forward flow dominates;
    operators adding a stable / longterm tree should consider this.

    First-run behaviour (rebases=False, no exclude_from): walks the
    entire history. On a full Linus tree that's ~1.5M commits and
    takes minutes. Operator can scope the initial run by setting
    `commits_walked_to_sha` manually (e.g. to a recent release tag)
    if they only care about recent history."""
    with Repo(str(tree_path)) as repo:
        state = session.get(MainlineState, tree_name)
        if state is None:
            state = MainlineState(tree_name=tree_name)
            session.add(state)

        # Resolve the branch ref. HEAD is the common case; named branches
        # are used for trees like akpm/mm where the canonical work lives
        # on a non-default ref. A missing named branch degrades gracefully
        # to HEAD rather than crashing, because a tree config error should
        # not halt other trees' indexing on the same tick. An empty repo
        # (no commits at all) produces a WalkResult with zero commits.
        branch_ref: bytes | None
        if branch == "HEAD":
            try:
                branch_ref = repo.head()
            except KeyError:
                branch_ref = None
        else:
            try:
                branch_ref = repo.refs[f"refs/heads/{branch}".encode()]
            except KeyError:
                logger.warning(
                    "mainline: branch %s missing in %s; falling back to HEAD",
                    branch,
                    tree_path,
                )
                try:
                    branch_ref = repo.head()
                except KeyError:
                    branch_ref = None

        if branch_ref is None:
            # Empty repo or missing ref: nothing to walk. The read-only
            # session has no pending writes so no commit needed; return
            # early with zero counts. Note: the rebases=True DELETE WriteOp
            # has not been submitted yet at this point; that block comes
            # after this guard.
            return WalkResult()

        exclude: list[bytes] = []
        # A force-pushed tree is walked in full every time and its rows
        # are replaced in one step after the walk (see the docstring), so
        # it has no cursor to resume from.
        if not rebases:
            # Incremental cursor walk. Skip commits already recorded in
            # the prior run by excluding the last-seen SHA. If the cursor
            # SHA no longer exists (force-push, shallow re-clone), re-walk
            # from scratch: we'd rather re-insert against ON CONFLICT than
            # crash and stall the tree.
            # `rewalk` reads past the cursor once, for a trailer-pattern
            # fix that must reach commits already walked (#668).
            since = None if rewalk else state.commits_walked_to_sha
            if since:
                try:
                    repo[since.encode()]
                    exclude.append(since.encode())
                except KeyError:
                    logger.warning(
                        "mainline: cursor SHA %s missing from %s; rewalking",
                        since,
                        tree_path,
                    )

        # Additional shortcut: skip commits reachable from another
        # tree's head when supplied (typically `linus_head` so non-
        # Linus trees walk only divergent commits). KeyError means
        # this repo's objectstore doesn't have the SHA, e.g. no
        # --reference linus.git on clone; falling back to a full
        # walk is the right safety net (slower, still correct).
        if exclude_from is not None:
            try:
                repo[exclude_from]
                exclude.append(exclude_from)
            except KeyError:
                logger.debug(
                    "mainline: exclude_from %s not in %s; walking full history",
                    exclude_from.decode("ascii", errors="replace"),
                    tree_path,
                )

        # dulwich's reverse=True walker emits oldest-first, which is what
        # we want: advance the SHA cursor monotonically so the next tick
        # only picks up commits appended after this one.
        walker = repo.get_walker(include=[branch_ref], exclude=exclude, reverse=True)

        result = WalkResult(
            last_walked_sha=None if rebases else state.commits_walked_to_sha
        )
        pending_rows: list[dict] = []
        # rebases=True: every row of the walk, keyed like the table's PK
        # within one tree; merge-graph re-emissions collapse here.
        walked_rows: dict[tuple[str, str], dict] = {}
        # rebases=True: non-merge commits walked, and how many link a
        # message, for /merge-window's coverage line (#703). Merges are
        # left out to match `git rev-list --no-merges`.
        non_merge_seen = 0
        non_merge_linked = 0
        # Tracks the SHA of the last commit processed; updated per commit
        # in the main loop and used for the post-walk cursor WriteOp.
        last_seen_sha_for_cursor: str | None = result.last_walked_sha

        def flush() -> None:
            """Submit the current pending_rows batch via the writer and
            wait for the commit before clearing the buffer.

            Phase 3: writes go through _submit_mainline_batch rather than
            inline session.execute + session.commit. The cursor update is
            deferred to the post-walk submission so the cursor only
            advances after ALL batches for this tree have committed."""
            nonlocal pending_rows
            if not pending_rows:
                return
            # _submit_mainline_batch ignores rows this tree already holds
            # (see its insert's comment). Wait on the future so we don't
            # compose the next batch until this one has committed: that
            # preserves the resume-from-cursor invariant
            # (last_seen_sha_for_cursor only advances after this batch is
            # durable).
            _submit_mainline_batch(writer, tree_name, pending_rows).result(timeout=60)
            pending_rows = []

        for entry in walker:
            commit = entry.commit
            sha = commit.id.decode("ascii")
            result.commits_seen += 1
            last_seen_sha_for_cursor = sha

            msgids = extract_message_ids(commit.message)
            if len(commit.parents) < 2:
                non_merge_seen += 1
                non_merge_linked += bool(msgids)
            if msgids:
                result.linked += 1
                committed_at = datetime.fromtimestamp(
                    commit.commit_time,
                    tz=UTC,
                )
                for mid in msgids:
                    row = {
                        "commit_sha": sha,
                        "message_id": mid,
                        "tree_name": tree_name,
                        "committed_at": committed_at,
                    }
                    if rebases:
                        walked_rows.setdefault((sha, mid), row)
                    else:
                        pending_rows.append(row)
                    result.rows_inserted += 1

            if result.commits_seen % batch_size == 0:
                flush()
                logger.info(
                    "mainline: walked %d commits (%d linked, %d rows) on %s",
                    result.commits_seen,
                    result.linked,
                    result.rows_inserted,
                    tree_name,
                )

        # Tail flush: submit any remaining rows that didn't fill a complete
        # batch. A rebasing tree applies its whole walk in one WriteOp.
        flush()
        if rebases:
            _submit_mainline_rebuild(
                writer,
                tree_name,
                walked_rows,
                walked=(non_merge_seen, non_merge_linked),
            ).result(timeout=300)

        # Cursor update: submit the final WriteOp advancing
        # MainlineState.commits_walked_to_sha to the last commit seen. This
        # is the FINAL WriteOp per tree; submitting it after all batches
        # have committed preserves resume semantics: a crash between the
        # last batch and the cursor leaves the cursor at the pre-walk value,
        # so the next tick re-walks the just-inserted commits idempotently
        # via on_conflict_do_nothing.
        #
        # Only submit when we actually advanced (last_seen_sha_for_cursor
        # differs from the initial value stored in result.last_walked_sha):
        # - rebases=True, no commits: both are None (skip).
        # - rebases=True, walked N commits: result.last_walked_sha is None,
        #   last_seen_sha_for_cursor is the final SHA (submit).
        # - rebases=False, no new commits: both equal the old cursor (skip).
        # - rebases=False, walked N commits: they differ (submit).
        if last_seen_sha_for_cursor is not None and (
            last_seen_sha_for_cursor != result.last_walked_sha
        ):
            _submit_mainline_cursor_update(
                writer, tree_name, last_seen_sha_for_cursor
            ).result(timeout=60)

        return result


class TreeWalkResult(BaseModel):
    """Per-tree outcome of one update_mainline tick."""

    skipped: bool = False  # walk_every_seconds not yet elapsed
    last_walked_seconds_ago: int | None = None
    walk_interval_seconds: int | None = None
    ok: bool = True  # False when an exception was caught
    error: str | None = None
    commits_seen: int = 0
    commits_linked: int = 0
    rows_inserted: int = 0


class UpdateMainlineResult(BaseModel):
    """Aggregate outcome of one `update_mainline` invocation across
    every configured tree. Existing fields (`maintainers_ran`,
    `subsystems_loaded`, `mainline_head`, etc.) survive for the
    Linus-only MAINTAINERS reparse path. Per-tree details live in
    `trees`."""

    maintainers_ran: bool = False
    maintainers_unchanged: bool = False
    subsystems_loaded: int = 0
    mainline_head: str | None = None

    commits_ran: bool = False
    commits_seen: int = 0
    commits_linked: int = 0
    rows_inserted: int = 0

    trees: dict[str, TreeWalkResult] = Field(default_factory=dict)


def resolve_tree_path(tree: TreeConfig) -> Path:
    """A tree's mirror path, made absolute against the project root.
    Shared by the walker and the readers of a mirror (the merge-window
    page reads Linus's tags), so both open the same directory."""
    if tree.path.is_absolute():
        return tree.path
    # Late import: `PROJECT_ROOT` is a config-module constant but
    # importing it at module load creates a circular dependency with
    # the `Settings` instance.
    from mimir.config import PROJECT_ROOT

    return PROJECT_ROOT / tree.path


def _follow_configured_url(tree: TreeConfig, tree_path: Path) -> None:
    """Point an existing mirror at the URL in config. A mirror fetches
    from the remote recorded at clone time, so without this a changed
    `url` is silently ignored on every host that already has the mirror
    (#713). Only rewrites the remote when it differs."""
    current = subprocess.run(
        ["git", "-C", str(tree_path), "config", "--get", "remote.origin.url"],
        capture_output=True,
        text=True,
    ).stdout.strip()
    if current != tree.url:
        logger.warning(
            "mainline: %s fetched from %s; config says %s, switching",
            tree_path,
            current or "(no remote)",
            tree.url,
        )
        subprocess.run(
            ["git", "-C", str(tree_path), "remote", "set-url", "origin", tree.url],
            check=True,
        )


def _ensure_tree(
    tree: TreeConfig,
    *,
    reference: Path | None,
    skip_fetch: bool,
) -> Path:
    """Clone the tree on first run, fetch otherwise. Returns the
    resolved absolute tree path.

    `reference`: when set (typically the Linus tree path for every
    non-Linus tree), pass `--reference <reference>` to git clone so
    objects are shared across alternates. Marginal disk per non-Linus
    tree drops from ~10 GB to the divergent objects only. Caveat
    documented in CONTEXT.md: a corrupted reference clone breaks every
    dependent tree; recovery is re-cloning without --reference.

    `skip_fetch`: when True on an existing clone, no `git fetch`. CLI
    option for the operator who wants to re-run MAINTAINERS / Link-
    trailer passes against current HEAD without a network round-trip.
    """
    tree_path = resolve_tree_path(tree)

    if not tree_path.exists():
        tree_path.parent.mkdir(parents=True, exist_ok=True)
        cmd = ["git", "clone", "--mirror"]
        if reference is not None:
            cmd.extend(["--reference", str(reference)])
        # `--` stops git from interpreting an option-shaped URL as a
        # flag (same defensive pattern as `mimir.sync.clone_epoch`).
        cmd.extend(["--", tree.url, str(tree_path)])
        logger.info("mainline: cloning %s -> %s", tree.url, tree_path)
        subprocess.run(cmd, check=True)
        return tree_path

    if not skip_fetch:
        _follow_configured_url(tree, tree_path)
        logger.debug("mainline: fetching %s", tree_path)
        subprocess.run(
            ["git", "-C", str(tree_path), "fetch", "--quiet", "--prune"],
            check=True,
        )
    return tree_path


def _submit_mainline_batch(writer, tree_name: str, batch: list[dict]) -> WriteFuture:
    """Phase 3 of the two-pool restructure
    (`_claude/specs/2026-05-29-broker-two-pool-design.md`).

    Compose a WriteOp wrapping INSERT OR IGNORE for a batch of
    mainline commits and submit it to the writer. Returns the
    WriteFuture so the caller can wait on the commit before
    composing the next batch (preserves resume-from-cursor
    semantics: the cursor only advances after a batch's submitted
    future resolves).

    `batch` is a list of dicts matching the `mainline_commits`
    schema: `commit_sha`, `message_id`, `tree_name`, `committed_at`.
    Per-batch size is operator-tunable via
    `settings.mainline_commit_batch_size`.

    Empty batches are no-ops: return a pre-resolved future so
    the caller's `.result()` doesn't block."""
    if not batch:
        f: Future = Future()
        f.set_result(None)
        return f

    def _fn(conn):
        # The key includes `tree_name`, so the conflict only absorbs a
        # commit this same tree already recorded (a re-walk, or a merge
        # graph emitting it twice). Another tree's row for the same
        # commit is a separate row, never a conflict (#673).
        stmt = (
            sqlite_insert(MainlineCommit)
            .values(batch)
            .on_conflict_do_nothing(
                index_elements=["commit_sha", "message_id", "tree_name"]
            )
        )
        conn.execute(stmt)

    return writer.submit(
        WriteOp(label=f"mainline:{tree_name}:batch", fn=_fn),
    )


def _submit_mainline_rebuild(
    writer,
    tree_name: str,
    rows: dict[tuple[str, str], dict],
    *,
    walked: tuple[int, int],
) -> WriteFuture:
    """Replace a rebasing tree's rows with `rows` in one WriteOp, by
    difference: delete the live keys the walk no longer has, insert
    the walked keys the table lacks. The live set is read inside the
    WriteOp, on the writer's connection, so the comparison and the
    change are one transaction. Readers see the old set or the new
    one, and an unchanged tree writes nothing (#671).

    `walked` is (non-merge commits, of which linked) for the same walk,
    stored on `mainline_state` in this transaction so the coverage
    figure and the rows never describe different walks (#703).

    ponytail: one transaction sized by the day's difference; on a
    first walk or after a `--reference` loss it is the whole tree.
    Measure the writer hold time before splitting it."""

    def _fn(conn):
        key = tuple_(MainlineCommit.commit_sha, MainlineCommit.message_id)
        live = set(
            conn.execute(
                select(MainlineCommit.commit_sha, MainlineCommit.message_id).where(
                    MainlineCommit.tree_name == tree_name
                )
            ).tuples()
        )
        gone = sorted(live - rows.keys())
        new = [rows[k] for k in sorted(rows.keys() - live)]
        # Chunked to stay under SQLite's bound-parameter limit; all in
        # this one transaction.
        for chunk in batched(gone, 500):
            conn.execute(
                delete(MainlineCommit).where(
                    MainlineCommit.tree_name == tree_name, key.in_(chunk)
                )
            )
        for chunk in batched(new, 500):
            conn.execute(
                sqlite_insert(MainlineCommit)
                .values(list(chunk))
                .on_conflict_do_nothing(
                    index_elements=["commit_sha", "message_id", "tree_name"]
                )
            )
        seen, linked = walked
        conn.execute(
            sqlite_insert(MainlineState)
            .values(tree_name=tree_name, walked_commits=seen, walked_linked=linked)
            .on_conflict_do_update(
                index_elements=["tree_name"],
                set_={"walked_commits": seen, "walked_linked": linked},
            )
        )

    return writer.submit(
        WriteOp(label=f"mainline:{tree_name}:rebuild", fn=_fn),
    )


def _submit_mainline_cursor_update(
    writer,
    tree_name: str,
    last_commit_sha: str,
) -> WriteFuture:
    """Phase 3 of the two-pool restructure
    (`_claude/specs/2026-05-29-broker-two-pool-design.md`).

    Compose a WriteOp upserting the Link-trailer walker cursor
    (`MainlineState.commits_walked_to_sha`) for one tree, submit
    to the writer, return the future. Called AFTER all per-tree
    batch WriteOps have committed (their futures resolved); the
    cursor is the final WriteOp per tree so a crash between the
    last batch and the cursor leaves the next tick re-walking
    the just-inserted commits, which is idempotent because
    mainline_commits uses on_conflict_do_nothing on the
    (commit_sha, message_id, tree_name) PK.

    UPSERT: works whether MainlineState has a row for this tree
    yet or not. tree_name is the PK; on conflict, only
    commits_walked_to_sha is updated. last_commit_sha (the
    MAINTAINERS blob cursor) and last_walked_at are not touched
    here; they have their own write paths."""

    def _fn(conn):
        stmt = (
            sqlite_insert(MainlineState)
            .values(
                tree_name=tree_name,
                commits_walked_to_sha=last_commit_sha,
            )
            .on_conflict_do_update(
                index_elements=["tree_name"],
                set_={"commits_walked_to_sha": last_commit_sha},
            )
        )
        conn.execute(stmt)

    return writer.submit(
        WriteOp(label=f"mainline:{tree_name}:cursor", fn=_fn),
    )


def _submit_last_walked_at(
    writer,
    tree_name: str,
    now: datetime,
) -> WriteFuture:
    """Compose a WriteOp upserting the per-tree cadence timestamp
    (`MainlineState.last_walked_at`) for one tree, submit to the
    writer, return the future.

    This is the cadence write the scheduler's `update-mainline` tick
    advances on every successful per-tree walk.

    UPSERT: works whether MainlineState has a row for this tree yet
    or not. tree_name is the PK; on conflict, ONLY `last_walked_at`
    is updated. `last_commit_sha` (the MAINTAINERS blob cursor) and
    `commits_walked_to_sha` (the Link-trailer walker cursor) have
    their own write paths and must not be clobbered here."""

    def _fn(conn):
        stmt = (
            sqlite_insert(MainlineState)
            .values(tree_name=tree_name, last_walked_at=now)
            .on_conflict_do_update(
                index_elements=["tree_name"],
                set_={"last_walked_at": now},
            )
        )
        conn.execute(stmt)

    return writer.submit(
        WriteOp(label=f"update_mainline:last_walked_at:{tree_name}", fn=_fn),
    )


def _rules_cursor_content(stored: str | None) -> str | None:
    """The content half of a stored rules cursor: the rules key
    `compose_rules_key` builds from the load's inputs.

    The cursor is `<content>` normally and `<content>.<generation>`
    after a forced rebuild (see `_next_rules_cursor`). The reparse gate
    compares only this half, so a forced rebuild does not cost an extra
    reparse on the next natural tick."""
    if stored is None:
        return None
    return stored.split(".", 1)[0]


def _next_rules_cursor(stored: str | None, rules_key: str) -> str:
    """The cursor value to store for a rebuild that just happened.

    When the blob changed, the content itself is a new version, so the
    bare sha is enough. When it did NOT change, this rebuild can only be
    a `--force`, and re-storing the same value would be a lie to the one
    consumer that reads this as a version rather than as a gate: the web
    tier folds it into every message page and thread view's ETag as the
    subsystem-rule version. Freezing it there means `--force` rebuilds
    the rules, the origin renders the new subsystem lines, and the CDN
    plus every crawler keep serving the contradicted body off a 304
    forever, with no expiry able to break it. That is the 3.6.1 sitemap
    incident from the other side, reached through the recovery step the
    README documents for exactly this situation.

    A forced rebuild IS the operator asserting the rules may differ from
    what the bytes imply (a parser fix, a hand-repaired triple), so it
    gets a new generation."""
    if _rules_cursor_content(stored) != rules_key:
        return rules_key
    _, _, gen = (stored or "").partition(".")
    try:
        current = int(gen)
    except ValueError:
        # Two ways in. `gen` is "" on the FIRST force, because the
        # cursor is still a bare sha; that is the ordinary path. It is
        # non-numeric only on a hand-edited or corrupt row, and raising
        # there would leave `--force` permanently broken on that tree
        # while ordinary ticks kept silently no-opping, i.e. the
        # operator's documented recovery path dead for a reason they
        # cannot see. Restarting the count is recoverable and enough:
        # any new value moves the validator, which is the whole job.
        current = 0
    return f"{rules_key}.{current + 1}"


def _submit_maintainers_replace(
    writer,
    tree_name: str,
    rules_key: str,
    force: bool,
    sub_rows: list[dict],
    mailmap_rows: list[dict],
    path_rows_for: Callable[[list[int]], list[dict]],
    maintainer_rows_for: Callable[[list[int]], list[dict]],
    list_rows_for: Callable[[list[int]], list[dict]],
    loaded: int,
) -> WriteFuture:
    """Compose one WriteOp that re-reads MainlineState on the
    writer connection (so the no-op decision and the write are one
    transaction), and, when not a no-op, DELETEs the subsystem projection,
    bulk-inserts the parsed rows wiring path/maintainer/list FKs to the
    returned subsystem ids, and UPSERTs the cursor. Returns a future
    resolving to (ran: bool, loaded: int).

    The row builders use the
    RETURNING ids (subsystem rows are inserted with
    sort_by_parameter_order so ids align with sub_rows order)."""

    def _fn(conn):
        # Re-read MainlineState on the writer connection so the no-op
        # decision and the replace are one transaction. The writer is
        # single-threaded, but keeping it one transaction preserves the
        # BEGIN-IMMEDIATE-shaped invariant.
        row = conn.execute(
            select(MainlineState.last_commit_sha).where(
                MainlineState.tree_name == tree_name
            )
        ).first()
        last_sha = row[0] if row else None
        if _rules_cursor_content(last_sha) == rules_key and not force:
            # Sentinel: the replace did not run. The caller skips the
            # cache invalidations and returns (False, 0, head_sha).
            return (False, 0)

        # Replace-all in one transaction. The cascade FK on
        # `subsystems.id` clears `subsystem_paths` +
        # `subsystem_maintainers` + `subsystem_lists` via ON DELETE CASCADE; the writer
        # connection carries `PRAGMA foreign_keys=ON` (registered via
        # _sqlite_pragmas on the writer engine) so the cascade fires.
        conn.execute(delete(Subsystem))
        # `.mailmap` rides the same transaction and the same cursor, so
        # the mapping and the rules version can never disagree.
        conn.execute(delete(Mailmap))
        if mailmap_rows:
            conn.execute(insert(Mailmap), mailmap_rows)

        # `sort_by_parameter_order=True` on the RETURNING insert aligns
        # the returned ids with the input order so path / maintainer
        # rows wire to the right `subsystem_id` without a name lookup.
        result = conn.execute(
            insert(Subsystem).returning(Subsystem.id),
            sub_rows,
            execution_options={"sort_by_parameter_order": True},
        )
        sub_ids = [r[0] for r in result]

        path_rows = path_rows_for(sub_ids)
        maintainer_rows = maintainer_rows_for(sub_ids)
        list_rows = list_rows_for(sub_ids)
        if path_rows:
            conn.execute(insert(SubsystemPath), path_rows)
        if maintainer_rows:
            conn.execute(insert(SubsystemMaintainer), maintainer_rows)
        if list_rows:
            conn.execute(insert(SubsystemList), list_rows)

        # UPSERT the MAINTAINERS rules cursor. Distinct from the
        # Link-trailer walker cursor (`commits_walked_to_sha`); only
        # `last_commit_sha` is touched here. Computed once into a local
        # so the insert and the update branches cannot drift apart.
        next_cursor = _next_rules_cursor(last_sha, rules_key)
        conn.execute(
            sqlite_insert(MainlineState)
            .values(tree_name=tree_name, last_commit_sha=next_cursor)
            .on_conflict_do_update(
                index_elements=["tree_name"],
                set_={"last_commit_sha": next_cursor},
            )
        )
        return (True, loaded)

    return writer.submit(
        WriteOp(label=f"update_mainline:maintainers:{tree_name}", fn=_fn)
    )


# Lines in git's `.mailmap` format, read after the kernel tree's own
# `.mailmap` as if appended to it, for aliases upstream does not carry.
# Only add a pair whose link is already public (both addresses sign as
# the same person in public mail), because folding a hidden address into
# a shown one publishes the link the redaction exists to keep. A pair
# that contradicts upstream makes the old address ambiguous, which
# `_mailmap_rows` drops rather than guess. Drop a line once upstream
# carries it.
LOCAL_MAILMAP = (
    # Linus's address without the hyphen. Production held 148 trailers
    # under it on 2026-12-01 (Acked-by, Reported-by, Suggested-by, all
    # named "Linus Torvalds", 2012 to 2026); the kernel `.mailmap` has
    # no entry for it.
    b"Linus Torvalds <torvalds@linux-foundation.org> <torvalds@linuxfoundation.org>\n"
)


def compose_rules_key(maintainers_id: str, mailmap_id: str | None = None) -> str:
    """The rules version for these input blob ids: MAINTAINERS, then
    the tree's `.mailmap` when it has one, then `LOCAL_MAILMAP` when it
    is non-empty, then the MAINTAINERS parser revision. One function, so
    the loader's gate and anything that seeds or expects a cursor build
    the same string."""
    parts = [maintainers_id]
    if mailmap_id is not None:
        parts.append(mailmap_id)
    # The local lines are a third input: an edit to them alone must
    # reload the pairs and move the version cached counts and page ETags
    # carry. A git blob id, like the other two.
    if LOCAL_MAILMAP:
        parts.append(Blob.from_string(LOCAL_MAILMAP).id.decode("ascii"))
    # The parser is an input too: a fix to it changes the rows one blob
    # yields, so it must reload them and move the version like a new blob.
    parts.append(f"p{maintainers.PARSER_REVISION}")
    return ":".join(parts)


def _mailmap_rows(data: bytes) -> list[dict]:
    """Lowercased `{old_address, address}` rows from `.mailmap` bytes.

    Parsed line by line because this runs inside the same try block as
    the Linus commit walk: one line that raises would freeze MAINTAINERS
    reloads and the walk on every tick. Like git, skip a line dulwich
    cannot parse or that lacks a canonical or an old address. An
    address mapped to itself is no redirect. An old address that maps
    to more than one canonical address is ambiguous and gets no row,
    whether git told the lines apart by name or the file is simply
    inconsistent: the table keys on the address alone, so keeping any
    target would merge one person into another. That is stricter than
    git, in the safe direction: it can lose a merge, but it never
    misattributes."""
    targets: dict[str, set[str]] = {}
    for line in data.splitlines():
        try:
            parsed = list(read_mailmap(io.BytesIO(line)))
        except ValueError:
            continue
        for canonical, old in parsed:
            if old is None or not old[1] or not canonical[1]:
                continue
            targets.setdefault(old[1].decode("utf-8", "replace").lower(), set()).add(
                canonical[1].decode("utf-8", "replace").lower()
            )
    return [
        {"old_address": old, "address": new}
        for old, (new,) in ((o, t) for o, t in targets.items() if len(t) == 1)
        if old != new
    ]


def load_maintainers(
    tree_path: Path,
    tree_name: str = "linus",
    *,
    force: bool = False,
) -> tuple[bool, int, str]:
    """Read MAINTAINERS at HEAD and replace the
    `subsystems` / `subsystem_paths` / `subsystem_maintainers` /
    `subsystem_lists` projection, and the `.mailmap` address pairs, in
    one transaction. Returns
    `(ran, subsystems_loaded, head_sha)`; `ran=False` when the
    MAINTAINERS and `.mailmap` blob ids match `last_commit_sha` and
    `force=False`.

    Gated on the BLOB, not on HEAD. Linus's tree is pushed to many
    times a day and MAINTAINERS changes far more rarely, so gating on
    HEAD meant re-parsing the file and rewriting the whole ~15k-row
    subsystem projection to identical values on most ticks. It also
    rotated the subsystem-rule version the web tier folds into every
    message page's ETag (`web.routes._validators`), so the entire
    archive's validators moved on every push. The return value stays
    HEAD: that is what the operator-facing `mainline_head` reports.

    BEGIN IMMEDIATE: the reparse reads `MainlineState` then writes
    the whole subsystem projection in one transaction, the exact
    shape that trips SQLITE_BUSY_SNAPSHOT under concurrent cache
    writes."""
    # Scope the Repo to just the read of MAINTAINERS bytes. The
    # write_transaction block below doesn't need `repo` open, so
    # closing it before the SQL writes releases the pack-file
    # mmaps before the writer lock is acquired.
    with Repo(str(tree_path)) as repo:
        head_sha = repo.head().decode("ascii")
        commit = repo[repo.head()]
        tree = repo[commit.tree]
        try:
            _mode, blob_sha = tree[b"MAINTAINERS"]
        except KeyError as exc:
            raise FileNotFoundError(
                f"no MAINTAINERS file at HEAD of {tree_path}; wrong tree?"
            ) from exc
        blob_bytes = repo[blob_sha].data
        # `.mailmap` is optional. Its blob id joins the gate key only
        # when present, so an edit to `.mailmap` alone still triggers
        # the reload.
        mailmap_bytes = b""
        mailmap_id = None
        if b".mailmap" in tree:
            _mode, mailmap_sha = tree[b".mailmap"]
            mailmap_bytes = repo[mailmap_sha].data
            mailmap_id = mailmap_sha.decode("ascii")
        # Git object ids are content-addressed, so the key changes if
        # and only if an input's bytes changed. That is the property the
        # gate below wants; HEAD is merely correlated with it, and
        # badly (see this function's docstring).
        key = compose_rules_key(blob_sha.decode("ascii"), mailmap_id)
    mailmap_bytes += b"\n" + LOCAL_MAILMAP

    # Parse + build the row payloads BEFORE the write so the
    # writer-lock hold is short, then submit one composite WriteOp. The
    # closures defer path/maintainer/list row construction until the
    # RETURNING ids are known so FKs wire to the right subsystem.
    from mimir.broker import _context

    writer = _context.get_active_writer()

    parsed = maintainers.parse(blob_bytes)
    sub_rows = [{"name": sub.name, "status": sub.status} for sub in parsed]
    list_addresses = []
    for sub in parsed:
        addresses = set()
        # Parse each L value independently: one malformed line must not
        # discard its valid siblings. Unlike To/Cc, L is authoritative
        # and does not depend on the operator's list-host suffixes.
        for value in sub.lists:
            for _name, address in getaddresses([value]):
                normalized = normalize_address(address)
                # Same bare-address acceptance rule as admin inbox update.
                if "@" in normalized and parseaddr(normalized)[1] == normalized:
                    addresses.add(normalized)
        list_addresses.append(sorted(addresses))
    mailmap_rows = _mailmap_rows(mailmap_bytes)

    def _path_rows_for(sub_ids: list[int]) -> list[dict]:
        rows: list[dict] = []
        for sub_id, sub in zip(sub_ids, parsed, strict=True):
            for glob in sub.files:
                rows.append({"subsystem_id": sub_id, "glob": glob, "is_exclude": False})
            for glob in sub.excludes:
                rows.append({"subsystem_id": sub_id, "glob": glob, "is_exclude": True})
        return rows

    def _maintainer_rows_for(sub_ids: list[int]) -> list[dict]:
        rows: list[dict] = []
        for sub_id, sub in zip(sub_ids, parsed, strict=True):
            for m in sub.maintainers:
                rows.append(
                    {
                        "subsystem_id": sub_id,
                        "role": m.role,
                        "name": m.name,
                        "address": m.address,
                    }
                )
        return rows

    def _list_rows_for(sub_ids: list[int]) -> list[dict]:
        return [
            {"subsystem_id": sub_id, "address": address}
            for sub_id, addresses in zip(sub_ids, list_addresses, strict=True)
            for address in addresses
        ]

    ran, loaded = _submit_maintainers_replace(
        writer,
        tree_name,
        key,
        force,
        sub_rows,
        mailmap_rows,
        _path_rows_for,
        _maintainer_rows_for,
        _list_rows_for,
        len(parsed),
    ).result()
    if not ran:
        return False, 0, head_sha

    # Invalidate the two derived caches that key off MAINTAINERS:
    # the dynamic-allowlist (M:/R: address set, used by From-line +
    # DCO-trailer redaction) and the subsystems-rule snapshot (used
    # by `subsystems_for_article` on every message page). The cache
    # table is shared across processes, so these committed broker
    # invalidations reach the web container too.
    from mimir import maintainer_allowlist, subsystems

    maintainer_allowlist.invalidate()
    subsystems.invalidate_rules_snapshot()
    logger.info(
        "mainline: MAINTAINERS reloaded from %s@%s: %d subsystems "
        "(forced=%s); maintainer caches invalidated",
        tree_name,
        head_sha[:12],
        loaded,
        force,
    )

    return True, loaded, head_sha


def _read_linus_head(linus_disk_path: Path) -> bytes | None:
    """Read Linus's HEAD SHA from disk. Returns None on any error
    (missing clone, unreadable, no HEAD, etc.); callers fall back to
    walking the full history. Repo is context-managed so the brief
    mmap of the pack files releases at function return rather than
    on the next GC pass."""
    try:
        with Repo(str(linus_disk_path)) as repo:
            return repo.head()
    except Exception as exc:
        logger.debug(
            "mainline: could not read linus HEAD from %s: %r",
            linus_disk_path,
            exc,
        )
        return None


def update_mainline(
    *,
    skip_fetch: bool = False,
    skip_maintainers: bool = False,
    skip_commits: bool = False,
    force: bool = False,
    rewalk: bool = False,
) -> UpdateMainlineResult:
    """Sync every configured tree and refresh derived surfaces.

    Iterates `Settings.trees`; per-tree decisions:
      - cadence gate: skip if `now - last_walked_at < walk_every_seconds`
      - linus only: load_maintainers() runs (MAINTAINERS is Linus-only)
      - walker dispatch: rebases=True triggers a full walk applied by difference
      - failure isolation: log + record per-tree, continue

    Per-tree cadence: skip the tree on ticks that arrive sooner than
    `walk_every_seconds` since the last *successful* walk. Failed walks
    do not advance the cursor; the next tick retries. Both `force` and `rewalk`
    bypass cadence; only `rewalk` resets the commit-walker starting point.
    Only a completed commit phase advances `last_walked_at`, including
    a walk with no new commits. A MAINTAINERS-only (`skip_commits=True`)
    invocation leaves every tree's commit cadence unchanged.
    """
    from datetime import datetime

    result = UpdateMainlineResult()
    now = datetime.now(UTC)

    linus_path: Path | None = None

    # Read Linus's HEAD up front (if the clone exists on disk) so
    # non-Linus walks can shortcut over commits already reachable
    # from Linus. Reading off-disk works even when Linus is cadence-
    # skipped this tick. On the very first deploy, Linus's clone
    # doesn't exist yet; linus_head stays None and the shortcut is
    # unavailable for that one tick, which is correct (non-Linus
    # trees walk full history just like the pre-shortcut baseline).
    linus_head: bytes | None = None
    linus_cfg = settings.trees.get("linus")
    if linus_cfg is not None:
        linus_disk_path = linus_cfg.path
        if not linus_disk_path.is_absolute():
            from mimir.config import PROJECT_ROOT

            linus_disk_path = PROJECT_ROOT / linus_disk_path
        if linus_disk_path.exists():
            linus_head = _read_linus_head(linus_disk_path)

    # Linus first so its clone exists for --reference on subsequent
    # trees in the same tick.
    ordered_slugs = ["linus"] + [s for s in settings.trees if s != "linus"]
    for slug in ordered_slugs:
        tree = settings.trees.get(slug)
        if tree is None:
            continue
        tr = TreeWalkResult()
        result.trees[slug] = tr

        # Cadence gate: skip trees whose last walk is still within
        # the configured interval. This prevents re-walking
        # force-pushed trees (linux-next) or slow trees (linus)
        # on every scheduler tick regardless of their cadence.
        with SessionLocal() as session:
            state = session.get(MainlineState, slug)
            last = state.last_walked_at if state else None
        age = (now - aware_utc(last)).total_seconds() if last is not None else None
        if not (rewalk or force) and age is not None and age < tree.walk_every_seconds:
            tr.skipped = True
            tr.last_walked_seconds_ago = max(0, int(age))
            tr.walk_interval_seconds = tree.walk_every_seconds
            continue

        try:
            tree_path = _ensure_tree(
                tree,
                reference=linus_path if slug != "linus" else None,
                skip_fetch=skip_fetch,
            )
            if slug == "linus":
                linus_path = tree_path
                if not skip_maintainers:
                    ran, loaded, head_sha = load_maintainers(
                        tree_path,
                        tree_name=slug,
                        force=force,
                    )
                    result.maintainers_ran = ran
                    result.maintainers_unchanged = not ran
                    result.subsystems_loaded = loaded
                    result.mainline_head = head_sha

            if not skip_commits:
                # Phase 3 of the two-pool restructure: reads from
                # the active ReadSessionPool (query_only=1 session);
                # writes dispatch through the active WriterThread via
                # _submit_mainline_batch + _submit_mainline_cursor_update.
                # No write_transaction needed here; the writer thread
                # handles BEGIN IMMEDIATE internally per WriteOp.
                from mimir.broker import _context

                read_pool = _context.get_active_pool()
                active_writer = _context.get_active_writer()

                with read_pool.session() as session:
                    walk = walk_commits(
                        session,
                        tree_path,
                        tree_name=slug,
                        writer=active_writer,
                        batch_size=settings.mainline_commit_batch_size,
                        branch=tree.branch,
                        rebases=tree.rebases,
                        exclude_from=linus_head if slug != "linus" else None,
                        rewalk=rewalk,
                    )
                tr.commits_seen = walk.commits_seen
                tr.commits_linked = walk.linked
                tr.rows_inserted = walk.rows_inserted
                result.commits_seen += walk.commits_seen
                result.commits_linked += walk.linked
                result.rows_inserted += walk.rows_inserted
                result.commits_ran = True

                # Cadence spaces commit walks, not MAINTAINERS reloads.
                # Empty successful walks advance it; failed walks retry.
                # This UPSERT changes only last_walked_at, preserving both
                # the MAINTAINERS and commit-walker content cursors.
                _submit_last_walked_at(active_writer, slug, now).result(timeout=60)
        except Exception as exc:
            logger.warning("update_mainline: tree %s failed: %r", slug, exc)
            tr.ok = False
            tr.error = repr(exc)
            continue

    return result


__all__ = [
    "TreeWalkResult",
    "UpdateMainlineResult",
    "WalkResult",
    "extract_message_ids",
    "load_maintainers",
    "update_mainline",
    "walk_commits",
]
