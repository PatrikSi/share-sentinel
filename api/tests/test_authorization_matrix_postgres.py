"""Traceable actor/role/scope/project matrix using real ASGI and PostgreSQL."""

import pytest

pytest_plugins = ["security_contract_support"]


ACTORS = ["anonymous", "disabled", "disabled-token", "unapproved", "unapproved-token", "revoked-session",
    "expired-session", "stale-session", "revoked-token", "expired-token", "outsider", "viewer", "operator", "admin",
    "reader-token", "operator-token", "admin-token", "wrong-scope-token", "sysadmin"]
READS = ["project", "members", "users", "sources", "source-history", "findings", "finding-detail", "occurrences",
         "activity", "runs", "inventory-resources", "comparison"]
MUTATIONS = ["source", "finding", "bulk-findings", "members-add", "members-remove", "user-status", "user-approval", "project-create"]


def _initial_denial(actor):
    if actor in {"anonymous", "disabled", "disabled-token", "revoked-session", "expired-session", "stale-session", "revoked-token", "expired-token"}:
        return 401
    if actor in {"unapproved", "unapproved-token"}:
        return 403
    return None


def _expected_read(actor, operation):
    if denied := _initial_denial(actor):
        return denied
    if operation == "users":
        return 200 if actor == "sysadmin" else 403
    if actor in {"outsider", "sysadmin"}:
        return 403
    if actor == "wrong-scope-token" and operation != "project":
        return 403
    if operation == "members" and actor not in {"admin", "admin-token", "wrong-scope-token"}:
        return 403
    return 200


def _read_url(data, operation):
    prefix = f"/projects/{data.a.project}"
    return {"project": prefix, "members": prefix + "/members", "users": "/users", "sources": prefix + "/sources",
        "source-history": prefix + f"/sources/{data.a.source}/history", "findings": prefix + "/findings",
        "finding-detail": prefix + f"/findings/{data.a.finding}", "occurrences": prefix + f"/findings/{data.a.finding}/occurrences",
        "activity": prefix + f"/findings/{data.a.finding}/activity", "runs": prefix + "/runs",
        "inventory-resources": prefix + "/inventory/resources", "comparison": prefix + f"/comparisons/{data.a.comparison}"}[operation]


@pytest.mark.parametrize("actor", ACTORS)
@pytest.mark.parametrize("operation", READS)
def test_native_read_actor_role_scope_and_foreign_metadata_matrix(security_data, actor, operation):
    data = security_data
    headers = data.credential(actor)
    before = data.domain_state()
    with data.client() as api:
        response = api.get(_read_url(data, operation), headers=headers)
    assert response.status_code == _expected_read(actor, operation), (actor, operation, response.text)
    assert "FOREIGN_PRIVATE" not in response.text
    assert data.domain_state() == before
    if response.status_code >= 400:
        assert response.headers["cache-control"] == "private, no-store"
        assert "items" not in response.json()


def _mutation(data, operation, *, foreign=False):
    prefix = f"/projects/{data.a.project}"
    finding = data.b.finding if foreign else data.a.finding
    source = data.b.source if foreign else data.a.source
    return {
        "source": ("patch", prefix + f"/sources/{source}", {"expected_display_name": "ADMITTED source", "expected_enabled": True,
            "expected_current_interval_seconds": None, "enabled": False}),
        "finding": ("patch", prefix + f"/findings/{finding}", {"revision": 1, "status": "acknowledged"}),
        "bulk-findings": ("post", prefix + "/findings/bulk", {"finding_ids": [str(finding)], "expected_revisions": {str(finding): 1}, "status": "acknowledged"}),
        "members-add": ("post", prefix + "/members", {"user_id": str(data.target), "role": "operator"}),
        "members-remove": ("delete", prefix + f"/members/{data.target}", None),
        "user-status": ("patch", f"/users/{data.target}/status?is_active=false", None),
        "user-approval": ("patch", f"/users/{data.target}/approval", {"is_approved": False}),
        "project-create": ("post", "/projects", {"name": data.prefix + "-new"}),
    }[operation]


def _expected_mutation(actor, operation):
    if denied := _initial_denial(actor):
        return denied
    if operation in {"user-status", "user-approval", "project-create"}:
        return 200 if actor == "sysadmin" else 403
    if actor in {"outsider", "sysadmin", "wrong-scope-token"}:
        return 403
    if operation in {"finding", "bulk-findings"}:
        return 200 if actor in {"operator", "admin", "operator-token", "admin-token"} else 403
    return 200 if actor in {"admin", "admin-token"} else 403


@pytest.mark.parametrize("actor", ACTORS)
@pytest.mark.parametrize("operation", MUTATIONS)
def test_native_mutation_actor_role_scope_matrix_has_no_denied_state_changes(security_data, actor, operation):
    data = security_data
    headers = data.credential(actor)
    before = data.domain_state()
    method, path, body = _mutation(data, operation)
    with data.client() as api:
        response = getattr(api, method)(path, headers=headers, **({"json": body} if body is not None else {}))
    expected = _expected_mutation(actor, operation)
    assert response.status_code == expected, (actor, operation, response.text)
    assert "FOREIGN_PRIVATE" not in response.text
    after = data.domain_state()
    if expected >= 400:
        assert after == before
        assert response.headers["cache-control"] == "private, no-store"
    else:
        assert after != before, "positive control must perform its admitted mutation"


@pytest.mark.parametrize("actor", ["admin", "admin-token"])
@pytest.mark.parametrize("operation", ["source", "finding", "bulk-findings"])
def test_foreign_object_cannot_be_relabelled_under_an_authorized_project(security_data, actor, operation):
    data = security_data
    headers = data.credential(actor)
    before = data.domain_state()
    method, path, body = _mutation(data, operation, foreign=True)
    with data.client() as api:
        response = getattr(api, method)(path, headers=headers, json=body)
    assert response.status_code == 404
    assert "FOREIGN_PRIVATE" not in response.text
    assert data.domain_state() == before


@pytest.mark.parametrize("kind", ["sources", "findings", "comparisons"])
@pytest.mark.parametrize("actor", ["admin", "admin-token"])
def test_foreign_detail_ids_are_not_admitted_by_same_project_membership(security_data, kind, actor):
    data = security_data
    headers = data.credential(actor)
    object_id = {"sources": data.b.source, "findings": data.b.finding, "comparisons": data.b.comparison}[kind]
    with data.client() as api:
        response = api.get(f"/projects/{data.a.project}/{kind}/{object_id}", headers=headers)
    assert response.status_code == 404
    assert "FOREIGN_PRIVATE" not in response.text
