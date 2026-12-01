"""Meta descriptions for thread pages and the month and year archives.

The old thread description was `All N messages in <inbox>: <subject>`,
which Bing Webmaster Tools flagged as too short across the thread pages
it crawled: the 50 URLs in its 2026-11-30 report measured 53 to 99
characters. Bing does not publish its floor; the common guidance is
roughly 120 to 160, so the target here is to fill toward
`DESCRIPTION_MAX` from data the thread route already has in hand: the
counts and dates it renders, and on page 1 an excerpt of the root body
it has already parsed. No extra read is spent on this.
"""

from mimir.rendering import parse_blocks
from mimir.rendering.linkify import (
    _TRAILER_LINE_RE,
    _hide_bare_addresses,
    plain_line,
)

# Upper bound, not a target length. Past ~160 both engines cut the
# snippet themselves, mid-word.
DESCRIPTION_MAX = 160
# Below this the excerpt would be a word or two of noise after a colon.
_MIN_EXCERPT = 20
# A greeting ("Hi all,", "Hello Greg,") is a short line ending in a
# comma before any prose. Only checked before the first kept line, so
# a hard-wrapped prose line that happens to end in a comma survives.
_GREETING_MAX = 30


def plural(n: int, singular: str, plural_form: str | None = None) -> str:
    """`n` with thousands separators and the noun agreeing with it. The one
    helper every meta description counts with, so they all print alike."""
    return f"{n:,} {singular if n == 1 else plural_form or singular + 's'}"


def _clip(text: str, limit: int) -> str:
    """`text` cut at the last space inside `limit`, with an ellipsis
    when it was cut. A string with no space is hard-cut."""
    if len(text) <= limit:
        return text
    head = text[: max(limit - 3, 0)]
    cut = head.rfind(" ")
    if cut > 0:
        head = head[:cut]
    return head.rstrip(" ,;:") + "..."


def body_excerpt(body: str | None, redactor) -> str:
    """The opening prose of `body` as one line, hiding what the page
    hides.

    Only `text` blocks from `parse_blocks` are read, the segmentation
    the rendered body uses, so quotes, diffs and code never appear.
    Each kept line goes through `plain_line`, the same per-line filter
    as `render_body_text`, so an address the page hides stays hidden.
    Trailer lines (the shared `_TRAILER_LINE_RE`) and reply attributions
    are dropped outright: they are metadata, not a description. The walk
    stops at a signature or the `---` scissors line, and once enough
    text is collected, so a huge body costs one segmentation pass.
    """
    if not body:
        return ""
    words: list[str] = []
    size = 0
    for block in parse_blocks(body):
        if block.kind != "text":
            continue
        for line in block.lines:
            stripped = line.strip()
            if stripped in ("--", "---"):
                return " ".join(words)
            if not stripped or stripped.endswith("wrote:"):
                continue
            if _TRAILER_LINE_RE.match(stripped):
                continue
            if not words and len(stripped) <= _GREETING_MAX and stripped[-1] == ",":
                continue
            kept = plain_line(stripped, redactor).split()
            words.extend(kept)
            size += sum(len(w) + 1 for w in kept)
            if size > DESCRIPTION_MAX:
                return " ".join(words)
    return " ".join(words)


def _span(first, last) -> str:
    if first is None:
        return ""
    start = first.strftime("%Y-%m-%d")
    end = last.strftime("%Y-%m-%d") if last is not None else start
    return f", {start}" if end == start else f", {start} to {end}"


def thread_description(
    *,
    subject: str,
    inbox_name: str,
    total: int,
    participants: int,
    first,
    last,
    page: int,
    total_pages: int,
    page_size: int,
    excerpt: str,
) -> str:
    """`<subject>. <counts> on <inbox>, <dates>: <excerpt>`, at most
    `DESCRIPTION_MAX` characters.

    The inbox name stays in because each inbox's copy of a cross-posted
    thread is self-canonical, and the excerpt alone would hand every
    copy the same description. Pages 2+ name their slice and get no
    excerpt: they do not contain the root's body.
    """
    subject = _clip(subject or "(no subject)", 110)
    sep = " " if subject[-1] in ".?!" else ". "
    people = "" if total == 1 else f" from {plural(participants, 'participant')}"
    if total_pages > 1:
        lo = (page - 1) * page_size + 1
        hi = min(page * page_size, total)
        counts = f"Messages {lo:,} to {hi:,} of {total:,}"
    else:
        counts = plural(total, "message")
    head = f"{subject}{sep}{counts}{people} on {inbox_name}{_span(first, last)}"
    return with_excerpt(head, excerpt if page == 1 else "")


def with_excerpt(head: str, excerpt: str) -> str:
    """`head: excerpt` clipped to `DESCRIPTION_MAX`, or `head.` when
    there is no excerpt or no room for a useful one. Shared by the
    thread and message descriptions so both spend the budget alike."""
    room = DESCRIPTION_MAX - len(head) - 2
    if excerpt and room >= _MIN_EXCERPT:
        return f"{head}: {_clip(excerpt, room)}"
    return _clip(head + ".", DESCRIPTION_MAX)


def description_subject(subject: str | None, redactor) -> str:
    """A thread subject for an archive description: header folding
    collapsed, as `clean_subject` shows it, and every address-shaped
    token the page's redactor hides replaced by what it returns. The
    whole subject is redacted before any clipping, so a cut can never
    leave half an address that no longer looks like one.
    `_hide_bare_addresses` scans with bounded runs, so a hostile
    subject costs linear time."""
    return " ".join(_hide_bare_addresses(subject or "", redactor).split())


def archive_description(head: str, subjects: list[str]) -> str:
    """`head. Top threads: a; b; c.` at most `DESCRIPTION_MAX` characters,
    for the month and year archives.

    Subjects come busiest first and are added while they fit whole; the
    first one is clipped rather than dropped when it alone is too long,
    since some subject beats none. The head is the page's own counts,
    so each inbox-period gets a distinct description."""
    out = head
    sep = ". Top threads: "
    for subject in filter(None, subjects):
        candidate = f"{out}{sep}{subject}"
        if len(candidate) + 1 <= DESCRIPTION_MAX:
            out = candidate
        elif out == head:
            room = DESCRIPTION_MAX - len(out) - len(sep) - 1
            if room >= _MIN_EXCERPT:
                out = f"{out}{sep}{_clip(subject, room)}"
            break
        else:
            break
        sep = "; "
    return _clip(out if out.endswith((".", "?", "!")) else out + ".", DESCRIPTION_MAX)


def with_names(head: str, label: str, names) -> str:
    """`head label a, b, c.`, taking names in order while the whole stays
    inside `DESCRIPTION_MAX`, or `head` alone (clipped) when none fits.
    Directory pages lead with their figures and spend the rest of the
    budget on the busiest entries, which is what differs week to week."""
    picked: list[str] = []
    for name in names:
        if len(f"{head} {label} {', '.join([*picked, name])}.") > DESCRIPTION_MAX:
            break
        picked.append(name)
    if not picked:
        return _clip(head, DESCRIPTION_MAX)
    return f"{head} {label} {', '.join(picked)}."
