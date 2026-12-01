"""Global (cross-inbox) maintainer profile page.

`/maintainers/<address>` has
no `<inbox_name>` segment: a maintainer's MAINTAINERS entry and their
review-trailer activity both span every configured inbox, so the page
is a site-level surface, not a per-inbox one. `current_inbox` is
passed as `None` to `render_template`, which base.html already treats
as falsy (no inbox nav links). The profile advertises its cross-inbox feed.
"""

from email.utils import parseaddr

from flask import abort, make_response, redirect, render_template, request

from mimir.directories import cached_subsystem_targets
from mimir.extensions import SessionLocal
from mimir.linus_pulls import linus_pulls
from mimir.mailmap import identity_addresses
from mimir.maintainer_directory import (
    MaintainerProfile,
    cached_maintainer_review_counts,
    co_maintainers,
    maintainer_path,
    resolve_maintainer_profile,
)
from mimir.maintainer_recent import (
    RECENT_WINDOW_DAYS,
    cached_recent,
    last_activity,
)
from mimir.seo.descriptions import DESCRIPTION_MAX, _clip, plural
from mimir.web._blueprint import bp_web
from mimir.web.filters import _listing_name_filter, _subsystem_label_filter
from mimir.web.urls import _site_base

# Subsystem labels named in the Person's `knowsAbout`.
KNOWS_ABOUT_LIMIT = 10


def _json_ld_maintainer(
    profile: MaintainerProfile,
    canonical_url: str,
    labels: list[str],
    date_modified=None,
) -> dict:
    """Date the newest rendered activity, without claiming full change tracking."""
    name = _listing_name_filter(profile.name)
    if name == "unknown sender":
        name = "Linux kernel maintainer"
    person = {"@type": "Person", "name": name, "url": canonical_url}
    if labels:
        person["knowsAbout"] = labels[:KNOWS_ABOUT_LIMIT]
    payload = {
        "@context": "https://schema.org",
        "@type": "ProfilePage",
        "name": name,
        "url": canonical_url,
        "mainEntity": person,
    }
    if date_modified is not None:
        payload["dateModified"] = date_modified.isoformat()
    return payload


def _description(profile, labels, recent, review_inboxes) -> str:
    """Lead with this month's figures, which differ page to page and move with
    new mail; fall back to ownership and list reach while the row is cold."""
    safe_name = _listing_name_filter(profile.name)
    ownership = ", ".join(labels[:2])
    if len(labels) > 2:
        ownership += f" and {len(labels) - 2} more"
    if recent is not None:
        lead = f"{safe_name}: " if safe_name != "unknown sender" else ""
        description = (
            f"{lead}{plural(recent['message_count'], 'message')} and "
            f"{plural(recent['review_count'], 'review trailer')} in the last "
            f"{RECENT_WINDOW_DAYS} days."
        )
        if ownership:
            description += f" Linux kernel maintainer of {ownership}."
    else:
        description = "Linux kernel maintainer"
        if ownership:
            description += f" of {ownership}"
        description += ". Recent messages and review activity"
        if review_inboxes:
            description += f" across {plural(len(review_inboxes), 'mailing list')}"
        description += "."
    return _clip(description, DESCRIPTION_MAX)


@bp_web.route("/maintainers/<path:address>")
def maintainer_view(address: str):
    """Cross-inbox profile page for one MAINTAINERS `M:` address: what
    they maintain and how busy those sections are, co-maintainers, their
    postings and review trailers over the last 30 days, their pull requests
    to Linus this cycle, and all-time review activity per inbox.

    Every data section but one is cache-only; a cold one is omitted, never
    computed on the request. The exception is the co-maintainer list, one
    indexed query over `subsystem_maintainers` computed on a miss and cached
    with the rules version (`co_maintainers`). The ETag is a digest of the
    rendered body (see `CONTEXT.md` "What the page ETags version"), so it
    moves exactly when the page does, whichever cache, rules version or env
    knob moved it.

    No 301 redirect for mixed-case input, matching the reviewer
    route's posture: the `<link rel="canonical">` in the template
    handles duplicate-URL dedup.
    """
    address_normalized = address.lower()
    with SessionLocal() as session:
        profile = resolve_maintainer_profile(session, address)
        if profile is None:
            abort(404)
        if profile.address != address_normalized:
            return redirect(maintainer_path(profile.address), code=301)
        review_counts = cached_maintainer_review_counts(session, address_normalized)
        subsystem_targets = cached_subsystem_targets(session)
        recent = cached_recent(session, profile.address)
        peers = [
            {"url": maintainer_path(peer), "name": name, "address": peer}
            for peer, name, _shared in co_maintainers(session, profile.address)
        ]
        pulls = linus_pulls(session, compute_on_miss=False)
        pull_rows = None
        if pulls is not None:
            identities = set(identity_addresses(session, profile.address))
            pull_rows = [
                row
                for row in pulls.rows
                if parseaddr(row.author or "")[1].lower() in identities
            ]

    # Missing profiles above either redirect to a live address or abort with 404.
    assert profile is not None

    # Counts and profile refresh independently. Use one snapshot for both
    # chips and the header total, including an intentionally empty snapshot.
    review_inboxes = (
        profile.review_inboxes
        if review_counts is None
        else sorted(review_counts, key=lambda name: (-review_counts[name], name))
    )
    labels = [_subsystem_label_filter(name) for name, _status in profile.subsystems]
    base = _site_base()
    canonical_url = base + maintainer_path(address_normalized)
    response = make_response(
        render_template(
            "maintainer.html",
            profile=profile,
            maintainer_feed_url=maintainer_path(profile.address) + "/feed.atom",
            subsystem_targets=subsystem_targets,
            subsystem_activity=(recent or {}).get("subsystems", {}),
            co_maintainers=peers,
            review_counts=review_counts,
            review_inboxes=review_inboxes,
            canonical_url=canonical_url,
            recent=recent,
            recent_window_days=RECENT_WINDOW_DAYS,
            pull_rows=pull_rows,
            pull_anchor=pulls.anchor if pulls is not None else None,
            profile_description=_description(profile, labels, recent, review_inboxes),
            page_json_ld=_json_ld_maintainer(
                profile, canonical_url, labels, last_activity(recent)
            ),
            current_inbox=None,
        )
    )
    # Body digest: every input, config knobs and base-template globals
    # included, reaches the validator by construction. A 304 still pays for
    # the cache reads and the render, which are all this page costs.
    response.add_etag()
    return response.make_conditional(request)
