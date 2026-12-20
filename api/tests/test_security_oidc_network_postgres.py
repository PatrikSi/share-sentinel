"""Bounded loopback IdP protocol tests with real Redis and native PostgreSQL.

This is a test-owned HTTP issuer and test-owned standard RSA signing keys;
there are no vendor calls, browser/WAM claims or production credentials.
"""

import base64
import hashlib
import json
import socketserver
import threading
import time
import uuid
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import ProxyHandler, Request, build_opener

import jwt
import pytest
from app.config import Settings
from app.models import AuditEvent, ExternalIdentity, RefreshToken, User
from app.routers import auth
from app.services import oidc
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm
from sqlalchemy import select

pytest_plugins = ["security_contract_support"]


@pytest.fixture
def local_idp(security_data, security_redis, monkeypatch):
    data = security_data
    keys = [rsa.generate_private_key(public_exponent=65537, key_size=2048) for _ in range(2)]
    state = SimpleNamespace(mode="valid", key=0, claims={}, requests=[], byte_count=0, codes={}, lock=threading.Lock())

    class Server(ThreadingHTTPServer):
        daemon_threads = True

        def server_bind(self):
            # HTTPServer normally resolves its own hostname. This test needs
            # neither DNS nor any listener beyond the explicit loopback socket.
            socketserver.TCPServer.server_bind(self)
            self.server_name, self.server_port = self.server_address

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def send(self, body, *, status=200, declared=None, location=None):
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            if declared is not None:
                self.send_header("Content-Length", str(declared))
            else:
                self.send_header("Content-Length", str(len(body)))
            if location:
                self.send_header("Location", location)
            self.end_headers()
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass  # The timeout/size corpus intentionally closes its socket.

        def record(self):
            with state.lock:
                state.requests.append((self.command, urlsplit(self.path).path))
                assert len(state.requests) <= 100, "bounded local IdP request budget exceeded"

        def do_GET(self):
            self.record()
            parsed = urlsplit(self.path)
            if parsed.path == "/authorize":
                query = parse_qs(parsed.query)
                code = uuid.uuid4().hex
                state.codes[code] = (query["nonce"][0], query["code_challenge"][0])
                location = query["redirect_uri"][0] + "?" + urlencode({"code": code, "state": query["state"][0]})
                self.send(b"{}", status=303, location=location)
            elif parsed.path == "/keys":
                jwk = json.loads(RSAAlgorithm.to_jwk(keys[state.key].public_key()))
                self.send(json.dumps({"keys": [{**jwk, "kid": f"synthetic-{state.key}", "use": "sig", "alg": "RS256"}]}).encode())
            else:
                self.send(b"{}")

        def do_POST(self):
            self.record()
            length = int(self.headers.get("Content-Length", "0"))
            assert 0 < length <= 16384
            raw = self.rfile.read(length)
            state.byte_count += len(raw)
            assert state.byte_count < 2 * 1024 * 1024
            state.last_form = parse_qs(raw.decode())
            state.last_headers = dict(self.headers)
            if state.mode == "redirect":
                self.send(b"{}", status=302, location=state.url + "/sink")
                return
            if state.mode == "timeout":
                time.sleep(0.3)
                self.send(b"{}")
                return
            if state.mode == "unavailable":
                self.send(b"{}", status=503)
                return
            corpus = {
                "malformed": (b"{SYNTHETIC_UNTRUSTED_BODY", None),
                "non-object": (b"[]", None),
                "invalid-utf8": (b"\xff", None),
                "declared-oversize": (b"{}", 65536),
                "undeclared-oversize": (b" " * 4097, None),
                "bad-length": (b"{}", "invalid"),
                "deep-json": (b'{"value":' + b"[" * 1500 + b"0" + b"]" * 1500 + b"}", None),
            }
            if state.mode in corpus:
                body, declared = corpus[state.mode]
                self.send(body, declared=declared)
                return
            code = state.last_form["code"][0]
            nonce, challenge = state.codes.pop(code)
            verifier = state.last_form["code_verifier"][0]
            assert base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=") == challenge
            now = datetime.now(tz=UTC)
            claims = {"iss": state.url, "sub": data.prefix, "aud": "synthetic-client", "nonce": nonce,
                "iat": now, "exp": now + timedelta(minutes=5), "email": f"{data.prefix}-actor@example.com",
                "email_verified": True, **state.claims}
            token = jwt.encode(claims, keys[state.key], algorithm="RS256", headers={"kid": f"synthetic-{state.key}"})
            self.send(json.dumps({"id_token": token, "token_type": "Bearer"}).encode())

    server = Server(("127.0.0.1", 0), Handler)
    state.url = f"http://127.0.0.1:{server.server_port}"
    settings = Settings(_env_file=None, app_env="test", oidc_enabled=True, oidc_issuer=state.url,
        oidc_authorization_endpoint=state.url + "/authorize", oidc_token_endpoint=state.url + "/token",
        oidc_jwks_uri=state.url + "/keys", oidc_client_id="synthetic-client", oidc_client_secret="OnlySyntheticClientSecret123!",
        oidc_redirect_uri="http://testserver/api/auth/oidc/callback", api_root_path="/api", cors_origins="http://testserver",
        oidc_allowed_email_domains="example.com", oidc_max_response_bytes=4096, oidc_http_timeout_seconds=0.1,
        oidc_clock_skew_seconds=0)
    state.settings = settings
    # Keep the production no-redirect handler; remove ambient proxy discovery
    # so every HTTP request goes to the test-owned listener above.
    monkeypatch.setattr(oidc, "_http_opener", build_opener(ProxyHandler({}), oidc._NoRedirect()))
    monkeypatch.setattr(auth, "get_settings", lambda: state.settings)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
    thread.start()
    with data.factory.begin() as db:
        db.add(ExternalIdentity(user_id=data.actor, issuer=state.url, issuer_key=oidc.issuer_key(state.url),
            subject=data.prefix, identity_key=oidc.identity_key(state.url, data.prefix),
            email_at_link=f"{data.prefix}-actor@example.com"))
    try:
        yield state
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=1)
        assert not thread.is_alive()


def _authorize(idp, redis_client):
    url, correlation = oidc.create_authorization_request(redis_client, idp.settings, "/projects?from=synthetic")
    opener = build_opener(ProxyHandler({}), oidc._NoRedirect())
    with pytest.raises(HTTPError) as redirect:
        opener.open(Request(url), timeout=1)
    assert redirect.value.code == 303
    query = parse_qs(urlsplit(redirect.value.headers["Location"]).query)
    state = oidc.consume_authorization_state(redis_client, idp.settings, state=query["state"][0], correlation=correlation)
    return query["code"][0], state


@pytest.mark.parametrize("method", ["client_secret_basic", "client_secret_post"])
def test_real_local_token_and_jwks_interoperability(local_idp, security_redis, method):
    idp = local_idp
    idp.settings = idp.settings.model_copy(update={"oidc_client_auth_method": method})
    code, state = _authorize(idp, security_redis)
    identity = oidc.exchange_code(idp.settings, code=code, verifier=state.verifier, nonce=state.nonce)
    assert identity.subject and identity.email and identity.email_error_code is None
    if method == "client_secret_basic":
        assert idp.last_headers["Authorization"] == "Basic " + base64.b64encode(b"synthetic-client:OnlySyntheticClientSecret123%21").decode()
        assert "client_secret" not in idp.last_form
    else:
        assert "Authorization" not in idp.last_headers
        assert idp.last_form["client_secret"] == ["OnlySyntheticClientSecret123!"]
    assert [path for _method, path in idp.requests] == ["/authorize", "/token", "/keys"]


def test_real_callback_binds_existing_identity_and_mints_a_revocable_session(security_data, security_redis, local_idp):
    data = security_data
    with data.client() as api:
        start = api.get("/auth/oidc/start?next=/projects?from=synthetic", follow_redirects=False)
        assert start.status_code == 303 and "HttpOnly" in start.headers["set-cookie"]
        opener = build_opener(ProxyHandler({}), oidc._NoRedirect())
        with pytest.raises(HTTPError) as redirect:
            opener.open(start.headers["location"], timeout=1)
        query = urlsplit(redirect.value.headers["Location"]).query
        callback = api.get("/auth/oidc/callback?" + query, follow_redirects=False)
        assert callback.status_code == 303 and callback.headers["location"] == "/projects?from=synthetic"
        assert callback.headers["cache-control"] == "no-store"
        assert api.get("/auth/me").status_code == 200
        assert api.patch("/auth/me/theme", json={"ui_theme": "dark"}).status_code == 403
        csrf = api.cookies.get("share_sentinel_csrf")
        assert api.patch("/auth/me/theme", json={"ui_theme": "dark"}, headers={"x-csrf-token": csrf}).status_code == 200
        replay = api.get("/auth/oidc/callback?" + query, follow_redirects=False)
        assert "oidc_error=expired_state" in replay.headers["location"]
    with data.factory() as db:
        assert db.scalars(select(AuditEvent).where(AuditEvent.action == "OIDC_LOGIN_SUCCESS")).one()
        assert len(db.scalars(select(RefreshToken).where(RefreshToken.user_id == data.actor)).all()) == 2
        assert db.get(User, data.actor).is_sysadmin is False


@pytest.mark.parametrize(("mode", "expected"), [
    ("redirect", "provider_rejected"), ("timeout", "provider_unavailable"), ("unavailable", "provider_unavailable"),
    ("malformed", "provider_error"), ("non-object", "provider_error"), ("invalid-utf8", "provider_error"),
    ("declared-oversize", "provider_response_too_large"), ("undeclared-oversize", "provider_response_too_large"),
    # Native 3.15's decoder accepts this nesting within the byte cap. It is
    # still a controlled non-token response, never an identity admission.
    ("bad-length", "provider_error"), ("deep-json", "missing_id_token"),
])
def test_loopback_provider_response_corpus_is_bounded_and_classified(local_idp, security_redis, mode, expected):
    idp = local_idp
    idp.mode = mode
    code, state = _authorize(idp, security_redis)
    with pytest.raises(oidc.OIDCError) as error:
        oidc.exchange_code(idp.settings, code=code, verifier=state.verifier, nonce=state.nonce)
    assert error.value.code == expected
    assert "SYNTHETIC_UNTRUSTED_BODY" not in str(error.value)
    assert not any(path in {"/sink", "/keys"} for _method, path in idp.requests)


@pytest.mark.parametrize(("claims", "expected"), [
    ({"iss": "http://127.0.0.1:1/not-contacted"}, "invalid_id_token"),
    ({"aud": "another-application"}, "invalid_id_token"),
    ({"exp": 1}, "invalid_id_token"), ({"nonce": "another-browser"}, "invalid_nonce"),
    ({"aud": ["synthetic-client", "another-application"], "azp": "another-application"}, "invalid_authorized_party"),
])
def test_real_signed_identity_claims_are_checked_before_admission(local_idp, security_redis, claims, expected):
    idp = local_idp
    idp.claims = claims
    code, state = _authorize(idp, security_redis)
    with pytest.raises(oidc.OIDCError) as error:
        oidc.exchange_code(idp.settings, code=code, verifier=state.verifier, nonce=state.nonce)
    assert error.value.code == expected


def test_real_jwks_rotation_obeys_forced_refresh_floor(local_idp, security_redis):
    idp = local_idp
    code, state = _authorize(idp, security_redis)
    assert oidc.exchange_code(idp.settings, code=code, verifier=state.verifier, nonce=state.nonce).subject
    idp.key = 1
    code, state = _authorize(idp, security_redis)
    with pytest.raises(oidc.OIDCError) as error:
        oidc.exchange_code(idp.settings, code=code, verifier=state.verifier, nonce=state.nonce)
    assert error.value.code == "signing_key_unavailable"
    assert sum(path == "/keys" for _method, path in idp.requests) == 1
    # Keep the production five-second refresh floor. This is a bounded real
    # clock transition, not a monkeypatched cache or shortened policy.
    time.sleep(oidc._JWKS_FORCE_REFRESH_MIN_INTERVAL_SECONDS + 0.05)
    code, state = _authorize(idp, security_redis)
    assert oidc.exchange_code(idp.settings, code=code, verifier=state.verifier, nonce=state.nonce).subject
    assert sum(path == "/keys" for _method, path in idp.requests) == 2


@pytest.mark.parametrize("failure", ["browser", "state", "provider"])
def test_real_callback_denies_mismatched_browser_state_and_provider_errors_before_exchange(security_data, local_idp, failure):
    data, idp = security_data, local_idp
    with data.client() as api:
        start = api.get("/auth/oidc/start?next=//foreign.invalid", follow_redirects=False)
        query = parse_qs(urlsplit(start.headers["location"]).query)
        callback = {"state": query["state"][0], "code": "not-exchanged"}
        if failure == "browser":
            api.cookies.clear()
        elif failure == "state":
            callback["state"] = "not-a-stored-state"
        else:
            callback["error"] = "access_denied"
        response = api.get("/auth/oidc/callback?" + urlencode(callback), follow_redirects=False)
        expected = {"browser": "browser_mismatch", "state": "expired_state", "provider": "provider_denied"}[failure]
        assert response.status_code == 303 and f"oidc_error={expected}" in response.headers["location"]
        assert "next=%2Fprojects" in response.headers["location"]
        assert response.headers["cache-control"] == "no-store"
    assert idp.requests == []
    with data.factory() as db:
        assert not db.scalars(select(AuditEvent).where(AuditEvent.action == "OIDC_LOGIN_SUCCESS",
            AuditEvent.actor_user_id == data.actor)).all()
        assert len(db.scalars(select(RefreshToken).where(RefreshToken.user_id == data.actor)).all()) == 1
