"""Synthetic PostgreSQL queue/clock/concurrency contracts; no real recipients."""

import importlib.util
import json
import os
import sys
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from app import notification_admin
from app.config import Settings
from app.db import Base, get_db
from app.deps import AuthContext, get_auth_context
from app.enums import ProjectRole
from app.error_handlers import register_error_handlers
from app.models import AuditEvent, CollectionSource, Finding, Project, ProjectMember, User
from app.notification_models import NotificationDelivery, NotificationDestination, NotificationEvent
from app.routers import notifications
from app.services import notification_queue as queue
from app.services.notification_transport import DeliveryError, encrypt
from cryptography.fernet import Fernet
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import create_engine, delete, func, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker


@pytest.fixture(scope="module")
def pg_engine():
    url = os.getenv("NOTIFICATIONS_TEST_DATABASE_URL")
    if not url:
        pytest.skip("NOTIFICATIONS_TEST_DATABASE_URL is not configured")
    schema = "notifications_" + uuid.uuid4().hex
    admin = create_engine(url)
    with admin.begin() as connection:
        connection.execute(text("CREATE EXTENSION IF NOT EXISTS pg_trgm"))
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    engine = create_engine(
        url,
        connect_args={"options": f"-csearch_path={schema},public"},
        execution_options={"schema_translate_map": {None: schema}},
    )
    Base.metadata.create_all(engine)
    migration_path = Path(__file__).parents[1] / "alembic/versions/0022_notifications.py"
    spec = importlib.util.spec_from_file_location("notification_migration", migration_path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    with engine.begin() as connection:
        # Exercise the deployed immutable trigger SQL, not a second Python producer.
        connection.exec_driver_sql("CREATE FUNCTION" + migration.UPGRADE_SQL.split("CREATE FUNCTION", 1)[1])
    try:
        yield engine
    finally:
        engine.dispose()
        with admin.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()


@pytest.fixture
def data(pg_engine, monkeypatch):
    settings = Settings(
        _env_file=None,
        notification_encryption_keys=SecretStr(Fernet.generate_key().decode()),
        notification_webhook_allowed_hosts="alerts.example.test",
    )
    now = datetime.now(tz=UTC)
    factory = sessionmaker(bind=pg_engine, expire_on_commit=False)
    with factory.begin() as db:
        project, outsider = Project(name=uuid.uuid4().hex), Project(name=uuid.uuid4().hex)
        user = User(email=f"{uuid.uuid4().hex}@example.com", password_hash="unused", is_active=True, is_approved=True)
        db.add_all([project, outsider, user])
        db.flush()
        db.add(ProjectMember(project_id=project.id, user_id=user.id, role=ProjectRole.ADMIN))
        destination = NotificationDestination(
            id=uuid.uuid4(),
            project_id=project.id,
            label="Synthetic destination",
            kind="webhook",
            target_ciphertext=encrypt("https://alerts.example.test/private-path", settings),
            secret_ciphertext=encrypt("synthetic-signing-secret", settings),
            target_hint="alerts.example.test",
            enabled=True,
            revision=1,
            created_at=now - timedelta(seconds=5),
            updated_at=now - timedelta(seconds=5),
        )
        db.add(destination)
    monkeypatch.setattr(notifications, "get_settings", lambda: settings)
    monkeypatch.setattr(notifications.rate_limiter, "check", lambda *a, **k: None)
    try:
        yield SimpleNamespace(
            engine=pg_engine,
            factory=factory,
            project=project,
            outsider=outsider,
            user=user,
            destination=destination,
            settings=settings,
            now=now,
        )
    finally:
        with factory.begin() as db:
            db.execute(delete(Project).where(Project.id.in_([project.id, outsider.id])))
            db.execute(delete(User).where(User.id == user.id))


def event(data, *, kind="finding_observed", when=None):
    event_id = uuid.uuid4()
    with data.factory.begin() as db:
        db.add(
            NotificationEvent(
                id=event_id,
                project_id=data.project.id,
                event_key=str(event_id),
                kind=kind,
                payload={"finding_id": str(uuid.uuid4())},
                occurred_at=when or data.now,
            )
        )
    return event_id


def expanded_delivery(data):
    event_id = event(data)
    with data.factory.begin() as db:
        queue.expand_events(db, data.now)
    with data.factory() as db:
        return db.execute(select(NotificationDelivery.id).where(NotificationDelivery.event_id == event_id)).scalar_one()


def test_finding_audit_and_outbox_share_commit_or_rollback(data):
    with data.factory() as db:
        audit = AuditEvent(
            project_id=data.project.id,
            action="FINDING_OBSERVED",
            object_type="finding",
            object_id=str(uuid.uuid4()),
            metadata_json={"old_status": None, "policy_id": "synthetic", "password": "never-export"},
        )
        db.add(audit)
        db.flush()
        produced = (
            db.execute(select(NotificationEvent).where(NotificationEvent.project_id == data.project.id)).scalars().one()
        )
        assert produced.payload["policy_id"] == "synthetic"
        assert "password" not in produced.payload
        db.rollback()
    with data.factory() as db:
        assert (
            db.execute(
                select(func.count())
                .select_from(NotificationEvent)
                .where(NotificationEvent.project_id == data.project.id)
            ).scalar_one()
            == 0
        )
    with data.factory.begin() as db:
        db.add(
            AuditEvent(
                project_id=data.project.id,
                action="FINDING_OBSERVED",
                object_type="finding",
                object_id=str(uuid.uuid4()),
                metadata_json={"old_status": None},
            )
        )
        db.add(
            AuditEvent(
                project_id=data.project.id,
                action="FINDING_OBSERVED",
                object_type="finding",
                object_id=str(uuid.uuid4()),
                metadata_json={"old_status": "open"},
            )
        )
    with data.factory() as db:
        assert (
            db.execute(
                select(func.count())
                .select_from(NotificationEvent)
                .where(NotificationEvent.project_id == data.project.id)
            ).scalar_one()
            == 1
        )


def test_clock_notifies_without_mutations_and_deduplicates_unchanged_deadline(data):
    with data.factory.begin() as db:
        source = CollectionSource(
            project_id=data.project.id,
            source_key=uuid.uuid4().hex,
            display_name="Synthetic source",
            provider="smb",
            expected_interval_seconds=300,
            enabled=True,
            created_at=data.now - timedelta(days=1),
        )
        finding = Finding(
            project_id=data.project.id,
            policy_id="synthetic",
            policy_version=1,
            dedupe_key=uuid.uuid4().hex,
            title="Synthetic risk",
            description="Synthetic",
            severity="medium",
            status="accepted_risk",
            accepted_risk_expires_at=data.now + timedelta(hours=1),
        )
        db.add_all([source, finding])
    for _ in range(3):
        with data.factory.begin() as db:
            queue.evaluate_clock(db, data.now, batch_size=500)
    with data.factory() as db:
        kinds = (
            db.execute(select(NotificationEvent.kind).where(NotificationEvent.project_id == data.project.id))
            .scalars()
            .all()
        )
        assert sorted(kinds) == ["accepted_risk_expiring", "source_overdue"]
    with data.factory.begin() as db:
        queue.evaluate_clock(db, data.now + timedelta(hours=2), batch_size=500)
    with data.factory() as db:
        kinds = (
            db.execute(select(NotificationEvent.kind).where(NotificationEvent.project_id == data.project.id))
            .scalars()
            .all()
        )
        assert kinds.count("source_overdue") == 1 and kinds.count("accepted_risk_expired") == 1


def test_fanout_is_deduplicated_and_never_targets_newer_destination_config(data):
    event_id = event(data)
    with data.factory.begin() as db:
        queue.expand_events(db, data.now)
        queue.expand_events(db, data.now)
    with data.factory() as db:
        assert (
            db.execute(
                select(func.count()).select_from(NotificationDelivery).where(NotificationDelivery.event_id == event_id)
            ).scalar_one()
            == 1
        )
    older = event(data, when=data.now - timedelta(days=1))
    with data.factory.begin() as db:
        queue.expand_events(db, data.now)
    with data.factory() as db:
        assert (
            db.execute(
                select(func.count()).select_from(NotificationDelivery).where(NotificationDelivery.event_id == older)
            ).scalar_one()
            == 0
        )


def test_two_claimants_skip_locked_and_lost_ack_reuses_stable_delivery_id(data):
    delivery_id = expanded_delivery(data)
    with data.factory() as first, data.factory() as second:
        claim = queue.claim_delivery(first, data.now)
        assert claim[0] == delivery_id
        assert queue.claim_delivery(second, data.now) is None
        first.commit()
    with data.factory.begin() as db:
        # A receiver may already have acted; a crashed sender's old lease cannot acknowledge.
        replacement = queue.claim_delivery(db, data.now + timedelta(seconds=61))
        assert replacement[0] == delivery_id and replacement[1] != claim[1]
    with data.factory.begin() as db:
        assert queue.finish_delivery(db, *claim, data.now + timedelta(seconds=62), None) is False
        assert queue.finish_delivery(db, *replacement, data.now + timedelta(seconds=62), None) is True
    with data.factory() as db:
        row = db.get(NotificationDelivery, delivery_id)
        assert row.attempts == 2 and row.state == "delivered"


def test_retry_budget_and_abandoned_final_attempt_are_visible_dead_letters(data):
    delivery_id = expanded_delivery(data)
    clock = data.now
    for attempt in range(8):
        with data.factory.begin() as db:
            claim = queue.claim_delivery(db, clock)
            assert claim is not None
        if attempt < 7:
            with data.factory.begin() as db:
                queue.finish_delivery(
                    db, *claim, clock + timedelta(seconds=1), DeliveryError("WEBHOOK_OUTCOME_UNCONFIRMED", True)
                )
        clock += timedelta(hours=1)
    with data.factory.begin() as db:
        assert queue.reap_exhausted_leases(db, clock) >= 1
    with data.factory() as db:
        row = db.get(NotificationDelivery, delivery_id)
        assert row.state == "dead" and row.attempts == 8 and row.last_error_code == "DELIVERY_OUTCOME_UNCONFIRMED"


def test_destination_rate_budget_is_shared_by_distinct_sessions_and_does_not_spend_attempts(data):
    for _ in range(11):
        event(data)
    with data.factory.begin() as db:
        queue.expand_events(db, data.now)
    for _ in range(10):
        with data.factory.begin() as db:
            claim = queue.claim_delivery(db, data.now)
        assert claim is not None
        with data.factory.begin() as db:
            assert queue.finish_delivery(db, *claim, data.now, None)
    with data.factory.begin() as db:
        assert queue.claim_delivery(db, data.now) is None
    with data.factory() as db:
        row = db.execute(
            select(NotificationDelivery).where(
                NotificationDelivery.project_id == data.project.id, NotificationDelivery.state == "retry"
            )
        ).scalar_one()
        assert row.attempts == 0
    with data.factory.begin() as db:
        assert queue.claim_delivery(db, data.now + timedelta(minutes=1)) is not None


@pytest.mark.parametrize("change", ["disabled", "rotated"])
def test_destination_disable_or_rotation_cancels_before_transport(data, monkeypatch, change):
    delivery_id = expanded_delivery(data)
    with data.factory.begin() as db:
        destination = db.get(NotificationDestination, data.destination.id)
        if change == "disabled":
            destination.enabled = False
        else:
            destination.revision += 1
    sends = []
    monkeypatch.setattr(queue, "send_webhook", lambda *a: sends.append(a))
    assert queue.dispatch_one(data.factory, data.settings)
    assert sends == []
    with data.factory() as db:
        assert db.get(NotificationDelivery, delivery_id).state == "cancelled"


def client(data, *, role=ProjectRole.ADMIN, token=False):
    with data.factory.begin() as db:
        db.execute(
            update(ProjectMember)
            .where(ProjectMember.project_id == data.project.id, ProjectMember.user_id == data.user.id)
            .values(role=role)
        )
    auth = AuthContext(
        data.user.id,
        uuid.uuid4() if token else None,
        data.project.id if token else None,
        role if token else None,
        ["*"] if token else None,
        session_version=1,
    )
    app = FastAPI()
    app.include_router(notifications.router)
    register_error_handlers(app)

    def database():
        with data.factory() as db:
            yield db

    app.dependency_overrides[get_db] = database
    app.dependency_overrides[get_auth_context] = lambda: auth
    return TestClient(app)


@pytest.mark.parametrize(
    "role,token,allowed",
    [
        (ProjectRole.ADMIN, False, True),
        (ProjectRole.OPERATOR, False, False),
        (ProjectRole.VIEWER, False, False),
        (ProjectRole.ADMIN, True, False),
    ],
)
def test_configuration_is_project_admin_session_only_and_cross_project_denied(data, role, token, allowed):
    with client(data, role=role, token=token) as api:
        response = api.get(f"/projects/{data.project.id}/notifications/destinations")
        assert response.status_code == (200 if allowed else 403)
        assert api.get(f"/projects/{data.outsider.id}/notifications/destinations").status_code == 403


def test_destination_one_time_secret_revision_conflicts_and_safe_validation(data):
    with client(data) as api:
        base = f"/projects/{data.project.id}/notifications"
        created = api.post(
            base + "/destinations",
            json={"label": "Synthetic", "kind": "webhook", "target": "https://alerts.example.test/secret?key=hidden"},
        )
        assert created.status_code == 201, created.text
        created_body = created.json()
        assert len(created_body["signing_secret"]) >= 32 and "hidden" not in created.text
        readback = api.get(base + "/destinations")
        assert (
            "signing_secret" not in readback.text
            and "ciphertext" not in readback.text
            and "hidden" not in readback.text
        )
        endpoint = base + f"/destinations/{created_body['id']}"
        rotated = api.patch(endpoint, json={"expected_revision": 1, "rotate_secret": True})
        assert rotated.status_code == 200 and rotated.json()["revision"] == 2
        assert rotated.json()["signing_secret"] != created_body["signing_secret"]
        assert api.patch(endpoint, json={"expected_revision": 1, "enabled": False}).status_code == 409
        invalid = api.post(
            base + "/destinations",
            json={"label": "Bad", "kind": "webhook", "target": {"hidden": "synthetic-sensitive-input"}},
        )
        assert invalid.status_code == 422 and "synthetic-sensitive-input" not in invalid.text


def test_long_destination_hint_and_malformed_unicode_have_deliberate_api_outcomes(data):
    host = ".".join(["a"*63, "b"*63, "c"*63, "d"*61])
    assert len(host) == 253
    data.settings.notification_webhook_allowed_hosts = host+":8443,alerts.example.test"
    with client(data) as api:
        endpoint = f"/projects/{data.project.id}/notifications/destinations"
        response = api.post(endpoint, json={"label":"Synthetic long host", "kind":"webhook", "target":f"https://{host}:8443/private"})
        assert response.status_code == 201, response.text
        assert response.json()["target_hint"] == host+":8443"
        invalid = api.post(endpoint, content=json.dumps({"label":"Synthetic invalid path", "kind":"webhook", "target":"https://alerts.example.test/\ud800"}),
            headers={"Content-Type":"application/json"})
        assert invalid.status_code == 400 and invalid.json()["detail"]["code"] == "INVALID_WEBHOOK_TARGET"


@pytest.mark.parametrize("body,code", [(b' '*32769,413), ((b'['*66)+b'0'+(b']'*66),400)])
def test_notification_requests_are_bounded_before_decoding_or_destination_writes(data,body,code):
    with client(data) as api:
        response=api.post(f"/projects/{data.project.id}/notifications/destinations",content=body,
            headers={"Content-Type":"application/json"})
        assert response.status_code==code
    with data.factory() as db:
        assert db.execute(select(func.count()).select_from(NotificationDestination).where(NotificationDestination.project_id==data.project.id)).scalar_one()==1


@pytest.mark.parametrize("change,code", [("session",401),("membership",403)])
def test_mutation_rechecks_revocation_after_initial_role_read(data, monkeypatch, change, code):
    def revoke(*args, **kwargs):
        with data.factory.begin() as concurrent:
            if change == "session":
                concurrent.execute(update(User).where(User.id == data.user.id).values(session_version=2))
            else:
                concurrent.execute(update(ProjectMember).where(ProjectMember.project_id == data.project.id,
                    ProjectMember.user_id == data.user.id).values(role=ProjectRole.VIEWER))
    monkeypatch.setattr(notifications.rate_limiter, "check", revoke)
    with client(data) as api:
        response = api.post(f"/projects/{data.project.id}/notifications/destinations", json={
            "label":"Synthetic", "kind":"webhook", "target":"https://alerts.example.test/private"})
        assert response.status_code == code, response.text
    with data.factory() as db:
        assert db.execute(select(func.count()).select_from(NotificationDestination).where(NotificationDestination.project_id == data.project.id)).scalar_one() == 1
        assert db.execute(select(func.count()).select_from(AuditEvent).where(AuditEvent.project_id == data.project.id,
            AuditEvent.action == "NOTIFICATION_DESTINATION_CREATED")).scalar_one() == 0


def test_encryption_rotation_is_resumable_and_preserves_logical_destination_revision(data, monkeypatch, capsys):
    old_key = data.settings.notification_encryption_keys.get_secret_value()
    new_key = Fernet.generate_key().decode()
    data.settings.notification_encryption_keys = SecretStr(new_key+","+old_key)
    monkeypatch.setattr(notification_admin, "SessionLocal", data.factory)
    monkeypatch.setattr(notification_admin, "get_settings", lambda: data.settings)
    monkeypatch.setattr(sys, "argv", ["notification_admin", "reencrypt"])
    assert notification_admin.main() == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["credentials_requiring_rotation"] == 2
    monkeypatch.setattr(sys, "argv", ["notification_admin", "reencrypt", "--apply", "--confirm-key-id", "wrong"])
    assert notification_admin.main() == 2
    capsys.readouterr()
    monkeypatch.setattr(sys, "argv", ["notification_admin", "reencrypt", "--apply", "--confirm-key-id", plan["primary_key_id"]])
    assert notification_admin.main() == 0
    applied = json.loads(capsys.readouterr().out)
    assert applied["credentials_requiring_rotation"] == 2
    with data.factory() as db:
        row = db.get(NotificationDestination, data.destination.id)
        assert row.revision == 1 and row.updated_at == data.destination.updated_at
        assert Fernet(new_key.encode()).decrypt(row.target_ciphertext.encode()).decode().endswith("/private-path")
    monkeypatch.setattr(sys, "argv", ["notification_admin", "reencrypt"])
    assert notification_admin.main() == 0
    assert json.loads(capsys.readouterr().out)["credentials_requiring_rotation"] == 0


def test_redrive_requires_revision_same_destination_and_finite_budget(data):
    delivery_id = expanded_delivery(data)
    with data.factory.begin() as db:
        db.execute(
            update(NotificationDelivery)
            .where(NotificationDelivery.id == delivery_id)
            .values(state="dead", attempts=8, revision=2)
        )
    with client(data) as api:
        endpoint = f"/projects/{data.project.id}/notifications/deliveries/{delivery_id}/redrive"
        assert api.post(endpoint, json={"expected_revision": 1}).status_code == 409
        retried = api.post(endpoint, json={"expected_revision": 2})
        assert retried.status_code == 200 and retried.json()["redrives"] == 1
        assert api.post(endpoint, json={"expected_revision": 3}).status_code == 409
        assert (
            api.post(
                f"/projects/{data.outsider.id}/notifications/deliveries/{delivery_id}/redrive",
                json={"expected_revision": 3},
            ).status_code
            == 403
        )


def test_database_constraints_reject_cross_project_delivery_even_without_router(data):
    event_id = event(data)
    with data.factory() as db:
        db.add(
            NotificationDelivery(
                project_id=data.outsider.id,
                event_id=event_id,
                destination_id=data.destination.id,
                destination_revision=1,
            )
        )
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()
