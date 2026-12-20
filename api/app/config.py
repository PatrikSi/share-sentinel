import re
from functools import lru_cache
from ipaddress import ip_network
from math import isfinite
from urllib.parse import SplitResult, urlsplit

from pydantic import EmailStr, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.password_policy import password_policy_kwargs, validate_password_strength

PLACEHOLDER_PREFIXES = ("change-me", "changeme", "replace-", "replace_", "example-", "your-")
DEFAULT_JWT_SECRET = "dev-secret-not-for-production-0123456789"
DEFAULT_TOKEN_PEPPER = "dev-token-pepper-not-for-production-012345"
MAX_UPLOAD_CHUNK_BYTES = 128 * 1024 * 1024
OIDC_EMAIL_DOMAIN_RE = re.compile(
    r"(?=.{1,253}\Z)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+"
    r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
)


def looks_like_placeholder(value: str | None) -> bool:
    normalized = str(value or "").strip().lower()
    return any(normalized.startswith(prefix) for prefix in PLACEHOLDER_PREFIXES)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(extra="ignore")

    app_env: str = "development"
    app_name: str = "share-sentinel-api"
    log_level: str = "INFO"
    api_root_path: str = ""

    database_url: str = "postgresql+psycopg://share_sentinel:share_sentinel@db:5432/share_sentinel"
    api_database_pool_size: int = 10
    api_database_max_overflow: int = 20
    api_database_pool_timeout_seconds: int = 10
    api_database_pool_recycle_seconds: int = 1800
    api_database_connect_timeout_seconds: int = 5
    api_database_statement_timeout_ms: int = 30_000
    api_database_lock_timeout_ms: int = 5_000
    api_run_diff_max_items: int = 250_000
    api_comparison_max_active_per_project: int = 3
    api_comparison_rate_limit: int = 12
    api_comparison_rate_window_seconds: int = 60
    api_inventory_export_max_concurrent: int = 4
    api_inventory_export_lease_seconds: int = 300
    api_inventory_export_rate_limit: int = 12
    api_inventory_export_rate_window_seconds: int = 60
    api_inventory_search_branches: bool = True
    api_saved_investigations_max_per_project: int = 200
    migration_database_connect_timeout_seconds: int = 10
    migration_database_lock_timeout_ms: int = 60_000
    redis_url: str = "redis://redis:6379/0"
    redis_connect_timeout_seconds: float = 3.0
    redis_socket_timeout_seconds: float = 5.0

    notification_encryption_keys: SecretStr = SecretStr("")
    notification_webhook_allowed_hosts: str = ""
    notification_webhook_private_hosts: str = ""
    notification_email_allowed_domains: str = ""
    notification_smtp_host: str = ""
    notification_smtp_port: int = Field(default=587, ge=1, le=65535)
    notification_smtp_username: str = ""
    notification_smtp_password: SecretStr = SecretStr("")
    notification_smtp_from: str = ""
    notification_smtp_tls: str = "starttls"
    notification_delivery_timeout_seconds: float = Field(default=10.0, ge=1, le=20)
    notification_poll_seconds: float = Field(default=10.0, ge=1, le=60)
    notification_history_days: int = Field(default=30, ge=7, le=365)

    artifact_storage_path: str = "/artifacts"
    artifact_storage_min_free_bytes: int = 1024 * 1024 * 1024
    artifact_storage_min_free_percent: float = 5.0

    jwt_secret: str = DEFAULT_JWT_SECRET
    metrics_bearer_token: str | None = None
    jwt_issuer: str = "share-sentinel"
    access_token_minutes: int = 15
    refresh_token_days: int = 14
    token_pepper: str = DEFAULT_TOKEN_PEPPER
    require_user_for_api_token_create: bool = True
    allow_legacy_unscoped_tokens: bool = False
    default_api_token_expiry_days: int = 90
    allow_never_expiring_api_tokens: bool = False
    api_token_last_used_update_interval_seconds: int = 300
    auth_cookie_name: str = "share_sentinel_session"
    auth_cookie_domain: str | None = None
    auth_cookie_path: str = "/"
    auth_cookie_secure: bool = False
    auth_cookie_samesite: str = "lax"
    auth_csrf_cookie_name: str = "share_sentinel_csrf"
    auth_csrf_header_name: str = "x-csrf-token"
    auth_refresh_cookie_name: str = "share_sentinel_refresh"
    auth_require_csrf: bool = True

    oidc_enabled: bool = False
    oidc_display_name: str = "Single sign-on"
    oidc_issuer: str | None = None
    oidc_authorization_endpoint: str | None = None
    oidc_token_endpoint: str | None = None
    oidc_jwks_uri: str | None = None
    oidc_client_id: str | None = None
    oidc_client_secret: str | None = None
    oidc_client_auth_method: str = "client_secret_basic"
    oidc_redirect_uri: str | None = None
    oidc_scopes: str = "openid profile email"
    oidc_email_claim: str = "email"
    oidc_allowed_email_domains: str = ""
    oidc_require_email_verified: bool = True
    oidc_auto_provision: bool = False
    oidc_allow_email_linking: bool = False
    oidc_state_ttl_seconds: int = 600
    oidc_http_timeout_seconds: float = 10.0
    oidc_jwks_cache_seconds: int = 3600
    oidc_max_response_bytes: int = 1024 * 1024
    oidc_clock_skew_seconds: int = 60
    oidc_start_rate_limit: int = 300
    oidc_start_rate_window_seconds: int = 60
    oidc_callback_rate_limit: int = 1200
    oidc_callback_rate_window_seconds: int = 60
    oidc_callback_correlation_rate_limit: int = 5
    oidc_callback_correlation_rate_window_seconds: int = 60
    oidc_token_exchange_max_concurrent: int = 8
    oidc_token_failure_backoff_seconds: int = 5
    auth_oidc_state_cookie_name: str = "share_sentinel_oidc_state"

    cors_origins: str = "http://localhost"
    trusted_hosts: str = "localhost,127.0.0.1,testserver"
    trusted_proxy_cidrs: str = ""
    allow_self_registration: bool = False

    upload_max_bytes: int = 10 * 1024 * 1024 * 1024
    upload_chunk_bytes: int = 8 * 1024 * 1024
    rate_limit_fail_open: bool = False
    redis_stream_retries: int = 3
    redis_stream_maxlen: int = 250000
    auth_login_max_attempts: int = 8
    auth_login_window_seconds: int = 300
    auth_login_lockout_seconds: int = 900
    password_min_length: int = 12
    password_require_lowercase: bool = True
    password_require_uppercase: bool = True
    password_require_number: bool = True
    password_require_special: bool = False
    seed_admin_email: EmailStr | None = None
    seed_admin_password: str | None = None

    @field_validator("app_env", mode="before")
    @classmethod
    def _normalize_app_env(cls, value: str) -> str:
        normalized = str(value).strip().lower() or "development"
        allowed = {"development", "dev", "testing", "test", "staging", "stage", "production", "prod"}
        if normalized not in allowed:
            raise ValueError(
                "app_env must be one of: development, dev, testing, test, staging, stage, production, prod"
            )
        return normalized

    @field_validator("log_level", mode="before")
    @classmethod
    def _normalize_log_level(cls, value: str) -> str:
        return str(value).strip().upper() or "INFO"

    @field_validator("auth_cookie_samesite", mode="before")
    @classmethod
    def _normalize_samesite(cls, value: str) -> str:
        normalized = str(value).strip().lower()
        if normalized not in {"lax", "strict", "none"}:
            raise ValueError("auth_cookie_samesite must be one of: lax, strict, none")
        return normalized

    @field_validator("auth_cookie_domain", mode="before")
    @classmethod
    def _normalize_cookie_domain(cls, value: str | None) -> str | None:
        normalized = str(value or "").strip()
        return normalized or None

    @field_validator("auth_csrf_header_name", mode="before")
    @classmethod
    def _normalize_csrf_header_name(cls, value: str) -> str:
        return str(value).strip().lower()

    @field_validator(
        "oidc_issuer",
        "oidc_authorization_endpoint",
        "oidc_token_endpoint",
        "oidc_jwks_uri",
        "oidc_client_id",
        "oidc_client_secret",
        "oidc_redirect_uri",
        mode="before",
    )
    @classmethod
    def _normalize_optional_oidc_value(cls, value: str | None) -> str | None:
        normalized = str(value or "").strip()
        return normalized or None

    @field_validator("oidc_client_id", mode="after")
    @classmethod
    def _validate_oidc_client_id_length(cls, value: str | None) -> str | None:
        if value is not None and len(value) > 512:
            raise ValueError("oidc_client_id must be 512 characters or less")
        return value

    @field_validator("oidc_client_secret", mode="after")
    @classmethod
    def _validate_oidc_client_secret_length(cls, value: str | None) -> str | None:
        if value is not None and len(value) > 8192:
            raise ValueError("oidc_client_secret must be 8192 characters or less")
        return value

    @field_validator("oidc_allowed_email_domains", mode="before")
    @classmethod
    def _validate_oidc_domains_length(cls, value: str) -> str:
        normalized = str(value or "").strip()
        if len(normalized) > 4096:
            raise ValueError("oidc_allowed_email_domains must be 4096 characters or less")
        return normalized

    @field_validator("oidc_display_name", "auth_oidc_state_cookie_name")
    @classmethod
    def _validate_bounded_oidc_label(cls, value: str, info) -> str:
        normalized = str(value).strip()
        if not normalized:
            raise ValueError(f"{info.field_name} must not be blank")
        if len(normalized) > 120:
            raise ValueError(f"{info.field_name} must be 120 characters or less")
        if any(ord(character) < 32 or ord(character) == 127 for character in normalized):
            raise ValueError(f"{info.field_name} must not contain control characters")
        if info.field_name == "auth_oidc_state_cookie_name" and not re.fullmatch(
            r"[!#$%&'*+\-.^_`|~0-9A-Za-z]+",
            normalized,
        ):
            raise ValueError("auth_oidc_state_cookie_name must be a valid HTTP cookie name")
        return normalized

    @field_validator("oidc_email_claim", mode="before")
    @classmethod
    def _validate_oidc_email_claim(cls, value: str) -> str:
        normalized = str(value or "").strip()
        if normalized != "email":
            raise ValueError(
                "oidc_email_claim must be email; automatic account linking only accepts "
                "the standard OIDC email claim covered by email_verified"
            )
        return normalized

    @field_validator("oidc_client_auth_method", mode="before")
    @classmethod
    def _validate_oidc_client_auth_method(cls, value: str) -> str:
        normalized = str(value).strip().lower()
        if normalized not in {"client_secret_basic", "client_secret_post"}:
            raise ValueError("oidc_client_auth_method must be client_secret_basic or client_secret_post")
        return normalized

    @field_validator("oidc_scopes", mode="before")
    @classmethod
    def _validate_oidc_scopes(cls, value: str) -> str:
        scopes = [scope for scope in str(value or "").split() if scope]
        missing = [required for required in ("openid", "email") if required not in scopes]
        if missing:
            raise ValueError(f"oidc_scopes must include: {', '.join(missing)}")
        if len(scopes) > 20 or any(len(scope) > 80 for scope in scopes):
            raise ValueError("oidc_scopes exceeds the supported scope count or length")
        return " ".join(dict.fromkeys(scopes))

    @field_validator("trusted_proxy_cidrs")
    @classmethod
    def _validate_trusted_proxy_cidrs(cls, value: str) -> str:
        normalized = str(value or "").strip()
        for raw_cidr in (item.strip() for item in normalized.split(",")):
            if not raw_cidr:
                continue
            try:
                ip_network(raw_cidr, strict=False)
            except ValueError as exc:
                raise ValueError(f"invalid trusted proxy CIDR: {raw_cidr}") from exc
        return normalized

    @field_validator("password_min_length")
    @classmethod
    def _validate_password_min_length(cls, value: int) -> int:
        if value < 1:
            raise ValueError("password_min_length must be at least 1")
        if value > 256:
            raise ValueError("password_min_length must be 256 or less")
        return value

    @field_validator("jwt_secret", "token_pepper")
    @classmethod
    def _validate_secret_length(cls, value: str, info) -> str:
        normalized = str(value).strip()
        if len(normalized) < 32:
            raise ValueError(f"{info.field_name} must be at least 32 characters")
        return normalized

    @field_validator("metrics_bearer_token", mode="before")
    @classmethod
    def _validate_metrics_bearer_token(cls, value: str | None) -> str | None:
        normalized = str(value or "").strip()
        if not normalized:
            return None
        if len(normalized) < 32:
            raise ValueError("metrics_bearer_token must be at least 32 characters")
        if looks_like_placeholder(normalized):
            raise ValueError("metrics_bearer_token must be replaced before startup")
        return normalized

    @field_validator("default_api_token_expiry_days")
    @classmethod
    def _validate_default_api_token_expiry_days(cls, value: int) -> int:
        if value < 0:
            raise ValueError("default_api_token_expiry_days must be 0 or greater")
        if value > 3650:
            raise ValueError("default_api_token_expiry_days must be 3650 or less")
        return value

    @field_validator(
        "access_token_minutes",
        "refresh_token_days",
        "upload_max_bytes",
        "upload_chunk_bytes",
        "redis_stream_retries",
        "redis_stream_maxlen",
        "auth_login_max_attempts",
        "auth_login_window_seconds",
        "auth_login_lockout_seconds",
        "oidc_state_ttl_seconds",
        "oidc_jwks_cache_seconds",
        "oidc_max_response_bytes",
        "oidc_start_rate_limit",
        "oidc_start_rate_window_seconds",
        "oidc_callback_rate_limit",
        "oidc_callback_rate_window_seconds",
        "oidc_callback_correlation_rate_limit",
        "oidc_callback_correlation_rate_window_seconds",
        "oidc_token_exchange_max_concurrent",
        "oidc_token_failure_backoff_seconds",
        "api_saved_investigations_max_per_project",
    )
    @classmethod
    def _validate_positive_runtime_setting(cls, value: int, info) -> int:
        if value <= 0:
            raise ValueError(f"{info.field_name} must be greater than zero")
        return value

    @field_validator("api_saved_investigations_max_per_project")
    @classmethod
    def _validate_saved_investigation_limit(cls, value: int) -> int:
        if value > 5000:
            raise ValueError("api_saved_investigations_max_per_project must be at most 5000")
        return value

    @field_validator(
        "api_database_pool_size",
        "api_database_pool_timeout_seconds",
        "api_database_pool_recycle_seconds",
        "api_database_connect_timeout_seconds",
        "api_database_statement_timeout_ms",
        "api_database_lock_timeout_ms",
        "api_run_diff_max_items",
        "api_comparison_max_active_per_project",
        "api_comparison_rate_limit",
        "api_comparison_rate_window_seconds",
        "api_inventory_export_max_concurrent",
        "api_inventory_export_lease_seconds",
        "api_inventory_export_rate_limit",
        "api_inventory_export_rate_window_seconds",
        "migration_database_connect_timeout_seconds",
        "migration_database_lock_timeout_ms",
    )
    @classmethod
    def _validate_positive_database_setting(cls, value: int, info) -> int:
        if value <= 0:
            raise ValueError(f"{info.field_name} must be greater than zero")
        return value

    @field_validator("api_database_pool_size")
    @classmethod
    def _validate_database_pool_size(cls, value: int) -> int:
        if value > 200:
            raise ValueError("api_database_pool_size must be 200 or less")
        return value

    @field_validator("api_database_max_overflow")
    @classmethod
    def _validate_database_max_overflow(cls, value: int) -> int:
        if value < 0:
            raise ValueError("api_database_max_overflow must be zero or greater")
        if value > 500:
            raise ValueError("api_database_max_overflow must be 500 or less")
        return value

    @field_validator(
        "api_database_pool_timeout_seconds",
        "api_database_connect_timeout_seconds",
        "migration_database_connect_timeout_seconds",
    )
    @classmethod
    def _validate_database_wait_timeout(cls, value: int, info) -> int:
        if value > 300:
            raise ValueError(f"{info.field_name} must be 300 seconds or less")
        return value

    @field_validator("api_database_pool_recycle_seconds")
    @classmethod
    def _validate_database_pool_recycle(cls, value: int) -> int:
        if value > 86_400:
            raise ValueError("api_database_pool_recycle_seconds must be 86400 seconds or less")
        return value

    @field_validator(
        "api_database_statement_timeout_ms",
        "api_database_lock_timeout_ms",
        "migration_database_lock_timeout_ms",
    )
    @classmethod
    def _validate_database_query_timeout(cls, value: int, info) -> int:
        if value > 3_600_000:
            raise ValueError(f"{info.field_name} must be 3600000 milliseconds or less")
        return value

    @field_validator("api_run_diff_max_items")
    @classmethod
    def _validate_api_run_diff_max_items(cls, value: int) -> int:
        if value > 5_000_000:
            raise ValueError("api_run_diff_max_items must be 5000000 or less")
        return value

    @field_validator("api_comparison_max_active_per_project")
    @classmethod
    def _validate_comparison_concurrency(cls, value: int) -> int:
        if value > 100:
            raise ValueError("api_comparison_max_active_per_project must be 100 or less")
        return value

    @field_validator("api_comparison_rate_limit", "api_comparison_rate_window_seconds")
    @classmethod
    def _validate_comparison_rate_settings(cls, value: int, info) -> int:
        if value > 86_400:
            raise ValueError(f"{info.field_name} must be 86400 or less")
        return value

    @field_validator("api_inventory_export_max_concurrent")
    @classmethod
    def _validate_inventory_export_concurrency(cls, value: int) -> int:
        if value > 100:
            raise ValueError("api_inventory_export_max_concurrent must be 100 or less")
        return value

    @field_validator("api_inventory_export_lease_seconds")
    @classmethod
    def _validate_inventory_export_lease_seconds(cls, value: int) -> int:
        if value < 30:
            raise ValueError("api_inventory_export_lease_seconds must be at least 30")
        if value > 86_400:
            raise ValueError("api_inventory_export_lease_seconds must be 86400 or less")
        return value

    @field_validator("api_inventory_export_rate_limit", "api_inventory_export_rate_window_seconds")
    @classmethod
    def _validate_inventory_export_rate_settings(cls, value: int, info) -> int:
        if value > 86_400:
            raise ValueError(f"{info.field_name} must be 86400 or less")
        return value

    @field_validator("api_token_last_used_update_interval_seconds")
    @classmethod
    def _validate_non_negative_runtime_setting(cls, value: int, info) -> int:
        if value < 0:
            raise ValueError(f"{info.field_name} must be zero or greater")
        return value

    @field_validator("artifact_storage_min_free_bytes")
    @classmethod
    def _validate_artifact_storage_min_free_bytes(cls, value: int) -> int:
        if value < 0:
            raise ValueError("artifact_storage_min_free_bytes must be zero or greater")
        return value

    @field_validator("artifact_storage_min_free_percent")
    @classmethod
    def _validate_artifact_storage_min_free_percent(cls, value: float) -> float:
        if not isfinite(value) or value < 0 or value > 100:
            raise ValueError("artifact_storage_min_free_percent must be between 0 and 100")
        return value

    @field_validator("upload_chunk_bytes")
    @classmethod
    def _validate_upload_chunk_upper_bound(cls, value: int) -> int:
        if value > MAX_UPLOAD_CHUNK_BYTES:
            raise ValueError(f"upload_chunk_bytes must be {MAX_UPLOAD_CHUNK_BYTES} bytes or less")
        return value

    @field_validator("redis_connect_timeout_seconds", "redis_socket_timeout_seconds")
    @classmethod
    def _validate_redis_timeout(cls, value: float, info) -> float:
        if not isfinite(value):
            raise ValueError(f"{info.field_name} must be finite")
        if value <= 0:
            raise ValueError(f"{info.field_name} must be greater than zero")
        if value > 60:
            raise ValueError(f"{info.field_name} must be 60 seconds or less")
        return value

    @field_validator("oidc_http_timeout_seconds")
    @classmethod
    def _validate_oidc_http_timeout(cls, value: float) -> float:
        if not isfinite(value) or value <= 0 or value > 60:
            raise ValueError("oidc_http_timeout_seconds must be greater than zero and at most 60")
        return value

    @field_validator("oidc_state_ttl_seconds")
    @classmethod
    def _validate_oidc_state_ttl(cls, value: int) -> int:
        if value < 60 or value > 3600:
            raise ValueError("oidc_state_ttl_seconds must be between 60 and 3600")
        return value

    @field_validator("oidc_jwks_cache_seconds")
    @classmethod
    def _validate_oidc_jwks_cache(cls, value: int) -> int:
        if value < 60 or value > 86_400:
            raise ValueError("oidc_jwks_cache_seconds must be between 60 and 86400")
        return value

    @field_validator("oidc_max_response_bytes")
    @classmethod
    def _validate_oidc_response_limit(cls, value: int) -> int:
        if value < 4096 or value > 16 * 1024 * 1024:
            raise ValueError("oidc_max_response_bytes must be between 4096 and 16777216")
        return value

    @field_validator("oidc_clock_skew_seconds")
    @classmethod
    def _validate_oidc_clock_skew(cls, value: int) -> int:
        if value < 0 or value > 300:
            raise ValueError("oidc_clock_skew_seconds must be between 0 and 300")
        return value

    @field_validator(
        "oidc_start_rate_limit",
        "oidc_start_rate_window_seconds",
        "oidc_callback_rate_limit",
        "oidc_callback_rate_window_seconds",
        "oidc_callback_correlation_rate_limit",
        "oidc_callback_correlation_rate_window_seconds",
    )
    @classmethod
    def _validate_oidc_rate_limit(cls, value: int, info) -> int:
        if value > 86_400:
            raise ValueError(f"{info.field_name} must be 86400 or less")
        return value

    @field_validator("oidc_token_exchange_max_concurrent")
    @classmethod
    def _validate_oidc_exchange_capacity(cls, value: int) -> int:
        if value > 64:
            raise ValueError("oidc_token_exchange_max_concurrent must be 64 or less")
        return value

    @field_validator("oidc_token_failure_backoff_seconds")
    @classmethod
    def _validate_oidc_exchange_backoff(cls, value: int) -> int:
        if value > 300:
            raise ValueError("oidc_token_failure_backoff_seconds must be 300 or less")
        return value

    @model_validator(mode="after")
    def _validate_seed_admin_settings(self):
        has_seed_email = bool(self.seed_admin_email)
        has_seed_password = bool(self.seed_admin_password)
        if has_seed_email != has_seed_password:
            raise ValueError("SEED_ADMIN_EMAIL and SEED_ADMIN_PASSWORD must either both be set or both be unset")
        if self.seed_admin_password and looks_like_placeholder(self.seed_admin_password):
            raise ValueError("SEED_ADMIN_PASSWORD must be replaced before startup")
        if self.seed_admin_password:
            try:
                validate_password_strength(self.seed_admin_password, **password_policy_kwargs(self))
            except ValueError as exc:
                raise ValueError(f"SEED_ADMIN_PASSWORD must satisfy the configured password policy: {exc}") from exc
        return self

    @model_validator(mode="after")
    def _validate_upload_settings(self):
        if self.upload_chunk_bytes > self.upload_max_bytes:
            raise ValueError("upload_chunk_bytes must be less than or equal to upload_max_bytes")
        return self

    @model_validator(mode="after")
    def _validate_non_testing_secret_placeholders(self):
        if self.app_env.lower() in {"testing", "test"}:
            return self
        if looks_like_placeholder(self.jwt_secret):
            raise ValueError("jwt_secret must be replaced before startup")
        if looks_like_placeholder(self.token_pepper):
            raise ValueError("token_pepper must be replaced before startup")
        if self.app_env.lower() in {"production", "prod", "staging", "stage"}:
            if self.jwt_secret == DEFAULT_JWT_SECRET:
                raise ValueError("jwt_secret must be replaced in production")
            if self.token_pepper == DEFAULT_TOKEN_PEPPER:
                raise ValueError("token_pepper must be replaced in production")
        return self

    @model_validator(mode="after")
    def _validate_production_settings(self):
        if self.default_api_token_expiry_days == 0 and not self.allow_never_expiring_api_tokens:
            raise ValueError(
                "default_api_token_expiry_days must be at least 1 when allow_never_expiring_api_tokens is false"
            )
        if self.auth_cookie_samesite == "none" and not self.auth_cookie_secure:
            raise ValueError("auth_cookie_secure must be true when auth_cookie_samesite is none")
        if self.app_env.lower() in {"production", "prod", "staging", "stage"}:
            if not self.auth_require_csrf:
                raise ValueError("auth_require_csrf must be true in production")
            if self.allow_legacy_unscoped_tokens:
                raise ValueError("allow_legacy_unscoped_tokens must be false in production")
            if not self.auth_cookie_secure:
                raise ValueError("auth_cookie_secure must be true in production")
            if self.allow_never_expiring_api_tokens:
                raise ValueError("allow_never_expiring_api_tokens must be false in production")
            if not str(self.trusted_proxy_cidrs or "").strip():
                raise ValueError("trusted_proxy_cidrs must be set in production")
            trusted_hosts = [host.strip().lower() for host in self.trusted_hosts.split(",") if host.strip()]
            if not trusted_hosts or "*" in trusted_hosts or "testserver" in trusted_hosts:
                raise ValueError("trusted_hosts must name the deployed hostnames in production")
            cors_origins = [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]
            if "*" in cors_origins:
                raise ValueError("cors_origins must not contain a wildcard in production")
        return self

    @model_validator(mode="after")
    def _validate_oidc_settings(self):
        if not self.oidc_enabled:
            return self

        required = {
            "oidc_issuer": self.oidc_issuer,
            "oidc_authorization_endpoint": self.oidc_authorization_endpoint,
            "oidc_token_endpoint": self.oidc_token_endpoint,
            "oidc_jwks_uri": self.oidc_jwks_uri,
            "oidc_client_id": self.oidc_client_id,
            "oidc_client_secret": self.oidc_client_secret,
            "oidc_redirect_uri": self.oidc_redirect_uri,
        }
        missing = [name for name, value in required.items() if not value]
        if missing:
            raise ValueError(f"OIDC is enabled but required settings are missing: {', '.join(missing)}")
        if len(str(self.oidc_client_secret)) < 16 or looks_like_placeholder(self.oidc_client_secret):
            raise ValueError("oidc_client_secret must be a non-placeholder value of at least 16 characters")

        production_like = self.app_env.lower() in {"production", "prod", "staging", "stage"}
        for name in (
            "oidc_issuer",
            "oidc_authorization_endpoint",
            "oidc_token_endpoint",
            "oidc_jwks_uri",
            "oidc_redirect_uri",
        ):
            raw = str(getattr(self, name) or "")
            if len(raw) > 2048:
                raise ValueError(f"{name} must be 2048 characters or less")
            try:
                parsed = urlsplit(raw)
                # Accessing port performs validation that urlsplit otherwise
                # defers (for example, https://id.example:invalid/token).
                parsed.port
            except ValueError as exc:
                raise ValueError(f"{name} must be a well-formed absolute HTTP(S) URL") from exc
            if any(ord(char) < 33 for char in raw):
                raise ValueError(f"{name} must not contain whitespace or control characters")
            if parsed.scheme not in {"https", "http"} or not parsed.hostname or parsed.username or parsed.password:
                raise ValueError(f"{name} must be an absolute HTTP(S) URL without user information")
            if parsed.fragment:
                raise ValueError(f"{name} must not contain a URL fragment")
            if name == "oidc_issuer" and parsed.query:
                raise ValueError("oidc_issuer must not contain a URL query")
            if production_like and parsed.scheme != "https":
                raise ValueError(f"{name} must use HTTPS in production")

        redirect = urlsplit(str(self.oidc_redirect_uri))
        api_root = str(self.api_root_path or "").strip()
        if api_root:
            if not api_root.startswith("/") or api_root.endswith("/") or "//" in api_root:
                raise ValueError("api_root_path must be empty or a normalized absolute path when OIDC is enabled")
        expected_callback_path = f"{api_root}/auth/oidc/callback"
        if redirect.path != expected_callback_path or redirect.query:
            raise ValueError(
                f"oidc_redirect_uri must use the exact callback path {expected_callback_path} without a query"
            )

        redirect_origin = _url_origin(redirect)
        configured_origins: set[tuple[str, str, int]] = set()
        for raw_origin in (origin.strip() for origin in self.cors_origins.split(",")):
            if not raw_origin:
                continue
            try:
                parsed_origin = urlsplit(raw_origin)
                parsed_origin.port
            except ValueError as exc:
                raise ValueError("cors_origins contains a malformed origin") from exc
            if (
                parsed_origin.path not in {"", "/"}
                or parsed_origin.query
                or parsed_origin.fragment
                or parsed_origin.username
                or parsed_origin.password
            ):
                continue
            if parsed_origin.scheme in {"http", "https"} and parsed_origin.hostname:
                configured_origins.add(_url_origin(parsed_origin))
        if redirect_origin not in configured_origins:
            raise ValueError(
                "oidc_redirect_uri must share an origin with the browser application and that origin "
                "must be present in cors_origins"
            )

        raw_domains = self.oidc_allowed_email_domains
        if any(character.isspace() for character in raw_domains):
            raise ValueError("oidc_allowed_email_domains must not contain whitespace")
        domains = [domain.lower() for domain in raw_domains.split(",")] if raw_domains else []
        if any(not domain or OIDC_EMAIL_DOMAIN_RE.fullmatch(domain) is None for domain in domains):
            raise ValueError("oidc_allowed_email_domains must contain canonical comma-separated DNS domain names")
        if (self.oidc_auto_provision or self.oidc_allow_email_linking) and not domains:
            raise ValueError(
                "oidc_allowed_email_domains is required when OIDC auto-provisioning or email linking is enabled"
            )
        if (self.oidc_auto_provision or self.oidc_allow_email_linking) and not self.oidc_require_email_verified:
            raise ValueError(
                "oidc_require_email_verified must remain true when OIDC auto-provisioning or email linking is enabled"
            )
        if self.auth_oidc_state_cookie_name in {
            self.auth_cookie_name,
            self.auth_csrf_cookie_name,
            self.auth_refresh_cookie_name,
        }:
            raise ValueError("auth_oidc_state_cookie_name must not collide with an authentication cookie")
        self.oidc_allowed_email_domains = ",".join(dict.fromkeys(domains))
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings(_env_file=".env")


def _url_origin(parsed: SplitResult) -> tuple[str, str, int]:
    scheme = parsed.scheme.lower()
    default_port = 443 if scheme == "https" else 80
    return scheme, str(parsed.hostname or "").lower(), parsed.port or default_port
