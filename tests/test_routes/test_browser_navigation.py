"""Optional real-browser regression for HTMX navigation.

Run: uv run --frozen --with playwright pytest -q tests/test_routes/test_browser_navigation.py
Install Chromium once: uv run --with playwright playwright install chromium
CI sets MIMIR_BROWSER_REQUIRED=1 so a missing dependency fails rather than skips.
"""

import re
from threading import Event, Thread

import pytest
from werkzeug.serving import make_server

from mimir.config import settings
from tests._browser import block_external_requests, playwright_api
from tests.test_routes._helpers import build_thread, seed_thread_shape


@pytest.mark.parametrize("width", [390, 1280])
@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_empty_thread_tabs_follow_later_pages_after_htmx_append(
    client, tmp_path, monkeypatch, width, scheme
):
    from tests.test_routes.test_thread_tabs import _seed_tab_pages

    playwright = playwright_api()
    expect = playwright.expect
    monkeypatch.setattr(settings, "thread_view_render_cap", 2)
    seeded = _seed_tab_pages(tmp_path)
    root_path = seeded["root@x"][1] + "/t"
    server = make_server("127.0.0.1", 0, client.application, threaded=True)
    worker = Thread(target=server.serve_forever, daemon=True)
    worker.start()
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        with playwright.sync_playwright() as p, p.chromium.launch() as browser:
            page = browser.new_page(
                viewport={"width": width, "height": 800}, color_scheme=scheme
            )
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto(base + root_path + "#patches")
            expect(page.locator(".tab-empty")).to_be_visible()
            expect(page.locator(".tab-empty a")).to_have_attribute(
                "href", root_path + "/3#patches"
            )
            for number in (2, 3):
                with page.expect_response(
                    lambda r: (
                        r.url == base + root_path + f"/{number}"
                        and r.request.headers.get("hx-request") == "true"
                    )
                ) as response:
                    page.locator(".thread-more a").click()
                assert response.value.status == 200
                expect(page.locator(".thread-message")).to_have_count(number * 2)
                expect(page.locator("#thread-messages")).to_have_attribute(
                    "data-tab", "patches"
                )
                if number == 2:
                    expect(page.locator(".tab-empty a")).to_have_attribute(
                        "href", root_path + "/3#patches"
                    )
                else:
                    expect(page.locator(".tab-empty")).to_be_hidden()
            # Direct page navigation uses the tab fragment too, and only
            # onward pages qualify. The final page must not loop backwards.
            page.goto(base + root_path + "/3#discussion")
            expect(page.locator(".tab-empty a")).to_have_attribute(
                "href", root_path + "/4#discussion"
            )
            page.locator(".tab-empty a").click()
            expect(page).to_have_url(base + root_path + "/4#discussion")
            expect(page.locator(".tab-empty")).to_be_hidden()
            page.locator('[role="tab"][data-tab="patches"]').click()
            expect(page.locator(".tab-empty")).to_be_visible()
            expect(page.locator(".tab-empty a")).to_have_count(0)
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            assert errors == []
    finally:
        server.shutdown()
        worker.join(timeout=5)
        server.server_close()


def test_htmx_navigation_and_progressive_links(client, tmp_path, monkeypatch):
    playwright = playwright_api()
    expect = playwright.expect
    monkeypatch.setattr(settings, "thread_view_render_cap", 5)
    messages = list(build_thread(tmp_path, "alpha", shape="fan_out", size=12).values())
    root_id, root_path = messages[0]
    next_id, next_path = messages[1]
    server = make_server("127.0.0.1", 0, client.application, threaded=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        with playwright.sync_playwright() as p, p.chromium.launch() as browser:
            page = browser.new_page()
            blocked = block_external_requests(page, base)
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto(base + root_path)
            assert page.evaluate("htmx.version") == "4.0.1"
            assert page.evaluate(
                "getComputedStyle(document.documentElement)"
                ".getPropertyValue('--pico-font-family')"
            ).strip()
            page.locator('[data-fold-set="expanded"]').click()
            page.locator("#theme-select").select_option("dark")
            page.evaluate("window.navigationSentinel = 42")

            def expect_message(article_id, path):
                expect(page.locator("#msg")).to_have_attribute(
                    "data-article-id", str(article_id)
                )
                expect(page.locator(".thread-list li.is-active")).to_have_attribute(
                    "data-article-id", str(article_id)
                )
                expect(page).to_have_url(base + path)

            with page.expect_response(
                lambda r: (
                    r.url == base + next_path
                    and r.request.headers.get("hx-request") == "true"
                )
            ) as response:
                page.locator(f'.thread-list a[href="{next_path}"]').click()
            partial = response.value
            assert partial.status == 200
            assert "<!doctype html>" not in partial.text().lower()
            assert "hx-request" in partial.headers["vary"].lower()
            assert partial.headers["etag"]
            expect_message(next_id, next_path)
            assert partial.request.headers["hx-request-type"] == "partial"
            # HTMX 4 restores from the server on every traversal, including
            # repeated visits, without retaining mail bodies in browser storage.
            for navigate, article_id, path in [
                (page.go_back, root_id, root_path),
                (page.go_forward, next_id, next_path),
            ] * 2:
                with page.expect_response(
                    lambda r: (
                        r.url == base + path
                        and r.request.headers.get("hx-history-restore-request")
                        == "true"
                    )
                ) as response:
                    navigate()
                restored = response.value
                assert restored.status == 200
                expect(page.locator("#msg")).to_have_attribute(
                    "data-article-id", str(article_id)
                )
                # The whole page came back: both nav rows, not a fragment.
                expect(page.locator("main > nav.site-nav")).to_be_visible()
                expect(page.locator("main > nav.inbox-nav")).to_be_visible()
                expect_message(article_id, path)
                assert "hx-request" not in restored.request.headers
                assert restored.request.headers["hx-request-type"] == "full"
                assert "<!doctype html>" in restored.text().lower()
                assert "hx-request" in restored.headers["vary"].lower()
                if path == next_path:
                    assert restored.headers["etag"] != partial.headers["etag"]
                expect(page.locator("html")).to_have_attribute(
                    "data-thread-root-id", str(root_id)
                )
                expect(page.locator("html")).to_have_attribute(
                    "data-thread-context", "root" if article_id == root_id else "deep"
                )
                metadata = page.evaluate(
                    """html => {
                    var restored = new DOMParser().parseFromString(html, 'text/html');
                    var selector = 'title, meta[name="description"], meta[name="robots"], link[rel="canonical"], script[type="application/ld+json"]';
                    return [document, restored].map(doc =>
                        Array.from(doc.head.querySelectorAll(selector), node => node.outerHTML));
                }""",
                    restored.text(),
                )
                assert len(metadata[1]) >= 4, (
                    "Fixture needs title, description, robots (canonical when indexable) and JSON-LD"
                )
                assert metadata[0] == metadata[1], (
                    "History left stale document metadata"
                )
                assert page.evaluate("window.navigationSentinel") == 42
                assert (
                    page.evaluate("sessionStorage.getItem('htmx-history-cache')")
                    is None
                )
                assert (
                    page.evaluate("localStorage.getItem('htmx-history-cache')") is None
                )
                expect(page.locator("html")).to_have_attribute("data-theme", "dark")
                expect(page.locator("#theme-select")).to_have_value("dark")
                expect(page.locator("html")).to_have_attribute(
                    "data-thread-fold", "expanded"
                )
                page.keyboard.press("?")
                expect(page.locator("#keyboard-help")).to_be_visible()
                # The backdrop closes the newly restored dialog too.
                page.locator("#keyboard-help").click(position={"x": 1, "y": 1})
                expect(page.locator("#keyboard-help")).to_be_hidden()

            page.locator('[data-fold-set="closed"]').click()
            expect(page.locator("html")).to_have_attribute("data-thread-fold", "closed")
            page.locator('[data-fold-set="expanded"]').click()
            expect(page.locator("html")).to_have_attribute(
                "data-thread-fold", "expanded"
            )

            page.keyboard.press("k")
            expect_message(root_id, root_path)
            page.keyboard.press("j")
            expect_message(next_id, next_path)

            # A failed swap must preserve the currently readable message.
            page.evaluate(
                """() => document.body.addEventListener('htmx:response:error',
                () => { document.body.dataset.responseError = 'received'; },
                {once: true})"""
            )
            page.evaluate("""() => {
                document.body.insertAdjacentHTML('beforeend',
                    '<div id="failure-oob">unchanged</div>');
                document.addEventListener('htmx:finally:request', () => {
                    document.documentElement.dataset.failedRequestFinished = 'true';
                }, {once: true});
            }""")
            page.route(
                base + root_path,
                lambda route: route.fulfill(
                    status=500,
                    content_type="text/html",
                    body='<article id="msg" data-article-id="error">Error</article>'
                    '<div id="failure-oob" hx-swap-oob="outerHTML">changed</div>',
                ),
            )
            with page.expect_response(lambda r: r.status == 500):
                page.keyboard.press("k")
            expect(page.locator("body")).to_have_attribute(
                "data-response-error", "received"
            )
            expect(page.locator("html")).to_have_attribute(
                "data-failed-request-finished", "true"
            )
            expect_message(next_id, next_path)
            expect(page.locator("#failure-oob")).to_have_text("unchanged")
            page.unroute(base + root_path)
            assert not errors, errors

            later_id, later_path = messages[5]
            flat_view = page.get_by_role(
                "link", name=re.compile("Read the whole thread"), exact=True
            )
            for article_id, path, destination in [
                (later_id, later_path, root_path + "/t/2"),
                (root_id, root_path, root_path + "/t"),
                (later_id, later_path, root_path + "/t/2"),
            ]:
                page.locator(f'.thread-list a[href="{path}"]').click()
                expect_message(article_id, path)
                expect(flat_view).to_have_attribute(
                    "href", destination + f"#m{article_id}"
                )
            page.get_by_role(
                "link", name=re.compile("Read the whole thread"), exact=True
            ).click()
            expect(page).to_have_url(base + root_path + f"/t/2#m{later_id}")
            expect(page.locator(f"#m{later_id}")).to_be_visible()

            page.goto(base + "/alpha/")
            recent = page.locator("section").filter(
                has=page.get_by_role("heading", name="Recent messages", exact=True)
            )
            expect(recent.locator("li:not(.recent-more-trigger)")).to_have_count(10)
            recent.get_by_role("button", name="Load more", exact=True).click()
            expect(recent.locator("li")).to_have_count(15)
            expect(recent.locator(".recent-more-trigger")).to_have_count(0)

            thread_path = root_path + "/t"
            page.goto(base + root_path)
            page.get_by_role(
                "link", name=re.compile("Read the whole thread"), exact=True
            ).click()
            expect(page).to_have_url(base + thread_path + f"#m{root_id}")
            expect(page.locator(".thread-message")).to_have_count(5)
            page.locator(".thread-more a").click()
            expect(page.locator(".thread-message")).to_have_count(10)
            page.locator(".thread-more a").click()
            expect(page.locator(".thread-message")).to_have_count(12)
            expect(page.locator(".thread-more")).to_have_count(0)
            assert not errors, errors

            with browser.new_context(java_script_enabled=False) as context:
                plain = context.new_page()
                plain.goto(base + root_path)
                plain.locator(f'.thread-list a[href="{next_path}"]').click()
                expect(plain.locator("#msg")).to_have_attribute(
                    "data-article-id", str(next_id)
                )
                plain.get_by_role(
                    "link", name=re.compile("Read the whole thread"), exact=True
                ).click()
                expect(plain).to_have_url(base + thread_path + f"#m{next_id}")
                next_page = plain.locator(".thread-more a").get_attribute("href")
                plain.locator(".thread-more a").click()
                expect(plain).to_have_url(base + next_page)
                expect(plain.locator(".thread-message")).to_have_count(5)
                expect(plain.locator(f"#m{root_id}")).to_have_count(0)
            assert blocked == [], blocked
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


def test_keyboard_j_stays_on_messages_in_a_windowed_thread(
    client, tmp_path, monkeypatch
):
    """A long thread is windowed (#798). Its gap and footer rows link to
    the thread view; j at the last message shown must not follow them."""
    playwright = playwright_api()
    expect = playwright.expect
    monkeypatch.setattr(settings, "thread_view_render_cap", 5)
    messages = list(build_thread(tmp_path, "alpha", shape="fan_out", size=30).values())
    root_path = messages[0][1]
    last_id, last_path = messages[10]  # the root's 10th reply, the last shown
    server = make_server("127.0.0.1", 0, client.application, threaded=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        with playwright.sync_playwright() as p, p.chromium.launch() as browser:
            page = browser.new_page()
            page.goto(base + root_path)
            page.locator('[data-fold-set="expanded"]').click()
            # Precondition: the row after the last reply is a gap row.
            expect(page.locator(".thread-list li.thread-gap a")).to_have_count(1)
            page.locator(f'.thread-list a[href="{last_path}"]').click()
            expect(page.locator(".thread-list li.is-active")).to_have_attribute(
                "data-article-id", str(last_id)
            )

            page.keyboard.press("j")
            page.wait_for_timeout(500)

            expect(page).to_have_url(base + last_path)
            expect(page.locator("#msg")).to_have_attribute(
                "data-article-id", str(last_id)
            )
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


def test_an_in_page_jump_into_an_appended_page_names_that_page(
    client, tmp_path, monkeypatch
):
    """After "Next" appends page 2, a "replied to" link or an outline row to
    a message on it scrolls in place (#1035), and the address bar names
    page 2: setting only the hash kept page 1's path, so a copied address
    or a reload lost the message (3.39.0 release review)."""
    playwright = playwright_api()
    expect = playwright.expect
    monkeypatch.setattr(settings, "thread_view_render_cap", 2)
    messages = list(build_thread(tmp_path, "alpha", shape="chain", size=6).values())
    root_path = messages[0][1]
    page1, page2 = root_path + "/t", root_path + "/t/2"
    on_page2 = [messages[2][0], messages[3][0]]
    server = make_server("127.0.0.1", 0, client.application, threaded=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        with playwright.sync_playwright() as p, p.chromium.launch() as browser:
            page = browser.new_page()
            page.goto(base + page1)
            # Precondition: page 1 does not hold the messages of page 2.
            expect(page.locator(f"#m{on_page2[0]}")).to_have_count(0)
            # A marker a full load would wipe.
            page.evaluate("window.stayed = true")
            page.locator(f'.thread-more a[href="{page2}"]').click()
            expect(page.locator(f"#m{on_page2[1]}")).to_be_attached()
            # A clicked permalink scrolls in place, while the address bar
            # still names page 1 (on page 2 already, the browser's own
            # fragment navigation would pass without the script).
            expect(page).to_have_url(base + page1)
            page.locator(f"#m{on_page2[1]} a.permalink").click()
            expect(page).to_have_url(f"{base}{page2}#m{on_page2[1]}")
            assert page.evaluate("window.stayed") is True
            page.goto(base + page1)
            page.evaluate("window.stayed = true")
            page.locator(f'.thread-more a[href="{page2}"]').click()
            expect(page.locator(f"#m{on_page2[1]}")).to_be_attached()
            # The chain's 4th message answers the 3rd, both on page 2.
            page.locator(f"#m{on_page2[1]} .replied-to a").click()
            expect(page).to_have_url(f"{base}{page2}#m{on_page2[0]}")
            expect(page.locator(f"#m{on_page2[0]}")).to_be_in_viewport()
            page.evaluate("document.querySelector('.thread-outline').open = true")
            page.locator(f'.thread-outline a[href="{page2}#m{on_page2[1]}"]').click()
            expect(page).to_have_url(f"{base}{page2}#m{on_page2[1]}")
            assert page.evaluate("window.stayed") is True
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


def test_an_in_page_jump_opens_the_tab_that_holds_the_message(
    client, tmp_path, monkeypatch
):
    """On the Patches tab, an outline row to a reply on an appended page
    opens Discussion: the jump pushes the URL, which fires no hashchange,
    so thread-anchors.js sends one for thread-tabs.js. Written by the
    3.39.0 fix review, red with that dispatch removed."""
    playwright = playwright_api()
    expect = playwright.expect
    from mimir.extensions import SessionLocal
    from mimir.models import Article

    monkeypatch.setattr(settings, "thread_view_render_cap", 3)
    edges = [
        ("cov@x", None),
        ("p1@x", "cov@x"),
        ("p2@x", "cov@x"),
        ("p3@x", "cov@x"),
        ("rev@x", "p1@x"),
        ("rev2@x", "rev@x"),
    ]
    seeded = seed_thread_shape(tmp_path, "alpha", edges)
    with SessionLocal() as s:
        for pos, mid in enumerate(["cov@x", "p1@x", "p2@x", "p3@x"]):
            a = s.get(Article, seeded[mid][0])
            a.subject = f"[PATCH v2 {pos}/3] foo: part {pos}"
            a.patch_series_key = "t" * 40
            a.patch_series_version = "v2"
            a.patch_series_position = pos
        s.commit()
    page1 = seeded["cov@x"][1] + "/t"
    reply = seeded["rev2@x"][0]
    server = make_server("127.0.0.1", 0, client.application, threaded=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        with playwright.sync_playwright() as p, p.chromium.launch() as browser:
            page = browser.new_page()
            page.goto(base + page1)
            page.evaluate("window.threadHistorySentinel = 42")
            expect(page.locator(".thread-tabs")).to_be_visible()
            more = page.locator(".thread-more a")
            page2 = more.get_attribute("href")
            more.click()
            expect(page.locator(f"#m{reply}")).to_be_attached()
            page.locator('[role="tab"][data-tab="patches"]').click()
            # Precondition: the reply is hidden, and its row names page 2.
            expect(page.locator(f"#m{reply}")).to_be_hidden()
            page.evaluate("document.querySelector('.thread-outline').open = true")
            row = page.locator(f'.thread-outline a[href="{page2}#m{reply}"]')
            expect(row).to_have_count(1)
            row.click()
            expect(page.locator("#thread-messages")).to_have_attribute(
                "data-tab", "discussion"
            )
            expect(page.locator(f"#m{reply}")).to_be_in_viewport()
            expect(page).to_have_url(f"{base}{page2}#m{reply}")
            # Back replaces the appended rows with page 1. Forward must fetch
            # page 2 again, including after a tab changes that history entry.
            for cycle in range(2):
                for navigate, path, fragment in (
                    (page.go_back, page1, "patches"),
                    (
                        page.go_forward,
                        page2,
                        f"m{reply}" if cycle == 0 else "discussion",
                    ),
                ):
                    with page.expect_response(
                        lambda r: (
                            r.url == base + path
                            and r.request.headers.get("hx-history-restore-request")
                            == "true"
                        )
                    ) as restored:
                        navigate()
                    assert restored.value.status == 200
                    assert "hx-request" not in restored.value.request.headers
                    assert restored.value.request.headers["hx-request-type"] == "full"
                    assert "<!doctype html>" in restored.value.text().lower()
                    expect(page).to_have_url(f"{base}{path}#{fragment}")
                    expect(page.locator(".thread-message")).to_have_count(3)
                    if path == page1:
                        expect(page.locator(f"#m{reply}")).to_have_count(0)
                        expect(page.locator("#thread-messages")).to_have_attribute(
                            "data-tab", "patches"
                        )
                    else:
                        expect(page.locator(f"#m{reply}")).to_be_visible()
                        expect(page.locator("#thread-messages")).to_have_attribute(
                            "data-tab", "discussion"
                        )
                        if cycle == 0:
                            expect(page.locator(f"#m{reply}")).to_be_in_viewport()
                    assert page.evaluate("window.threadHistorySentinel") == 42
                page.locator('[role="tab"][data-tab="patches"]').click()
                expect(page.locator(f"#m{reply}")).to_be_hidden()
                page.locator('[role="tab"][data-tab="discussion"]').click()
                expect(page.locator(f"#m{reply}")).to_be_visible()
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


@pytest.mark.parametrize("width", [390, 1280])
@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_message_reader_navigation_scrolls_from_the_tree_to_the_new_mail(
    client, tmp_path, monkeypatch, width, scheme
):
    """The tree sits below a long body. Its swap must bring #msg back into
    view, rather than leaving the reader where the old tree was."""
    import mimir.web.routes.message as message_route

    playwright = playwright_api()
    seeded = seed_thread_shape(
        tmp_path,
        "alpha",
        [
            ("root@x", None),
            ("reply@x", "root@x"),
            ("hidden@x", "reply@x"),
            ("sibling@x", "root@x"),
        ],
    )
    monkeypatch.setattr(settings, "thread_view_render_cap", 2)
    real = message_route.read_message

    def long_body(*args):
        parsed = real(*args)
        return parsed.model_copy(
            update={"body": "\n".join(f"    code line {i}" for i in range(150))}
        )

    monkeypatch.setattr(message_route, "read_message", long_body)
    server = make_server("127.0.0.1", 0, client.application, threaded=True)
    worker = Thread(target=server.serve_forever, daemon=True)
    worker.start()
    base = f"http://127.0.0.1:{server.server_port}"
    root_id, root_url = seeded["root@x"]
    reply_id, reply_url = seeded["reply@x"]
    try:
        with playwright.sync_playwright() as p, p.chromium.launch() as browser:
            page = browser.new_page(
                viewport={"width": width, "height": 800}, color_scheme=scheme
            )
            page.goto(base + root_url)
            assert page.evaluate("htmx.version") == "4.0.1"
            playwright.expect(page.locator("html")).to_have_attribute(
                "data-thread-fold", "partial"
            )
            for mode, label in (
                ("closed", "Summary"),
                ("partial", "Compact"),
                ("expanded", "Expanded"),
            ):
                button = page.locator(f'[data-fold-set="{mode}"]')
                playwright.expect(button).to_have_text(label)
                assert button.bounding_box()["height"] >= 44
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            # Direct replies also start with a visible tree; first paint
            # must not create a saved preference that overrides later views.
            page.goto(base + reply_url)
            playwright.expect(page.locator("html")).to_have_attribute(
                "data-thread-fold", "partial"
            )
            assert (
                page.evaluate(f"localStorage.getItem('mimir.fold.{root_id}')") is None
            )
            page.goto(base + root_url)
            assert (
                page.locator("#msg").bounding_box()["y"]
                < page.locator(".thread-context").bounding_box()["y"]
            )
            page.locator('[data-fold-set="expanded"]').click()
            link = page.locator(
                f'.thread-list li[data-article-id="{reply_id}"] > a'
            ).first
            link.scroll_into_view_if_needed()
            assert page.locator("#msg").bounding_box()["y"] < -500
            link.click()
            playwright.expect(page.locator("#msg")).to_have_attribute(
                "data-article-id", str(reply_id)
            )
            # Polled from Python: `wait_for_function(<string>)` evals in the
            # page, which the CSP (no 'unsafe-eval') refuses.
            for _ in range(50):
                top = page.evaluate(
                    "document.getElementById('msg').getBoundingClientRect().top"
                )
                if -1 <= top < 300:
                    break
                page.wait_for_timeout(100)
            else:
                raise AssertionError(f"#msg not scrolled into view, top={top}")
            playwright.expect(page).to_have_url(base + reply_url)
            assert page.locator('#msg [rel="prev"]').get_attribute("href") == root_url
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            sibling_id, sibling_url = seeded["sibling@x"]
            next_link = page.locator('#msg [data-message-nav="next"]')
            playwright.expect(next_link).to_have_attribute("href", sibling_url)
            playwright.expect(next_link).to_have_attribute("hx-get", sibling_url)
            next_link.click()
            playwright.expect(page.locator("#msg")).to_have_attribute(
                "data-article-id", str(sibling_id)
            )
            playwright.expect(
                page.locator('#msg [data-message-nav="next"]')
            ).to_have_attribute("aria-disabled", "true")
            page.keyboard.press("j")
            playwright.expect(page.locator("#msg")).to_have_attribute(
                "data-article-id", str(sibling_id)
            )
            page.keyboard.press("k")
            playwright.expect(page.locator("#msg")).to_have_attribute(
                "data-article-id", str(reply_id)
            )
            page.keyboard.press("k")
            playwright.expect(page.locator("#msg")).to_have_attribute(
                "data-article-id", str(root_id)
            )
            with browser.new_context(
                java_script_enabled=False, viewport={"width": width, "height": 800}
            ) as context:
                plain = context.new_page()
                plain.goto(base + root_url)
                plain.locator('#msg [rel="next"]').click()
                playwright.expect(plain).to_have_url(base + reply_url)
                playwright.expect(plain.locator("#msg")).to_have_attribute(
                    "data-article-id", str(reply_id)
                )
    finally:
        server.shutdown()
        worker.join(timeout=5)
        server.server_close()


def test_series_diff_htmx_navigation_history_failures_and_native_form(
    client, tmp_path, monkeypatch
):
    """Real HTMX DOM swaps must keep successive targets, history and chrome aligned."""
    playwright = playwright_api()
    expect = playwright.expect
    from flask import request
    from sqlalchemy import select

    from mimir.extensions import SessionLocal
    from mimir.models import Article, Inbox
    from tests.test_routes._helpers import _ingest_series_pair
    from tests.test_routes.test_series_diff import _file_in_beta

    def posting(version):
        cover = f"v{version}-cover@htmx"
        prefix = "PATCH" if version == 1 else f"PATCH v{version}"
        return [
            (
                cover,
                f"[{prefix} 0/3] browser series",
                None,
                f"cover {version}\n".encode(),
                "Alice <a@example>",
            ),
            *[
                (
                    f"v{version}-{pos}@htmx",
                    f"[{prefix} {pos}/3] change {pos}",
                    cover,
                    f"version {version} patch {pos}\n".encode(),
                    "Alice <a@example>",
                )
                for pos in range(1, 4)
            ],
        ]

    key = _ingest_series_pair(tmp_path, "alpha", posting(1), posting(2) + posting(3))
    _file_in_beta(tmp_path, ["v2-2@htmx"])
    with SessionLocal() as session:
        beta = session.scalar(select(Inbox).where(Inbox.name == "beta"))
        target = session.scalar(
            select(Article).where(Article.message_id == "v2-2@htmx")
        )
        target.canonical_inbox_id = beta.id
        session.commit()

    def path(pos, inbox="alpha", older="v1", newer="v2"):
        return f"/{inbox}/series/{key}/diff?from={older}&to={newer}&pos={pos}"

    slow_started, release_slow, slow_finished, delay_enabled = (
        Event(),
        Event(),
        Event(),
        Event(),
    )
    original_view = client.application.view_functions["web.series_diff"]

    def delayed_diff(*args, **kwargs):
        if (
            delay_enabled.is_set()
            and request.args.get("pos") == "3"
            and request.headers.get("HX-Request") == "true"
        ):
            delay_enabled.clear()
            slow_started.set()
            try:
                assert release_slow.wait(10), "Overlapping request was not released"
                return original_view(*args, **kwargs)
            finally:
                slow_finished.set()
        return original_view(*args, **kwargs)

    monkeypatch.setitem(
        client.application.view_functions, "web.series_diff", delayed_diff
    )
    error_html = (
        client.get(path(3))
        .get_data(as_text=True)
        .replace(
            "</body>",
            '<div id="failure-oob" hx-swap-oob="outerHTML">changed</div></body>',
        )
    )
    server = make_server("127.0.0.1", 0, client.application, threaded=True)
    worker = Thread(target=server.serve_forever, daemon=True)
    worker.start()
    base = f"http://127.0.0.1:{server.server_port}"
    monkeypatch.setattr(settings, "site_base_url", base)
    try:
        with playwright.sync_playwright() as p, p.chromium.launch() as browser:
            page = browser.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto(base + path("cover"))
            assert page.evaluate("htmx.version") == "4.0.1"
            # Amplify HTMX's default binding delay: the diff explicitly settles
            # immediately so fast keyboard actions cannot click unbound links.
            assert page.evaluate("htmx.config.defaultSettleDelay = 250") == 250
            page.evaluate("window.diffNavigationSentinel = 42")
            page.locator("#theme-select").select_option("dark")

            def expect_position(
                pos, inbox="alpha", older="v1", newer="v2", canonical_inbox=None
            ):
                expected = path(pos, inbox, older, newer)
                expect(page).to_have_url(base + expected)
                expect(page.locator("#series-diff")).to_have_attribute(
                    "data-position", str(pos)
                )
                expect(page.locator("#series-diff-position")).to_have_value(str(pos))
                expect(
                    page.locator('.series-diff-pager button[type="submit"]')
                ).to_be_hidden()
                expect(page.locator("main")).to_have_count(1)
                expect(page.locator("html")).to_have_attribute(
                    "data-nav-up", f"/{inbox}/"
                )
                expect(
                    page.locator(".inbox-nav > ul").first.locator("a").first
                ).to_have_attribute("href", f"/{inbox}/")
                expect(page.locator('link[rel="canonical"]')).to_have_attribute(
                    "href",
                    base + path(pos, canonical_inbox or inbox, older, newer),
                )
                label = "cover letter" if pos == "cover" else f"patch {pos}"
                expect(page).to_have_title(
                    re.compile(re.escape(f"{older}→{newer} diff ({label})"))
                )
                expect(page.locator('meta[name="description"]')).to_have_attribute(
                    "content", re.compile(re.escape(label))
                )
                expect(page.locator('meta[property="og:title"]')).to_have_attribute(
                    "content", page.title()
                )
                expect(
                    page.locator('link[type="application/atom+xml"]')
                ).to_have_attribute("href", f"/{inbox}/feed.atom")
                expect(page.locator("#theme-select")).to_have_value("dark")
                assert page.evaluate("window.diffNavigationSentinel") == 42, (
                    "navigation reloaded the document"
                )

            with page.expect_response(lambda r: r.url == base + path(1)) as response:
                page.locator('.series-diff-pager a[rel="next"]').click()
            expect_position(1)
            assert response.value.request.headers.get("hx-request") == "true"
            assert response.value.request.headers["hx-request-type"] == "full"
            assert "<!doctype html>" in response.value.text().lower()
            expect(page.locator("#series-diff")).to_be_focused()
            page.keyboard.press("j")
            expect_position(2, "beta")
            page.keyboard.press("j")
            expect_position(3)
            page.keyboard.press("k")
            expect_position(2, "beta")
            page.go_back()
            expect_position(3)
            page.go_forward()
            expect_position(2, "beta")

            # Every history restoration requests the full representation.
            with page.expect_response(lambda r: r.url == base + path(3)) as restored:
                page.go_back()
            assert (
                restored.value.request.headers.get("hx-history-restore-request")
                == "true"
            )
            assert "hx-request" not in restored.value.request.headers
            assert restored.value.request.headers["hx-request-type"] == "full"
            assert "<!doctype html>" in restored.value.text().lower()
            assert page.evaluate("sessionStorage.getItem('htmx-history-cache')") is None
            expect_position(3)
            page.locator("#series-diff-position").select_option("1")
            expect_position(1)

            # Completion, rather than response headers alone, proves a rejected
            # response cannot later push history or modify OOB chrome.
            page.evaluate("""() => {
                document.body.insertAdjacentHTML('beforeend',
                    '<div id="failure-oob">unchanged</div>');
                document.addEventListener('htmx:finally:request', () => {
                    document.documentElement.dataset.requestFinished = 'true';
                });
            }""")
            for status in (404, 500):
                page.evaluate("delete document.documentElement.dataset.requestFinished")
                page.route(
                    base + path(3),
                    lambda route: route.fulfill(
                        status=status, content_type="text/html", body=error_html
                    ),
                )
                with page.expect_response(lambda r: r.url == base + path(3)):
                    page.locator("#series-diff-position").select_option("3")
                expect(page.locator("html")).to_have_attribute(
                    "data-request-finished", "true"
                )
                assert page.url == base + path(1), "failed response changed the URL"
                expect_position(1)
                expect(page.locator("#failure-oob")).to_have_text("unchanged")
                page.unroute(base + path(3))
            page.evaluate("delete document.documentElement.dataset.requestFinished")
            page.route(base + path(3), lambda route: route.abort())
            with page.expect_event(
                "requestfailed", predicate=lambda r: r.url == base + path(3)
            ):
                page.locator("#series-diff-position").select_option("3")
            expect(page.locator("html")).to_have_attribute(
                "data-request-finished", "true"
            )
            expect_position(1)
            expect(page.locator("#failure-oob")).to_have_text("unchanged")
            page.unroute(base + path(3))

            # Hold an earlier request on the server while another link wins.
            # Different source anchors must share the inherited replace policy.
            delay_enabled.set()
            page.locator(".series-diff-overview a").last.click()
            assert slow_started.wait(5), "Earlier diff request never started"
            with page.expect_event(
                "requestfailed", predicate=lambda r: r.url == base + path(3)
            ):
                page.locator(".series-diff-overview a").first.click()
            expect_position("cover")
            release_slow.set()
            assert slow_finished.wait(5), "Earlier diff request never finished"
            expect_position("cover")
            page.locator("#series-diff-position").select_option("1")
            expect_position(1)

            # The enhanced picker replaces Go, including after swaps and history.
            page.locator("#series-diff-position").select_option("2")
            expect_position(2, "beta")
            page.locator(".series-diff-pairs a").click()
            expect_position(2, older="v2", newer="v3")
            page.locator(".series-diff-overview a").first.click()
            expect_position("cover", older="v2", newer="v3")
            page.keyboard.press("?")
            page.keyboard.press("j")
            expect_position("cover", older="v2", newer="v3")
            page.keyboard.press("Escape")
            page.locator("#series-diff-position").focus()
            page.keyboard.press("j")
            expect_position("cover", older="v2", newer="v3")
            assert not errors, errors

            with browser.new_context(java_script_enabled=False) as context:
                plain = context.new_page()
                plain.goto(base + path("cover"))
                plain.locator('.series-diff-pager a[rel="next"]').click()
                expect(plain).to_have_url(base + path(1))
                plain.locator("#series-diff-position").select_option("2")
                plain.locator('.series-diff-pager button[type="submit"]').click()
                expect(plain).to_have_url(base + path(2))
                expect(plain.locator("#series-diff")).to_have_attribute(
                    "data-position", "2"
                )
    finally:
        release_slow.set()
        server.shutdown()
        worker.join(timeout=5)
        server.server_close()


def test_a_revision_link_in_a_message_details_fragment_scrolls_in_place(
    client, tmp_path, monkeypatch
):
    """A re-post of a patch sits in the same thread as the patch, on a
    later page. Its link in the patch's details fragment names that thread
    page and the message's anchor. With the page already appended by HTMX,
    a click scrolls to it without loading the page again (#1035). Red with
    `.revisions-fold a` out of thread-anchors.js."""
    playwright = playwright_api()
    expect = playwright.expect
    from tests.test_routes.test_revision_links import _seed_with_repost

    monkeypatch.setattr(settings, "thread_view_render_cap", 4)
    seeded = _seed_with_repost(tmp_path)
    page1 = seeded["c@x"][1] + "/t"
    page2 = seeded["c@x"][1] + "/t/2"
    repost = seeded["pp2@x"][0]
    server = make_server("127.0.0.1", 0, client.application, threaded=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        with playwright.sync_playwright() as p, p.chromium.launch() as browser:
            page = browser.new_page()
            page.goto(base + page1)
            # Precondition: the re-post is not on page 1 until page 2 is appended.
            expect(page.locator(f"#m{repost}")).to_have_count(0)
            page.locator(f'.thread-more a[href="{page2}"]').click()
            expect(page.locator(f"#m{repost}")).to_be_attached()
            # A marker a full load would wipe.
            page.evaluate("window.stayed = true")
            page.locator('[role="tab"][data-tab="patches"]').click()
            card = page.locator(f"#m{seeded['p2@x'][0]}")
            card.locator("details.thread-message-details > summary").click()
            card.locator(".message-details-content .revisions-fold > summary").click()
            link = card.locator(
                ".message-details-content a", has_text="go to this post"
            )
            expect(link).to_have_attribute("href", f"{page2}#m{repost}")
            link.click()
            expect(page).to_have_url(f"{base}{page2}#m{repost}")
            assert page.evaluate("window.stayed") is True
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


@pytest.mark.parametrize("width", [390, 1280])
def test_a_tap_on_the_inbox_rows_subsystems_label_opens_its_menu(
    client, tmp_path, width
):
    """A real click, not a forced one: Playwright refuses a click whose
    point lands on another element. On phones Pico left the <details>
    inline around the 44 px flex summary, so the click landed on the
    <details>, which does not toggle (seen while building the two-row
    nav). Both rows must also fit the width without a sideways scroll."""
    from tests.test_routes._helpers import _ingest_one_article

    playwright = playwright_api()
    expect = playwright.expect
    _, msg_url = _ingest_one_article(tmp_path, "alpha", "dd-tap@example.com")
    server = make_server("127.0.0.1", 0, client.application, threaded=True)
    worker = Thread(target=server.serve_forever, daemon=True)
    worker.start()
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        with playwright.sync_playwright() as p, p.chromium.launch() as browser:
            page = browser.new_page(viewport={"width": width, "height": 800})
            block_external_requests(page, base)
            page.goto(base + msg_url)
            menu = page.locator("#subsystems-dd-menu")
            expect(menu).to_be_hidden()
            page.locator(".inbox-nav .subsystems-dd summary").click(timeout=5000)
            expect(menu).to_be_visible()
            expect(menu.locator('a[href="/subsystems/"]')).to_be_visible()
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    finally:
        server.shutdown()
        worker.join(timeout=5)
        server.server_close()


def _serve(client):
    server = make_server("127.0.0.1", 0, client.application, threaded=True)
    worker = Thread(target=server.serve_forever, daemon=True)
    worker.start()
    return server, worker, f"http://127.0.0.1:{server.server_port}"


def _stop(server, worker):
    server.shutdown()
    worker.join(timeout=5)
    server.server_close()


def test_a_section_link_looks_different_from_an_unmarked_one(client, session):
    """`nav-section` once set `color: var(--pico-color)`, which Pico points
    at the primary on every <a>, so it rendered exactly like an unmarked
    link and a class-presence test could not see it. Compare computed
    styles in a real browser instead, on a page under each of two
    sections, and against the aria-current look too."""
    from mimir.models import Subsystem, SubsystemMaintainer

    sub = Subsystem(name="ALPHA DRIVER", status="Maintained")
    session.add(sub)
    session.flush()
    session.add(
        SubsystemMaintainer(
            subsystem_id=sub.id, role="M", name="Alice", address="alice@kernel.org"
        )
    )
    session.commit()
    playwright = playwright_api()
    server, worker, base = _serve(client)
    style = """a => { const s = getComputedStyle(a);
      return [s.color, s.fontWeight, s.textDecorationLine].join('|'); }"""
    try:
        with playwright.sync_playwright() as p, p.chromium.launch() as browser:
            page = browser.new_page(viewport={"width": 1280, "height": 800})
            block_external_requests(page, base)
            looks = {}
            for path, marked in (
                ("/maintainers/alice@kernel.org", "/maintainers/"),
                ("/merge-window/history", "/merge-window"),
            ):
                page.goto(base + path)
                links = page.locator(".site-nav .nav-sections a")
                section = page.locator(f'.site-nav a[href="{marked}"]')
                assert section.get_attribute("class") == "nav-section"  # precondition
                plain = links.filter(has_not=page.locator(".nav-section")).first
                looks[path] = (section.evaluate(style), plain.evaluate(style))
            page.goto(base + "/maintainers/")
            current = page.locator('.site-nav a[aria-current="page"]').evaluate(style)
    finally:
        _stop(server, worker)
    for path, (section, plain) in looks.items():
        assert section != plain, path
        assert section != current, path


def test_both_nav_rows_stay_within_their_phone_height_budget(client, session, tmp_path):
    """No menu toggle means the rows are always on screen on a phone, the
    agreed trade-off. Measured 2026-11-16 at 390 px with `linux-arm-kernel`
    (the list row wraps to two lines): 254 px for both rows together. The
    ceiling allows small drift and fails on one more 44 px row."""
    from mimir.models import Inbox
    from tests.test_routes._helpers import _ingest_one_article

    session.add(
        Inbox(
            name="linux-arm-kernel",
            mirror_path="/tmp/linux-arm-kernel",
            upstream_url="https://example.com/linux-arm-kernel",
        )
    )
    session.commit()
    _, msg_url = _ingest_one_article(tmp_path, "linux-arm-kernel", "tall@example.com")
    playwright = playwright_api()
    server, worker, base = _serve(client)
    try:
        with playwright.sync_playwright() as p, p.chromium.launch() as browser:
            page = browser.new_page(viewport={"width": 390, "height": 800})
            block_external_requests(page, base)
            page.goto(base + msg_url)
            heights = page.evaluate(
                """() => ['.site-nav', '.inbox-nav'].map(
                     s => document.querySelector(s).getBoundingClientRect().height)"""
            )
    finally:
        _stop(server, worker)
    # Precondition: the long name really wraps the list row past one line.
    assert heights[1] > 2 * 44, heights
    assert sum(heights) <= 272, heights
