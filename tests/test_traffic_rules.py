"""`mimir.traffic_rules` (validation, lifecycle, CRUD through the broker)
and the `admin traffic` CLI."""

import time
from types import SimpleNamespace

import pytest
from click.testing import CliRunner

from mimir import traffic_rules as tr
from mimir.cli.admin import admin_group
from mimir.extensions import SessionLocal

NOW = 1_800_000_000
DAY = 86_400


def _fields(**kw):
    return {"mode": "observe", "sec_fetch_site": "none", **kw}


# ----- rule_state: the one lifecycle predicate ---------------------------


@pytest.mark.parametrize(
    "enabled,disable_at,now,state",
    [
        (True, None, NOW, "active"),
        (False, None, NOW, "disabled"),
        (True, NOW + 1, NOW, "active"),
        (True, NOW, NOW, "retired"),
        # Retired outranks a manual disable.
        (False, NOW - 1, NOW, "retired"),
        (True, NOW - tr.RETAIN_SEC + 1, NOW, "retired"),
        (True, NOW - tr.RETAIN_SEC, NOW, "due"),
        (False, NOW - tr.RETAIN_SEC, NOW, "due"),
    ],
)
def test_rule_state(enabled, disable_at, now, state):
    rule = SimpleNamespace(enabled=enabled, disable_at=disable_at)
    assert tr.rule_state(rule, now) == state


# ----- validate_rule ------------------------------------------------------


@pytest.mark.parametrize(
    "fields,message",
    [
        ({"mode": "observe"}, "at least one match field"),
        ({"mode": "observe", "path_not": "/static/"}, "path_not only narrows"),
        (_fields(mode="budget"), "per_minute"),
        (_fields(mode="budget", per_minute=0), "per_minute"),
        (_fields(mode="budget", per_minute=True), "per_minute"),
        (_fields(per_minute=5), "budget mode only"),
        (_fields(mode="block"), "mode must be"),
        (_fields(referrer="maybe"), "referrer must be"),
        (_fields(path_prefix="api/"), "must start with '/'"),
        (_fields(ua_exact=["a\nb"]), "printable"),
        (_fields(accept_language="x" * 257), "longer than"),
        (_fields(ua_contains=["x"] * 33), "at most"),
        (_fields(enabled="yes"), "boolean"),
        (_fields(disable_at="soon"), "Unix seconds"),
        (_fields(colour="red"), "unknown fields"),
    ],
)
def test_validate_rule_refuses(fields, message):
    with pytest.raises(tr.TrafficRuleValidationError, match=message):
        tr.validate_rule(fields)


@pytest.mark.parametrize("name", ["", "UPPER", "-lead", "a b", "x" * 41])
def test_validate_name_refuses(name):
    with pytest.raises(tr.TrafficRuleValidationError):
        tr.validate_name(name)


def test_validate_rule_fills_defaults():
    out = tr.validate_rule(_fields(ua_contains=[]))
    assert out["enabled"] is True
    # An empty list is no constraint, stored as NULL like an absent one.
    assert out["ua_contains"] is None
    assert set(out) == set(tr.FIELDS)


# ----- CRUD through the broker -------------------------------------------


def test_add_defaults_to_one_lifetime_and_allocates_slots():
    a = tr.add_rule("first", _fields(), now=NOW)
    b = tr.add_rule("second", _fields(), now=NOW)
    assert a["disable_at"] == NOW + tr.DEFAULT_LIFETIME_SEC
    assert (a["slot"], b["slot"]) == (0, 1)
    tr.remove_rule("first")
    # The freed slot is reused by the next rule.
    assert tr.add_rule("third", _fields(), now=NOW)["slot"] == 0


def test_add_no_expiry_and_duplicate_name():
    rule = tr.add_rule("forever", _fields(disable_at=None), now=NOW)
    assert rule["disable_at"] is None
    with pytest.raises(tr.TrafficRuleValidationError, match="already exists"):
        tr.add_rule("forever", _fields(), now=NOW)


def test_add_refuses_when_slots_exhausted(monkeypatch):
    monkeypatch.setattr(tr, "SLOTS", 2)
    tr.add_rule("one", _fields(), now=NOW)
    tr.add_rule("two", _fields(), now=NOW)
    with pytest.raises(tr.TrafficRuleValidationError, match="slots are in use"):
        tr.add_rule("three", _fields(), now=NOW)


def test_update_validates_the_merged_rule():
    tr.add_rule("r", _fields(), now=NOW)
    # Clearing the only match field would leave a match-everything rule.
    with pytest.raises(tr.TrafficRuleValidationError, match="at least one"):
        tr.update_rule("r", {"sec_fetch_site": None}, now=NOW)
    # Budget without a rate is refused on update exactly as on add.
    with pytest.raises(tr.TrafficRuleValidationError, match="per_minute"):
        tr.update_rule("r", {"mode": "budget"}, now=NOW)
    out = tr.update_rule("r", {"mode": "budget", "per_minute": 30}, now=NOW + 5)
    assert (out["mode"], out["per_minute"], out["updated_at"]) == (
        "budget",
        30,
        NOW + 5,
    )
    assert out["created_at"] == NOW


def test_update_and_remove_unknown_name():
    with pytest.raises(tr.TrafficRuleNotFound):
        tr.update_rule("ghost", {"note": "x"})
    with pytest.raises(tr.TrafficRuleNotFound):
        tr.remove_rule("ghost")


def test_prune_removes_only_due_rules():
    tr.add_rule("live", _fields(), now=NOW)
    tr.add_rule("retired", _fields(disable_at=NOW - 1), now=NOW)
    tr.add_rule("due", _fields(disable_at=NOW - tr.RETAIN_SEC), now=NOW)
    tr.add_rule("forever", _fields(disable_at=None), now=NOW)
    assert tr.prune(now=NOW) == ["due"]
    with SessionLocal() as s:
        names = [r.name for r in tr.list_rules(s)]
    assert names == ["live", "retired", "forever"]


# ----- CLI ----------------------------------------------------------------


def _cli(*args):
    return CliRunner().invoke(admin_group, ["traffic", *args])


def test_cli_accepts_referrer_self():
    r = _cli("add", "retry", "--referrer", "self")
    assert r.exit_code == 0, r.output
    with SessionLocal() as s:
        assert tr.get_rule(s, "retry").referrer == "self"


def test_cli_accepts_referrer_origin():
    r = _cli("add", "front", "--referrer", "origin")
    assert r.exit_code == 0, r.output
    with SessionLocal() as s:
        assert tr.get_rule(s, "front").referrer == "origin"


def test_cli_add_update_disable_list_remove():
    r = _cli("add", "probe", "--sec-fetch-site", "none", "--referrer", "absent")
    assert r.exit_code == 0, r.output
    with SessionLocal() as s:
        rule = tr.get_rule(s, "probe")
    assert (rule.mode, rule.referrer) == ("observe", "absent")
    # Default lifetime, measured against the wall clock the CLI used.
    assert abs(rule.disable_at - (time.time() + tr.DEFAULT_LIFETIME_SEC)) < 60

    r = _cli("update", "probe", "--mode", "budget", "--per-minute", "12", "--no-expiry")
    assert r.exit_code == 0, r.output
    r = _cli("update", "probe", "--clear", "referrer", "--ua-contains", "Example")
    assert r.exit_code == 0, r.output
    r = _cli("disable", "probe")
    assert r.exit_code == 0, r.output
    with SessionLocal() as s:
        rule = tr.get_rule(s, "probe")
    assert (rule.mode, rule.per_minute, rule.disable_at) == ("budget", 12, None)
    assert (rule.referrer, rule.ua_contains, rule.enabled) == (None, ["Example"], False)

    r = _cli("list")
    assert r.exit_code == 0 and "probe  disabled  budget/12m" in r.output, r.output
    assert _cli("remove", "probe").exit_code == 0
    assert "(no rules)" in _cli("list").output


def test_cli_lifetime_and_errors():
    r = _cli("add", "short", "--sec-fetch-site", "none", "--lifetime", "2h")
    assert r.exit_code == 0, r.output
    with SessionLocal() as s:
        rule = tr.get_rule(s, "short")
    assert abs(rule.disable_at - (time.time() + 2 * 3600)) < 60

    r = _cli("add", "bad", "--sec-fetch-site", "none", "--lifetime", "2w")
    assert r.exit_code != 0 and "m, h or d" in r.output
    r = _cli(
        "add", "bad", "--lifetime", "1d", "--no-expiry", "--sec-fetch-site", "none"
    )
    assert r.exit_code != 0 and "exclusive" in r.output
    # A service error reaches the operator as its own message.
    r = _cli("add", "bad", "--mode", "budget", "--sec-fetch-site", "none")
    assert r.exit_code != 0 and "budget mode needs per_minute" in r.output
    r = _cli("remove", "ghost")
    assert r.exit_code != 0 and "no rule named 'ghost'" in r.output


# ----- found in review (red against the first cut) -----------------------


def test_leaving_budget_mode_drops_the_rate():
    # The documented escalation: budget, then deny, then back to observe.
    tr.add_rule("esc", _fields(mode="budget", per_minute=120), now=NOW)
    assert tr.update_rule("esc", {"mode": "deny"}, now=NOW)["per_minute"] is None
    out = tr.update_rule("esc", {"mode": "budget", "per_minute": 5}, now=NOW)
    assert out["per_minute"] == 5
    # An explicit rate with a non-budget mode is still refused.
    with pytest.raises(tr.TrafficRuleValidationError, match="budget mode only"):
        tr.update_rule("esc", {"mode": "observe", "per_minute": 5}, now=NOW)


def test_path_prefix_root_is_no_constraint():
    with pytest.raises(tr.TrafficRuleValidationError, match="at least one"):
        tr.validate_rule({"mode": "deny", "path_prefix": "/"})


def test_sec_fetch_values_are_stored_lowercase():
    assert tr.validate_rule(_fields(sec_fetch_site="NONE"))["sec_fetch_site"] == "none"


def test_remove_then_add_same_second_gets_a_new_owner_tag():
    first = tr.add_rule("x", _fields(mode="budget", per_minute=6), now=NOW)
    tr.remove_rule("x")
    second = tr.add_rule("y", _fields(mode="budget", per_minute=6), now=NOW)
    # Precondition: same slot and same second, so only the id can differ.
    assert (first["slot"], first["created_at"]) == (
        second["slot"],
        second["created_at"],
    )
    assert first["id"] != second["id"]


def test_path_not_root_is_refused():
    with pytest.raises(tr.TrafficRuleValidationError, match="excludes every path"):
        tr.validate_rule(_fields(path_not="/"))
