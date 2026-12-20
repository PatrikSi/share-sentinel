"""Operator policy, reviewed maintenance plans and durable job history."""

from alembic import op

revision = "0024_maintenance_jobs"
down_revision = "0023_policy_configuration"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE maintenance_schedules (
            id uuid PRIMARY KEY, label varchar(120) NOT NULL, operation varchar(32) NOT NULL,
            policy jsonb NOT NULL, policy_sha256 varchar(64) NOT NULL, revision integer NOT NULL DEFAULT 1,
            enabled boolean NOT NULL DEFAULT false, interval_seconds integer NOT NULL,
            next_due_at timestamptz NOT NULL, created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT ck_maintenance_schedule_policy_size CHECK(octet_length(policy::text)<=65536),
            CONSTRAINT ck_maintenance_schedule_interval CHECK(interval_seconds BETWEEN 900 AND 31536000),
            CONSTRAINT ck_maintenance_schedule_identity CHECK(revision>=1 AND policy_sha256 ~ '^[0-9a-f]{64}$')
        );
        CREATE INDEX ix_maintenance_schedules_due ON maintenance_schedules(enabled,next_due_at,id);
        CREATE TABLE maintenance_plans (
            id uuid PRIMARY KEY, operation varchar(32) NOT NULL, project_id uuid,
            plan_sha256 varchar(64) NOT NULL, policy jsonb NOT NULL, details jsonb NOT NULL,
            state varchar(16) NOT NULL DEFAULT 'planned', created_at timestamptz NOT NULL DEFAULT now(),
            expires_at timestamptz NOT NULL, approved_at timestamptz, approved_by varchar(120),
            CONSTRAINT ck_maintenance_plan_state CHECK(state IN ('planned','approved','applied','expired')),
            CONSTRAINT ck_maintenance_plan_size CHECK(octet_length(details::text)<=1048576),
            CONSTRAINT ck_maintenance_plan_identity CHECK(plan_sha256 ~ '^[0-9a-f]{64}$')
        );
        CREATE INDEX ix_maintenance_plans_created ON maintenance_plans(created_at DESC,id);
        CREATE TABLE maintenance_runs (
            id uuid PRIMARY KEY, schedule_id uuid REFERENCES maintenance_schedules(id) ON DELETE SET NULL,
            plan_id uuid REFERENCES maintenance_plans(id) ON DELETE SET NULL,
            operation varchar(32) NOT NULL, policy_sha256 varchar(64) NOT NULL, schedule_revision integer NOT NULL DEFAULT 1,
            policy_snapshot jsonb NOT NULL,
            state varchar(16) NOT NULL DEFAULT 'running', owner_token uuid NOT NULL,
            lease_until timestamptz NOT NULL, heartbeat_at timestamptz NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now(), finished_at timestamptz,
            error_code varchar(64), result jsonb NOT NULL DEFAULT '{}',
            CONSTRAINT ck_maintenance_run_state CHECK(state IN ('running','succeeded','failed','interrupted','abandoned')),
            CONSTRAINT ck_maintenance_run_result_size CHECK(octet_length(result::text)<=1048576),
            CONSTRAINT ck_maintenance_run_policy_size CHECK(octet_length(policy_snapshot::text)<=65536)
        );
        CREATE INDEX ix_maintenance_runs_lease ON maintenance_runs(state,lease_until,id);
        CREATE INDEX ix_maintenance_runs_created ON maintenance_runs(created_at DESC,id);
    """)


def downgrade() -> None:
    op.execute("DROP TABLE maintenance_runs,maintenance_plans,maintenance_schedules")
