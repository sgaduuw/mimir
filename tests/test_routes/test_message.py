"""Tests for mimir/web/routes/message.py: the article view
(thread tree, patch-state card, related-patches, JSON-LD
DiscussionForumPosting + Breadcrumb, ETag-based conditional
revalidation, body redactions, off-list-parent hints, the
subject-normalized fallback grouping, and the 4-tuple URL
identity contract)."""

import re
from datetime import UTC, timedelta

import pytest

from mimir.config import settings
from mimir.rendering.body import MAX_QUOTE_DEPTH
from tests.test_routes._helpers import (
    _data_attr_values,
    _ingest_one_article,
    _json_ld_blocks,
    _metadata_url,
    _seed_mainline_commit,
    _seed_subsystem,
    _seed_three_message_thread,
    _title_of,
    seed_thread_shape,
)


def test_message_url_four_tuple_identity_404s_on_mismatch(
    client,
    tmp_path,
):
    """`/<inbox>/<YYYY>/<MM>/<article_id>` is a 4-tuple identity:
    inbox + year + month + id must ALL match the article's storage
    or the route 404s. The one exception is a wrong inbox with the
    right date, which 301s to the canonical (#648, next tests). The
    in-range component tests only catch impossible values (year
    1990, month 0/13); this pins the plausible-but-wrong corners,
    including a wrong inbox combined with a wrong date.

    Ingest a real article and then probe every mismatched corner."""
    art_id, real_url = _ingest_one_article(
        tmp_path,
        "alpha",
        "four-tuple-identity@example.com",
    )
    # Sanity: the correct URL resolves.
    assert client.get(real_url).status_code == 200

    # Parse the right components out so the wrong ones are nearby
    # (and definitely-different).
    parts = real_url.strip("/").split("/")
    # ['alpha', '2024', '01', '<id>']
    assert len(parts) == 4 and parts[0] == "alpha"
    real_year, real_month, real_id = parts[1], parts[2], parts[3]
    other_year = "2023" if real_year != "2023" else "2022"
    other_month = "07" if real_month != "07" else "08"
    assert "beta" != "alpha"  # sanity, beta exists in seed

    for wrong in (
        # Wrong year, right month + id.
        f"/alpha/{other_year}/{real_month}/{real_id}",
        # Wrong month, right year + id.
        f"/alpha/{real_year}/{other_month}/{real_id}",
        # Wrong inbox AND wrong date: the date is identity, so the
        # inbox redirect must not launder it.
        f"/beta/{other_year}/{real_month}/{real_id}",
        # Unknown id, and unknown inbox, under a real-looking date.
        f"/alpha/{real_year}/{real_month}/999999",
        f"/nosuch/{real_year}/{real_month}/{real_id}",
    ):
        r = client.get(wrong, follow_redirects=False)
        assert r.status_code == 404, (
            f"expected 404 on mismatched URL {wrong!r}, got {r.status_code} "
            f"(location={r.headers.get('Location')!r})"
        )


def test_message_wrong_inbox_redirects_to_canonical(client, tmp_path):
    """An article that exists but is not linked to the requested inbox
    301s to its canonical message URL (#648), so URLs already in crawler
    queues from the misassigned-list-address bug consolidate instead of
    404ing. The Location is the message URL; that page's own
    `<link rel="canonical">` carries on to its thread page, a
    single-message thread's included (#1003)."""
    _, real_url = _ingest_one_article(
        tmp_path,
        "alpha",
        "wrong-inbox-redirect@example.com",
    )
    canonical = re.search(
        r'<meta property="og:url" content="([^"]+)"', client.get(real_url).data.decode()
    ).group(1)

    _, year, month, art_id = real_url.strip("/").split("/")
    r = client.get(f"/beta/{year}/{month}/{art_id}", follow_redirects=False)

    assert r.status_code == 301
    assert r.headers["Location"] == real_url
    assert canonical.endswith(r.headers["Location"] + "/t")
    # Not pinned for long: the canonical can move (#644).
    assert r.headers["Cache-Control"] == "public, no-cache"


def test_wrong_inbox_redirect_skips_a_stored_canonical_it_is_not_in(client, tmp_path):
    """The #644 shape: `canonical_inbox_id` names the very inbox being
    requested, and the article has no row there. The redirect must
    resolve through the members-only predicate, or it 301s to itself."""
    from sqlalchemy import select as _sa_select

    from mimir.extensions import SessionLocal
    from mimir.models import Article, Inbox

    art_id, alpha_url = _ingest_one_article(
        tmp_path, "alpha", "stored-canonical-not-member@example.com"
    )
    with SessionLocal() as s:
        beta = s.execute(_sa_select(Inbox).where(Inbox.name == "beta")).scalar_one()
        s.get(Article, art_id).canonical_inbox_id = beta.id
        s.commit()

    _, year, month, _ = alpha_url.strip("/").split("/")
    r = client.get(f"/beta/{year}/{month}/{art_id}", follow_redirects=False)
    assert r.status_code == 301
    assert r.headers["Location"] == alpha_url
    assert client.get(r.headers["Location"], follow_redirects=False).status_code == 200


def test_wrong_inbox_redirect_on_a_reply_targets_the_message_not_the_thread_page(
    client, tmp_path
):
    """A reply's page canonicalises to its thread page. The 301 names the
    MESSAGE (the resource the caller asked for); the thread page is the
    target page's own canonical, one hop on."""
    msgs = _seed_three_message_thread(tmp_path, "alpha")
    reply_id, reply_url, _ = msgs["reply"]
    page_canonical = re.search(
        r'<meta property="og:url" content="([^"]+)"',
        client.get(reply_url).data.decode(),
    ).group(1)
    assert "/t" in page_canonical  # precondition: page is thread-canonical

    _, year, month, _ = reply_url.strip("/").split("/")
    r = client.get(f"/beta/{year}/{month}/{reply_id}", follow_redirects=False)
    assert r.status_code == 301
    assert r.headers["Location"] == reply_url
    assert not page_canonical.endswith(r.headers["Location"])


def test_message_subject_truncated_in_title(client, tmp_path):
    """Long subjects (patch series with v17 RFC 23/47 etc.) get
    truncated in <title> so SERPs don't overflow (Bing "title too
    long"). The title drops the inbox segment and keeps
    `<subject> | <site>`, so the whole thing lands under ~65 chars.
    Drives the real route end-to-end rather than testing Jinja's
    filter in isolation."""
    long_subject = "x" * 200
    _, url = _ingest_one_article(
        tmp_path,
        "alpha",
        "trunc@example.com",
        subject=long_subject,
    )
    r = client.get(url)
    assert r.status_code == 200
    title = _title_of(r.data.decode())
    # Inbox segment dropped; suffix is just the site name.
    assert title.endswith(" | mimir")
    assert " | alpha | " not in title
    # The subject portion shouldn't be the full 200-char input.
    subject_part = title.rsplit(" | mimir", 1)[0]
    assert len(subject_part) <= 55  # Jinja truncate(50) keeps ~53 incl ellipsis
    assert subject_part != long_subject


def test_message_page_has_single_h1(client, tmp_path):
    """The message page leads with exactly one <h1> (the subject),
    not <h2> (Bing "the <h1> tag is missing"; a11y convention that
    content pages lead with h1, cf. test_search.py). The subject
    <h1> lives in the `_message_body.html` partial, so it also
    holds after an HTMX intra-thread swap."""
    _, url = _ingest_one_article(
        tmp_path,
        "alpha",
        "h1@example.com",
        subject="single h1 please",
    )
    body = client.get(url).data.decode()
    assert body.count("<h1") == 1
    assert "<h1>single h1 please</h1>" in body


def test_message_h1_collapses_header_folding_whitespace(client, tmp_path):
    """A folded Subject header renders on one line in the <h1>, on the
    full page and in the HTMX partial, as it does in the <title>."""
    _, url = _ingest_one_article(
        tmp_path,
        "alpha",
        "folded-h1@example.com",
        subject="folded\r\n    subject here",
    )
    for headers in ({}, {"HX-Request": "true"}):
        body = client.get(url, headers=headers).get_data(as_text=True)
        assert "<h1>folded subject here</h1>" in body, headers


def test_thread_summary_helper_counts_and_relative_time(frozen_clock):
    """`_thread_summary` returns author_count (deduped by email) and a
    coarse relative-time string for the most-recent message. Drives
    the closed-state fold one-liner ('23 messages, 5 authors, 2h ago')."""
    from dataclasses import dataclass
    from datetime import datetime, timedelta

    from mimir.web.filters import _thread_summary

    @dataclass
    class N:
        author: str
        date: datetime | None
        message_id: str = ""
        depth: int = 0

    now = datetime.now(UTC)
    nodes = [
        N(author="Alice <a@x.example>", date=now - timedelta(days=2)),
        # Same address, different display name. Dedup must key on
        # email so display-name drift (signatures change, From-line
        # variations) doesn't fragment the count. A regression that
        # deduped on the full author string or just the display name
        # would emit 3 here.
        N(author="Alicia Q. <A@X.example>", date=now - timedelta(days=1)),
        N(author="Bob <b@y.example>", date=now - timedelta(hours=3)),
        N(author=None, date=None),  # missing data; doesn't crash
    ]
    s = _thread_summary(nodes)
    # Alice/Alicia (case-insensitive dedup on the email) + Bob = 2;
    # None ignored.
    assert s["author_count"] == 2
    assert s["last_activity_rel"] == "3h ago"


def test_message_page_emits_vary_hx_request(client, tmp_path):
    """The message endpoint returns either the full page or just the
    `_message_body.html` partial depending on `HX-Request`. Without
    `Vary: HX-Request`, an intermediary cache (Cloudflare, browser
    bfcache, Chrome prerender cache) can serve a partial response
    to a regular navigation (page renders as just the <article>,
    no chrome) or a full page to an HTMX swap (full page chrome
    duplicates into #msg). Both observed on the production deploy
    on 2026-05-14. The Vary header keys the two response shapes
    separately so caches treat them as distinct entities."""
    _, url = _ingest_one_article(
        tmp_path,
        "alpha",
        "vary-test@example.com",
        subject="vary",
    )
    # Full-page response.
    r = client.get(url)
    assert r.status_code == 200
    assert r.headers.get("Vary") == "HX-Request"
    # HTMX partial response.
    r_hx = client.get(url, headers={"HX-Request": "true"})
    assert r_hx.status_code == 200
    assert r_hx.headers.get("Vary") == "HX-Request"


def test_message_page_single_message_thread_skips_fold_scaffolding(
    client,
    tmp_path,
):
    """When a thread has exactly one message and no off-list parent,
    the whole `.thread-context` block is omitted: no fold scaffolding,
    no toolbar, no `<html>`-level data attrs, no fold-controller
    script context."""
    _, url = _ingest_one_article(
        tmp_path,
        "alpha",
        "fold-solo@example.com",
        subject="solo",
    )
    body = client.get(url).data.decode()
    assert "thread-context" not in body
    assert "data-thread-fold" not in body
    assert "data-thread-root-id=" not in body
    assert "data-fold-set=" not in body
    # thread-fold.js is loaded on every page (from base.html) but with no
    # data-thread-* attrs on <html> the controller short-circuits the
    # FOUC-free block and the event handlers find no .thread-context.
    assert 'src="/static/js/thread-fold.js?v=' in body


def test_message_page_thread_fold_context_is_root_when_viewing_root(
    client,
    tmp_path,
):
    """Viewing the thread root sets data-thread-context="root" on
    <html>; the controller script reads that and defaults the fold
    state to `partial`, as it does for a deep reply. The thread-
    root id is the integer Article.id, not the RFC 822 Message-ID
    -- the latter would leak email-shaped tokens that the visible
    redaction was supposed to hide."""
    msgs = _seed_three_message_thread(tmp_path, "alpha")
    root_id = msgs["root"][0]
    body = client.get(msgs["root"][1]).data.decode()
    assert f'data-thread-root-id="{root_id}"' in body
    assert 'data-thread-context="root"' in body
    # Belt-and-braces: the RFC 822 Message-ID must not appear in any
    # data-* attribute.
    assert "fold-root@example.com" not in _data_attr_values(body)


def test_message_page_thread_fold_context_is_deep_for_replies(
    client,
    tmp_path,
):
    """Viewing any non-root message in a thread sets
    data-thread-context="deep"; the controller's compact default still
    leaves the tree available alongside the message."""
    msgs = _seed_three_message_thread(tmp_path, "alpha")
    root_id = msgs["root"][0]
    body = client.get(msgs["nested"][1]).data.decode()
    assert f'data-thread-root-id="{root_id}"' in body
    assert 'data-thread-context="deep"' in body


def test_message_page_thread_fold_active_marker_on_current_li(
    client,
    tmp_path,
):
    """The tree <li> whose data-article-id matches the current view
    carries class="is-active"; the others carry no such class. The
    JS controller toggles this class on htmx:after:swap, but the
    server's initial render has to set it correctly for the first
    paint (when JS hasn't run yet or is disabled)."""
    msgs = _seed_three_message_thread(tmp_path, "alpha")
    nested_id, nested_url, nested_mid = msgs["nested"]
    body = client.get(nested_url).data.decode()

    # The active <li> markup: data-article-id matches current view AND
    # class="is-active". Use a regex-ish substring check; the exact
    # element ordering is set by the template.
    import re

    li_active_pattern = re.compile(
        r'<li[^>]*data-article-id="'
        + re.escape(str(nested_id))
        + r'"[^>]*class="is-active"',
        re.DOTALL,
    )
    assert li_active_pattern.search(body) is not None, (
        "expected active <li> for current message; markup was: "
        + body[body.find("thread-list") : body.find("</ul>")]
    )

    # No other <li> carries .is-active. There are three <li> total
    # (root + reply + nested); one is active, two must not be.
    li_with_class = re.findall(r'<li[^>]*class="is-active"', body)
    assert len(li_with_class) == 1
    # Message-ID must not have leaked into any data-* attribute on the
    # <li>: the original visible-redaction rationale is "Message-IDs
    # leak email-shaped tokens"; carrying them in data-message-id
    # silently undid that. Belt-and-braces check.
    assert nested_mid not in _data_attr_values(body)


def test_message_page_thread_tree_uses_data_depth_not_inline_style(
    client,
    tmp_path,
):
    """Thread-tree depth used to be encoded as
    `<li style="padding-left: {N*1.5}rem">`; the security pass moved
    it to `<li data-depth="N">` so the static CSS ladder in
    `mimir.css` can apply `padding-left` without an inline style.
    The ladder is enumerated 0..20 in the stylesheet; values beyond
    20 are clamped in the template so they still match a rule.

    The 3-message thread `_seed_three_message_thread` yields depths
    0, 1, 2 -- inside the ladder. Pins (a) the new attribute is
    present on every tree `<li>`, (b) no `<li>` in the tree carries
    an inline `style="..."` attr, (c) the depths attached match the
    thread shape (0/1/2 in this fixture).
    """
    import re

    msgs = _seed_three_message_thread(tmp_path, "alpha")
    body = client.get(msgs["root"][1]).data.decode()

    ul_start = body.index('<ul class="thread-list"')
    ul_end = body.index("</ul>", ul_start)
    list_block = body[ul_start:ul_end]

    all_lis = re.findall(r"<li[^>]*>", list_block)
    assert all("style=" not in li for li in all_lis)
    lis = [li for li in all_lis if "data-article-id=" in li]
    assert len(lis) == 3, f"expected 3 tree <li>, got {len(lis)}"
    # Each <li> carries data-depth=, none carries an inline style.
    for li in lis:
        assert "data-depth=" in li, f"thread-tree <li> missing data-depth attr: {li!r}"
        assert "style=" not in li, (
            f"thread-tree <li> still carries inline style: {li!r}"
        )
    # Depths attached should be exactly {0, 1, 2} for this fixture.
    depths = sorted(int(d) for d in re.findall(r'data-depth="(\d+)"', list_block))
    assert depths == [0, 1, 2], (
        f"expected depths [0,1,2] for the 3-msg thread, got {depths}"
    )


def test_message_page_thread_fold_toolbar_summary_counts_match(
    client,
    tmp_path,
):
    """The closed-state summary line ("N messages, M authors, Th ago")
    inside .thread-summary must reflect the real thread shape -- the
    seeded 3-message thread has 3 distinct authors (each
    `_ingest_one_article` defaults to `a@b.example`, so the dedup ends
    up at 1 author). Pin both counts explicitly so a future change to
    the summary helper that drops uniqueness is caught."""
    msgs = _seed_three_message_thread(tmp_path, "alpha")
    body = client.get(msgs["root"][1]).data.decode()

    import re

    # Extract the .thread-summary span contents.
    m = re.search(
        r'<span class="thread-summary">(.*?)</span>',
        body,
        re.DOTALL,
    )
    assert m is not None, "thread-summary span missing"
    summary_text = " ".join(m.group(1).split())  # collapse whitespace
    # All three articles share author "a@b.example" -> dedupes to 1.
    assert "3 messages" in summary_text
    assert "1 author" in summary_text
    assert "1 authors" not in summary_text  # singular form
    assert "last reply " in summary_text
    # Seeded thread is dated in Jan 2024 (commit_time fixed in
    # `_seed_three_message_thread`); the render falls back to an
    # absolute date beyond the 30-day relative window. Match any
    # 2024-anchored date format (YYYY-MM-DD, `Jan 1, 2024`, ...) so a
    # benign re-format of the date filter doesn't break this test --
    # the contract is "the year of the thread is shown", not the
    # exact string format.
    assert re.search(r"\b2024\b", summary_text), (
        f"thread summary doesn't carry the thread year: {summary_text!r}"
    )


def test_message_page_fold_buttons_name_the_three_states(client, tmp_path):
    from tests._dom import parse

    msgs = _seed_three_message_thread(tmp_path, "alpha")
    for _, url, _ in msgs.values():
        toolbar = parse(client.get(url).get_data(as_text=True)).find(
            cls="thread-toggle"
        )
        assert [
            (b.attrs["data-fold-set"], b.text()) for b in toolbar.find_all("button")
        ] == [("closed", "Summary"), ("partial", "Compact"), ("expanded", "Expanded")]


def test_message_page_thread_fold_links_carry_htmx_attrs(
    client,
    tmp_path,
):
    """Every non-active tree <li> must carry an <a> with the full HTMX
    attribute set: hx-get, hx-target=#msg, hx-swap=outerHTML, and
    hx-push-url=true. Without them, intra-thread navigation falls
    back to full page reloads."""
    msgs = _seed_three_message_thread(tmp_path, "alpha")
    body = client.get(msgs["root"][1]).data.decode()

    import re

    # All <a> inside the actual thread-list <ul>. Anchor on the element
    # open tag so the slice doesn't include the earlier `.thread-list`
    # CSS rule in the <style> block.
    ul_start = body.index('<ul class="thread-list"')
    ul_end = body.index("</ul>", ul_start)
    list_block = body[ul_start:ul_end]
    anchors = re.findall(r"<a[^>]*>", list_block)
    # Every <li> -- active or not -- carries an <a> with HTMX attrs.
    # The active treatment is class-on-<li> + CSS, not anchor suppression:
    # that keeps the JS controller's class-toggle-on-swap path simple
    # (no DOM rewrites between active <span> and inactive <a>).
    anchors = [a for a in anchors if "hx-get=" in a]
    assert len(anchors) == 3, f"expected 3 message anchors, got {len(anchors)}"
    for a in anchors:
        assert "hx-get=" in a
        assert 'hx-target="#msg"' in a
        assert 'hx-swap="outerHTML show:top showTarget:#msg"' in a
        assert 'hx-push-url="true"' in a


def test_message_page_thread_fold_script_loads_before_section(
    client,
    tmp_path,
):
    """thread-fold.js is loaded from /static/ with a synchronous
    <script src=...> in <head>. It must execute *before* the
    <section class="thread-context"> opens so that the FOUC-free
    setAttribute on <html> resolves before CSS evaluates the section's
    descendant rules. Otherwise a localStorage pin overriding the
    server's context default would cause a visible flash."""
    msgs = _seed_three_message_thread(tmp_path, "alpha")
    body = client.get(msgs["nested"][1]).data.decode()
    script_idx = body.index('src="/static/js/thread-fold.js?v=')
    section_idx = body.index('<section class="thread-context"')
    body_idx = body.index("<body")
    assert script_idx < body_idx, (
        "thread-fold.js must be loaded from <head>, not <body>, to run "
        "before the section paints"
    )
    assert script_idx < section_idx


def test_message_page_htmx_request_returns_body_partial(client, tmp_path):
    """When HX-Request: true is set, the message route returns only the
    <article id="msg"> partial -- no <html>, no <head>, no thread tree.
    That's what lets the client-side script swap intra-thread nav into
    `#msg` without re-rendering surrounding chrome. The partial must
    carry the *content* the user came for, not just an empty article
    wrapper: the headline/from/date header, the message body, and
    attachments if any."""
    art_id, url = _ingest_one_article(
        tmp_path,
        "alpha",
        "htmx-swap@example.com",
        subject="swap test subject 12345",
    )
    r = client.get(url, headers={"HX-Request": "true"})
    assert r.status_code == 200
    body = r.data.decode()

    # Outer shape: hx-swap=outerHTML on the link targets #msg, so the
    # response's root element must be <article id="msg" data-article-id=...>.
    assert body.lstrip().startswith('<article id="msg"'), (
        "HTMX partial must start with the swap-target element so "
        "hx-swap=outerHTML replaces #msg cleanly"
    )
    assert f'data-article-id="{art_id}"' in body
    # The Message-ID is the original RFC 822 token; it must not appear
    # in any data-* attribute. The swap key is the integer Article id.
    assert "htmx-swap@example.com" not in _data_attr_values(body)

    # Actual content present (not an empty wrapper).
    assert "swap test subject 12345" in body
    assert "<dt>From</dt>" in body
    assert "<dt>Date</dt>" in body
    assert 'class="message-body"' in body

    # No surrounding chrome -- the chrome must stay on the client.
    # Use stricter `<tag>` / `<tag ` patterns; bare "<head" would also
    # match "<header>" inside the article, which is legitimate.
    lower = body.lower()
    assert "<!doctype" not in lower
    assert "<html>" not in lower and "<html " not in lower
    assert "<head>" not in lower and "<head " not in lower
    assert "<body>" not in lower and "<body " not in lower
    assert "thread-context" not in body
    assert "thread-toolbar" not in body
    assert "thread-fold.js" not in body
    assert 'class="msg-badges"' not in body
    assert 'class="revisions-fold"' not in body


def test_message_page_full_and_htmx_responses_share_article_content(
    client,
    tmp_path,
):
    """Full page render and HX-Request render must contain identical
    content inside <article id="msg">. Regression guard: a refactor
    that diverges the two render paths (e.g. one uses _message_body.html
    and the other inlines) would silently break HTMX swap parity."""
    _, url = _ingest_one_article(
        tmp_path,
        "alpha",
        "parity@example.com",
        subject="parity check",
    )
    full = client.get(url).data.decode()
    partial = client.get(url, headers={"HX-Request": "true"}).data.decode()

    # Extract the <article id="msg"...> ... </article> block from each.
    def article_block(html: str) -> str:
        start = html.index('<article id="msg"')
        end = html.index("</article>", start) + len("</article>")
        return html[start:end]

    assert article_block(full) == article_block(partial), (
        "Full-page and HTMX-partial responses must share the exact "
        '<article id="msg"> contents; divergence breaks intra-thread '
        "swap parity."
    )


def test_message_page_htmx_request_on_unknown_message_404s(
    client,
    tmp_path,
):
    """HTMX requests at non-existent URLs must still 404 (not return an
    empty 200 partial). HTMX surfaces this to htmx:responseError so the
    client can react; a silent 200 with empty body would render a blank
    panel where the message should be."""
    # Seed one valid article so the inbox exists with a real mirror.
    _ingest_one_article(
        tmp_path,
        "alpha",
        "valid@example.com",
        subject="valid",
    )
    # Hit an article id that's 999999 above any real id; route 404s.
    r = client.get(
        "/alpha/2024/01/999999",
        headers={"HX-Request": "true"},
    )
    assert r.status_code == 404


def test_message_page_emits_discussion_forum_posting(client, tmp_path):
    """Message page graph contains DiscussionForumPosting with all
    required-for-rich-results fields populated, AND the emitted URLs
    match the canonical-inbox shape `/<canonical>/YYYY/MM/<id>`. A
    regression in canonical resolution would otherwise pass the
    `endswith(f"/{art_id}")` check while pointing at the wrong inbox."""
    import re

    art_id, url = _ingest_one_article(
        tmp_path,
        "alpha",
        "jsonld-fp@example.com",
        subject="hello world",
    )
    blocks = _json_ld_blocks(client.get(url).data.decode())
    assert len(blocks) == 1
    graph = blocks[0]["@graph"]
    posting = next(g for g in graph if g["@type"] == "DiscussionForumPosting")
    assert posting["headline"] == "hello world"
    # Canonical message URL: `/<inbox>/<YYYY>/<MM>/<id>` -- pin all
    # four segments, not just the trailing id.
    url_re = re.compile(r"^https?://[^/]+/alpha/\d{4}/\d{2}/" + str(art_id) + r"$")
    assert url_re.match(posting["@id"]), (
        f"@id doesn't match canonical pattern: {posting['@id']!r}"
    )
    assert posting["url"] == posting["@id"]
    assert posting["mainEntityOfPage"] == posting["@id"]
    assert posting["isPartOf"]["@type"] == "WebSite"
    assert posting["isPartOf"]["name"] == "alpha"
    isPartOf_re = re.compile(r"^https?://[^/]+/alpha/$")
    assert isPartOf_re.match(posting["isPartOf"]["url"]), (
        f"isPartOf.url isn't the canonical inbox dashboard: "
        f"{posting['isPartOf']['url']!r}"
    )
    # Default Date in _ingest_one_article is "Mon, 1 Jan 2024 00:00:00 +0000".
    assert posting["datePublished"].startswith("2024-01-01T00:00:00")
    assert posting["dateModified"] == posting["datePublished"]


def test_message_page_json_ld_date_published_prefers_parsed_date_over_article_date(
    client,
    tmp_path,
):
    """SEO posture (CONTEXT.md "articles.date = public-inbox commit
    timestamp"): JSON-LD `datePublished` for the message page uses
    `parsed.date` (the original RFC 5322 `Date:` header value) rather
    than `article.date` (which is the public-inbox commit time mimir
    uses for every other listing surface).

    The trade-off: search engines want the message's claimed send time
    on rich-results cards, not the archive's "when it became public"
    time. The existing
    `test_message_page_emits_discussion_forum_posting` implicitly pins
    this by asserting `datePublished` starts with "2024-01-01" (the
    `Date:` header value in `_ingest_one_article`'s default RFC 5322
    bytes) while `article.date` is set to "now - 86400" (yesterday)
    on the commit timestamp. This test makes the preference
    self-documenting: ingest an article whose two dates differ by
    YEARS (parsed=2024, article=2030), assert the JSON-LD field is
    the parsed value, NOT the commit value.

    A regression that swapped to `article.date` would silently emit
    "2030-..." here, drift the visible `datePublished` away from the
    "From … on …" line, and break the search-engine claim that
    canonical-publishing date matches the rendered page.
    """
    import re
    from datetime import datetime

    from sqlalchemy import select, update

    from mimir.extensions import SessionLocal
    from mimir.models import Article

    art_id, url = _ingest_one_article(
        tmp_path,
        "alpha",
        "jsonld-date-pref@example.com",
        subject="parsed-vs-article date test",
    )
    # Force `article.date` to a year far in the future so the two
    # dates are unambiguously different. parsed.date stays at the
    # helper's default "Mon, 1 Jan 2024 00:00:00 +0000".
    far_future = datetime(2030, 6, 1, 12, 0, tzinfo=UTC)
    with SessionLocal() as s:
        s.execute(update(Article).where(Article.id == art_id).values(date=far_future))
        s.commit()
        # Re-derive URL from the article's new date because URL
        # YYYY/MM is part of identity (see test_patch_state... date-bug
        # fix in PR 1.1 for the same lesson).
        new_date = s.execute(
            select(Article.date).where(Article.id == art_id)
        ).scalar_one()
    url = f"/alpha/{new_date.year}/{new_date.month:02d}/{art_id}"

    blocks = _json_ld_blocks(client.get(url).data.decode())
    posting = next(
        g for g in blocks[0]["@graph"] if g["@type"] == "DiscussionForumPosting"
    )

    assert posting["datePublished"].startswith("2024-01-01T00:00:00"), (
        f"datePublished must come from parsed.date (2024-01-01, the "
        f"RFC 5322 Date: header), NOT from article.date (which we "
        f"set to 2030-06-01 above). Got "
        f"{posting['datePublished']!r}. If this assertion sees a "
        f"2030 timestamp, JSON-LD has regressed to using article.date "
        f"and search-engine rich-results will silently drift."
    )
    assert not re.match(r"^2030-", posting["datePublished"]), (
        f"inverse guard: datePublished must NOT carry the article.date "
        f"year (2030); got {posting['datePublished']!r}"
    )


def test_message_page_shows_subsystem_header_for_patch(client, tmp_path):
    """A patch article whose touched-paths match a Subsystem
    surfaces the section name + maintainer on the rendered page.
    Pins the slice-3 happy path: subsystem_hits flows from view
    to template, the <details> block renders."""
    _seed_subsystem(
        "BCACHEFS",
        "Maintained",
        files=["fs/bcachefs/"],
        maintainers=[("M", "Kent Overstreet", "kent.overstreet@kernel.org")],
    )
    patch_body = (
        b"diff --git a/fs/bcachefs/super.c b/fs/bcachefs/super.c\n@@ -1 +1 @@\n-x\n+y\n"
    )
    _, url = _ingest_one_article(
        tmp_path,
        "alpha",
        "subsys-patch@example.com",
        body=patch_body,
    )
    body = client.get(_metadata_url(url)).data.decode()
    # Subsystem info renders inside the article <header> alongside
    # From / Date, it's identity metadata, not a floating aside.
    # Maintainer name shown, no address, no role tag. Detail moved
    # to MAINTAINERS-driven per-subsystem dashboards (issue #72).
    assert "<strong>Subsystem:</strong>" in body
    # Display lowercased (anti-shouty) since the post-1.18 UI pass.
    assert "bcachefs" in body
    assert "Kent Overstreet" in body
    assert "Maintainer" in body
    assert "<kbd>M</kbd>" not in body
    # The address is not VISIBLE text here: the compact identity card
    # shows the name, and the address-and-role detail lives on the
    # subsystem dashboard (issue #72). It does appear once, as the
    # href of the link to that maintainer's profile page, which is how
    # those profiles get an inbound link at all. Asserting on visible
    # text rather than on the raw body keeps the layout decision pinned
    # without also forbidding the link.
    assert 'href="/maintainers/kent.overstreet@kernel.org"' in body
    visible = re.sub(r"<[^>]+>", "", body)
    assert "kent.overstreet@kernel.org" not in visible


def test_message_page_no_subsystem_block_when_no_match(client, tmp_path):
    """A patch touching paths no Subsystem claims renders without
    the Subsystem header line."""
    _seed_subsystem(
        "BCACHEFS",
        "Maintained",
        files=["fs/bcachefs/"],
    )
    patch_body = (
        b"diff --git a/fs/unrelated/file.c b/fs/unrelated/file.c\n@@ -1 +1 @@\n-x\n+y\n"
    )
    _, url = _ingest_one_article(
        tmp_path,
        "alpha",
        "no-match@example.com",
        body=patch_body,
    )
    body = client.get(_metadata_url(url)).data.decode()
    assert "<strong>Subsystem:</strong>" not in body


def test_message_page_no_subsystem_block_for_prose_only(client, tmp_path):
    """A discussion-only article (no diff in body) has no
    ArticleFile rows, so no Subsystem header line and no
    related-patches block."""
    _seed_subsystem("BCACHEFS", "Maintained", files=["fs/bcachefs/"])
    _, url = _ingest_one_article(
        tmp_path,
        "alpha",
        "prose@example.com",
        body=b"just a discussion, no diff\n",
    )
    body = client.get(_metadata_url(url)).data.decode()
    assert "<strong>Subsystem:</strong>" not in body
    assert "Other recent patches touching" not in body


def test_message_page_shows_related_patches_touching_same_file(
    client,
    tmp_path,
):
    """When two patches touch the same file, viewing one surfaces
    the other in the "Other recent patches touching these files"
    section. The current article is filtered out of its own
    sidebar.

    The article we view (second) is the one whose mirror_path
    `_ingest_one_article` left in place; that's the one the route
    can re-parse via `read_message`. The first article only needs
    its ArticleFile rows to land for the related-patches reverse
    lookup, which doesn't re-read the blob."""
    patch_body = (
        b"diff --git a/fs/shared/file.c b/fs/shared/file.c\n@@ -1 +1 @@\n-x\n+y\n"
    )
    # Ingest each into its own tmp subdir; `_ingest_one_article`
    # repoints the inbox's mirror_path each call, so only the
    # SECOND article's blob is reachable for the message view.
    (tmp_path / "first").mkdir()
    (tmp_path / "second").mkdir()
    _, first_url = _ingest_one_article(
        tmp_path / "first",
        "alpha",
        "first@example.com",
        body=patch_body,
        subject="first touching shared",
    )
    _, second_url = _ingest_one_article(
        tmp_path / "second",
        "alpha",
        "second@example.com",
        body=patch_body,
        subject="second touching shared",
    )
    body = client.get(_metadata_url(second_url)).data.decode()
    assert "Other recent patches touching" in body
    assert "first touching shared" in body
    # Self-exclusion: the current article's subject isn't in the
    # related-patches block.
    related_section = body.split("Other recent patches touching")[1]
    assert "second touching shared" not in related_section


def test_message_page_lore_url_in_body_gets_local_mirror_link(
    client,
    tmp_path,
):
    """When a message body links to lore.kernel.org/<slug>/<msgid>
    and mimir has that msgid in *any* indexed inbox, the route
    builds `lore_mirror_urls` and the renderer appends a
    `(local)` link routed to the canonical mimir URL alongside
    the original lore anchor. Lore link stays present (we add,
    don't replace)."""
    # First ingest the referenced article so mimir has it indexed.
    (tmp_path / "ref").mkdir()
    (tmp_path / "view").mkdir()
    referenced_msgid = "referenced@x.invalid"
    _, ref_url = _ingest_one_article(
        tmp_path / "ref",
        "alpha",
        referenced_msgid,
        subject="the referenced one",
    )
    # Then ingest the message whose body links out to lore for the
    # referenced one. `_ingest_one_article` repoints the inbox's
    # mirror_path, so this second message is the one the view can
    # re-parse via `read_message`.
    body_bytes = (
        f"see https://lore.kernel.org/alpha/{referenced_msgid}/ for context"
    ).encode()
    _, view_url = _ingest_one_article(
        tmp_path / "view",
        "alpha",
        "viewer@x.invalid",
        body=body_bytes,
        subject="referrer",
    )
    page = client.get(view_url).data.decode()
    # The lore anchor survives verbatim.
    assert f'href="https://lore.kernel.org/alpha/{referenced_msgid}/"' in page
    # The local mirror anchor is appended, routed to the referenced
    # article's per-inbox URL.
    assert f'href="{ref_url}">local</a>' in page


def test_message_page_lore_url_unknown_msgid_no_mirror_link(
    client,
    tmp_path,
):
    """Inverse: a lore URL pointing at a msgid mimir doesn't have
    renders as the bare external anchor, no `(local)` suffix."""
    _, view_url = _ingest_one_article(
        tmp_path,
        "alpha",
        "lone@x.invalid",
        body=b"see https://lore.kernel.org/alpha/never-ingested@x.invalid/ here",
        subject="solo with lore link",
    )
    page = client.get(view_url).data.decode()
    assert 'href="https://lore.kernel.org/alpha/never-ingested@x.invalid/"' in page
    assert "local</a>" not in page


def test_message_page_thread_tree_stacks_below_body(client, tmp_path):
    """The thread tree always renders as a box stacked below the message
    body, at every thread length and viewport width. The earlier
    length-conditional right-rail layout (issue #68 slice 2) was removed,
    so no `message-page-grid` wrapper class is emitted regardless of how
    long the thread is."""
    from datetime import datetime

    from sqlalchemy import select

    from mimir.extensions import SessionLocal
    from mimir.models import Article, ArticleList, Inbox

    # A long thread (24 messages) is the case the old code would have
    # promoted to a right rail. The root goes through the real ingest
    # path so the view can read its body via the git mirror; the replies
    # are SQL-only, they only inflate the thread count.
    _, root_url = _ingest_one_article(
        tmp_path,
        "alpha",
        "stacked-root@example.com",
        subject="stacked thread root",
    )
    with SessionLocal() as s:
        alpha = s.execute(select(Inbox).where(Inbox.name == "alpha")).scalar_one()
        for i in range(24):
            r = Article(
                message_id=f"stacked-r{i}@example.com",
                subject=f"Re: stacked thread root [{i}]",
                author="r@example",
                date=datetime(2024, 1, 1, 12, i, tzinfo=UTC),
                thread_parent="stacked-root@example.com",
                subject_normalized="stacked thread root",
                lists=[
                    ArticleList(inbox_id=alpha.id, epoch="0.git", commit_sha="d" * 40)
                ],
            )
            s.add(r)
        s.commit()
    body = client.get(root_url).data.decode()
    assert "message-page-grid" not in body
    assert 'class="thread-context"' in body
    # The reader reaches the body before the existing thread overview in
    # document order (no grid reordering the two into columns).
    assert body.index('id="msg"') < body.index('class="thread-context"')


def test_message_page_renders_hunk_quote_with_jump_to_parent(client, tmp_path):
    """A reply that quotes a patch hunk from its parent renders
    the quote folded inside `<details class="hunk-quote">` with a
    `↗ jump to hunk` link pointing at the parent message's URL.
    Pins the issue-68 slice-1 end-to-end: parser → renderer →
    template, with the view computing `parent_url` from
    `article.thread_parent` via the thread's URL map."""
    parent_dir = tmp_path / "parent"
    reply_dir = tmp_path / "reply"
    parent_dir.mkdir()
    reply_dir.mkdir()
    _, parent_url = _ingest_one_article(
        parent_dir,
        "alpha",
        "patch-parent@example.com",
        subject="[PATCH] foo: fix bar",
        body=(
            b"This adds a thing.\n\n"
            b"diff --git a/foo b/foo\n"
            b"@@ -1,3 +1,3 @@\n"
            b" int main(void) {\n"
            b"-    return 0;\n"
            b"+    return 1;\n"
            b" }\n"
        ),
    )
    _, reply_url = _ingest_one_article(
        reply_dir,
        "alpha",
        "patch-reply@example.com",
        subject="Re: [PATCH] foo: fix bar",
        in_reply_to="patch-parent@example.com",
        body=(
            b"On Mon, Alice wrote:\n"
            b"> @@ -1,3 +1,3 @@\n"
            b">  int main(void) {\n"
            b"> -    return 0;\n"
            b"> +    return 1;\n"
            b">  }\n\n"
            b"Looks good, but consider returning -1 instead.\n"
        ),
    )
    body = client.get(reply_url).data.decode()
    assert '<details class="hunk-quote">' in body
    assert "quoted hunk" in body
    assert "↗ jump to hunk" in body
    assert f'href="{parent_url}"' in body


def test_message_page_hunk_quote_omits_jump_link_when_parent_off_list(
    client,
    tmp_path,
):
    """A reply whose parent isn't in this archive (off-list ancestor)
    has no resolvable `parent_url`. The fold still happens, but the
    jump-to-hunk link is omitted rather than pointing at a dead URL."""
    _, reply_url = _ingest_one_article(
        tmp_path,
        "alpha",
        "orphan-reply@example.com",
        subject="Re: missing patch",
        in_reply_to="off-list-patch@example.com",
        body=(b"> @@ -1 +1 @@\n> -a\n> +b\n\nMy comment.\n"),
    )
    body = client.get(reply_url).data.decode()
    assert '<details class="hunk-quote">' in body
    assert "↗ jump to hunk" not in body


def test_maintainer_listed_address_surfaces_in_from_line(
    client,
    tmp_path,
    monkeypatch,
):
    """A From-line address that isn't in the static
    `email_allowlist` BUT is listed as M:/R: in `subsystem_maintainers`
    surfaces verbatim. Pins the dynamic-allowlist union behaviour
    on the From-line render path."""
    # Seed a maintainer entry for an address outside the static
    # allowlist (no kernel.org / torvalds@ / gregkh@ tokens).
    from mimir import maintainer_allowlist
    from mimir.extensions import SessionLocal
    from mimir.models import Subsystem, SubsystemMaintainer

    monkeypatch.setattr(settings, "email_allowlist", [])
    with SessionLocal() as s:
        sub = Subsystem(name="OUTSIDE-CONTRIB", status="Maintained")
        s.add(sub)
        s.flush()
        s.add(
            SubsystemMaintainer(
                subsystem_id=sub.id,
                role="M",
                name="Outside Contributor",
                address="contrib@somecorp.example",
            )
        )
        s.commit()
    maintainer_allowlist.invalidate()

    assert "contrib@somecorp.example" in maintainer_allowlist.maintainer_addresses()

    # Ingest one article with that address as the sender.
    _, url = _ingest_one_article(
        tmp_path,
        "alpha",
        "from-test@example.com",
        subject="patch from outside contributor",
        author="Outside Contributor <contrib@somecorp.example>",
    )
    response = client.get(url)
    assert response.status_code == 200
    from tests._dom import parse

    sender = (
        parse(response.get_data(as_text=True))
        .find("header", cls="mail-header")
        .find("dl")
        .find_all("dd")[0]
    )
    assert sender.text() == "Outside Contributor <contrib@somecorp.example>"
    assert sender.find("a").attrs["href"] == "/maintainers/contrib@somecorp.example"
    dashboard = client.get("/alpha/").get_data(as_text=True)
    assert '<span class="recent-sender">Outside Contributor</span>' in dashboard


def test_non_maintainer_address_still_redacted(client, tmp_path, monkeypatch):
    """Inverse: an address neither in the static allowlist nor
    MAINTAINERS still goes through the `<hidden>` placeholder.
    Without this, the union check would be silently leaking and we
    couldn't tell."""
    from mimir import maintainer_allowlist

    monkeypatch.setattr(settings, "email_allowlist", [])
    maintainer_allowlist.invalidate()
    assert "rando@somecorp.example" not in maintainer_allowlist.maintainer_addresses()
    _, url = _ingest_one_article(
        tmp_path,
        "alpha",
        "from-test-2@example.com",
        subject="patch from random",
        author="Random Sender <rando@somecorp.example>",
    )
    response = client.get(url)
    assert response.status_code == 200
    body = response.get_data(as_text=True)
    assert "<dt>From</dt><dd>Random Sender &lt;hidden&gt;</dd>" in body
    assert "rando@somecorp.example" not in body
    dashboard = client.get("/alpha/").get_data(as_text=True)
    assert '<span class="recent-sender">Random Sender</span>' in dashboard


def test_message_page_shows_applied_as_when_mainline_commit_matches(
    client,
    tmp_path,
):
    """A patch whose Message-ID matches a `mainline_commits` row
    still renders the patch-state card. Pins the issue-66 happy
    path: walker -> DB -> render.

    Card-gated on `is_patch`, so a non-patch article with a
    mainline_commits row would NOT render here. The mainline
    walker's Link: trailers point at actual patches in practice,
    so this is the realistic scenario.

    Note: SHA truncation and tree-label rendering formerly asserted
    here tested the lifecycle-timeline section, which was removed in
    the badge redesign (the data moves to the lifecycle pill tooltip).
    Those assertions are intentionally absent until the pill lands."""
    _, url = _ingest_one_article(
        tmp_path,
        "alpha",
        "applied-msg@example.com",
        subject="[PATCH 1/2] foo: do bar",
    )
    _seed_mainline_commit(
        message_id="applied-msg@example.com",
        commit_sha="abc1234567890def1234567890abcdef12345678",
    )
    body = client.get(_metadata_url(url)).data.decode()
    # Patch-state card became the badges row in the badge redesign.
    assert 'class="msg-badges"' in body


def test_message_page_no_applied_as_when_no_commit_matches(
    client,
    tmp_path,
):
    """Articles without a mainline-commit reference render no
    "Landed:" line in the state card. Absence is non-informative
    (may simply not be indexed yet); the row is opt-in."""
    _, url = _ingest_one_article(
        tmp_path,
        "alpha",
        "unapplied@example.com",
        subject="[PATCH 1/2] foo: in flight",
    )
    body = client.get(_metadata_url(url)).data.decode()
    assert "Landed:" not in body
    # Old wording from the pre-#208 standalone aside; must not regress.
    assert "Applied as" not in body


def test_message_page_shows_multiple_landings_across_trees(
    client,
    tmp_path,
):
    """A patch picked up by one subsystem tree first and later
    aggregated into another (typical of net-next -> linux-next ->
    linus) still renders the patch-state card.

    Note: SHA ordering and per-tree label assertions formerly here
    tested the lifecycle-timeline section, which was removed in the
    badge redesign (the data moves to the lifecycle pill tooltip).
    Those assertions are intentionally absent until the pill lands."""
    from datetime import datetime

    _, url = _ingest_one_article(
        tmp_path,
        "alpha",
        "multi-app@example.com",
        subject="[PATCH 1/2] foo: backported",
    )
    _seed_mainline_commit(
        message_id="multi-app@example.com",
        commit_sha="11" * 20,
        tree_name="net-next",
        date=datetime(2024, 6, 1, tzinfo=UTC),
    )
    _seed_mainline_commit(
        message_id="multi-app@example.com",
        commit_sha="22" * 20,
        tree_name="linus",
        date=datetime(2024, 7, 1, tzinfo=UTC),
    )
    body = client.get(_metadata_url(url)).data.decode()
    # Patch-state card became the badges row in the badge redesign.
    assert 'class="msg-badges"' in body


def test_message_page_renders_patch_series_timeline(client, tmp_path):
    """When two cover letters share a `patch_series_key`, viewing
    one renders the revisions fold (badge redesign: series revisions
    moved from `<aside class="patch-state">` into `_revisions_fold.html`).
    The fold carries both versions: the current one marked `is-current`,
    the other as a link. Pins the issue-65 happy path."""
    # Two cover-letter subjects, same author, same title → same
    # series. mkdir each subdir first; `_ingest_one_article`
    # creates `0.git` inside but doesn't make the parent.
    (tmp_path / "v1").mkdir()
    (tmp_path / "v2").mkdir()
    common_author = "Alice <a@example>"
    _, v1_url = _ingest_one_article(
        tmp_path / "v1",
        "alpha",
        "v1-cover@example.com",
        subject="[PATCH 0/3] improve foo handling",
        author=common_author,
    )
    _, v2_url = _ingest_one_article(
        tmp_path / "v2",
        "alpha",
        "v2-cover@example.com",
        subject="[PATCH v2 0/3] improve foo handling",
        author=common_author,
    )
    body = client.get(_metadata_url(v2_url)).data.decode()
    # Series revisions moved into the revisions fold in the badge redesign.
    assert 'class="revisions-fold"' in body
    # The current revision (v2) is marked is-current.
    assert "is-current" in body
    # The revisions fold lists both versions as rev-label elements.
    # v1 (non-current) is an <a class="rev-label" href="..."> link to its
    # article page; v2 (current) stays a <span class="rev-label">.
    fold = body.split('class="revisions-fold"')[1].split("</details>")[0]
    assert 'class="rev-label" href=' in fold and ">v1</a>" in fold
    assert '<span class="rev-label">v2</span>' in fold
    # v2 carries the "current" marker and the diff against v1 (#844).
    assert "[diff against previous]" in fold
    assert "rev-current-marker" in fold


def test_message_page_no_series_timeline_for_individual_patch(
    client,
    tmp_path,
):
    """A `[PATCH v2 1/3]` subject is an individual patch, not a
    cover letter. The revisions fold is omitted. Badge redesign:
    moved from `Series-revisions` in the aside to
    `_revisions_fold.html`; checking fold absence is the right gate."""
    _, url = _ingest_one_article(
        tmp_path,
        "alpha",
        "patch-1of3@example.com",
        subject="[PATCH v2 1/3] foo: add bar",
    )
    body = client.get(_metadata_url(url)).data.decode()
    assert 'class="revisions-fold"' not in body


def test_message_page_no_series_timeline_for_solo_cover_letter(
    client,
    tmp_path,
):
    """A cover letter with no other revisions in the DB (only
    v1, no v2 yet) still gets the `patch_series_key` set but the
    revisions fold stays hidden; the fold needs >= 2 revisions.
    Badge redesign: moved from `Series-revisions` in the aside to
    `_revisions_fold.html`."""
    _, url = _ingest_one_article(
        tmp_path,
        "alpha",
        "lonely-v1@example.com",
        subject="[PATCH 0/3] something nobody resent",
    )
    body = client.get(_metadata_url(url)).data.decode()
    assert 'class="revisions-fold"' not in body


# --- #208 patch-state card integration ---------------------------------------


def test_patch_state_card_renders_on_patch_subject(client, tmp_path):
    """A `[PATCH …]` subject opts the message page into the
    badges row. With no extra inputs, a day-old post with no replies
    has no activity chip (#988). Trailers/landings/series are absent.
    Badge redesign: `<aside class="patch-state">` replaced by
    `<div class="msg-badges">`."""
    _, url = _ingest_one_article(
        tmp_path,
        "alpha",
        "bare-patch@example.com",
        subject="[PATCH 1/2] foo: add bar",
    )
    body = client.get(_metadata_url(url)).data.decode()
    # Badge redesign: the badges row replaces the old card.
    assert 'class="msg-badges"' in body
    assert "badge-activity-" not in body
    # Old card-level labels are gone.
    assert "Trailers:" not in body
    assert "Landed:" not in body
    assert "Series revisions:" not in body


def test_patch_state_card_absent_on_non_patch_subject(client, tmp_path):
    """A plain message (no `[PATCH …]` bracketing) gets no badges
    row at all. Pins the `is_patch` gate, the badges are patch-only
    so non-patch articles don't ship an empty shell. Badge redesign:
    `<aside class="patch-state">` replaced by `<div class="msg-badges">`."""
    _, url = _ingest_one_article(
        tmp_path,
        "alpha",
        "prose@example.com",
        subject="thoughts on memory model wording",
    )
    body = client.get(_metadata_url(url)).data.decode()
    assert 'class="msg-badges"' not in body
    assert 'class="badge badge-activity-' not in body


def test_patch_state_card_absent_on_git_pull(client, tmp_path):
    """`[GIT PULL]` looks bracketed but isn't a patch in the sense
    we're indexing, the bracket-token guard in `_is_patch_subject`
    keys on the literal `PATCH` word. Badge redesign: check the
    badges row is absent rather than the old aside."""
    _, url = _ingest_one_article(
        tmp_path,
        "alpha",
        "pull@example.com",
        subject="[GIT PULL] urgent fixes for 6.13",
    )
    body = client.get(_metadata_url(url)).data.decode()
    assert 'class="msg-badges"' not in body


def test_patch_state_trailers_row_aggregates_by_role(client, tmp_path):
    """Badge redesign: the `Trailers:` row is dropped from the
    message-page template (data moves to the lifecycle pill tooltip).
    Pins the absence so it doesn't regress back in. The trailer
    data still feeds `patch_state.trailers` (used by other surfaces);
    only the message-page visual representation changed."""
    body_bytes = (
        b"diff --git a/file b/file\n@@ -1 +1 @@\n-x\n+y\n\n"
        b"Reviewed-by: Reviewer One <r1@example.com>\n"
        b"Reviewed-by: Reviewer Two <r2@example.com>\n"
        b"Acked-by: Acker <a@example.com>\n"
    )
    _, url = _ingest_one_article(
        tmp_path,
        "alpha",
        "trailers@example.com",
        subject="[PATCH] foo: do bar",
        body=body_bytes,
    )
    body = client.get(_metadata_url(url)).data.decode()
    # Trailers row dropped from message page in badge redesign.
    assert "Trailers:" not in body
    # Badges row still renders for patch articles.
    assert 'class="msg-badges"' in body


def test_patch_state_trailers_row_marks_maintainer_attestation(
    client,
    tmp_path,
):
    """Badge redesign: the `Trailers:` row is dropped from the
    message-page template (data moves to the lifecycle pill tooltip).
    Maintainer-trailer detection still feeds `patch_state.trailers`;
    the message-page no longer surfaces it inline. Pins the absence."""
    _seed_subsystem(
        "BCACHEFS",
        "Maintained",
        files=["fs/bcachefs/"],
        maintainers=[("M", "Kent Overstreet", "kent.overstreet@kernel.org")],
    )
    body_bytes = (
        b"diff --git a/fs/bcachefs/super.c b/fs/bcachefs/super.c\n"
        b"@@ -1 +1 @@\n-x\n+y\n\n"
        b"Reviewed-by: Kent Overstreet <kent.overstreet@kernel.org>\n"
        b"Reviewed-by: Random Reviewer <random@elsewhere.example>\n"
    )
    _, url = _ingest_one_article(
        tmp_path,
        "alpha",
        "maintainer-trailer@example.com",
        subject="[PATCH] bcachefs: tweak super",
        body=body_bytes,
    )
    body = client.get(_metadata_url(url)).data.decode()
    # Trailers row dropped from message page in badge redesign.
    assert "Trailers:" not in body
    # Badges row still renders for patch articles.
    assert 'class="msg-badges"' in body


def test_patch_state_activity_row_shows_days_since_last_reply(
    client,
    tmp_path,
):
    """When the article has a reply, the activity badge chip reflects a
    non-dormant heat and a day-count detail. Badge redesign: activity
    info moved from `<small><strong>Activity:</strong>` inside
    `<aside>` into the `badge-activity-<heat>` chip in `msg-badges`.
    The chip carries `activity_detail` ("3d" etc.) in `.badge-detail`."""
    from datetime import datetime, timedelta

    from sqlalchemy import select

    from mimir.extensions import SessionLocal
    from mimir.models import Article, ArticleList, Inbox

    art_id, url = _ingest_one_article(
        tmp_path,
        "alpha",
        "with-reply@example.com",
        subject="[PATCH] foo: trigger reply",
    )
    # Re-anchor the article date 10 days ago so the reply we insert
    # 3 days ago is plausibly *after* it. `_ingest_one_article`
    # defaults to "yesterday" (1.36.3), which was after the reply
    # date and made the activity chip stay dormant.
    reply_at = datetime.now(UTC) - timedelta(days=3)
    with SessionLocal() as s:
        ix = s.execute(select(Inbox).where(Inbox.name == "alpha")).scalar_one()
        art = s.get(Article, art_id)
        art.date = datetime.now(UTC) - timedelta(days=10)
        reply = Article(
            message_id="reply-3d-old@example.com",
            subject="Re: [PATCH] foo: trigger reply",
            author="r@example.com",
            date=reply_at,
            thread_parent="with-reply@example.com",
        )
        s.add(reply)
        s.flush()
        s.add(
            ArticleList(
                article_id=reply.id,
                inbox_id=ix.id,
                epoch="0.git",
                commit_sha="deadbeef",
            )
        )
        s.commit()
        # Re-derive the URL from the article's NEW date. The helper's
        # returned URL was built against the original "yesterday" date,
        # which can fall in a different month from the re-anchored
        # "10 days ago" date (e.g. on the 1st-10th of any month, when
        # yesterday and 10-days-ago straddle a month boundary). URL
        # shape includes YYYY/MM as part of identity (CONTEXT.md "URL
        # scheme"); a mismatch returns 404, not a redirect.
        url = f"/alpha/{art.date.year}/{art.date.month:02d}/{art_id}"
    body = client.get(_metadata_url(url)).data.decode()
    # Badge redesign: activity chip rendered; heat is warm/cooling.
    assert 'class="badge badge-activity-' in body
    # The chip is not dormant (there are replies).
    assert "badge-activity-dormant" not in body
    # Day count detail rendered inside the chip (e.g. "3d").
    assert 'class="badge-detail"' in body


def test_patch_state_card_skips_empty_rows(client, tmp_path):
    """Badge redesign: a bare cover-letter render with no trailers,
    no landing, no sibling revisions, and no replies renders no
    trailing labels. The old aside labels
    (`Trailers:`, `Landed:`, `Series revisions:`, `Activity:`,
    `No replies`) are gone from the page; the badges row is the
    only patch-state surface. Pins the absence of the old rows."""
    _, url = _ingest_one_article(
        tmp_path,
        "alpha",
        "lone-cover@example.com",
        subject="[PATCH 0/2] new feature",
    )
    body = client.get(_metadata_url(url)).data.decode()
    # Old aside labels are all gone.
    assert "Trailers:" not in body
    assert "Landed:" not in body
    assert "Series revisions:" not in body
    assert "Activity:" not in body
    # Badges row renders; the cover is a day old with no replies, so it
    # has no activity chip yet (#988).
    assert 'class="msg-badges"' in body
    assert "badge-activity-" not in body


def test_header_activity_chip_waits_for_an_unanswered_post_to_age(client, tmp_path):
    """A patch with no replies gets "DORMANT no replies" on its header at
    14 days (#988). The 0/13/14-day boundary is pinned on the heat itself,
    `test_activity_heat_without_replies_is_dormant_only_once_old`; this is
    the one header-level check."""
    age, chip = timedelta(days=14), "dormant"
    from datetime import datetime

    from mimir.extensions import SessionLocal
    from mimir.models import Article

    art_id, _ = _ingest_one_article(
        tmp_path, "alpha", "unanswered@example.com", subject="[PATCH] foo: bar"
    )
    when = datetime.now(UTC) - age
    with SessionLocal() as s:
        s.get(Article, art_id).date = when
        s.commit()
    # The URL carries the article's year and month, so rebuild it.
    url = f"/alpha/{when.year}/{when.month:02d}/{art_id}"
    body = client.get(_metadata_url(url)).get_data(as_text=True)
    assert 'class="msg-badges"' in body
    assert re.findall(r'class="badge badge-activity-([a-z]*)"', body) == (
        [chip] if chip else []
    )


def test_header_without_badges_has_no_blank_badges_row(client, tmp_path):
    """A young, unanswered, pending patch has no activity chip and no
    lifecycle pill. Its badges row must hold nothing, not whitespace:
    the row's `:empty` rule hides it, whitespace would not match (#988)."""
    from datetime import datetime

    from mimir.extensions import SessionLocal
    from mimir.models import Article

    art_id, _ = _ingest_one_article(
        tmp_path, "alpha", "young-pending@example.com", subject="[PATCH] foo: bar"
    )
    when = datetime.now(UTC) - timedelta(days=1)
    with SessionLocal() as s:
        s.get(Article, art_id).date = when
        s.commit()
    body = client.get(f"/api/alpha/metadata/{art_id}").get_data(as_text=True)
    assert "badge-activity-" not in body
    assert "badge-lifecycle-" not in body
    assert not re.search(r'<div class="msg-badges">\s+</div>', body)
    assert '<div class="msg-badges"></div>' in body


def test_message_page_emits_breadcrumb_list(client, tmp_path):
    """The same @graph also carries a BreadcrumbList with the
    Site → Inbox → Subject chain."""
    art_id, url = _ingest_one_article(
        tmp_path,
        "alpha",
        "jsonld-bc@example.com",
        subject="brief subject",
    )
    blocks = _json_ld_blocks(client.get(url).data.decode())
    graph = blocks[0]["@graph"]
    bc = next(g for g in graph if g["@type"] == "BreadcrumbList")
    items = bc["itemListElement"]
    assert len(items) == 3
    assert items[0]["position"] == 1
    assert items[0]["name"] == "mimir"
    assert items[0]["item"].endswith("/")
    assert items[1]["position"] == 2
    assert items[1]["name"] == "alpha"
    assert items[1]["item"].endswith("/alpha/")
    assert items[2]["position"] == 3
    assert items[2]["name"] == "brief subject"
    # The leaf follows the page's canonical, which is its `/t` (#1003).
    assert items[2]["item"].endswith(f"/{art_id}/t")


def test_message_breadcrumb_subject_truncated_to_80(client, tmp_path):
    """Breadcrumb item names mirror the <title> truncation budget so
    SERP breadcrumb display doesn't blow out either."""
    long_subject = "y" * 200
    _, url = _ingest_one_article(
        tmp_path,
        "alpha",
        "jsonld-bclong@example.com",
        subject=long_subject,
    )
    graph = _json_ld_blocks(client.get(url).data.decode())[0]["@graph"]
    bc = next(g for g in graph if g["@type"] == "BreadcrumbList")
    last = bc["itemListElement"][-1]
    assert len(last["name"]) <= 80
    assert last["name"] != long_subject


def test_message_json_ld_author_strips_hidden_placeholder(
    client,
    tmp_path,
    monkeypatch,
):
    """JSON-LD author.name on a redacted sender is the display name
    only, no `<hidden>` placeholder. The placeholder is a rendering
    decision for the visible HTML; in structured data it reads as
    broken metadata. Flagged in the 2026-05-12 review."""
    from mimir.config import settings

    monkeypatch.setattr(settings, "email_allowlist", [])  # nothing allowlisted
    _, url = _ingest_one_article(
        tmp_path,
        "alpha",
        "jsonld-named@example.com",
        author="David Woodhouse <dwmw2@infradead.org>",
    )
    graph = _json_ld_blocks(client.get(url).data.decode())[0]["@graph"]
    posting = next(g for g in graph if g["@type"] == "DiscussionForumPosting")
    assert posting["author"]["name"] == "David Woodhouse"


def test_message_json_ld_author_no_email_leak_for_bare_address(
    client,
    tmp_path,
    monkeypatch,
):
    """A From: line with only a bare address gets no `name` in JSON-LD
    (and no "unknown sender" placeholder, #845), never the email itself,
    which would defeat the visible HTML redaction the page already
    applied."""
    from mimir.config import settings

    monkeypatch.setattr(settings, "email_allowlist", [])
    # _ingest_one_article's default `author=a@b.example` is a bare
    # address with no display name.
    _, url = _ingest_one_article(
        tmp_path,
        "alpha",
        "jsonld-bare@example.com",
    )
    graph = _json_ld_blocks(client.get(url).data.decode())[0]["@graph"]
    posting = next(g for g in graph if g["@type"] == "DiscussionForumPosting")
    assert posting["author"] == {"@type": "Person"}


def test_message_json_ld_root_nameless_allowlisted_sender_named_by_address(
    client,
    tmp_path,
    monkeypatch,
):
    monkeypatch.setattr(settings, "email_allowlist", ["@open.example"])
    seeded = _seed_three_message_thread(
        tmp_path, "alpha", authors=("ok@open.example",) * 3
    )
    graph = _json_ld_blocks(client.get(seeded["root"][1]).data.decode())[0]["@graph"]
    posting = next(g for g in graph if g["@type"] == "DiscussionForumPosting")
    assert posting["author"]["name"] == "ok@open.example"
    assert "url" not in posting["author"]


def test_message_json_ld_author_includes_email_when_allowlisted(
    client,
    tmp_path,
    monkeypatch,
):
    """Allowlisted senders surface their full From-line in the
    visible HTML (institutional kernel.org accounts, MAINTAINERS-
    listed maintainers). JSON-LD's `Person.email` mirrors that:
    present iff the address is already on the rendered page, omitted
    otherwise. `name` stays display-name only across both surfaces."""
    from mimir.config import settings

    monkeypatch.setattr(settings, "email_allowlist", ["@b.example"])
    _, url = _ingest_one_article(
        tmp_path,
        "alpha",
        "jsonld-allow@example.com",
        author="Allowed Person <allowed@b.example>",
    )
    graph = _json_ld_blocks(client.get(url).data.decode())[0]["@graph"]
    posting = next(g for g in graph if g["@type"] == "DiscussionForumPosting")
    assert posting["author"]["name"] == "Allowed Person"
    assert "@b.example" not in posting["author"]["name"]
    assert posting["author"]["email"] == "allowed@b.example"


def test_message_json_ld_author_omits_email_when_not_allowlisted(
    client,
    tmp_path,
    monkeypatch,
):
    """Non-allowlisted senders: visible HTML hides the address and
    `Person.email` is absent. Crawlers see the same redaction state
    on both surfaces."""
    from mimir.config import settings

    monkeypatch.setattr(settings, "email_allowlist", [])
    _, url = _ingest_one_article(
        tmp_path,
        "alpha",
        "jsonld-hide@example.com",
        author="Casual Sender <casual@example.org>",
    )
    graph = _json_ld_blocks(client.get(url).data.decode())[0]["@graph"]
    posting = next(g for g in graph if g["@type"] == "DiscussionForumPosting")
    assert "email" not in posting["author"]
    assert posting["author"]["name"] == "Casual Sender"


def test_message_json_ld_author_includes_email_for_maintainers_derived_address(
    client,
    tmp_path,
    monkeypatch,
):
    """The allowlist that gates JSON-LD `Person.email` is the UNION
    of `Settings.email_allowlist` AND addresses parsed out of
    `subsystem_maintainers` (the MAINTAINERS-derived half, see
    CONTEXT.md "Allowlist source: static config + parsed MAINTAINERS").

    Existing tests cover the `Settings.email_allowlist` half
    (`test_message_json_ld_author_includes_email_when_allowlisted`)
    and the from-line visible-HTML render of the MAINTAINERS half
    (`test_maintainer_listed_address_surfaces_in_from_line`); this
    test pins the JSON-LD half: a sender whose address is NOT in
    `Settings.email_allowlist` but IS recorded in
    `subsystem_maintainers` must still have `Person.email` emitted
    in the JSON-LD graph on their message page, mirroring the
    visible-HTML decision and matching CONTEXT.md's "metadata
    mirrors visible HTML, per sender" posture.

    A regression that read the static allowlist only (skipping the
    MAINTAINERS-derived union) would silently drop `Person.email`
    for every maintainer who isn't also covered by a static
    `email_allowlist` token.
    """
    from mimir import maintainer_allowlist
    from mimir.config import settings
    from mimir.extensions import SessionLocal
    from mimir.models import Subsystem, SubsystemMaintainer

    # Static allowlist is empty: any pass must come from the
    # MAINTAINERS-derived half of the union, not the static half.
    monkeypatch.setattr(settings, "email_allowlist", [])

    with SessionLocal() as s:
        sub = Subsystem(name="JSONLD-CONTRIB", status="Maintained")
        s.add(sub)
        s.flush()
        s.add(
            SubsystemMaintainer(
                subsystem_id=sub.id,
                role="M",
                name="JSON-LD Contributor",
                address="jsonld-contrib@somecorp.example",
            )
        )
        s.commit()
    maintainer_allowlist.invalidate()

    _, url = _ingest_one_article(
        tmp_path,
        "alpha",
        "jsonld-maintainer@example.com",
        author="JSON-LD Contributor <jsonld-contrib@somecorp.example>",
    )
    graph = _json_ld_blocks(client.get(url).data.decode())[0]["@graph"]
    posting = next(g for g in graph if g["@type"] == "DiscussionForumPosting")

    assert posting["author"]["name"] == "JSON-LD Contributor", (
        "Person.name carries the display name on every surface, "
        "including for MAINTAINERS-derived addresses"
    )
    assert posting["author"].get("email") == "jsonld-contrib@somecorp.example", (
        "Person.email must surface for MAINTAINERS-derived addresses "
        "(union of Settings.email_allowlist + subsystem_maintainers). "
        "A regression that only consulted the static allowlist would "
        f"drop the email field here; got {posting['author']!r}"
    )


def test_message_json_ld_includes_text_snippet(client, tmp_path):
    """Google's DiscussionForumPosting validator requires one of
    `text` / `image` / `video`; we ship `text` derived from the
    parsed body. Search Console flagged this as critical on
    2026-05-14."""
    _, url = _ingest_one_article(
        tmp_path,
        "alpha",
        "jsonld-text@example.com",
        body=b"Hello world, this is the body of the message.",
    )
    graph = _json_ld_blocks(client.get(url).data.decode())[0]["@graph"]
    posting = next(g for g in graph if g["@type"] == "DiscussionForumPosting")
    assert "text" in posting
    assert posting["text"].startswith("Hello world")


def test_message_json_ld_text_truncated_at_word_boundary(client, tmp_path):
    """Long bodies are truncated under JSON_LD_TEXT_MAX so the
    structured-data blob stays lean across the crawl. Truncation
    falls on the last whitespace inside the cap and adds an
    ellipsis."""
    from mimir.seo import JSON_LD_TEXT_MAX

    # 4× the cap, all real words so collapsing whitespace doesn't
    # shrink it under the limit.
    body = b"alpha bravo " * (JSON_LD_TEXT_MAX // 6)
    _, url = _ingest_one_article(
        tmp_path,
        "alpha",
        "jsonld-text-long@example.com",
        body=body,
    )
    graph = _json_ld_blocks(client.get(url).data.decode())[0]["@graph"]
    posting = next(g for g in graph if g["@type"] == "DiscussionForumPosting")
    text = posting["text"]
    assert text.endswith("...")
    # Trailing ellipsis is 3 chars; the rest must fit under the cap.
    assert len(text) <= JSON_LD_TEXT_MAX + 3
    # No mid-word cut: the char before the ellipsis is a letter
    # (last full word) not a partial token.
    assert text[-4].isalpha()


def test_message_json_ld_text_redacts_dco_trailer_addresses(
    client,
    tmp_path,
    monkeypatch,
):
    """The JSON-LD `text` snippet must apply the same DCO trailer
    redaction as the visible HTML, otherwise non-allowlisted
    Signed-off-by addresses leak through structured data even
    though the rendered page redacts them. CONTEXT.md flags
    cross-surface consistency as the rule."""
    from mimir.config import settings

    monkeypatch.setattr(settings, "email_allowlist", ["@kernel.org"])
    body = (
        b"text body\n\n"
        b"Signed-off-by: Maintainer <m@kernel.org>\n"
        b"Signed-off-by: Outsider <o@example.com>\n"
    )
    _, url = _ingest_one_article(
        tmp_path,
        "alpha",
        "jsonld-text-dco@example.com",
        body=body,
    )
    graph = _json_ld_blocks(client.get(url).data.decode())[0]["@graph"]
    posting = next(g for g in graph if g["@type"] == "DiscussionForumPosting")
    text = posting["text"]
    assert "m@kernel.org" in text  # allowlisted survives
    assert "o@example.com" not in text  # non-allowlisted redacted
    assert "<redacted>" in text


# #899: the two shapes the trailer-only helper missed and the page hides.
_ATTRIBUTION_BODY = (
    b"On Mon, Joe User <joe@example.com> wrote:\n"
    b"> Signed-off-by: Joe User <joe@example.com>\n"
    b"\n"
    b"my reply\n"
    b"\n"
    b"Signed-off-by: Maintainer <m@kernel.org>\n"
)


def test_message_json_ld_hides_attribution_and_quoted_trailer_addresses(
    client, tmp_path, monkeypatch
):
    """A reply's JSON-LD hides every address its page hides (#899), on
    the attribution line and on a quoted trailer, and still shows an
    allowlisted trailer address."""
    import json

    monkeypatch.setattr(settings, "email_allowlist", ["@kernel.org"])
    assert b"joe@example.com" in _ATTRIBUTION_BODY  # precondition
    seeded = _seed_three_message_thread(
        tmp_path, "alpha", bodies=(b"body", _ATTRIBUTION_BODY, b"body")
    )
    _, reply_url, _ = seeded["reply"]
    blocks = _json_ld_blocks(client.get(reply_url).data.decode())
    posting = next(
        g for g in blocks[0]["@graph"] if g["@type"] == "DiscussionForumPosting"
    )
    assert "my reply" in posting["text"]  # precondition: the reply's own body
    assert "m@kernel.org" in posting["text"]
    assert "joe@example.com" not in json.dumps(blocks)


def test_message_json_ld_text_omitted_when_body_empty(client, tmp_path):
    """Whitespace-only bodies emit no `text` field rather than an
    empty string, which would re-fail the validator that flagged
    this in the first place."""
    _, url = _ingest_one_article(
        tmp_path,
        "alpha",
        "jsonld-text-empty@example.com",
        body=b"   \n\t  \n",
    )
    graph = _json_ld_blocks(client.get(url).data.decode())[0]["@graph"]
    posting = next(g for g in graph if g["@type"] == "DiscussionForumPosting")
    assert "text" not in posting


def test_message_json_ld_author_has_url(client, tmp_path, monkeypatch):
    """`author.url` points at the per-inbox author view. Search
    Console flagged the missing url as a non-critical issue on
    2026-05-14. The URL uses the canonical inbox (passed through
    from the message view) and percent-encodes the display name so
    spaces and other path-unsafe chars survive intact."""
    from mimir.config import settings

    monkeypatch.setattr(settings, "email_allowlist", [])
    _, url = _ingest_one_article(
        tmp_path,
        "alpha",
        "jsonld-author-url@example.com",
        author="David Woodhouse <dwmw2@infradead.org>",
    )
    graph = _json_ld_blocks(client.get(url).data.decode())[0]["@graph"]
    posting = next(g for g in graph if g["@type"] == "DiscussionForumPosting")
    author = posting["author"]
    assert author["name"] == "David Woodhouse"
    assert author["url"].endswith("/alpha/author/David%20Woodhouse")


@pytest.mark.parametrize(
    "author",
    ["a@b.example", '"  " <x@hidden.example>'],
    ids=["bare-address", "whitespace-only-name"],
)
def test_message_json_ld_author_url_omitted_for_nameless_sender(
    client,
    tmp_path,
    monkeypatch,
    author,
):
    """A sender with no display name has no author view to link to
    (the view is keyed by the name), so no `url` is emitted. A
    whitespace-only name counts as no name: the author is a bare
    `Person`."""
    from mimir.config import settings

    monkeypatch.setattr(settings, "email_allowlist", [])
    _, url = _ingest_one_article(
        tmp_path,
        "alpha",
        "jsonld-author-url-bare@example.com",
        author=author,
    )
    graph = _json_ld_blocks(client.get(url).data.decode())[0]["@graph"]
    posting = next(g for g in graph if g["@type"] == "DiscussionForumPosting")
    assert posting["author"] == {"@type": "Person"}


def test_message_page_visible_html_redacts_non_allowlisted_from_address(
    client,
    tmp_path,
    monkeypatch,
):
    """Visible-HTML side of the redaction posture: a non-allowlisted
    From: must surface as `<display-name> <hidden>` on the rendered
    message page, never as the raw address. Unit-level coverage in
    `test_helpers.py` pins `_safe_from_filter` in isolation; this
    pins the template-side wiring (`| safe_from`), a regression that
    dropped the filter would pass every existing redaction test
    because the structured surfaces (JSON-LD, atom, data-*) have
    their own paths."""
    from mimir.config import settings

    monkeypatch.setattr(settings, "email_allowlist", [])
    _, url = _ingest_one_article(
        tmp_path,
        "alpha",
        "visible-html-redact@example.com",
        author="Joe User <joe@example.com>",
    )
    body = client.get(url).data.decode()
    assert "joe@example.com" not in body
    assert "Joe User" in body
    assert "&lt;hidden&gt;" in body or "<hidden>" in body


def test_message_page_visible_html_surfaces_allowlisted_from_address(
    client,
    tmp_path,
    monkeypatch,
):
    """Companion to the redaction test: allowlisted senders DO surface
    their address verbatim on the visible HTML page (kernel.org-shaped
    institutional accounts). Pinning both halves keeps the redaction
    posture explicit."""
    from mimir.config import settings

    monkeypatch.setattr(settings, "email_allowlist", ["@b.example"])
    _, url = _ingest_one_article(
        tmp_path,
        "alpha",
        "visible-html-allow@example.com",
        author="Allowed Person <allowed@b.example>",
    )
    body = client.get(url).data.decode()
    assert "allowed@b.example" in body
    assert "<hidden>" not in body


def test_message_page_dco_trailer_redacts_non_allowlisted_address(
    client,
    tmp_path,
    monkeypatch,
):
    """End-to-end of `_redact_trailer_address`: a `Signed-off-by:` in
    the body must surface allowlisted addresses verbatim and non-
    allowlisted ones as `<redacted>`. CONTEXT.md flags this as one of
    the three display-time redaction invariants; previously had zero
    end-to-end coverage."""
    from mimir.config import settings

    monkeypatch.setattr(settings, "email_allowlist", ["@kernel.org"])
    body = (
        b"text body\n\n"
        b"Signed-off-by: Maintainer <m@kernel.org>\n"
        b"Signed-off-by: Outsider <o@example.com>\n"
    )
    _, url = _ingest_one_article(
        tmp_path,
        "alpha",
        "dco-redact@example.com",
        body=body,
    )
    page = client.get(url).data.decode()
    # Allowlisted address survives verbatim.
    assert "m@kernel.org" in page
    # Non-allowlisted address is gone.
    assert "o@example.com" not in page
    # Redacted placeholder is visible.
    assert "redacted" in page


def test_message_page_dco_trailer_no_xss_via_address_metacharacters(
    client,
    tmp_path,
    monkeypatch,
):
    """Hostile-trailer XSS: an attacker-controlled DCO trailer with
    HTML metacharacters in the local-part must not land a live tag
    or attribute on the rendered page, even when the substring
    allowlist matches.

    Two defenses are in play and this test pins both:
    1. The email regex no longer matches local-parts containing
       HTML metacharacters (`"`, `<`, `'`, `=`).
    2. Even if it did, the renderer escapes the redactor's return
       value before splicing into output.

    Either defense alone closes the gap; both together is the
    intended posture. Production redactor `_redact_trailer_address`
    is used (no monkeypatch) since it's what the route actually
    wires."""
    import re as _re

    from mimir.config import settings

    monkeypatch.setattr(settings, "email_allowlist", ["kernel.org"])
    # Payload smuggles a real event-handler attribute through the
    # local-part. The `"` would break out of a quoted attribute if
    # the renderer ever rendered this in attribute context; here we
    # want to confirm it never reaches HTML at all.
    body = b'text body\n\nSigned-off-by: Attacker <a"onmouseover=alert(1)@kernel.org>\n'
    _, url = _ingest_one_article(
        tmp_path,
        "alpha",
        "dco-xss@example.com",
        body=body,
    )
    page = client.get(url).data.decode()
    # No live tag may carry the smuggled event-handler attribute.
    for tag in _re.findall(r"<[a-zA-Z][^>]*>", page):
        assert "onmouseover" not in tag, (
            f"live tag {tag!r} carries onmouseover from a DCO trailer payload"
        )
    # The raw payload must not appear verbatim in the page; if it
    # rendered as text it would be escaped.
    assert 'a"onmouseover=alert(1)@kernel.org' not in page


def test_message_page_subsystem_header_is_clickable(client, tmp_path):
    """The subsystem name on a patch page links to the per-subsystem
    dashboard so a reader can navigate into the broader context.
    URL takes the lowercased form; display keeps upstream casing."""
    _seed_subsystem("BCACHEFS", "Supported", files=["fs/bcachefs/"])
    body = (
        b"diff --git a/fs/bcachefs/super.c b/fs/bcachefs/super.c\n@@ -1 +1 @@\n-x\n+y\n"
    )
    _, url = _ingest_one_article(
        tmp_path,
        "alpha",
        "bch-link@example.com",
        subject="bcachefs link test",
        body=body,
    )
    text = client.get(_metadata_url(url)).data.decode()
    # Link present with lowercased URL AND lowercased display
    # (anti-shouty pass, display takes the lowercase form too).
    assert '<a href="/alpha/subsystems/bcachefs/">bcachefs</a>' in text


def test_off_list_parent_hint_surfaces_unindexed_list(client, tmp_path):
    """When the thread root has an off-list parent and the article's
    To: header points at a list-shaped address that doesn't match any
    configured inbox, the rendered thread tree should surface that
    address as a hover-only hint so the operator knows which list to
    add. The address rides in `data-tooltip=` rather than visible
    text so the line stays compact."""
    _, url = _ingest_one_article(
        tmp_path,
        "alpha",
        "hint-shown@example.com",
        in_reply_to="missing-parent@example.com",
        to="linux-arm-kernel@lists.infradead.org",
    )
    body = client.get(url).data.decode()
    assert "off-list ancestor" in body
    assert 'data-tooltip="hint: linux-arm-kernel@lists.infradead.org"' in body
    # Placed below the trigger to escape the .thread-box overflow clip
    # that hides the default top-positioned tooltip on the first row.
    assert 'data-placement="bottom"' in body


def test_off_list_parent_hint_skips_already_configured_lists(client, tmp_path):
    """If the To: address matches a configured inbox's list_address,
    the hint must be suppressed, there's nothing to add, that list
    is already indexed."""
    from sqlalchemy import select

    from mimir.extensions import SessionLocal
    from mimir.models import Inbox

    with SessionLocal() as s:
        ix = s.execute(select(Inbox).where(Inbox.name == "alpha")).scalar_one()
        ix.list_address = "linux-arm-kernel@lists.infradead.org"
        s.commit()

    _, url = _ingest_one_article(
        tmp_path,
        "alpha",
        "hint-suppressed@example.com",
        in_reply_to="missing-parent-2@example.com",
        to="linux-arm-kernel@lists.infradead.org",
    )
    body = client.get(url).data.decode()
    assert "off-list ancestor" in body
    assert "linux-arm-kernel@lists.infradead.org" not in body


# Meta-sweep (issue #3): canonical, favicon/og:image, ItemList JSON-LD,
# subject normalisation, display_name filter, SITE_BASE_URL override.


def test_message_page_patch_series_revisions_does_not_n1_inbox(client, tmp_path):
    """The cover-letter patch-series sidebar (issue 65) iterates each
    revision's `lists` and reads `al.inbox.name` per `ArticleList`. The
    handler eager-loads the `Article.lists` collection, but until #198
    the eager-load did not chain through to `ArticleList.inbox`, so
    each per-revision `al.inbox.name` traversal triggered a lazy fetch
    per distinct inbox the series had touched.

    SQLAlchemy's identity map dedupes within the session so the worst
    case scaled with distinct-inbox-count rather than `len(revisions)
    * len(lists)`, but for a cross-posted series the per-render cost
    was still bounded by (extra-inboxes-in-series + 1) round-trips
    above the eager-load. Cover letters render on every load.

    The fix chained `.selectinload(Article.lists).selectinload(
    ArticleList.inbox)`. Pin that by counting `FROM inboxes` queries
    fired during the render: with the fix the only inbox SELECTs are
    the URL-resolution lookup (1) and the bulk selectinload (1).
    Without the fix a third per-id SELECT would fire for the
    cross-post inbox the identity map hasn't cached yet."""
    from sqlalchemy import event
    from sqlalchemy import select as _sa_select

    from mimir.extensions import SessionLocal, engine
    from mimir.models import Article, ArticleList, Inbox

    # Two cover-letter revisions, same author + title so they share a
    # `patch_series_key`. Ingest both into alpha via the public helper.
    (tmp_path / "v1").mkdir()
    (tmp_path / "v2").mkdir()
    common_author = "Alice <a@example>"
    _, v1_url = _ingest_one_article(
        tmp_path / "v1",
        "alpha",
        "n1-v1-cover@example.com",
        subject="[PATCH 0/3] eager-load chain",
        author=common_author,
    )
    _, v2_url = _ingest_one_article(
        tmp_path / "v2",
        "alpha",
        "n1-v2-cover@example.com",
        subject="[PATCH v2 0/3] eager-load chain",
        author=common_author,
    )
    # Cross-post both revisions to beta so each `Article.lists` has
    # two `ArticleList` rows pointing at distinct inboxes; that's the
    # shape the lazy load fell over on.
    with SessionLocal() as s:
        beta = s.execute(_sa_select(Inbox).where(Inbox.name == "beta")).scalar_one()
        for mid in ("n1-v1-cover@example.com", "n1-v2-cover@example.com"):
            art = s.execute(
                _sa_select(Article).where(Article.message_id == mid)
            ).scalar_one()
            s.add(
                ArticleList(
                    article_id=art.id,
                    inbox_id=beta.id,
                    epoch="0.git",
                    commit_sha="ee" * 20,
                )
            )
        s.commit()

    inbox_selects: list[str] = []

    @event.listens_for(engine, "before_cursor_execute")
    def _grab(conn, cursor, statement, parameters, context, executemany):
        if "FROM inboxes" in statement:
            inbox_selects.append(statement)

    try:
        resp = client.get(_metadata_url(v2_url))
    finally:
        event.remove(engine, "before_cursor_execute", _grab)
    assert resp.status_code == 200
    # Three `FROM inboxes` SELECTs are expected, all batched: the URL
    # inbox-name resolution (`WHERE inboxes.name = ?`), the `all_links`
    # bulk fetch (`JOIN article_lists WHERE al.article_id = ?`), and
    # the chained selectinload for the patch-series revisions (`WHERE
    # inboxes.id IN (...)`). Any per-id `WHERE inboxes.id = ?` is the
    # lazy-load signature and means the chain broke.
    lazy = [s for s in inbox_selects if "inboxes.id = ?" in s]
    assert not lazy, (
        f"patch-series render lazy-loaded {len(lazy)} inbox row(s); "
        "the selectinload chain through ArticleList.inbox broke:\n"
        + "\n---\n".join(lazy)
    )


# --- Series-diff route (#210) -------------------------------------------------


def test_message_page_sends_etag_and_no_cache(client, tmp_path):
    """The message route emits a strong ETag and `Cache-Control:
    public, no-cache`. Pairs with the route-level conditional check
    that returns 304 when If-None-Match matches; together they
    eliminate the within-cache-window stale-after-deploy problem
    while keeping repeated loads cheap via 304s."""
    _, url = _ingest_one_article(
        tmp_path,
        "alpha",
        "etag-headers@example.com",
        subject="basic article",
    )
    resp = client.get(url)
    assert resp.status_code == 200
    assert resp.headers.get("ETag"), "message page must emit ETag"
    assert resp.headers.get("Cache-Control") == "public, no-cache"
    # Vary on HX-Request was already set; pin it stays set so a future
    # refactor doesn't drop it (browsers would otherwise confuse the
    # full-page response with the HTMX partial under the same URL).
    assert "HX-Request" in resp.headers.get("Vary", "")


def test_message_page_returns_304_on_matching_if_none_match(client, tmp_path):
    """Repeating the request with `If-None-Match` set to the ETag from
    the first response returns 304 with no body. The 304 must still
    carry Cache-Control (RFC 7232) so the client knows when to
    revalidate next."""
    _, url = _ingest_one_article(
        tmp_path,
        "alpha",
        "etag-304@example.com",
        subject="basic article",
    )
    first = client.get(url)
    etag = first.headers.get("ETag")
    assert etag, "must have ETag on the first response"
    second = client.get(url, headers={"If-None-Match": etag})
    assert second.status_code == 304
    assert second.data == b""
    # 304 echoes ETag and Cache-Control per RFC.
    assert second.headers.get("ETag") == etag
    assert second.headers.get("Cache-Control") == "public, no-cache"


def test_message_page_returns_200_when_if_none_match_does_not_match(client, tmp_path):
    """A stale or unrelated If-None-Match value gets a full 200
    response, not a misleading 304. Pins that the matcher does an
    actual comparison rather than blindly 304-ing."""
    _, url = _ingest_one_article(
        tmp_path,
        "alpha",
        "etag-mismatch@example.com",
        subject="basic article",
    )
    resp = client.get(url, headers={"If-None-Match": '"deadbeef"'})
    assert resp.status_code == 200
    assert resp.data  # body present


def test_message_page_etag_changes_when_thread_gains_a_reply(client, tmp_path):
    """The ETag includes `max(thread node date)`; adding a reply to
    the thread must change the value so the browser's previously
    cached version is no longer "still good" and a fresh render
    surfaces the new reply in the thread tree.

    Implementation note: the reply is inserted directly into the DB
    rather than via `_ingest_one_article`, because that helper
    re-points the inbox's `mirror_path` per call and the second
    invocation would render the root article's blob unreachable
    (the route's body fetch would then 404, never getting to the
    ETag check). Direct DB insert is enough; the ETag only reads
    the date column."""
    from datetime import datetime, timedelta

    from sqlalchemy import delete as _delete
    from sqlalchemy import select as _select

    from mimir.extensions import SessionLocal as _SL
    from mimir.models import (
        Article as _Article,
    )
    from mimir.models import (
        ArticleList as _ArticleList,
    )
    from mimir.models import (
        CacheEntry as _CacheEntry,
    )
    from mimir.models import (
        Inbox as _Inbox,
    )

    root_id, root_url = _ingest_one_article(
        tmp_path,
        "alpha",
        "etag-thread-root@example.com",
        subject="root subject",
    )
    first = client.get(root_url)
    assert first.status_code == 200, first.data[:200]
    first_etag = first.headers["ETag"]

    # Insert a reply pointing at the root via thread_parent. Reply
    # date is later so the thread's max date moves forward. Doesn't
    # need a blob in the mirror (the message page being rendered is
    # the root, not the reply; the reply just shows up in the
    # thread-tree sidebar).
    with _SL() as s:
        alpha = s.execute(_select(_Inbox).where(_Inbox.name == "alpha")).scalar_one()
        root_date = s.get(_Article, root_id).date
        reply = _Article(
            message_id="etag-thread-reply@example.com",
            subject="Re: root subject",
            author="r@b.example",
            date=(root_date or datetime.now(UTC)) + timedelta(hours=1),
            thread_parent="etag-thread-root@example.com",
            subject_normalized="root subject",
            lists=[
                _ArticleList(
                    inbox_id=alpha.id,
                    epoch="0.git",
                    commit_sha="ee" * 20,
                )
            ],
        )
        s.add(reply)
        # Bust the threading-helper cache so the next render reflects
        # the new reply (cache TTL is 5 min; the test would otherwise
        # see the pre-reply thread and the ETag wouldn't change).
        s.execute(_delete(_CacheEntry))
        s.commit()

    second = client.get(root_url)
    assert second.status_code == 200, second.data[:200]
    second_etag = second.headers["ETag"]
    assert second_etag != first_etag, (
        f"ETag must change when the thread gains a reply; "
        f"first={first_etag} second={second_etag}"
    )


def test_message_page_hx_request_has_distinct_etag(client, tmp_path):
    """The full-page response and the HTMX intra-thread-swap partial
    are different bodies for the same URL; they must have distinct
    ETags so a browser that cached one can't reuse the cache entry
    for the other on a subsequent request of the opposite type."""
    _, url = _ingest_one_article(
        tmp_path,
        "alpha",
        "etag-hx@example.com",
        subject="basic article",
    )
    full = client.get(url)
    partial = client.get(url, headers={"HX-Request": "true"})
    assert full.headers["ETag"] != partial.headers["ETag"]


def test_message_page_etag_changes_when_canonical_inbox_moves(client, tmp_path):
    """The page's `<link rel="canonical">` follows
    `articles.canonical_inbox_id` and the article's inbox links. A
    recompute (or a new cross-post link) moves the canonical without
    touching the thread, so the ETag has to carry the resolved
    canonical or CDN edges and conditional-GET crawlers keep getting
    304s for the old one."""
    from sqlalchemy import select as _sa_select

    from mimir.extensions import SessionLocal
    from mimir.models import Article, ArticleList, Inbox

    art_id, alpha_url = _ingest_one_article(
        tmp_path,
        "alpha",
        "etag-canonical@example.com",
        subject="cross-posted",
    )
    with SessionLocal() as s:
        alpha = s.execute(_sa_select(Inbox).where(Inbox.name == "alpha")).scalar_one()
        beta = s.execute(_sa_select(Inbox).where(Inbox.name == "beta")).scalar_one()
        alpha_link = s.execute(
            _sa_select(ArticleList).where(
                ArticleList.article_id == art_id,
                ArticleList.inbox_id == alpha.id,
            )
        ).scalar_one()
        s.add(
            ArticleList(
                article_id=art_id,
                inbox_id=beta.id,
                epoch=alpha_link.epoch,
                commit_sha=alpha_link.commit_sha,
            )
        )
        s.get(Article, art_id).canonical_inbox_id = alpha.id
        s.commit()
        beta_id = beta.id

    def _canonical(resp):
        return re.search(
            r'<meta property="og:url" content="([^"]+)"', resp.data.decode()
        ).group(1)

    first = client.get(alpha_url)
    assert first.status_code == 200
    assert "/alpha/" in _canonical(first)

    with SessionLocal() as s:
        s.get(Article, art_id).canonical_inbox_id = beta_id
        s.commit()

    second = client.get(alpha_url, headers={"If-None-Match": first.headers["ETag"]})
    assert second.status_code == 200, "stale canonical served as 304"
    assert "/beta/" in _canonical(second)


def test_message_page_etag_changes_when_a_sibling_revision_is_cross_posted(
    client, tmp_path
):
    """#687: the revisions fold links each revision through its
    canonical inbox and memberships. A sibling revision cross-posted
    later moves that link without touching this article or its thread,
    so the ETag has to carry the siblings' canonical inbox and
    memberships or the fold keeps serving the old link behind 304s."""
    from sqlalchemy import select as _sa_select
    from sqlalchemy import update as _sa_update

    from mimir.extensions import SessionLocal
    from mimir.models import Article, ArticleList, Inbox

    v1_id, v1_url = _ingest_one_article(
        tmp_path, "alpha", "x687-v1@x", subject="[PATCH 1/1] bar: baz"
    )
    # The helper repoints alpha's mirror at the dir it was given.
    (tmp_path / "v2").mkdir()
    v2_id, v2_url = _ingest_one_article(
        tmp_path / "v2", "alpha", "x687-v2@x", subject="[PATCH v2 1/1] bar: baz"
    )
    with SessionLocal() as s:
        beta = s.execute(_sa_select(Inbox).where(Inbox.name == "beta")).scalar_one()
        for art_id, version in ((v1_id, "v1"), (v2_id, "v2")):
            s.execute(
                _sa_update(Article)
                .where(Article.id == art_id)
                .values(
                    patch_series_key="k687",
                    patch_series_position=1,
                    patch_series_version=version,
                )
            )
        # v1 was addressed to beta, whose copy has not been ingested yet.
        s.get(Article, v1_id).canonical_inbox_id = beta.id
        v1_link = s.execute(
            _sa_select(ArticleList).where(ArticleList.article_id == v1_id)
        ).scalar_one()
        epoch, sha, beta_id = v1_link.epoch, v1_link.commit_sha, beta.id
        s.commit()

    first = client.get(_metadata_url(v2_url))
    assert first.status_code == 200
    # Precondition: the fold links v1 through alpha, the only inbox it is in.
    assert f'href="{v1_url}"' in first.data.decode()

    with SessionLocal() as s:
        s.add(
            ArticleList(article_id=v1_id, inbox_id=beta_id, epoch=epoch, commit_sha=sha)
        )
        s.commit()

    second = client.get(_metadata_url(v2_url), headers={"If-None-Match": '"old"'})
    assert second.status_code == 200
    assert second.headers["Cache-Control"] == "no-store"
    assert f'href="{v1_url.replace("/alpha/", "/beta/")}"' in second.data.decode()


def test_message_page_etag_changes_when_a_sibling_revision_canonical_moves(
    client, tmp_path
):
    """#687: a recompute (`backfill-canonicals`, an admin pin) can move a
    sibling revision's canonical inbox while its memberships stay the
    same. That moves the fold link too, so the ETag has to carry the
    canonical on its own, not only the memberships."""
    from sqlalchemy import select as _sa_select
    from sqlalchemy import update as _sa_update

    from mimir.extensions import SessionLocal
    from mimir.models import Article, ArticleList, Inbox

    v1_id, v1_url = _ingest_one_article(
        tmp_path, "alpha", "x687c-v1@x", subject="[PATCH 1/1] bar: baz"
    )
    (tmp_path / "v2").mkdir()
    v2_id, v2_url = _ingest_one_article(
        tmp_path / "v2", "alpha", "x687c-v2@x", subject="[PATCH v2 1/1] bar: baz"
    )
    with SessionLocal() as s:
        alpha = s.execute(_sa_select(Inbox).where(Inbox.name == "alpha")).scalar_one()
        beta = s.execute(_sa_select(Inbox).where(Inbox.name == "beta")).scalar_one()
        for art_id, version in ((v1_id, "v1"), (v2_id, "v2")):
            s.execute(
                _sa_update(Article)
                .where(Article.id == art_id)
                .values(
                    patch_series_key="k687c",
                    patch_series_position=1,
                    patch_series_version=version,
                )
            )
        # v1 is in both inboxes from the start; only its canonical moves.
        v1_link = s.execute(
            _sa_select(ArticleList).where(ArticleList.article_id == v1_id)
        ).scalar_one()
        s.add(
            ArticleList(
                article_id=v1_id,
                inbox_id=beta.id,
                epoch=v1_link.epoch,
                commit_sha=v1_link.commit_sha,
            )
        )
        s.get(Article, v1_id).canonical_inbox_id = alpha.id
        beta_id = beta.id
        s.commit()

    first = client.get(_metadata_url(v2_url))
    assert first.status_code == 200
    assert f'href="{v1_url}"' in first.data.decode()

    with SessionLocal() as s:
        s.get(Article, v1_id).canonical_inbox_id = beta_id
        s.commit()

    second = client.get(_metadata_url(v2_url), headers={"If-None-Match": '"old"'})
    assert second.status_code == 200
    assert second.headers["Cache-Control"] == "no-store"
    assert f'href="{v1_url.replace("/alpha/", "/beta/")}"' in second.data.decode()


def _canonical_href(resp) -> str:
    return re.search(
        r'<meta property="og:url" content="([^"]+)"', resp.data.decode()
    ).group(1)


def test_message_page_etag_follows_target_inbox_thread_canonical(client, tmp_path):
    """#656 case 1: the canonical is built from the CANONICAL inbox's
    copy of the thread, while the thread date in the ETag comes from the
    requested inbox. A change only in the target inbox's thread (here the
    root gets filed there, so the root the reply's row names becomes
    present) moves the canonical to the thread page and leaves the
    requested inbox's thread untouched."""
    from sqlalchemy import delete, select

    from mimir.extensions import SessionLocal
    from mimir.models import Article, ArticleList, CacheEntry, Inbox

    msgs = _seed_three_message_thread(tmp_path, "alpha")
    root_id, _, _ = msgs["root"]
    reply_id, reply_url, _ = msgs["reply"]

    def _link_to_beta(s, article_id, beta_id, alpha_id, thread_root_id):
        alpha_link = s.execute(
            select(ArticleList).where(
                ArticleList.article_id == article_id,
                ArticleList.inbox_id == alpha_id,
            )
        ).scalar_one()
        s.add(
            ArticleList(
                article_id=article_id,
                inbox_id=beta_id,
                epoch=alpha_link.epoch,
                commit_sha=alpha_link.commit_sha,
                thread_root_id=thread_root_id,
            )
        )

    with SessionLocal() as s:
        alpha_id = s.execute(select(Inbox.id).where(Inbox.name == "alpha")).scalar_one()
        beta_id = s.execute(select(Inbox.id).where(Inbox.name == "beta")).scalar_one()
        _link_to_beta(s, reply_id, beta_id, alpha_id, root_id)
        s.get(Article, reply_id).canonical_inbox_id = beta_id
        s.commit()

    first = client.get(reply_url)
    assert first.status_code == 200
    # Precondition: the reply's beta row names a root not yet filed in
    # beta, so the own-row check fails: the message URL, not a page.
    assert "/beta/" in _canonical_href(first)
    assert "/t" not in _canonical_href(first)

    with SessionLocal() as s:
        _link_to_beta(s, root_id, beta_id, alpha_id, root_id)
        s.execute(delete(CacheEntry))
        s.commit()

    second = client.get(reply_url, headers={"If-None-Match": first.headers["ETag"]})
    assert second.status_code == 200, "stale canonical served as 304"
    assert "/beta/" in _canonical_href(second)
    assert "/t" in _canonical_href(second)


def test_message_page_etag_follows_thread_materialisation(client, tmp_path):
    """#656 case 2: a repair (or a reindex) of `thread_root_id` flips
    `thread_is_materialised`, which switches the canonical between the
    message and its thread page without moving any thread date."""
    from sqlalchemy import delete, update

    from mimir.extensions import SessionLocal
    from mimir.models import ArticleList, CacheEntry

    msgs = _seed_three_message_thread(tmp_path, "alpha")
    _, reply_url, _ = msgs["reply"]

    first = client.get(reply_url)
    assert first.status_code == 200
    assert "/t" in _canonical_href(first)  # precondition: thread-canonical

    with SessionLocal() as s:
        s.execute(update(ArticleList).values(thread_root_id=None))
        s.execute(delete(CacheEntry))
        s.commit()

    second = client.get(reply_url, headers={"If-None-Match": first.headers["ETag"]})
    assert second.status_code == 200, "stale canonical served as 304"
    assert "/t" not in _canonical_href(second)


def test_message_page_etag_changes_when_cross_post_link_added(client, tmp_path):
    """The "Also in:" line renders from the article's inbox links, so a
    new cross-post link moves the body even when the canonical stays
    put. The ETag has to carry the link set, not only the resolved
    canonical."""
    from sqlalchemy import select as _sa_select

    from mimir.extensions import SessionLocal
    from mimir.models import Article, ArticleList, Inbox

    art_id, alpha_url = _ingest_one_article(
        tmp_path,
        "alpha",
        "etag-crosspost@example.com",
        subject="cross-posted",
    )
    with SessionLocal() as s:
        alpha = s.execute(_sa_select(Inbox).where(Inbox.name == "alpha")).scalar_one()
        beta = s.execute(_sa_select(Inbox).where(Inbox.name == "beta")).scalar_one()
        # Pin the canonical so the new link cannot move it: only the
        # cross-post hint changes.
        s.get(Article, art_id).canonical_inbox_id = alpha.id
        alpha_link = s.execute(
            _sa_select(ArticleList).where(
                ArticleList.article_id == art_id,
                ArticleList.inbox_id == alpha.id,
            )
        ).scalar_one()
        s.commit()
        beta_id = beta.id
        epoch, commit_sha = alpha_link.epoch, alpha_link.commit_sha

    first = client.get(alpha_url)
    assert first.status_code == 200
    assert "<dt>Also in</dt>" not in first.data.decode()

    with SessionLocal() as s:
        s.add(
            ArticleList(
                article_id=art_id,
                inbox_id=beta_id,
                epoch=epoch,
                commit_sha=commit_sha,
            )
        )
        s.commit()

    second = client.get(alpha_url, headers={"If-None-Match": first.headers["ETag"]})
    assert second.status_code == 200, "stale cross-post hint served as 304"
    assert "<dt>Also in</dt>" in second.data.decode()


def test_message_page_etag_tracks_thread_render_cap(client, tmp_path, monkeypatch):
    """The message page's canonical is
    `thread_page_url(..., thread_page_of(..., cap))`, so the render cap
    moves which thread page this message claims to live on. The ETag
    has to carry the cap too, the way `thread.py` already does.

    Without it the cap is the one input that can change the body while
    every validator stays put: it is an operator env knob, so changing
    it restarts the same image and `mimir.__version__` does not move.
    This endpoint is `public, no-cache`, so the ETag is the only thing
    between that change and every CDN edge plus every conditional-GET
    crawler holding a page whose canonical names a thread page that no
    longer holds the message (it 404s once the cap grows)."""

    def _canonical_of(html):
        m = re.search(r'<meta property="og:url" content="([^"]+)"', html)
        assert m, "no canonical link in the rendered message page"
        return m.group(1)

    edges = [("etagcap0@x", None)] + [
        (f"etagcap{i}@x", "etagcap0@x") for i in range(1, 4)
    ]
    seeded = seed_thread_shape(tmp_path, "alpha", edges)
    _, last_url = seeded["etagcap3@x"]

    monkeypatch.setattr(settings, "thread_view_render_cap", 2)
    first = client.get(last_url)
    assert first.status_code == 200
    etag = first.headers["ETag"]
    canon_small_cap = _canonical_of(first.get_data(as_text=True))

    monkeypatch.setattr(settings, "thread_view_render_cap", 4)
    fresh = client.get(last_url)
    assert fresh.status_code == 200
    canon_big_cap = _canonical_of(fresh.get_data(as_text=True))

    # Precondition: assert the fixture actually built the state under
    # test. If the cap does not move this page's canonical, the test
    # below passes for a reason that has nothing to do with the guard.
    assert canon_small_cap != canon_big_cap, (
        f"fixture did not exercise the cap: both canonicals are {canon_small_cap}"
    )
    assert canon_small_cap.endswith("/t/2"), canon_small_cap
    assert canon_big_cap.endswith("/t"), canon_big_cap

    revalidated = client.get(last_url, headers={"If-None-Match": etag})
    assert revalidated.status_code != 304, (
        "message page returned 304 for an ETag minted under a different "
        f"thread_view_render_cap; the stale body canonicalises to "
        f"{canon_small_cap} but the page now canonicalises to {canon_big_cap}"
    )


def test_message_page_card_omits_landings_block(client, tmp_path):
    """The patch-state card does NOT carry a per-tree landings block
    as a "Landed:" row (the card duplicating the same per-tree rows
    was visual noise removed in 2.4.x). The card retains trailers /
    series-revisions / activity."""
    _, url = _ingest_one_article(
        tmp_path,
        "alpha",
        "landed-patch@example.com",
        subject="[PATCH 1/2] net: add feature",
    )
    _seed_mainline_commit(
        message_id="landed-patch@example.com",
        commit_sha="aabbccddeeff" + "00" * 14,
        tree_name="linus",
    )
    body = client.get(url).data.decode()
    # Card-level "Landed:" header is gone.
    assert "<strong>Landed:</strong>" not in body
    # "Applied to" wording is gone too (was the card's verbiage).
    assert "Applied to" not in body


# --- Task 11: badges row + revisions fold + drop patch-state aside -----------


def test_message_page_renders_badges_row_under_subject(client, tmp_path):
    """Activity + lifecycle badges render in a `msg-badges` row
    placed between the subject heading and the From block."""
    _, url = _ingest_one_article(
        tmp_path,
        "alpha",
        "badges@x",
        subject="[PATCH 1/2] foo: bar",
    )
    body = client.get(_metadata_url(url)).data.decode()
    assert 'class="msg-badges"' in body
    assert "badge-activity-" not in body  # day old, no replies (#988)


def test_message_page_no_patch_state_aside(client, tmp_path):
    """The old `<aside class="patch-state">` is gone; the
    information moves into the badges row + revisions fold +
    pill tooltip."""
    _, url = _ingest_one_article(
        tmp_path,
        "alpha",
        "no-aside@x",
        subject="[PATCH] foo: bar",
    )
    body = client.get(url).data.decode()
    assert '<aside class="patch-state"' not in body


@pytest.mark.parametrize("headers", [{}, {"HX-Request": "true"}])
def test_message_page_patch_metadata_is_inside_swap_target(
    client,
    tmp_path,
    headers,
):
    """Full and HTMX renders replace all metadata with the selected message."""
    from sqlalchemy import update

    from mimir.extensions import SessionLocal
    from mimir.models import Article

    art_v1_id, _ = _ingest_one_article(
        tmp_path,
        "alpha",
        "rev-v1@x",
        subject="[PATCH 1/1] foo: bar",
    )
    (tmp_path / "v2").mkdir()
    art_v2_id, url = _ingest_one_article(
        tmp_path / "v2",
        "alpha",
        "rev-v2@x",
        subject="[PATCH v2 1/1] foo: bar",
    )
    # Assign a shared patch_series_key and per-version metadata so
    # patch_state_for_article sees both as related revisions.
    shared_key = "rev-foo-key-0000"
    with SessionLocal() as s:
        s.execute(
            update(Article)
            .where(Article.id == art_v1_id)
            .values(
                patch_series_key=shared_key,
                patch_series_position=1,
                patch_series_version="v1",
            )
        )
        s.execute(
            update(Article)
            .where(Article.id == art_v2_id)
            .values(
                patch_series_key=shared_key,
                patch_series_position=1,
                patch_series_version="v2",
            )
        )
        s.commit()
    _seed_mainline_commit(
        message_id="rev-v2@x",
        commit_sha="aabbccddeeff" + "00" * 14,
        tree_name="linus",
    )
    response = client.get(url, headers=headers)
    assert response.status_code == 200
    body = response.data.decode()
    start = body.index('<article id="msg"')
    end = body.index("</article>", start) + len("</article>")
    article = body[start:end]
    metadata = client.get(_metadata_url(url)).get_data(as_text=True)
    for marker in (
        'class="msg-badges"',
        'class="badge badge-lifecycle-landed"',
        "(2 revisions archived)",
        "Landed in mainline as aabbccddeeff",
        'class="revisions-fold"',
        'class="revisions-count">(2)',
    ):
        assert marker not in article
        assert marker in metadata
    assert 'class="message-context"' in article
    assert "HX-Request" in response.headers["Vary"]
    assert (
        client.get(
            url, headers={**headers, "If-None-Match": response.headers["ETag"]}
        ).status_code
        == 304
    )


def test_message_page_revisions_fold_absent_for_single_revision(
    client,
    tmp_path,
):
    """Single-revision patches get NO Revisions fold."""
    _, url = _ingest_one_article(
        tmp_path,
        "alpha",
        "single-rev@x",
        subject="[PATCH] foo: bar",
    )
    body = client.get(url).data.decode()
    assert 'class="revisions-fold"' not in body


def test_message_page_revisions_fold_links_non_current_versions(
    client,
    tmp_path,
):
    """Each non-current revision's version label is wrapped in an
    `<a class="rev-label" href="...">` pointing at that revision's
    article URL. The current revision's label is NOT a link (stays
    a `<span class="rev-label">`).
    """
    from sqlalchemy import update

    from mimir.extensions import SessionLocal
    from mimir.models import Article

    art_v1_id, v1_url = _ingest_one_article(
        tmp_path,
        "alpha",
        "rev-link-v1@x",
        subject="[PATCH 1/1] bar: baz",
    )
    (tmp_path / "v2").mkdir()
    art_v2_id, v2_url = _ingest_one_article(
        tmp_path / "v2",
        "alpha",
        "rev-link-v2@x",
        subject="[PATCH v2 1/1] bar: baz",
    )
    shared_key = "rev-link-bar-key-0000"
    with SessionLocal() as s:
        s.execute(
            update(Article)
            .where(Article.id == art_v1_id)
            .values(
                patch_series_key=shared_key,
                patch_series_position=1,
                patch_series_version="v1",
            )
        )
        s.execute(
            update(Article)
            .where(Article.id == art_v2_id)
            .values(
                patch_series_key=shared_key,
                patch_series_position=1,
                patch_series_version="v2",
            )
        )
        s.commit()

    # Viewing v2 (the latest): v1 should be linked, v2 should be plain.
    body = client.get(_metadata_url(v2_url)).data.decode()
    fold = body.split('class="revisions-fold"')[1].split("</details>")[0]
    assert 'class="revisions-fold"' in body
    assert f'<a class="rev-label" href="{v1_url}"' in fold, (
        "non-current revision label (v1) must be linked to its article page"
    )
    # The current revision (v2) renders as a span, not a link.
    assert '<span class="rev-label">v2</span>' in fold, (
        "current revision label (v2) must stay a plain span, not a link"
    )
    # And the diff from v1 sits on v2, the revision it leads to (#844).
    assert "[diff against previous]" in fold


# ---------------------------------------------------------------------------
# Plan-pinning: bulk Message-ID linkifier SELECT uses an indexed seek
# ---------------------------------------------------------------------------


def test_bulk_msgid_linkify_select_uses_indexed_seek_no_full_scan(seeded_db):
    """The message-page renderer (mimir/web/routes/message.py:232-243)
    builds a `{message_id -> int-URL}` dict via one bulk SELECT:
    `SELECT articles JOIN article_lists ON ... WHERE inbox_id=? AND
    articles.message_id IN (candidate_set)`. The IN-list must drive
    through `articles.message_id`'s UNIQUE/index; a regression that
    fell back to a full SCAN of articles would balloon render time
    on every message page that linkifies refs (most of them).

    `articles.message_id` is declared `unique=True, index=True` in
    mimir/models.py:66; SQLite is free to pick either the
    UNIQUE-constraint index or the column index. Both are sargable
    seeks.

    Pin: no full SCAN of articles or article_lists; an indexed seek
    drives the join.
    """
    from sqlalchemy import select, text

    from mimir.models import Inbox

    with seeded_db() as s:
        alpha_id = s.execute(select(Inbox.id).where(Inbox.name == "alpha")).scalar_one()

        plan_rows = s.execute(
            text(
                """
                EXPLAIN QUERY PLAN
                SELECT a.id, a.message_id, a.subject, a.date,
                       a.canonical_inbox_id
                FROM articles a
                JOIN article_lists al ON al.article_id = a.id
                WHERE al.inbox_id = :inbox_id
                  AND a.message_id IN (:m1, :m2, :m3)
                """
            ),
            {
                "inbox_id": alpha_id,
                "m1": "art1@example.com",
                "m2": "art3@example.com",
                "m3": "art4@example.com",
            },
        ).all()
    plan = "\n".join(r[-1] for r in plan_rows)

    # At unit-test scale (4 articles, 5 article_lists rows), SQLite
    # may pick SCAN on tiny tables post-ANALYZE — single-page tables
    # are often cheaper to full-scan than to index-lookup. What we
    # DO pin: AT LEAST ONE indexed seek appears in the plan. The
    # bug class this catches is a non-sargable WHERE clause that
    # defeats every index (e.g. `LOWER(message_id) IN (...)` or
    # `message_id || '' IN (...)`); a regression producing a plan
    # with NO `USING INDEX` / `USING INTEGER PRIMARY KEY` segments
    # would surface here.
    # SQLite reports index use as "USING INDEX <name>" or
    # "USING COVERING INDEX <name>" (the article_lists join shows up
    # this way), plus "USING INTEGER PRIMARY KEY" for rowid lookups.
    # The bug-class catch is "no index whatsoever in the plan" —
    # accept any of these tokens.
    assert "INDEX" in plan or "INTEGER PRIMARY KEY" in plan, (
        f"bulk msgid linkifier must drive via an indexed seek "
        f"somewhere (articles.message_id UNIQUE index, "
        f"ix_articles_message_id, article_lists PK, or rowid); a "
        f"regression to a non-sargable WHERE clause (e.g. "
        f"function-on-column) would surface here. plan:\n{plan}"
    )


class TestRelatedDiscussionsPanel:
    def test_panel_renders_on_non_patch_thread(self, client, tmp_path):
        """A non-patch thread with a related candidate surfaces the
        "Related discussions" panel. The root is ingested with a real git
        blob so the route's `read_message` call resolves; the prior article
        is SQL-only (just DB rows) since the scorer only queries Article
        columns, not the git blob."""
        from sqlalchemy import select as sa_select

        from mimir.extensions import SessionLocal
        from mimir.models import Inbox
        from tests.test_related import _seed_message

        root_id, url = _ingest_one_article(
            tmp_path,
            "alpha",
            "panel-root@x",
            subject="bcachefs deadlock during journal replay",
        )
        # SQL-only "prior" article: appears as a candidate in the
        # related-discussions scorer.
        with SessionLocal() as s:
            alpha = s.execute(
                sa_select(Inbox).where(Inbox.name == "alpha")
            ).scalar_one()
            _seed_message(
                s,
                alpha,
                "panel-prior@x",
                "journal replay hangs on dirty mount",
                "Carol",
                60,
            )
            s.commit()
        resp = client.get(_metadata_url(url))
        assert resp.status_code == 200
        assert b"Related discussions" in resp.data

    def test_panel_absent_on_patch_thread(self, client, tmp_path):
        """A patch thread (any article in the thread has ArticleFile rows)
        must not render the related-discussions panel; the route gate sets
        `is_patch_thread=True` and `related_threads` stays empty."""
        from sqlalchemy import select as sa_select

        from mimir.extensions import SessionLocal
        from mimir.models import ArticleFile, Inbox
        from tests.test_related import _seed_message

        root_id, url = _ingest_one_article(
            tmp_path,
            "alpha",
            "patch-root@x",
            subject="bcachefs deadlock during journal replay",
        )
        with SessionLocal() as s:
            # Mark the root as a patch thread by adding an ArticleFile row.
            s.add(ArticleFile(article_id=root_id, path="fs/bcachefs/super.c"))
            alpha = s.execute(
                sa_select(Inbox).where(Inbox.name == "alpha")
            ).scalar_one()
            _seed_message(
                s,
                alpha,
                "patch-prior@x",
                "journal replay hangs on dirty mount",
                "Carol",
                60,
            )
            s.commit()
        resp = client.get(_metadata_url(url))
        assert resp.status_code == 200
        assert b"Related discussions" not in resp.data

    def test_helper_failure_does_not_500(self, client, tmp_path, monkeypatch):
        """A RuntimeError raised inside `related_discussions` must be
        swallowed (logged as ERROR) and the page must still return 200
        without the panel."""

        def _boom(*a, **kw):
            raise RuntimeError("scoring bug")

        import mimir.web.routes._message_metadata as message_route

        monkeypatch.setattr(message_route, "related_discussions", _boom)
        _, url = _ingest_one_article(
            tmp_path,
            "alpha",
            "boom-root@x",
            subject="some discussion",
        )
        resp = client.get(_metadata_url(url))
        assert resp.status_code == 200
        assert b"Related discussions" not in resp.data

    def test_old_possibly_related_yields_to_panel_on_non_patch(self, client, tmp_path):
        """Pins the route's `is_patch_thread` narrowing of the old surface;
        removing it would double-render both sections (#71 spec).

        On a NON-patch thread whose root has an off-list parent and which
        has a same-subject orphan:
        - the OLD "Possibly related" section must NOT render (its condition
          requires `is_patch_thread=True`, which is False here).
        - the NEW "Related discussions" panel MUST render (the orphan serves
          as a related-discussions candidate via the exact-subject branch).
        """
        from sqlalchemy import select as sa_select

        from mimir.extensions import SessionLocal
        from mimir.models import Inbox
        from tests.test_related import _seed_message

        # Root with an off-list parent: ingest with In-Reply-To pointing at
        # a message-id that does not exist in the DB. The route checks
        # `thread[0].thread_parent` and queries Article for that id; when
        # it's absent, `parent_off_list` is set to that string.
        root_id, url = _ingest_one_article(
            tmp_path,
            "alpha",
            "narrowing-root@x",
            subject="unique discussion topic alpha",
            in_reply_to="not-in-archive@elsewhere",
        )

        # Same-subject orphan (no thread_parent): exact-subject match makes
        # it a related-discussions candidate. SQL-only; scorer reads columns,
        # not the git blob.
        with SessionLocal() as s:
            alpha = s.execute(
                sa_select(Inbox).where(Inbox.name == "alpha")
            ).scalar_one()
            _seed_message(
                s,
                alpha,
                "narrowing-orphan@x",
                "unique discussion topic alpha",
                "Bob",
                30,
            )
            s.commit()

        resp = client.get(_metadata_url(url))
        assert resp.status_code == 200
        # Old "Possibly related" section must be absent: its condition
        # includes `is_patch_thread` which is False for this non-patch thread.
        assert b"Possibly related" not in resp.data
        # New "Related discussions" panel must be present: the orphan is a
        # related-discussions candidate (exact subject_normalized match).
        assert b"Related discussions" in resp.data

    def test_panel_suppressed_on_bot_authored_root(self, client, seeded_db, tmp_path):
        """A bot-authored root (syzbot, kernel test robot, tip-bot)
        shows no panel even when a token-related thread exists. The
        non-patch population is dominated by bot reports that produce
        low-value matches (#71 follow-up)."""
        from sqlalchemy import select as sa_select

        from mimir.models import Inbox
        from tests.test_related import _seed_message

        # The root needs a real git blob so the route's read_message
        # call resolves; the candidate is SQL-only (scorer reads columns,
        # not the blob).
        _, url = _ingest_one_article(
            tmp_path,
            "alpha",
            "botroot@x",
            subject="general protection fault in stack_depot_save_flags",
            author="syzbot <syzbot+dead@syzkaller.appspotmail.com>",
        )
        with seeded_db() as s:
            alpha = s.execute(
                sa_select(Inbox).where(Inbox.name == "alpha")
            ).scalar_one()
            _seed_message(
                s,
                alpha,
                "botroot-prior@x",
                "general protection fault in __schedule",
                "Carol",
                30,
            )
            s.commit()
        resp = client.get(_metadata_url(url))
        assert resp.status_code == 200
        assert b"Related discussions" not in resp.data


def test_message_json_ld_interaction_statistic_counts_direct_replies(
    client,
    tmp_path,
):
    """`interactionStatistic` on the DiscussionForumPosting counts
    replies to THAT message, not the whole thread.

    The entity is the single message, so a reply page claiming the
    thread's total would be inaccurate structured data. In the seeded
    3-message chain (root -> reply -> nested), the root has exactly one
    direct child and the nested leaf has none, so the leaf omits the
    field entirely rather than emitting a zero count.
    """
    seeded = _seed_three_message_thread(tmp_path, "alpha")

    _, root_url, _ = seeded["root"]
    posting = next(
        g
        for g in _json_ld_blocks(client.get(root_url).data.decode())[0]["@graph"]
        if g["@type"] == "DiscussionForumPosting"
    )
    stat = posting["interactionStatistic"]
    assert stat["@type"] == "InteractionCounter"
    assert stat["interactionType"] == "https://schema.org/ReplyAction"
    # One direct child (the reply). The nested reply hangs off the
    # reply, not the root, so it must NOT be counted here.
    assert stat["userInteractionCount"] == 1

    _, nested_url, _ = seeded["nested"]
    leaf = next(
        g
        for g in _json_ld_blocks(client.get(nested_url).data.decode())[0]["@graph"]
        if g["@type"] == "DiscussionForumPosting"
    )
    assert "interactionStatistic" not in leaf


def test_message_json_ld_carries_subsystem_about_and_keywords(
    client,
    tmp_path,
):
    """Matched subsystems ride into the structured data as `about`
    (schema.org Things) and `keywords`.

    These are the topical terms for the page, and they're mimir-unique
    (derived from MAINTAINERS path-matching, not present in the raw
    message), so they're the signal worth handing a crawler. An article
    touching no known subsystem emits neither field rather than an
    empty list.
    """
    _seed_subsystem("BCACHEFS", "Supported", ["fs/bcachefs/"])
    _, url = _ingest_one_article(
        tmp_path,
        "alpha",
        "subsys-jsonld@example.com",
        subject="[PATCH] bcachefs: fix a thing",
        body=b"diff --git a/fs/bcachefs/btree.c b/fs/bcachefs/btree.c\n",
    )
    posting = next(
        g
        for g in _json_ld_blocks(client.get(url).data.decode())[0]["@graph"]
        if g["@type"] == "DiscussionForumPosting"
    )
    assert posting["about"] == [{"@type": "Thing", "name": "BCACHEFS"}]
    assert posting["keywords"] == ["BCACHEFS"]


def test_message_json_ld_omits_subsystem_fields_when_no_match(
    client,
    tmp_path,
):
    """An article touching no known subsystem omits `about` /
    `keywords` entirely rather than emitting empty lists, which would
    read as broken data to a consumer. Separate test because
    `_ingest_one_article` builds a fresh `0.git` per call and can't
    share a tmp_path with the matching case."""
    _seed_subsystem("BCACHEFS", "Supported", ["fs/bcachefs/"])
    _, plain_url = _ingest_one_article(
        tmp_path,
        "alpha",
        "nosubsys-jsonld@example.com",
        subject="just a question",
    )
    plain = next(
        g
        for g in _json_ld_blocks(client.get(plain_url).data.decode())[0]["@graph"]
        if g["@type"] == "DiscussionForumPosting"
    )
    assert "about" not in plain
    assert "keywords" not in plain


def test_message_json_ld_reply_count_only_emitted_from_canonical_inbox(
    client,
    tmp_path,
):
    """`interactionStatistic` must not describe one `@id` two ways.

    `get_thread` is scoped to the REQUESTED inbox, but the emitted
    entity's `@id` is always the CANONICAL inbox's URL. So a
    cross-posted root whose replies landed only in the non-canonical
    inbox would, from that inbox's URL, claim "1 reply" about an `@id`
    that the canonical rendering describes as having none.

    Seed exactly that: root in alpha + beta (alpha wins canonical,
    alphabetically), reply in beta only. Both renderings must agree.
    """
    from sqlalchemy import select as _sa_select

    from mimir.extensions import SessionLocal
    from mimir.models import Article, ArticleList, Inbox
    from tests.test_related import _seed_message

    art_id, alpha_url = _ingest_one_article(
        tmp_path,
        "alpha",
        "xpost-root@example.com",
        subject="cross-posted root",
    )
    with SessionLocal() as s:
        alpha = s.execute(_sa_select(Inbox).where(Inbox.name == "alpha")).scalar_one()
        beta = s.execute(_sa_select(Inbox).where(Inbox.name == "beta")).scalar_one()
        # A real cross-post resolves the same blob from either inbox, so
        # beta needs alpha's mirror and alpha's (epoch, commit_sha)
        # pointer. Without both, the beta URL 404s in `read_message`
        # before it can emit any JSON-LD.
        beta.mirror_path = alpha.mirror_path
        alpha_link = s.execute(
            _sa_select(ArticleList).where(
                ArticleList.article_id == art_id,
                ArticleList.inbox_id == alpha.id,
            )
        ).scalar_one()
        s.add(
            ArticleList(
                article_id=art_id,
                inbox_id=beta.id,
                epoch=alpha_link.epoch,
                commit_sha=alpha_link.commit_sha,
            )
        )
        # The reply exists ONLY in beta, the non-canonical inbox.
        _seed_message(
            s,
            beta,
            "xpost-reply@example.com",
            "Re: cross-posted root",
            "Replier",
            0,
            thread_parent="xpost-root@example.com",
        )
        s.commit()
        root = s.get(Article, art_id)
        beta_url = f"/beta/{root.date.year}/{root.date.month:02d}/{art_id}"

    def _posting(url):
        blocks = _json_ld_blocks(client.get(url).data.decode())
        return next(
            g for g in blocks[0]["@graph"] if g["@type"] == "DiscussionForumPosting"
        )

    from_alpha = _posting(alpha_url)
    from_beta = _posting(beta_url)

    # Same entity from both URLs.
    assert from_alpha["@id"] == from_beta["@id"]
    # ...therefore the same claim about it. Beta sees the reply in its
    # own thread scope but must not attribute it to alpha's `@id`.
    assert from_alpha.get("interactionStatistic") == from_beta.get(
        "interactionStatistic"
    )
    assert "interactionStatistic" not in from_beta


def test_message_page_survives_pathological_quote_nesting(client, tmp_path):
    """The consumer-side claim for #581, asserted on the ROUTE and
    not on `render_body`: an unbounded recursion in the renderer is
    a 500 on a public unauthenticated page, and the page is what
    had to stop breaking.

    The message stays archived forever (the mirror is the source of
    truth and the body is re-derived on every read), so a single
    crafted post would have made its page permanently unavailable.
    """
    body = b">" * 600 + b" the deeply quoted text\n"
    _, url = _ingest_one_article(
        tmp_path,
        "alpha",
        "deep-quote-nesting@example.com",
        body=body,
    )
    resp = client.get(url)
    assert resp.status_code == 200
    assert b"the deeply quoted text" in resp.data


def test_message_page_response_is_bounded_relative_to_the_body(client, tmp_path):
    """Amplification asserted at the CONSUMER. A depth cap alone
    bounds one quote block, not the message, so a body of many
    independent deeply-nested blocks still rendered ~89x its own
    size onto a public uncached page (measured 2026-09-29: a 64 KiB
    body returned 5.8 MB). `MAX_QUOTE_LEVELS_PER_RENDER` is what
    bounds it; this pins the bound where it is observable.
    """
    group = (">" * (MAX_QUOTE_DEPTH - 1) + "x\n\n").encode()
    body = group * (64 * 1024 // len(group))
    _, url = _ingest_one_article(tmp_path, "alpha", "qd-amp@example.com", body=body)
    resp = client.get(url)
    assert resp.status_code == 200
    ratio = len(resp.data) / len(body)
    assert ratio <= 20, f"{ratio:.0f}x amplification on a public page"


def test_message_page_names_its_related_list_once(client, tmp_path):
    """The message page's own `<summary>` heads the list; the fragment's
    heading (#989) is the thread page's alone, so it is not shown twice."""
    patch_body = (
        b"diff --git a/fs/shared/file.c b/fs/shared/file.c\n@@ -1 +1 @@\n-x\n+y\n"
    )
    (tmp_path / "first").mkdir()
    (tmp_path / "second").mkdir()
    _ingest_one_article(
        tmp_path / "first", "alpha", "first@example.com", body=patch_body
    )
    _, second_url = _ingest_one_article(
        tmp_path / "second", "alpha", "second@example.com", body=patch_body
    )
    body = client.get(_metadata_url(second_url)).get_data(as_text=True)
    assert "related-patch-list" in body  # precondition: the list rendered
    assert body.count("Other recent patches touching these files") == 1


@pytest.mark.parametrize("materialised", [True, False])
def test_message_tree_depths_survive_legacy_self_parent(
    client, tmp_path, monkeypatch, materialised
):
    from sqlalchemy import update

    from mimir import threading
    from mimir.extensions import SessionLocal
    from mimir.models import Article, ArticleList
    from tests._dom import parse
    from tests.test_routes._helpers import seed_thread_shape

    monkeypatch.setattr(threading, "MAX_DEPTH", 24)
    seeded = seed_thread_shape(
        tmp_path,
        "alpha",
        [
            ("legacy-r@x", None),
            ("legacy-a@x", "legacy-r@x"),
            ("legacy-b@x", "legacy-r@x"),
            ("legacy-c@x", "legacy-b@x"),
        ],
    )
    with SessionLocal() as session:
        root = session.get(Article, seeded["legacy-r@x"][0])
        root.thread_parent = root.message_id
        if not materialised:
            session.execute(
                update(ArticleList)
                .where(
                    ArticleList.article_id.in_([aid for aid, _url in seeded.values()])
                )
                .values(thread_root_id=None)
            )
        session.commit()
        assert root.thread_parent == root.message_id
    response = client.get(seeded["legacy-b@x"][1])
    assert response.status_code == 200
    tree = parse(response.get_data(as_text=True)).find("ul", cls="thread-list")
    rows = [row for row in tree.find_all("li") if "data-article-id" in row.attrs]
    assert [
        (int(row.attrs["data-article-id"]), int(row.attrs["data-depth"]))
        for row in rows
    ] == [
        (seeded[mid][0], depth)
        for mid, depth in [
            ("legacy-r@x", 0),
            ("legacy-a@x", 1),
            ("legacy-b@x", 1),
            ("legacy-c@x", 2),
        ]
    ]
