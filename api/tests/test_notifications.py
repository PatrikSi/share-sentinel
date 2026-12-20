import json
import stat
import sys
import uuid
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from app import notification_admin
from app.config import Settings
from app.services import notification_transport as transport
from cryptography.fernet import Fernet
from pydantic import SecretStr


@pytest.fixture
def settings():
    return Settings(
        _env_file=None,
        notification_encryption_keys=SecretStr(Fernet.generate_key().decode()),
        notification_webhook_allowed_hosts="alerts.example.test,internal.example.test:8443",
        notification_webhook_private_hosts="internal.example.test",
        notification_email_allowed_domains="example.com",
    )


def test_ciphertext_does_not_store_or_echo_target_and_supports_key_rotation(settings):
    target = "https://alerts.example.test/private-path?secret=synthetic-secret"
    ciphertext = transport.encrypt(target, settings)
    assert target not in ciphertext and "synthetic-secret" not in repr(settings)
    original = settings.notification_encryption_keys.get_secret_value()
    settings.notification_encryption_keys = SecretStr(Fernet.generate_key().decode() + "," + original)
    assert transport.decrypt(ciphertext, settings) == target
    newly_encrypted = transport.encrypt(target, settings)
    settings.notification_encryption_keys = SecretStr(original)
    with pytest.raises(transport.DeliveryError, match="NOTIFICATION_KEY_UNAVAILABLE"):
        transport.decrypt(newly_encrypted, settings)


@pytest.mark.parametrize("value", ["", "broken-key", ",", ",".join([Fernet.generate_key().decode()] * 4)])
def test_invalid_keyring_fails_with_safe_code(settings, value):
    settings.notification_encryption_keys = SecretStr(value)
    with pytest.raises(transport.DeliveryError) as error:
        transport.encrypt("synthetic-sensitive-value", settings)
    assert error.value.code == "NOTIFICATIONS_NOT_CONFIGURED"
    assert "synthetic-sensitive-value" not in str(error.value)


@pytest.mark.parametrize(
    "target",
    [
        "http://alerts.example.test/",
        "https://user:pass@alerts.example.test/",
        "https://alerts.example.test/#fragment",
        "https://alerts.example.test.evil.test/",
        "https://alerts.example.test:444/",
        "https://alerts.example.test/\r\nInjected: yes",
        "https://127.0.0.1/",
        "https://alerts.example.test\\@evil.test/",
    ],
)
def test_webhook_rejects_unapproved_or_ambiguous_urls(settings, target):
    with pytest.raises(transport.DeliveryError):
        transport.validate_webhook(target, settings)


def test_target_hints_never_include_credentials_paths_or_recipient(settings):
    assert (
        transport.target_hint("webhook", "https://alerts.example.test/hidden?secret=hidden", settings)
        == "alerts.example.test"
    )
    assert transport.target_hint("email", "synthetic-person@example.com", settings) == "…@example.com"


def test_unicode_webhook_path_and_query_are_encoded_before_http_transport(settings):
    assert transport.validate_webhook("https://alerts.example.test/é?q=日本&escaped=%2F", settings) == (
        "alerts.example.test", 443, "/%C3%A9?q=%E6%97%A5%E6%9C%AC&escaped=%2F")
    for bad in ["https://alerts.example.test/\ud800", "https://alerts.example.test:0/path"]:
        with pytest.raises(transport.DeliveryError) as error:
            transport.validate_webhook(bad, settings)
        assert error.value.code == "INVALID_WEBHOOK_TARGET"


@pytest.mark.parametrize(
    "address", ["127.0.0.1", "10.0.0.2", "169.254.169.254", "100.100.100.200", "::1", "::ffff:127.0.0.1", "0.0.0.0"]
)
def test_dns_rebinding_private_and_metadata_addresses_fail_closed(settings, monkeypatch, address):
    monkeypatch.setattr(transport.socket, "getaddrinfo", lambda *a: [(0, 0, 0, "", (address, 443))])
    with pytest.raises(transport.DeliveryError) as error:
        transport.resolve_webhook("alerts.example.test", 443, settings)
    assert error.value.code == "WEBHOOK_ADDRESS_NOT_ALLOWED"


def test_internal_policy_permits_private_but_never_metadata(settings, monkeypatch):
    monkeypatch.setattr(transport.socket, "getaddrinfo", lambda *a: [(0, 0, 0, "", ("10.0.0.2", 8443))])
    assert transport.resolve_webhook("internal.example.test", 8443, settings) == "10.0.0.2"
    monkeypatch.setattr(transport.socket, "getaddrinfo", lambda *a: [(0, 0, 0, "", ("169.254.169.254", 8443))])
    with pytest.raises(transport.DeliveryError):
        transport.resolve_webhook("internal.example.test", 8443, settings)
    monkeypatch.setattr(transport.socket, "getaddrinfo", lambda *a: [(0, 0, 0, "", ("fd00:ec2::254", 8443))])
    with pytest.raises(transport.DeliveryError):
        transport.resolve_webhook("internal.example.test", 8443, settings)


def test_expired_tls_handshake_never_sends_after_plain_socket_was_detached(settings, monkeypatch):
    clock = [0.0]
    sent = []
    class Socket:
        def settimeout(self, value):
            assert value > 0
        def close(self):
            pass
        def shutdown(self, value):
            pass
        def sendall(self, value):
            sent.append(value)
    class TLS(Socket):
        def do_handshake(self):
            clock[0] += .7
    tls = TLS()
    class Context:
        def wrap_socket(self, sock, **kwargs):
            assert kwargs["do_handshake_on_connect"] is False
            return tls
    def connect(*args, **kwargs):
        clock[0] += .6
        return Socket()
    monkeypatch.setattr(transport, "monotonic", lambda: clock[0])
    monkeypatch.setattr(transport.socket, "create_connection", connect)
    monkeypatch.setattr(transport.ssl, "create_default_context", lambda: Context())
    connection = transport._PinnedHTTPSConnection("alerts.example.test", 443, "93.184.216.34", 1)
    with pytest.raises(TimeoutError):
        connection.request("POST", "/", body=b"synthetic")
    assert sent == [] and connection.sock is tls
    connection.close()


@pytest.mark.parametrize(
    "status,code,retryable",
    [
        (200, None, False),
        (204, None, False),
        (302, "WEBHOOK_REDIRECT_REFUSED", False),
        (400, "WEBHOOK_REJECTED", False),
        (401, "WEBHOOK_REJECTED", False),
        (429, "WEBHOOK_TEMPORARY_FAILURE", True),
        (503, "WEBHOOK_TEMPORARY_FAILURE", True),
    ],
)
def test_webhook_bounded_transport_classifies_responses_without_reading_bodies(
    settings, monkeypatch, status, code, retryable
):
    requests = []

    class Connection:
        sock = None

        def request(self, *args, **kwargs):
            requests.append((args, kwargs))

        def getresponse(self):
            return SimpleNamespace(status=status, getheader=lambda *args: "120")

        def close(self):
            pass

    connection = Connection()
    monkeypatch.setattr(transport, "_PinnedHTTPSConnection", lambda *a, **k: connection)
    monkeypatch.setattr(transport, "resolve_webhook", lambda *a: "93.184.216.34")
    envelope = {
        "delivery_id": str(uuid.uuid4()),
        "event_id": str(uuid.uuid4()),
        "kind": "finding_observed",
        "occurred_at": datetime.now(tz=UTC).isoformat(),
        "data": {"finding_id": str(uuid.uuid4())},
    }
    if code:
        with pytest.raises(transport.DeliveryError) as error:
            transport.send_webhook(
                "https://alerts.example.test/private", "synthetic-signing-secret", envelope, settings
            )
        assert error.value.code == code and error.value.retryable == retryable
    else:
        transport.send_webhook("https://alerts.example.test/private", "synthetic-signing-secret", envelope, settings)
    args, kwargs = requests[0]
    assert args == ("POST", "/private")
    assert kwargs["headers"]["Idempotency-Key"] == envelope["delivery_id"]
    assert kwargs["headers"]["X-Share-Sentinel-Signature"].startswith("v1=")
    assert json.loads(kwargs["body"]) == envelope


@pytest.mark.parametrize("email", ["user@unapproved.test", "user@example.test\r\nBcc: other@example.test", "not-email"])
def test_email_policy_is_rechecked_before_send(settings, email):
    with pytest.raises(transport.DeliveryError):
        transport.validate_email(email, settings)


def test_payload_is_bounded_and_rejects_nonfinite_values():
    with pytest.raises(transport.DeliveryError):
        transport.canonical_payload({"data": "x" * 17000})
    with pytest.raises(ValueError):
        transport.canonical_payload({"data": float("nan")})


def test_operator_key_generation_is_private_and_never_overwrites(tmp_path, monkeypatch, capsys):
    destination = tmp_path / "key"
    monkeypatch.setattr(sys, "argv", ["notification_admin", "keygen", "--output", str(destination)])
    assert notification_admin.main() == 0
    key = destination.read_bytes().strip()
    assert stat.S_IMODE(destination.stat().st_mode) == 0o600
    Fernet(key)
    assert key.decode() not in capsys.readouterr().out
    with pytest.raises(FileExistsError):
        notification_admin.main()
    assert destination.read_bytes().strip() == key
