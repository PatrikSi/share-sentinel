from http.cookies import SimpleCookie

import pytest
from app import security as security_module
from app.security import (
    clear_auth_cookies,
    generate_csrf_token,
    hash_external_token,
    hash_password,
    password_needs_rehash,
    set_auth_cookies,
    set_refresh_cookie,
    validate_password_strength,
    verify_password,
)
from fastapi import Response


def _set_cookie_headers(response: Response) -> dict[str, str]:
    headers = [value.decode("latin-1") for key, value in response.raw_headers if key.lower() == b"set-cookie"]
    return {header.split("=", 1)[0]: header for header in headers}


def _cookie_attribute(header: str, attribute: str) -> str:
    parsed = SimpleCookie()
    parsed.load(header)
    morsel = next(iter(parsed.values()))
    return morsel[attribute]


def test_password_hash_roundtrip() -> None:
    password = "this-is-a-long-test-password"
    hashed = hash_password(password)
    assert hashed != password
    assert verify_password(password, hashed)


def test_external_token_hash_is_deterministic() -> None:
    token = "sample-token"
    assert hash_external_token(token) == hash_external_token(token)


def test_verify_password_handles_invalid_hash() -> None:
    assert verify_password("pass", "not-a-passlib-hash") is False


# Generated with the previously shipped passlib1.7.4/Argon2id settings, not the
# replacement implementation. Keep these fixtures to guard saved user hashes.
@pytest.mark.parametrize(("password", "encoded"), [
    ("LegacySyntheticPassword123!", "$argon2id$v=19$m=65536,t=3,p=4$ZEyJUYpxzpmztlaqFcLYOw$6NjMhUK9NQUVEyYHvTpDoNWVzV+eIKZrF7hmRC3g44I"),
    ("Příliš žluťoučký kůň Δ密码🔒", "$argon2id$v=19$m=65536,t=3,p=4$yzlnjLH2njOm9P7fGwOA0A$XGPwN4zHF0vvkTwXJ5NLQLBTHfuv5ebD0GWlPeI1ZC4"),
    ("x" * 2048, "$argon2id$v=19$m=65536,t=3,p=4$ZyxlrFXKmZOytlbqnfPeWw$NIaN4qAtIHeFXwvE86aQ//HnmgEEEkoYKukVrxjaY2k"),
])
def test_pre_upgrade_argon2id_hashes_remain_valid(password: str, encoded: str) -> None:
    assert verify_password(password, encoded)
    assert not verify_password(password + "wrong", encoded)
    assert not password_needs_rehash(encoded)


@pytest.mark.parametrize("encoded", [
    "", "not-a-hash", "$argon2id$", "$argon2id$v=19$m=x,t=3,p=4$bad$bad",
    "$argon2id$v=19$m=65536,t=3,p=4$***$***", "$bcrypt$unsupported",
    "$argon2id$v=19$m=65536,t=3,p=4$c2FsdC1mb3ItdGVzdA",
])
def test_malformed_and_unsupported_password_hashes_fail_closed(encoded: str) -> None:
    assert not verify_password("SyntheticPassword123!", encoded)
    assert not password_needs_rehash(encoded)


def test_password_hash_policy_is_explicit_and_requests_upgrade_for_old_costs() -> None:
    encoded = hash_password("SyntheticPassword123!")
    assert encoded.startswith("$argon2id$v=19$m=65536,t=3,p=4$")
    assert not password_needs_rehash(encoded)
    old = security_module.pwd_context.handler("argon2").using(memory_cost=32768, rounds=2).hash("old")
    assert verify_password("old", old)
    assert password_needs_rehash(old)


@pytest.mark.parametrize(("memory_cost", "rounds", "upgrade"), [
    (65536, 2, True), (32768, 3, True), (131072, 3, False), (65536, 4, False),
])
def test_login_hash_maintenance_raises_old_costs_without_lowering_stronger_hashes(memory_cost, rounds, upgrade):
    encoded = security_module.pwd_context.handler("argon2").using(
        memory_cost=memory_cost, rounds=rounds, min_rounds=1,
    ).hash("SyntheticPassword123!")
    assert verify_password("SyntheticPassword123!", encoded)
    assert password_needs_rehash(encoded) is upgrade


def test_password_strength_policy() -> None:
    validate_password_strength("VeryStrongPassword123", 12)
    with pytest.raises(ValueError):
        validate_password_strength("short1A", 12)


def test_password_strength_policy_supports_special_character_requirement() -> None:
    with pytest.raises(ValueError, match="special character"):
        validate_password_strength("VeryStrongPassword123", 12, require_special=True)

    validate_password_strength("VeryStrongPassword123!", 12, require_special=True)


def test_password_strength_policy_can_disable_character_classes() -> None:
    validate_password_strength("alllowercasepassword", 12, require_uppercase=False, require_number=False)


def test_auth_cookie_helpers() -> None:
    response = Response()
    csrf_token = generate_csrf_token()
    assert csrf_token

    set_auth_cookies(response, "access-token", csrf_token)
    set_refresh_cookie(response, "refresh-token")
    clear_auth_cookies(response)
    raw_headers = [value.decode("latin-1") for key, value in response.raw_headers if key.lower() == b"set-cookie"]
    assert any("share_sentinel_session=" in header for header in raw_headers)
    assert any("share_sentinel_csrf=" in header for header in raw_headers)
    assert any("share_sentinel_refresh=" in header for header in raw_headers)
    assert any("Max-Age=0" in header for header in raw_headers)


def test_auth_cookie_lifetimes_keep_csrf_available_for_refresh(monkeypatch) -> None:
    settings = type(
        "CookieSettings",
        (),
        {
            "access_token_minutes": 17,
            "refresh_token_days": 23,
            "auth_cookie_name": "session",
            "auth_csrf_cookie_name": "csrf",
            "auth_refresh_cookie_name": "refresh",
            "auth_cookie_domain": None,
            "auth_cookie_path": "/",
            "auth_cookie_secure": True,
            "auth_cookie_samesite": "lax",
        },
    )()
    monkeypatch.setattr(security_module, "get_settings", lambda: settings)
    response = Response()

    set_auth_cookies(response, "access-token", "csrf-token")
    set_refresh_cookie(response, "refresh-token")

    cookie_headers = _set_cookie_headers(response)
    assert _cookie_attribute(cookie_headers["session"], "max-age") == "1020"
    assert _cookie_attribute(cookie_headers["csrf"], "max-age") == "1987200"
    assert _cookie_attribute(cookie_headers["refresh"], "max-age") == "1987200"
    assert "HttpOnly" in cookie_headers["session"]
    assert "HttpOnly" not in cookie_headers["csrf"]
    assert "HttpOnly" in cookie_headers["refresh"]
