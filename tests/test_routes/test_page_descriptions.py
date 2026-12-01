"""Every page but `/` describes itself (#1289).

Search engines flag a meta description shared across pages as a duplicate,
and base.html's default is the home page's tagline, so a page that falls
back to it says nothing about itself. The directory pages carry data in
their head as a result, so each sends a body-digest ETag.
"""

import re
from pathlib import Path

import pytest

from mimir.seo import DEFAULT_SITE_DESCRIPTION
from mimir.seo.descriptions import DESCRIPTION_MAX
from tests._dom import parse
from tests.test_routes.test_front_page import _warm_volumes, recent  # noqa: F401

TEMPLATES = Path(__file__).resolve().parents[2] / "mimir" / "templates"


def _description(response) -> str:
    assert response.status_code == 200
    return (
        parse(response.get_data(as_text=True))
        .find("meta", name="description")
        .attrs["content"]
    )


def test_only_the_home_page_inherits_the_default_description():
    """A new page template cannot fall back to the home page's text."""
    extending = sorted(
        path.name
        for path in TEMPLATES.glob("*.html")
        if re.search(r"{%-?\s*extends\s+\"base\.html\"", path.read_text())
    )
    # Precondition: the glob found the page templates at all.
    assert "index.html" in extending and len(extending) > 20
    inheriting = [
        name
        for name in extending
        if not re.search(
            r"{%-?\s*block\s+meta_description\b", (TEMPLATES / name).read_text()
        )
    ]
    assert inheriting == ["index.html"]
    assert "super()" not in "".join(
        re.findall(
            r"{%-?\s*block\s+meta_description.*?endblock",
            "".join(p.read_text() for p in TEMPLATES.glob("*.html")),
            re.DOTALL,
        )
    )


def _subsystem_rows():
    rows = [
        {
            "name": name,
            "path": f"/alpha/subsystems/{name.lower().replace(' ', '%20')}/",
            "inbox_name": "alpha",
            "message_count": count,
        }
        for name, count in [
            ("ALPHA DRIVER", 5),
            ("BETA CORE", 40),
            ("GAMMA BUS", 12),
            ("DELTA FS", 0),
        ]
    ]
    rows.append({**rows[0], "name": "UNLINKED", "path": None, "message_count": 999})
    return rows


def _maintainer_rows():
    def row(name, address, reviews):
        return {
            "name": name,
            "address": address,
            "path": f"/maintainers/{address}",
            "subsystem_count": 1,
            "review_count": reviews,
        }

    return [
        row("Alice Able", "alice@kernel.org", 9),
        row("Bob Baker", "bob@kernel.org", 30),
        row("Carol Cole", "carol@kernel.org", 0),
        row("Hidden secret@private.test", "secret@private.test", 500),
    ]


@pytest.fixture
def directories(monkeypatch):
    from mimir.web import filters
    from mimir.web.routes import directory_pages

    monkeypatch.setattr(
        filters, "_is_allowlisted", lambda address: address != "secret@private.test"
    )
    monkeypatch.setattr(
        directory_pages,
        "subsystem_directory_rows",
        lambda session: (_subsystem_rows(), True),
    )
    monkeypatch.setattr(
        directory_pages,
        "maintainer_directory_rows",
        lambda session: (_maintainer_rows(), True),
    )


def test_subsystem_root_names_this_weeks_activity_and_the_busiest(client, directories):
    description = _description(client.get("/subsystems/"))
    assert description.startswith(
        "4 of 5 Linux kernel subsystems had messages in the last seven days."
    )
    # The busiest linked ones, busiest first, as the page's own table.
    assert description.endswith("Busiest: beta core, gamma bus, alpha driver.")
    assert len(description) <= DESCRIPTION_MAX


def test_maintainer_root_names_the_most_active_and_hides_unlisted_addresses(
    client, directories
):
    response = client.get("/maintainers/")
    description = _description(response)
    assert description.startswith(
        "3 of 4 Linux kernel maintainers gave review trailers in the last seven days."
    )
    assert description.endswith("Most active: Bob Baker, Alice Able.")
    assert "secret@private.test" not in response.get_data(as_text=True)


def test_directory_letter_and_search_pages_describe_their_slice(client, directories):
    assert _description(client.get("/subsystems/b/")) == (
        "Linux kernel subsystems starting with B: 1 of 5 MAINTAINERS entries, "
        "1 with messages in the last seven days."
    )
    assert _description(client.get("/maintainers/a/")) == (
        "Linux kernel maintainers starting with A: 1 of 4 MAINTAINERS entries, "
        "1 with review trailers in the last seven days."
    )
    assert _description(client.get("/subsystems/?q=core")) == (
        "Linux kernel subsystems matching 'core': 1 of 5 MAINTAINERS entries."
    )


def test_cold_directory_root_describes_the_directory(client, monkeypatch):
    from mimir.web.routes import directory_pages

    monkeypatch.setattr(
        directory_pages,
        "subsystem_directory_rows",
        lambda session: (_subsystem_rows(), False),
    )
    assert _description(client.get("/subsystems/")) == (
        "All 5 Linux kernel MAINTAINERS subsystems, by initial or by search, "
        "each linking to its dashboard or mailing list."
    )


def test_a_long_busiest_list_stops_inside_the_budget(client, monkeypatch):
    from mimir.web.routes import directory_pages

    rows = [
        {
            "name": f"A VERY LONG SUBSYSTEM NAME NUMBER {i:02d}",
            "path": f"/alpha/subsystems/s{i}/",
            "inbox_name": "alpha",
            "message_count": 100 - i,
        }
        for i in range(20)
    ]
    monkeypatch.setattr(
        directory_pages, "subsystem_directory_rows", lambda session: (rows, True)
    )
    description = _description(client.get("/subsystems/"))
    assert len(description) <= DESCRIPTION_MAX
    assert description.endswith(".")
    assert "number 00" in description and "number 19" not in description


def test_inbox_directory_names_the_count_and_the_busiest(client, recent):  # noqa: F811
    _warm_volumes()
    assert _description(client.get("/inboxes/")) == (
        "2 Linux kernel mailing list archives, searchable and browsable by date. "
        "Busiest in the last 30 days: alpha, beta."
    )


@pytest.mark.parametrize(
    "path", ["/inboxes/", "/subsystems/", "/maintainers/", "/subsystems/b/"]
)
def test_directory_pages_never_send_the_default(client, directories, path):
    description = _description(client.get(path))
    assert description != DEFAULT_SITE_DESCRIPTION
    assert 0 < len(description) <= DESCRIPTION_MAX


@pytest.mark.parametrize("path", ["/inboxes/", "/subsystems/", "/maintainers/a/"])
def test_directory_pages_revalidate_on_a_body_digest(client, directories, path):
    first = client.get(path)
    assert first.headers["Cache-Control"] == "public, no-cache"
    etag = first.headers["ETag"]
    again = client.get(path, headers={"If-None-Match": etag})
    assert again.status_code == 304
    assert again.headers["ETag"] == etag


def test_directory_etag_moves_with_activity_and_config(client, monkeypatch):
    from mimir.config import settings
    from mimir.web.routes import directory_pages

    rows = _subsystem_rows()
    monkeypatch.setattr(
        directory_pages, "subsystem_directory_rows", lambda session: (rows, True)
    )
    before = client.get("/subsystems/").headers["ETag"]
    rows[1] = {**rows[1], "message_count": 1}
    # The rows memo outlives a warm by design; the page follows it.
    directory_pages._rows_memo.clear()
    moved = client.get("/subsystems/")
    assert moved.headers["ETag"] != before
    assert _description(moved).endswith("Busiest: gamma bus, alpha driver, beta core.")
    monkeypatch.setattr(settings, "site_name", "elsewhere")
    assert client.get("/subsystems/").headers["ETag"] != moved.headers["ETag"]


def test_inbox_directory_etag_moves_with_config(client, recent):  # noqa: F811
    from mimir.config import settings

    before = client.get("/inboxes/").headers["ETag"]
    original = settings.site_name
    try:
        settings.site_name = "elsewhere"
        assert client.get("/inboxes/").headers["ETag"] != before
    finally:
        settings.site_name = original
