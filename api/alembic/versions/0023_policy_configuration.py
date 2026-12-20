"""Immutable project policy revisions and first-claim evaluation snapshots."""

from alembic import op

revision = "0023_policy_configuration"
down_revision = "0022_notifications"
branch_labels = None
depends_on = None

UPGRADE_SQL = """
CREATE TABLE policy_configuration_runtime (
    singleton boolean PRIMARY KEY DEFAULT true CHECK(singleton), cutover_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
INSERT INTO policy_configuration_runtime(singleton) VALUES(true);
CREATE TABLE project_policy_configurations (
    project_id uuid PRIMARY KEY REFERENCES projects(id) ON DELETE CASCADE,
    revision integer NOT NULL CHECK(revision>=0), configuration_hash varchar(64) NOT NULL,
    configuration jsonb NOT NULL CHECK(octet_length(configuration::text)<=16384),
    updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE project_policy_revisions (
    project_id uuid NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    revision integer NOT NULL CHECK(revision>=1), configuration_hash varchar(64) NOT NULL,
    configuration jsonb NOT NULL CHECK(octet_length(configuration::text)<=16384),
    actor_user_id uuid REFERENCES users(id) ON DELETE SET NULL, note varchar(1000) NOT NULL DEFAULT '',
    rollback_revision integer, created_at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY(project_id,revision)
);
CREATE TABLE policy_evaluation_snapshots (
    id uuid PRIMARY KEY, project_id uuid NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    run_id uuid UNIQUE REFERENCES scan_runs(id) ON DELETE CASCADE,
    comparison_id uuid UNIQUE REFERENCES run_comparisons(id) ON DELETE CASCADE,
    configuration_revision integer NOT NULL CHECK(configuration_revision>=0), configuration_hash varchar(64) NOT NULL,
    catalogue_version integer NOT NULL, catalogue_hash varchar(64) NOT NULL,
    configuration jsonb NOT NULL CHECK(octet_length(configuration::text)<=16384),
    legacy_default boolean NOT NULL, created_at timestamptz NOT NULL DEFAULT now(),
    CHECK((run_id IS NULL) <> (comparison_id IS NULL))
);
CREATE INDEX ix_policy_snapshots_project ON policy_evaluation_snapshots(project_id,created_at,id);
CREATE FUNCTION share_sentinel_immutable_policy() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    -- User deletion can clear attribution, but cannot change a historical configuration.
    IF TG_TABLE_NAME = 'project_policy_revisions' THEN
        IF NEW.actor_user_id IS NULL
           AND (to_jsonb(NEW)-'actor_user_id') = (to_jsonb(OLD)-'actor_user_id') THEN RETURN NEW; END IF;
    END IF;
    RAISE EXCEPTION 'Policy history is immutable';
END;
$$;
CREATE TRIGGER policy_revision_immutable BEFORE UPDATE ON project_policy_revisions
    FOR EACH ROW EXECUTE FUNCTION share_sentinel_immutable_policy();
CREATE TRIGGER policy_snapshot_immutable BEFORE UPDATE ON policy_evaluation_snapshots
    FOR EACH ROW EXECUTE FUNCTION share_sentinel_immutable_policy();
"""


def upgrade() -> None:
    op.execute(UPGRADE_SQL)


def downgrade() -> None:
    op.execute("DROP TABLE policy_evaluation_snapshots,project_policy_revisions,project_policy_configurations,policy_configuration_runtime")
    op.execute("DROP FUNCTION share_sentinel_immutable_policy()")
