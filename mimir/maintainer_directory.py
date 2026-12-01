"""Cross-inbox maintainer directory: read-only helpers backing the
maintainer index page and per-maintainer profile page.

Two surfaces:

- `all_maintainers`: every distinct `M:` maintainer parsed from the
  kernel tree's MAINTAINERS file (`subsystem_maintainers`), case-
  collapsed since the source file is not consistently cased for the
  same person across sections (e.g. "Andrea.Ho@advantech.com.tw" vs
  "andrea.ho@advantech.com.tw").
- `maintainer_profile`: one maintainer's subsystems plus cross-inbox
  review-trailer activity, keyed by lowercased address.

Both are thin fan-outs over already-indexed columns
(`subsystem_maintainers.address`, `article_trailers.address_normalized`),
cached at the same cadence as the rest of the subsystem-dashboard
family. The TTL is defined locally rather than imported from
`mimir.subsystems`, this module is a standalone concern (a cross-
inbox directory, not a per-subsystem dashboard fan-out) and doesn't
need a dependency on that package for one shared constant.
"""

import re
from dataclasses import dataclass
from urllib.parse import quote

from sqlalchemy import func, select
from sqlalchemy.orm import Session, aliased

from mimir import cache
from mimir.mailmap import canonical_address, identity_addresses, rules_version
from mimir.models import (
    ArticleList,
    ArticleTrailer,
    Inbox,
    Subsystem,
    SubsystemMaintainer,
)
from mimir.trailers import INDEXED_TRAILER_ROLES

# Matches mimir.subsystems.SUBSYSTEM_DASHBOARD_CACHE_TTL_SEC's value;
# kept as a local constant so this module has no import-time
# dependency on the subsystems_dashboard package.
MAINTAINER_DIRECTORY_CACHE_TTL_SEC = 3600


_MAINTAINER_ADDR_RE = re.compile(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+$")


def is_addressable_maintainer_address(address: str) -> bool:
    """Share the profile route's supported address syntax with link emitters."""
    return _MAINTAINER_ADDR_RE.fullmatch(address) is not None


def maintainer_path(address: str) -> str:
    """The site-relative URL for one maintainer's profile page.

    Shared so the profile route's own `<link rel="canonical">`, the
    maintainers sitemap, and the in-page links that point at it cannot
    disagree. `@` stays literal (it is legal in a path segment and the
    canonical form has always kept it), so a link built here matches the
    canonical byte for byte rather than resolving to it via a redirect
    or a duplicate-URL signal.

    Link emitters must first check `is_addressable_maintainer_address`.
    The address is lowercased: MAINTAINERS is not consistently cased for
    the same person across sections, and the route keys on the
    lowercased form.
    """
    return f"/maintainers/{quote(address.lower(), safe='@')}"


@dataclass
class MaintainerProfile:
    """One maintainer's directory entry: identity plus what they
    maintain plus where they've been reviewing.

    `address` is the lowercased canonical address, the cross-inbox
    identity key. `subsystem_maintainers.address` is stored verbatim
    from MAINTAINERS and can vary in case for the same person.

    `name` is the first non-empty MAINTAINERS display name found
    across this address's `M:` entries, or "" when every entry had a
    bare address (rare but legal in MAINTAINERS).

    `subsystems` is `(subsystem_name, status)` pairs for every
    section this address is listed as `M:` on, ordered by subsystem
    name.

    `review_inboxes` is the inbox names where this address appears
    on a review-attestation trailer (Reviewed-by / Acked-by / ...),
    ordered by name. Empty when the maintainer has no indexed review
    activity, which is the MINORITY case: measured against production
    2026-08-04, 1,764 of 1,992 distinct `M:` addresses (88.6%) carry at
    least one indexed trailer. An earlier version of this line claimed
    the opposite ("most entries are never both"), inverting the ratio
    about 9:1 and implying this fan-out is a rare tail when it runs on
    roughly nine profile renders in ten.
    """

    address: str
    name: str
    subsystems: list[tuple[str, str]]
    review_inboxes: list[str]


cache.register("MaintainerProfile", MaintainerProfile)


def all_maintainers(session: Session, *, force: bool = False) -> list[tuple[str, str]]:
    """Every distinct `M:` maintainer, as `(address_lowercased, name)`
    pairs ordered by address.

    Grouped in SQL on `lower(address)` so case-variant duplicates from
    the source file collapse to one row; `MIN(NULLIF(name, ''))`
    picks a display name from whichever grouped entry has one
    (deterministic, alphabetically least, rather than arbitrary row
    order). Rows with an empty address are dropped: MAINTAINERS
    permits a bare `M:` line with no address (rare but legal), and
    there's no identity to key a directory entry on.

    Cached for `MAINTAINER_DIRECTORY_CACHE_TTL_SEC` under
    a key carrying the current rules version. The cached value is a plain
    `list[tuple[str, str]]`; it round-trips through `mimir.cache`
    without registration because the encoder has a generic tuple
    case (`{"__t": "tuple", "v": [...]}`) independent of the
    dataclass/pydantic registry, the same mechanism
    `DailyVolume.days` relies on.
    """

    def compute() -> list[tuple[str, str]]:
        addr = func.lower(SubsystemMaintainer.address)
        rows = session.execute(
            select(
                addr.label("address"),
                func.coalesce(
                    func.min(func.nullif(SubsystemMaintainer.name, "")), ""
                ).label("name"),
            )
            .where(
                SubsystemMaintainer.role == "M",
                SubsystemMaintainer.address != "",
            )
            .group_by(addr)
            .order_by(addr)
        ).all()
        return [(row.address, row.name) for row in rows]

    return cache.get_or_compute(
        session,
        f"maintainers:all:{rules_version(session)}",
        MAINTAINER_DIRECTORY_CACHE_TTL_SEC,
        compute,
        force=force,
    )


def maintainer_profile(
    session: Session, address: str, *, force: bool = False
) -> MaintainerProfile | None:
    """One maintainer's profile, or `None` when `address` isn't a
    known `M:` maintainer.

    `address` is expected already lowercased by the caller (the route
    lowercases the URL segment before calling in).

    Existence is checked with a small indexed lookup BEFORE touching
    the cache, so a miss never writes a cache row: `get_or_compute`
    has no "don't cache this result" escape hatch, and caching `None`
    isn't meaningful here, there'd be nothing to invalidate later when
    MAINTAINERS gains that address. Every call, hit or miss, pays for
    this existence check (a single indexed `SubsystemMaintainer`
    lookup), cheap relative to the full profile build it guards.
    """
    exists = session.execute(
        select(SubsystemMaintainer.id)
        .where(
            func.lower(SubsystemMaintainer.address) == address,
            SubsystemMaintainer.role == "M",
        )
        .limit(1)
    ).first()
    if exists is None:
        return None

    def compute() -> MaintainerProfile:
        rows = session.execute(
            select(
                Subsystem.name.label("subsystem_name"),
                Subsystem.status,
                SubsystemMaintainer.name.label("maintainer_name"),
            )
            .join(SubsystemMaintainer, SubsystemMaintainer.subsystem_id == Subsystem.id)
            .where(
                func.lower(SubsystemMaintainer.address) == address,
                SubsystemMaintainer.role == "M",
            )
            .order_by(Subsystem.name)
        ).all()
        subsystems = [(row.subsystem_name, row.status) for row in rows]
        # First non-empty display name among the maintainer's own
        # entries, in the same subsystem-name order as `subsystems`.
        name = next((row.maintainer_name for row in rows if row.maintainer_name), "")

        review_inboxes = list(
            session.execute(
                select(Inbox.name)
                .join(ArticleList, ArticleList.inbox_id == Inbox.id)
                .join(
                    ArticleTrailer, ArticleTrailer.article_id == ArticleList.article_id
                )
                # Every stored role: no row changes, the index can seek (#831).
                .where(
                    ArticleTrailer.role.in_(INDEXED_TRAILER_ROLES),
                    ArticleTrailer.address_normalized.in_(
                        identity_addresses(session, address)
                    ),
                )
                .distinct()
                .order_by(Inbox.name)
            ).scalars()
        )

        return MaintainerProfile(
            address=address,
            name=name,
            subsystems=subsystems,
            review_inboxes=review_inboxes,
        )

    return cache.get_or_compute(
        session,
        f"maintainer:profile:{address}:{rules_version(session)}",
        MAINTAINER_DIRECTORY_CACHE_TTL_SEC,
        compute,
        force=force,
    )


# Cap on co-maintainer links per profile. Broad sections (THE REST, big
# driver trees) share a subsystem with dozens of addresses.
CO_MAINTAINER_LIMIT = 24


def co_maintainers(session: Session, address: str) -> list[tuple[str, str, int]]:
    """Other current `M:` addresses sharing a section with `address`, as
    `(address_lowercased, name, shared_sections)`, most shared first.

    Only addressable addresses are returned, so every row can be a link
    built by `maintainer_path`. Cached with the profile's rules version.
    """

    def compute() -> list[tuple[str, str, int]]:
        own = aliased(SubsystemMaintainer)
        other = aliased(SubsystemMaintainer)
        other_addr = func.lower(other.address)
        rows = session.execute(
            select(
                other_addr.label("address"),
                func.coalesce(func.min(func.nullif(other.name, "")), "").label("name"),
                func.count(func.distinct(other.subsystem_id)).label("shared"),
            )
            .select_from(own)
            .join(other, other.subsystem_id == own.subsystem_id)
            .where(
                func.lower(own.address) == address,
                own.role == "M",
                other.role == "M",
                other.address != "",
                other_addr != address,
            )
            .group_by(other_addr)
            .order_by(func.count(func.distinct(other.subsystem_id)).desc(), other_addr)
        ).all()
        return [
            (row.address, row.name, row.shared)
            for row in rows
            if is_addressable_maintainer_address(row.address)
        ][:CO_MAINTAINER_LIMIT]

    return cache.get_or_compute(
        session,
        f"maintainer:co_maintainers:{address}:{rules_version(session)}",
        MAINTAINER_DIRECTORY_CACHE_TTL_SEC,
        compute,
    )


def resolve_maintainer_profile(
    session: Session, address: str
) -> MaintainerProfile | None:
    """Resolve a supported live M: profile, then a retired mailmap alias."""
    if not is_addressable_maintainer_address(address):
        return None
    address = address.lower()
    profile = maintainer_profile(session, address)
    if profile is not None:
        return profile
    mapped = canonical_address(session, address)
    if mapped is not None and is_addressable_maintainer_address(mapped):
        return maintainer_profile(session, mapped)
    return None


def maintainer_review_counts_query(session: Session, address: str) -> dict[str, int]:
    """Uncached indexed trailer-event totals per inbox for a normalized address,
    counting the retired addresses `.mailmap` maps to it (#1087).

    Matches the reviewer listing's role and membership semantics: two roles
    on one article count twice, and a cross-post contributes to each inbox.
    Keeping the role constraint lets SQLite seek the role/address index.
    """
    rows = session.execute(
        select(Inbox.name, func.count(ArticleTrailer.id))
        .select_from(ArticleTrailer)
        .join(ArticleList, ArticleList.article_id == ArticleTrailer.article_id)
        .join(Inbox, Inbox.id == ArticleList.inbox_id)
        .where(
            ArticleTrailer.role.in_(INDEXED_TRAILER_ROLES),
            ArticleTrailer.address_normalized.in_(identity_addresses(session, address)),
        )
        .group_by(Inbox.id, Inbox.name)
        .order_by(Inbox.name)
    ).all()
    return dict(rows)


def _review_counts_key(session: Session, address: str) -> str:
    # v2: the mailmap rules version is an input of the counts.
    return f"maintainer:review_counts_v2:{rules_version(session)}:{address.lower()}"


def cached_maintainer_review_counts(
    session: Session, address: str
) -> dict[str, int] | None:
    """Read counts without aggregation; an empty snapshot is distinct from a miss.

    Separate primitive data preserves the registered MaintainerProfile shape
    across rolling versions. The route checks current M-only existence first.
    """
    return cache.get(_review_counts_key(session, address))


def warm_maintainer_review_counts(session: Session, *, force: bool = False) -> None:
    """Slow global target, sharing the directory's TTL and refresh-window policy.

    New owners enter through the refreshed directory; removed owners are
    rejected by the profile's uncached existence check even while keys survive.
    """
    for address, _name in all_maintainers(session, force=force):
        if is_addressable_maintainer_address(address):
            cache.get_or_compute(
                session,
                _review_counts_key(session, address),
                MAINTAINER_DIRECTORY_CACHE_TTL_SEC,
                lambda address=address: maintainer_review_counts_query(
                    session, address
                ),
                force=force,
            )
