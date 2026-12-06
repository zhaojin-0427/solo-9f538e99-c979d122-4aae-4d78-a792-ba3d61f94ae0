"""Application services: order planning, actual reports and next-order derivation."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from typing import Any

from . import geometry, installation, repository
from .schemas import ActualReportIn, DeriveNextIn, InstallationVerifyIn, OrderCreate, RemeasureIn


class ConflictError(Exception):
    """State conflict (e.g. deriving before the parent has been reported)."""


class NotFoundError(Exception):
    pass


class ValidationError(Exception):
    pass


def points_from_payload(points: list[Any]) -> list[dict[str, float]]:
    return [
        {"y_mm": float(p.y_mm), "left_x_mm": float(p.left_x_mm), "right_x_mm": float(p.right_x_mm)}
        for p in points
    ]


def create_order_from_payload(
    conn: sqlite3.Connection, payload: OrderCreate
) -> dict[str, Any]:
    points = points_from_payload(payload.points)
    plan = geometry.plan_cuts(
        points,
        width_mm=payload.raw_width_mm,
        depth_mm=payload.raw_depth_mm,
        gap_min_mm=payload.gap_min_mm,
        gap_max_mm=payload.gap_max_mm,
    )
    lot_id = None
    if payload.lot_code:
        lot = conn.execute(
            "SELECT * FROM material_lots WHERE code = ?", (payload.lot_code,)
        ).fetchone()
        if lot is None:
            raise ValidationError(f"毛料编号 {payload.lot_code} 不存在。")
        if abs(lot["width_mm"] - payload.raw_width_mm) > 1e-6 or abs(
            lot["depth_mm"] - payload.raw_depth_mm
        ) > 1e-6:
            raise ValidationError(
                f"毛料 {payload.lot_code} 规格 {lot['width_mm']:g}×{lot['depth_mm']:g} "
                f"与录入尺寸 {payload.raw_width_mm:g}×{payload.raw_depth_mm:g} 不一致（非同规格）。"
            )
        lot_id = lot["id"]
    order = repository.create_order(
        conn,
        raw_width_mm=payload.raw_width_mm,
        raw_depth_mm=payload.raw_depth_mm,
        gap_min_mm=payload.gap_min_mm,
        gap_max_mm=payload.gap_max_mm,
        points=points,
        plan=plan,
        source="direct",
        strategy="manual",
        switched_material=False,
        material_lot_id=lot_id,
        note=payload.note,
    )
    conn.commit()
    return order


def remeasure(conn: sqlite3.Connection, order_id: int, payload: RemeasureIn) -> dict[str, Any]:
    order = repository.get_order(conn, order_id)
    if order is None:
        raise NotFoundError(f"裁单 #{order_id} 不存在。")
    points = points_from_payload(payload.points)
    version = repository.add_measurement_version(
        conn, order_id, points, source="remeasure", note=payload.note
    )
    conn.commit()
    return {
        "order_id": order_id,
        "code": order["code"],
        "new_version": version,
        "points": points,
    }


def submit_actual_report(
    conn: sqlite3.Connection, order_id: int, payload: ActualReportIn
) -> dict[str, Any]:
    order = repository.get_order(conn, order_id)
    if order is None:
        raise NotFoundError(f"裁单 #{order_id} 不存在。")

    existing = repository.get_actual_report_row(conn, order_id)
    if existing is not None:
        # 同单重报只记一次：原样返回首条实裁记录，并记一条重放事件。
        # 但补测照常入账——若重报携带了新测点，仍生成新的测量版本（实裁记录保持唯一）。
        submitted = payload.model_dump(mode="json")
        h = _hash_payload(submitted)
        repository.log_replay(conn, order_id, h)
        new_version = None
        if payload.measurements:
            points = points_from_payload(payload.measurements)
            new_version = repository.add_measurement_version(
                conn,
                order_id,
                points,
                source="report",
                note=payload.note or "重报实裁时附带的补测（实裁记录沿用首条）",
            )
        conn.commit()
        order_after = repository.get_order(conn, order_id)
        return {
            "replayed": True,
            "report": existing,
            "order_code": order["code"],
            "new_measurement_version": new_version,
            "latest_points": order_after["measurements"]["points"],
        }

    raw_payload = payload.model_dump(mode="json")
    normalized = geometry.normalize_actual_cuts(
        left=raw_payload["left_cut"],
        right=raw_payload["right_cut"],
        width_mm=order["raw_width_mm"],
        depth_mm=order["raw_depth_mm"],
    )
    report_hash = _hash_payload(raw_payload)
    try:
        report = repository.create_actual_report(
            conn,
            order_id,
            payload=raw_payload,
            normalized=normalized,
            report_hash=report_hash,
            reporter=payload.reporter,
            note=payload.note,
        )
    except sqlite3.IntegrityError:
        # Concurrent/racing duplicate submission: the unique constraint on
        # actual_reports.order_id guarantees the order is recorded once.
        conn.rollback()
        existing = repository.get_actual_report_row(conn, order_id)
        if existing is not None:
            return {"replayed": True, "report": existing, "order_code": order["code"]}
        raise

    new_version = None
    if payload.measurements:
        points = points_from_payload(payload.measurements)
        new_version = repository.add_measurement_version(
            conn,
            order_id,
            points,
            source="report",
            note=payload.note or "实裁回报附带现场改测",
        )
    conn.commit()
    order_after = repository.get_order(conn, order_id)
    return {
        "replayed": False,
        "report": report,
        "order_code": order["code"],
        "new_measurement_version": new_version,
        "latest_points": order_after["measurements"]["points"],
    }


def get_report(conn: sqlite3.Connection, order_id: int) -> dict[str, Any]:
    order = repository.get_order(conn, order_id)
    if order is None:
        raise NotFoundError(f"裁单 #{order_id} 不存在。")
    report = repository.get_actual_report_row(conn, order_id)
    if report is None:
        raise NotFoundError(f"裁单 {order['code']} 尚未回报实裁边线。")
    return {"order_code": order["code"], "report": report}


def derive_next_order(
    conn: sqlite3.Connection, order_id: int, payload: DeriveNextIn
) -> dict[str, Any]:
    parent = repository.get_order(conn, order_id)
    if parent is None:
        raise NotFoundError(f"原单 #{order_id} 不存在。")
    report = repository.get_actual_report_row(conn, order_id)
    if report is None:
        raise ConflictError(
            f"原单 {parent['code']} 尚未回报实裁边线；按流程需先凭单报实裁，才能按剩余石料出下一单。"
        )

    points = parent["measurements"]["points"]
    if not points:
        raise ConflictError(f"原单 {parent['code']} 没有可用测点。")

    gmin = payload.gap_min_mm if payload.gap_min_mm is not None else parent["gap_min_mm"]
    gmax = payload.gap_max_mm if payload.gap_max_mm is not None else parent["gap_max_mm"]
    width = parent["raw_width_mm"]
    depth = parent["raw_depth_mm"]
    old_piece = report["actual_lines"]["old_piece"]

    plan_remnant = geometry.plan_cuts(
        points, width, depth, gmin, gmax, old_piece=old_piece
    )
    plan_new = geometry.plan_cuts(points, width, depth, gmin, gmax, old_piece=None)
    comparison = geometry.compare_seam(plan_remnant, plan_new)
    strategy = payload.strategy

    chosen: str  # 'remnant' | 'new_slab'
    decision_reason: str
    if strategy == "remnant":
        chosen = "remnant"
        decision_reason = "按策略强制修切旧料（原单实裁两刀之间的中件）。"
    elif strategy == "new_slab":
        chosen = "new_slab"
        decision_reason = "按策略强制更换一块同规格新毛料。"
    elif strategy == "narrowest":
        if comparison["narrower"] == "new_slab":
            chosen = "new_slab"
            decision_reason = (
                f"两版对比：旧料最优最大缝 {comparison['remnant_max_gap_mm']}mm，"
                f"同规格新毛料 {comparison['new_slab_max_gap_mm']}mm；"
                "新毛料可做出更窄的缝，故换料。"
            )
        else:
            chosen = "remnant"
            if comparison["narrower"] == "remnant":
                decision_reason = (
                    f"两版对比：旧料最优最大缝 {comparison['remnant_max_gap_mm']}mm "
                    f"不宽于新毛料 {comparison['new_slab_max_gap_mm']}mm，优先修切旧料。"
                )
            elif comparison["narrower"] == "tie":
                decision_reason = (
                    f"两版留缝水平相当（最大缝约 {comparison['remnant_max_gap_mm']}mm，"
                    f"差异 ≤ {comparison['tie_tolerance_mm']}mm），按优先级修切旧料。"
                )
            else:
                decision_reason = "旧料与新毛料均无可行裁法，仍按旧料建单并附原因。"
    else:  # remnant_first
        if plan_remnant["feasible"]:
            chosen = "remnant"
            decision_reason = (
                "优先修切旧料：原单实裁中件在最新测量下可满足全部测点留缝要求"
                f"（最优最大缝 {plan_remnant['max_gap_mm']}mm），无需换料。"
            )
        elif plan_new["feasible"]:
            chosen = "new_slab"
            top_reason = plan_remnant["reasons"][0] if plan_remnant["reasons"] else "旧料无可行裁法"
            decision_reason = (
                f"旧料修切不可行：{top_reason} 改用一块同规格（{width:g}×{depth:g}mm）"
                f"新毛料后可裁（最优最大缝 {plan_new['max_gap_mm']}mm）。"
            )
        else:
            chosen = "remnant"
            decision_reason = "旧料与同规格新毛料均无可行裁法，建单并记录双方原因。"

    if chosen == "remnant":
        plan = plan_remnant
        source = "derived_remnant"
        switched = False
        lot_id = None
    else:
        plan = plan_new
        source = "derived_new_slab"
        switched = True
        lot = repository.allocate_matching_lot(conn, width, depth)
        lot_id = lot["id"]
        plan.setdefault("diagnostics", {})["allocated_lot"] = {
            "id": lot["id"],
            "code": lot["code"],
            "width_mm": lot["width_mm"],
            "depth_mm": lot["depth_mm"],
        }

    chain_root = parent["chain_root_id"] or parent["id"]
    child = repository.create_order(
        conn,
        raw_width_mm=width,
        raw_depth_mm=depth,
        gap_min_mm=gmin,
        gap_max_mm=gmax,
        points=points,
        plan=plan,
        source=source,
        strategy=strategy,
        switched_material=switched,
        parent_id=parent["id"],
        chain_root_id=chain_root,
        material_lot_id=lot_id,
        note=payload.note or decision_reason,
        initial_source="derived_from_latest_measurements",
    )
    repository.add_event(
        conn,
        parent["id"],
        "next_order_derived",
        {
            "child_id": child["id"],
            "child_code": child["code"],
            "strategy": strategy,
            "chosen": chosen,
            "switched_material": switched,
            "decision_reason": decision_reason,
            "comparison": comparison,
        },
    )
    repository.add_event(
        conn,
        child["id"],
        "derived_from_parent",
        {"parent_id": parent["id"], "parent_code": parent["code"], "strategy": strategy,
         "chosen": chosen, "switched_material": switched},
    )
    conn.commit()
    return {
        "child": child,
        "parent_code": parent["code"],
        "strategy": strategy,
        "chosen": chosen,
        "switched_material": switched,
        "decision_reason": decision_reason,
        "comparison": comparison,
        "remnant_plan_summary": _plan_summary(plan_remnant),
        "new_slab_plan_summary": _plan_summary(plan_new),
    }


def _plan_summary(plan: dict[str, Any]) -> dict[str, Any]:
    return {
        "feasible": plan["feasible"],
        "max_gap_mm": plan["max_gap_mm"],
        "min_gap_mm": plan["min_gap_mm"],
        "mean_abs_gap_mm": plan["mean_abs_gap_mm"],
        "reasons": plan["reasons"],
        "cuts": plan.get("cuts"),
    }


# ---------------------------------------------------------------------------
# Installation verification & certificates
# ---------------------------------------------------------------------------


def _build_verification(
    conn: sqlite3.Connection, order_id: int, payload: InstallationVerifyIn
) -> dict[str, Any]:
    order = repository.get_order(conn, order_id)
    if order is None:
        raise NotFoundError(f"裁单 #{order_id} 不存在。")

    report = repository.get_actual_report_row(conn, order_id)
    old_piece = report["actual_lines"]["old_piece"] if report is not None else None
    points = order["measurements"]["points"]
    version = int(order["latest_version"])

    verification = installation.verify_installation(
        order=order,
        points=points,
        measurement_version=version,
        old_piece=old_piece,
        left_limit=float(payload.left_limit_mm_per_mm),
        right_limit=float(payload.right_limit_mm_per_mm),
    )
    # Surface the current certificate state so a version change is obvious.
    cert = repository.get_certificate_row(conn, order_id)
    if cert is not None:
        verification["certificate_state"] = {
            "code": cert["code"],
            "status": cert["status"],
            "measurement_version": cert["measurement_version"],
            "recheck_reason": cert["recheck_reason"],
        }
        if cert["status"] == "needs_recheck":
            verification["measurement_changed_hint"] = (
                f"测量已换版（本单最新第 {version} 版），原凭证 {cert['code']} "
                "已标记为待重核；请重新核验通过后再签发。"
            )
    return verification


def verify_installation(
    conn: sqlite3.Connection, order_id: int, payload: InstallationVerifyIn
) -> dict[str, Any]:
    """Dry-run verification: no certificate is written, nothing is withheld silently."""
    return _build_verification(conn, order_id, payload)


def issue_installation_certificate(
    conn: sqlite3.Connection, order_id: int, payload: InstallationVerifyIn
) -> dict[str, Any]:
    """Issue (or re-issue after recheck) the installation certificate."""
    order = repository.get_order(conn, order_id)
    if order is None:
        raise NotFoundError(f"裁单 #{order_id} 不存在。")

    verification = _build_verification(conn, order_id, payload)
    if not verification["installable"]:
        repository.log_certificate_attempt(conn, order_id, verification)
        conn.commit()
        reasons = [b["message"] for b in verification["blockers"]]
        for side in ("left", "right"):
            side_result = verification["sides"].get(side)
            if side_result is None:
                continue
            for row in side_result["measured_violations"]:
                reasons.append(
                    f"{'左侧' if side == 'left' else '右侧'}测点 y={row['y_mm']}mm 实测留缝 "
                    f"{row['gap_mm']}mm 超出允许范围（{verification['seam_requirement_mm']['min']}~"
                    f"{verification['seam_requirement_mm']['max']}mm）。"
                )
            for interval in side_result["risk_intervals"]:
                reasons.append(interval["message"])
        raise ConflictError(
            "暂缓安装：核验未通过，两侧全深无法保证留缝合格。"
            + "；".join(reasons)
            + " 请按 remeasure_advice 的深度段补测后重新核验（补测照常入账）。"
        )

    existing = repository.get_certificate_row(conn, order_id)
    replayed = False
    if (
        existing is not None
        and existing["status"] == "issued"
        and int(existing["measurement_version"]) == int(verification["measurement_version"])
        and abs(float(existing["left_limit_mm_per_mm"])
                - float(payload.left_limit_mm_per_mm)) < 1e-9
        and abs(float(existing["right_limit_mm_per_mm"])
                - float(payload.right_limit_mm_per_mm)) < 1e-9
    ):
        # Idempotent re-submission with identical evidence: keep the first issue.
        repository.add_event(
            conn, order_id, "certificate_issue_replay",
            {"certificate_code": existing["code"], "measurement_version": existing["measurement_version"]},
        )
        conn.commit()
        replayed = True
        cert = existing
    else:
        cert, re_issued = repository.upsert_certificate(
            conn,
            order_id,
            measurement_version=verification["measurement_version"],
            left_limit=payload.left_limit_mm_per_mm,
            right_limit=payload.right_limit_mm_per_mm,
            verification=verification,
            reporter=payload.reporter,
            note=payload.note,
        )
        conn.commit()
        replayed = False

    return {
        "replayed": replayed,
        "re_issued": not replayed and existing is not None,
        "certificate": cert,
        "verification": verification,
    }


def get_certificate(conn: sqlite3.Connection, order_id: int) -> dict[str, Any]:
    order = repository.get_order(conn, order_id)
    if order is None:
        raise NotFoundError(f"裁单 #{order_id} 不存在。")
    cert = repository.get_certificate_row(conn, order_id)
    if cert is None:
        raise NotFoundError(
            f"裁单 {order['code']} 尚未签发安装凭证；先调用安装核验接口，通过后再签发。"
        )
    latest_version = int(order["latest_version"])
    response: dict[str, Any] = {"certificate": cert}
    if cert["status"] == "needs_recheck" or int(cert["measurement_version"]) != latest_version:
        response["recheck_hint"] = (
            f"凭证 {cert['code']} 签发依据为第 {cert['measurement_version']} 版测量，"
            f"当前最新为第 {latest_version} 版；凭证已标记为待重核（状态 {cert['status']}），"
            "请按最新测量与横移上限重新核验并签发后再安装。"
        )
    return response


def _hash_payload(payload: dict[str, Any]) -> str:
    blob = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]
