import copy
import uuid
from types import SimpleNamespace

import pytest
from app.routers.comparisons import _item_change_snapshot


def _comparison():
    return SimpleNamespace(baseline_run_id=uuid.uuid4(), current_run_id=uuid.uuid4())


def _row(**overrides):
    return SimpleNamespace(
        **{
            "before_item_id": 11,
            "after_item_id": 12,
            "before_snapshot": {"path": "/old.txt", "metadata": {"size": 10}},
            "after_snapshot": {"path": "/new.txt", "metadata": {"size": 12}},
            **overrides,
        }
    )


def test_item_pivots_use_authoritative_comparison_side_and_parent_without_mutating_evidence():
    comparison = _comparison()
    row = _row(before_snapshot={"path": "/old.txt", "run_id": "untrusted-run", "resource_id": 999})
    parent = SimpleNamespace(
        before_resource_id=21, after_resource_id=22,
        resource_name_before="Old name", resource_name_after="New name",
        endpoint_key_before="old.example:445", endpoint_key_after="new.example:445",
    )
    original = copy.deepcopy(vars(row))
    before = _item_change_snapshot(row, "before", parent, comparison)
    after = _item_change_snapshot(row, "after", parent, comparison)
    assert before == {
        "path": "/old.txt", "run_id": str(comparison.baseline_run_id), "resource_id": 21,
        "resource_name": "Old name", "endpoint_key": "old.example:445",
    }
    assert after["run_id"] == str(comparison.current_run_id)
    assert after["resource_id"] == 22
    assert after["resource_name"] == "New name"
    assert after["endpoint_key"] == "new.example:445"
    assert vars(row) == original


@pytest.mark.parametrize("side", ["before", "after"])
def test_missing_parent_preserves_snapshot_but_clears_unverified_pivot_fields(side):
    comparison = _comparison()
    evidence = {"path": "/report.txt", "resource_id": 999, "resource_name": "Unverified", "endpoint_key": "unverified"}
    row = _row(**{f"{side}_snapshot": evidence})
    result = _item_change_snapshot(row, side, None, comparison)
    assert result["path"] == "/report.txt"
    assert result["run_id"] == str(comparison.baseline_run_id if side == "before" else comparison.current_run_id)
    assert result["resource_id"] is None
    assert result["resource_name"] is None
    assert result["endpoint_key"] is None
    assert evidence["resource_id"] == 999


@pytest.mark.parametrize("side", ["before", "after"])
def test_missing_retained_item_side_is_not_reconstructed_from_old_snapshot(side):
    row = _row(**{f"{side}_item_id": None})
    assert _item_change_snapshot(row, side, SimpleNamespace(), _comparison()) is None
