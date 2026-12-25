"""Maintenance-op handlers (Phase 2.3) + admin-write handlers
(Phase 2.4): the periodic SQLite hygiene + mainline-tree refresh
ops, plus the admin-CRUD ops that the operator runs interactively.

Sibling to `longops.py` (ingest, backfills, bootstrap) and
`warm.py` (cache warming). Split off into its own module so the
"periodic + admin writers" concern stays narrow as the long-op
family keeps growing; the dispatch table in
`handlers/__init__.py` re-exports the handlers uniformly.

Every handler delegates to a public function in `mimir.mainline`
/ `mimir.maintenance` / `mimir.inboxes` / `mimir.ingest` rather
than re-implementing the body. The CLI command stays a thin click
wrapper around the same function, and the broker handler's only
job is to translate the RPC into a Python call.

VACUUM is the load-bearing exception: it acquires the SQLite
writer lock for the duration of the operation. New best-effort cache
RPC writes are skipped instead of queueing behind it; other admitted
writes can still wait for SQLite. The handler logs the maintenance
window and one skipped-cache-write summary. Documented in CONTEXT.md.

Admin-CRUD error mapping: the `InboxNotFound` and
`InboxValidationError` raised by the service layer turn into
`Reply(ok=False, error="InboxNotFound:<name>")` /
`Reply(ok=False, error="InvalidInbox:<msg>")` so the CLI shim can
re-raise as `ClickException` with the operator-facing text intact.
"""

import logging

from mimir.broker.handlers.cache import begin_vacuum, end_vacuum
from mimir.broker.protocol import (
    AnalyzeRequest,
    BackfillThreadRootsRequest,
    FailuresReplayRequest,
    InboxCreateRequest,
    InboxDeleteRequest,
    InboxSetTrackedAuthorsRequest,
    InboxUpdateRequest,
    Reply,
    RobotsAddRequest,
    RobotsRemoveRequest,
    RobotsResetRequest,
    RobotsUpdateRequest,
    TrafficAddRequest,
    TrafficPruneRequest,
    TrafficRemoveRequest,
    TrafficUpdateRequest,
    UpdateMainlineRequest,
    VacuumRequest,
)

logger = logging.getLogger(__name__)


def handle_update_mainline(req: UpdateMainlineRequest) -> Reply:
    """Run the full `update_mainline` flow inside the broker process.
    Returns the structured result so the CLI can echo the same
    "loaded N subsystems" / "walked N commits" lines.

    Per-tree exceptions (including FileNotFoundError from a missing
    MAINTAINERS file) are caught inside `update_mainline()` and
    recorded as `result.trees[slug].error`; they do not propagate
    here."""
    from mimir.mainline import update_mainline

    result = update_mainline(
        skip_fetch=req.skip_fetch,
        skip_maintainers=req.skip_maintainers,
        skip_commits=req.skip_commits,
        force=req.force,
        rewalk=req.rewalk,
    )
    if result.maintainers_ran:
        _warm_activity_after_reload()
    return Reply(rpc_id=req.rpc_id, ok=True, result=result.model_dump(mode="json"))


def _warm_activity_after_reload() -> None:
    """A reload moves the rules version in every activity cache key, and
    the web only reads those keys. Refill them now instead of leaving the
    front page, inbox widgets and directories blank until the next slow
    warm (92 minutes after the 2026-11-15 reload). The global aggregator
    computes each inbox's missing ranking on the way."""
    from mimir.broker.handlers.warm import _log_slow_breakdown, _run_targets
    from mimir.directories import warm_subsystem_targets
    from mimir.maintainer_activity import maintainer_activity_rows
    from mimir.maintainer_recent import warm_maintainer_recent

    _, errors, elapsed_ms, per_target = _run_targets(
        [
            (
                "most_active_subsystems_global (7d)",
                warm_subsystem_targets,
            ),
            ("most_active_maintainers (7d)", maintainer_activity_rows),
            # Profiles' recent sections; the sitemap's lastmods follow on
            # the next slow warm, since no base URL is known here.
            ("maintainer_recent (30d)", warm_maintainer_recent),
        ]
    )
    _log_slow_breakdown("warm_after_reload", "<global>", elapsed_ms, per_target)
    for error in errors:
        logger.warning("activity warm after MAINTAINERS reload: %s", error)


def handle_backfill_thread_roots(req: BackfillThreadRootsRequest) -> Reply:
    """Fill in `thread_root_id` per inbox, ONE PASS PER WriteOp.

    Cost is measured once, in `mimir.thread_roots`
    (`FULL_RUN_SECONDS_AT_1M_ROWS`); do not restate the number here,
    that duplication has already gone stale twice. Submitting a full
    run as a single WriteOp would hold
    the single writer for the whole run, queueing every web-tier
    `cache.set` behind it, which is exactly the shape the two-pool
    restructure broke up (CONTEXT.md, Phases 3a-3c: one continuous
    transaction becomes N short bursts so concurrent cache writes drain
    between them). Each pass here is one bulk UPDATE of a few hundred
    ms, so the writer is released ~80 times over a full run instead of
    once.

    Idempotent per pass, so an interrupted run resumes and live ingest
    is not clobbered. Note "every statement only touches NULL rows" is
    not quite true: `seed_roots` and `propagate` carry a
    `thread_root_id IS NULL` predicate, `break_cycle`'s UPDATE does
    NOT, and is safe only because its `:aid` comes from a NULL-filtered
    SELECT in the SAME transaction. That is weaker than it reads, and it
    interacts with the paragraph above: pushing WriteOp granularity one
    level deeper (SELECT in one op, UPDATE in the next) would let a row
    be rooted in between and then silently self-rooted, which is the
    invisible thread-split class. Pinned by
    `test_backfill_passes_never_rewrite_an_already_rooted_row`.
    """
    from sqlalchemy import select

    from mimir.broker import _context
    from mimir.broker.writes import submit_write
    from mimir.models import Inbox
    from mimir.thread_roots import MAX_PASSES, drive_passes

    pool = _context.get_active_pool()

    with pool.session() as read_session:
        stmt = select(Inbox.id, Inbox.name)
        if req.inbox:
            stmt = stmt.where(Inbox.name == req.inbox)
        inboxes = list(read_session.execute(stmt).all())

    totals = {
        "seeded": 0,
        "propagated": 0,
        "cycles_broken": 0,
        "inboxes": 0,
        "exhausted": 0,
    }

    for inbox_id, name in inboxes:
        totals["inboxes"] += 1

        def _run(fn, _id=inbox_id, _name=name):
            """One pass, one WriteOp: the writer is released between
            them so web-tier cache writes drain instead of queueing
            behind a full-corpus run."""
            return (
                submit_write(
                    f"thread_roots:{fn.__name__}:{_name}",
                    lambda conn: fn(conn, _id),
                    timeout=600,
                )
                or 0
            )

        counts = drive_passes(_run)
        for key in ("seeded", "propagated", "cycles_broken", "exhausted"):
            totals[key] += counts[key]
        if counts["exhausted"]:
            logger.warning(
                "thread-roots: inbox %s hit MAX_PASSES (%s); rows remain unrooted",
                name,
                MAX_PASSES,
            )

    return Reply(rpc_id=req.rpc_id, ok=True, result=totals)


def handle_analyze(req: AnalyzeRequest) -> Reply:
    """Run ANALYZE on the broker."""
    from mimir.maintenance import run_analyze

    result = run_analyze()
    return Reply(rpc_id=req.rpc_id, ok=True, result=result.model_dump(mode="json"))


def handle_vacuum(req: VacuumRequest) -> Reply:
    """Skip new cache RPC writes while VACUUM holds SQLite's writer.

    Requests admitted before the gate closes retain the usual timeout.
    The admission lock is never held over writer submission or waits.
    """
    from mimir.maintenance import run_vacuum

    begin_vacuum()
    try:
        logger.warning("broker: pausing for VACUUM; new cache writes are skipped")
        result = run_vacuum()
    finally:
        skipped = end_vacuum()
        if skipped is not None:
            logger.info("broker: skipped %d cache writes during VACUUM", skipped)
    logger.info(
        "broker: VACUUM finished in %d ms, reclaimed %d bytes",
        result.elapsed_ms,
        result.reclaimed,
    )
    return Reply(rpc_id=req.rpc_id, ok=True, result=result.model_dump(mode="json"))


# ----- Phase 2.4: admin-write ops ----------------------------------------


def _inbox_error_reply(req, exc: Exception) -> Reply:
    """Map an admin-CRUD service-layer exception to a structured
    failure Reply. The CLI shim picks the prefix apart and re-raises
    as ClickException so operator-facing text stays intact."""
    from mimir.inboxes import InboxNotFound, InboxValidationError

    if isinstance(exc, InboxNotFound):
        return Reply(rpc_id=req.rpc_id, ok=False, error=f"InboxNotFound:{exc}")
    if isinstance(exc, InboxValidationError):
        return Reply(rpc_id=req.rpc_id, ok=False, error=f"InvalidInbox:{exc}")
    raise exc  # Anything else propagates to the dispatch layer.


def _inbox_to_dict(inbox) -> dict:
    """Project an `Inbox` ORM row to the dict shape the admin CLI
    reads. Detached at call time (service-layer
    functions all `session.expunge` before returning), so attribute
    reads are safe outside a session."""
    return {
        "id": inbox.id,
        "name": inbox.name,
        "mirror_path": inbox.mirror_path,
        "upstream_url": inbox.upstream_url,
        "list_address": inbox.list_address,
        "tracked_authors": dict(inbox.tracked_authors or {}),
    }


def handle_inbox_create(req: InboxCreateRequest) -> Reply:
    """Insert one inbox via `mimir.inboxes.create_inbox`."""
    from mimir.inboxes import (
        InboxNotFound,
        InboxValidationError,
        create_inbox,
    )

    try:
        inbox = create_inbox(
            req.name,
            mirror_path=req.mirror_path,
            upstream_url=req.upstream_url,
        )
    except (InboxNotFound, InboxValidationError) as exc:
        return _inbox_error_reply(req, exc)
    return Reply(rpc_id=req.rpc_id, ok=True, result={"inbox": _inbox_to_dict(inbox)})


def handle_inbox_update(req: InboxUpdateRequest) -> Reply:
    """Modify one inbox via `mimir.inboxes.update_inbox`. Only the
    request's non-None fields land."""
    from mimir.inboxes import (
        InboxNotFound,
        InboxValidationError,
        update_inbox,
    )

    try:
        inbox = update_inbox(
            req.name,
            new_name=req.new_name,
            mirror_path=req.mirror_path,
            upstream_url=req.upstream_url,
            list_address=req.list_address,
        )
    except (InboxNotFound, InboxValidationError) as exc:
        return _inbox_error_reply(req, exc)
    return Reply(rpc_id=req.rpc_id, ok=True, result={"inbox": _inbox_to_dict(inbox)})


def handle_inbox_delete(req: InboxDeleteRequest) -> Reply:
    """Remove one inbox via `mimir.inboxes.delete_inbox`. CLI is
    responsible for the operator confirmation prompt; this handler
    only runs the post-confirmation work."""
    from mimir.inboxes import InboxNotFound, delete_inbox

    try:
        report = delete_inbox(
            req.name,
            keep_orphan_articles=req.keep_orphan_articles,
            remove_inbox_data=req.remove_inbox_data,
        )
    except InboxNotFound as exc:
        return _inbox_error_reply(req, exc)
    return Reply(
        rpc_id=req.rpc_id,
        ok=True,
        result={
            "report": {
                "name": report.name,
                "article_lists_deleted": report.article_lists_deleted,
                "ingest_state_deleted": report.ingest_state_deleted,
                "orphan_articles_deleted": report.orphan_articles_deleted,
                "mirror_path_deleted": report.mirror_path_deleted,
            }
        },
    )


def handle_inbox_set_tracked_authors(
    req: InboxSetTrackedAuthorsRequest,
) -> Reply:
    """Replace the per-inbox tracker dict in one shot."""
    from mimir.inboxes import (
        InboxNotFound,
        InboxValidationError,
        set_tracked_authors,
    )

    try:
        inbox = set_tracked_authors(req.name, req.trackers)
    except (InboxNotFound, InboxValidationError) as exc:
        return _inbox_error_reply(req, exc)
    return Reply(rpc_id=req.rpc_id, ok=True, result={"inbox": _inbox_to_dict(inbox)})


# ----- Phase 2.4: admin failures replay ----------------------------------


def handle_failures_replay(req: FailuresReplayRequest) -> Reply:
    """Re-parse persisted parse_failures for one inbox. Delegates to
    `replay_failures` so the broker path runs the same code as
    direct. Looks the Inbox row up server-side from the request's
    `inbox_name`."""
    from mimir.inboxes import InboxNotFound, get_inbox
    from mimir.ingest.replay import replay_failures

    try:
        inbox = get_inbox(req.inbox_name)
    except InboxNotFound as exc:
        return _inbox_error_reply(req, exc)
    result = replay_failures(
        inbox,
        epoch_filter=req.epoch_filter,
        limit=req.limit,
    )
    return Reply(rpc_id=req.rpc_id, ok=True, result=result.model_dump(mode="json"))


# ----- robots admin ------------------------------------------------------


def _robots_error_reply(req, exc: Exception) -> Reply:
    """Map a robots service-layer exception to a structured failure
    Reply. The CLI shim picks the prefix apart and re-raises as
    ClickException."""
    from mimir.robots import RobotsRuleNotFound, RobotsValidationError

    if isinstance(exc, RobotsRuleNotFound):
        return Reply(rpc_id=req.rpc_id, ok=False, error=f"RobotsRuleNotFound:{exc}")
    if isinstance(exc, RobotsValidationError):
        return Reply(rpc_id=req.rpc_id, ok=False, error=f"InvalidRobotsRule:{exc}")
    raise exc


def _robots_rule_to_dict(rule) -> dict:
    """Project a `RobotsRule` ORM row to the dict shape the admin
    CLI reads. Service-layer returns expunge before
    handing back so attribute reads are safe outside a session."""
    return {
        "user_agent": rule.user_agent,
        "crawl_delay": rule.crawl_delay,
        "disallow_paths": list(rule.disallow_paths or []),
        "content_signals": dict(rule.content_signals or {}),
    }


def handle_robots_add(req: RobotsAddRequest) -> Reply:
    from mimir.robots import (
        RobotsRuleNotFound,
        RobotsValidationError,
        add_rule,
    )

    try:
        rule = add_rule(
            req.user_agent,
            disallow=req.disallow,
            crawl_delay=req.crawl_delay,
            content_signals=req.content_signals or None,
        )
    except (RobotsRuleNotFound, RobotsValidationError) as exc:
        return _robots_error_reply(req, exc)
    return Reply(
        rpc_id=req.rpc_id, ok=True, result={"rule": _robots_rule_to_dict(rule)}
    )


def handle_robots_update(req: RobotsUpdateRequest) -> Reply:
    from mimir.robots import (
        RobotsRuleNotFound,
        RobotsValidationError,
        update_rule,
    )

    try:
        rule = update_rule(
            req.user_agent,
            add_disallow=req.add_disallow,
            remove_disallow=req.remove_disallow,
            crawl_delay=req.crawl_delay,
            clear_crawl_delay=req.clear_crawl_delay,
            set_content_signal=req.set_content_signal or None,
            clear_content_signal=req.clear_content_signal or None,
            clear_all_content_signals=req.clear_all_content_signals,
        )
    except (RobotsRuleNotFound, RobotsValidationError) as exc:
        return _robots_error_reply(req, exc)
    return Reply(
        rpc_id=req.rpc_id, ok=True, result={"rule": _robots_rule_to_dict(rule)}
    )


def handle_robots_remove(req: RobotsRemoveRequest) -> Reply:
    from mimir.robots import (
        RobotsRuleNotFound,
        RobotsValidationError,
        remove_rule,
    )

    try:
        remove_rule(req.user_agent)
    except (RobotsRuleNotFound, RobotsValidationError) as exc:
        return _robots_error_reply(req, exc)
    return Reply(rpc_id=req.rpc_id, ok=True)


def handle_robots_reset(req: RobotsResetRequest) -> Reply:
    from mimir.robots import reset_rules

    reset_rules()
    return Reply(rpc_id=req.rpc_id, ok=True)


__all__ = [
    "handle_analyze",
    "handle_failures_replay",
    "handle_inbox_create",
    "handle_inbox_delete",
    "handle_inbox_set_tracked_authors",
    "handle_inbox_update",
    "handle_robots_add",
    "handle_robots_remove",
    "handle_robots_reset",
    "handle_robots_update",
    "handle_update_mainline",
    "handle_vacuum",
]


def _traffic_call(req, fn, *args) -> Reply:
    """Run one traffic_rules service call, mapping its errors to the
    prefixes `admin traffic` unpacks (as the robots handlers do)."""
    from mimir.traffic_rules import TrafficRuleNotFound, TrafficRuleValidationError

    try:
        result = fn(*args)
    except TrafficRuleNotFound as exc:
        return Reply(rpc_id=req.rpc_id, ok=False, error=f"TrafficRuleNotFound:{exc}")
    except TrafficRuleValidationError as exc:
        return Reply(rpc_id=req.rpc_id, ok=False, error=f"InvalidTrafficRule:{exc}")
    return Reply(rpc_id=req.rpc_id, ok=True, result={"result": result})


def handle_traffic_add(req: TrafficAddRequest) -> Reply:
    from mimir.traffic_rules import add_rule

    return _traffic_call(req, add_rule, req.name, req.fields)


def handle_traffic_update(req: TrafficUpdateRequest) -> Reply:
    from mimir.traffic_rules import update_rule

    return _traffic_call(req, update_rule, req.name, req.changes)


def handle_traffic_remove(req: TrafficRemoveRequest) -> Reply:
    from mimir.traffic_rules import remove_rule

    return _traffic_call(req, remove_rule, req.name)


def handle_traffic_prune(req: TrafficPruneRequest) -> Reply:
    from mimir.traffic_rules import prune

    return _traffic_call(req, prune)
