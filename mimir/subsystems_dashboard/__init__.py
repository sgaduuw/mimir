"""Per-subsystem dashboard helpers + cross-inbox aggregations.

Pulled out of `mimir.subsystems` to keep that module focused on
the article-level path-matching primitives (which inbox lookups
need: `subsystems_for_article`, `recent_patches_touching`,
`path_matches_glob`). This package owns the heavier read-side
fan-out, split across public submodules plus one shared
infrastructure module:

- `reads`: the per-subsystem read fan-outs
  (`daily_volume_in_subsystem`, `active_threads_in_subsystem`).
- `recent`: bounded versioned postings and matching-position previews
  (`recent_postings_in_subsystem`), with a dedicated primitive cache payload.
- `reviewers`: the reviewer surfaces (`articles_reviewed_by`,
  `active_reviewers_in_subsystem`) and their `ReviewerStat` /
  `ReviewEntry` dataclasses.
- `activity`: the cross-inbox "most active subsystems"
  aggregations (`most_active_subsystems_in_inbox`,
  `most_active_subsystems_global`, `subsystem_activity_in_inbox`,
  and the `_full` cached
  payload helpers they slice).
- `triage`: per-subsystem queue helpers
  (`needs_attention_patches_in_subsystem`,
  `quiet_patches_in_subsystem`) and the `PatchAttention`
  dataclass. Different concern from `reads` because the queries
  pivot on `article_trailers`/`mainline_commits`/same-series
  later versions rather than the plain "what's in this
  subsystem" fan-outs.
- `_path_filter` (underscore-prefixed): the shared
  `_subsystem_path_filter_sql` builder, imported by `reads` and
  `reviewers`. Infrastructure, not a public surface.

`RelatedPatch` and `path_matches_glob` live in `mimir.subsystems`
(small, no-fan-out neighbours of the message-page header helper);
the submodules import them from there. Asymmetric:
`subsystems_dashboard` depends on `subsystems`, not the other way
around.

Cache-key conventions are documented inline per helper. Grouped recent
postings have their own versioned key and no registered shared DTO.
"""

from mimir.subsystems_dashboard.activity import (
    MOST_ACTIVE_SUBSYSTEMS_CACHE_TTL_SEC,
    SubsystemActivity,
    most_active_subsystems_global,
    most_active_subsystems_in_inbox,
    subsystem_activity_in_inbox,
)
from mimir.subsystems_dashboard.reads import (
    active_threads_in_subsystem,
    daily_volume_in_subsystem,
)
from mimir.subsystems_dashboard.recent import recent_postings_in_subsystem
from mimir.subsystems_dashboard.reviewers import (
    REVIEWS_PER_PAGE_LIMIT,
    ReviewEntry,
    ReviewerStat,
    active_reviewers_in_subsystem,
    articles_reviewed_by,
)
from mimir.subsystems_dashboard.triage import (
    NEEDS_ATTENTION_LIMIT,
    PatchAttention,
    needs_attention_patches_in_subsystem,
    quiet_patches_in_subsystem,
)

__all__ = [
    "MOST_ACTIVE_SUBSYSTEMS_CACHE_TTL_SEC",
    "REVIEWS_PER_PAGE_LIMIT",
    "PatchAttention",
    "ReviewEntry",
    "ReviewerStat",
    "SubsystemActivity",
    "active_reviewers_in_subsystem",
    "active_threads_in_subsystem",
    "articles_reviewed_by",
    "daily_volume_in_subsystem",
    "most_active_subsystems_global",
    "most_active_subsystems_in_inbox",
    "NEEDS_ATTENTION_LIMIT",
    "needs_attention_patches_in_subsystem",
    "quiet_patches_in_subsystem",
    "recent_postings_in_subsystem",
    "subsystem_activity_in_inbox",
]
