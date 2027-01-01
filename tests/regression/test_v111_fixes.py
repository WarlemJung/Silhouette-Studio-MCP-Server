"""Regression coverage for the v1.1.1 audit fixes."""
import copy
import json

import pytest

from silhouette_mcp import server
from silhouette_mcp.config import settings
from silhouette_mcp.core.validators import _validate_design_dict
from silhouette_mcp.persistence.storage import _backup_path, _design_path
from silhouette_mcp.services import import_service


def test_backup_only_is_not_overwritten(isolated_output_dir):
    server.silhouette_new_design("recover-me", width_mm=100, height_mm=100)
    server.silhouette_add_rectangle("recover-me", 10, 10, 20, 20)
    original = server.silhouette_get_design("recover-me")
    backup = _backup_path("recover-me")
    before = backup.read_bytes()
    _design_path("recover-me").unlink()

    with pytest.raises(ValueError, match="already exists"):
        server.silhouette_new_design("recover-me", width_mm=100, height_mm=100)
    assert backup.read_bytes() == before
    assert server.silhouette_get_design("recover-me") == original
    assert _design_path("recover-me").is_file()


@pytest.mark.parametrize("blocking", [True, False])
def test_nesting_reserves_original_unplaced_geometry(blocking):
    server.silhouette_new_design("partial", width_mm=100, height_mm=100)
    origin = 0 if blocking else 150
    big = server.silhouette_add_rectangle("partial", origin, origin, 100, 100)["shape_id"]
    small = server.silhouette_add_rectangle("partial", 110, 110, 10, 10)["shape_id"]
    before = server.silhouette_get_design("partial")
    dry = server.silhouette_nest_shapes("partial", spacing_mm=3, dry_run=True)
    assert server.silhouette_get_design("partial") == before
    real = server.silhouette_nest_shapes("partial", spacing_mm=3)
    assert real["placements"] == dry["placements"]
    assert big in real["unplaced_ids"]
    after = server.silhouette_get_design("partial")
    if blocking:
        assert set(real["unplaced_ids"]) == {big, small}
        assert real["placed_count"] == 0
        assert before == after
    else:
        assert real["placed_ids"] == [small]
        assert after["shapes"][0] == before["shapes"][0]
        assert after["revision"] == before["revision"] + 1


@pytest.mark.parametrize("select_child", [False, True])
def test_nesting_expands_explicit_composite(select_child):
    server.silhouette_new_design("tag")
    server.silhouette_add_box_template(
        "tag", template="gift-tag", x_mm=100, y_mm=100, width_mm=30,
        body_height_mm=50, dashed_score=False,
    )
    before = server.silhouette_get_design("tag")
    shapes = before["shapes"]
    root = next(s for s in shapes if "parent_id" not in s)
    child = next(s for s in shapes if "parent_id" in s)
    selected = child if select_child else root
    result = server.silhouette_nest_shapes("tag", shape_ids=[selected["id"]], allow_rotation=False)
    assert set(result["placed_ids"]) == {s["id"] for s in shapes}
    after = server.silhouette_get_design("tag")
    old_root = server._bbox(root)
    new_root = server._bbox(next(s for s in after["shapes"] if s["id"] == root["id"]))
    dx, dy = new_root[0] - old_root[0], new_root[1] - old_root[1]
    for old, new in zip(shapes, after["shapes"]):
        assert new.get("parent_id") == old.get("parent_id")
        a, b = server._bbox(old), server._bbox(new)
        assert b == pytest.approx((a[0] + dx, a[1] + dy, a[2] + dx, a[3] + dy), abs=1e-4)


def test_single_shape_copy_and_remove_do_not_leave_dangling_links():
    server.silhouette_new_design("copy-tag")
    server.silhouette_add_box_template("copy-tag", template="gift-tag", dashed_score=False)
    original = server.silhouette_get_design("copy-tag")
    root = next(s for s in original["shapes"] if "parent_id" not in s)
    child = next(s for s in original["shapes"] if "parent_id" in s)
    copy_id = server.silhouette_duplicate_shape("copy-tag", child["id"], dx_mm=100)["created_ids"][0]
    assert "parent_id" not in next(s for s in server.silhouette_get_design("copy-tag")["shapes"] if s["id"] == copy_id)
    server.silhouette_remove_shape("copy-tag", root["id"])
    assert all(s.get("parent_id") != root["id"] for s in server.silhouette_get_design("copy-tag")["shapes"])


def _doc():
    return {
        "name": "schema", "width_mm": 100, "height_mm": 100, "cut_margin_mm": 5,
        "next_id": 3, "revision": 1,
        "shapes": [
            {"id": 1, "label": "outline", "kind": "poly", "closed": True, "layer": "CUT",
             "points": [[0, 0], [20, 0], [20, 20], [0, 20]]},
            {"id": 2, "label": "hole", "kind": "circle", "layer": "CUT",
             "cx": 10, "cy": 10, "r": 2, "parent_id": 1},
        ],
    }


@pytest.mark.parametrize("mutation", [
    lambda d: d.update(width_mm=6000),
    lambda d: d.update(cut_margin_mm=50),
    lambda d: d.update(next_id=2),
    lambda d: d["shapes"][1].update(id=1),
    lambda d: d["shapes"][0].pop("label"),
    lambda d: d["shapes"][0].pop("closed"),
    lambda d: d["shapes"][0].update(points=[[0, 0]]),
    lambda d: d["shapes"][0].update(layer=100),
    lambda d: d["shapes"][1].update(parent_id=999),
    lambda d: d["shapes"][0].update(parent_id=2),
    lambda d: d["shapes"][0].update(points=[[float("nan"), 0], [1, 1], [2, 2]]),
])
def test_invalid_schema_records(mutation):
    pristine = _doc()
    assert _validate_design_dict(copy.deepcopy(pristine)) == pristine
    broken = copy.deepcopy(pristine)
    mutation(broken)
    with pytest.raises(ValueError, match="Corrupted design"):
        _validate_design_dict(broken)


def test_schema_recovers_duplicate_ids_from_backup():
    server.silhouette_new_design("schema")
    server.silhouette_add_rectangle("schema", 10, 10, 20, 20)
    original = server.silhouette_get_design("schema")
    broken = copy.deepcopy(original)
    broken["shapes"].append(copy.deepcopy(broken["shapes"][0]))
    _design_path("schema").write_text(json.dumps(broken), encoding="utf-8")
    assert server.silhouette_get_design("schema") == original


def test_svg_uses_same_validated_snapshot(tmp_path, monkeypatch):
    path = tmp_path / "snapshot.svg"
    path.write_text('<svg xmlns="http://www.w3.org/2000/svg"><rect width="10" height="20"/></svg>',
                    encoding="utf-8")
    original_validator = import_service._validate_svg_file

    def validate_and_replace(file):
        validated = original_validator(file)
        file.write_text('<svg xmlns="http://www.w3.org/2000/svg"><script/></svg>', encoding="utf-8")
        return validated

    monkeypatch.setattr(import_service, "_validate_svg_file", validate_and_replace)
    server.silhouette_new_design("svg-snapshot")
    result = server.silhouette_import_svg("svg-snapshot", str(path))
    assert result["paths_added"] == 1


def test_svg_read_budget_is_authoritative(tmp_path, monkeypatch):
    path = tmp_path / "large.svg"
    path.write_text('<svg xmlns="http://www.w3.org/2000/svg">' + " " * 200 + "</svg>", encoding="utf-8")
    monkeypatch.setattr(settings, "MAX_SVG_BYTES", 64)
    with pytest.raises(ValueError, match="larger than"):
        import_service._validate_svg_file(path)
