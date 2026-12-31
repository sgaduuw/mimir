"""Operator-defined request classes: CRUD, validation and lifecycle for
`TrafficRule` rows. Backs `mimir admin traffic` and the broker handlers;
`mimir.web.traffic_gate` reads the rows and applies them.

Shape mirrors `mimir.robots`: the public functions are the single write
surface, every mutator writes through the broker's WriterThread, and
validation lives in one function (`validate_rule`) that add and update
both call on the complete rule, so the two cannot accept different things.

Lifecycle: a rule is applied until its `disable_at`, then kept, unapplied,
for `RETAIN_SEC` so an operator can revive it, then removed by `prune`.
`rule_state` is the only place that decides which of those a rule is in;
the gate, the CLI listing and `prune` all ask it.
"""

import re
import time
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from mimir.models import TrafficRule

# ponytail: both fixed at one week, the window the operator asked for;
# promote to Settings when someone wants to tune them.
DEFAULT_LIFETIME_SEC = 7 * 86_400
RETAIN_SEC = 7 * 86_400
# Fixed bucket slots in the web tier's shared rules file, and the most
# rules the table holds. A constant, not a setting: the broker allocates
# slots and the web tier sizes the file, and two settings could disagree.
SLOTS = 16

MODES = ("observe", "budget", "deny")
REFERRER_VALUES = ("absent", "present", "self", "origin")

# Short label, printed in every access-log line a rule matches.
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,39}$")
# Header values are compared verbatim, so keep them printable and
# bounded: no control characters, nothing a log line could be split on.
_PRINTABLE_RE = re.compile(r"^[\x20-\x7e]+$")
_MAX_UA = 512
_MAX_VALUE = 256
_MAX_LIST = 32

MATCH_FIELDS = (
    "ua_exact",
    "ua_contains",
    "accept_language",
    "sec_fetch_site",
    "sec_fetch_mode",
    "sec_fetch_dest",
    "referrer",
    "path_prefix",
    "path_not",
)
# Everything `add` and `update` may set; `name`, `slot` and the
# timestamps are the service's own.
FIELDS = (*MATCH_FIELDS, "mode", "per_minute", "enabled", "disable_at", "note")


class TrafficRuleValidationError(ValueError):
    """CRUD input failed validation. Message is operator-facing."""


class TrafficRuleNotFound(LookupError):
    """A CRUD op named a rule that does not exist."""


def rule_state(rule: Any, now: int) -> str:
    """`active`, `disabled`, `retired` or `due`, from `enabled` and
    `disable_at` alone, so it works on an ORM row and on the gate's own
    compiled copy alike.

    `retired` (past `disable_at`) outranks a manual disable: a retired
    rule is on its way out whatever `enabled` says, and `due` (past the
    retention window too) is what `prune` removes."""
    if rule.disable_at is not None:
        if now >= rule.disable_at + RETAIN_SEC:
            return "due"
        if now >= rule.disable_at:
            return "retired"
    return "active" if rule.enabled else "disabled"


def _string(field: str, value: Any, limit: int) -> str:
    if not isinstance(value, str) or not _PRINTABLE_RE.fullmatch(value):
        raise TrafficRuleValidationError(
            f"{field} must be printable ASCII, got {value!r}"
        )
    if len(value) > limit:
        raise TrafficRuleValidationError(f"{field} is longer than {limit} characters")
    return value


def _string_list(field: str, value: Any) -> list[str] | None:
    if value is None:
        return None
    if not isinstance(value, list) or len(value) > _MAX_LIST:
        raise TrafficRuleValidationError(
            f"{field} must be a list of at most {_MAX_LIST} strings"
        )
    out = [_string(field, v, _MAX_UA) for v in value]
    return out or None


def validate_name(name: Any) -> str:
    if not isinstance(name, str) or not NAME_RE.fullmatch(name):
        raise TrafficRuleValidationError(
            f"name must match {NAME_RE.pattern}, got {name!r}"
        )
    return name


def validate_rule(fields: dict[str, Any]) -> dict[str, Any]:
    """Normalise and check one COMPLETE rule (every key of `FIELDS`
    present). Returns the cleaned dict. Raises TrafficRuleValidationError.

    Add calls it on the new rule and update on the merged result, so a
    rule can never reach the table in a shape one of them would refuse."""
    unknown = set(fields) - set(FIELDS)
    if unknown:
        raise TrafficRuleValidationError(f"unknown fields: {sorted(unknown)}")
    out: dict[str, Any] = dict.fromkeys(FIELDS)
    out.update(fields)

    out["ua_exact"] = _string_list("ua_exact", out["ua_exact"])
    out["ua_contains"] = _string_list("ua_contains", out["ua_contains"])
    for field in ("sec_fetch_site", "sec_fetch_mode", "sec_fetch_dest"):
        # Sec-Fetch values are lowercase tokens; store them so, and the gate
        # compares the header lowered.
        if out[field] is not None:
            out[field] = _string(field, out[field], _MAX_VALUE).lower()
    for field in (
        "accept_language",
        "path_prefix",
        "path_not",
    ):
        if out[field] is not None:
            out[field] = _string(field, out[field], _MAX_VALUE)
    for field in ("path_prefix", "path_not"):
        if out[field] is not None and not out[field].startswith("/"):
            raise TrafficRuleValidationError(f"{field} must start with '/'")
    # Every path starts with "/", so that prefix constrains nothing.
    if out["path_prefix"] == "/":
        out["path_prefix"] = None
    if out["path_not"] == "/":
        raise TrafficRuleValidationError("path_not '/' excludes every path")
    if out["referrer"] is not None and out["referrer"] not in REFERRER_VALUES:
        raise TrafficRuleValidationError(
            f"referrer must be one of {REFERRER_VALUES}, got {out['referrer']!r}"
        )
    # A rule with no match field would match every browser request.
    if all(out[f] is None for f in MATCH_FIELDS):
        raise TrafficRuleValidationError("a rule needs at least one match field")
    # `path_not` alone narrows nothing: it would match every other page.
    if all(out[f] is None for f in MATCH_FIELDS if f != "path_not"):
        raise TrafficRuleValidationError(
            "path_not only narrows another match field; add one"
        )

    if out["mode"] not in MODES:
        raise TrafficRuleValidationError(
            f"mode must be one of {MODES}, got {out['mode']!r}"
        )
    per_minute = out["per_minute"]
    if out["mode"] == "budget":
        if (
            not isinstance(per_minute, int)
            or isinstance(per_minute, bool)
            or not 1 <= per_minute <= 100_000
        ):
            raise TrafficRuleValidationError(
                "budget mode needs per_minute between 1 and 100000"
            )
    elif per_minute is not None:
        raise TrafficRuleValidationError("per_minute applies to budget mode only")

    out["enabled"] = True if out["enabled"] is None else out["enabled"]
    if not isinstance(out["enabled"], bool):
        raise TrafficRuleValidationError("enabled must be a boolean")
    disable_at = out["disable_at"]
    if disable_at is not None and (
        not isinstance(disable_at, int) or isinstance(disable_at, bool)
    ):
        raise TrafficRuleValidationError("disable_at must be Unix seconds")
    if out["note"] is not None:
        out["note"] = _string("note", out["note"], 1000)
    return out


def rule_to_dict(rule: Any) -> dict[str, Any]:
    """An ORM row or a Core Row (inside a writer closure) as a plain dict."""
    return {
        "id": rule.id,
        "name": rule.name,
        "slot": rule.slot,
        **{f: getattr(rule, f) for f in FIELDS},
        "created_at": rule.created_at,
        "updated_at": rule.updated_at,
    }


def list_rules(session: Session) -> list[TrafficRule]:
    """Every row, in match order (oldest first: the first match wins)."""
    return list(session.execute(select(TrafficRule).order_by(TrafficRule.id)).scalars())


def get_rule(session: Session, name: str) -> TrafficRule | None:
    return session.execute(
        select(TrafficRule).where(TrafficRule.name == validate_name(name))
    ).scalar_one_or_none()


def _free_slot(conn) -> int:
    used = set(conn.execute(select(TrafficRule.slot)).scalars())
    for slot in range(SLOTS):
        if slot not in used:
            return slot
    raise TrafficRuleValidationError(
        f"all {SLOTS} rule slots are in use; remove a rule first"
    )


def add_rule(name: str, fields: dict[str, Any], *, now: int | None = None) -> dict:
    """Insert one rule. `disable_at` defaults to one lifetime from now;
    pass `disable_at=None` explicitly in `fields` for no limit."""
    from mimir.broker.writes import submit_write

    name = validate_name(name)
    now = int(time.time()) if now is None else now
    fields = dict(fields)
    fields.setdefault("disable_at", now + DEFAULT_LIFETIME_SEC)
    clean = validate_rule(fields)

    def _fn(conn):
        if conn.execute(select(TrafficRule.id).where(TrafficRule.name == name)).first():
            raise TrafficRuleValidationError(
                f"rule {name!r} already exists; use update"
            )
        slot = _free_slot(conn)
        conn.execute(
            sqlite_insert(TrafficRule).values(
                name=name, slot=slot, created_at=now, updated_at=now, **clean
            )
        )
        row = conn.execute(select(TrafficRule).where(TrafficRule.name == name)).one()
        return rule_to_dict(row)

    return submit_write(f"traffic:add:{name}", _fn, timeout=30)


def update_rule(name: str, changes: dict[str, Any], *, now: int | None = None) -> dict:
    """Apply `changes` (a subset of `FIELDS`; a value of None clears that
    field) and validate the merged rule as a whole."""
    from mimir.broker.writes import submit_write

    name = validate_name(name)
    now = int(time.time()) if now is None else now
    unknown = set(changes) - set(FIELDS)
    if unknown:
        raise TrafficRuleValidationError(f"unknown fields: {sorted(unknown)}")

    def _fn(conn):
        row = conn.execute(select(TrafficRule).where(TrafficRule.name == name)).first()
        if row is None:
            raise TrafficRuleNotFound(f"no rule named {name!r}")
        merged = {f: getattr(row, f) for f in FIELDS}
        merged.update(changes)
        # Leaving budget mode drops its rate, so `--mode deny` after a
        # budget works without also clearing per_minute by hand.
        if merged["mode"] != "budget" and "per_minute" not in changes:
            merged["per_minute"] = None
        clean = validate_rule(merged)
        conn.execute(
            TrafficRule.__table__.update()
            .where(TrafficRule.__table__.c.name == name)
            .values(updated_at=now, **clean)
        )
        row = conn.execute(select(TrafficRule).where(TrafficRule.name == name)).one()
        return rule_to_dict(row)

    return submit_write(f"traffic:update:{name}", _fn, timeout=30)


def remove_rule(name: str) -> None:
    from mimir.broker.writes import submit_write

    name = validate_name(name)

    def _fn(conn):
        result = conn.execute(delete(TrafficRule).where(TrafficRule.name == name))
        if result.rowcount == 0:
            raise TrafficRuleNotFound(f"no rule named {name!r}")

    submit_write(f"traffic:remove:{name}", _fn, timeout=30)


def prune(*, now: int | None = None) -> list[str]:
    """Remove every rule `rule_state` calls `due`; return their names.
    Decided in Python by `rule_state`, not by a parallel SQL predicate,
    so the listing and the removal can never disagree. The table holds
    at most `SLOTS` rows."""
    from mimir.broker.writes import submit_write

    now = int(time.time()) if now is None else now

    def _fn(conn):
        rows = conn.execute(select(TrafficRule)).all()
        due = [r for r in rows if rule_state(r, now) == "due"]
        if due:
            conn.execute(
                delete(TrafficRule).where(TrafficRule.id.in_([r.id for r in due]))
            )
        return sorted(r.name for r in due)

    return submit_write("traffic:prune", _fn, timeout=30)
