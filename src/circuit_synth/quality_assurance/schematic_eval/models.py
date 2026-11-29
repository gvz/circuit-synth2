"""Data models for schematic readability and reviewability evaluation."""

from __future__ import annotations

import json
import math
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

Point = Tuple[float, float]


@dataclass(frozen=True)
class Rect:
    """Axis-aligned rectangle in KiCad schematic coordinates (mm, y-down)."""

    x1: float
    y1: float
    x2: float
    y2: float

    @classmethod
    def from_points(cls, points: List[Point]) -> "Rect":
        xs = [p[0] for p in points]
        ys = [p[1] for p in points]
        return cls(min(xs), min(ys), max(xs), max(ys))

    @property
    def width(self) -> float:
        return max(0.0, self.x2 - self.x1)

    @property
    def height(self) -> float:
        return max(0.0, self.y2 - self.y1)

    @property
    def area(self) -> float:
        return self.width * self.height

    @property
    def center(self) -> Point:
        return ((self.x1 + self.x2) / 2.0, (self.y1 + self.y2) / 2.0)

    def inset(self, margin: float) -> "Rect":
        nx1 = self.x1 + margin
        ny1 = self.y1 + margin
        nx2 = self.x2 - margin
        ny2 = self.y2 - margin
        if nx1 > nx2:
            mid_x = (self.x1 + self.x2) / 2.0
            nx1 = nx2 = mid_x
        if ny1 > ny2:
            mid_y = (self.y1 + self.y2) / 2.0
            ny1 = ny2 = mid_y
        return Rect(nx1, ny1, nx2, ny2)

    def expand(self, margin: float) -> "Rect":
        return Rect(
            self.x1 - margin, self.y1 - margin, self.x2 + margin, self.y2 + margin
        )

    def union(self, other: "Rect") -> "Rect":
        return Rect(
            min(self.x1, other.x1),
            min(self.y1, other.y1),
            max(self.x2, other.x2),
            max(self.y2, other.y2),
        )

    def intersection(self, other: "Rect") -> Optional["Rect"]:
        ix1 = max(self.x1, other.x1)
        iy1 = max(self.y1, other.y1)
        ix2 = min(self.x2, other.x2)
        iy2 = min(self.y2, other.y2)
        if ix2 > ix1 and iy2 > iy1:
            return Rect(ix1, iy1, ix2, iy2)
        return None

    def intersection_area(self, other: "Rect") -> float:
        inter = self.intersection(other)
        return inter.area if inter is not None else 0.0

    def intersects(self, other: "Rect", clearance: float = 0.0) -> bool:
        return (
            self.x1 < other.x2 + clearance
            and self.x2 + clearance > other.x1
            and self.y1 < other.y2 + clearance
            and self.y2 + clearance > other.y1
        )

    def contains_point(self, p: Point, tol: float = 0.0) -> bool:
        return (
            self.x1 - tol <= p[0] <= self.x2 + tol
            and self.y1 - tol <= p[1] <= self.y2 + tol
        )

    def contains_rect(self, other: "Rect", tol: float = 0.0) -> bool:
        return (
            other.x1 >= self.x1 - tol
            and other.y1 >= self.y1 - tol
            and other.x2 <= self.x2 + tol
            and other.y2 <= self.y2 + tol
        )

    def distance_to_point(self, p: Point) -> float:
        dx = max(self.x1 - p[0], 0.0, p[0] - self.x2)
        dy = max(self.y1 - p[1], 0.0, p[1] - self.y2)
        return math.hypot(dx, dy)

    def distance_to_rect(self, other: "Rect") -> float:
        dx = max(self.x1 - other.x2, other.x1 - self.x2, 0.0)
        dy = max(self.y1 - other.y2, other.y1 - self.y2, 0.0)
        return math.hypot(dx, dy)

    def segment_intersects(self, seg: "Segment") -> bool:
        """Return True if segment intersects this rectangle (Liang-Barsky)."""
        x0, y0, x1, y1 = seg.x1, seg.y1, seg.x2, seg.y2
        dx = x1 - x0
        dy = y1 - y0
        p = [-dx, dx, -dy, dy]
        q = [x0 - self.x1, self.x2 - x0, y0 - self.y1, self.y2 - y0]
        u1, u2 = 0.0, 1.0
        for pi, qi in zip(p, q):
            if abs(pi) < 1e-12:
                if qi < 0.0:
                    return False
            else:
                t = qi / pi
                if pi < 0.0:
                    if t > u2:
                        return False
                    if t > u1:
                        u1 = t
                else:
                    if t < u1:
                        return False
                    if t < u2:
                        u2 = t
        return u1 <= u2

    def to_dict(self) -> Dict[str, float]:
        return {
            "x1": round(self.x1, 3),
            "y1": round(self.y1, 3),
            "x2": round(self.x2, 3),
            "y2": round(self.y2, 3),
        }


@dataclass(frozen=True)
class Segment:
    """Line segment in schematic coordinates (mm)."""

    x1: float
    y1: float
    x2: float
    y2: float

    @property
    def p1(self) -> Point:
        return (self.x1, self.y1)

    @property
    def p2(self) -> Point:
        return (self.x2, self.y2)

    @property
    def length(self) -> float:
        return math.hypot(self.x2 - self.x1, self.y2 - self.y1)

    @property
    def is_horizontal(self) -> bool:
        return abs(self.y2 - self.y1) < 1e-3 and abs(self.x2 - self.x1) > 1e-3

    @property
    def is_vertical(self) -> bool:
        return abs(self.x2 - self.x1) < 1e-3 and abs(self.y2 - self.y1) > 1e-3

    @property
    def is_orthogonal(self) -> bool:
        return self.is_horizontal or self.is_vertical

    @property
    def bbox(self) -> Rect:
        return Rect(
            min(self.x1, self.x2),
            min(self.y1, self.y2),
            max(self.x1, self.x2),
            max(self.y1, self.y2),
        )

    def contains_point(self, p: Point, tol: float = 0.02, interior_only: bool = False) -> bool:
        """Check if point lies on segment (optionally strictly between endpoints)."""
        px, py = p
        if not self.bbox.contains_point(p, tol=tol):
            return False
        length = self.length
        if length < 1e-6:
            return False
        # Perpendicular distance to line
        cross = abs((self.x2 - self.x1) * (py - self.y1) - (self.y2 - self.y1) * (px - self.x1))
        if cross / length > tol:
            return False
        # Projection parameter t in [0, 1]
        dot = (px - self.x1) * (self.x2 - self.x1) + (py - self.y1) * (self.y2 - self.y1)
        t = dot / (length * length)
        if interior_only:
            eps = max(tol / length, 1e-4)
            return eps < t < 1.0 - eps
        return -tol / length <= t <= 1.0 + tol / length

    def proper_crossing(self, other: "Segment", tol: float = 0.02) -> Optional[Point]:
        """Return intersection point if two segments cross strictly in both interiors."""
        if not self.bbox.intersects(other.bbox, clearance=tol):
            return None
        x1, y1, x2, y2 = self.x1, self.y1, self.x2, self.y2
        x3, y3, x4, y4 = other.x1, other.y1, other.x2, other.y2
        denom = (x1 - x2) * (y3 - y4) - (y1 - y2) * (x3 - x4)
        if abs(denom) < 1e-9:
            return None
        t = ((x1 - x3) * (y3 - y4) - (y1 - y3) * (x3 - x4)) / denom
        u = -((x1 - x2) * (y1 - y3) - (y1 - y2) * (x1 - x3)) / denom
        len1 = self.length
        len2 = other.length
        if len1 < 1e-6 or len2 < 1e-6:
            return None
        eps1 = max(tol / len1, 1e-4)
        eps2 = max(tol / len2, 1e-4)
        if eps1 < t < 1.0 - eps1 and eps2 < u < 1.0 - eps2:
            return (x1 + t * (x2 - x1), y1 + t * (y2 - y1))
        return None


@dataclass
class PropertyInfo:
    """Symbol property (Reference, Value, Footprint, etc.)."""

    name: str
    value: str
    pos: Point
    rotation: float
    hidden: bool
    font_size: float = 1.27
    justify_h: str = "center"
    justify_v: str = "center"


@dataclass
class PinGeometry:
    """Transformed pin of a placed symbol instance."""

    number: str
    name: str
    electrical_type: str
    connection_pos: Point  # Wire attachment tip
    body_pos: Point  # End meeting symbol body
    outward_dir: Point  # Unit vector pointing away from body
    length: float
    hidden: bool = False


@dataclass
class SymbolGeometry:
    """Placed symbol instance with transformed body geometry and pins."""

    uuid: str
    ref: str
    value: str
    lib_id: str
    unit: int
    pos: Point
    rotation: float
    mirror: Optional[str]
    is_power: bool
    body_bbox: Rect
    full_bbox: Rect
    body_rects: List[Rect] = field(default_factory=list)
    pins: List[PinGeometry] = field(default_factory=list)
    internal_texts: List[Tuple[str, Point]] = field(default_factory=list)
    properties: Dict[str, PropertyInfo] = field(default_factory=dict)
    in_bom: bool = True
    dnp: bool = False


@dataclass
class LabelGeometry:
    """Schematic net label (local, global, or hierarchical)."""

    kind: str  # "local", "global", "hierarchical"
    text: str
    pos: Point
    rotation: float
    shape: Optional[str] = None
    uuid: str = ""
    font_size: float = 1.27


@dataclass
class SheetPinGeometry:
    """Pin on a hierarchical sheet box."""

    name: str
    direction: str
    pos: Point
    rotation: float


@dataclass
class SheetGeometry:
    """Hierarchical sheet box placed on a parent sheet."""

    uuid: str
    name: str
    filename: str
    bbox: Rect
    pins: List[SheetPinGeometry] = field(default_factory=list)


@dataclass
class WireGeometry:
    """Single wire segment."""

    uuid: str
    seg: Segment


@dataclass
class TextBox:
    """Rendered (from SVG) or estimated text bounding box with semantic owner."""

    text: str
    bbox: Rect
    color: str = ""
    owner_kind: str = "unknown"
    # owner_kind values:
    # "symbol_ref", "symbol_value", "symbol_prop", "pin_name", "pin_number",
    # "power_name", "local_label", "global_label", "hierarchical_label",
    # "sheet_text", "sheet_pin", "free_text", "unknown"
    owner_id: str = ""  # e.g. symbol uuid/ref, label uuid, sheet uuid
    source: str = "svg"


@dataclass
class NetPinRef:
    """Reference to a pin connected to a net."""

    symbol_uuid: str
    symbol_ref: str
    pin_number: str
    pin_name: str
    electrical_type: str
    pos: Point
    is_power_symbol: bool
    wire_cluster_id: int


@dataclass
class NetConnectivity:
    """Electrical net reconstructed from schematic wires, junctions, labels, and power symbols."""

    name: str
    is_power: bool
    pins: List[NetPinRef] = field(default_factory=list)
    wire_indices: List[int] = field(default_factory=list)
    labels: List[LabelGeometry] = field(default_factory=list)
    sheet_pins: List[SheetPinGeometry] = field(default_factory=list)
    wire_cluster_ids: List[int] = field(default_factory=list)


@dataclass
class ParsedSchematic:
    """Complete geometric and connectivity model of a single .kicad_sch sheet."""

    path: Path
    page_width: float
    page_height: float
    usable_frame: Rect
    title_block_rect: Rect
    symbols: List[SymbolGeometry] = field(default_factory=list)
    wires: List[WireGeometry] = field(default_factory=list)
    buses: List[WireGeometry] = field(default_factory=list)
    junctions: List[Point] = field(default_factory=list)
    no_connects: List[Point] = field(default_factory=list)
    labels: List[LabelGeometry] = field(default_factory=list)
    sheets: List[SheetGeometry] = field(default_factory=list)
    free_texts: List[Tuple[str, Point, float]] = field(default_factory=list)
    nets: Dict[str, NetConnectivity] = field(default_factory=dict)


@dataclass
class Defect:
    """Single localized readability or correctness defect (for JSON and SVG overlay)."""

    category: str
    severity: str  # "tier0", "hard", "soft"
    message: str
    location: Optional[Point] = None
    bbox: Optional[Rect] = None
    aux_segment: Optional[Segment] = None
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        d: Dict[str, Any] = {
            "category": self.category,
            "severity": self.severity,
            "message": self.message,
        }
        if self.location is not None:
            d["location"] = [round(self.location[0], 3), round(self.location[1], 3)]
        if self.bbox is not None:
            d["bbox"] = self.bbox.to_dict()
        if self.aux_segment is not None:
            d["aux_segment"] = {
                "x1": round(self.aux_segment.x1, 3),
                "y1": round(self.aux_segment.y1, 3),
                "x2": round(self.aux_segment.x2, 3),
                "y2": round(self.aux_segment.y2, 3),
            }
        if self.metadata:
            d["metadata"] = self.metadata
        return d


@dataclass
class Tier0Result:
    """Hard electrical and boundary gates."""

    passed: bool
    erc_ran: bool
    erc_errors: int
    erc_warnings: int
    out_of_frame_count: int
    off_grid_count: int
    erc_error_messages: List[str] = field(default_factory=list)


@dataclass
class HardDefectSummary:
    """Counts of hard visual/reviewability defects (monotonic, target = 0)."""

    text_text_overlaps: int = 0
    text_wire_overlaps: int = 0
    text_symbol_overlaps: int = 0
    symbol_symbol_overlaps: int = 0
    wire_through_symbol: int = 0
    four_way_junctions: int = 0
    power_orientation_violations: int = 0
    detached_annotations: int = 0

    @property
    def total(self) -> int:
        return (
            self.text_text_overlaps
            + self.text_wire_overlaps
            + self.text_symbol_overlaps
            + self.symbol_symbol_overlaps
            + self.wire_through_symbol
            + self.four_way_junctions
            + self.power_orientation_violations
            + self.detached_annotations
        )


@dataclass
class ReadabilityFeatures:
    """Continuous readability and reviewability metrics (Tier 1B)."""

    # Counts & context
    component_count: int = 0
    power_symbol_count: int = 0
    wire_segment_count: int = 0
    net_count: int = 0
    label_count: int = 0
    text_box_count: int = 0
    text_source: str = "svg"

    # Wiring vs label economy (anti-label-soup)
    wire_vs_label_ratio: float = 1.0  # [0, 1] fraction of local non-power connections wired
    short_labeled_net_pairs: int = 0

    # Wire visual complexity
    wire_crossings: int = 0
    crossings_per_net: float = 0.0
    total_wire_bends: int = 0
    mean_bends_per_net: float = 0.0
    total_wire_length_mm: float = 0.0
    wire_mst_ratio: float = 1.0  # actual wire length / MST length (>= 1.0)
    non_orthogonal_wires: int = 0

    # Flow & orientation conventions
    left_to_right_signal_flow: float = 1.0  # [0, 1]
    directed_flow_edges: int = 0
    passive_orientation_score: float = 1.0  # [0, 1]
    power_orientation_score: float = 1.0  # [0, 1] fraction of power symbols strictly upright/downward

    # Spatial locality, density & alignment
    median_net_span_mm: float = 0.0
    p90_net_span_mm: float = 0.0
    normalized_net_span: float = 0.0  # median net span / sheet diagonal
    bbox_fill_ratio: float = 0.0  # sum of symbol bboxes / usable sheet area
    occupied_envelope_ratio: float = 0.0  # enclosing bbox of circuit / usable sheet area
    pin_collinearity_ratio: float = 1.0  # fraction of wired pin pairs sharing X or Y
    component_alignment_score: float = 1.0  # fraction of components aligned on shared X/Y rails


@dataclass
class LexicographicScore:
    """Tiered hill-climbing objective: Tier0 pass > -hard_defects > readability_score."""

    tier0_pass: bool
    hard_defect_count: int
    readability_score: float  # [0, 100]
    subscores: Dict[str, float] = field(default_factory=dict)

    def compare_key(self) -> Tuple[int, int, float]:
        """Higher tuple is strictly better for hill climbing."""
        return (1 if self.tier0_pass else 0, -self.hard_defect_count, round(self.readability_score, 4))


@dataclass
class SchematicEvalReport:
    """Full evaluation output for a single schematic sheet."""

    schematic_path: str
    page_size_mm: Tuple[float, float]
    tier0: Tier0Result
    hard_defects: HardDefectSummary
    features: ReadabilityFeatures
    score: LexicographicScore
    defects: List[Defect] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "schematic_path": self.schematic_path,
            "page_size_mm": [round(self.page_size_mm[0], 3), round(self.page_size_mm[1], 3)],
            "score": {
                "tier0_pass": self.score.tier0_pass,
                "hard_defect_count": self.score.hard_defect_count,
                "readability_score": round(self.score.readability_score, 2),
                "compare_key": list(self.score.compare_key()),
                "subscores": {k: round(v, 2) for k, v in self.score.subscores.items()},
            },
            "tier0": asdict(self.tier0),
            "hard_defects": {
                **asdict(self.hard_defects),
                "total": self.hard_defects.total,
            },
            "features": {
                k: round(v, 4) if isinstance(v, float) else v
                for k, v in asdict(self.features).items()
            },
            "defects": [d.to_dict() for d in self.defects],
        }

    def to_json(self, indent: int = 2) -> str:
        return json.dumps(self.to_dict(), indent=indent)
