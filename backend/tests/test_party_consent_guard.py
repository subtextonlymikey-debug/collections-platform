"""The code path that sets whatsapp_opt_in is ONE function (``record_opt_in``, with
``record_opt_out`` to revoke). This guard fails if another module starts writing the column.
The seed writes it for local demo data only, labelled legacy_unverified, which never passes the
consent rule."""

from __future__ import annotations

import re
from pathlib import Path

APP = Path(__file__).resolve().parents[1] / "app"

ALLOWED_TO_MENTION = {
    "app/models/ledger.py",  # the column
    "app/parties/service.py",  # record_opt_in / record_opt_out / the read-only view
    "app/parties/consent.py",  # the rule reads it
    "app/ingest/schema.py",  # the list of platform-owned fields an import must refuse
    "app/seed.py",  # local demo data
}


def test_only_one_module_writes_whatsapp_opt_in():
    mentions = {
        path.relative_to(APP.parent).as_posix()
        for path in APP.rglob("*.py")
        if "whatsapp_opt_in" in path.read_text(encoding="utf-8")
    }
    assert mentions <= ALLOWED_TO_MENTION, mentions - ALLOWED_TO_MENTION
    service = (APP / "parties" / "service.py").read_text(encoding="utf-8")
    writes = re.findall(r"whatsapp_opt_in=(?:True|False)", service)
    assert len(writes) == 2  # exactly record_opt_in and record_opt_out
    assert "whatsapp_opt_in" not in (APP / "api" / "parties.py").read_text(encoding="utf-8")


def test_the_api_has_no_other_way_to_set_consent():
    from app.parties import schemas

    consent_fields = {"whatsapp_opt_in", "opt_in_source", "opt_in_at", "opt_in_phone"}
    assert not consent_fields & set(schemas.FIELDS)
    assert not consent_fields & {column for column, _ in schemas.FIELDS.values()}
