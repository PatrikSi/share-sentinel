import importlib.util
from pathlib import Path

from app.models import ExternalIdentity


def test_external_identity_migration_matches_model_and_chain() -> None:
    path = Path(__file__).parents[1] / "alembic" / "versions" / "0019_external_identities.py"
    spec = importlib.util.spec_from_file_location("external_identity_migration", path)
    assert spec is not None and spec.loader is not None
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)

    assert migration.down_revision == "0018_audit_attr_backfill"
    assert ExternalIdentity.__table__.c.identity_key.type.length == 64
    assert ExternalIdentity.__table__.c.issuer.type.length is None
    assert ExternalIdentity.__table__.c.last_login_at.nullable is True
    assert {
        "uq_external_identities_identity_key",
        "uq_external_identities_user_issuer",
    }.issubset({constraint.name for constraint in ExternalIdentity.__table__.constraints})
    assert "ix_external_identities_user_id" in {index.name for index in ExternalIdentity.__table__.indexes}
