"""The startup policy of the tenant isolation check (decision logic only; the real database
queries are tested in tests/db/test_db_isolation_check.py)."""

from __future__ import annotations

import logging

import pytest

from app.security.isolation import (
    IsolationCheckFailed,
    IsolationReport,
    enforce_isolation,
)

GOOD = IsolationReport(ok=True, problems=[], tables_checked=12)
BAD = IsolationReport(ok=False, problems=["role 'app' has BYPASSRLS", "table 'x' no RLS"],
                      tables_checked=12)  # fmt: skip


def boom() -> IsolationReport:
    raise ConnectionError("database down")


def capture():
    records: list[logging.LogRecord] = []

    class Handler(logging.Handler):
        def emit(self, record):
            records.append(record)

    logger = logging.getLogger("app.security.isolation")
    handler = Handler()
    logger.addHandler(handler)
    logger.setLevel(logging.DEBUG)
    return records, lambda: logger.removeHandler(handler)


@pytest.mark.parametrize("is_local", [True, False])
def test_a_good_report_passes_everywhere(is_local):
    assert enforce_isolation(is_local=is_local, checker=lambda: GOOD) is GOOD


@pytest.mark.parametrize("is_local", [False])
def test_staging_and_production_refuse_to_start_on_a_bad_report(is_local):
    with pytest.raises(IsolationCheckFailed) as error:
        enforce_isolation(is_local=is_local, checker=lambda: BAD)
    assert "2 problem" in str(error.value)
    assert "BYPASSRLS" not in str(error.value)  # details go to the log, not the exit message


def test_local_only_warns_and_still_returns_the_bad_report():
    records, remove = capture()
    try:
        assert enforce_isolation(is_local=True, checker=lambda: BAD) is BAD
    finally:
        remove()
    levels = [r.levelno for r in records]
    assert logging.WARNING in levels
    assert levels.count(logging.ERROR) == 2  # each problem is logged


def test_a_check_that_cannot_run_is_unsafe_outside_local():
    with pytest.raises(IsolationCheckFailed):
        enforce_isolation(is_local=False, checker=boom)


def test_a_check_that_cannot_run_is_only_logged_in_local():
    records, remove = capture()
    try:
        assert enforce_isolation(is_local=True, checker=boom) is None
    finally:
        remove()
    assert any(r.levelno == logging.ERROR for r in records)


def test_the_public_view_has_no_table_or_role_names():
    view = BAD.public()
    assert view == {"ok": False, "problems": 2, "tables_checked": 12}
    assert "BYPASSRLS" not in str(view)
