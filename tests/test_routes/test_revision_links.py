"""Revision links on the thread page (follow-up to #989): every one equals
the revision's message-page canonical path, plus `#m<id>` where that is a
thread page, byte for byte (CONTEXT.md "Emitter and acceptor must share one
validity rule"), across cross-post, date and same-thread shapes. Written by
the whole-diff review; the cross-post and re-post cases kill the canonical
pick and current-thread mutants that the single-inbox tests let survive."""

import re
from datetime import UTC, datetime

import pytest
from sqlalchemy import event, select, update

from tests.test_routes.test_thread_tabs import _seed_two_versions


def _canon_path(client, aid):
    from mimir.extensions import SessionLocal
    from mimir.models import Article, ArticleList, Inbox

    with SessionLocal() as s:
        a = s.get(Article, aid)
        name = s.scalar(
            select(Inbox.name)
            .join(ArticleList, ArticleList.inbox_id == Inbox.id)
            .where(ArticleList.article_id == aid)
            .order_by(Inbox.name)
        )
        url = f"/{name}/{a.date.year}/{a.date.month:02d}/{aid}" if a.date else None
    if url is None:
        return None
    r = client.get(url)
    if r.status_code == 301:
        r = client.get(r.headers["Location"])
    assert r.status_code == 200, (url, r.status_code)
    c = re.search(
        r'<meta property="og:url" content="([^"]+)"', r.get_data(as_text=True)
    )
    return re.sub(r"^https?://[^/]+", "", c.group(1))


def _check(client, url):
    page = client.get(url).get_data(as_text=True)
    hrefs = re.findall(r'<a class="rev-label" href="([^"]+)"', page) + re.findall(
        r'<a href="([^"]+)"[^>]*>go to this post</a>', page
    )
    assert hrefs  # precondition: the page has revision links
    bad = []
    checked = 0
    for h in hrefs:
        path, _, anchor = h.partition("#")
        aid = int(anchor[1:]) if anchor else int(path.rstrip("/").split("/")[-1])
        canon = _canon_path(client, aid)
        if canon is None:
            # A dateless revision has no message page: its link must be the
            # thread page that renders it, with no redirect.
            r = client.get(path)
            if r.status_code != 200 or f'id="m{aid}"' not in r.get_data(as_text=True):
                bad.append((h, r.status_code))
        # Anchorless = message-page link: the message page must then be
        # self-canonical, else /t could have named a page and did not.
        elif canon != path:
            bad.append((h, canon))
        checked += 1
    assert checked == len(hrefs)
    return hrefs, bad


def _crosspost(mids, *, root_in_beta=None, canonical_beta=False, self_root=False):
    from mimir.extensions import SessionLocal
    from mimir.models import Article, ArticleList, Inbox

    with SessionLocal() as s:
        alpha = s.scalar(select(Inbox).where(Inbox.name == "alpha"))
        beta = s.scalar(select(Inbox).where(Inbox.name == "beta"))
        ids = {
            m: s.scalar(select(Article.id).where(Article.message_id == m)) for m in mids
        }
        for m, aid in ids.items():
            al = s.scalar(
                select(ArticleList).where(
                    ArticleList.article_id == aid, ArticleList.inbox_id == alpha.id
                )
            )
            root = aid if self_root else ids.get(root_in_beta)
            s.add(
                ArticleList(
                    article_id=aid,
                    inbox_id=beta.id,
                    epoch=al.epoch,
                    commit_sha=al.commit_sha,
                    thread_root_id=root,
                )
            )
            if canonical_beta:
                s.get(Article, aid).canonical_inbox_id = beta.id
        s.commit()


@pytest.fixture
def cap2(monkeypatch):
    from mimir.config import settings

    monkeypatch.setattr(settings, "thread_view_render_cap", 2)


def test_baseline(client, tmp_path, cap2):
    seeded = _seed_two_versions(tmp_path, 3)
    hrefs, bad = _check(client, seeded["c@x"][1] + "/t")
    assert not bad


def test_v1_crossposted_canonical_beta(client, tmp_path, cap2):
    seeded = _seed_two_versions(tmp_path, 3)
    _crosspost(
        ["c1@x", "q1@x", "q2@x", "q3@x"], root_in_beta="c1@x", canonical_beta=True
    )
    hrefs, bad = _check(client, seeded["c@x"][1] + "/t")
    assert any("/beta/" in h for h in hrefs)
    assert not bad


def test_v1_crossposted_alpha_wins(client, tmp_path, cap2):
    seeded = _seed_two_versions(tmp_path, 3)
    _crosspost(["c1@x", "q1@x", "q2@x", "q3@x"], root_in_beta="c1@x")
    hrefs, bad = _check(client, seeded["c@x"][1] + "/t")
    assert not bad


def test_q2_alone_in_beta(client, tmp_path, cap2):
    seeded = _seed_two_versions(tmp_path, 3)
    _crosspost(["q2@x"], canonical_beta=True, self_root=True)
    hrefs, bad = _check(client, seeded["c@x"][1] + "/t")
    assert not bad


def test_q2_in_beta_stale_root(client, tmp_path, cap2):
    # beta row names c1 as root but c1 is not in beta (reindex leftover)
    seeded = _seed_two_versions(tmp_path, 3)
    _crosspost(["q2@x"], root_in_beta=None, canonical_beta=True)
    from mimir.extensions import SessionLocal
    from mimir.models import Article, ArticleList, Inbox

    with SessionLocal() as s:
        beta = s.scalar(select(Inbox).where(Inbox.name == "beta"))
        c1 = s.scalar(select(Article.id).where(Article.message_id == "c1@x"))
        q2 = s.scalar(select(Article.id).where(Article.message_id == "q2@x"))
        s.execute(
            update(ArticleList)
            .where(ArticleList.article_id == q2, ArticleList.inbox_id == beta.id)
            .values(thread_root_id=c1)
        )
        s.commit()
    hrefs, bad = _check(client, seeded["c@x"][1] + "/t")
    assert not bad


def test_v2_thread_crossposted_viewed_from_alpha_canonical_beta(client, tmp_path, cap2):
    seeded = _seed_two_versions(tmp_path, 3)
    _crosspost(
        ["c1@x", "q1@x", "q2@x", "q3@x"], root_in_beta="c1@x", canonical_beta=True
    )
    _crosspost(
        ["c@x", "p1@x", "p2@x", "p3@x", "r@x"], root_in_beta="c@x", canonical_beta=True
    )
    for u in (
        seeded["c@x"][1] + "/t",
        seeded["c@x"][1].replace("/alpha/", "/beta/") + "/t",
    ):
        hrefs, bad = _check(client, u)
        assert not bad


def test_null_dates(client, tmp_path, cap2):
    seeded = _seed_two_versions(tmp_path, 3)
    from mimir.extensions import SessionLocal
    from mimir.models import Article

    with SessionLocal() as s:
        for m in ["q1@x", "q3@x"]:
            s.execute(update(Article).where(Article.message_id == m).values(date=None))
        s.execute(
            update(Article)
            .where(Article.message_id == "q2@x")
            .values(date=datetime(2000, 1, 1, tzinfo=UTC))
        )
        s.commit()
    hrefs, bad = _check(client, seeded["c@x"][1] + "/t")
    assert not bad
    # The two dateless revisions are linked on their thread page, which
    # `_check` verified by fetching it, not skipped.
    with SessionLocal() as s:
        dateless = s.scalars(
            select(Article.id).where(Article.message_id.in_(["q1@x", "q3@x"]))
        ).all()
    anchored = {int(h.rsplit("#m", 1)[1]) for h in hrefs if "#m" in h}
    assert len(dateless) == 2 and set(dateless) <= anchored, hrefs


def test_own_root_revision_in_an_unranked_thread_links_its_message_page(
    client, tmp_path, cap2
):
    """The unranked check runs before the own-root short-cut. With the v1
    patches unrooted, the v1 cover is alone in its group (the short-cut is
    eligible) and its thread unranked, so it links its self-canonical
    message page. Written by the fix review, red with the two arms
    swapped."""
    from mimir.extensions import SessionLocal
    from mimir.models import Article, ArticleList

    seeded = _seed_two_versions(tmp_path, 3)
    with SessionLocal() as s:
        qs = s.scalars(
            select(Article.id).where(Article.message_id.in_(["q1@x", "q2@x", "q3@x"]))
        ).all()
        c1 = s.scalar(select(Article.id).where(Article.message_id == "c1@x"))
        s.execute(
            update(ArticleList)
            .where(ArticleList.article_id.in_(qs))
            .values(thread_root_id=None)
        )
        s.commit()
    page = client.get(seeded["c@x"][1] + "/t").get_data(as_text=True)
    links = re.findall(r'<a class="rev-label" href="([^"]+)"', page)
    c1_links = [
        h for h in links if h.endswith(f"#m{c1}") or h.rstrip("/").endswith(f"/{c1}")
    ]
    assert len(c1_links) == 1, links  # precondition: the v1 cover's fold renders
    canon = _canon_path(client, c1)
    assert canon is not None and not re.search(r"/t(/\d+)?$", canon)
    assert c1_links[0] == canon, (c1_links, canon)


def _seed_with_repost(tmp_path, n=3):
    """v1 thread, v2 thread with a re-post of v2 patch 2 (`pp2@x`) and of the
    cover (`cc@x`) inside the v2 thread, posted late."""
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
        + [("r@x", "p1@x"), ("r2@x", "p1@x"), ("pp2@x", "c@x"), ("cc@x", "c@x")]
    )
    seeded = seed_thread_shape(tmp_path, "alpha", edges)
    with SessionLocal() as s:
        for mid, (aid, _url) in seeded.items():
            if mid in ("r@x", "r2@x"):
                continue
            version = "v1" if mid in {"c1@x"} | {f"q{i}@x" for i in patches} else "v2"
            pos = 0 if mid.startswith("c") else int(mid.lstrip("pq").split("@")[0])
            a = s.get(Article, aid)
            a.subject = f"[PATCH {version} {pos}/{n}] foo: part {pos}"
            a.patch_series_key = key
            a.patch_series_version = version
            a.patch_series_position = pos
        s.commit()
    return seeded


def test_repost_in_current_thread(client, tmp_path, cap2):
    seeded = _seed_with_repost(tmp_path)
    hrefs, bad = _check(client, seeded["c@x"][1] + "/t")
    assert any("go to" not in h for h in hrefs)
    assert not bad


def test_repost_in_current_thread_crossposted_canonical_beta(client, tmp_path, cap2):
    seeded = _seed_with_repost(tmp_path)
    allv2 = ["c@x", "p1@x", "p2@x", "p3@x", "r@x", "r2@x", "pp2@x", "cc@x"]
    _crosspost(allv2, root_in_beta="c@x", canonical_beta=True)
    for u in (
        seeded["c@x"][1] + "/t",
        seeded["c@x"][1].replace("/alpha/", "/beta/") + "/t",
    ):
        hrefs, bad = _check(client, u)
        assert not bad


def _revision_statements(client, tmp_path, versions):
    import mimir.web.routes.thread as t
    from mimir.extensions import SessionLocal, engine
    from mimir.models import Article
    from tests.test_routes._helpers import seed_thread_shape

    n = 10
    edges = []
    for v in range(1, versions):  # older versions: every patch its own thread
        edges += [(f"c{v}@x", None)] + [(f"q{v}_{i}@x", None) for i in range(1, n + 1)]
    edges += [("c@x", None)] + [(f"p{i}@x", "c@x") for i in range(1, n + 1)]
    seeded = seed_thread_shape(tmp_path, "alpha", edges)
    with SessionLocal() as s:
        for mid, (aid, _) in seeded.items():
            a = s.get(Article, aid)
            if mid.startswith("c"):
                ver = mid[1:-2] or str(versions)
                pos = 0
            elif mid.startswith("q"):
                ver, pos = mid[1:-2].split("_")
            else:
                ver, pos = str(versions), mid[1:-2]
            a.subject = f"[PATCH v{ver} {pos}/{n}] foo"
            a.patch_series_key = "k" * 40
            a.patch_series_version = f"v{ver}"
            a.patch_series_position = int(pos)
        s.commit()

    counts = {"n": 0, "on": False}
    orig = t._revision_hrefs

    def wrapped(*a, **kw):
        counts["on"] = True
        try:
            return orig(*a, **kw)
        finally:
            counts["on"] = False

    def before(*_a, **_k):
        if counts["on"]:
            counts["n"] += 1

    event.listen(engine, "before_cursor_execute", before)
    t._revision_hrefs = wrapped
    try:
        r = client.get(seeded["c@x"][1] + "/t")
    finally:
        t._revision_hrefs = orig
        event.remove(engine, "before_cursor_execute", before)
    assert r.status_code == 200
    # Precondition: every older revision (cover and each patch, per older
    # version) got a thread-page link, parsed rather than counted as text.
    links = re.findall(r'<a class="rev-label" href="([^"]+)"', r.get_data(as_text=True))
    linked = [h for h in links if re.fullmatch(r"/\S+/t(/\d+)?#m\d+", h)]
    assert len(linked) == len(links) == (versions - 1) * (n + 1), links
    return counts["n"]


def test_unthreaded_revisions_cost_the_same_statements_for_any_count(client, tmp_path):
    """Older versions posted unthreaded make every revision its own root.
    A root is on page 1 (`thread_page_of`), so those cost no thread read:
    the statements stay constant as versions grow."""
    counts = {}
    for versions in (2, 5):
        (tmp_path / str(versions)).mkdir()
        counts[versions] = _revision_statements(
            client, tmp_path / str(versions), versions
        )
    assert counts[2] == counts[5], counts


# The per-message details fragment (`/api/<inbox>/metadata/<id>`) links a
# revision to its thread page when `/t` asked for it, and to its message
# page otherwise. `/t` emits `context=thread`; the endpoint accepts exactly
# that, and anything else keeps the message-page link.


def _emitted_fragment_url(client, thread_url, aid):
    """The URL `/t` gives message `aid`'s disclosure, read from whichever
    page of the thread renders it."""
    import html

    for page in ("", "/2", "/3", "/4"):
        body = client.get(thread_url + page).get_data(as_text=True)
        m = re.search(rf'hx-get="(/api/alpha/metadata/{aid}[^"]*)"', body)
        if m:
            return html.unescape(m.group(1))
    raise AssertionError(f"no page of {thread_url} emits a fragment for {aid}")


def _fragment_rev_hrefs(client, url):
    r = client.get(url)
    assert r.status_code == 200, url
    body = r.get_data(as_text=True)
    return re.findall(r'<a class="rev-label" href="([^"]+)"', body)


def _ids(*mids):
    from mimir.extensions import SessionLocal
    from mimir.models import Article

    with SessionLocal() as s:
        return [
            s.scalar(select(Article.id).where(Article.message_id == m)) for m in mids
        ]


def _v1_thread_path(c1):
    from mimir.extensions import SessionLocal
    from mimir.models import Article
    from mimir.web.urls import thread_page_url

    with SessionLocal() as s:
        a = s.get(Article, c1)
        return lambda page: thread_page_url(c1, a.date, "alpha", page)


def test_fragment_from_thread_links_revisions_to_their_thread_pages(
    client, tmp_path, cap2
):
    seeded = _seed_two_versions(tmp_path, 3)
    thread = seeded["c@x"][1] + "/t"
    c1, q1, q3 = _ids("c1@x", "q1@x", "q3@x")
    v1 = _v1_thread_path(c1)
    # v1's thread is c1, q1, q2, q3 at two per page: q1 is on page 1, q3
    # (index 3) on page 2, a revision in another thread and on a later page.
    for mid, rev, page in (("p1@x", q1, 1), ("p3@x", q3, 2)):
        url = _emitted_fragment_url(client, thread, seeded[mid][0])
        assert _fragment_rev_hrefs(client, url) == [f"{v1(page)}#m{rev}"], mid


def test_fragment_without_context_links_revisions_to_their_message_pages(
    client, tmp_path, cap2
):
    seeded = _seed_two_versions(tmp_path, 3)
    (q3,) = _ids("q3@x")
    url = f"/api/alpha/metadata/{seeded['p3@x'][0]}"
    assert _fragment_rev_hrefs(client, url) == [f"/alpha/2024/01/{q3}"]


@pytest.mark.parametrize("value", ["", "bogus", "Thread", "thread2", "message"])
def test_fragment_with_an_unknown_context_falls_back(client, tmp_path, cap2, value):
    seeded = _seed_two_versions(tmp_path, 3)
    (q3,) = _ids("q3@x")
    url = f"/api/alpha/metadata/{seeded['p3@x'][0]}?context={value}"
    assert _fragment_rev_hrefs(client, url) == [f"/alpha/2024/01/{q3}"]


def test_fragment_from_thread_stays_uncached_and_unindexed(client, tmp_path, cap2):
    """The thread links add no ETag input: the response is `no-store`, so
    there is no validator for them to go stale under."""
    seeded = _seed_two_versions(tmp_path, 3)
    url = _emitted_fragment_url(client, seeded["c@x"][1] + "/t", seeded["p3@x"][0])
    r = client.get(url)
    assert r.headers["Cache-Control"] == "no-store"
    assert r.headers["X-Robots-Tag"] == "noindex"
    assert "ETag" not in r.headers


_GO_TO = re.compile(r'<a href="([^"]+)"[^>]*>\[go to v2\]</a>')


def test_status_line_links_the_newer_revision_like_the_fold(client, tmp_path, cap2):
    """A superseded revision's `[go to vN]` on a thread view is the href the
    revisions fold gives vN (its thread page), not vN's message page; in the
    message details loaded outside a thread view it stays the message-page
    link."""
    _seed_two_versions(tmp_path, 3)
    c1, c2, q1, p1 = _ids("c1@x", "c@x", "q1@x", "p1@x")
    v1 = _v1_thread_path(c1)(1)
    v2 = _v1_thread_path(c2)

    def links(url):
        body = client.get(url).get_data(as_text=True)
        return _GO_TO.findall(body), re.findall(
            r'<a class="rev-label" href="([^"]+)"', body
        )

    # v1's root: superseded by the v2 cover, the root of its own thread.
    go_to, fold = links(v1)
    assert go_to == [f"{v2(1)}#m{c2}"]
    assert go_to[0] in fold

    # The fragment `/t` emits for v1 patch 1: superseded by v2 patch 1,
    # which is on page 1 of v2's thread at two per page.
    go_to, fold = links(_emitted_fragment_url(client, v1, q1))
    assert go_to == [f"{v2(1)}#m{p1}"]
    assert go_to[0] in fold

    # Without `context=thread` it stays v2 patch 1's message page.
    go_to, _ = links(f"/api/alpha/metadata/{q1}")
    assert go_to == [f"/alpha/2024/01/{p1}"]


_FOLD = re.compile(r'<details class="revisions-fold".*?</details>', re.DOTALL)
_LINK = re.compile(r"<a\b([^>]*)>(.*?)</a>", re.DOTALL)


def test_every_revision_link_has_a_label_that_stands_alone(client, tmp_path, cap2):
    """#1306: a screen reader listing links heard a run of identical
    `[diff against previous]` and bare `v3` names. Each fold's links carry
    an `aria-label` unique within that fold, and the status line names why
    it links the newer revision."""
    seeded = _seed_with_repost(tmp_path)
    page = client.get(_v1_thread_path(_ids("c1@x")[0])(1)).get_data(as_text=True)
    folds = _FOLD.findall(page)
    assert folds  # precondition
    seen = {"diff": 0, "version": 0, "repost": 0}
    for fold in folds:
        labels = []
        for attrs, text in _LINK.findall(fold):
            label = re.search(r'aria-label="([^"]+)"', attrs)
            assert label, (text, attrs)
            labels.append(label.group(1))
            if text == "[diff against previous]":
                assert re.fullmatch(r"Diff against previous for v\d", label.group(1))
                seen["diff"] += 1
            elif text == "go to this post":
                assert re.fullmatch(
                    r"Go to this post: re-post of v\d from \d{4}-\d{2}-\d{2}",
                    label.group(1),
                )
                seen["repost"] += 1
            else:
                assert label.group(1) == f"Go to revision {text}"
                seen["version"] += 1
        assert len(labels) == len(set(labels)), labels
    # Count executions: each kind of link was actually checked.
    assert all(seen.values()), seen
    assert seeded  # the seed ran
    status = re.search(r'<a href="[^"]+" aria-label="([^"]+)">\[go to v2\]</a>', page)
    assert status and status.group(1) == "Go to v2, which supersedes this revision"
