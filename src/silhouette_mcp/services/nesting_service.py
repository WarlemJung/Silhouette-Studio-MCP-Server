"""2D nesting orchestration service coordinating domain packing and persistence."""

from __future__ import annotations

from copy import deepcopy
from typing import Any

from ..core.exceptions import SilhouetteValueError
from ..core.nesting import (
    NestingConfig,
    _maxrects_subtract,
    apply_placement_to_shape,
    build_composite_candidates,
    boxes_overlap,
    compute_nesting_metrics,
    compute_regmark_obstacles,
    compute_unselected_obstacles,
    extract_root_decisions,
    generate_rotation_angles,
    pack_candidates_maxrects,
    min_clearance_between_boxes,
    validate_placements_in_bounds,
)
from ..core.models import _bbox, _union_bbox
from ..core.validators import _int, _num, _r4
from ..persistence.repository import load_design, save_design
from ..persistence.storage import _LOCK


def nest_shapes(
    design: str,
    shape_ids: list[int] | None = None,
    spacing_mm: float = 3.0,
    margin_mm: float = -1.0,
    allow_rotation: bool = True,
    rotation_step_deg: float = 90.0,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Validate nesting parameters, run MaxRects packing via core.nesting, and optionally persist updates."""
    _num(spacing_mm=spacing_mm, margin_mm=margin_mm, rotation_step_deg=rotation_step_deg)
    if spacing_mm < 0:
        raise SilhouetteValueError("spacing_mm must be >= 0")
    if rotation_step_deg < 1.0 or rotation_step_deg > 180.0:
        raise SilhouetteValueError("rotation_step_deg must be between 1.0 and 180.0")
    if shape_ids is not None:
        if not isinstance(shape_ids, list) or not shape_ids:
            raise SilhouetteValueError("shape_ids must be a non-empty list of integers when provided")
        for idx, sid in enumerate(shape_ids):
            _int(**{f"shape_ids[{idx}]": sid})
        if len(set(shape_ids)) != len(shape_ids):
            raise SilhouetteValueError("shape_ids cannot contain duplicate ids")

    with _LOCK:
        doc = load_design(design)
        width, height = float(doc["width_mm"]), float(doc["height_mm"])
        eff_margin = float(doc["cut_margin_mm"]) if margin_mm < 0 else float(margin_mm)
        if eff_margin < 0 or eff_margin * 2 >= min(width, height):
            raise SilhouetteValueError("margin_mm must be >= 0 and smaller than half of the page")

        cfg = NestingConfig(
            sheet_x0=eff_margin,
            sheet_y0=eff_margin,
            sheet_x1=width - eff_margin,
            sheet_y1=height - eff_margin,
            spacing_mm=float(spacing_mm),
            rotation_step_deg=float(rotation_step_deg),
            allow_rotation=bool(allow_rotation),
            preserve_regmarks=True,
            dry_run=bool(dry_run),
        )

        by_id = {s["id"]: s for s in doc["shapes"]}
        if shape_ids is not None:
            missing = [sid for sid in shape_ids if sid not in by_id]
            if missing:
                raise SilhouetteValueError(f"Unknown shape_id(s): {', '.join(str(m) for m in missing)}")
            selected_set = set(shape_ids)
            # Explicit parent links represent indivisible pieces. Expand in
            # both directions, including transitive children; geometric
            # inference remains limited to selected shapes.
            explicit_roots: dict[int, int] = {}
            for sid in by_id:
                cur = sid
                while cur not in explicit_roots and "parent_id" in by_id[cur]:
                    cur = by_id[cur]["parent_id"]
                explicit_roots[sid] = explicit_roots.get(cur, cur)
            selected_roots = {explicit_roots[sid] for sid in selected_set}
            selected_set = {sid for sid, root in explicit_roots.items() if root in selected_roots}
        else:
            selected_set = {s["id"] for s in doc["shapes"] if s.get("layer", "CUT") != "REGMARK"}

        targets = [s for s in doc["shapes"] if s["id"] in selected_set]
        if not targets:
            raise SilhouetteValueError("No shapes selected to nest")

        angles = generate_rotation_angles(cfg.allow_rotation, cfg.rotation_step_deg)
        candidates = build_composite_candidates(targets)
        remaining = selected_set.copy()
        # Unplaced pieces stay at their ORIGINAL coordinates. Repack with
        # those pieces as fixed obstacles until no newly unplaced piece
        # remains. Each iteration removes at least one complete candidate.
        while True:
            free_rects = [(0.0, 0.0, cfg.usable_width, cfg.usable_height)]
            reg_obstacles, regmarks_avoided = compute_regmark_obstacles(
                doc["shapes"], remaining, cfg.sheet_x0, cfg.sheet_y0, cfg.spacing_mm,
            )
            unselected_obstacles, unselected_avoided = compute_unselected_obstacles(
                doc["shapes"], remaining, cfg.sheet_x0, cfg.sheet_y0, cfg.spacing_mm,
            )
            for obs in reg_obstacles + unselected_obstacles:
                free_rects = _maxrects_subtract(free_rects, obs)
            decisions, newly_unplaced = pack_candidates_maxrects(
                candidates, free_rects, cfg.sheet_x0, cfg.sheet_y0, cfg.spacing_mm, angles,
            )
            if not newly_unplaced:
                break
            remaining.difference_update(newly_unplaced)
            candidates = [c for c in candidates if c.shape_id in remaining]
            if not remaining:
                decisions = []
                break

        unplaced_ids = [s["id"] for s in targets if s["id"] not in remaining]
        # Warnings describe the final fixed set even when no candidate fit.
        regmarks_avoided = sum(s.get("layer") == "REGMARK" and s["id"] not in remaining for s in doc["shapes"])
        unselected_avoided = sum(s.get("layer") != "REGMARK" and s["id"] not in remaining for s in doc["shapes"])
        # Validate the exact rounded geometry before any disk mutation. Group
        # members may overlap by design, but distinct pieces and fixed shapes
        # must not. Already-overlapping fixed shapes are not modified.
        proposed = {dec.shape_id: deepcopy(by_id[dec.shape_id]) for dec in decisions}
        for dec in decisions:
            apply_placement_to_shape(proposed[dec.shape_id], dec)
        moved_boxes = []
        for cand in candidates:
            group = [proposed[s["id"]] for s in [cand.shape, *cand.children]]
            bbox = _union_bbox(group)
            assert bbox is not None
            moved_boxes.append(bbox)
        if not validate_placements_in_bounds(moved_boxes, cfg.sheet_bounds, cfg.spacing_mm, eps=1e-3):
            raise SilhouetteValueError("Nesting produced an invalid placement; design was not changed")
        for fixed in doc["shapes"]:
            if fixed["id"] in remaining:
                continue
            fixed_bbox = _bbox(fixed)
            gap = max(1.0, cfg.spacing_mm) if fixed.get("layer") == "REGMARK" else cfg.spacing_mm
            if any(
                boxes_overlap(box, fixed_bbox, eps=1e-3)
                or min_clearance_between_boxes(box, fixed_bbox) < gap - 1e-3
                for box in moved_boxes
            ):
                raise SilhouetteValueError("Nesting placement conflicts with a fixed shape; design was not changed")
        if not cfg.dry_run and decisions:
            doc["shapes"] = [proposed.get(s["id"], s) for s in doc["shapes"]]
            save_design(doc)

        root_decisions = extract_root_decisions(decisions)
        metrics = compute_nesting_metrics(cfg.usable_width, cfg.usable_height, root_decisions)
        placed_ids = [dec.shape_id for dec in decisions]
        placements = [
            {
                "shape_id": dec.shape_id,
                "label": dec.label,
                "rotation_deg": dec.rotation_deg,
                "bbox_mm": _r4(dec.bbox_mm),
            }
            for dec in decisions
        ]

        warnings: list[str] = []
        if unplaced_ids:
            warnings.append(f"{len(unplaced_ids)} shape(s) could not be placed safely; original coordinates retained")
        if regmarks_avoided:
            warnings.append(f"Reserved clearance around {regmarks_avoided} REGMARK shape(s)")
        if unselected_avoided:
            warnings.append(f"Reserved clearance around {unselected_avoided} unselected shape(s)")

        return {
            "design": doc["name"],
            "placed_count": len(placed_ids),
            "unplaced_count": len(unplaced_ids),
            "placed_ids": placed_ids,
            "unplaced_ids": unplaced_ids,
            "placements": placements,
            "usable_area_bbox_mm": _r4(cfg.sheet_bounds),
            "usable_area_mm2": metrics.usable_area_mm2,
            "occupied_bbox_area_mm2": metrics.occupied_bbox_area_mm2,
            "occupied_shape_area_mm2": metrics.occupied_shape_area_mm2,
            "bounding_envelope_mm": metrics.bounding_envelope_mm,
            "utilization_pct": metrics.utilization_pct,
            "true_area_utilization_pct": metrics.true_area_utilization_pct,
            "dry_run": cfg.dry_run,
            "warnings": warnings,
        }

