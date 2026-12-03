"""#989: the thread page's tabs, Patches index and per-patch revisions."""

from datetime import UTC, datetime

import pytest

from tests._dom import parse


@pytest.mark.parametrize("child_patch", [False, True])
@pytest.mark.parametrize("fallback", [False, True])
def test_patch_tabs_count_and_index_only_patches_besides_the_root(
    client, tmp_path, child_patch, fallback
):
    from mimir.extensions import SessionLocal
    from mimir.models import Article, ArticleList
    from mimir.patch_state import message_kind
    from tests.test_routes._helpers import seed_thread_shape

    seeded = seed_thread_shape(
        tmp_path,
        "alpha",
        [("root@x", None), ("child@x", "root@x"), ("review@x", "root@x")],
    )
    with SessionLocal() as session:
        root = session.get(Article, seeded["root@x"][0])
        root.subject = "[PATCH] standalone root"
        child = session.get(Article, seeded["child@x"][0])
        child.subject = "[PATCH] additional patch" if child_patch else "Review"
        assert message_kind(root) == "patch"
        assert message_kind(child) == ("patch" if child_patch else "reply")
        assert root.id != child.id
        if fallback:
            from sqlalchemy import update

            session.execute(
                update(ArticleList)
                .where(ArticleList.article_id == seeded["review@x"][0])
                .values(thread_root_id=None)
            )
        session.commit()
    response = client.get(seeded["root@x"][1] + "/t")
    assert response.status_code == 200
    page = parse(response.get_data(as_text=True))
    assert len(page.find_all("article", cls="thread-message")) == 3
    assert len(page.find_all(cls="thread-tabs")) == int(child_patch)
    index = page.find_all("li", **{"data-patch": str(seeded["root@x"][0])})
    assert index == []
    if child_patch:
        assert page.find("button", **{"data-tab": "patches"}).text() == "Patches 1"
        assert len(page.find_all("li", **{"data-patch": str(child.id)})) == 1
    for mid in ("root@x", "review@x"):
        message = client.get(seeded[mid][1])
        assert message.status_code == 200
        tree = parse(message.get_data(as_text=True)).find(cls="thread-context")
        assert len(tree.find_all("li", **{"data-article-id": str(seeded[mid][0])})) == 1


def _seed_tab_pages(tmp_path):
    """Four pages at cap 2: root/reply, replies, patches, replies."""
    from mimir.extensions import SessionLocal
    from mimir.models import Article
    from tests.test_routes._helpers import seed_thread_shape

    mids = ["root@x", "r0@x", "r1@x", "r2@x", "p1@x", "p2@x", "r3@x", "r4@x"]
    seeded = seed_thread_shape(
        tmp_path,
        "alpha",
        [(mid, None if i == 0 else "root@x") for i, mid in enumerate(mids)],
    )
    with SessionLocal() as session:
        for position, mid in enumerate(("p1@x", "p2@x"), 1):
            article = session.get(Article, seeded[mid][0])
            article.subject = f"[PATCH v1 {position}/2] part {position}"
            article.patch_series_key = "f" * 40
            article.patch_series_version = "v1"
            article.patch_series_position = position
        session.commit()
    return seeded


@pytest.mark.parametrize("fallback", [False, True])
@pytest.mark.parametrize("tied_dates", [False, True])
def test_empty_tabs_link_to_the_first_later_page_with_visible_content(
    client, tmp_path, monkeypatch, fallback, tied_dates
):
    from mimir.config import settings
    from mimir.extensions import SessionLocal
    from mimir.models import Article, ArticleList

    monkeypatch.setattr(settings, "thread_view_render_cap", 2)
    seeded = _seed_tab_pages(tmp_path)
    if tied_dates:
        from sqlalchemy import update

        with SessionLocal() as session:
            session.execute(
                update(Article)
                .where(Article.id.in_([aid for aid, _ in seeded.values()]))
                .values(date=datetime(2024, 1, 5, tzinfo=UTC))
            )
            session.commit()
    if fallback:
        from sqlalchemy import update

        with SessionLocal() as session:
            session.execute(
                update(ArticleList)
                .where(ArticleList.article_id == seeded["r4@x"][0])
                .values(thread_root_id=None)
            )
            session.commit()
    base = seeded["root@x"][1] + "/t"
    for number, next_discussion, next_patches in (
        (1, 2, 3),
        (2, 4, 3),
        (3, 4, None),
        (4, None, None),
    ):
        for headers in ({}, {"HX-Request": "true"}):
            url = base if number == 1 else f"{base}/{number}"
            response = client.get(url, headers=headers)
            assert response.status_code == 200
            page = parse(response.get_data(as_text=True))
            assert len(page.find_all("article", cls="thread-message")) == 2
            boundaries = page.find_all(cls="thread-more")
            assert len(boundaries) == int(number < 4)
            for tab, target_page in (
                ("discussion", next_discussion),
                ("patches", next_patches),
            ):
                href = (
                    boundaries[0].attrs.get(f"data-next-{tab}") if boundaries else None
                )
                assert href == (f"{base}/{target_page}#{tab}" if target_page else None)
                if href:
                    target = client.get(href.partition("#")[0])
                    assert target.status_code == 200
                    target_dom = parse(target.get_data(as_text=True))
                    cards = target_dom.find_all("article", cls="thread-message")
                    assert any(
                        "data-root" not in card.attrs
                        and (card.attrs["data-kind"] == "patch") == (tab == "patches")
                        for card in cards
                    )
                    assert (
                        target_dom.find("link", rel="canonical")
                        .attrs["href"]
                        .endswith(f"{base}/{target_page}")
                    )


@pytest.mark.parametrize("hx", [False, True])
@pytest.mark.parametrize("fallback", [False, True])
def test_off_page_kind_change_revalidates_the_next_kind_link(
    client, tmp_path, monkeypatch, hx, fallback
):
    from mimir.config import settings
    from mimir.extensions import SessionLocal
    from mimir.models import Article, ArticleList

    monkeypatch.setattr(settings, "thread_view_render_cap", 2)
    seeded = _seed_tab_pages(tmp_path)
    if fallback:
        from sqlalchemy import update

        with SessionLocal() as session:
            session.execute(
                update(ArticleList)
                .where(ArticleList.article_id == seeded["r4@x"][0])
                .values(thread_root_id=None)
            )
            session.commit()
    base = seeded["root@x"][1] + "/t"
    headers = {"HX-Request": "true"} if hx else {}
    before = client.get(base + "/2", headers=headers)
    assert before.status_code == 200
    before_dom = parse(before.get_data(as_text=True))
    assert before_dom.find(cls="thread-more").attrs["data-next-discussion"] == (
        base + "/4#discussion"
    )
    headers["If-None-Match"] = before.headers["ETag"]
    assert client.get(base + "/2", headers=headers).status_code == 304
    with SessionLocal() as session:
        patch = session.get(Article, seeded["p1@x"][0])
        patch.patch_series_key = patch.patch_series_position = None
        session.commit()
    after = client.get(base + "/2", headers=headers)
    assert after.status_code == 200
    assert after.headers["ETag"] != before.headers["ETag"]
    assert (
        parse(after.get_data(as_text=True))
        .find(cls="thread-more")
        .attrs["data-next-discussion"]
        == base + "/3#discussion"
    )


def test_next_discussion_page_can_contain_a_nested_cover(client, tmp_path, monkeypatch):
    from mimir.config import settings
    from mimir.extensions import SessionLocal
    from mimir.models import Article
    from mimir.patch_state import message_kind

    monkeypatch.setattr(settings, "thread_view_render_cap", 2)
    seeded = _seed_tab_pages(tmp_path)
    with SessionLocal() as session:
        for mid, position in (("r3@x", 0), ("r4@x", 1)):
            article = session.get(Article, seeded[mid][0])
            article.subject = f"[PATCH {position}/2] nested posting"
            article.patch_series_key = "e" * 40
            article.patch_series_version = "v1"
            article.patch_series_position = position
            assert message_kind(article) == ("cover" if position == 0 else "patch")
        session.commit()
    base = seeded["root@x"][1] + "/t"
    page = parse(client.get(base + "/3").get_data(as_text=True))
    assert (
        page.find(cls="thread-more").attrs["data-next-discussion"]
        == base + "/4#discussion"
    )
    target = parse(client.get(base + "/4").get_data(as_text=True))
    assert [
        c.attrs["data-kind"] for c in target.find_all("article", cls="thread-message")
    ] == ["cover", "patch"]


def test_thread_rows_share_the_page_order_and_the_page_rank(client, tmp_path):
    """`thread_rows` is read in the page's own order, so a message's index
    in it gives the page that renders it. That must equal `thread_page_of`,
    the rule every canonical uses, including for dateless, tied and
    out-of-order dates."""
    from sqlalchemy import select, update

    from mimir.extensions import SessionLocal
    from mimir.models import Article, Inbox
    from mimir.threading import thread_by_root_id, thread_page_of, thread_rows
    from tests.test_routes._helpers import seed_thread_shape

    edges = [("r@x", None)] + [(f"m{i}@x", "r@x") for i in range(7)]
    seeded = seed_thread_shape(tmp_path, "alpha", edges)
    root_id = seeded["r@x"][0]
    tie = datetime(2024, 1, 5, tzinfo=UTC)
    with SessionLocal() as s:
        dates = {
            "m1@x": None,
            "m2@x": tie,
            "m3@x": tie,
            "m4@x": tie,
            "m5@x": datetime(2000, 1, 1, tzinfo=UTC),  # older than the root
        }
        for mid, when in dates.items():
            s.execute(
                update(Article).where(Article.id == seeded[mid][0]).values(date=when)
            )
        s.commit()
        alpha = s.scalar(select(Inbox).where(Inbox.name == "alpha"))
        rows = thread_rows(s, alpha, root_id)
        nodes = thread_by_root_id(s, alpha, root_id)
        cap = 3
        pages = {r.id: i // cap + 1 for i, r in enumerate(rows)}
        ranked = {
            r.id: thread_page_of(s, alpha.id, root_id, s.get(Article, r.id), cap)
            for r in rows
        }
    assert [r.id for r in rows] == [n.id for n in nodes]
    assert rows[0].id == root_id
    assert max(pages.values()) == 3  # precondition: more than one page
    assert pages == ranked


def test_a_reprocessed_patch_row_moves_the_thread_etag(client, tmp_path):
    """A `backfill-patch-series --reprocess` can clear a row's series key
    and position, which turns a patch into a reply for the tabs and the
    Patches index, without adding a message to the thread. The root here
    is prose, so `render_state_tag` covers none of it: only the patch-rows
    digest in the ETag can see the change."""
    from sqlalchemy import update

    from mimir.extensions import SessionLocal
    from mimir.models import Article
    from tests.test_routes._helpers import seed_thread_shape

    seeded = seed_thread_shape(
        tmp_path, "alpha", [("q@x", None), ("fix@x", "q@x"), ("ack@x", "fix@x")]
    )
    fix_id = seeded["fix@x"][0]
    url = seeded["q@x"][1] + "/t"
    with SessionLocal() as s:
        fix = s.get(Article, fix_id)
        fix.subject = "[PATCH 1/2] foo: fix the thing"
        fix.patch_series_key = "k" * 40
        fix.patch_series_position = 1
        s.commit()
    before = client.get(url)
    assert before.status_code == 200
    with SessionLocal() as s:
        s.execute(
            update(Article)
            .where(Article.id == fix_id)
            .values(patch_series_key=None, patch_series_position=None)
        )
        s.commit()
    after = client.get(url)
    assert after.status_code == 200
    assert after.headers["ETag"] != before.headers["ETag"]


def _seed_series_thread(tmp_path):
    """A cover letter, two patches of its posting and one reply. Returns
    `seed_thread_shape`'s map plus each message's expected kind."""
    from mimir.extensions import SessionLocal
    from mimir.models import Article
    from tests.test_routes._helpers import seed_thread_shape

    seeded = seed_thread_shape(
        tmp_path,
        "alpha",
        [
            ("cov@x", None),
            ("p1@x", "cov@x"),
            ("p2@x", "cov@x"),
            ("rev@x", "p1@x"),
        ],
    )
    series = {
        "cov@x": ("[PATCH v2 0/2] foo: do the thing", 0),
        "p1@x": ("[PATCH v2 1/2] foo: first", 1),
        "p2@x": ("[PATCH v2 2/2] foo: second", 2),
    }
    with SessionLocal() as s:
        for mid, (subject, position) in series.items():
            a = s.get(Article, seeded[mid][0])
            a.subject = subject
            a.patch_series_key = "t" * 40
            a.patch_series_version = "v2"
            a.patch_series_position = position
        s.commit()
    kinds = {"cov@x": "cover", "p1@x": "patch", "p2@x": "patch", "rev@x": "reply"}
    return seeded, kinds


def _articles(html: str) -> dict[int, str]:
    """`article id -> its opening <article> tag` for each message rendered."""
    import re

    return {
        int(m.group(1)): m.group(0)
        for m in re.finditer(r'<article class="thread-message" id="m(\d+)"[^>]*>', html)
    }


def test_every_message_is_rendered_and_carries_its_kind(client, tmp_path):
    """Tabs are display only: the page still renders every message, so the
    canonical invariant holds (each message is on the page its canonical
    names). Each carries its kind for the script, and the root says so."""
    seeded, kinds = _seed_series_thread(tmp_path)
    html = client.get(seeded["cov@x"][1] + "/t").get_data(as_text=True)
    tags = _articles(html)
    assert set(tags) == {aid for aid, _ in seeded.values()}
    for mid, (aid, _url) in seeded.items():
        assert f'data-kind="{kinds[mid]}"' in tags[aid], (mid, tags[aid])
    assert [aid for aid, tag in tags.items() if "data-root" in tag] == [
        seeded["cov@x"][0]
    ]


def test_the_tablist_counts_the_whole_thread_and_starts_hidden(client, tmp_path):
    """Whole-thread counts, as the issue counts them: replies, patches and
    everything (the cover is in neither of the first two). `hidden` until
    the script runs, so without JS the reader sees every message and no
    inert buttons. The reply count lets the script open on Everything when
    there is nothing to discuss."""
    import re

    seeded, _ = _seed_series_thread(tmp_path)
    html = client.get(seeded["cov@x"][1] + "/t").get_data(as_text=True)
    tablist = re.search(r'<div class="thread-tabs" role="tablist"[^>]*>', html)
    assert tablist, "no tablist"
    assert " hidden" in tablist.group(0)
    counts = dict(
        re.findall(
            r'<button[^>]*data-tab="(\w+)"[^>]*>[^<]*<span class="tab-count">(\d+)</span>',
            html,
        )
    )
    assert counts == {"discussion": "1", "patches": "2", "all": "4"}


def test_no_tablist_without_patches_or_with_one_message(client, tmp_path):
    from tests.test_routes._helpers import _ingest_one_article, seed_thread_shape

    _, solo = _ingest_one_article(tmp_path, "alpha", "solo-tabs@x")
    (tmp_path / "talk").mkdir()
    talk = seed_thread_shape(
        tmp_path / "talk", "alpha", [("t0@x", None), ("t1@x", "t0@x")]
    )
    for url in (solo, talk["t0@x"][1]):
        html = client.get(url + "/t").get_data(as_text=True)
        assert 'role="tablist"' not in html, url
        assert 'class="thread-message"' in html  # precondition: it rendered


def test_the_htmx_slice_carries_each_message_s_kind(client, tmp_path, monkeypatch):
    """#990's rule on `/t`: what an HTMX append brings carries its own
    per-message data, so the script can sort appended messages too."""
    from mimir.config import settings

    monkeypatch.setattr(settings, "thread_view_render_cap", 2)
    seeded, kinds = _seed_series_thread(tmp_path)
    fragment = client.get(
        seeded["cov@x"][1] + "/t/2", headers={"HX-Request": "true"}
    ).get_data(as_text=True)
    tags = _articles(fragment)
    assert len(tags) == 2  # precondition: page 2 of 2
    by_id = {aid: mid for mid, (aid, _) in seeded.items()}
    for aid, tag in tags.items():
        assert f'data-kind="{kinds[by_id[aid]]}"' in tag, tag


def test_the_tabs_script_loads_only_where_there_are_tabs(client, tmp_path):
    """A static, deferred file (CSP: no inline script), only on a thread
    page that renders the tablist. CSS does the hiding, keyed on the
    container's `data-tab`, so appended messages follow without JS work."""
    import re
    from pathlib import Path

    import mimir
    from tests.test_routes._helpers import _ingest_one_article

    seeded, _ = _seed_series_thread(tmp_path)
    tag = re.compile(
        r'<script src="/static/js/thread-tabs\.js\?v=[^"]+" defer></script>'
    )
    assert tag.search(client.get(seeded["cov@x"][1] + "/t").get_data(as_text=True))
    (tmp_path / "solo").mkdir()
    _, solo = _ingest_one_article(tmp_path / "solo", "alpha", "solo-js@x")
    for url in (solo, solo + "/t"):
        assert "thread-tabs.js" not in client.get(url).get_data(as_text=True), url
    css = (Path(mimir.__file__).parent / "static/css/mimir.css").read_text()
    assert re.search(
        r'\.thread-messages\[data-tab="discussion"\] '
        r'\.thread-message\[data-kind="patch"\]:not\(\[data-root\]\)\s*\{[^}]*display:\s*none',
        css,
    )
    assert re.search(
        r'\.thread-messages\[data-tab="patches"\] '
        r'\.thread-message:not\(\[data-kind="patch"\]\):not\(\[data-root\]\)\s*\{[^}]*display:\s*none',
        css,
    )


def _seed_two_versions(tmp_path, n: int, *, secondary_covers=False):
    """v1 of an n-patch series in its own thread, then v2 in a thread of
    its own with one reply, so each v2 patch has a revisions timeline (v1,
    v2) with a diff link. One repository, so every body (and so every
    series diff) can be read. Returns the map for the v2 thread; its
    message ids are `c@x`, `p<i>@x` and `r@x`."""
    from mimir.extensions import SessionLocal
    from mimir.models import Article
    from tests.test_routes._helpers import seed_thread_shape

    key = "w" * 40
    patches = range(1, n + 1)
    edges = (
        [("c1@x", None)]
        + [(f"q{i}@x", "c1@x") for i in patches]
        + [("c@x", None)]
        + [(f"p{i}@x", "c@x") for i in patches]
        + [("r@x", "p1@x")]
    )
    if secondary_covers:
        edges.insert(1, ("secondary-v1@x", None))
        edges.insert(edges.index(("c@x", None)) + 1, ("secondary-v2@x", None))
    seeded = seed_thread_shape(tmp_path, "alpha", edges)
    with SessionLocal() as s:
        for mid, (aid, _url) in seeded.items():
            if mid.startswith("secondary-"):
                version = mid.split("-")[1].split("@")[0]
                a = s.get(Article, aid)
                a.subject = f"[PATCH {version} 0/{n}] another series"
                a.patch_series_key = "o" * 40
                a.patch_series_version = version
                a.patch_series_position = 0
                continue
            if mid == "r@x":
                continue
            version = "v1" if mid in {"c1@x"} | {f"q{i}@x" for i in patches} else "v2"
            pos = 0 if mid.startswith("c") else int(mid[1:].split("@")[0])
            a = s.get(Article, aid)
            a.subject = f"[PATCH {version} {pos}/{n}] foo: part {pos}"
            a.patch_series_key = key
            a.patch_series_version = version
            a.patch_series_position = pos
        s.commit()
    return {m: seeded[m] for m in ["c@x", "r@x", *(f"p{i}@x" for i in patches)]}


def test_the_patches_index_links_each_patch_to_the_page_that_renders_it(
    client, tmp_path, monkeypatch
):
    """Rows cover the whole thread; each links to the page and anchor that
    hold the patch, checked by fetching that page, not by recomputing it."""
    import re

    from mimir.config import settings

    monkeypatch.setattr(settings, "thread_view_render_cap", 2)
    seeded = _seed_two_versions(tmp_path, 3)
    html = client.get(seeded["c@x"][1] + "/t").get_data(as_text=True)
    index = html.split('class="patch-index"')[1].split("</section>")[0]
    links = dict(
        re.findall(r'data-patch="(\d+)".*?<a href="([^"]+)"', index, re.DOTALL)
    )
    patches = {str(seeded[f"p{i}@x"][0]) for i in (1, 2, 3)}
    assert set(links) == patches
    pages = {link.split("#")[0] for link in links.values()}
    assert len(pages) > 1  # precondition: the patches span pages
    for aid, link in links.items():
        path, anchor = link.split("#")
        assert anchor == f"m{aid}"
        page = client.get(path).get_data(as_text=True)
        assert f'id="m{aid}"' in page, f"{link} does not render {aid}"


def _timeline(html: str, start: int) -> str:
    """The `<ol class="revisions-timeline">` of the first revisions fold
    at or after `start`."""
    rest = html[start:]
    i = rest.index('class="revisions-timeline"')
    return rest[i : rest.index("</ol>", i)]


def test_each_patch_disclosure_matches_its_message_page_s_timeline(client, tmp_path):
    """Each in-series patch's revisions on `/t` are the ones its own message
    page renders (one builder, `_series_timeline`), and every diff link
    resolves. The message page is the reference. Only the revision links
    differ: on `/t` they name thread pages (pinned below)."""
    import html as htmllib
    import re

    seeded = _seed_two_versions(tmp_path, 3)
    page = client.get(seeded["c@x"][1] + "/t").get_data(as_text=True)
    checked = 0
    for i in (1, 2, 3):
        aid, url = seeded[f"p{i}@x"]
        start = page.find(f'<details class="patch-detail" id="patch-{aid}"')
        assert start != -1, f"no disclosure for p{i}"
        on_t = _timeline(page, start)
        from tests.test_routes._helpers import _metadata_url

        msg = client.get(_metadata_url(url)).get_data(as_text=True)
        on_msg = _timeline(msg, msg.index('class="revisions-fold"'))
        rev_href = re.compile(r'(class="rev-label" href=")[^"]*')
        assert rev_href.search(on_t), "no revision link"  # precondition
        assert rev_href.sub(r"\1", on_t) == rev_href.sub(r"\1", on_msg)
        diffs = re.findall(r'href="([^"]*/series/[^"]*)"', on_t)
        assert len(diffs) == 1, diffs  # precondition: v1 to v2
        assert client.get(htmllib.unescape(diffs[0])).status_code == 200
        checked += 1
    assert checked == 3


def test_the_disclosures_cost_the_same_statements_for_any_series_size(client, tmp_path):
    """One batched read for every patch's revisions (count executions):
    a 3-patch and a 30-patch series run the same number of statements.
    Holds while the series stays under `selectinload`'s 500-row batch."""
    from sqlalchemy import delete, event

    from mimir.extensions import SessionLocal, engine
    from mimir.models import CacheEntry

    counts = {}
    for n in (3, 30):
        (tmp_path / str(n)).mkdir()
        seeded = _seed_two_versions(tmp_path / str(n), n)
        with SessionLocal() as s:
            s.execute(delete(CacheEntry))
            s.commit()
        seen = []

        def grab(*a, seen=seen):
            seen.append(a[2])

        event.listen(engine, "before_cursor_execute", grab)
        try:
            html = client.get(seeded["c@x"][1] + "/t").get_data(as_text=True)
        finally:
            event.remove(engine, "before_cursor_execute", grab)
        assert html.count('class="patch-detail"') == n  # precondition
        counts[n] = len(seen)
    assert counts[3] == counts[30], counts


def test_a_change_to_another_revision_moves_the_etag_and_the_disclosure(
    client, tmp_path
):
    """The disclosures need no validator input of their own because, for a
    cover root, `render_state_tag` digests every position of its series
    (D5). A reprocess that renumbers v1 of a patch, in another thread, must
    move this page's ETag and show in that patch's timeline."""
    from mimir.extensions import SessionLocal
    from mimir.models import Article

    seeded = _seed_two_versions(tmp_path, 2)
    url = seeded["c@x"][1] + "/t"
    before = client.get(url)  # primes the caches
    p1 = seeded["p1@x"][0]
    with SessionLocal() as s:
        older = (
            s.query(Article)
            .filter(
                Article.patch_series_position == 1,
                Article.patch_series_version == "v1",
            )
            .one()
        )
        older.patch_series_version = "v0"
        s.commit()
    after = client.get(url)
    assert after.headers["ETag"] != before.headers["ETag"]
    html = after.get_data(as_text=True)
    start = html.index(f'<details class="patch-detail" id="patch-{p1}"')
    assert ">v0<" in _timeline(html, start)


def test_each_patch_loads_its_related_patches_from_a_noindex_fragment(client, tmp_path):
    """D1 (b): "Other recent patches touching these files" is not on `/t`
    (no validator can carry it, and it costs up to about 0.5 s a patch).
    Each patch in the index opens it on demand: `hx-get` fires once, on
    the first toggle, at a fragment route that answers `noindex`."""
    import re

    from mimir.extensions import SessionLocal
    from mimir.models import Article, ArticleFile

    seeded = _seed_two_versions(tmp_path, 2)
    p1, p2 = seeded["p1@x"][0], seeded["p2@x"][0]
    with SessionLocal() as s:
        # Both v2 patches touch one file, so each is the other's related
        # patch, and both are recent: the list looks back 180 days.
        s.add_all(ArticleFile(article_id=a, path="drivers/foo.c") for a in (p1, p2))
        for aid in (p1, p2):
            s.get(Article, aid).date = datetime.now(UTC)
        s.commit()
    page = client.get(seeded["c@x"][1] + "/t").get_data(as_text=True)
    tag = re.search(rf'<details class="patch-detail" id="patch-{p1}"[^>]*>', page)
    assert tag, "no disclosure"
    assert 'hx-trigger="toggle once"' in tag.group(0)
    assert " href=" not in tag.group(0)
    url = re.search(r'hx-get="([^"]+)"', tag.group(0)).group(1)
    assert url == f"/api/alpha/related/{p1}"
    fragment = client.get(url)
    assert fragment.status_code == 200
    assert fragment.headers["X-Robots-Tag"] == "noindex"
    assert fragment.headers["Cache-Control"] == "public, max-age=300"
    assert f"/{p2}" in fragment.get_data(as_text=True)
    assert "<html" not in fragment.get_data(as_text=True)  # a fragment


def test_the_related_fragment_is_404_outside_its_inbox(client, tmp_path):
    from tests.test_routes._helpers import _ingest_one_article

    art_id, _ = _ingest_one_article(tmp_path, "alpha", "rel-404@x")
    assert client.get(f"/api/alpha/related/{art_id}").status_code == 200
    assert client.get(f"/api/beta/related/{art_id}").status_code == 404
    assert client.get("/api/alpha/related/99999999").status_code == 404


def test_the_htmx_slice_and_markdown_do_not_read_what_only_the_full_page_renders(
    client, tmp_path, monkeypatch
):
    """The Patches index and its revisions are rendered by `thread.html`
    only. The HTMX slice (`_thread_messages.html`) needs the kinds, not the
    series read; the Markdown page needs neither. Each "load more" click on
    a large series thread should not re-read the whole series."""
    import mimir.web.routes.thread as thread_route

    calls = []
    real_timelines = thread_route.patch_timelines
    real_rows = thread_route.thread_rows

    def spy_timelines(*a, **kw):
        calls.append("patch_timelines")
        return real_timelines(*a, **kw)

    def spy_rows(*a, **kw):
        calls.append("thread_rows")
        return real_rows(*a, **kw)

    monkeypatch.setattr(thread_route, "patch_timelines", spy_timelines)
    monkeypatch.setattr(thread_route, "thread_rows", spy_rows)
    seeded = _seed_two_versions(tmp_path, 3)
    url = seeded["c@x"][1] + "/t"

    assert client.get(url).status_code == 200
    # This thread's rows, the revisions, then the v1 thread's rows for the
    # revision links.
    assert calls == ["thread_rows", "patch_timelines", "thread_rows"]

    calls.clear()
    assert client.get(url, headers={"HX-Request": "true"}).status_code == 200
    assert calls == ["thread_rows"], calls

    calls.clear()
    assert client.get(url + ".md").status_code == 200
    assert calls == [], calls


def test_the_tabs_control_a_labelled_tabpanel(client, tmp_path):
    """WAI-ARIA tabs pattern: the element the tabs' `aria-controls` names is
    a `tabpanel` with an accessible name, or a screen reader announces three
    tabs that control nothing it can name."""
    import re

    seeded, _ = _seed_series_thread(tmp_path)
    html = client.get(seeded["cov@x"][1] + "/t").get_data(as_text=True)
    controls = set(re.findall(r'role="tab"[^>]*aria-controls="([^"]+)"', html))
    assert controls == {"thread-messages"}  # precondition
    panel = re.search(r'<[^>]*\bid="thread-messages"[^>]*>', html).group(0)
    assert 'role="tabpanel"' in panel, panel
    assert "aria-labelledby=" in panel or "aria-label=" in panel, panel


def test_a_patch_disclosure_s_summary_holds_no_link(client, tmp_path):
    """A link inside `<summary>` nests one control in another: a tap on the
    subject navigates instead of opening the revisions and related list,
    leaving only the marker as the toggle target."""
    import re

    seeded = _seed_two_versions(tmp_path, 2)
    html = client.get(seeded["c@x"][1] + "/t").get_data(as_text=True)
    summaries = re.findall(
        r'<details class="patch-detail"[^>]*>\s*<summary>(.*?)</summary>',
        html,
        re.DOTALL,
    )
    assert len(summaries) == 2  # precondition
    for s in summaries:
        assert "<a " not in s, s


def test_a_patch_of_another_series_keeps_its_inline_revisions(client, tmp_path):
    """#990: each series has a validator-covered, server-rendered timeline,
    including a patch from another series inside the root's thread."""
    import html as htmllib
    import re

    from mimir.extensions import SessionLocal
    from mimir.models import Article

    seeded = _seed_two_versions(tmp_path, 2, secondary_covers=True)
    p2 = seeded["p2@x"][0]
    with SessionLocal() as s:
        older = (
            s.query(Article)
            .filter(
                Article.patch_series_position == 2,
                Article.patch_series_version == "v1",
            )
            .one()
        )
        covers = s.query(Article).filter(Article.patch_series_key == "o" * 40).all()
        assert {(a.patch_series_version, a.patch_series_position) for a in covers} == {
            ("v1", 0),
            ("v2", 0),
        }
        by_version = {a.patch_series_version: a for a in covers}
        for patch in (older, s.get(Article, p2)):
            cover = by_version[patch.patch_series_version]
            assert cover.patch_series_head_id == patch.patch_series_head_id
            assert cover.date <= patch.date
            assert {row.inbox_id for row in cover.lists} == {
                row.inbox_id for row in patch.lists
            }
        # p2 and its v1 join the other series' real, readable covers.
        # Keep p2 nested in the original thread and p1 in its original series.
        for a in (older, s.get(Article, p2)):
            a.patch_series_key = "o" * 40
        s.commit()
    html = client.get(seeded["c@x"][1] + "/t").get_data(as_text=True)
    start = html.index(f'<details class="patch-detail" id="patch-{p2}"')
    disclosure = html[start : html.index("</details>", start)]
    assert "<summary>Revisions and related patches</summary>" in disclosure
    assert "revisions-fold" in disclosure
    links = re.findall(r'href="([^"]*/series/[^"]*/diff\?[^"]*)"', disclosure)
    assert len(links) == 1, links
    link = htmllib.unescape(links[0])
    assert "/series/" + "o" * 40 + "/diff?" in link
    assert "from=v1&to=v2&pos=2" in link
    assert client.get(link).status_code == 200
    # Precondition: p1, in the root's series, does get its timeline.
    p1 = seeded["p1@x"][0]
    assert "Revisions and related patches" in html.split(f'id="patch-{p1}"')[1][:400]


def _css() -> str:
    from pathlib import Path

    import mimir

    return (Path(mimir.__file__).parent / "static/css/mimir.css").read_text()


def _css_block(selector: str) -> str:
    import re

    match = re.search(re.escape(selector) + r"\s*\{([^}]*)\}", _css())
    assert match, selector
    return match.group(1)


def test_tab_colours_do_not_go_through_the_button_scoped_pico_colour():
    """Pico scopes `--pico-color: var(--pico-primary-inverse)` onto every
    button, which is black in amber, so `color: var(--pico-color)` made the
    tab labels near-black in dark mode (#989). Inactive tabs use the muted
    colour; the selected tab inherits the page's text colour."""
    import re

    tab = _css_block('.thread-tabs [role="tab"]')
    selected = _css_block('.thread-tabs [role="tab"][aria-selected="true"]')
    for selector, body in re.findall(
        r'(\.thread-tabs \[role="tab"\][^{]*)\{([^}]*)\}', _css()
    ):
        assert "var(--pico-color)" not in body, selector
    assert re.search(r"color:\s*var\(--pico-muted-color\)", tab)
    assert re.search(r"(?<!-)color:\s*inherit", selected)


def test_revisions_fold_hides_picos_summary_chevron():
    """The fold draws its own marker; Pico's `summary::after` chevron made
    a second one."""
    assert "display: none" in _css_block(".revisions-fold summary::after")


def test_a_thread_without_replies_renders_a_zero_discussion_count(client, tmp_path):
    """A blank count would read as non-zero to the script, which would open
    the empty Discussion tab instead of Everything."""
    import re

    from mimir.extensions import SessionLocal
    from mimir.models import Article
    from mimir.patch_state import message_kind
    from tests.test_routes._helpers import seed_thread_shape

    seeded = seed_thread_shape(
        tmp_path, "alpha", [("nr-cov@x", None), ("nr-p1@x", "nr-cov@x")]
    )
    with SessionLocal() as s:
        for mid, subject, position in (
            ("nr-cov@x", "[PATCH 0/1] bar", 0),
            ("nr-p1@x", "[PATCH 1/1] bar: only", 1),
        ):
            a = s.get(Article, seeded[mid][0])
            a.subject = subject
            a.patch_series_key = "n" * 40
            a.patch_series_position = position
            # The existing 0/1 parser classifies both as patches. Only
            # the distinct child belongs in the Patches count/index.
            assert message_kind(a) == "patch"
        s.commit()
    assert seeded["nr-cov@x"][0] != seeded["nr-p1@x"][0]
    html = client.get(seeded["nr-cov@x"][1] + "/t").get_data(as_text=True)
    counts = dict(
        re.findall(
            r'data-tab="(\w+)"[^>]*>[^<]*<span class="tab-count">([^<]*)</span>', html
        )
    )
    assert counts == {"discussion": "0", "patches": "1", "all": "2"}


def test_the_related_heading_is_not_on_the_page_without_the_fragment(client, tmp_path):
    """Without JS the fragment never loads. A heading on the page then
    stands over an empty box, so the heading arrives with the list."""
    import re

    seeded = _seed_two_versions(tmp_path, 2)
    page = client.get(seeded["c@x"][1] + "/t").get_data(as_text=True)
    outside = re.sub(r"<noscript>.*?</noscript>", "", page, flags=re.DOTALL)
    assert page.count('class="patch-related"') == 2  # precondition
    assert "Other recent patches touching these files" not in outside
    for aid in (seeded["p1@x"][0], seeded["p2@x"][0]):
        fragment = client.get(f"/api/alpha/related/{aid}").get_data(as_text=True)
        assert "Other recent patches touching these files" in fragment


def test_each_disclosure_links_the_related_list_for_readers_without_js(
    client, tmp_path
):
    """A reader without JS gets a `<noscript>` link to the patch's message
    page, which renders the same related list, while `hx-get` fetches the
    fragment. Never a link to the `/api/` fragment itself: search engines
    listed those and sent readers to bare HTML (#1302)."""
    import re

    seeded = _seed_two_versions(tmp_path, 2)
    page = client.get(seeded["c@x"][1] + "/t").get_data(as_text=True)
    for mid in ("p1@x", "p2@x"):
        aid, message_url = seeded[mid]
        start = page.index(f'<details class="patch-detail" id="patch-{aid}"')
        block = page[start : page.index('class="patch-related"', start)]
        get = re.search(r'hx-get="([^"]+)"', block).group(1)
        assert get == f"/api/alpha/related/{aid}", (mid, get)
        links = re.findall(
            r"<noscript>.*?href=\"([^\"]+)\".*?</noscript>", block, re.DOTALL
        )
        assert links == [message_url], (mid, links)


def test_the_patch_index_rules_reach_its_rows_and_not_the_timeline_inside_one():
    """A descendant `.patch-index li` also matched each patch's revisions
    timeline, which gave its rows borders and its links a monospace face
    that the cover letter's fold does not have (3.36.0). Every rule under
    `.patch-index` starts at a child of it."""
    import re

    selectors = re.findall(r"^\.patch-index\s+([^{,]*)\{", _css(), re.MULTILINE)
    assert selectors, "no rules to check"
    for rest in selectors:
        assert rest.startswith(">"), f".patch-index {rest.strip()}"
    assert re.search(r"^\.patch-index > ol > li > a\s*\{", _css(), re.MULTILINE)


def test_monospace_text_uses_picos_stack_not_a_typed_out_one():
    """One monospace stack for the page (`--pico-font-family-monospace`),
    not three copies of a list of fonts."""
    assert '"SF Mono"' not in _css()


def test_revision_links_on_t_open_the_thread_page_that_holds_the_revision(
    client, tmp_path, monkeypatch
):
    """On `/t`, every revision link (the root's fold and each patch's in the
    Patches index) names the thread page holding that revision, with its
    anchor: a 200 with no redirect. The v1 thread spans two pages here, so
    the later v1 patches must link page 2, not the thread's first page."""
    import re

    from mimir.config import settings

    monkeypatch.setattr(settings, "thread_view_render_cap", 2)
    seeded = _seed_two_versions(tmp_path, 3)
    page = client.get(seeded["c@x"][1] + "/t").get_data(as_text=True)
    links = re.findall(r'<a class="rev-label" href="([^"]+)"', page)
    # The root's fold (v1 cover) plus one per patch (v1 patch).
    assert len(links) == 4, links
    pages = set()
    for link in links:
        path, _, anchor = link.partition("#")
        assert re.fullmatch(r"m\d+", anchor), link
        r = client.get(path)
        assert r.status_code == 200, (link, r.status_code)
        assert re.search(r"/t(/\d+)?$", path), link
        assert f'id="{anchor}"' in r.get_data(as_text=True), link
        pages.add(path)
    # Precondition: the v1 thread spans pages, and the links follow.
    assert any(p.endswith("/t/2") for p in pages), pages


def test_a_revision_in_an_unranked_thread_keeps_its_message_page_link(client, tmp_path):
    """A NULL `thread_root_id` in the v1 thread makes it unrankable
    (`unmaterialised_roots`), so its revisions make no page claim and link
    their message pages, as before #989's follow-up."""
    import re

    from sqlalchemy import select, update

    from mimir.extensions import SessionLocal
    from mimir.models import Article, ArticleList

    seeded = _seed_two_versions(tmp_path, 3)
    with SessionLocal() as s:
        q2 = s.scalar(select(Article.id).where(Article.message_id == "q2@x"))
        s.execute(
            update(ArticleList)
            .where(ArticleList.article_id == q2)
            .values(thread_root_id=None)
        )
        s.commit()
    page = client.get(seeded["c@x"][1] + "/t").get_data(as_text=True)
    links = re.findall(r'<a class="rev-label" href="([^"]+)"', page)
    assert len(links) == 4, links  # precondition: every fold still renders
    assert not any("#" in link or re.search(r"/t(/\d+)?$", link) for link in links), (
        links
    )
    for link in links:
        assert client.get(link).status_code == 200, link
