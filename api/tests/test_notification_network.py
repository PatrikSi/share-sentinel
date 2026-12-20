"""Real loopback TLS requests with synthetic CA/receiver; no internet or email."""

import hashlib
import hmac
import ipaddress
import json
import ssl
import threading
import time
import uuid
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from app.config import Settings
from app.services import notification_transport as transport
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID


@pytest.fixture
def receiver(tmp_path):
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Synthetic local notification receiver")])
    now = datetime.now(tz=UTC)
    certificate = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject)
        .public_key(key.public_key()).serial_number(x509.random_serial_number())
        .not_valid_before(now-timedelta(minutes=1)).not_valid_after(now+timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), critical=False)
        .sign(key, hashes.SHA256()))
    cert_path, key_path = tmp_path/"cert.pem", tmp_path/"key.pem"
    cert_path.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    key_path.chmod(0o600)
    captured = []
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass
        def do_POST(self):
            length = int(self.headers.get("Content-Length", 0))
            assert length <= 16384
            captured.append((self.path, dict(self.headers), self.rfile.read(length)))
            if self.path == "/drip":
                try:
                    for part in [b"HTTP/1.1 200 OK\r\n", b"X-Drip: ", b"slow", b"\r\n\r\n"]:
                        self.connection.sendall(part)
                        time.sleep(.6)
                except OSError:
                    pass
                return
            status = 302 if self.path == "/redirect" else (503 if self.path == "/retry" and len(captured) == 1 else 204)
            self.send_response(status)
            if status == 302:
                self.send_header("Location", "https://unapproved.example.test/never-contact")
            self.send_header("Content-Length", "0")
            self.end_headers()
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert_path, key_path)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    authority = f"127.0.0.1:{server.server_port}"
    settings = Settings(_env_file=None, notification_webhook_allowed_hosts=authority,
        notification_webhook_private_hosts="127.0.0.1", notification_delivery_timeout_seconds=1)
    try:
        yield settings, f"https://{authority}", captured, cert_path
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


def envelope():
    return {"schema_version":1, "delivery_id":str(uuid.uuid4()), "event_id":str(uuid.uuid4()),
        "project_id":str(uuid.uuid4()), "kind":"finding_observed", "data":{"finding_id":str(uuid.uuid4())}}


def trust_receiver(monkeypatch, cert_path):
    context = ssl.create_default_context(cafile=str(cert_path))
    assert context.check_hostname and context.verify_mode == ssl.CERT_REQUIRED
    monkeypatch.setattr(transport.ssl, "create_default_context", lambda: context)


def test_real_https_requires_trusted_certificate_and_explicit_internal_policy(receiver):
    settings, base, captured, _ = receiver
    with pytest.raises(transport.DeliveryError) as error:
        transport.send_webhook(base+"/ok", "synthetic-signing-secret", envelope(), settings)
    assert error.value.code == "WEBHOOK_TLS_INVALID" and captured == []
    settings.notification_webhook_private_hosts = ""
    with pytest.raises(transport.DeliveryError) as error:
        transport.send_webhook(base+"/ok", "synthetic-signing-secret", envelope(), settings)
    assert error.value.code == "WEBHOOK_ADDRESS_NOT_ALLOWED" and captured == []


def test_real_retry_preserves_payload_and_idempotency_and_signs_exact_bytes(receiver, monkeypatch):
    settings, base, captured, certificate = receiver
    trust_receiver(monkeypatch, certificate)
    body = envelope()
    with pytest.raises(transport.DeliveryError) as error:
        transport.send_webhook(base+"/retry", "synthetic-signing-secret", body, settings)
    assert error.value.retryable
    transport.send_webhook(base+"/retry", "synthetic-signing-secret", body, settings)
    assert len(captured) == 2 and captured[0][2] == captured[1][2]
    for _, headers, raw in captured:
        assert headers["Idempotency-Key"] == body["delivery_id"] and json.loads(raw) == body
        signed = headers["X-Share-Sentinel-Timestamp"].encode()+b"."+raw
        expected = "v1="+hmac.new(b"synthetic-signing-secret", signed, hashlib.sha256).hexdigest()
        assert hmac.compare_digest(expected, headers["X-Share-Sentinel-Signature"])


def test_real_redirect_is_not_followed(receiver, monkeypatch):
    settings, base, captured, certificate = receiver
    trust_receiver(monkeypatch, certificate)
    with pytest.raises(transport.DeliveryError) as error:
        transport.send_webhook(base+"/redirect", "synthetic-signing-secret", envelope(), settings)
    assert error.value.code == "WEBHOOK_REDIRECT_REFUSED"
    assert len(captured) == 1


def test_real_slow_headers_are_interrupted_by_total_deadline(receiver, monkeypatch):
    settings, base, _, certificate = receiver
    trust_receiver(monkeypatch, certificate)
    start = time.monotonic()
    with pytest.raises(transport.DeliveryError) as error:
        transport.send_webhook(base+"/drip", "synthetic-signing-secret", envelope(), settings)
    assert error.value.code == "WEBHOOK_OUTCOME_UNCONFIRMED" and error.value.retryable
    assert time.monotonic() - start < 3
