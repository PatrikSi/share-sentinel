import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy import exists, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import escape_like, get_db
from app.deps import (
    AuthContext,
    get_auth_context,
    lock_sysadmin_mutation_actor,
    request_meta,
    require_sysadmin,
    require_token_scopes,
    serialize_actor_mutation,
)
from app.enums import ProjectRole
from app.locking import lock_project_admin_guard, lock_sysadmin_guard
from app.models import ExternalIdentity, Project, ProjectMember, RefreshToken, User
from app.pagination import (
    KeysetColumn,
    apply_keyset_pagination,
    paginate_rows,
    parse_datetime_cursor_value,
    parse_uuid_cursor_value,
)
from app.password_policy import password_policy_kwargs
from app.schemas import (
    ExternalIdentityAdminCreateIn,
    ExternalIdentityAdminOut,
    ExternalIdentityAdminUnlinkIn,
    UserAdminOut,
    UserApprovalIn,
    UserAssignAllProjectsIn,
    UserCreateIn,
    UserOut,
    UserUpdateIn,
)
from app.security import hash_password, next_session_version, validate_password_strength
from app.services.audit import write_audit_event
from app.services.oidc import identity_key, issuer_key
from app.token_scopes import SCOPE_READ_USERS, SCOPE_WRITE_MEMBERS, SCOPE_WRITE_USERS, has_required_scope

router = APIRouter(prefix="/users", tags=["users"])
MAX_USER_SEARCH_CHARS = 512
USER_LIST_CURSOR = (
    KeysetColumn("created_at", User.created_at, direction="desc", parser=parse_datetime_cursor_value),
    KeysetColumn("id", User.id, direction="desc", parser=parse_uuid_cursor_value),
)


@router.post("", response_model=UserOut, dependencies=[Depends(serialize_actor_mutation)])
def create_user(
    payload: UserCreateIn,
    request: Request,
    db: Session = Depends(get_db),
    auth: AuthContext = Depends(get_auth_context),
    _: AuthContext = Depends(require_token_scopes(SCOPE_WRITE_USERS)),
    admin: User = Depends(require_sysadmin),
):
    _ = admin
    lock_sysadmin_guard(db)
    auth = lock_sysadmin_mutation_actor(auth, db)
    settings = get_settings()
    try:
        validate_password_strength(payload.password, **password_policy_kwargs(settings))
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    approved_at = datetime.now(tz=UTC) if payload.is_approved else None
    approved_by_user_id = auth.user_id if payload.is_approved else None

    user = User(
        email=payload.email.lower(),
        password_hash=hash_password(payload.password),
        is_active=payload.is_active,
        is_sysadmin=payload.is_sysadmin,
        is_approved=payload.is_approved,
        approved_at=approved_at,
        approved_by_user_id=approved_by_user_id,
    )
    db.add(user)
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="email already exists") from exc

    assignment_result: dict[str, object] = {"assigned_projects": 0, "skipped_projects": [], "partial": False}
    if payload.add_to_all_projects:
        _require_member_write_scope_if_token(auth)
        assignment_result = _assign_user_to_all_projects(db, user.id, payload.all_projects_role, overwrite_existing=False)

    write_audit_event(
        db,
        action="USER_CREATED",
        object_type="user",
        object_id=str(user.id),
        actor_user_id=auth.user_id,
        metadata={
            **request_meta(request),
            "email": user.email,
            "is_active": user.is_active,
            "is_sysadmin": user.is_sysadmin,
            "is_approved": user.is_approved,
            "add_to_all_projects": payload.add_to_all_projects,
            "all_projects_role": payload.all_projects_role.value if payload.add_to_all_projects else None,
            **assignment_result,
        },
    )
    db.commit()
    db.refresh(user)
    return _to_user_out(user)


@router.get("", response_model=dict)
def list_users(
    search: str | None = Query(default=None, max_length=MAX_USER_SEARCH_CHARS),
    include_pending_only: bool = False,
    project_id: uuid.UUID | None = Query(default=None),
    is_active: bool | None = Query(default=None),
    is_approved: bool | None = Query(default=None),
    is_sysadmin: bool | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    cursor: str | None = Query(default=None),
    db: Session = Depends(get_db),
    _: AuthContext = Depends(require_token_scopes(SCOPE_READ_USERS)),
    __: User = Depends(require_sysadmin),
):
    _ = __

    stmt = select(User)
    if search:
        pattern = f"%{escape_like(search)}%"
        project_name_match = exists(
            select(ProjectMember.user_id)
            .join(Project, Project.id == ProjectMember.project_id)
            .where(ProjectMember.user_id == User.id, Project.name.ilike(pattern, escape="\\"))
        )
        stmt = stmt.where(or_(User.email.ilike(pattern, escape="\\"), project_name_match))
    if project_id is not None:
        stmt = stmt.where(
            exists(select(ProjectMember.user_id).where(ProjectMember.user_id == User.id, ProjectMember.project_id == project_id))
        )
    if include_pending_only:
        stmt = stmt.where(User.is_approved.is_(False))
    if is_active is not None:
        stmt = stmt.where(User.is_active.is_(is_active))
    if is_approved is not None:
        stmt = stmt.where(User.is_approved.is_(is_approved))
    if is_sysadmin is not None:
        stmt = stmt.where(User.is_sysadmin.is_(is_sysadmin))

    stmt = apply_keyset_pagination(stmt, USER_LIST_CURSOR, cursor, limit)
    users, next_cursor = paginate_rows(db.execute(stmt).scalars().all(), USER_LIST_CURSOR, limit)
    return {
        "items": [_to_user_admin_out(u).model_dump(mode="json") for u in users],
        "next_cursor": next_cursor,
    }


@router.get("/{user_id}", response_model=UserAdminOut)
def get_user(
    user_id: uuid.UUID,
    db: Session = Depends(get_db),
    _: AuthContext = Depends(require_token_scopes(SCOPE_READ_USERS)),
    __: User = Depends(require_sysadmin),
):
    _ = __
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="user not found")
    return _to_user_admin_out(user)


@router.get("/{user_id}/external-identities", response_model=list[ExternalIdentityAdminOut])
def list_external_identities(
    user_id: uuid.UUID,
    request: Request,
    db: Session = Depends(get_db),
    auth: AuthContext = Depends(get_auth_context),
    _: AuthContext = Depends(require_token_scopes(SCOPE_READ_USERS)),
    __: User = Depends(require_sysadmin),
):
    _ = __
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="user not found")
    identities = db.execute(
        select(ExternalIdentity)
        .where(ExternalIdentity.user_id == user_id)
        .order_by(ExternalIdentity.created_at.asc(), ExternalIdentity.id.asc())
    ).scalars().all()
    outputs = [_external_identity_out(identity, user.email) for identity in identities]
    write_audit_event(
        db,
        action="EXTERNAL_IDENTITIES_VIEWED",
        object_type="user",
        object_id=str(user.id),
        actor_user_id=auth.user_id,
        metadata={
            **request_meta(request),
            "user_email": user.email,
            "identity_count": len(identities),
            "issuer_keys": sorted({identity.issuer_key for identity in identities})[:10],
        },
    )
    db.commit()
    return outputs


@router.post("/{user_id}/external-identities", response_model=ExternalIdentityAdminOut, dependencies=[Depends(serialize_actor_mutation)])
def bind_external_identity(
    user_id: uuid.UUID,
    payload: ExternalIdentityAdminCreateIn,
    request: Request,
    db: Session = Depends(get_db),
    auth: AuthContext = Depends(get_auth_context),
    _: AuthContext = Depends(require_token_scopes(SCOPE_WRITE_USERS)),
    __: User = Depends(require_sysadmin),
):
    _ = __
    settings = get_settings()
    if not settings.oidc_enabled:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="OIDC must be enabled before identities can be bound")
    provider_issuer = str(settings.oidc_issuer)
    if payload.expected_issuer != provider_issuer:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="the configured OIDC issuer changed after this page loaded; refresh the user before binding",
        )
    user, auth = _lock_admin_target(db, auth, user_id)
    if user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="user not found")
    if payload.confirm_email.lower() != user.email.lower():
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="confirmation email does not match the user")

    provider_key = issuer_key(provider_issuer)
    external_key = identity_key(provider_issuer, payload.subject)
    existing_subject = db.execute(
        select(ExternalIdentity).where(ExternalIdentity.identity_key == external_key)
    ).scalar_one_or_none()
    if existing_subject is not None:
        if existing_subject.user_id != user_id:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="provider subject is already bound to another user")
        output = _external_identity_out(existing_subject, user.email)
        write_audit_event(
            db,
            action="EXTERNAL_IDENTITY_BIND_NOOP",
            object_type="external_identity",
            object_id=str(existing_subject.id),
            actor_user_id=auth.user_id,
            metadata={
                **request_meta(request),
                "user_id": str(user.id),
                "user_email": user.email,
                "issuer_key": existing_subject.issuer_key,
                "identity_key": existing_subject.identity_key,
                "reason": "already_bound_to_requested_user",
            },
        )
        db.commit()
        return output

    existing_provider = db.execute(
        select(ExternalIdentity).where(
            ExternalIdentity.user_id == user_id,
            ExternalIdentity.issuer_key == provider_key,
        )
    ).scalar_one_or_none()
    if existing_provider is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="user already has an identity for this provider")

    external = ExternalIdentity(
        user_id=user.id,
        identity_key=external_key,
        issuer_key=provider_key,
        issuer=provider_issuer,
        subject=payload.subject,
        email_at_link=user.email.lower(),
        last_login_at=None,
    )
    db.add(external)
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="identity binding changed concurrently; refresh the user and retry",
        ) from exc
    write_audit_event(
        db,
        action="EXTERNAL_IDENTITY_LINKED_BY_ADMIN",
        object_type="external_identity",
        object_id=str(external.id),
        actor_user_id=auth.user_id,
        metadata={
            **request_meta(request),
            "user_id": str(user.id),
            "user_email": user.email,
            "issuer_key": provider_key,
            "identity_key": external_key,
        },
    )
    db.commit()
    db.refresh(external)
    return _external_identity_out(external, user.email)


@router.delete("/{user_id}/external-identities/{identity_id}", dependencies=[Depends(serialize_actor_mutation)])
def unlink_external_identity(
    user_id: uuid.UUID,
    identity_id: uuid.UUID,
    payload: ExternalIdentityAdminUnlinkIn,
    request: Request,
    db: Session = Depends(get_db),
    auth: AuthContext = Depends(get_auth_context),
    _: AuthContext = Depends(require_token_scopes(SCOPE_WRITE_USERS)),
    __: User = Depends(require_sysadmin),
):
    _ = __
    if auth.user_id == user_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="another sysadmin must remove your external identity to protect administrator access",
        )
    lock_sysadmin_guard(db)
    # Lock the binding before the user row. OIDC login uses the same order, so
    # either login completes before revocation or it observes the deleted link.
    external = db.execute(
        select(ExternalIdentity)
        .where(ExternalIdentity.id == identity_id, ExternalIdentity.user_id == user_id)
        .with_for_update()
    ).scalar_one_or_none()
    if external is None or external.user_id != user_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="external identity not found")
    user = db.execute(select(User).where(User.id == user_id).with_for_update()).scalar_one_or_none()
    if user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="user not found")
    auth = lock_sysadmin_mutation_actor(auth, db)
    if payload.confirm_email.lower() != user.email.lower():
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="confirmation email does not match the user")

    user.session_version = next_session_version(getattr(user, "session_version", 1))
    db.add(user)
    revoked_sessions = _revoke_active_refresh_tokens(db, user.id)
    write_audit_event(
        db,
        action="EXTERNAL_IDENTITY_UNLINKED_BY_ADMIN",
        object_type="external_identity",
        object_id=str(external.id),
        actor_user_id=auth.user_id,
        metadata={
            **request_meta(request),
            "user_id": str(user.id),
            "user_email": user.email,
            "issuer_key": external.issuer_key,
            "identity_key": external.identity_key,
            "revoked_sessions": revoked_sessions,
            "session_version": user.session_version,
        },
    )
    db.delete(external)
    db.commit()
    return {"ok": True}


@router.patch("/{user_id}", response_model=UserOut, dependencies=[Depends(serialize_actor_mutation)])
def update_user(
    user_id: uuid.UUID,
    payload: UserUpdateIn,
    request: Request,
    db: Session = Depends(get_db),
    auth: AuthContext = Depends(get_auth_context),
    _: AuthContext = Depends(require_token_scopes(SCOPE_WRITE_USERS)),
    __: User = Depends(require_sysadmin),
):
    _ = __
    user, auth = _lock_admin_target(db, auth, user_id)
    if user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="user not found")
    prev_is_active = user.is_active
    prev_is_approved = user.is_approved

    next_is_active = user.is_active if payload.is_active is None else payload.is_active
    next_is_approved = user.is_approved if payload.is_approved is None else payload.is_approved
    next_is_sysadmin = user.is_sysadmin if payload.is_sysadmin is None else payload.is_sysadmin
    _enforce_admin_safety(db, auth.user_id, user, next_is_active, next_is_approved, next_is_sysadmin)

    if payload.email is not None:
        user.email = payload.email.lower()

    if payload.password is not None:
        settings = get_settings()
        try:
            validate_password_strength(payload.password, **password_policy_kwargs(settings))
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
        user.password_hash = hash_password(payload.password)

    if payload.is_active is not None:
        user.is_active = payload.is_active

    if payload.is_sysadmin is not None:
        user.is_sysadmin = payload.is_sysadmin

    if payload.is_approved is not None:
        if payload.is_approved:
            user.is_approved = True
            user.approved_at = datetime.now(tz=UTC)
            user.approved_by_user_id = auth.user_id
        else:
            user.is_approved = False
            user.approved_at = None
            user.approved_by_user_id = None

    db.add(user)
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="email already exists") from exc
    revoked_sessions = 0
    should_rotate_session = payload.password is not None
    if (prev_is_active and not user.is_active) or (prev_is_approved and not user.is_approved):
        should_rotate_session = True
    if should_rotate_session:
        user.session_version = next_session_version(getattr(user, "session_version", 1))
    if should_rotate_session:
        revoked_sessions = _revoke_active_refresh_tokens(db, user.id)

    write_audit_event(
        db,
        action="USER_UPDATED",
        object_type="user",
        object_id=str(user.id),
        actor_user_id=auth.user_id,
        metadata={
            **request_meta(request),
            "is_active": user.is_active,
            "is_sysadmin": user.is_sysadmin,
            "is_approved": user.is_approved,
            "revoked_sessions": revoked_sessions,
            "session_version": getattr(user, "session_version", 1),
        },
    )
    db.commit()
    db.refresh(user)
    return _to_user_out(user)


@router.patch("/{user_id}/status", response_model=UserOut, dependencies=[Depends(serialize_actor_mutation)])
def update_user_status(
    user_id: uuid.UUID,
    is_active: bool,
    request: Request,
    db: Session = Depends(get_db),
    auth: AuthContext = Depends(get_auth_context),
    _: AuthContext = Depends(require_token_scopes(SCOPE_WRITE_USERS)),
    __: User = Depends(require_sysadmin),
):
    _ = __
    user, auth = _lock_admin_target(db, auth, user_id)
    if user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="user not found")

    was_active = user.is_active
    _enforce_admin_safety(db, auth.user_id, user, is_active, user.is_approved, user.is_sysadmin)

    user.is_active = is_active
    if was_active and not is_active:
        user.session_version = next_session_version(getattr(user, "session_version", 1))
    db.add(user)
    revoked_sessions = _revoke_active_refresh_tokens(db, user.id) if was_active and not is_active else 0
    write_audit_event(
        db,
        action="USER_STATUS_UPDATED",
        object_type="user",
        object_id=str(user.id),
        actor_user_id=auth.user_id,
        metadata={
            **request_meta(request),
            "is_active": is_active,
            "revoked_sessions": revoked_sessions,
            "session_version": getattr(user, "session_version", 1),
        },
    )
    db.commit()
    db.refresh(user)
    return _to_user_out(user)


@router.patch("/{user_id}/approval", response_model=UserOut, dependencies=[Depends(serialize_actor_mutation)])
def update_user_approval(
    user_id: uuid.UUID,
    payload: UserApprovalIn,
    request: Request,
    db: Session = Depends(get_db),
    auth: AuthContext = Depends(get_auth_context),
    _: AuthContext = Depends(require_token_scopes(SCOPE_WRITE_USERS)),
    __: User = Depends(require_sysadmin),
):
    _ = __
    user, auth = _lock_admin_target(db, auth, user_id)
    if user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="user not found")

    was_approved = user.is_approved
    _enforce_admin_safety(db, auth.user_id, user, user.is_active, payload.is_approved, user.is_sysadmin)

    user.is_approved = payload.is_approved
    if payload.is_approved:
        user.approved_at = datetime.now(tz=UTC)
        user.approved_by_user_id = auth.user_id
    else:
        user.approved_at = None
        user.approved_by_user_id = None

    if was_approved and not user.is_approved:
        user.session_version = next_session_version(getattr(user, "session_version", 1))
    db.add(user)
    revoked_sessions = _revoke_active_refresh_tokens(db, user.id) if was_approved and not user.is_approved else 0
    write_audit_event(
        db,
        action="USER_APPROVAL_UPDATED",
        object_type="user",
        object_id=str(user.id),
        actor_user_id=auth.user_id,
        metadata={
            **request_meta(request),
            "is_approved": user.is_approved,
            "revoked_sessions": revoked_sessions,
            "session_version": getattr(user, "session_version", 1),
        },
    )
    db.commit()
    db.refresh(user)
    return _to_user_out(user)


@router.post("/{user_id}/assign-all-projects", dependencies=[Depends(serialize_actor_mutation)])
def assign_user_to_all_projects(
    user_id: uuid.UUID,
    payload: UserAssignAllProjectsIn,
    request: Request,
    db: Session = Depends(get_db),
    auth: AuthContext = Depends(get_auth_context),
    _: AuthContext = Depends(require_token_scopes(SCOPE_WRITE_USERS)),
    __: User = Depends(require_sysadmin),
):
    _ = __
    lock_sysadmin_guard(db)
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="user not found")

    _require_member_write_scope_if_token(auth)
    result = _assign_user_to_all_projects(db, user_id, payload.role, overwrite_existing=payload.overwrite_existing)
    # Finish any target membership/FK waits in this transaction before final
    # actor admission. A denied publication rolls back every staged assignment.
    db.flush()
    auth = lock_sysadmin_mutation_actor(auth, db)
    write_audit_event(
        db,
        action="USER_ASSIGNED_TO_ALL_PROJECTS",
        object_type="user",
        object_id=str(user_id),
        actor_user_id=auth.user_id,
        metadata={
            **request_meta(request),
            "role": payload.role.value,
            "overwrite_existing": payload.overwrite_existing,
            **result,
        },
    )
    db.commit()
    return {"ok": True, **result}


def _to_user_out(user: User) -> UserOut:
    return UserOut(
        id=user.id,
        email=user.email,
        is_active=user.is_active,
        is_sysadmin=user.is_sysadmin,
        is_approved=user.is_approved,
        approved_at=user.approved_at,
        approved_by_user_id=user.approved_by_user_id,
        ui_theme=user.ui_theme,
    )


def _to_user_admin_out(user: User) -> UserAdminOut:
    return UserAdminOut(
        id=user.id,
        email=user.email,
        is_active=user.is_active,
        is_sysadmin=user.is_sysadmin,
        is_approved=user.is_approved,
        approved_at=user.approved_at,
        approved_by_user_id=user.approved_by_user_id,
        ui_theme=user.ui_theme,
        created_at=user.created_at,
    )


def _external_identity_out(identity: ExternalIdentity, user_email: str) -> ExternalIdentityAdminOut:
    return ExternalIdentityAdminOut(
        id=identity.id,
        user_id=identity.user_id,
        user_email=user_email,
        issuer=identity.issuer,
        subject=identity.subject,
        email_at_link=identity.email_at_link,
        created_at=identity.created_at,
        last_login_at=identity.last_login_at,
    )


def _lock_admin_target(db: Session, auth: AuthContext, user_id: uuid.UUID):
    # Serialize IAM writers before taking target/actor locks, including edits
    # where two sysadmins target each other. Recheck after the target wait.
    lock_sysadmin_guard(db)
    user = db.execute(select(User).where(User.id == user_id).with_for_update(key_share=True)
        .execution_options(populate_existing=True)).scalar_one_or_none()
    current = lock_sysadmin_mutation_actor(auth, db)
    return user, current


def _enforce_admin_safety(
    db: Session,
    actor_user_id: uuid.UUID | None,
    target_user: User,
    next_is_active: bool,
    next_is_approved: bool,
    next_is_sysadmin: bool,
) -> None:
    is_self_update = actor_user_id is not None and actor_user_id == target_user.id
    if is_self_update:
        if not next_is_active:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="you cannot disable your own account")
        if not next_is_approved:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="you cannot unapprove your own account")
        if not next_is_sysadmin:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="you cannot remove your own sysadmin access")

    target_is_active_admin = target_user.is_sysadmin and target_user.is_active and target_user.is_approved
    target_will_remain_active_admin = next_is_sysadmin and next_is_active and next_is_approved
    if target_is_active_admin and not target_will_remain_active_admin:
        lock_sysadmin_guard(db)
        remaining = _count_active_approved_sysadmins(db, exclude_user_id=target_user.id)
        if remaining < 1:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="at least one active approved sysadmin must remain",
            )


def _count_active_approved_sysadmins(db: Session, exclude_user_id: uuid.UUID | None = None) -> int:
    stmt = select(func.count(User.id)).where(
        User.is_sysadmin.is_(True),
        User.is_active.is_(True),
        User.is_approved.is_(True),
    )
    if exclude_user_id is not None:
        stmt = stmt.where(User.id != exclude_user_id)
    return int(db.execute(stmt).scalar() or 0)


def _require_member_write_scope_if_token(auth: AuthContext) -> None:
    if auth.token_id is None:
        return
    granted = set(auth.token_scopes or [])
    if not has_required_scope(granted, SCOPE_WRITE_MEMBERS):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="insufficient token scope")


def _assign_user_to_all_projects(db: Session, user_id: uuid.UUID, role: ProjectRole, overwrite_existing: bool) -> dict[str, object]:
    projects = db.execute(select(Project.id, Project.name)).all()
    assigned = 0
    skipped_projects: list[dict[str, str]] = []
    for row in projects:
        project_id = row.id
        project_name = getattr(row, "name", str(project_id))
        membership = db.get(ProjectMember, {"project_id": project_id, "user_id": user_id})
        if membership:
            if overwrite_existing and membership.role != role:
                if membership.role == ProjectRole.ADMIN and role != ProjectRole.ADMIN:
                    if _count_project_admins(db, project_id, exclude_user_id=user_id) < 1:
                        skipped_projects.append(
                            {
                                "project_id": str(project_id),
                                "project_name": str(project_name),
                                "reason": "last project admin would be removed",
                            }
                        )
                        continue
                membership.role = role
                db.add(membership)
                assigned += 1
            continue
        db.add(ProjectMember(project_id=project_id, user_id=user_id, role=role))
        assigned += 1
    return {
        "assigned_projects": assigned,
        "skipped_projects": skipped_projects,
        "partial": bool(skipped_projects),
    }


def _count_project_admins(db: Session, project_id: uuid.UUID, exclude_user_id: uuid.UUID | None = None) -> int:
    lock_project_admin_guard(db, project_id)
    stmt = select(func.count(ProjectMember.user_id)).where(
        ProjectMember.project_id == project_id,
        ProjectMember.role == ProjectRole.ADMIN,
    )
    if exclude_user_id is not None:
        stmt = stmt.where(ProjectMember.user_id != exclude_user_id)
    return int(db.execute(stmt).scalar() or 0)


def _revoke_active_refresh_tokens(db: Session, user_id: uuid.UUID) -> int:
    result = db.execute(
        update(RefreshToken)
        .where(RefreshToken.user_id == user_id, RefreshToken.revoked_at.is_(None))
        .values(revoked_at=datetime.now(tz=UTC))
    )
    return int(getattr(result, "rowcount", 0) or 0)
