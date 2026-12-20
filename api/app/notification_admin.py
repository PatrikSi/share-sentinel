"""Operator-only key generation and bounded at-rest notification key rotation."""

import argparse
import hashlib
import json
import os
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import select

from app.config import get_settings
from app.db import SessionLocal
from app.notification_models import NotificationDestination
from app.services.notification_transport import DeliveryError, keyring


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    generate = commands.add_parser("keygen", help="Create a NEW mode-0600 key file; never overwrite")
    generate.add_argument("--output", type=Path, required=True)
    rotate = commands.add_parser("reencrypt", help="Plan or apply resumable, bounded credential re-encryption")
    rotate.add_argument("--apply", action="store_true")
    rotate.add_argument("--confirm-key-id", default="")
    args = parser.parse_args()
    if args.command == "keygen":
        descriptor = os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(Fernet.generate_key() + b"\n")
            stream.flush()
            os.fsync(stream.fileno())
        print(json.dumps({"created": str(args.output), "mode": "0600"}))
        return 0
    settings = get_settings()
    try:
        ring = keyring(settings)
        primary_key = settings.notification_encryption_keys.get_secret_value().split(",")[0].strip().encode("ascii")
        primary = Fernet(primary_key)
        key_id = hashlib.sha256(primary_key).hexdigest()[:16]
        if args.apply and args.confirm_key_id != key_id:
            print(json.dumps({"code": "KEY_CONFIRMATION_REQUIRED", "primary_key_id": key_id}))
            return 2
        cursor = None
        checked = changed = 0
        while True:
            with SessionLocal.begin() as db:
                query = select(NotificationDestination).order_by(NotificationDestination.id).limit(100)
                if cursor is not None:
                    query = query.where(NotificationDestination.id > cursor)
                if args.apply:
                    # Do not skip locked rows: a successful plan must account for every destination.
                    query = query.with_for_update()
                rows = db.execute(query).scalars().all()
                for row in rows:
                    for field in ("target_ciphertext", "secret_ciphertext"):
                        value = getattr(row, field)
                        if value is None:
                            continue
                        checked += 1
                        try:
                            primary.decrypt(value.encode("ascii"))
                            continue
                        except InvalidToken:
                            plaintext = ring.decrypt(value.encode("ascii"))
                        changed += 1
                        if args.apply:
                            setattr(row, field, primary.encrypt(plaintext).decode("ascii"))
                cursor = rows[-1].id if rows else cursor
            if len(rows) < 100:
                break
        print(
            json.dumps(
                {
                    "applied": args.apply,
                    "primary_key_id": key_id,
                    "credentials_checked": checked,
                    "credentials_requiring_rotation": changed,
                    "logical_destination_revisions_changed": 0,
                }
            )
        )
        return 0
    except (DeliveryError, InvalidToken, UnicodeError):
        print(
            json.dumps(
                {
                    "code": "NOTIFICATION_KEY_UNAVAILABLE",
                    "message": "Keep the previous key configured; verify the protected key ring and rerun.",
                }
            )
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
