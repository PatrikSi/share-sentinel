"""Read-only project/run-owned identity and membership evidence."""

import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Path, Query
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from app.db import get_db
from app.deps import AuthContext, require_token_scopes
from app.services import identity_evidence as service
from app.token_scopes import SCOPE_READ_INVENTORY, SCOPE_READ_RUNS

router = APIRouter(prefix="/projects/{project_id}/runs/{run_id}", tags=["identity evidence"])
IdentityKey = Annotated[str, Query(min_length=64, max_length=64, pattern=r"^[0-9a-f]{64}$")]
OptionalIdentityKey = Annotated[str | None, Query(min_length=64, max_length=64, pattern=r"^[0-9a-f]{64}$")]


def _context(
    project_id: uuid.UUID,
    run_id: uuid.UUID,
    db: Session = Depends(get_db),
    auth: AuthContext = Depends(require_token_scopes(SCOPE_READ_RUNS, SCOPE_READ_INVENTORY)),
):
    return service.ReadContext(db, project_id, run_id, auth)


def _json(payload):
    return JSONResponse(payload, headers={"Cache-Control": "private, no-store", "Pragma": "no-cache"})


@router.get("/identity-snapshots")
def snapshots(
    context: service.ReadContext = Depends(_context),
    limit: int = Query(default=50, ge=1, le=50),
    cursor: str | None = Query(default=None, max_length=2048),
):
    return _json(service.list_snapshots(context, limit=limit, cursor=cursor))


@router.get("/identity-snapshots/{snapshot_id}/nodes")
def nodes(
    snapshot_id: uuid.UUID,
    context: service.ReadContext = Depends(_context),
    limit: int = Query(default=100, ge=1, le=200),
    cursor: str | None = Query(default=None, max_length=2048),
    kind: Literal["user", "group", "device", "application", "unknown"] | None = Query(default=None),
):
    return _json(service.list_nodes(context, snapshot_id, limit=limit, cursor=cursor, kind=kind))


@router.get("/identity-snapshots/{snapshot_id}/edges")
def edges(
    snapshot_id: uuid.UUID,
    context: service.ReadContext = Depends(_context),
    limit: int = Query(default=100, ge=1, le=200),
    cursor: str | None = Query(default=None, max_length=2048),
    parent_key: OptionalIdentityKey = None,
    member_key: OptionalIdentityKey = None,
):
    return _json(
        service.list_edges(
            context, snapshot_id, limit=limit, cursor=cursor, parent_key=parent_key, member_key=member_key
        )
    )


@router.get("/identity-snapshots/{snapshot_id}/membership-paths")
def paths(
    snapshot_id: uuid.UUID,
    subject_key: IdentityKey,
    group_key: IdentityKey,
    context: service.ReadContext = Depends(_context),
):
    return _json(service.membership_paths(context, snapshot_id, subject_key=subject_key, group_key=group_key))


@router.get("/resources/{resource_id}/identity-explanation")
def explanation(
    resource_id: Annotated[int, Path(ge=1, le=2**63 - 1)],
    snapshot_id: uuid.UUID,
    subject_key: IdentityKey,
    context: service.ReadContext = Depends(_context),
):
    return _json(service.explain_resource(context, resource_id, snapshot_id, subject_key=subject_key))
