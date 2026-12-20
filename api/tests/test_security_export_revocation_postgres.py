"""Real export iterators reauthorize the next database batch after revocation.

Transport buffering is deliberately excluded: tests consume the production
response iterator and commit revocation through a second PostgreSQL session
between chunks. Inventory admission/release uses the dedicated real Redis.
"""

import asyncio
import uuid

import pytest
from app.deps import get_auth_context, require_token_scopes
from app.enums import AccessLevel, ResourceType
from app.models import ApiToken, AuditEvent, ProjectMember, RefreshToken, Resource, User
from app.routers import inventory, settings
from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy import delete, select
from starlette.requests import Request

pytest_plugins = ["security_contract_support"]


def _request_and_auth(data, headers, db):
    raw = headers["Authorization"].removeprefix("Bearer ")
    request = Request({"type": "http", "method": "GET", "path": "/synthetic-export", "query_string": b"",
        "headers": [(b"authorization", headers["Authorization"].encode())], "client": ("127.0.0.1", 41000)})
    request.state.request_id = data.prefix
    return request, get_auth_context(request, HTTPAuthorizationCredentials(scheme="Bearer", credentials=raw), db)


def _revoke(data, auth, change):
    with data.factory.begin() as revoker:
        if change == "session-version":
            revoker.get(User, data.actor).session_version += 1
        elif change == "refresh-revoked":
            revoker.get(RefreshToken, data.refresh).revoked_at = data.now
        elif change == "inactive":
            revoker.get(User, data.actor).is_active = False
        elif change == "approval":
            revoker.get(User, data.actor).is_approved = False
        elif change == "sysadmin":
            revoker.get(User, data.actor).is_sysadmin = False
        elif change == "membership":
            revoker.execute(delete(ProjectMember).where(ProjectMember.project_id == data.a.project,
                ProjectMember.user_id == data.actor))
        elif change == "token-revoked":
            revoker.get(ApiToken, auth.token_id).revoked_at = data.now
        elif change == "token-scope":
            revoker.get(ApiToken, auth.token_id).scopes = ["read:projects"]
        else:
            raise AssertionError("unknown bounded revocation case")


@pytest.mark.parametrize("change", ["current", "session-version", "refresh-revoked", "inactive", "approval", "membership",
    "token-revoked", "token-scope"])
def test_inventory_next_batch_revocation_releases_redis_and_records_failed_terminal(security_data, security_redis, monkeypatch, change):
    data = security_data
    headers = data.credential("reader-token" if change.startswith("token-") else "viewer")
    monkeypatch.setattr(inventory, "INVENTORY_EXPORT_BATCH_SIZE", 2)
    with data.factory.begin() as db:
        resource = db.get(Resource, data.a.resource)
        resource.name = "NOT_YET_ADMITTED_LOW_ID"
        for index in range(2):
            db.add(Resource(run_id=data.a.run, endpoint_id=resource.endpoint_id, resource_type=ResourceType.SMB_SHARE,
                provider="smb", name=f"FIRST_ADMITTED_BATCH_{index}", identity_key=uuid.uuid4().hex * 2,
                access_level=AccessLevel.READABLE))
    guard = inventory.inventory_export_admission
    before_active = guard.active
    with data.factory() as db:
        request, auth = _request_and_auth(data, headers, db)
        require_token_scopes("read:inventory")(auth)
        response = inventory.export_inventory_csv(data.a.project, request, tab="resources", query_dsl=None,
            run_ids=str(data.a.run), include_deleted=False, db=db, auth=auth, _=auth)
    assert response.headers["cache-control"] == "no-store"
    assert guard.active == before_active + 1
    assert security_redis.zscore(guard._key, response._export_id) is not None

    async def consume():
        first = await anext(response.body_iterator)
        assert b"FIRST_ADMITTED_BATCH" in first and b"NOT_YET_ADMITTED_LOW_ID" not in first
        if change != "current":
            _revoke(data, auth, change)
            with pytest.raises(HTTPException) as error:
                await anext(response.body_iterator)
            assert error.value.status_code in {401, 403}
        else:
            remaining = b"".join([chunk async for chunk in response.body_iterator])
            assert b"NOT_YET_ADMITTED_LOW_ID" in remaining
        await response.body_iterator.aclose()

    asyncio.run(consume())
    assert guard.active == before_active
    assert security_redis.zscore(guard._key, response._export_id) is None
    with data.factory() as db:
        terminal = db.scalars(select(AuditEvent).where(AuditEvent.metadata_json["export_id"].astext == response._export_id,
            AuditEvent.action != "PROJECT_INVENTORY_CSV_EXPORT_STARTED")).one()
        assert terminal.action == ("PROJECT_INVENTORY_CSV_EXPORT_COMPLETED" if change == "current" else "PROJECT_INVENTORY_CSV_EXPORT_FAILED")
        assert terminal.metadata_json["result_count"] == (3 if change == "current" else 2)
        assert terminal.metadata_json["batch_count"] == (2 if change == "current" else 1)


@pytest.mark.parametrize("export_format", ["csv", "json"])
@pytest.mark.parametrize("change", ["session-version", "sysadmin"])
def test_audit_export_rechecks_current_sysadmin_before_next_native_batch(security_data, monkeypatch, export_format, change):
    data = security_data
    headers = data.credential("sysadmin")
    monkeypatch.setattr(settings, "AUDIT_EXPORT_BATCH_SIZE", 2)
    with data.factory.begin() as db:
        for index in range(3):
            db.add(AuditEvent(action=data.prefix, object_type="synthetic", object_id=f"event-{index}", metadata_json={}))
    with data.factory() as db:
        request, auth = _request_and_auth(data, headers, db)
        response = settings.export_global_audit(request, q=data.prefix, project_id=None, format=export_format,
            max_rows=3, db=db, auth=auth, _=auth, __=db.get(User, data.actor))
    assert response.headers["cache-control"] == "no-store"

    async def consume():
        assert await anext(response.body_iterator)  # header or JSON opening
        assert await anext(response.body_iterator)  # first admitted row
        assert await anext(response.body_iterator)  # second admitted row
        _revoke(data, auth, change)
        with pytest.raises(HTTPException) as error:
            await anext(response.body_iterator)
        assert error.value.status_code in {401, 403}
        await response.body_iterator.aclose()

    asyncio.run(consume())
    with data.factory() as db:
        events = db.scalars(select(AuditEvent).where(AuditEvent.action == "SETTINGS_AUDIT_EXPORT_FAILED",
            AuditEvent.metadata_json["request_id"].astext == data.prefix)).all()
        assert len(events) == 1 and events[0].metadata_json["exported_count"] == 2
        assert not db.scalars(select(AuditEvent).where(AuditEvent.action == "SETTINGS_AUDIT_EXPORTED",
            AuditEvent.metadata_json["request_id"].astext == data.prefix)).all()
