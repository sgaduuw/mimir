"""#1302: a reader who opens an article-id `/api/` fragment as a page is sent
to the message page, and no page links a fragment. Search engines had listed
these fragments and sent readers to bare, unstyled HTML."""

import re

import pytest

from tests.test_routes.test_thread_tabs import _seed_two_versions

NAVIGATION = {"Sec-Fetch-Dest": "document", "Sec-Fetch-Mode": "navigate"}
HTMX = {"HX-Request": "true", "Sec-Fetch-Dest": "empty"}
ENDPOINTS = ["metadata", "body", "related"]


@pytest.mark.parametrize("endpoint", ENDPOINTS)
def test_a_navigation_to_a_fragment_moves_to_the_message_page(
    client, tmp_path, endpoint
):
    seeded = _seed_two_versions(tmp_path, 2)
    aid, message_url = seeded["p1@x"]
    url = f"/api/alpha/{endpoint}/{aid}"

    r = client.get(url, headers=NAVIGATION)
    assert r.status_code == 301
    assert r.headers["Location"] == message_url
    # A cached 301 would also redirect the page's own htmx fetch of this URL.
    assert r.headers["Cache-Control"] == "no-store"
    assert client.get(message_url).status_code == 200


@pytest.mark.parametrize("endpoint", ENDPOINTS)
@pytest.mark.parametrize("headers", [HTMX, {}], ids=["htmx", "no-fetch-metadata"])
def test_htmx_and_scripts_still_get_the_fragment(client, tmp_path, endpoint, headers):
    seeded = _seed_two_versions(tmp_path, 2)
    aid, _ = seeded["p1@x"]
    r = client.get(f"/api/alpha/{endpoint}/{aid}", headers=headers)
    assert r.status_code == 200
    assert "<html" not in r.get_data(as_text=True).lower()  # a fragment, not a page
    assert r.headers["X-Robots-Tag"] == "noindex"
    assert {"sec-fetch-dest", "hx-request"} <= {
        v.strip().lower() for v in r.headers["Vary"].split(",")
    }


@pytest.mark.parametrize("endpoint", ENDPOINTS)
def test_a_navigation_to_an_unknown_article_still_404s(client, tmp_path, endpoint):
    _seed_two_versions(tmp_path, 2)
    r = client.get(f"/api/alpha/{endpoint}/999999999", headers=NAVIGATION)
    assert r.status_code == 404


def test_the_thread_page_links_no_fragment(client, tmp_path):
    """Both no-JS fallbacks on the thread page (each message's details and
    each patch's related list) used to be plain links to `/api/`."""
    seeded = _seed_two_versions(tmp_path, 2)
    body = client.get(seeded["c@x"][1] + "/t").get_data(as_text=True)
    # Precondition: the page renders both fallbacks.
    assert "Open message details and related content" in body
    assert "Other recent patches touching these files" in body
    assert re.findall(r'href="(/api/[^"]*)"', body) == []
    # They name the message page instead, as the card's date link does.
    p1 = seeded["p1@x"][1]
    assert f'<a href="{p1}">Open message details and related content</a>' in body
    assert f'<a href="{p1}">Other recent patches touching these files</a>' in body


def _make_dateless(message_id):
    from sqlalchemy import update

    from mimir.extensions import SessionLocal
    from mimir.models import Article

    with SessionLocal() as s:
        s.execute(
            update(Article).where(Article.message_id == message_id).values(date=None)
        )
        s.commit()


@pytest.mark.parametrize("endpoint", ENDPOINTS)
def test_a_dateless_article_keeps_its_fragment(client, tmp_path, endpoint):
    """A dateless message has no message page (the route 404s it on
    purpose), so a navigation gets the fragment rather than a 301 to a 404."""
    seeded = _seed_two_versions(tmp_path, 2)
    _make_dateless("p2@x")
    aid, _ = seeded["p2@x"]
    r = client.get(f"/api/alpha/{endpoint}/{aid}", headers=NAVIGATION)
    assert r.status_code == 200


def test_a_dateless_patch_gets_no_fallback_link(client, tmp_path):
    seeded = _seed_two_versions(tmp_path, 2)
    _make_dateless("p2@x")
    aid = seeded["p2@x"][0]
    body = client.get(seeded["c@x"][1] + "/t").get_data(as_text=True)
    start = body.index(f'<details class="patch-detail" id="patch-{aid}"')
    block = body[start : body.index('class="patch-related"', start)]
    assert "<noscript>" not in block
    assert f'id="m{aid}"' in body  # precondition: the dateless message renders
    assert re.findall(r'href="(/api/[^"]*)"', body) == []
    # Its details fold has no fallback link either (the card's own date
    # link to the dateless path predates #1302 and is out of its scope).
    card = body[body.index(f'id="m{aid}"') :]
    details = card[card.index('class="message-details-content"') :]
    assert details.startswith('class="message-details-content"></div>'), details[:120]
