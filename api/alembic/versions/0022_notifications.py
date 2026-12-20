"""Transactional notification outbox and bounded dispatcher state."""

from alembic import op

revision = "0022_notifications"
down_revision = "0021_saved_view_definition_trust"
branch_labels = None
depends_on = None


UPGRADE_SQL = """
        CREATE TABLE notification_destinations (
            id uuid PRIMARY KEY, project_id uuid NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
            label varchar(120) NOT NULL, kind varchar(16) NOT NULL,
            target_ciphertext text NOT NULL, secret_ciphertext text, target_hint varchar(320) NOT NULL,
            enabled boolean NOT NULL DEFAULT true, revision integer NOT NULL DEFAULT 1,
            created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT uq_notification_destination_project UNIQUE(id,project_id),
            CONSTRAINT ck_notification_destination_kind CHECK(kind IN ('webhook','email')),
            CONSTRAINT ck_notification_destination_revision CHECK(revision>=1),
            CONSTRAINT ck_notification_destination_ciphertext_size CHECK(octet_length(target_ciphertext)<=4096 AND (secret_ciphertext IS NULL OR octet_length(secret_ciphertext)<=1024))
        );
        CREATE INDEX ix_notification_destinations_project ON notification_destinations(project_id,id);
        CREATE TABLE notification_events (
            id uuid PRIMARY KEY, project_id uuid NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
            event_key varchar(255) NOT NULL, kind varchar(64) NOT NULL, payload jsonb NOT NULL,
            occurred_at timestamptz NOT NULL DEFAULT now(), expanded_at timestamptz,
            CONSTRAINT uq_notification_event_key UNIQUE(project_id,event_key),
            CONSTRAINT uq_notification_event_project UNIQUE(id,project_id),
            CONSTRAINT ck_notification_event_payload_size CHECK(octet_length(payload::text)<=8192)
        );
        CREATE INDEX ix_notification_events_pending ON notification_events(expanded_at,occurred_at,id);
        CREATE TABLE notification_deliveries (
            id uuid PRIMARY KEY, project_id uuid NOT NULL, event_id uuid NOT NULL, destination_id uuid NOT NULL,
            destination_revision integer NOT NULL, state varchar(16) NOT NULL DEFAULT 'pending',
            attempts integer NOT NULL DEFAULT 0, redrives integer NOT NULL DEFAULT 0,
            revision integer NOT NULL DEFAULT 1, lease_token uuid, lease_until timestamptz,
            next_attempt_at timestamptz NOT NULL DEFAULT now(), last_error_code varchar(64),
            created_at timestamptz NOT NULL DEFAULT now(), finished_at timestamptz,
            CONSTRAINT uq_notification_delivery UNIQUE(event_id,destination_id),
            CONSTRAINT ck_notification_delivery_state CHECK(state IN ('pending','leased','retry','delivered','dead','cancelled')),
            CONSTRAINT ck_notification_delivery_budget CHECK(attempts BETWEEN 0 AND 24 AND redrives BETWEEN 0 AND 2),
            FOREIGN KEY(event_id,project_id) REFERENCES notification_events(id,project_id) ON DELETE CASCADE,
            FOREIGN KEY(destination_id,project_id) REFERENCES notification_destinations(id,project_id) ON DELETE CASCADE
        );
        CREATE INDEX ix_notification_deliveries_due ON notification_deliveries(state,next_attempt_at,id);
        CREATE INDEX ix_notification_deliveries_project ON notification_deliveries(project_id,created_at DESC,id);
        CREATE TABLE notification_runtime (
            name varchar(32) PRIMARY KEY, source_cursor uuid, finding_cursor uuid,
            heartbeat_at timestamptz NOT NULL DEFAULT now()
        );
        CREATE TABLE notification_rate_buckets (
            bucket_key varchar(80) NOT NULL, window_start timestamptz NOT NULL,
            used smallint NOT NULL DEFAULT 0,
            PRIMARY KEY(bucket_key,window_start),
            CONSTRAINT ck_notification_rate_budget CHECK(used BETWEEN 0 AND 60)
        );
        CREATE FUNCTION share_sentinel_notification_outbox() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.project_id IS NOT NULL AND NEW.object_type = 'finding' AND (
                NEW.action IN ('FINDING_AUTO_REOPENED','FINDING_AUTO_RESOLVED','FINDING_UPDATED',
                    'FINDING_BULK_UPDATED','FINDING_ACCEPTED_RISK_EXPIRED')
                OR (NEW.action = 'FINDING_OBSERVED' AND NEW.metadata->>'old_status' IS NULL)
            ) THEN
                INSERT INTO notification_events(id,project_id,event_key,kind,payload,occurred_at)
                VALUES(gen_random_uuid(),NEW.project_id,'audit:' || NEW.id::text,lower(NEW.action),
                    jsonb_build_object('finding_id',left(NEW.object_id,64),
                        'policy_id',left(NEW.metadata->>'policy_id',120),
                        'old_status',left(NEW.metadata->>'old_status',32),
                        'new_status',left(NEW.metadata->>'new_status',32)),NEW.ts)
                ON CONFLICT(project_id,event_key) DO NOTHING;
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER notification_audit_outbox AFTER INSERT ON audit_events
            FOR EACH ROW EXECUTE FUNCTION share_sentinel_notification_outbox();
    """


def upgrade() -> None:
    op.execute(UPGRADE_SQL)


def downgrade() -> None:
    op.execute("DROP TRIGGER notification_audit_outbox ON audit_events")
    op.execute("DROP FUNCTION share_sentinel_notification_outbox()")
    op.execute("DROP TABLE notification_rate_buckets,notification_runtime,notification_deliveries,notification_events,notification_destinations")
