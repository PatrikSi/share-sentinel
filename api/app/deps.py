import secrets
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timezone
from ipaddress import ip_address, ip_network

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from jwt import InvalidTokenError
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import SessionLocal, get_db
from app.enums import ProjectRole
from app.locking import advisory_xact_lock
from app.models import ApiToken, ProjectMember, RefreshToken, User
from app.security import decode_access_token, hash_external_token, session_version_value
from app.token_scopes import has_required_scope, normalize_token_scopes

bearer_scheme = HTTPBearer(auto_error=False)
UNSAFE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


ROLE_ORDER = {
    ProjectRole.VIEWER: 1,
    ProjectRole.OPERATOR: 2,
    ProjectRole.ADMIN: 3,
}


@dataclass
class AuthContext:
    user_id: uuid.UUID | None
    token_id: uuid.UUID | None
    token_project_id: uuid.UUID | None
    token_role: ProjectRole | None
    token_scopes: list[str] | None
    session_version: int | None = None
    session_id: uuid.UUID | None = None


@dataclass(frozen=True)
class SessionCredentialState:
    user_id: uuid.UUID
    revoked_at: datetime | None
    expires_at: datetime


def _unauthorized(message: str = "unauthorized") -> HTTPException:
    return HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=message)


def validate_session_state(
    auth: AuthContext,
    current_session_version: object,
    refresh_session: SessionCredentialState | None,
) -> None:
    """Apply the same session invariant to ORM and bounded snapshot reads."""
    if auth.session_version != session_version_value(current_session_version):
        raise _unauthorized("session revoked")
    if auth.session_id is not None and (
        refresh_session is None
        or refresh_session.user_id != auth.user_id
        or refresh_session.revoked_at is not None
        or _coerce_utc(refresh_session.expires_at) <= datetime.now(tz=UTC)
    ):
        raise _unauthorized("session revoked")


def get_auth_context(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: Session = Depends(get_db),
) -> AuthContext:
    request.state.token_scopes = None
    request.state.authenticated = False
    token_source = "header"

    token: str | None = None
    if credentials is not None and credentials.scheme.lower() == "bearer":
        token = credentials.credentials
    else:
        token = _resolve_cookie_token(request)
        token_source = "cookie"
    if not token:
        raise _unauthorized("missing bearer token")

    if token_source == "cookie":
        _enforce_csrf_if_needed(request)

    if token.count(".") == 2:
        try:
            payload = decode_access_token(token)
            try:
                user_id = uuid.UUID(payload["sub"])
            except Exception as exc:  # noqa: BLE001
                raise _unauthorized("invalid access token subject") from exc

            user = db.get(User, user_id)
            if not user or not user.is_active:
                raise _unauthorized("user not active")
            if not user.is_approved:
                raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="account pending approval")
            session_id = payload.get("sid")
            refresh_token_id = None
            if session_id is not None:
                try:
                    refresh_token_id = uuid.UUID(str(session_id))
                except Exception as exc:  # noqa: BLE001
                    raise _unauthorized("invalid session token") from exc
            auth = AuthContext(
                user_id=user_id, token_id=None, token_project_id=None, token_role=None, token_scopes=None,
                session_version=session_version_value(payload.get("sv")), session_id=refresh_token_id,
            )
            refresh_token = db.get(RefreshToken, refresh_token_id) if refresh_token_id is not None else None
            validate_session_state(
                auth,
                getattr(user, "session_version", 1),
                SessionCredentialState(refresh_token.user_id, refresh_token.revoked_at, refresh_token.expires_at)
                if refresh_token is not None else None,
            )
            request.state.authenticated = True
            return auth
        except InvalidTokenError:
            # Fallback to API token lookup for token strings that resemble JWTs.
            pass
    elif token_source == "cookie":
        raise _unauthorized("invalid session token")

    token_hash = hash_external_token(token)
    stmt = select(ApiToken).where(ApiToken.token_hash == token_hash, ApiToken.revoked_at.is_(None))
    api_token = db.execute(stmt).scalar_one_or_none()
    if api_token is None:
        raise _unauthorized("invalid api token")

    now = datetime.now(tz=UTC)
    if api_token.expires_at and _coerce_utc(api_token.expires_at) < now:
        raise _unauthorized("api token expired")

    user = db.get(User, api_token.user_id)
    if user is None or not user.is_active:
        raise _unauthorized("user not active")
    if not user.is_approved:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="account pending approval")
    membership = db.get(ProjectMember, {"project_id": api_token.project_id, "user_id": api_token.user_id})
    if membership is None:
        raise _unauthorized("invalid api token")
    if ROLE_ORDER[membership.role] < ROLE_ORDER[api_token.role]:
        raise _unauthorized("invalid api token")

    if _should_update_last_used(api_token.last_used_at, now):
        _persist_api_token_last_used(api_token.id, now)
        api_token.last_used_at = now

    token_scopes = normalize_token_scopes(api_token.scopes)
    request.state.token_scopes = token_scopes
    request.state.authenticated = True

    return AuthContext(
        user_id=api_token.user_id,
        token_id=api_token.id,
        token_project_id=api_token.project_id,
        token_role=api_token.role,
        token_scopes=token_scopes,
    )


def revalidate_auth_context(auth: AuthContext, db: Session) -> AuthContext:
    """Refresh mutable credentials when a long request opens a new DB phase.

    Initial authentication must not authorize later artifact publication or
    export batches after an administrator revokes that identity.
    """
    user = db.get(User, auth.user_id) if auth.user_id is not None else None
    if user is None or not user.is_active or not user.is_approved:
        raise _unauthorized("identity no longer active")
    if auth.token_id is None:
        refresh_token = db.get(RefreshToken, auth.session_id) if auth.session_id is not None else None
        validate_session_state(
            auth,
            getattr(user, "session_version", 1),
            SessionCredentialState(refresh_token.user_id, refresh_token.revoked_at, refresh_token.expires_at)
            if refresh_token is not None else None,
        )
        return auth

    token = db.get(ApiToken, auth.token_id)
    if (
        token is None
        or token.user_id != auth.user_id
        or token.project_id != auth.token_project_id
        or token.revoked_at is not None
        or (token.expires_at is not None and _coerce_utc(token.expires_at) <= datetime.now(tz=UTC))
    ):
        raise _unauthorized("api token no longer valid")
    membership = db.get(ProjectMember, {"project_id": token.project_id, "user_id": token.user_id})
    if membership is None or ROLE_ORDER[membership.role] < ROLE_ORDER[token.role]:
        raise _unauthorized("api token no longer valid")
    return AuthContext(
        user_id=token.user_id, token_id=token.id, token_project_id=token.project_id,
        token_role=token.role, token_scopes=normalize_token_scopes(token.scopes),
    )


def get_current_user(auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)) -> User:
    if auth.user_id is None:
        raise _unauthorized("invalid identity")
    user = db.get(User, auth.user_id)
    if not user or not user.is_active:
        raise _unauthorized("inactive user")
    if not user.is_approved:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="account pending approval")
    return user


def require_session_user(
    auth: AuthContext = Depends(get_auth_context),
    user: User = Depends(get_current_user),
) -> User:
    if auth.token_id is not None:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="user login required")
    return user


def require_sysadmin(
    auth: AuthContext = Depends(get_auth_context),
    user: User = Depends(get_current_user),
) -> User:
    if auth.token_id is not None:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="user login required")
    if not user.is_sysadmin:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="sysadmin required")
    return user


def require_observability_access(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: Session = Depends(get_db),
) -> User | None:
    """Allow a dedicated scrape token or an authenticated sysadmin session.

    A separate high-entropy token lets Prometheus scrape the private metrics
    endpoint without granting it an interactive user session or project API
    token. Deployments that do not configure the token retain the existing
    sysadmin-only behavior.
    """

    configured_token = get_settings().metrics_bearer_token
    supplied_token = (
        credentials.credentials
        if credentials is not None and credentials.scheme.lower() == "bearer"
        else None
    )
    if configured_token and supplied_token and secrets.compare_digest(supplied_token, configured_token):
        request.state.token_scopes = None
        return None

    auth = get_auth_context(request, credentials, db)
    user = get_current_user(auth, db)
    return require_sysadmin(auth, user)


def get_project_role(db: Session, auth: AuthContext, project_id: uuid.UUID) -> ProjectRole | None:
    if auth.token_id:
        if auth.token_project_id == project_id:
            return auth.token_role
        return None

    if auth.user_id is None:
        return None

    stmt = select(ProjectMember.role).where(ProjectMember.project_id == project_id, ProjectMember.user_id == auth.user_id)
    return db.execute(stmt).scalar_one_or_none()


def require_project_role(
    project_id: uuid.UUID,
    min_role: ProjectRole,
    auth: AuthContext,
    db: Session,
) -> ProjectRole:
    role = get_project_role(db, auth, project_id)
    if role is None:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="not a project member")
    if ROLE_ORDER[role] < ROLE_ORDER[min_role]:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="insufficient role")
    return role


def serialize_actor_mutation(
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> AuthContext:
    """Serialize an actor's writes before target locks, without freezing identity.

    Revocation by another actor can still complete during a target wait; the
    publication-phase lock/recheck below must therefore follow that wait.
    """
    if auth.user_id is None:
        raise _unauthorized("invalid identity")
    advisory_xact_lock(db, "share-sentinel", f"actor-mutation:{auth.user_id}")
    return auth


def _lock_mutation_identity_rows(auth: AuthContext, db: Session) -> None:
    if auth.user_id is None:
        raise _unauthorized("invalid identity")
    db.execute(select(User.id).where(User.id == auth.user_id).with_for_update(key_share=True)).scalar_one_or_none()
    if auth.session_id is not None:
        db.execute(select(RefreshToken.id).where(RefreshToken.id == auth.session_id)
                   .with_for_update(key_share=True)).scalar_one_or_none()
    if auth.token_id is not None:
        db.execute(select(ApiToken.id).where(ApiToken.id == auth.token_id)
                   .with_for_update(key_share=True)).scalar_one_or_none()


def lock_mutation_identity(auth: AuthContext, db: Session) -> AuthContext:
    """Current user-level identity only; project writes also need role/scope locks."""
    _lock_mutation_identity_rows(auth, db)
    db.expire_all()
    return revalidate_auth_context(auth, db)


def lock_project_mutation_actor(
    auth: AuthContext,
    db: Session,
    project_id: uuid.UUID,
    min_role: ProjectRole,
    *required_scopes: str,
) -> AuthContext:
    """Reauthorize after a target-row wait and hold actor state to commit.

    NO KEY UPDATE blocks credential/role changes and deletion while allowing
    foreign-key references from concurrent audit inserts. Call before changing
    an ORM object: expiring the initial authentication identity map is required.
    """
    _lock_mutation_identity_rows(auth, db)
    db.execute(select(ProjectMember.user_id).where(ProjectMember.project_id == project_id,
        ProjectMember.user_id == auth.user_id).with_for_update(key_share=True)).scalar_one_or_none()
    db.expire_all()
    current = revalidate_auth_context(auth, db)
    require_token_scopes(*required_scopes)(current)
    require_project_role(project_id, min_role, current, db)
    return current


def lock_sysadmin_mutation_actor(auth: AuthContext, db: Session) -> AuthContext:
    """Current session authority for a serialized IAM publication phase."""
    if auth.user_id is None:
        raise _unauthorized("invalid identity")
    if auth.token_id is not None:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="user login required")
    current = lock_mutation_identity(auth, db)
    require_sysadmin(current, get_current_user(current, db))
    return current


def admit_staged_project_mutation(auth: AuthContext, db: Session, project_id: uuid.UUID,
                                  min_role: ProjectRole, *required_scopes: str) -> AuthContext:
    """Finish rollbackable target/FK waits before final project admission."""
    db.flush()
    return lock_project_mutation_actor(auth, db, project_id, min_role, *required_scopes)


def require_token_scopes(*required_scopes: str):
    def _checker(auth: AuthContext = Depends(get_auth_context)) -> AuthContext:
        if auth.token_id is None:
            return auth

        granted = set(auth.token_scopes or [])
        settings = get_settings()
        if not granted and settings.allow_legacy_unscoped_tokens:
            return auth

        for required_scope in required_scopes:
            if not has_required_scope(granted, required_scope):
                raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="insufficient token scope")

        return auth

    return _checker


def request_meta(request: Request) -> dict[str, str | None]:
    return {
        "request_id": getattr(request.state, "request_id", None),
        "ip": resolve_client_ip(request),
        "user_agent": request.headers.get("user-agent"),
    }


def resolve_client_ip(request: Request) -> str:
    settings = get_settings()
    remote_ip = request.client.host if request.client and request.client.host else "unknown"
    if remote_ip == "unknown":
        return remote_ip

    trusted_proxy_cidrs = [cidr.strip() for cidr in settings.trusted_proxy_cidrs.split(",") if cidr.strip()]
    if not _is_trusted_proxy(remote_ip, trusted_proxy_cidrs):
        return remote_ip

    forwarded_for = request.headers.get("x-forwarded-for")
    if not forwarded_for:
        return remote_ip

    forwarded_chain = [hop.strip() for hop in forwarded_for.split(",") if hop.strip()]
    if not forwarded_chain:
        return remote_ip

    parsed_hops: list[str] = []
    for hop in forwarded_chain:
        try:
            ip_address(hop)
        except ValueError:
            return remote_ip
        parsed_hops.append(hop)

    client_ip = remote_ip
    for hop in reversed(parsed_hops):
        if not _is_trusted_proxy(client_ip, trusted_proxy_cidrs):
            break
        client_ip = hop
    return client_ip


def _is_trusted_proxy(remote_ip: str, trusted_proxy_cidrs: list[str]) -> bool:
    if not trusted_proxy_cidrs:
        return False

    try:
        parsed_remote_ip = ip_address(remote_ip)
    except ValueError:
        return False

    for raw_cidr in trusted_proxy_cidrs:
        try:
            network = ip_network(raw_cidr, strict=False)
        except ValueError:
            continue
        if parsed_remote_ip in network:
            return True
    return False


def _coerce_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _should_update_last_used(last_used_at: datetime | None, now: datetime) -> bool:
    if last_used_at is None:
        return True
    elapsed = (now - _coerce_utc(last_used_at)).total_seconds()
    return elapsed >= get_settings().api_token_last_used_update_interval_seconds


def _persist_api_token_last_used(token_id: uuid.UUID, last_used_at: datetime) -> None:
    with SessionLocal.begin() as db:
        db.execute(update(ApiToken).where(ApiToken.id == token_id).values(last_used_at=last_used_at))


def _resolve_cookie_token(request: Request) -> str | None:
    settings = get_settings()
    return request.cookies.get(settings.auth_cookie_name)


def _enforce_csrf_if_needed(request: Request) -> None:
    settings = get_settings()
    if not settings.auth_require_csrf:
        return
    if request.method.upper() not in UNSAFE_METHODS:
        return

    csrf_cookie = request.cookies.get(settings.auth_csrf_cookie_name)
    csrf_header = request.headers.get(settings.auth_csrf_header_name)
    if not csrf_cookie or not csrf_header or csrf_cookie != csrf_header:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="missing or invalid CSRF token")
