"""`admin traffic ...`: operator-defined request classes (`traffic_rules`).

Writes go through the broker like `admin robots`; `list` and `show` read
the database directly. Rules apply only while TRAFFIC_RULES_ENABLED is set
on the web tier, and each web worker picks up an edit within
TRAFFIC_RULES_REFRESH_SEC.
"""

import re
import time
from datetime import UTC, datetime
from types import SimpleNamespace

import click

from mimir.cli.admin import admin_group, broker_click_error
from mimir.extensions import SessionLocal
from mimir.traffic_rules import (
    FIELDS,
    MATCH_FIELDS,
    MODES,
    REFERRER_VALUES,
    get_rule,
    list_rules,
    rule_state,
    rule_to_dict,
)

_ERRORS = ("TrafficRuleNotFound", "InvalidTrafficRule")
_UNITS = {"m": 60, "h": 3600, "d": 86_400}


def _duration(_ctx, _param, value: str | None) -> int | None:
    if value is None:
        return None
    m = re.fullmatch(r"(\d{1,4})([mhd])", value)
    if not m:
        raise click.BadParameter("use a number and m, h or d, e.g. 7d")
    return int(m[1]) * _UNITS[m[2]]


def _when(ts: int | None) -> str:
    if ts is None:
        return "never"
    return datetime.fromtimestamp(ts, UTC).strftime("%Y-%m-%d %H:%M UTC")


def _call(request) -> object:
    from mimir.broker.client import BrokerUnavailable, get_broker_client

    try:
        return get_broker_client().call(request)["result"]
    except BrokerUnavailable as exc:
        raise broker_click_error(exc, *_ERRORS)


def _echo_rule(rule: dict) -> None:
    state = rule_state(SimpleNamespace(**rule), int(time.time()))
    click.echo(f"{rule['name']}  [{state}]  slot={rule['slot']}")
    for f in FIELDS:
        if f != "disable_at" and rule[f] is not None:
            click.echo(f"  {f}: {rule[f]}")
    click.echo(f"  disable_at: {_when(rule['disable_at'])}")


def _match_options(fn):
    """The match and action options `add` and `update` share."""
    for decl, kw in reversed(
        [
            (("--mode",), {"type": click.Choice(MODES)}),
            (("--per-minute",), {"type": int}),
            (("--ua", "ua_exact"), {"multiple": True, "help": "Exact User-Agent."}),
            (("--ua-contains",), {"multiple": True}),
            (("--accept-language",), {}),
            (("--sec-fetch-site",), {}),
            (("--sec-fetch-mode",), {}),
            (("--sec-fetch-dest",), {}),
            (("--referrer",), {"type": click.Choice(REFERRER_VALUES)}),
            (("--path-prefix",), {}),
            (("--path-not",), {}),
            (("--note",), {}),
            (("--lifetime",), {"callback": _duration, "help": "e.g. 7d (default)."}),
            (("--no-expiry",), {"is_flag": True}),
        ]
    ):
        fn = click.option(*decl, **kw)(fn)
    return fn


def _given(opts: dict) -> dict:
    """The fields an invocation set: options left at None or an empty
    tuple were not given."""
    out = {}
    for f in FIELDS:
        v = opts.get(f)
        if v is None or v == ():
            continue
        out[f] = list(v) if isinstance(v, tuple) else v
    return out


def _expiry(lifetime: int | None, no_expiry: bool) -> dict:
    if lifetime is not None and no_expiry:
        raise click.UsageError("--lifetime and --no-expiry are exclusive")
    if no_expiry:
        return {"disable_at": None}
    if lifetime is not None:
        return {"disable_at": int(time.time()) + lifetime}
    return {}


@admin_group.group("traffic")
def admin_traffic_group() -> None:
    """Request classes applied to browser-presenting traffic.

    A rule matches on request headers (AND of the fields set) and either
    observes (logs only), budgets (429 past per-minute, host-wide) or
    denies (403). The first match by creation order wins. A rule stops
    applying at its disable_at (default 7 days after add) and is removed
    by `prune` 7 days later."""


@admin_traffic_group.command("list")
def admin_traffic_list() -> None:
    with SessionLocal() as session:
        rules = list_rules(session)
    if not rules:
        click.echo("(no rules)")
        return
    now = int(time.time())
    for r in rules:
        matched = " ".join(
            f"{f}={getattr(r, f)!r}" for f in MATCH_FIELDS if getattr(r, f) is not None
        )
        budget = f"/{r.per_minute}m" if r.mode == "budget" else ""
        click.echo(
            f"{r.name}  {rule_state(r, now)}  {r.mode}{budget}  "
            f"until={_when(r.disable_at)}  {matched}"
        )


@admin_traffic_group.command("show")
@click.argument("name")
def admin_traffic_show(name: str) -> None:
    with SessionLocal() as session:
        rule = get_rule(session, name)
        if rule is None:
            raise click.ClickException(f"no rule named {name!r}")
        _echo_rule(rule_to_dict(rule))


@admin_traffic_group.command("add")
@click.argument("name")
@_match_options
@click.option("--disabled", is_flag=True, help="Add without applying it.")
def admin_traffic_add(name, lifetime, no_expiry, disabled, **opts) -> None:
    """Add a rule. Mode defaults to observe, so a new rule only logs."""
    from mimir.broker.protocol import TrafficAddRequest

    fields = {"mode": "observe", **_given(opts), **_expiry(lifetime, no_expiry)}
    if disabled:
        fields["enabled"] = False
    _echo_rule(_call(TrafficAddRequest(name=name, fields=fields)))


@admin_traffic_group.command("update")
@click.argument("name")
@_match_options
@click.option(
    "--clear",
    multiple=True,
    type=click.Choice([f for f in FIELDS if f not in ("mode", "enabled")]),
    help="Unset a field (repeatable).",
)
def admin_traffic_update(name, lifetime, no_expiry, clear, **opts) -> None:
    """Change a rule. `--lifetime 7d` re-arms it for 7 days from now."""
    from mimir.broker.protocol import TrafficUpdateRequest

    changes = {**dict.fromkeys(clear), **_given(opts), **_expiry(lifetime, no_expiry)}
    if not changes:
        raise click.UsageError("nothing to change")
    _echo_rule(_call(TrafficUpdateRequest(name=name, changes=changes)))


def _set_enabled(name: str, enabled: bool) -> None:
    from mimir.broker.protocol import TrafficUpdateRequest

    rule = _call(TrafficUpdateRequest(name=name, changes={"enabled": enabled}))
    _echo_rule(rule)


@admin_traffic_group.command("enable")
@click.argument("name")
def admin_traffic_enable(name: str) -> None:
    """Apply a rule again. A retired rule also needs `update --lifetime`."""
    _set_enabled(name, True)


@admin_traffic_group.command("disable")
@click.argument("name")
def admin_traffic_disable(name: str) -> None:
    _set_enabled(name, False)


@admin_traffic_group.command("remove")
@click.argument("name")
def admin_traffic_remove(name: str) -> None:
    from mimir.broker.protocol import TrafficRemoveRequest

    _call(TrafficRemoveRequest(name=name))
    click.echo(f"removed rule {name!r}")


@admin_traffic_group.command("prune")
def admin_traffic_prune() -> None:
    """Delete rules past their retention window (the scheduler runs this)."""
    from mimir.broker.protocol import TrafficPruneRequest

    removed = _call(TrafficPruneRequest())
    if removed:
        click.echo(f"pruned {len(removed)} rule(s): {', '.join(removed)}")
