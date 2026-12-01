"""the subsystem description must not present the
needs-attention display cap as the number of patches awaiting pickup."""

import re

from sqlalchemy import select

from mimir.config import settings
from mimir.extensions import SessionLocal
from mimir.models import Inbox, Subsystem
from mimir.subsystems_dashboard import needs_attention_patches_in_subsystem
from tests.test_routes._helpers import (
    _ingest_one_article,
    _meta_value,
    _seed_subsystem,
)

URL = "/alpha/subsystems/bcachefs/"
PATCH = b"diff --git a/fs/bcachefs/super.c b/fs/bcachefs/super.c\n@@ -1 +1 @@\n-x\n+y\n"
WAITING = 11


def test_description_does_not_quote_the_cap_as_the_total(client, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "subsystem_needs_attention_days", 0)
    _seed_subsystem("BCACHEFS", "Supported", files=["fs/bcachefs/"])
    for n in range(WAITING):
        root = tmp_path / f"p{n}"
        root.mkdir()
        _ingest_one_article(
            root,
            "alpha",
            f"cap{n}@example.com",
            subject=f"[PATCH] bcachefs: fix {n}",
            author="Pat Author <pat@private.example>",
            body=PATCH + b"\nReviewed-by: Rita Reviewer <rita@private.example>\n",
        )

    # Precondition: more patches qualify than the route's limit of 10.
    with SessionLocal() as s:
        inbox = s.execute(select(Inbox).where(Inbox.name == "alpha")).scalar_one()
        sub = s.execute(
            select(Subsystem).where(Subsystem.name == "BCACHEFS")
        ).scalar_one()
        assert (
            len(needs_attention_patches_in_subsystem(s, inbox, sub, limit=50))
            == WAITING
        )

    description = _meta_value(client.get(URL).get_data(as_text=True), "description")
    assert description is not None
    found = re.search(r"\b(\d+)\+? reviewed patch(?:es)? awaiting pickup", description)
    assert found, description
    # Either the true count, or a figure marked as a lower bound ("10+").
    assert int(found.group(1)) == WAITING or "+" in found.group(0), description
