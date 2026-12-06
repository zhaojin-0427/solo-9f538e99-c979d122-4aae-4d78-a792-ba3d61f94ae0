"""Repository functions over the SQLite schema."""

from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import datetime, timezone
from typing import Any

from .db import _now


def now_iso() -> str:
    return _now()


def _order_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    d = dict(row)
    d["plan"] = json.loads(d.pop("plan_json"))
    for key in ("parent_id", "chain_root_id", "material_lot_id"):
        d[key] = d.get(key)
    d["switched_material"] = bool(d.get("switched_material"))
    return d


def _point_rows(conn: sqlite3.Connection, version_id: int) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT seq, y_mm, left_x_mm, right_x_mm FROM measurement_points"
        " WHERE version_id = ? ORDER BY seq",
        (version_id,),
    ).fetchall()
    return [
        {
            "seq": r["seq"],
            "y_mm": r["y_mm"],
            "left_x_mm": r["left_x_mm"],
            "right_x_mm": r["right_x_mm"],
        }
        for r in rows
    ]


def latest_version_row(conn: sqlite3.Connection, order_id: int) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM measurement_versions WHERE order_id = ? ORDER BY version DESC LIMIT 1",
        (order_id,),
    ).fetchone()


def latest_points(conn: sqlite3.Connection, order_id: int) -> list[dict[str, Any]]:
    v = latest_version_row(conn, order_id)
    if v is None:
        return []
    return _point_rows(conn, v["id"])


def add_measurement_version(
    conn: sqlite3.Connection,
    order_id: int,
    points: list[dict[str, float]],
    source: str,
    note: str | None = None,
) -> int:
    cur = conn.execute(
        "SELECT COALESCE(MAX(version), 0) AS v FROM measurement_versions WHERE order_id = ?",
        (order_id,),
    )
    version = int(cur.fetchone()["v"]) + 1
    ts = now_iso()
    vcur = conn.execute(
        "INSERT INTO measurement_versions(order_id, version, source, note, created_at)"
        " VALUES (?, ?, ?, ?, ?)",
        (order_id, version, source, note, ts),
    )
    version_id = vcur.lastrowid
    for i, p in enumerate(points, start=1):
        conn.execute(
            "INSERT INTO measurement_points(version_id, order_id, seq, y_mm, left_x_mm, right_x_mm)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (
                version_id,
                order_id,
                i,
                float(p["y_mm"]),
                float(p["left_x_mm"]),
                float(p["right_x_mm"]),
            ),
        )
    conn.execute(
        "UPDATE orders SET latest_version = ?, updated_at = ? WHERE id = ?",
        (version, ts, order_id),
    )
    add_event(conn, order_id, "measurement_version", {"version": version, "source": source,
                                                       "point_count": len(points), "note": note})
    return version


def add_event(
    conn: sqlite3.Connection, order_id: int, event_type: str, detail: dict[str, Any] | None = None
) -> None:
    conn.execute(
        "INSERT INTO order_events(order_id, event_type, detail_json, created_at)"
        " VALUES (?, ?, ?, ?)",
        (order_id, event_type, json.dumps(detail or {}, ensure_ascii=False), now_iso()),
    )


def create_order(
    conn: sqlite3.Connection,
    *,
    raw_width_mm: float,
    raw_depth_mm: float,
    gap_min_mm: float,
    gap_max_mm: float,
    points: list[dict[str, float]],
    plan: dict[str, Any],
    source: str = "direct",
    strategy: str | None = None,
    switched_material: bool = False,
    parent_id: int | None = None,
    chain_root_id: int | None = None,
    material_lot_id: int | None = None,
    note: str | None = None,
    initial_source: str = "initial",
) -> dict[str, Any]:
    ts = now_iso()
    status = "planned" if plan.get("feasible") else "infeasible"
    cur = conn.execute(
        "INSERT INTO orders(code, parent_id, chain_root_id, status, source, strategy,"
        " switched_material, raw_width_mm, raw_depth_mm, gap_min_mm, gap_max_mm,"
        " material_lot_id, plan_json, latest_version, note, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?)",
        (
            f"PENDING-{uuid.uuid4().hex[:10]}",
            parent_id,
            chain_root_id,
            status,
            source,
            strategy,
            1 if switched_material else 0,
            float(raw_width_mm),
            float(raw_depth_mm),
            float(gap_min_mm),
            float(gap_max_mm),
            material_lot_id,
            json.dumps(plan, ensure_ascii=False),
            note,
            ts,
            ts,
        ),
    )
    order_id = int(cur.lastrowid)
    day = datetime.now(timezone.utc).strftime("%Y%m%d")
    code = f"CD-{day}-{order_id:04d}"
    conn.execute("UPDATE orders SET code = ? WHERE id = ?", (code, order_id))

    vcur = conn.execute(
        "INSERT INTO measurement_versions(order_id, version, source, note, created_at)"
        " VALUES (?, 1, ?, ?, ?)",
        (order_id, initial_source, "下单录入测点" if initial_source == "initial" else initial_source, ts),
    )
    version_id = int(vcur.lastrowid)
    for i, p in enumerate(points, start=1):
        conn.execute(
            "INSERT INTO measurement_points(version_id, order_id, seq, y_mm, left_x_mm, right_x_mm)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (
                version_id,
                order_id,
                i,
                float(p["y_mm"]),
                float(p["left_x_mm"]),
                float(p["right_x_mm"]),
            ),
        )
    add_event(
        conn,
        order_id,
        "order_created",
        {
            "code": code,
            "source": source,
            "strategy": strategy,
            "feasible": bool(plan.get("feasible")),
            "switched_material": switched_material,
            "parent_id": parent_id,
            "point_count": len(points),
        },
    )
    return get_order(conn, order_id)  # type: ignore[return-value]


def get_order(conn: sqlite3.Connection, order_ref: int | str) -> dict[str, Any] | None:
    if isinstance(order_ref, int) or str(order_ref).isdigit():
        row = conn.execute("SELECT * FROM orders WHERE id = ?", (int(order_ref),)).fetchone()
    else:
        row = conn.execute("SELECT * FROM orders WHERE code = ?", (str(order_ref),)).fetchone()
    if row is None:
        return None
    order = _order_to_dict(row)
    order["measurements"] = {
        "latest_version": order["latest_version"],
        "points": latest_points(conn, order["id"]),
    }
    report = get_actual_report_row(conn, order["id"])
    order["actual_report"] = report
    lot = conn.execute(
        "SELECT * FROM material_lots WHERE id = ?", (order.get("material_lot_id"),)
    ).fetchone()
    order["material_lot"] = dict(lot) if lot else None
    return order


def list_orders(
    conn: sqlite3.Connection,
    status: str | None = None,
    parent_id: int | None = None,
    limit: int = 100,
) -> list[dict[str, Any]]:
    sql = "SELECT * FROM orders WHERE 1=1"
    args: list[Any] = []
    if status:
        sql += " AND status = ?"
        args.append(status)
    if parent_id is not None:
        sql += " AND parent_id = ?"
        args.append(parent_id)
    sql += " ORDER BY id DESC LIMIT ?"
    args.append(limit)
    rows = conn.execute(sql, args).fetchall()
    out = []
    for r in rows:
        d = _order_to_dict(r)
        d["point_count"] = conn.execute(
            "SELECT COUNT(*) AS c FROM measurement_points WHERE order_id = ?"
            " AND version_id = (SELECT id FROM measurement_versions WHERE order_id = ?"
            " ORDER BY version DESC LIMIT 1)",
            (d["id"], d["id"]),
        ).fetchone()["c"]
        d["has_actual_report"] = conn.execute(
            "SELECT 1 FROM actual_reports WHERE order_id = ?", (d["id"],)
        ).fetchone() is not None
        out.append(d)
    return out


def get_actual_report_row(conn: sqlite3.Connection, order_id: int) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT * FROM actual_reports WHERE order_id = ?", (order_id,)
    ).fetchone()
    if row is None:
        return None
    d = dict(row)
    d["payload"] = json.loads(d.pop("payload_json"))
    d["actual_lines"] = json.loads(d.pop("actual_lines_json"))
    d["remnant"] = json.loads(d.pop("remnant_json"))
    return d


def create_actual_report(
    conn: sqlite3.Connection,
    order_id: int,
    *,
    payload: dict[str, Any],
    normalized: dict[str, Any],
    report_hash: str,
    reporter: str | None,
    note: str | None,
) -> dict[str, Any]:
    ts = now_iso()
    cur = conn.execute(
        "INSERT INTO actual_reports(order_id, reporter, note, payload_json, actual_lines_json,"
        " remnant_json, report_hash, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            order_id,
            reporter,
            note,
            json.dumps(payload, ensure_ascii=False),
            json.dumps({k: v for k, v in normalized.items() if k != "remnant"}, ensure_ascii=False),
            json.dumps(normalized["remnant"], ensure_ascii=False),
            report_hash,
            ts,
        ),
    )
    report_id = int(cur.lastrowid)
    conn.execute(
        "UPDATE orders SET status = 'reported', updated_at = ? WHERE id = ?", (ts, order_id)
    )
    add_event(
        conn,
        order_id,
        "actual_reported",
        {"report_id": report_id, "reporter": reporter, "hash": report_hash},
    )
    return get_actual_report_row(conn, order_id)  # type: ignore[return-value]


def log_replay(conn: sqlite3.Connection, order_id: int, report_hash: str) -> None:
    add_event(conn, order_id, "actual_report_replay", {"hash": report_hash})


def list_events(conn: sqlite3.Connection, order_id: int) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT id, event_type, detail_json, created_at FROM order_events"
        " WHERE order_id = ? ORDER BY id",
        (order_id,),
    ).fetchall()
    return [
        {
            "id": r["id"],
            "event_type": r["event_type"],
            "detail": json.loads(r["detail_json"] or "{}"),
            "created_at": r["created_at"],
        }
        for r in rows
    ]


# ---------------------------------------------------------------------------
# Material lots
# ---------------------------------------------------------------------------


def list_materials(conn: sqlite3.Connection, status: str | None = None) -> list[dict[str, Any]]:
    sql = "SELECT * FROM material_lots WHERE 1=1"
    args: list[Any] = []
    if status:
        sql += " AND status = ?"
        args.append(status)
    sql += " ORDER BY id"
    return [dict(r) for r in conn.execute(sql, args).fetchall()]


def create_material(
    conn: sqlite3.Connection,
    *,
    code: str | None,
    width_mm: float,
    depth_mm: float,
    kind: str = "raw",
) -> dict[str, Any]:
    if not code:
        code = f"RAW-{width_mm:g}x{depth_mm:g}-{uuid.uuid4().hex[:6].upper()}"
    ts = now_iso()
    cur = conn.execute(
        "INSERT INTO material_lots(code, kind, width_mm, depth_mm, status, created_at)"
        " VALUES (?, ?, ?, ?, 'available', ?)",
        (code, kind, float(width_mm), float(depth_mm), ts),
    )
    conn.commit()
    return dict(conn.execute("SELECT * FROM material_lots WHERE id = ?", (cur.lastrowid,)).fetchone())


def allocate_matching_lot(
    conn: sqlite3.Connection, width_mm: float, depth_mm: float
) -> dict[str, Any]:
    """Allocate an available same-spec raw lot, auto-provisioning if absent."""
    row = conn.execute(
        "SELECT * FROM material_lots WHERE kind = 'raw' AND status = 'available'"
        " AND ABS(width_mm - ?) < 1e-6 AND ABS(depth_mm - ?) < 1e-6"
        " ORDER BY id LIMIT 1",
        (float(width_mm), float(depth_mm)),
    ).fetchone()
    if row is None:
        lot = create_material(
            conn,
            code=f"RAW-{width_mm:g}x{depth_mm:g}-AUTO-{uuid.uuid4().hex[:4].upper()}",
            width_mm=width_mm,
            depth_mm=depth_mm,
        )
    else:
        lot = dict(row)
    conn.execute("UPDATE material_lots SET status = 'consumed' WHERE id = ?", (lot["id"],))
    return lot
