"""SEO output, split across submodules:

- `sitemaps`: `/sitemap.xml`, `/meta-sitemap.xml`, `/<inbox>/sitemap.xml`,
  `/sitemap-maintainers.xml` and the archive pages (XML rendering +
  per-inbox-latest helper).
- `json_ld`: schema.org payload builders, one per page shape (index,
  inbox, message, search, author, subsystem).
- `atom`: Atom 1.0 feed renderer used by inbox, author and maintainer feeds.
- `feed_data`: bounded listings and cached canonical destinations shared by
  feeds and their warm targets.

A few JSON-LD / Atom helpers reach back into `mimir.web` for the
shared display filters (`_msg_url`, `_usable_display_name`,
`_redact_trailer_address`). Those imports are done inside the
function bodies to avoid an import-time cycle (web imports
sitemap/JSON-LD builders from this package at module load).

Cache keys are stable: bumping `cache.NAMESPACE_VERSION` invalidates
everything if a payload shape changes, so per-route expiry is purely
about freshness, not correctness.
"""

from mimir.seo.atom import atom_response
from mimir.seo.json_ld import (
    DEFAULT_SITE_DESCRIPTION,
    JSON_LD_TEXT_MAX,
    _json_ld_author,
    _json_ld_inbox,
    _json_ld_inboxes,
    _json_ld_index,
    _json_ld_message,
    _json_ld_search,
    _json_ld_subsystem,
    _json_ld_thread,
)
from mimir.seo.sitemaps import (
    SITEMAP_TTL_SEC,
    archive_sitemap_xml,
    inbox_sitemap_xml,
    maintainers_sitemap_xml,
    meta_sitemap_xml,
    sitemap_index_xml,
    warm_latest_archive_sitemaps,
)

__all__ = [
    "DEFAULT_SITE_DESCRIPTION",
    "JSON_LD_TEXT_MAX",
    "SITEMAP_TTL_SEC",
    "_json_ld_author",
    "_json_ld_inbox",
    "_json_ld_inboxes",
    "_json_ld_index",
    "_json_ld_message",
    "_json_ld_search",
    "_json_ld_subsystem",
    "_json_ld_thread",
    "archive_sitemap_xml",
    "atom_response",
    "inbox_sitemap_xml",
    "maintainers_sitemap_xml",
    "meta_sitemap_xml",
    "sitemap_index_xml",
    "warm_latest_archive_sitemaps",
]
