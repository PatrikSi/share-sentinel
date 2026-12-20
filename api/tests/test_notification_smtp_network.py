"""Real loopback SMTP/TLS receiver; synthetic addresses, no mail forwarding."""

import json
import socket
import socketserver
import ssl
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from email import policy
from email.parser import BytesParser

import pytest
from app.config import Settings
from app.services import notification_transport as transport
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from pydantic import SecretStr


@pytest.fixture(scope="module")
def smtp_certificate(tmp_path_factory):
    root = tmp_path_factory.mktemp("synthetic-smtp-tls")
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Synthetic SMTP receiver")])
    now = datetime.now(tz=UTC)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(x509.SubjectAlternativeName([x509.DNSName("smtp.synthetic.invalid")]), critical=False)
        .sign(key, hashes.SHA256())
    )
    cert, private = root / "certificate.pem", root / "key.pem"
    cert.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    private.write_bytes(
        key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    )
    private.chmod(0o600)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, private)
    return cert, context


@contextmanager
def smtp_receiver(certificate, *, mode="starttls", outcome="accept"):
    _, tls = certificate
    messages, commands = [], []

    class Handler(socketserver.BaseRequestHandler):
        def handle(self):
            connection, stream = self.request, None
            connection.settimeout(2)
            try:
                if mode == "implicit":
                    connection = tls.wrap_socket(connection, server_side=True)
                if outcome == "slow_greeting":
                    time.sleep(2)
                connection.sendall(b"220 synthetic.invalid ESMTP\r\n")
                stream = connection.makefile("rb")
                for _ in range(32):
                    line = stream.readline(8193)
                    if not line or len(line) > 8192:
                        break
                    verb = line.split(b" ", 1)[0].strip().upper()
                    commands.append(verb)  # Never capture AUTH arguments.
                    if verb in {b"EHLO", b"HELO"}:
                        features = b"250-synthetic.invalid\r\n250-AUTH PLAIN\r\n"
                        if (
                            mode == "starttls"
                            and outcome != "no_starttls"
                            and not isinstance(connection, ssl.SSLSocket)
                        ):
                            features += b"250-STARTTLS\r\n"
                        connection.sendall(features + b"250 SIZE 65536\r\n")
                    elif verb == b"STARTTLS":
                        connection.sendall(b"220 begin TLS\r\n")
                        stream.close()
                        stream = None
                        if outcome == "slow_tls":
                            time.sleep(2)
                        connection = tls.wrap_socket(connection, server_side=True)
                        stream = connection.makefile("rb")
                    elif verb == b"AUTH":
                        connection.sendall(
                            b"535 synthetic credential rejection\r\n"
                            if outcome == "auth_rejected"
                            else b"235 accepted\r\n"
                        )
                    elif verb == b"MAIL":
                        connection.sendall(
                            b"550 synthetic sender rejected\r\n"
                            if outcome == "sender_rejected"
                            else b"250 accepted\r\n"
                        )
                    elif verb == b"RCPT":
                        reply = {
                            "recipient_rejected": b"550 rejected\r\n",
                            "recipient_temporary": b"450 later\r\n",
                        }.get(outcome, b"250 accepted\r\n")
                        connection.sendall(reply)
                    elif verb == b"DATA":
                        connection.sendall(b"354 end with dot\r\n")
                        body = bytearray()
                        while len(body) <= 65536:
                            part = stream.readline(8193)
                            if not part:
                                return
                            if part == b".\r\n":
                                break
                            body.extend(part[1:] if part.startswith(b"..") else part)
                        else:
                            return
                        messages.append(bytes(body))
                        if outcome == "lost_ack":
                            return
                        connection.sendall(
                            b"451 retry later\r\n"
                            if outcome == "retry_once" and len(messages) == 1
                            else b"250 accepted\r\n"
                        )
                    elif verb == b"RSET":
                        connection.sendall(b"250 reset\r\n")
                    elif verb == b"QUIT":
                        connection.sendall(b"221 bye\r\n")
                        break
                    else:
                        connection.sendall(b"500 unsupported\r\n")
            except OSError:
                pass  # Expected peer TLS rejection/deadline; no external IO.
            finally:
                if stream is not None:
                    stream.close()
                connection.close()

    class Server(socketserver.ThreadingTCPServer):
        daemon_threads = True

    server = Server(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=lambda: server.serve_forever(poll_interval=0.05), daemon=True)
    thread.start()
    settings = Settings(
        _env_file=None,
        notification_smtp_host="smtp.synthetic.invalid",
        notification_smtp_port=server.server_address[1],
        notification_smtp_from="sender@example.com",
        notification_smtp_tls=mode,
        notification_email_allowed_domains="example.com",
        notification_delivery_timeout_seconds=1,
    )
    try:
        yield settings, messages, commands
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


def prepare(monkeypatch, certificate, *, trust=True):
    # Resolve only the synthetic host to this listener; TCP/SMTP/TLS are real.
    monkeypatch.setattr(
        transport, "_resolve", lambda *a: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 0))]
    )
    if trust:
        context = ssl.create_default_context(cafile=str(certificate[0]))
        assert context.check_hostname and context.verify_mode == ssl.CERT_REQUIRED
        monkeypatch.setattr(transport.ssl, "create_default_context", lambda: context)


def envelope():
    return {
        "schema_version": 1,
        "delivery_id": str(uuid.uuid4()),
        "event_id": str(uuid.uuid4()),
        "project_id": str(uuid.uuid4()),
        "kind": "finding_observed",
        "data": {"synthetic": True},
    }


@pytest.mark.parametrize("mode", ["starttls", "implicit"])
def test_real_smtp_validates_tls_and_submits_minimal_stable_message(smtp_certificate, monkeypatch, mode):
    prepare(monkeypatch, smtp_certificate)
    with smtp_receiver(smtp_certificate, mode=mode) as (settings, messages, commands):
        settings.notification_smtp_username = "synthetic-user"
        settings.notification_smtp_password = SecretStr("SyntheticOnlyNotARealPassword")
        body = envelope()
        transport.send_email("recipient@example.com", body, settings)
        parsed = BytesParser(policy=policy.default).parsebytes(messages[0])
        assert parsed["Message-ID"] == f"<{body['delivery_id']}@share-sentinel.invalid>"
        assert parsed["To"] == "recipient@example.com"
        assert json.loads(parsed.get_content()) == body
        assert b"AUTH" in commands
        if mode == "starttls":
            assert commands.index(b"STARTTLS") < commands.index(b"AUTH")


@pytest.mark.parametrize(
    "outcome,code,retryable",
    [
        ("no_starttls", "SMTP_CAPABILITY_UNAVAILABLE", False),
        ("auth_rejected", "SMTP_AUTH_REJECTED", False),
        ("recipient_rejected", "SMTP_RECIPIENT_REJECTED", False),
        ("recipient_temporary", "SMTP_TEMPORARY_FAILURE", True),
        ("sender_rejected", "SMTP_SENDER_REJECTED", False),
    ],
)
def test_real_smtp_reports_actionable_safe_terminal_or_temporary_rejections(
    smtp_certificate, monkeypatch, outcome, code, retryable
):
    prepare(monkeypatch, smtp_certificate)
    with smtp_receiver(smtp_certificate, outcome=outcome) as (settings, messages, commands):
        if outcome in {"auth_rejected", "no_starttls"}:
            settings.notification_smtp_username = "synthetic-user"
            settings.notification_smtp_password = SecretStr("SyntheticOnlyNotARealPassword")
        with pytest.raises(transport.DeliveryError) as error:
            transport.send_email("recipient@example.com", envelope(), settings)
        assert error.value.code == code and error.value.retryable is retryable
        assert messages == []
        assert "SyntheticOnlyNotARealPassword" not in str(error.value)
        if outcome == "no_starttls":
            assert b"AUTH" not in commands


def test_real_smtp_untrusted_certificate_is_terminal_before_message_submission(smtp_certificate, monkeypatch):
    prepare(monkeypatch, smtp_certificate, trust=False)
    with smtp_receiver(smtp_certificate) as (settings, messages, _):
        with pytest.raises(transport.DeliveryError) as error:
            transport.send_email("recipient@example.com", envelope(), settings)
        assert error.value.code == "SMTP_TLS_INVALID" and not error.value.retryable
        assert messages == []


@pytest.mark.parametrize("outcome", ["slow_greeting", "slow_tls"])
def test_real_smtp_slow_greeting_or_tls_is_interrupted_by_total_deadline(smtp_certificate, monkeypatch, outcome):
    prepare(monkeypatch, smtp_certificate)
    with smtp_receiver(smtp_certificate, outcome=outcome) as (settings, messages, _):
        started = time.monotonic()
        with pytest.raises(transport.DeliveryError) as error:
            transport.send_email("recipient@example.com", envelope(), settings)
        assert error.value.retryable and time.monotonic() - started < 3
        assert messages == []


@pytest.mark.parametrize("outcome", ["retry_once", "lost_ack"])
def test_real_smtp_retry_or_lost_ack_retains_message_id_and_exact_body(smtp_certificate, monkeypatch, outcome):
    prepare(monkeypatch, smtp_certificate)
    with smtp_receiver(smtp_certificate, outcome=outcome) as (settings, messages, _):
        body = envelope()
        with pytest.raises(transport.DeliveryError) as error:
            transport.send_email("recipient@example.com", body, settings)
        assert error.value.retryable
        if outcome == "lost_ack":
            with pytest.raises(transport.DeliveryError):
                transport.send_email("recipient@example.com", body, settings)
        else:
            transport.send_email("recipient@example.com", body, settings)
        assert len(messages) == 2 and messages[0] == messages[1]
