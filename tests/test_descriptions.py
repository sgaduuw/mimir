"""Thread meta descriptions (mimir/seo/descriptions.py).

Bing Webmaster Tools flagged thread pages for descriptions that are too
short: the old `All N messages in <inbox>: <subject>` form measured 53 to
99 characters on the 50 URLs it sampled (2026-11-30)."""

import time
from datetime import UTC, datetime

from mimir.seo.descriptions import (
    DESCRIPTION_MAX,
    body_excerpt,
    thread_description,
)


def _redact(email):
    return "<redacted>"


PATCH_BODY = (
    "Hi all,\n"
    "\n"
    "On Mon, Joe User <joe@example.com> wrote:\n"
    "> quoted text that must not appear\n"
    "\n"
    "This series adds cpufreq scaling for the SoC. The first patch wires\n"
    "up the clock tree, see <some-msgid@example.com>, and the second\n"
    "enables the OPP table on the reference board.\n"
    "\n"
    "Signed-off-by: Joe User <joe@example.com>\n"
    "---\n"
    " drivers/cpufreq/foo.c | 2 +-\n"
    "\n"
    "diff --git a/drivers/cpufreq/foo.c b/drivers/cpufreq/foo.c\n"
    "--- a/drivers/cpufreq/foo.c\n"
    "+++ b/drivers/cpufreq/foo.c\n"
    "@@ -1 +1 @@\n"
    "-old\n"
    "+new\n"
    "-- \n"
    "Joe\n"
)


def test_excerpt_keeps_prose_only():
    out = body_excerpt(PATCH_BODY, _redact)
    assert out.startswith("This series adds cpufreq scaling for the SoC.")
    for gone in (
        "Hi all",
        "wrote:",
        "quoted text",
        "Signed-off-by",
        "joe@example.com",
        "diff --git",
        "foo.c",
        "Joe\n",
    ):
        assert gone not in out, gone


def test_excerpt_hides_what_the_page_hides():
    """An angle-bracketed token in prose goes through `plain_line`, which
    collapses it to `[ref]` exactly as the rendered body does."""
    out = body_excerpt(PATCH_BODY, _redact)
    assert "some-msgid@example.com" not in out
    assert "[ref]" in out  # precondition: the line was kept, then redacted


def test_excerpt_of_an_empty_or_all_quoted_body_is_empty():
    assert body_excerpt(None, _redact) == ""
    assert body_excerpt("> only\n> quotes\n", _redact) == ""


def _kwargs(**over):
    base = dict(
        subject="[PATCH 0/2] Add cpufreq scaling support",
        inbox_name="lkml",
        total=11,
        participants=4,
        first=datetime(2026, 5, 12, tzinfo=UTC),
        last=datetime(2026, 5, 20, tzinfo=UTC),
        page=1,
        total_pages=1,
        page_size=50,
        excerpt=body_excerpt(PATCH_BODY, _redact),
    )
    base.update(over)
    return base


def test_short_subject_thread_clears_the_bing_floor():
    out = thread_description(**_kwargs(subject="Virtual Keyboard on Wayland"))
    assert 120 <= len(out) <= DESCRIPTION_MAX, (len(out), out)
    assert out.startswith("Virtual Keyboard on Wayland")
    assert "11 messages from 4 participants on lkml" in out
    assert "2026-05-12 to 2026-05-20" in out
    assert "This series adds" in out


def test_truncation_is_at_a_word_boundary_with_an_ellipsis():
    out = thread_description(**_kwargs())
    assert len(out) <= DESCRIPTION_MAX
    assert out.endswith("...")
    last_word = out[:-3].rsplit(" ", 1)[1]
    assert last_word in PATCH_BODY, last_word


def test_long_subject_still_fits():
    out = thread_description(**_kwargs(subject="x " * 200))
    assert len(out) <= DESCRIPTION_MAX


def test_single_message_same_day():
    out = thread_description(
        **_kwargs(total=1, participants=1, last=datetime(2026, 5, 12, tzinfo=UTC))
    )
    assert "1 message on lkml, 2026-05-12:" in out
    assert "participant" not in out


def test_later_pages_name_their_slice_and_carry_no_excerpt():
    """Pages 2+ do not contain the root's body, so the excerpt would
    describe text the page does not have."""
    out = thread_description(
        **_kwargs(total=230, page=2, total_pages=5, excerpt="ignored body text")
    )
    assert "Messages 51 to 100 of 230" in out
    assert "ignored body text" not in out
    assert "4 participants" in out


def test_no_excerpt_ends_cleanly():
    out = thread_description(**_kwargs(excerpt=""))
    assert out.endswith("2026-05-20.")


def test_excerpt_is_linear_on_hostile_input():
    hostile = "> q\n" * 300_000 + ("word " * 300_000) + "\n"
    start = time.monotonic()
    out = body_excerpt(hostile, _redact)
    assert time.monotonic() - start < 5
    assert out.startswith("word word")
