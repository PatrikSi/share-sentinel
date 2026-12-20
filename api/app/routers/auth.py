import logging
import uuid
from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from fastapi.responses import RedirectResponse
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_db
from app.deps import (
    AuthContext,
    _enforce_csrf_if_needed,
    get_auth_context,
    get_current_user,
    get_project_role,
    lock_mutation_identity,
    lock_project_mutation_actor,
    request_meta,
    require_session_user,
    require_sysadmin,
    require_token_scopes,
    resolve_client_ip,
    serialize_actor_mutation,
)
from app.enums import ProjectRole, UITheme
from app.locking import lock_project_admin_guard
from app.models import ApiToken, ExternalIdentity, Project, RefreshToken, User
from app.password_policy import password_policy_kwargs
from app.rate_limit import RateLimiter
from app.redis_client import create_redis_client
from app.safe_logging import log_safe_exception
from app.schemas import (
    ApiTokenCreateIn,
    ApiTokenCreateOut,
    ApiTokenOut,
    ChangePasswordIn,
    LoginIn,
    RefreshIn,
    RefreshOut,
    RegisterIn,
    RegistrationSettingsOut,
    SecuritySettingsOut,
    SessionOut,
    ThemeUpdateIn,
    UserOut,
)
from app.security import (
    clear_auth_cookies,
    generate_csrf_token,
    hash_external_token,
    hash_password,
    make_access_token,
    next_session_version,
    password_needs_rehash,
    random_token,
    set_auth_cookies,
    set_refresh_cookie,
    validate_password_strength,
    verify_password,
)
from app.services.audit import write_audit_event
from app.services.auth_rate_limit import check_login_throttle, clear_login_failures, record_login_failure
from app.services.oidc import (
    OIDCError,
    OIDCIdentity,
    consume_authorization_state,
    create_authorization_request,
    exchange_code,
    identity_key,
    issuer_key,
    normalize_next_path,
)
from app.token_scopes import (
    SCOPE_READ_TOKENS,
    SCOPE_WRITE_TOKENS,
    default_scopes_for_project_role,
    normalize_token_scopes,
)

router = APIRouter(prefix="/auth", tags=["auth"])
logger = logging.getLogger("share_sentinel.auth")
rate_limiter = RateLimiter()
oidc_redis_client = create_redis_client()


def _registration_acknowledgement(email: str) -> UserOut:
    return UserOut(
        id=uuid.uuid4(),
        email=email,
        is_active=True,
        is_sysadmin=False,
        is_approved=False,
        approved_at=None,
        approved_by_user_id=None,
        ui_theme=UITheme.SYSTEM,
    )


@router.get("/registration-settings", response_model=RegistrationSettingsOut)
def registration_settings():
    settings = get_settings()
    return RegistrationSettingsOut(
        allow_self_registration=settings.allow_self_registration,
        password_min_length=settings.password_min_length,
        password_require_lowercase=settings.password_require_lowercase,
        password_require_uppercase=settings.password_require_uppercase,
        password_require_number=settings.password_require_number,
        password_require_special=settings.password_require_special,
        sso_enabled=settings.oidc_enabled,
        sso_display_name=settings.oidc_display_name if settings.oidc_enabled else None,
    )


@router.get("/security-settings", response_model=SecuritySettingsOut)
def security_settings(_admin: User = Depends(require_sysadmin)):
    settings = get_settings()
    return SecuritySettingsOut(
        allow_self_registration=settings.allow_self_registration,
        auth_require_csrf=settings.auth_require_csrf,
        auth_cookie_secure=settings.auth_cookie_secure,
        allow_never_expiring_api_tokens=settings.allow_never_expiring_api_tokens,
        password_min_length=settings.password_min_length,
        password_require_lowercase=settings.password_require_lowercase,
        password_require_uppercase=settings.password_require_uppercase,
        password_require_number=settings.password_require_number,
        password_require_special=settings.password_require_special,
        auth_login_max_attempts=settings.auth_login_max_attempts,
        auth_login_window_seconds=settings.auth_login_window_seconds,
        auth_login_lockout_seconds=settings.auth_login_lockout_seconds,
        default_api_token_expiry_days=settings.default_api_token_expiry_days,
        rbac_enabled=True,
        mfa_enabled=False,
        sso_enabled=settings.oidc_enabled,
        sso_display_name=settings.oidc_display_name if settings.oidc_enabled else None,
        sso_issuer=settings.oidc_issuer if settings.oidc_enabled else None,
        sso_allow_email_linking=settings.oidc_allow_email_linking if settings.oidc_enabled else False,
        sso_auto_provision=settings.oidc_auto_provision if settings.oidc_enabled else False,
        scim_enabled=False,
        password_history_enforced=False,
        session_idle_timeout_minutes=None,
    )


@router.post("/register", response_model=UserOut)
def register(payload: RegisterIn, request: Request, db: Session = Depends(get_db)):
    settings = get_settings()
    if not settings.allow_self_registration:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="self-registration is disabled")
    email = payload.email.lower()
    client_ip = resolve_client_ip(request)
    rate_limiter.check(
        request,
        "auth_register",
        limit=10,
        window_seconds=300,
        actor_key=f"register:{email}:{client_ip}",
        fail_open=False,
    )

    try:
        validate_password_strength(payload.password, **password_policy_kwargs(settings))
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    stmt = select(User).where(func.lower(User.email) == email)
    existing = db.execute(stmt).scalar_one_or_none()
    if existing is not None:
        write_audit_event(
            db,
            action="USER_SELF_REGISTER_DUPLICATE",
            object_type="user",
            object_id=str(existing.id),
            metadata={**request_meta(request), "email": email},
        )
        db.commit()
        return _registration_acknowledgement(email)

    user = User(
        email=email,
        password_hash=hash_password(payload.password),
        is_active=True,
        is_sysadmin=False,
        is_approved=False,
        approved_at=None,
        approved_by_user_id=None,
    )
    db.add(user)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        write_audit_event(
            db,
            action="USER_SELF_REGISTER_DUPLICATE",
            object_type="user",
            object_id=email,
            metadata={**request_meta(request), "email": email, "reason": "integrity_error"},
        )
        db.commit()
        return _registration_acknowledgement(email)

    write_audit_event(
        db,
        action="USER_SELF_REGISTERED",
        object_type="user",
        object_id=str(user.id),
        actor_user_id=user.id,
        metadata={**request_meta(request), "email": user.email, "is_approved": user.is_approved},
    )
    db.commit()
    db.refresh(user)
    return _to_user_out(user)


@router.post("/login", response_model=SessionOut)
def login(payload: LoginIn, request: Request, response: Response, db: Session = Depends(get_db)):
    email = payload.email.lower()
    client_ip = resolve_client_ip(request)

    throttle = check_login_throttle(email, client_ip)
    if throttle.blocked:
        detail = "Too many failed login attempts. Try again later."
        headers = {"Retry-After": str(throttle.retry_after_seconds)} if throttle.retry_after_seconds else None
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=detail, headers=headers)

    rate_limiter.check(
        request,
        "auth_login",
        limit=20,
        window_seconds=60,
        actor_key=f"login:{email}",
        fail_open=False,
    )

    # Keep session issuance ordered with password resets, disablement, and
    # session-wide revocation. Under READ COMMITTED a waiter observes the
    # committed user state before it verifies credentials.
    stmt = select(User).where(func.lower(User.email) == email).with_for_update()
    user = db.execute(stmt).scalar_one_or_none()
    if user is None or not verify_password(payload.password, user.password_hash):
        record_login_failure(email, client_ip)
        write_audit_event(
            db,
            action="LOGIN_FAILED",
            object_type="user",
            object_id=email,
            metadata=request_meta(request),
        )
        db.commit()
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="invalid credentials")

    if not user.is_approved:
        record_login_failure(email, client_ip)
        write_audit_event(
            db,
            action="LOGIN_BLOCKED_UNAPPROVED",
            object_type="user",
            object_id=str(user.id),
            actor_user_id=user.id,
            metadata=request_meta(request),
        )
        db.commit()
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="invalid credentials")

    if not user.is_active:
        record_login_failure(email, client_ip)
        write_audit_event(
            db,
            action="LOGIN_BLOCKED_DISABLED",
            object_type="user",
            object_id=str(user.id),
            actor_user_id=user.id,
            metadata=request_meta(request),
        )
        db.commit()
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="invalid credentials")

    clear_login_failures(email, client_ip)

    # The user row remains locked through this transaction. Rehash only after
    # credential, approval and active-state checks; this preserves the password
    # and session version while bringing older Argon2 parameters up to policy.
    if password_needs_rehash(user.password_hash):
        user.password_hash = hash_password(payload.password)

    refresh_raw = random_token(48)
    refresh_hash = hash_external_token(refresh_raw)
    settings = get_settings()

    refresh = RefreshToken(
        user_id=user.id,
        token_hash=refresh_hash,
        expires_at=datetime.now(tz=UTC) + timedelta(days=settings.refresh_token_days),
    )
    db.add(refresh)
    db.flush()
    access_token = make_access_token(str(user.id), getattr(user, "session_version", 1), session_id=str(refresh.id))
    csrf_token = generate_csrf_token()
    set_auth_cookies(response, access_token, csrf_token)
    set_refresh_cookie(response, refresh_raw)

    write_audit_event(
        db,
        action="LOGIN_SUCCESS",
        object_type="user",
        object_id=str(user.id),
        actor_user_id=user.id,
        metadata=request_meta(request),
    )
    db.commit()

    return SessionOut(user=_to_user_out(user))


@router.get("/oidc/start", include_in_schema=False)
def oidc_start(
    request: Request,
    next_path: str | None = Query(default=None, alias="next", max_length=2048),
):
    settings = get_settings()
    if not settings.oidc_enabled:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="single sign-on is not enabled")
    normalized_next_path = normalize_next_path(next_path)
    try:
        rate_limiter.check(
            request,
            "auth_oidc_start",
            limit=settings.oidc_start_rate_limit,
            window_seconds=settings.oidc_start_rate_window_seconds,
            actor_key="oidc-start",
            fail_open=False,
        )
    except HTTPException as exc:
        if exc.status_code == status.HTTP_429_TOO_MANY_REQUESTS:
            return _oidc_failure_redirect("rate_limited", next_path=normalized_next_path)
        if exc.status_code == status.HTTP_503_SERVICE_UNAVAILABLE:
            return _oidc_failure_redirect("state_unavailable", next_path=normalized_next_path)
        raise
    try:
        authorization_url, correlation = create_authorization_request(
            oidc_redis_client,
            settings,
            normalized_next_path,
        )
    except OIDCError as exc:
        return _oidc_failure_redirect(exc.code, next_path=normalized_next_path)

    response = RedirectResponse(authorization_url, status_code=status.HTTP_303_SEE_OTHER)
    response.set_cookie(
        settings.auth_oidc_state_cookie_name,
        correlation,
        domain=settings.auth_cookie_domain,
        path=settings.auth_cookie_path,
        max_age=settings.oidc_state_ttl_seconds,
        secure=settings.auth_cookie_secure,
        samesite="lax",
        httponly=True,
    )
    response.headers["Cache-Control"] = "no-store"
    return response


@router.get("/oidc/callback", include_in_schema=False)
def oidc_callback(
    request: Request,
    code: str | None = Query(default=None, max_length=8192),
    state_value: str | None = Query(default=None, alias="state", max_length=512),
    provider_error: str | None = Query(default=None, alias="error", max_length=256),
    db: Session = Depends(get_db),
):
    settings = get_settings()
    if not settings.oidc_enabled:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="single sign-on is not enabled")
    try:
        rate_limiter.check(
            request,
            "auth_oidc_callback",
            limit=settings.oidc_callback_rate_limit,
            window_seconds=settings.oidc_callback_rate_window_seconds,
            actor_key="oidc-callback",
            fail_open=False,
        )
    except HTTPException as exc:
        if exc.status_code == status.HTTP_429_TOO_MANY_REQUESTS:
            return _oidc_pre_admission_failure_redirect(
                error_code="rate_limited",
                next_path="/projects",
                retry_after_seconds=_retry_after_from_http_exception(exc),
            )
        if exc.status_code == status.HTTP_503_SERVICE_UNAVAILABLE:
            return _oidc_pre_admission_failure_redirect(
                error_code="state_unavailable",
                next_path="/projects",
                retry_after_seconds=_retry_after_from_http_exception(exc),
            )
        raise

    next_path = "/projects"
    try:
        oidc_state = consume_authorization_state(
            oidc_redis_client,
            settings,
            state=state_value or "",
            correlation=request.cookies.get(settings.auth_oidc_state_cookie_name),
        )
        next_path = oidc_state.next_path
        try:
            rate_limiter.check(
                request,
                "auth_oidc_callback_correlation",
                limit=settings.oidc_callback_correlation_rate_limit,
                window_seconds=settings.oidc_callback_correlation_rate_window_seconds,
                actor_key=f"oidc-correlation:{oidc_state.correlation}",
                fail_open=False,
            )
        except HTTPException as exc:
            if exc.status_code == status.HTTP_429_TOO_MANY_REQUESTS:
                raise OIDCError(
                    "Too many single sign-on callbacks. Start sign-in again shortly.",
                    code="rate_limited",
                    retry_after_seconds=_retry_after_from_http_exception(exc),
                ) from exc
            if exc.status_code == status.HTTP_503_SERVICE_UNAVAILABLE:
                raise OIDCError(
                    "Single sign-on state could not be verified. Try again.",
                    code="state_unavailable",
                    retry_after_seconds=_retry_after_from_http_exception(exc),
                ) from exc
            raise
        if provider_error:
            raise OIDCError("The identity provider did not authorize sign-in.", code="provider_denied")
        identity = exchange_code(
            settings,
            code=code or "",
            verifier=oidc_state.verifier,
            nonce=oidc_state.nonce,
        )
        user, external_identity, resolution_mode = _resolve_oidc_user(db, identity)
        if not user.is_active or not user.is_approved:
            raise OIDCError("This account is not permitted to sign in.", code="account_unavailable")

        refresh_raw = random_token(48)
        refresh = RefreshToken(
            user_id=user.id,
            token_hash=hash_external_token(refresh_raw),
            expires_at=datetime.now(tz=UTC) + timedelta(days=settings.refresh_token_days),
        )
        db.add(refresh)
        db.flush()
        external_identity.last_login_at = datetime.now(tz=UTC)
        db.add(external_identity)
        _write_oidc_resolution_audit(
            db,
            request,
            user=user,
            external_identity=external_identity,
            resolution_mode=resolution_mode,
        )
        response = RedirectResponse(next_path, status_code=status.HTTP_303_SEE_OTHER)
        set_auth_cookies(
            response,
            make_access_token(str(user.id), getattr(user, "session_version", 1), session_id=str(refresh.id)),
            generate_csrf_token(),
        )
        set_refresh_cookie(response, refresh_raw)
        write_audit_event(
            db,
            action="OIDC_LOGIN_SUCCESS",
            object_type="user",
            object_id=str(user.id),
            actor_user_id=user.id,
            metadata={
                **request_meta(request),
                "issuer_key": external_identity.issuer_key,
                "identity_linked": resolution_mode in {"auto_provisioned", "email_linked"},
                "resolution_mode": resolution_mode,
                "email": user.email,
            },
        )
        db.commit()
        _clear_oidc_state_cookie(response, settings)
        response.headers["Cache-Control"] = "no-store"
        return response
    except OIDCError as exc:
        return _oidc_callback_failure_response(
            db,
            request,
            settings,
            error_code=exc.code,
            next_path=next_path,
            retry_after_seconds=exc.retry_after_seconds,
        )
    except SQLAlchemyError as exc:
        log_safe_exception(logger, "oidc_callback_database_failure", exc,
            request_id=getattr(request.state, "request_id", "unknown"))
        return _oidc_callback_failure_response(
            db,
            request,
            settings,
            error_code="database_unavailable",
            next_path=next_path,
        )
    except Exception as exc:  # noqa: BLE001
        log_safe_exception(logger, "oidc_callback_unexpected_failure", exc,
            request_id=getattr(request.state, "request_id", "unknown"))
        return _oidc_callback_failure_response(
            db,
            request,
            settings,
            error_code="internal_error",
            next_path=next_path,
        )


@router.post("/refresh", response_model=RefreshOut)
def refresh(request: Request, response: Response, payload: RefreshIn | None = None, db: Session = Depends(get_db)):
    refresh_raw, refresh_source = _resolve_refresh_token_raw(request, payload)
    if refresh_source == "cookie":
        _enforce_csrf_if_needed(request)
    token_hash = hash_external_token(refresh_raw)
    # Apply both per-client and per-token throttles. Per-token alone is bypassable with random tokens.
    rate_limiter.check(
        request,
        "auth_refresh",
        limit=120,
        window_seconds=60,
        actor_key="refresh",
        fail_open=False,
    )
    rate_limiter.check(
        request,
        "auth_refresh",
        limit=60,
        window_seconds=60,
        actor_key=f"refresh:{token_hash}",
        fail_open=False,
    )

    now = datetime.now(tz=UTC)
    candidate_user_id = _refresh_candidate_user_id(db, token_hash, now)
    if candidate_user_id is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="invalid refresh token")

    # Session-wide revocation takes the user row before updating its refresh
    # tokens. Use the same order here to avoid user/token lock inversion.
    user = _lock_session_user(db, candidate_user_id)
    if user is None or not user.is_active or not user.is_approved:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="invalid refresh token")

    refresh_token = _consume_refresh_token(db, token_hash, now)
    if refresh_token is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="invalid refresh token")
    if refresh_token.user_id != candidate_user_id:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="invalid refresh token")

    new_refresh_raw = random_token(48)
    new_refresh_hash = hash_external_token(new_refresh_raw)
    settings = get_settings()
    replacement = RefreshToken(
        user_id=refresh_token.user_id,
        token_hash=new_refresh_hash,
        expires_at=datetime.now(tz=UTC) + timedelta(days=settings.refresh_token_days),
    )
    db.add(replacement)
    db.flush()

    access_token = make_access_token(
        str(refresh_token.user_id),
        getattr(user, "session_version", 1),
        session_id=str(replacement.id),
    )
    csrf_token = generate_csrf_token()
    set_auth_cookies(response, access_token, csrf_token)
    set_refresh_cookie(response, new_refresh_raw)
    write_audit_event(
        db,
        action="TOKEN_REFRESHED",
        object_type="refresh_token",
        object_id=str(refresh_token.id),
        actor_user_id=refresh_token.user_id,
        metadata=request_meta(request),
    )
    db.commit()
    return RefreshOut()


@router.post("/logout")
def logout(request: Request, response: Response, payload: RefreshIn | None = None, db: Session = Depends(get_db)):
    settings = get_settings()
    if request.cookies.get(settings.auth_cookie_name) or request.cookies.get(settings.auth_refresh_cookie_name):
        _enforce_csrf_if_needed(request)
    refresh_raw, _ = _resolve_refresh_token_raw(request, payload, raise_when_missing=False)
    if refresh_raw:
        token_hash = hash_external_token(refresh_raw)
        stmt = select(RefreshToken).where(RefreshToken.token_hash == token_hash, RefreshToken.revoked_at.is_(None))
        refresh_token = db.execute(stmt).scalar_one_or_none()
        if refresh_token is not None:
            refresh_token.revoked_at = datetime.now(tz=UTC)
            write_audit_event(
                db,
                action="LOGOUT",
                object_type="refresh_token",
                object_id=str(refresh_token.id),
                actor_user_id=refresh_token.user_id,
                metadata=request_meta(request),
            )
            db.add(refresh_token)
            db.commit()
    clear_auth_cookies(response)
    return {"ok": True}


@router.post("/logout-all")
def logout_all(request: Request, response: Response, db: Session = Depends(get_db), user: User = Depends(require_session_user)):
    locked_user = _lock_session_user(db, user.id)
    if locked_user is None or not locked_user.is_active or not locked_user.is_approved:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="authentication required")
    user = locked_user
    stmt = select(RefreshToken).where(RefreshToken.user_id == user.id, RefreshToken.revoked_at.is_(None))
    active_tokens = db.execute(stmt).scalars().all()
    revoked = 0
    now = datetime.now(tz=UTC)
    user.session_version = next_session_version(getattr(user, "session_version", 1))
    db.add(user)
    for token in active_tokens:
        token.revoked_at = now
        db.add(token)
        revoked += 1

    write_audit_event(
        db,
        action="LOGOUT_ALL",
        object_type="user",
        object_id=str(user.id),
        actor_user_id=user.id,
        metadata={**request_meta(request), "revoked_sessions": revoked, "session_version": user.session_version},
    )
    db.commit()
    clear_auth_cookies(response)
    return {"ok": True, "revoked_sessions": revoked}


@router.get("/me", response_model=UserOut)
def me(user: User = Depends(get_current_user)):
    return _to_user_out(user)


@router.patch("/me/theme", response_model=UserOut)
def update_theme(payload: ThemeUpdateIn, db: Session = Depends(get_db), user: User = Depends(require_session_user),
                 auth: AuthContext = Depends(get_auth_context)):
    lock_mutation_identity(auth, db)
    user.ui_theme = payload.ui_theme
    db.add(user)
    db.commit()
    db.refresh(user)
    return _to_user_out(user)


@router.post("/change-password")
def change_password(
    payload: ChangePasswordIn,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_session_user),
    auth: AuthContext = Depends(get_auth_context),
):
    locked_user = _lock_session_user(db, user.id)
    if locked_user is None or not locked_user.is_active or not locked_user.is_approved:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="authentication required")
    user = locked_user
    lock_mutation_identity(auth, db)
    if not verify_password(payload.current_password, user.password_hash):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="current password is incorrect")

    settings = get_settings()
    try:
        validate_password_strength(payload.new_password, **password_policy_kwargs(settings))
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    now = datetime.now(tz=UTC)
    user.password_hash = hash_password(payload.new_password)
    user.session_version = next_session_version(getattr(user, "session_version", 1))
    db.add(user)
    active_sessions = db.execute(
        select(RefreshToken).where(RefreshToken.user_id == user.id, RefreshToken.revoked_at.is_(None))
    ).scalars().all()
    for session in active_sessions:
        session.revoked_at = now
        db.add(session)
    write_audit_event(
        db,
        action="PASSWORD_CHANGED",
        object_type="user",
        object_id=str(user.id),
        actor_user_id=user.id,
        metadata={
            **request_meta(request),
            "revoked_sessions": len(active_sessions),
            "session_version": user.session_version,
        },
    )
    db.commit()
    return {"ok": True}


@router.post("/api-tokens", response_model=ApiTokenCreateOut, dependencies=[Depends(serialize_actor_mutation)])
def create_api_token(
    payload: ApiTokenCreateIn,
    request: Request,
    db: Session = Depends(get_db),
    auth: AuthContext = Depends(require_token_scopes(SCOPE_WRITE_TOKENS)),
):
    settings = get_settings()
    if auth.user_id is None:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="user login required")
    if settings.require_user_for_api_token_create and auth.token_id is not None:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="user login required")

    role = get_project_role(db, auth, payload.project_id)
    if role != ProjectRole.ADMIN:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="project admin required")

    auth = _lock_token_creation_actor(db, auth, payload.project_id)
    owner = db.get(User, auth.user_id)
    if owner is None:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="user login required")
    rate_limiter.check(
        request,
        "api_token_create",
        limit=30,
        window_seconds=300,
        actor_key=f"user:{auth.user_id}",
        fail_open=False,
    )

    token_raw = random_token(48)
    token_hash = hash_external_token(token_raw)

    expires_in_days = payload.expires_in_days
    if expires_in_days is None:
        expires_in_days = settings.default_api_token_expiry_days
    if expires_in_days == 0 and not settings.allow_never_expiring_api_tokens:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="never-expiring api tokens are disabled")
    expires_at = datetime.now(tz=UTC) + timedelta(days=expires_in_days) if expires_in_days else None

    scopes = normalize_token_scopes(payload.scopes)
    if not scopes:
        scopes = default_scopes_for_project_role(payload.role)
    _enforce_scope_policy_for_owner(owner, payload.role, scopes)

    token = ApiToken(
        user_id=auth.user_id,
        project_id=payload.project_id,
        token_hash=token_hash,
        name=payload.name,
        role=payload.role,
        scopes=scopes,
        expires_at=expires_at,
    )
    db.add(token)
    db.flush()
    write_audit_event(
        db,
        action="API_TOKEN_CREATED",
        object_type="api_token",
        object_id=str(token.id),
        actor_user_id=auth.user_id,
        actor_token_id=auth.token_id,
        project_id=payload.project_id,
        metadata={**request_meta(request), "scopes": scopes, "expires_at": expires_at.isoformat() if expires_at else None},
    )
    db.commit()
    db.refresh(token)

    return ApiTokenCreateOut(
        token=token_raw,
        token_meta=ApiTokenOut(
            id=token.id,
            project_id=token.project_id,
            name=token.name,
            role=token.role,
            scopes=normalize_token_scopes(token.scopes),
            last_used_at=token.last_used_at,
            expires_at=token.expires_at,
            created_at=token.created_at,
            revoked_at=token.revoked_at,
        ),
    )


def _lock_token_creation_actor(db: Session, auth: AuthContext, project_id: uuid.UUID) -> AuthContext:
    # Freeze admission before generating a credential; a late FK wait cannot
    # publish a credential after a completed revocation.
    lock_project_admin_guard(db, project_id)
    project = db.execute(select(Project.id).where(Project.id == project_id)
        .with_for_update(key_share=True)).scalar_one_or_none()
    if project is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="project not found")
    return lock_project_mutation_actor(auth, db, project_id, ProjectRole.ADMIN, SCOPE_WRITE_TOKENS)


@router.get("/api-tokens", response_model=list[ApiTokenOut])
def list_api_tokens(
    db: Session = Depends(get_db),
    auth: AuthContext = Depends(require_token_scopes(SCOPE_READ_TOKENS)),
):
    if auth.user_id is None:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="user login required")
    stmt = select(ApiToken).where(ApiToken.user_id == auth.user_id).order_by(ApiToken.created_at.desc())
    if auth.token_id is not None:
        stmt = stmt.where(ApiToken.project_id == auth.token_project_id)
    tokens = db.execute(stmt).scalars().all()
    return [
        ApiTokenOut(
            id=t.id,
            project_id=t.project_id,
            name=t.name,
            role=t.role,
            scopes=normalize_token_scopes(t.scopes),
            last_used_at=t.last_used_at,
            expires_at=t.expires_at,
            created_at=t.created_at,
            revoked_at=t.revoked_at,
        )
        for t in tokens
    ]


@router.delete("/api-tokens/{token_id}", dependencies=[Depends(serialize_actor_mutation)])
def revoke_api_token(
    token_id: uuid.UUID,
    request: Request,
    db: Session = Depends(get_db),
    auth: AuthContext = Depends(require_token_scopes(SCOPE_WRITE_TOKENS)),
):
    if auth.user_id is None:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="user login required")

    token, auth = _lock_owned_token_target(db, auth, token_id)

    token.revoked_at = datetime.now(tz=UTC)
    db.add(token)
    write_audit_event(
        db,
        action="API_TOKEN_REVOKED",
        object_type="api_token",
        object_id=str(token.id),
        actor_user_id=auth.user_id,
        actor_token_id=auth.token_id,
        project_id=token.project_id,
        metadata=request_meta(request),
    )
    db.commit()
    return {"ok": True}


def _lock_owned_token_target(db: Session, auth: AuthContext, token_id: uuid.UUID):
    stmt = select(ApiToken).where(ApiToken.id == token_id, ApiToken.user_id == auth.user_id)
    if auth.token_id is not None:
        stmt = stmt.where(ApiToken.project_id == auth.token_project_id)
    token = db.execute(stmt.with_for_update(key_share=True).execution_options(populate_existing=True)).scalar_one_or_none()
    if token is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="token not found")
    if auth.token_id is not None:
        current = lock_project_mutation_actor(auth, db, auth.token_project_id, ProjectRole.VIEWER, SCOPE_WRITE_TOKENS)
    else:
        current = lock_mutation_identity(auth, db)
    return token, current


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


def _resolve_oidc_user(db: Session, identity: OIDCIdentity) -> tuple[User, ExternalIdentity, str]:
    settings = get_settings()
    external_key = identity_key(identity.issuer, identity.subject)
    provider_key = issuer_key(identity.issuer)
    external = db.execute(
        select(ExternalIdentity)
        .where(ExternalIdentity.identity_key == external_key)
        .with_for_update()
    ).scalar_one_or_none()
    if external is not None:
        user = db.execute(
            select(User).where(User.id == external.user_id).with_for_update()
        ).scalar_one_or_none()
        if user is None:
            raise OIDCError("The linked single sign-on account is unavailable.", code="identity_orphaned")
        return user, external, "existing_binding"

    email = _require_automatic_identity_email(identity)
    user = db.execute(
        select(User)
        .where(func.lower(User.email) == email)
        .with_for_update()
    ).scalar_one_or_none()
    if user is not None and not settings.oidc_allow_email_linking:
        raise OIDCError(
            "An account with this email exists but automatic identity linking is disabled.",
            code="linking_disabled",
        )
    resolution_mode = "email_linked"
    if user is None:
        if not settings.oidc_auto_provision:
            raise OIDCError(
                "No local account is linked to this identity. Ask an administrator for access.",
                code="provisioning_disabled",
            )
        user = User(
            email=email,
            password_hash=hash_password(random_token(64)),
            is_active=True,
            is_sysadmin=False,
            is_approved=True,
            approved_at=datetime.now(tz=UTC),
            approved_by_user_id=None,
        )
        db.add(user)
        try:
            db.flush()
        except IntegrityError:
            db.rollback()
            concurrent_external = db.execute(
                select(ExternalIdentity)
                .where(ExternalIdentity.identity_key == external_key)
                .with_for_update()
            ).scalar_one_or_none()
            if concurrent_external is not None:
                concurrent_user = db.execute(
                    select(User)
                    .where(User.id == concurrent_external.user_id)
                    .with_for_update()
                ).scalar_one_or_none()
                if concurrent_user is None:
                    raise OIDCError(
                        "The linked single sign-on account is unavailable.",
                        code="identity_orphaned",
                    )
                return concurrent_user, concurrent_external, "existing_binding_after_race"
            user = db.execute(
                select(User)
                .where(func.lower(User.email) == email)
                .with_for_update()
            ).scalar_one_or_none()
            if user is None:
                raise OIDCError("The single sign-on account could not be provisioned.", code="provision_failed")
            if not settings.oidc_allow_email_linking:
                raise OIDCError(
                    "An account with this email exists but automatic identity linking is disabled.",
                    code="linking_disabled",
                )
        else:
            resolution_mode = "auto_provisioned"

    external = ExternalIdentity(
        user_id=user.id,
        identity_key=external_key,
        issuer_key=provider_key,
        issuer=identity.issuer,
        subject=identity.subject,
        email_at_link=email,
        last_login_at=datetime.now(tz=UTC),
    )
    db.add(external)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        external = db.execute(
            select(ExternalIdentity)
            .where(ExternalIdentity.identity_key == external_key)
            .with_for_update()
        ).scalar_one_or_none()
        if external is None:
            raise OIDCError(
                "This account already has a different identity for the configured provider.",
                code="identity_conflict",
            )
        user = db.execute(
            select(User).where(User.id == external.user_id).with_for_update()
        ).scalar_one_or_none()
        if user is None:
            raise OIDCError("The linked single sign-on account is unavailable.", code="identity_orphaned")
        return user, external, "existing_binding_after_race"
    return user, external, resolution_mode


def _require_automatic_identity_email(identity: OIDCIdentity) -> str:
    if identity.email is not None and identity.email_error_code is None:
        return identity.email
    error_code = identity.email_error_code or "missing_email"
    messages = {
        "missing_email": "The identity provider did not return a usable email claim.",
        "invalid_email": "The identity provider returned an invalid email address.",
        "email_not_verified": "The identity provider did not verify the email address.",
        "domain_not_allowed": "This email domain is not allowed to use single sign-on.",
    }
    raise OIDCError(messages.get(error_code, messages["missing_email"]), code=error_code)


def _write_oidc_resolution_audit(
    db: Session,
    request: Request,
    *,
    user: User,
    external_identity: ExternalIdentity,
    resolution_mode: str,
) -> None:
    common_metadata = {
        **request_meta(request),
        "user_id": str(user.id),
        "email": user.email,
        "issuer_key": external_identity.issuer_key,
        "identity_key": external_identity.identity_key,
        "resolution_mode": resolution_mode,
    }
    if resolution_mode == "auto_provisioned":
        write_audit_event(
            db,
            action="OIDC_USER_AUTO_PROVISIONED",
            object_type="user",
            object_id=str(user.id),
            actor_user_id=user.id,
            metadata=common_metadata,
        )
    elif resolution_mode == "email_linked":
        write_audit_event(
            db,
            action="OIDC_IDENTITY_LINKED_BY_EMAIL",
            object_type="external_identity",
            object_id=str(external_identity.id),
            actor_user_id=user.id,
            metadata=common_metadata,
        )


def _record_oidc_failure_best_effort(db: Session, request: Request, error_code: str) -> None:
    try:
        write_audit_event(
            db,
            action="OIDC_LOGIN_FAILED",
            object_type="external_identity",
            object_id=error_code,
            metadata={**request_meta(request), "error_code": error_code},
        )
        db.commit()
    except Exception as audit_error:
        try:
            db.rollback()
        except Exception as rollback_error:
            log_safe_exception(logger, "oidc_failure_audit_rollback_failed", rollback_error,
                request_id=getattr(request.state, "request_id", "unknown"), code=error_code)
        log_safe_exception(logger, "oidc_failure_audit_failed", audit_error,
            request_id=getattr(request.state, "request_id", "unknown"), code=error_code)


def _oidc_callback_failure_response(
    db: Session,
    request: Request,
    settings,
    *,
    error_code: str,
    next_path: str,
    clear_state: bool = True,
    retry_after_seconds: int | None = None,
) -> RedirectResponse:
    try:
        db.rollback()
    except Exception as exc:  # noqa: BLE001
        log_safe_exception(logger, "oidc_callback_rollback_failed", exc,
            request_id=getattr(request.state, "request_id", "unknown"), code=error_code)
    _record_oidc_failure_best_effort(db, request, error_code)
    response = _oidc_failure_redirect(error_code, next_path=next_path)
    if clear_state:
        _clear_oidc_state_cookie(response, settings)
    if retry_after_seconds is not None:
        response.headers["Retry-After"] = str(max(1, min(retry_after_seconds, 3600)))
    return response


def _retry_after_from_http_exception(exc: HTTPException) -> int | None:
    raw = (exc.headers or {}).get("Retry-After")
    try:
        value = int(str(raw))
    except (TypeError, ValueError):
        return None
    return max(1, min(value, 3600))


def _oidc_pre_admission_failure_redirect(
    *,
    error_code: str,
    next_path: str,
    retry_after_seconds: int | None,
) -> RedirectResponse:
    # A rejected request must not turn the rate limiter into an unbounded
    # database-write primitive. HTTP metrics retain the bounded rejection
    # signal; no state has been consumed and the browser cookie remains usable.
    response = _oidc_failure_redirect(error_code, next_path=next_path)
    if retry_after_seconds is not None:
        response.headers["Retry-After"] = str(max(1, min(retry_after_seconds, 3600)))
    return response


def _oidc_failure_redirect(error_code: str, *, next_path: str) -> RedirectResponse:
    query = urlencode({"oidc_error": error_code, "next": normalize_next_path(next_path)})
    # The SPA's login route is the root document. Redirecting through an
    # unknown client route would trigger the wildcard navigation and discard
    # the provider error/query context before LoginPage can render it.
    response = RedirectResponse(f"/?{query}", status_code=status.HTTP_303_SEE_OTHER)
    response.headers["Cache-Control"] = "no-store"
    return response


def _clear_oidc_state_cookie(response: Response, settings) -> None:
    response.delete_cookie(
        settings.auth_oidc_state_cookie_name,
        domain=settings.auth_cookie_domain,
        path=settings.auth_cookie_path,
    )


def _enforce_scope_policy_for_owner(owner: User, role: ProjectRole, scopes: list[str]) -> None:
    if owner.is_sysadmin:
        return
    allowed_scopes = set(default_scopes_for_project_role(role))
    disallowed = sorted(scope for scope in scopes if scope not in allowed_scopes)
    if disallowed:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"non-sysadmin token scopes must match role defaults: {', '.join(disallowed)}",
        )


def _resolve_refresh_token_raw(request: Request, payload: RefreshIn | None, *, raise_when_missing: bool = True) -> tuple[str | None, str | None]:
    settings = get_settings()
    refresh_cookie = request.cookies.get(settings.auth_refresh_cookie_name)
    if refresh_cookie:
        return refresh_cookie, "cookie"

    if payload is not None and payload.refresh_token:
        return payload.refresh_token, "body"

    if raise_when_missing:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="invalid refresh token")
    return None, None


def _consume_refresh_token(db: Session, token_hash: str, now: datetime) -> RefreshToken | None:
    row = db.execute(
        update(RefreshToken)
        .where(
            RefreshToken.token_hash == token_hash,
            RefreshToken.revoked_at.is_(None),
            RefreshToken.expires_at >= now,
        )
        .values(revoked_at=now)
        .returning(RefreshToken)
    ).first()
    if row is None:
        return None
    return row[0]


def _refresh_candidate_user_id(db: Session, token_hash: str, now: datetime) -> uuid.UUID | None:
    return db.execute(
        select(RefreshToken.user_id).where(
            RefreshToken.token_hash == token_hash,
            RefreshToken.revoked_at.is_(None),
            RefreshToken.expires_at >= now,
        )
    ).scalar_one_or_none()


def _lock_session_user(db: Session, user_id: uuid.UUID) -> User | None:
    return db.execute(
        select(User).where(User.id == user_id).with_for_update()
    ).scalar_one_or_none()
