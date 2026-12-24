"""`admin`: operator surfaces grouped under one Click group.

The submodules attach their commands to the top-level `admin_group`
at import time. The `cli` package `__init__.py` imports each submodule
to trigger the registration, then exposes `admin_group` for
`register_cli` to attach to the Flask app.
"""

import click


@click.group("admin")
def admin_group() -> None:
    """Administrative operations on the underlying data."""


def broker_click_error(exc, *kinds: str) -> click.ClickException:
    """Turn a broker `Reply.error` back into the direct path's message.

    The broker client raises `BrokerUnavailable("<op>: <reply.error>")`,
    and a service-layer exception travels as `"<Kind>:<msg>"`. When the
    reply error starts with one of `kinds` (`"InboxNotFound"`, ...) the
    operator sees the bare `<msg>`, exactly what the direct path printed;
    anything else keeps the full string visible.
    """
    raw = str(exc)
    _, _, reply_error = raw.partition(": ")
    for kind in kinds:
        if reply_error.startswith(f"{kind}:"):
            return click.ClickException(reply_error[len(kind) + 1 :])
    return click.ClickException(raw)


# Side-effect imports: each submodule attaches commands to admin_group
# (or to its own nested group within admin_group) at import time.
from mimir.cli.admin import canonicals as _canonicals  # noqa: F401, E402
from mimir.cli.admin import failures as _failures  # noqa: F401, E402
from mimir.cli.admin import inbox as _inbox  # noqa: F401, E402
from mimir.cli.admin import robots as _robots  # noqa: F401, E402
from mimir.cli.admin import traffic as _traffic  # noqa: F401, E402
