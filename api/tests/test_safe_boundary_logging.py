"""Exercise real export/upload cleanup boundaries with sensitive driver errors."""

import asyncio
import logging
import uuid
from types import SimpleNamespace

import pytest
from app.routers import inventory, runs
from sqlalchemy.exc import OperationalError

CANARY = "SYNTHETIC_BOUNDARY_SECRET_CANARY"


def fail(*args, **kwargs):
    raise OperationalError(
        "SELECT confidential_value WHERE password=:password", {"password": CANARY}, RuntimeError(CANARY)
    )


@pytest.mark.parametrize(
    "boundary", ["export_session", "upload_rollback", "upload_close", "artifact_cleanup", "export_terminal"]
)
def test_boundary_diagnostics_never_log_sql_bind_values_or_driver_messages(monkeypatch, caplog, boundary):
    caplog.set_level(logging.ERROR)
    db = SimpleNamespace(rollback=fail, close=fail, commit=fail)
    if boundary == "export_session":
        inventory._rollback_and_close_export_session(db, context="batch")
    elif boundary == "upload_rollback":
        runs._rollback_upload_session_quietly(db, uuid.uuid4(), "upload")
    elif boundary == "upload_close":
        runs._close_upload_session_quietly(db, uuid.uuid4(), "upload")
    elif boundary == "artifact_cleanup":
        asyncio.run(runs._run_cleanup_in_threadpool(fail))
    else:
        monkeypatch.setattr(inventory, "SessionLocal", lambda: db)
        monkeypatch.setattr(inventory, "write_audit_event", fail)
        inventory._record_inventory_export_terminal_audit(
            action="PROJECT_INVENTORY_CSV_EXPORT_FAILED",
            project_id=uuid.uuid4(),
            auth=SimpleNamespace(user_id=uuid.uuid4(), token_id=None),
            request_metadata={},
            metadata={},
        )
    assert caplog.records
    assert "OperationalError" in caplog.text and "fail" in caplog.text
    assert CANARY not in caplog.text and "SELECT confidential_value" not in caplog.text
    assert all(record.exc_info is None for record in caplog.records)
