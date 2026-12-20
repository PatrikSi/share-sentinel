"""Bounded outbound transports. No redirects, ambient proxies, or response bodies."""

from __future__ import annotations

import hashlib
import hmac
import http.client
import ipaddress
import json
import smtplib
import socket
import ssl
import threading
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import dataclass
from email.message import EmailMessage
from time import monotonic, time
from urllib.parse import quote, urlsplit

from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from pydantic import EmailStr, TypeAdapter, ValidationError

from app.config import Settings

_resolver = ThreadPoolExecutor(max_workers=4, thread_name_prefix="notification-dns")
_resolver_slots = threading.BoundedSemaphore(4)
_email = TypeAdapter(EmailStr)


@dataclass
class DeliveryError(Exception):
    code: str
    retryable: bool = False
    retry_after: int | None = None


def keyring(settings: Settings) -> MultiFernet:
    try:
        keys = settings.notification_encryption_keys.get_secret_value().split(",")
        if not 1 <= len(keys) <= 3 or any(not item.strip() for item in keys):
            raise ValueError
        return MultiFernet([Fernet(item.strip().encode("ascii")) for item in keys])
    except (ValueError, UnicodeError) as exc:
        raise DeliveryError("NOTIFICATIONS_NOT_CONFIGURED") from exc


def encrypt(value: str, settings: Settings) -> str:
    return keyring(settings).encrypt(value.encode("utf-8")).decode("ascii")


def decrypt(value: str, settings: Settings) -> str:
    try:
        return keyring(settings).decrypt(value.encode("ascii")).decode("utf-8")
    except (InvalidToken, UnicodeError) as exc:
        raise DeliveryError("NOTIFICATION_KEY_UNAVAILABLE", retryable=True) from exc


def _configured_names(raw: str) -> set[str]:
    return {item.strip().lower().rstrip(".") for item in raw.split(",") if item.strip()}


def validate_webhook(value: str, settings: Settings) -> tuple[str, int, str]:
    if not 1 <= len(value) <= 2048 or any(ord(char) < 33 or ord(char) == 127 for char in value):
        raise DeliveryError("INVALID_WEBHOOK_TARGET")
    try:
        parsed = urlsplit(value)
        host = (parsed.hostname or "").encode("idna").decode("ascii").lower().rstrip(".")
        port = 443 if parsed.port is None else parsed.port
    except (ValueError, UnicodeError) as exc:
        raise DeliveryError("INVALID_WEBHOOK_TARGET") from exc
    if (
        parsed.scheme != "https"
        or not host
        or not 1 <= port <= 65535
        or parsed.username
        or parsed.password
        or parsed.fragment
    ):
        raise DeliveryError("INVALID_WEBHOOK_TARGET")
    authority = host if port == 443 else f"{host}:{port}"
    if authority not in _configured_names(settings.notification_webhook_allowed_hosts):
        raise DeliveryError("WEBHOOK_HOST_NOT_ALLOWED")
    try:
        path = quote(parsed.path, safe="/!$&'()*+,;=:@%~-._")
        query = quote(parsed.query, safe="/?&=+!$'()*;,:%@~-._")
    except UnicodeError as exc:
        raise DeliveryError("INVALID_WEBHOOK_TARGET") from exc
    return host, port, path + (f"?{query}" if query else "") or "/"


def validate_email(value: str, settings: Settings) -> str:
    try:
        result = str(_email.validate_python(value))
    except ValidationError as exc:
        raise DeliveryError("INVALID_NOTIFICATION_EMAIL") from exc
    if any(ord(char) < 32 or ord(char) == 127 for char in result) or len(result) > 320:
        raise DeliveryError("INVALID_NOTIFICATION_EMAIL")
    domain = result.rsplit("@", 1)[1].lower()
    if domain not in _configured_names(settings.notification_email_allowed_domains):
        raise DeliveryError("EMAIL_DOMAIN_NOT_ALLOWED")
    return result


def target_hint(kind: str, target: str, settings: Settings) -> str:
    if kind == "email":
        return "…@" + validate_email(target, settings).rsplit("@", 1)[1]
    host, port, _ = validate_webhook(target, settings)
    return host if port == 443 else f"{host}:{port}"


def _resolve(host: str, port: int, settings: Settings) -> list:
    if not _resolver_slots.acquire(blocking=False):
        raise DeliveryError("NOTIFICATION_DNS_BUSY", retryable=True)
    try:
        future = _resolver.submit(socket.getaddrinfo, host, port, socket.AF_UNSPEC, socket.SOCK_STREAM)
    except Exception:
        _resolver_slots.release()
        raise
    future.add_done_callback(lambda _: _resolver_slots.release())
    try:
        return future.result(timeout=min(2.0, settings.notification_delivery_timeout_seconds))
    except (FutureTimeout, OSError) as exc:
        raise DeliveryError("NOTIFICATION_DNS_UNAVAILABLE", retryable=True) from exc


def resolve_webhook(host: str, port: int, settings: Settings) -> str:
    results = _resolve(host, port, settings)
    private_allowed = host in _configured_names(settings.notification_webhook_private_hosts)
    addresses = []
    for result in results[:128]:
        address = ipaddress.ip_address(result[4][0].split("%", 1)[0])
        address = getattr(address, "ipv4_mapped", None) or address
        # Metadata/link-local, unspecified and multicast are never valid destinations.
        if (
            address.is_link_local
            or address.is_unspecified
            or address.is_multicast
            or str(address) in {"100.100.100.200", "fd00:ec2::254"}
            or (not address.is_global and not private_allowed)
        ):
            raise DeliveryError("WEBHOOK_ADDRESS_NOT_ALLOWED")
        addresses.append(str(address))
    if not addresses or len(results) > 128:
        raise DeliveryError("WEBHOOK_DNS_INVALID")
    return addresses[0]


def canonical_payload(envelope: dict) -> bytes:
    payload = json.dumps(envelope, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False).encode(
        "ascii"
    )
    if len(payload) > 16384:
        raise DeliveryError("NOTIFICATION_PAYLOAD_TOO_LARGE")
    return payload


def _interrupt_connection(connection) -> None:
    sock = getattr(connection, "sock", None)
    if sock is not None:
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            sock.close()
        except OSError:
            pass


def _remaining(end: float) -> float:
    remaining = end - monotonic()
    if remaining <= 0:
        raise TimeoutError("delivery deadline")
    return remaining


def _handshake(connection, raw_socket, context, host: str, end: float):
    # TLS wrapping detaches the plain socket. Publish the TLS socket BEFORE
    # handshake IO so a deadline cannot accidentally close the detached object.
    connection.sock = context.wrap_socket(raw_socket, server_hostname=host, do_handshake_on_connect=False)
    connection.sock.settimeout(_remaining(end))
    connection.sock.do_handshake()
    connection.sock.settimeout(_remaining(end))
    return connection.sock


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, host: str, port: int, address: str, timeout: float):
        super().__init__(host, port, context=ssl.create_default_context(), timeout=timeout)
        self._address = address
        self._deadline_end = monotonic() + timeout

    def connect(self):
        self.sock = socket.create_connection((self._address, self.port), timeout=_remaining(self._deadline_end))
        self.sock.settimeout(_remaining(self._deadline_end))
        _handshake(self, self.sock, self._context, self.host, self._deadline_end)


class _DeadlineTLSContext:
    """Keep stdlib SMTP STARTTLS semantics while publishing the handshake socket."""

    def __init__(self, connection, end: float):
        self.connection, self.end = connection, end
        self.context = ssl.create_default_context()

    def wrap_socket(self, sock, *, server_hostname):
        return _handshake(self.connection, sock, self.context, server_hostname, self.end)


def send_webhook(target: str, secret: str, envelope: dict, settings: Settings) -> None:
    host, port, path = validate_webhook(target, settings)
    address = resolve_webhook(host, port, settings)
    payload = canonical_payload(envelope)
    timestamp = str(int(time()))
    signature = hmac.new(secret.encode("utf-8"), timestamp.encode("ascii") + b"." + payload, hashlib.sha256).hexdigest()
    connection = _PinnedHTTPSConnection(host, port, address, settings.notification_delivery_timeout_seconds)
    deadline = threading.Timer(
        settings.notification_delivery_timeout_seconds, _interrupt_connection, args=(connection,)
    )
    deadline.daemon = True
    deadline.start()
    try:
        connection.request(
            "POST",
            path,
            body=payload,
            headers={
                "Content-Type": "application/json",
                "User-Agent": "Share-Sentinel-Notifications/1",
                "Idempotency-Key": envelope["delivery_id"],
                "X-Share-Sentinel-Event": envelope["event_id"],
                "X-Share-Sentinel-Timestamp": timestamp,
                "X-Share-Sentinel-Signature": f"v1={signature}",
            },
        )
        response = connection.getresponse()
        if 200 <= response.status < 300:
            return
        retry_after = response.getheader("Retry-After", "")
        delay = (
            min(3600, int(retry_after))
            if retry_after.isascii() and retry_after.isdecimal() and len(retry_after) <= 5
            else None
        )
        if response.status in {408, 425, 429} or 500 <= response.status <= 599:
            raise DeliveryError("WEBHOOK_TEMPORARY_FAILURE", retryable=True, retry_after=delay)
        raise DeliveryError("WEBHOOK_REDIRECT_REFUSED" if 300 <= response.status < 400 else "WEBHOOK_REJECTED")
    except DeliveryError:
        raise
    except ssl.SSLCertVerificationError as exc:
        raise DeliveryError("WEBHOOK_TLS_INVALID") from exc
    except (OSError, http.client.HTTPException) as exc:
        raise DeliveryError("WEBHOOK_OUTCOME_UNCONFIRMED", retryable=True) from exc
    finally:
        deadline.cancel()
        connection.close()


def send_email(target: str, envelope: dict, settings: Settings) -> None:
    recipient = validate_email(target, settings)
    try:
        sender = str(_email.validate_python(settings.notification_smtp_from))
    except ValidationError as exc:
        raise DeliveryError("SMTP_NOT_CONFIGURED", retryable=True) from exc
    if not settings.notification_smtp_host or settings.notification_smtp_tls not in {"starttls", "implicit"}:
        raise DeliveryError("SMTP_NOT_CONFIGURED", retryable=True)
    message = EmailMessage()
    message["From"], message["To"] = sender, recipient
    message["Subject"] = "Share Sentinel: " + envelope["kind"].replace("_", " ")[:80]
    message["Message-ID"] = f"<{envelope['delivery_id']}@share-sentinel.invalid>"
    message.set_content(canonical_payload(envelope).decode("ascii"))
    implicit = settings.notification_smtp_tls == "implicit"
    connection = None
    deadline = None
    try:
        # Construct before connect so the hard deadline can interrupt a slow greeting.
        addresses = _resolve(settings.notification_smtp_host, settings.notification_smtp_port, settings)
        if not addresses or len(addresses) > 128:
            raise DeliveryError("SMTP_DNS_INVALID", retryable=True)
        address = addresses[0][4][0]
        connection = (
            smtplib.SMTP_SSL(
                timeout=settings.notification_delivery_timeout_seconds, context=ssl.create_default_context()
            )
            if implicit
            else smtplib.SMTP(timeout=settings.notification_delivery_timeout_seconds)
        )
        end = monotonic() + settings.notification_delivery_timeout_seconds

        def smtp_socket(host, port, timeout):
            sock = socket.create_connection((address, port), timeout=_remaining(end))
            sock.settimeout(_remaining(end))
            connection.sock = sock
            if implicit:
                sock = _handshake(connection, sock, connection.context, host, end)
            return sock

        connection._get_socket = smtp_socket
        deadline = threading.Timer(
            settings.notification_delivery_timeout_seconds, _interrupt_connection, args=(connection,)
        )
        deadline.daemon = True
        deadline.start()
        connection.connect(settings.notification_smtp_host, settings.notification_smtp_port)
        if monotonic() >= end:
            raise TimeoutError("delivery deadline")
        if settings.notification_smtp_tls == "starttls":
            connection.starttls(context=_DeadlineTLSContext(connection, end))
        if monotonic() >= end:
            raise TimeoutError("delivery deadline")
        if settings.notification_smtp_username:
            connection.login(
                settings.notification_smtp_username, settings.notification_smtp_password.get_secret_value()
            )
        if monotonic() >= end:
            raise TimeoutError("delivery deadline")
        connection.send_message(message)
    except ssl.SSLCertVerificationError as exc:
        raise DeliveryError("SMTP_TLS_INVALID", retryable=False) from exc
    except smtplib.SMTPAuthenticationError as exc:
        raise DeliveryError(
            "SMTP_TEMPORARY_FAILURE" if exc.smtp_code < 500 else "SMTP_AUTH_REJECTED", retryable=exc.smtp_code < 500
        ) from exc
    except smtplib.SMTPSenderRefused as exc:
        raise DeliveryError(
            "SMTP_TEMPORARY_FAILURE" if exc.smtp_code < 500 else "SMTP_SENDER_REJECTED", retryable=exc.smtp_code < 500
        ) from exc
    except smtplib.SMTPRecipientsRefused as exc:
        # send_email submits exactly one validated recipient. Do not retain or
        # expose the server's recipient dictionary/messages in durable errors.
        codes = [
            reply[0]
            for reply in exc.recipients.values()
            if isinstance(reply, tuple) and reply and isinstance(reply[0], int)
        ]
        if not codes or len(codes) != len(exc.recipients):
            raise DeliveryError("SMTP_OUTCOME_UNCONFIRMED", retryable=True) from exc
        retryable = any(code < 500 for code in codes)
        raise DeliveryError(
            "SMTP_TEMPORARY_FAILURE" if retryable else "SMTP_RECIPIENT_REJECTED", retryable=retryable
        ) from exc
    except smtplib.SMTPNotSupportedError as exc:
        # Mandatory TLS, configured AUTH or SMTPUTF8 cannot silently downgrade.
        raise DeliveryError("SMTP_CAPABILITY_UNAVAILABLE", retryable=False) from exc
    except smtplib.SMTPResponseException as exc:
        raise DeliveryError(
            "SMTP_TEMPORARY_FAILURE" if exc.smtp_code < 500 else "SMTP_REJECTED", retryable=exc.smtp_code < 500
        ) from exc
    except (OSError, smtplib.SMTPException) as exc:
        raise DeliveryError("SMTP_OUTCOME_UNCONFIRMED", retryable=True) from exc
    finally:
        if deadline is not None:
            deadline.cancel()
        if connection is not None:
            connection.close()
