"""Run-owned identity/membership snapshots with scoped edge integrity."""

from alembic import op

revision = "0026_identity_snapshots"
down_revision = "0025_inventory_search_index"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        CREATE TABLE identity_snapshots (
          id uuid PRIMARY KEY, run_id uuid NOT NULL REFERENCES scan_runs(id) ON DELETE CASCADE,
          snapshot_key uuid NOT NULL, contract varchar(40) NOT NULL, provider varchar(32) NOT NULL,
          header jsonb NOT NULL, header_sha256 varchar(64) NOT NULL, state varchar(20) NOT NULL DEFAULT 'collecting',
          declared_retrieval varchar(20) NOT NULL DEFAULT 'not_assessed', consumed_retrieval varchar(20) NOT NULL DEFAULT 'not_assessed',
          declared_semantic_completeness varchar(24) NOT NULL DEFAULT 'unknown', semantic_completeness varchar(24) NOT NULL DEFAULT 'unknown',
          started_at timestamptz NOT NULL, as_of timestamptz NOT NULL, expires_at timestamptz NOT NULL, completed_at timestamptz,
          node_count integer NOT NULL DEFAULT 0, edge_count integer NOT NULL DEFAULT 0, consumer_errors integer NOT NULL DEFAULT 0,
          temporal_valid boolean NOT NULL DEFAULT false, end_record jsonb, digest varchar(64), limitations jsonb NOT NULL DEFAULT '[]',
          created_at timestamptz NOT NULL DEFAULT now(),
          CONSTRAINT uq_identity_snapshot_run_key UNIQUE(run_id,snapshot_key),
          CONSTRAINT ck_identity_snapshot_provider CHECK(provider IN ('entra_id','windows_sid')),
          CONSTRAINT ck_identity_snapshot_state CHECK(state IN ('collecting','complete','partial','failed')),
          CONSTRAINT ck_identity_snapshot_counts CHECK(node_count BETWEEN 0 AND 5000 AND edge_count BETWEEN 0 AND 10000 AND consumer_errors>=0),
          CONSTRAINT ck_identity_snapshot_json_size CHECK(octet_length(header::text)<=65536 AND octet_length(limitations::text)<=16384),
          CONSTRAINT ck_identity_snapshot_times CHECK(as_of>=started_at AND as_of<=started_at+interval '24 hours' AND expires_at>as_of AND expires_at<=as_of+interval '7 days' AND (completed_at IS NULL OR (completed_at>=as_of AND completed_at<=started_at+interval '24 hours')))
        );
        CREATE INDEX ix_identity_snapshots_run_id ON identity_snapshots(run_id,id);
        CREATE TABLE identity_snapshot_nodes (
          snapshot_id uuid NOT NULL REFERENCES identity_snapshots(id) ON DELETE CASCADE,
          identity_key varchar(64) NOT NULL, namespace varchar(80) NOT NULL, authority varchar(256) NOT NULL,
          native_id varchar(512) NOT NULL, kind varchar(40) NOT NULL, display_name varchar(256), payload jsonb NOT NULL,
          PRIMARY KEY(snapshot_id,identity_key),
          CONSTRAINT ck_identity_node_payload CHECK(identity_key ~ '^[0-9a-f]{64}$' AND octet_length(payload::text)<=16384),
          CONSTRAINT ck_identity_node_kind CHECK(kind IN ('user','group','device','application','unknown'))
        );
        CREATE INDEX ix_identity_nodes_native ON identity_snapshot_nodes(snapshot_id,namespace,native_id,identity_key);
        CREATE TABLE identity_membership_edges (
          snapshot_id uuid NOT NULL, edge_key varchar(64) NOT NULL, parent_key varchar(64) NOT NULL,
          member_key varchar(64) NOT NULL, semantics varchar(32) NOT NULL, payload jsonb NOT NULL,
          PRIMARY KEY(snapshot_id,edge_key),
          CONSTRAINT uq_identity_membership_edge UNIQUE(snapshot_id,parent_key,member_key,semantics),
          CONSTRAINT fk_identity_edge_parent FOREIGN KEY(snapshot_id,parent_key) REFERENCES identity_snapshot_nodes(snapshot_id,identity_key) ON DELETE CASCADE,
          CONSTRAINT fk_identity_edge_member FOREIGN KEY(snapshot_id,member_key) REFERENCES identity_snapshot_nodes(snapshot_id,identity_key) ON DELETE CASCADE,
          CONSTRAINT ck_identity_edge_payload CHECK(edge_key ~ '^[0-9a-f]{64}$' AND octet_length(payload::text)<=16384),
          CONSTRAINT ck_identity_edge_semantics CHECK(semantics IN ('direct_membership','token_observed'))
        );
        CREATE INDEX ix_identity_edges_member ON identity_membership_edges(snapshot_id,member_key,parent_key);
    """)


def downgrade():
    op.execute("DROP TABLE identity_membership_edges,identity_snapshot_nodes,identity_snapshots")
