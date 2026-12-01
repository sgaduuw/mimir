"""End-to-end tests for the Phase 2.3 maintenance-op family:
`update_mainline`, `analyze`, `vacuum`.

Each op is exercised twice: directly via the broker client (to pin
the protocol + handler wiring) and via the click command (to pin
the CLI dispatcher's broker shim). Together they catch a regression
in either the RPC plumbing or the CLI delegation."""

import os
from datetime import UTC, datetime, timedelta

import pytest
from click.testing import CliRunner
from dulwich.objects import Blob, Commit, Tree
from dulwich.repo import Repo
from freezegun import freeze_time

from mimir.broker import handlers
from mimir.broker.client import BrokerClient
from mimir.broker.protocol import (
    AnalyzeRequest,
    CacheSetRequest,
    UpdateMainlineRequest,
    VacuumRequest,
)
from mimir.cli.maintenance import analyze_command, vacuum_command
from mimir.config import settings
from tests.conftest import linus_tree as _linus_tree
from tests.test_broker._helpers import broker_running, short_socket_path

# ----- classify_op --------------------------------------------------------


def test_classify_op_recognises_phase_2_3_ops():
    """The three Phase 2.3 ops must route to the long queue, not
    the cache queue. Pinning the membership here catches a future
    accidental omission in `handlers.LONG_OPS`."""
    for op in ("update_mainline", "analyze", "vacuum"):
        assert op in handlers.LONG_OPS


# ----- analyze ------------------------------------------------------------


def test_analyze_via_broker_runs(seeded_db):
    """End-to-end: broker handles the analyze RPC and returns an
    elapsed_ms count. The seeded DB is tiny so the ANALYZE
    completes in single-digit ms; we just verify the shape."""
    sp = short_socket_path("analyze-rpc")
    with broker_running(sp):
        c = BrokerClient(sp)
        try:
            result = c.call(AnalyzeRequest())
        finally:
            c.close()
    assert isinstance(result, dict)
    assert "elapsed_ms" in result
    assert isinstance(result["elapsed_ms"], int)


def test_analyze_cli_dispatches_via_broker(seeded_db, monkeypatch):
    """`mimir analyze` checks `settings.broker_socket_path` and
    routes via the broker client when set. Without the dispatch
    shim, the CLI would run a second direct-write ANALYZE outside
    the single-writer broker, defeating the migration."""
    sp = short_socket_path("analyze-cli")
    with broker_running(sp):
        monkeypatch.setattr(settings, "broker_socket_path", sp)
        # `get_broker_client` is a process singleton; clear it so
        # this test's client points at our tmp socket, not whatever
        # a prior test set up.
        from mimir.broker import client as _client_mod

        _client_mod.reset_broker_client()
        try:
            result = CliRunner().invoke(analyze_command, [])
        finally:
            _client_mod.reset_broker_client()
    assert result.exit_code == 0, result.output
    assert "ANALYZE complete" in result.output


# ----- vacuum -------------------------------------------------------------


def test_vacuum_via_broker_runs(seeded_db):
    """End-to-end: broker handles the vacuum RPC and returns the
    `VacuumResult` dict. Small DB so reclaimed is likely 0; we
    verify the shape, not the savings."""
    sp = short_socket_path("vacuum-rpc")
    with broker_running(sp):
        c = BrokerClient(sp)
        try:
            result = c.call(VacuumRequest())
        finally:
            c.close()
    assert "elapsed_ms" in result
    assert "db_size_before" in result
    assert "db_size_after" in result
    assert "reclaimed" in result


def test_vacuum_logs_warning_at_start(seeded_db, caplog):
    """The handler logs a high-visibility WARNING so an operator
    correlating cache-write stalls against the broker log can tell
    "weekly maintenance, not a fault." Pinning the line catches a
    regression that silently drops the warning."""
    import logging

    caplog.set_level(logging.WARNING, logger="mimir.broker.handlers.maintenance")
    sp = short_socket_path("vacuum-warn")
    with broker_running(sp):
        c = BrokerClient(sp)
        try:
            c.call(VacuumRequest())
        finally:
            c.close()
    msgs = [
        r.getMessage()
        for r in caplog.records
        if r.levelno == logging.WARNING
        and "mimir.broker.handlers.maintenance" in r.name
    ]
    assert any("pausing for VACUUM" in m for m in msgs), (
        f"expected vacuum WARNING; saw {msgs}"
    )


def test_vacuum_cli_dispatches_via_broker(seeded_db, monkeypatch):
    """`mimir vacuum` routes via the broker when configured."""
    sp = short_socket_path("vacuum-cli")
    with broker_running(sp):
        monkeypatch.setattr(settings, "broker_socket_path", sp)
        from mimir.broker import client as _client_mod

        _client_mod.reset_broker_client()
        try:
            result = CliRunner().invoke(vacuum_command, [])
        finally:
            _client_mod.reset_broker_client()
    assert result.exit_code == 0, result.output
    assert "reclaimed" in result.output


# ----- update_mainline ----------------------------------------------------


def _build_minimal_tree_with_maintainers(repo_path) -> str:
    """Make a bare repo at `repo_path` containing a HEAD commit
    whose tree has a `MAINTAINERS` blob with one section. Returns
    the head sha. Mirrors the pattern used by `test_cli_maintainers`
    but produces a real entry rather than the missing-blob case."""
    os.makedirs(repo_path)
    repo = Repo.init_bare(str(repo_path))
    maintainers_text = (
        b"\n"
        b"FAKE SUBSYSTEM\n"
        b"M:\tFake Maintainer <fake@example.org>\n"
        b"S:\tMaintained\n"
        b"F:\tdrivers/fake/\n"
    )
    blob = Blob.from_string(maintainers_text)
    repo.object_store.add_object(blob)
    tree = Tree()
    tree.add(b"MAINTAINERS", 0o100644, blob.id)
    repo.object_store.add_object(tree)
    commit = Commit()
    commit.tree = tree.id
    commit.parents = []
    commit.author = commit.committer = b"t <t@x>"
    commit.commit_time = commit.author_time = 1700000000
    commit.commit_timezone = commit.author_timezone = 0
    commit.encoding = b"UTF-8"
    commit.message = b"seed"
    repo.object_store.add_object(commit)
    repo.refs[b"HEAD"] = commit.id
    return commit.id.decode("ascii")


def test_update_mainline_via_broker_loads_maintainers(seeded_db, tmp_path, monkeypatch):
    """End-to-end: broker handles update_mainline RPC, reads
    MAINTAINERS from the fake tree, and reports the subsystem
    count. We pass `skip_fetch=True, skip_commits=True` to scope
    the test to the MAINTAINERS phase only (the Link-trailer walk
    has its own coverage in test_mainline)."""
    repo_path = tmp_path / "linux.git"
    head_sha = _build_minimal_tree_with_maintainers(repo_path)
    monkeypatch.setattr(settings, "trees", _linus_tree(repo_path))

    sp = short_socket_path("update-mainline-rpc")
    with broker_running(sp):
        c = BrokerClient(sp)
        try:
            result = c.call(UpdateMainlineRequest(skip_fetch=True, skip_commits=True))
        finally:
            c.close()

    assert result["maintainers_ran"] is True
    assert result["subsystems_loaded"] == 1
    assert result["mainline_head"] == head_sha
    # Skipped phase: commits_ran must be False so a future regression
    # that forgets to honor the skip flag surfaces here.
    assert result["commits_ran"] is False
    # Per-tree result map must be present; a protocol regression that
    # drops the `trees` field is caught here.
    assert "linus" in result["trees"]
    assert result["trees"]["linus"]["ok"] is True


def test_update_mainline_via_broker_reports_unchanged_on_second_call(
    seeded_db, tmp_path, monkeypatch
):
    """Second call against the same HEAD: MAINTAINERS short-circuits
    and reports `maintainers_unchanged=True, subsystems_loaded=0`.
    Same shape the steady-state scheduler tick produces."""
    repo_path = tmp_path / "linux.git"
    _build_minimal_tree_with_maintainers(repo_path)
    monkeypatch.setattr(settings, "trees", _linus_tree(repo_path))

    sp = short_socket_path("update-mainline-unchanged")
    with broker_running(sp):
        c = BrokerClient(sp)
        try:
            c.call(UpdateMainlineRequest(skip_fetch=True, skip_commits=True))
            second = c.call(UpdateMainlineRequest(skip_fetch=True, skip_commits=True))
        finally:
            c.close()

    assert second["maintainers_unchanged"] is True
    assert second["subsystems_loaded"] == 0


def test_update_mainline_via_broker_force_reloads(seeded_db, tmp_path, monkeypatch):
    """`force=True` overrides the unchanged-HEAD short-circuit, so
    the second call reloads even though HEAD hasn't moved."""
    repo_path = tmp_path / "linux.git"
    _build_minimal_tree_with_maintainers(repo_path)
    trees = _linus_tree(repo_path)
    trees["linus"].walk_every_seconds = 1500
    monkeypatch.setattr(settings, "trees", trees)

    sp = short_socket_path("update-mainline-force")
    with broker_running(sp):
        c = BrokerClient(sp)
        try:
            c.call(UpdateMainlineRequest(skip_fetch=True))
            skipped = c.call(UpdateMainlineRequest(skip_fetch=True, skip_commits=True))
            assert skipped["trees"]["linus"]["skipped"] is True
            assert skipped["maintainers_ran"] is False
            second = c.call(
                UpdateMainlineRequest(skip_fetch=True, skip_commits=True, force=True)
            )
        finally:
            c.close()

    assert second["maintainers_ran"] is True
    assert second["subsystems_loaded"] == 1
    assert second["commits_ran"] is False
    assert second["trees"]["linus"]["skipped"] is False
    assert 0 <= skipped["trees"]["linus"]["last_walked_seconds_ago"] < 1500
    assert skipped["trees"]["linus"]["walk_interval_seconds"] == 1500


# ----- interleaved long + cache (regression for two-worker design) --------


def test_cache_op_completes_while_maintenance_op_runs(seeded_db, tmp_path, monkeypatch):
    """Pin the two-worker invariant: a cache.set RPC must complete
    while a long-running update_mainline RPC is in flight on the
    long worker. Otherwise the cache worker has stalled."""
    import threading
    import time

    from mimir import cache
    from mimir.broker.client import BrokerClient

    repo_path = tmp_path / "linux.git"
    _build_minimal_tree_with_maintainers(repo_path)
    monkeypatch.setattr(settings, "trees", _linus_tree(repo_path))

    sp = short_socket_path("interleave")
    with broker_running(sp):
        c_long = BrokerClient(sp)
        c_cache = BrokerClient(sp)
        try:
            done = threading.Event()

            def _long_op():
                try:
                    c_long.call(
                        UpdateMainlineRequest(
                            skip_fetch=True, skip_commits=True, force=True
                        )
                    )
                finally:
                    done.set()

            t = threading.Thread(target=_long_op, daemon=True)
            t.start()
            # Give the long op a moment to actually start.
            time.sleep(0.05)
            # Cache op on a parallel client must succeed without
            # waiting for the long op to finish.
            c_cache.call(
                CacheSetRequest(
                    key=cache._ns("interleave-key"), value_json='"v"', ttl=60
                )
            )
            t.join(timeout=10)
            assert done.is_set(), "long op didn't complete in time"
        finally:
            c_long.close()
            c_cache.close()

    assert cache.get("interleave-key") == "v"


@pytest.mark.parametrize("op_name", ["update_mainline", "analyze", "vacuum"])
def test_dispatch_table_routes_phase_2_3_ops(op_name):
    """The dispatch table in `handlers/__init__._DISPATCH` carries
    each new op. Without an entry, the broker would return
    `UnknownOp` rather than running the handler."""
    from mimir.broker.handlers import _DISPATCH

    assert op_name in _DISPATCH
    model, handler = _DISPATCH[op_name]
    # Sanity check: the handler is callable and the model is a
    # pydantic class (not None or a placeholder).
    assert callable(handler)
    assert hasattr(model, "model_validate")


# ----- Phase 6a: run_analyze dual-dispatch fork ---------------------------


def test_run_analyze_dispatches_via_writer_when_active(broker_active):
    """Phase 6a: run_analyze submits a WriteOp when a broker writer is
    active, rather than writing on the shared engine."""
    from mimir.broker._context import get_active_writer
    from mimir.maintenance import run_analyze

    writer = get_active_writer()
    submits = []
    original = writer.submit
    writer.submit = lambda op, **kw: (submits.append(op), original(op, **kw))[1]
    try:
        result = run_analyze()
    finally:
        writer.submit = original

    assert isinstance(result.elapsed_ms, int)
    assert any(op.label.startswith("analyze") for op in submits), (
        f"run_analyze must submit an analyze WriteOp; saw {[o.label for o in submits]}"
    )


def test_run_analyze_falls_back_to_engine_when_no_writer(seeded_db):
    """With no active broker writer (startup / non-broker), run_analyze
    uses the shared-engine path and still returns a result."""
    from mimir.broker import _context
    from mimir.maintenance import run_analyze

    _context.clear_active()  # ensure no writer
    result = run_analyze()
    assert isinstance(result.elapsed_ms, int)


def test_run_analyze_default_is_full_sample(seeded_db):
    """The default pass reads every row: #817. A cap of 4000 records
    4001 rows per key for any index with more, whichever ANALYZE ran
    last."""
    from mimir.broker import _context
    from mimir.maintenance import run_analyze
    from tests._helpers import analyze_probe

    _context.clear_active()
    with analyze_probe(seeded_db) as stat:
        run_analyze()
        assert stat() == "10000 5000"


# ----- load_maintainers ---------------------------------------------------


def test_load_maintainers_dispatches_via_writer(
    seeded_db, tmp_path, monkeypatch, broker_active
):
    """Phase 6a: the MAINTAINERS replace lands as a WriteOp on the
    active writer, and the subsystems triple is written correctly."""
    from sqlalchemy import func, select

    from mimir.broker._context import get_active_writer
    from mimir.mainline import load_maintainers
    from mimir.models import Subsystem

    repo_path = tmp_path / "linux.git"
    head_sha = _build_minimal_tree_with_maintainers(repo_path)

    writer = get_active_writer()
    submits = []
    original = writer.submit
    writer.submit = lambda op, **kw: (submits.append(op), original(op, **kw))[1]
    try:
        ran, loaded, sha = load_maintainers(repo_path, tree_name="linus", force=True)
    finally:
        writer.submit = original

    assert ran is True
    assert loaded == 1
    assert sha == head_sha
    assert any("maintainers" in op.label for op in submits), (
        f"expected a maintainers-replace WriteOp; saw {[o.label for o in submits]}"
    )
    with seeded_db() as s:
        count = s.execute(select(func.count()).select_from(Subsystem)).scalar_one()
    assert count == 1

    # Verify the FK wiring: the single subsystem's id must be the
    # parent of every SubsystemPath and SubsystemMaintainer row.
    # The fixture blob has exactly one F: line and one M: line, so
    # each child table must have exactly one row, and that row's
    # subsystem_id must match the Subsystem row's id.
    from mimir.models import SubsystemMaintainer, SubsystemPath

    with seeded_db() as s:
        subsystem_id = s.execute(select(Subsystem.id)).scalar_one()

        path_rows = s.execute(select(SubsystemPath)).scalars().all()
        assert len(path_rows) == 1, (
            f"expected 1 SubsystemPath row for the seeded subsystem; got {len(path_rows)}"
        )
        assert path_rows[0].subsystem_id == subsystem_id, (
            f"SubsystemPath.subsystem_id={path_rows[0].subsystem_id!r} "
            f"does not match Subsystem.id={subsystem_id!r} (RETURNING-id misalignment)"
        )

        maintainer_rows = s.execute(select(SubsystemMaintainer)).scalars().all()
        assert len(maintainer_rows) == 1, (
            f"expected 1 SubsystemMaintainer row for the seeded subsystem; "
            f"got {len(maintainer_rows)}"
        )
        assert maintainer_rows[0].subsystem_id == subsystem_id, (
            f"SubsystemMaintainer.subsystem_id={maintainer_rows[0].subsystem_id!r} "
            f"does not match Subsystem.id={subsystem_id!r} (RETURNING-id misalignment)"
        )


# ----- Phase 6a: update_mainline last_walked_at cadence dual-fork ---------


@pytest.mark.parametrize("empty_walk", [False, True])
def test_update_mainline_last_walked_at_dispatches_via_writer(
    seeded_db, tmp_path, monkeypatch, broker_active, empty_walk
):
    """Phase 6a: the per-tree `last_walked_at` cadence write lands as a
    WriteOp on the active writer (not on the shared engine via
    SessionLocal), AND `MainlineState.last_walked_at` actually advances.

    Both a first walk and an empty follow-up walk advance commit cadence
    through the writer. MAINTAINERS is skipped so it cannot supply the
    write under test."""
    from sqlalchemy import select

    from mimir.broker._context import get_active_writer
    from mimir.mainline import update_mainline
    from mimir.models import MainlineState

    repo_path = tmp_path / "linux.git"
    _build_minimal_tree_with_maintainers(repo_path)
    monkeypatch.setattr(settings, "trees", _linus_tree(repo_path))

    before = datetime(2026, 11, 14, 9, tzinfo=UTC)
    now = before + timedelta(hours=1)
    if empty_walk:
        with freeze_time(before):
            initial = update_mainline(skip_fetch=True, skip_maintainers=True)
        assert initial.commits_seen == 1

    writer = get_active_writer()
    submits = []
    original = writer.submit
    writer.submit = lambda op, **kw: (submits.append(op), original(op, **kw))[1]
    try:
        with freeze_time(now):
            result = update_mainline(skip_fetch=True, skip_maintainers=True)
        assert result.commits_ran
        assert result.commits_seen == (0 if empty_walk else 1)
    finally:
        writer.submit = original

    assert any(
        op.label.startswith("update_mainline:last_walked_at") for op in submits
    ), (
        "expected an update_mainline:last_walked_at WriteOp on the active "
        f"writer; saw {[o.label for o in submits]}"
    )

    # The cadence timestamp must actually be persisted, not merely
    # submitted: a WriteOp that no-ops would still satisfy the label
    # assertion above.
    with seeded_db() as s:
        state = s.execute(
            select(MainlineState).where(MainlineState.tree_name == "linus")
        ).scalar_one()
    from mimir.datetime_utils import aware_utc

    assert aware_utc(state.last_walked_at) == now


@freeze_time("2026-11-14 12:00:00")
@pytest.mark.parametrize("force", [False, True])
@pytest.mark.parametrize("linus_recent", [False, True])
def test_maintainers_only_rpc_preserves_every_tree_cadence(
    seeded_db, tmp_path, monkeypatch, force, linus_recent
):
    from mimir import mainline
    from mimir.config import TreeConfig
    from mimir.datetime_utils import aware_utc
    from mimir.models import MainlineState

    now = datetime.now(UTC)
    recent = now - timedelta(minutes=10)
    due = now - timedelta(hours=2)
    timestamps = {
        "linus": recent if linus_recent else due,
        "next": recent,
        "stable": due,
        "unseen": None,
    }
    trees = {
        slug: TreeConfig(
            url="https://example.com/tree.git",
            path=tmp_path / slug,
            walk_every_seconds=3600,
        )
        for slug in timestamps
    }
    head = _build_minimal_tree_with_maintainers(trees["linus"].path)
    monkeypatch.setattr(settings, "trees", trees)
    with seeded_db() as session:
        for slug, timestamp in timestamps.items():
            if timestamp is not None:
                session.add(MainlineState(tree_name=slug, last_walked_at=timestamp))
        session.commit()
    assert (now - recent).total_seconds() < 3600 < (now - due).total_seconds()

    ensured = []
    loads = []
    original_load = mainline.load_maintainers

    def load(*args, **kwargs):
        loads.append((kwargs["tree_name"], kwargs["force"]))
        return original_load(*args, **kwargs)

    monkeypatch.setattr(mainline, "load_maintainers", load)
    monkeypatch.setattr(
        mainline,
        "_ensure_tree",
        lambda tree, **kw: ensured.append(tree.path.name) or tree.path,
    )
    monkeypatch.setattr(
        mainline,
        "walk_commits",
        lambda *a, **kw: pytest.fail("skip-commits must prevent walking"),
    )
    with broker_running(short_socket_path("maintainers-cadence")):
        client = BrokerClient(short_socket_path("maintainers-cadence"))
        try:
            result = client.call(
                UpdateMainlineRequest(skip_fetch=True, skip_commits=True, force=force)
            )
        finally:
            client.close()

    linus_runs = force or not linus_recent
    assert ensured == (["linus"] if linus_runs else []) + (
        ["next"] if force else []
    ) + ["stable", "unseen"]
    assert loads == ([("linus", force)] if linus_runs else [])
    assert result["maintainers_ran"] is linus_runs
    if linus_runs:
        assert result["subsystems_loaded"] == 1
        assert result["mainline_head"] == head
    assert result["commits_ran"] is False
    assert all(tr["ok"] for tr in result["trees"].values())
    with seeded_db() as session:
        for slug, timestamp in timestamps.items():
            state = session.get(MainlineState, slug)
            if timestamp is None:
                assert state is None
            else:
                assert aware_utc(state.last_walked_at) == timestamp


@pytest.mark.parametrize("reloaded", [True, False])
def test_update_mainline_warms_activity_only_after_a_reload(monkeypatch, reloaded):
    """A reload moves every activity cache key; the web reads them cache-only,
    so the handler refills them at once instead of waiting for the slow warm."""
    from mimir import mainline
    from mimir.broker.handlers import maintenance, warm

    monkeypatch.setattr(
        mainline,
        "update_mainline",
        lambda **_: mainline.UpdateMainlineResult(maintainers_ran=reloaded),
    )
    warmed = []
    monkeypatch.setattr(
        warm,
        "_run_targets",
        lambda targets, **_: (
            warmed.extend(label for label, _ in targets) or ([], [], 0, [])
        ),
    )

    reply = maintenance.handle_update_mainline(UpdateMainlineRequest())

    assert reply.ok
    assert warmed == (
        [
            "most_active_subsystems_global (7d)",
            "most_active_maintainers (7d)",
            "maintainer_recent (30d)",
        ]
        if reloaded
        else []
    )


def test_update_mainline_keeps_success_when_activity_warm_fails(monkeypatch, caplog):
    from mimir import directories, mainline, maintainer_activity
    from mimir.broker.handlers import maintenance

    monkeypatch.setattr(
        mainline,
        "update_mainline",
        lambda **_: mainline.UpdateMainlineResult(maintainers_ran=True),
    )
    attempts = []

    def fail_subsystems(session, **kwargs):
        attempts.append("subsystems")
        raise RuntimeError("activity probe failure")

    monkeypatch.setattr(
        directories, "_most_active_subsystems_global_full", fail_subsystems
    )
    monkeypatch.setattr(
        maintainer_activity,
        "maintainer_activity_rows",
        lambda session: attempts.append("maintainers"),
    )
    reply = maintenance.handle_update_mainline(UpdateMainlineRequest())
    assert reply.ok
    assert attempts == ["subsystems", "maintainers"]
    assert any(
        record.levelname == "WARNING"
        and record.message.startswith("activity warm after MAINTAINERS reload:")
        and "activity probe failure" in record.message
        for record in caplog.records
    )
