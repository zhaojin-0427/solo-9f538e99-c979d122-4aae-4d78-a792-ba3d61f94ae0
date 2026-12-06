"""Request/response schemas for the cutting-order API.

The canonical field names use the ``_mm`` suffix and explicit
``gap_min_mm`` / ``gap_max_mm`` range.  A small before-validation layer also
accepts common shorthand aliases (``width``, ``gap_width_mm``, ``left`` ...)
so the order-entry contract is forgiving to different clients.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator


def _pick(data: dict[str, Any], canonical: str, aliases: tuple[str, ...]) -> Any:
    if canonical in data and data[canonical] is not None:
        return data[canonical]
    for key in aliases:
        if key in data and data[key] is not None:
            return data[key]
    return data.get(canonical)


def _norm_point(raw: Any) -> dict[str, Any]:
    """Normalise one measurement point to {y_mm, left_x_mm, right_x_mm}."""
    if isinstance(raw, BaseModel):
        raw = raw.model_dump()
    if not isinstance(raw, dict):
        # Allow [y, left_x, right_x] tuples/lists.
        if isinstance(raw, (list, tuple)) and len(raw) >= 3:
            return {"y_mm": raw[0], "left_x_mm": raw[1], "right_x_mm": raw[2]}
        raise ValueError("测点必须是对象或 [y, left_x, right_x] 数组")

    def coord(value: Any) -> float:
        if value is None:
            raise ValueError("测点坐标缺失")
        if isinstance(value, dict):
            for k in ("x_mm", "x", "value"):
                if k in value:
                    return float(value[k])
        return float(value)

    y = _pick(raw, "y_mm", ("y", "depth_y_mm", "along_depth_y", "y_coord"))
    left = _pick(
        raw,
        "left_x_mm",
        ("left_x", "left", "lx", "left_boundary_x_mm", "left_edge_x_mm"),
    )
    right = _pick(
        raw,
        "right_x_mm",
        ("right_x", "right", "rx", "right_boundary_x_mm", "right_edge_x_mm"),
    )
    return {
        "y_mm": coord(y),
        "left_x_mm": coord(left),
        "right_x_mm": coord(right),
    }


class PointIn(BaseModel):
    """One measurement station along the door depth."""

    y_mm: float = Field(
        ge=0,
        description="沿门深方向的测点坐标 y（mm），以毛料固定基准边为 y=0。",
        examples=[0.0],
    )
    left_x_mm: float = Field(
        description="该测点处门口左侧地砖边界的 x 坐标（mm，同一基准坐标系）。",
        examples=[300.0],
    )
    right_x_mm: float = Field(
        description="该测点处门口右侧地砖边界的 x 坐标（mm，同一基准坐标系）。",
        examples=[720.0],
    )

    @model_validator(mode="before")
    @classmethod
    def _alias(cls, data: Any) -> Any:
        if isinstance(data, dict):
            return _norm_point(data)
        return data


class OrderCreate(BaseModel):
    raw_width_mm: float = Field(
        gt=0, le=100000, description="矩形毛料 x 向（左右/跨门口方向）尺寸 W，mm。", examples=[1000.0]
    )
    raw_depth_mm: float = Field(
        gt=0, le=100000, description="矩形毛料 y 向（沿门深方向）尺寸 D，mm。", examples=[180.0]
    )
    gap_min_mm: float = Field(
        ge=0, le=100000, default=0.0, description="每侧留缝允许下限（mm），默认 0。", examples=[3.0]
    )
    gap_max_mm: float = Field(
        gt=0, le=100000, description="每侧留缝允许上限（mm）——即“允许的缝宽”范围上限。", examples=[8.0]
    )
    points: list[PointIn] = Field(
        min_length=1, description="沿门深各测点的左右边界坐标，至少 1 个测点。"
    )
    note: str | None = Field(default=None, description="备注。")
    lot_code: str | None = Field(
        default=None, description="可选：指定使用的库存毛料编号（需与尺寸同规格）。"
    )

    @model_validator(mode="before")
    @classmethod
    def _aliases(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        out = dict(data)
        out["raw_width_mm"] = _pick(
            data, "raw_width_mm",
            ("width_mm", "width", "W", "raw_width", "stock_width_mm", "blank_width_mm"),
        )
        out["raw_depth_mm"] = _pick(
            data, "raw_depth_mm",
            ("depth_mm", "depth", "D", "raw_depth", "stock_depth_mm", "blank_depth_mm"),
        )
        gap_max = _pick(
            data, "gap_max_mm",
            ("gap_max", "gap_width_mm", "gap_mm", "allowed_gap_mm", "seam_width_mm",
             "max_gap_mm", "allowed_seam_mm", "gap"),
        )
        gap_min = _pick(
            data, "gap_min_mm",
            ("gap_min", "min_gap_mm", "seam_min_mm", "min_gap"),
        )
        if gap_max is not None:
            out["gap_max_mm"] = gap_max
        if gap_min is not None:
            out["gap_min_mm"] = gap_min
        pts = _pick(data, "points", ("measurements", "stations", "point_list", "measurement_points"))
        if pts is not None:
            out["points"] = [_norm_point(p) for p in pts]
        return out

    @model_validator(mode="after")
    def _validate(self) -> "OrderCreate":
        if self.gap_min_mm > self.gap_max_mm + 1e-9:
            raise ValueError("gap_min_mm 不能大于 gap_max_mm")
        for i, p in enumerate(self.points, start=1):
            if p.y_mm > self.raw_depth_mm + 1e-6:
                raise ValueError(
                    f"第 {i} 个测点 y_mm={p.y_mm} 超出毛料深度 raw_depth_mm="
                    f"{self.raw_depth_mm}（测点须在基准坐标系的毛料范围内）"
                )
            if p.left_x_mm >= p.right_x_mm:
                raise ValueError(
                    f"第 {i} 个测点 left_x_mm({p.left_x_mm}) 必须小于 right_x_mm({p.right_x_mm})"
                )
        return self


class RemeasureIn(BaseModel):
    points: list[PointIn] = Field(min_length=1, description="现场改测后的最新测点坐标。")
    note: str | None = Field(default=None, description="改测说明。")

    @model_validator(mode="before")
    @classmethod
    def _aliases(cls, data: Any) -> Any:
        if isinstance(data, dict) and "points" not in data:
            for key in ("measurements", "stations"):
                if key in data:
                    data = dict(data)
                    data["points"] = data[key]
                    break
        return data


class XYPoint(BaseModel):
    x_mm: float
    y_mm: float

    @model_validator(mode="before")
    @classmethod
    def _alias(cls, data: Any) -> Any:
        if isinstance(data, (list, tuple)) and len(data) >= 2:
            return {"x_mm": data[0], "y_mm": data[1]}
        if isinstance(data, dict):
            return {
                "x_mm": _pick(data, "x_mm", ("x", "X")),
                "y_mm": _pick(data, "y_mm", ("y", "Y")),
            }
        return data


class CutEndpointsIn(BaseModel):
    """A straight cut given by its two endpoints."""

    p1: XYPoint = Field(description="裁线第一个端点（车间标记/实测）。")
    p2: XYPoint = Field(description="裁线第二个端点。")

    @model_validator(mode="before")
    @classmethod
    def _aliases(cls, data: Any) -> Any:
        if isinstance(data, (list, tuple)) and len(data) == 2:
            return {"p1": data[0], "p2": data[1]}
        if isinstance(data, dict):
            out = dict(data)
            if "p1" not in out:
                endpoints = data.get("endpoints") or data.get("points")
                if isinstance(endpoints, (list, tuple)) and len(endpoints) == 2:
                    out["p1"], out["p2"] = endpoints[0], endpoints[1]
            return out
        return data


class ActualReportIn(BaseModel):
    left_cut: CutEndpointsIn = Field(description="左刀实裁边线的两个端点。")
    right_cut: CutEndpointsIn = Field(description="右刀实裁边线的两个端点。")
    reporter: str | None = Field(default="车间", description="报工人/班组。")
    note: str | None = Field(default=None, description="实裁备注。")
    measurements: list[PointIn] | None = Field(
        default=None,
        description="可选：现场改测后的最新测点；提供时会生成新的测量版本，随后单按此计算。",
    )

    @model_validator(mode="before")
    @classmethod
    def _aliases(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        out = dict(data)
        for canonical, aliases in (
            ("left_cut", ("left", "left_line", "left_cut_line", "left_edge")),
            ("right_cut", ("right", "right_line", "right_cut_line", "right_edge")),
        ):
            if canonical not in out and any(k in data for k in aliases):
                for k in aliases:
                    if k in data:
                        out[canonical] = data[k]
                        break
        if "measurements" not in out:
            for k in ("points", "remeasurements", "latest_measurements"):
                if k in data:
                    out["measurements"] = data[k]
                    break
        return out


DeriveStrategy = Literal["remnant_first", "narrowest", "remnant", "new_slab"]


class DeriveNextIn(BaseModel):
    strategy: DeriveStrategy = Field(
        default="remnant_first",
        description=(
            "出下一单的用料策略：\n"
            " - remnant_first（默认）：优先修切原单实裁剩下的旧料（中件），旧料不可行再换同规格新毛料；\n"
            " - narrowest：旧料与同规格新毛料各算一版，选留缝更窄的一版（可触发换料）；\n"
            " - remnant：强制用旧料修切；\n"
            " - new_slab：强制换一块同规格新毛料。"
        ),
    )
    gap_min_mm: float | None = Field(default=None, ge=0, description="可选：覆盖本单留缝下限。")
    gap_max_mm: float | None = Field(default=None, gt=0, description="可选：覆盖本单留缝上限。")
    note: str | None = None

    @model_validator(mode="before")
    @classmethod
    def _aliases(cls, data: Any) -> Any:
        if isinstance(data, dict) and "strategy" not in data:
            for k in ("mode", "choice", "material_strategy"):
                if k in data:
                    data = dict(data)
                    data["strategy"] = data[k]
                    break
        return data


class MaterialCreate(BaseModel):
    code: str | None = Field(default=None, description="料号；留空自动生成。")
    width_mm: float = Field(gt=0, examples=[1000.0])
    depth_mm: float = Field(gt=0, examples=[180.0])
    kind: Literal["raw", "cut_piece"] = "raw"


class InstallationVerifyIn(BaseModel):
    """安装核验/签发输入：左右地砖边沿门深每毫米最多横移多少（mm/mm）。"""

    left_limit_mm_per_mm: float = Field(
        gt=0,
        le=100.0,
        description="左侧地砖边沿门深方向每 1mm 最多允许横移多少 mm（横移上限 k，mm/mm）。",
        examples=[0.05],
    )
    right_limit_mm_per_mm: float = Field(
        gt=0,
        le=100.0,
        description="右侧地砖边沿门深方向每 1mm 最多允许横移多少 mm（横移上限 k，mm/mm）。",
        examples=[0.05],
    )
    reporter: str | None = Field(default=None, description="签发安装凭证时记录的核验/安装负责人。")
    note: str | None = Field(default=None, description="备注。")

    @model_validator(mode="before")
    @classmethod
    def _aliases(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        out = dict(data)
        out["left_limit_mm_per_mm"] = _pick(
            data,
            "left_limit_mm_per_mm",
            ("left_limit", "left_shift_limit", "left_max_shift_mm_per_mm",
             "left_lateral_shift_limit", "limit_left_mm_per_mm"),
        )
        out["right_limit_mm_per_mm"] = _pick(
            data,
            "right_limit_mm_per_mm",
            ("right_limit", "right_shift_limit", "right_max_shift_mm_per_mm",
             "right_lateral_shift_limit", "limit_right_mm_per_mm"),
        )
        return out


class DemoSeedIn(BaseModel):
    """Optional overrides for the one-click demo order."""

    with_report: bool = Field(
        default=False, description="是否顺带生成一份实裁回报（便于直接体验 derive-next）。"
    )
