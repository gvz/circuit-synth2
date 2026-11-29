# -*- coding: utf-8 -*-
#
# schematic_writer.py
#
# KiCad API Phase 2 Integration - Direct usage of KiCad API
# This version replaces custom placement and reference management with the KiCad API
#
# Writes a .kicad_sch file from in-memory circuit data using the new KiCad API
#

# Performance debugging imports
try:
    from .debug_performance import (
        log_component_processing,
        log_net_label_creation,
        log_symbol_lookup,
        print_performance_summary,
        timed_operation,
    )

    PERF_DEBUG = True
except ImportError:
    PERF_DEBUG = False

    def timed_operation(*args, **kwargs):
        from contextlib import contextmanager

        @contextmanager
        def dummy():
            yield

        return dummy()


import datetime
import logging
import dataclasses
import math

# Configure logging for this module
import os
import time
import uuid as uuid_module
from pathlib import Path
from typing import AbstractSet, Dict, FrozenSet, List, Optional, Sequence, Set, Tuple

log_level = os.environ.get("CIRCUIT_SYNTH_LOG_LEVEL", "WARNING")
try:
    level = getattr(logging, log_level.upper())
except AttributeError:
    level = logging.WARNING

logging.basicConfig(
    level=level, format="%(asctime)s - %(levelname)s - %(name)s - %(message)s"
)

from kicad_sch_api.core.parser import SExpressionParser
from sexpdata import Symbol, dumps

# Add performance timing
try:
    from ...core.performance_profiler import quick_time
except ImportError:
    # Fallback if profiler not available
    def quick_time(name):
        def decorator(func):
            return func

        return decorator


# Import full Schematic class with save() method
from kicad_sch_api.core.schematic import Schematic

# Import from KiCad API
from kicad_sch_api.core.types import (
    Junction,
    Label,
    LabelType,
    Point,
    Rectangle,
    SchematicSymbol,
    Sheet,
    SheetPin,
    SymbolInstance,
    Text,
    Wire,
)
from sexpdata import Symbol

# Import Python symbol cache specifically for graphics data
# Use optimized symbol cache from kicad_symbol_cache for better performance,
# but keep Python fallback for graphics data
from circuit_synth.kicad.kicad_symbol_cache import SymbolLibCache
from circuit_synth.kicad.kicad_symbol_cache import (
    SymbolLibCache as PythonSymbolLibCache,
)
from circuit_synth.kicad.schematic.component_manager import ComponentManager
from circuit_synth.kicad.schematic.component_unit import ComponentUnit
from circuit_synth.kicad.schematic.placement import PlacementEngine, PlacementStrategy

# Import existing dependencies
from ...core.circuit import Circuit

# Import symbol cache for multi-unit component support
from ..core.symbol_cache import get_symbol_cache
from ..schematic.sheet_interface import globally_shared_net_names
from .collision_manager import SHEET_MARGIN
from . import bus_drawing
from ...core.bus import BusRef
from .bus_drawing import (
    BusDrawing,
    Seg,
    boundary_stubs,
    facing_side,
    members_with_pins,
    stub_left_of,
)
from .bus_labels import buses_shared_with_parent, bus_label_texts, collapse_bus_pins
from .sheet_pins import parent_instances, shared_net_names
from .integrated_reference_manager import IntegratedReferenceManager
from .local_wiring import plan as wiring_plan
from .local_wiring.geometry import Rect, pin_outward, pin_position, snap, symbol_rect
from .local_wiring.layout import Placed
from .local_wiring.router import Router, Segment, WiringResult


#: Wires on a skipped row pin reaching further out than this (mm) are not
#: cleared by the row's bus offset (:meth:`SchematicWriter._skipped_wire_reach`).
_MAX_SKIP_REACH: float = 25.4

#: Lead variants a hub row tries, in order, as ``(far_end, along)``: the lead
#: before the first pin turning away from the row, then continuing the bus
#: line; then the same two at the last pin (:func:`bus_drawing.row_wiring`).
_ROW_LEADS: Tuple[Tuple[bool, bool], ...] = (
    (False, False),
    (False, True),
    (True, False),
    (True, True),
)


#: Bus sheet pin: ``(x, y, bus label, members)``.
StubPin = Tuple[float, float, str, List[str]]


@dataclasses.dataclass(frozen=True)
class _ParentBusPin:
    """One bus sheet pin on the parent sheet, waiting to be joined."""

    x: float
    y: float
    label: str
    #: Members with a pin on the parent sheet (bus order).
    members: List[str]
    #: Direction the bus leaves the pin's sheet edge.
    outward: Tuple[int, int]
    #: Sibling-join label boxes of the pin's sheet symbol.
    join_rects: List[Rect]


@dataclasses.dataclass
class _SheetPlan:
    """Where one child sheet symbol goes and which pins it gets."""

    child_info: dict
    child_nets: List[object]
    #: Shared net names, before collapsing bus members into bus pins.
    pin_list: List[str]
    #: Bus label -> (bus, crossing member names).
    bus_pins: Dict[str, Tuple[object, List[str]]]
    cx: float
    cy: float
    width: float
    height: float
    sheet_x: float
    sheet_y: float

    @property
    def rect(self) -> Rect:
        """The sheet symbol's box."""
        return Rect(
            self.sheet_x,
            self.sheet_y,
            self.sheet_x + self.width,
            self.sheet_y + self.height,
        )


def _bus_net(label: str) -> str:
    """Pseudo-net name a bus's segments carry in a :class:`Router`."""
    return f"bus:{label}"


def _drawing_segments(drawings: Sequence[BusDrawing]) -> List[Tuple[Seg, str]]:
    """``(segment, net)`` of every bus segment and member wire of ``drawings``."""
    out: List[Tuple[Seg, str]] = []
    for drawing in drawings:
        net = _bus_net(drawing.bus_label.text)
        out.extend((seg, net) for seg in drawing.bus_segments)
        out.extend(
            (wire, lab.text)
            for wire, lab in zip(drawing.member_wires, drawing.member_labels)
        )
    return out


# from .kicad_formatter import format_kicad_schematic  # Removed - using integrated formatter
from .shape_drawer import arc_s_expr, circle_s_expr, polyline_s_expr, rectangle_s_expr

# Python-only implementation


# Python implementation for generate_component_sexp
def generate_component_sexp(component_data):
    """Python implementation for component S-expression generation"""
    # CRITICAL DEBUG: Log all component data to identify reference issue
    logger.debug(
        f"🔍 GENERATE_COMPONENT_SEXP: Input component_data keys: {list(component_data.keys())}"
    )
    logger.debug(f"🔍 GENERATE_COMPONENT_SEXP: Full component_data: {component_data}")

    # CRITICAL FIX: Never use hard-coded fallbacks - always preserve original reference
    ref = component_data.get("ref")
    if not ref:
        logger.error(
            f"❌ GENERATE_COMPONENT_SEXP: NO REFERENCE found in component_data!"
        )
        logger.error(
            f"❌ GENERATE_COMPONENT_SEXP: This indicates a bug in component processing"
        )
        # Don't use hard-coded fallback - this masks the real issue
        ref = "REF_ERROR"  # Make it obvious when this happens
    else:
        logger.debug(f"✅ GENERATE_COMPONENT_SEXP: Found reference: '{ref}'")

    lib_id = component_data.get("lib_id", "Device:UNKNOWN")  # More descriptive fallback
    at = component_data.get("at", [0, 0, 0])
    uuid = component_data.get("uuid", "00000000-0000-0000-0000-000000000000")

    logger.debug(
        f"🔍 GENERATE_COMPONENT_SEXP: Using ref='{ref}', lib_id='{lib_id}', at={at}"
    )

    # Build basic S-expression
    sexp = [
        Symbol("symbol"),
        [Symbol("lib_id"), lib_id],
        (
            [Symbol("at"), at[0], at[1], at[2]]
            if len(at) >= 3
            else [Symbol("at"), at[0], at[1]]
        ),
        [Symbol("uuid"), uuid],
    ]

    # Add properties if present
    if "properties" in component_data:
        for prop in component_data["properties"]:
            sexp.append(prop)

    # Add reference property
    sexp.append(
        [
            Symbol("property"),
            "Reference",
            ref,
            [Symbol("at"), 0, -5, 0],
            [Symbol("effects"), [Symbol("font"), [Symbol("size"), 1.27, 1.27]]],
        ]
    )

    return sexp


logger = logging.getLogger(__name__)

# TestPoint symbol rendering constants
TESTPOINT_RADIUS_SCALE_FACTOR = 0.6


def _unit_symbol_data(lib_data, unit_num):
    """Symbol data restricted to one unit's pins and graphics (plus shared unit 0).

    A multi-unit symbol's library data lists every unit's pins; sizing each
    placed unit from all of them makes every unit as large as the whole part.
    Single-unit symbols, and data without per-element unit tags, are
    returned unchanged.
    """
    pins = lib_data.get("pins") or []
    if not any(p.get("unit", 1) not in (0, 1) for p in pins):
        return lib_data

    def keep(element):
        return element.get("unit", unit_num) in (0, unit_num)

    unit_data = dict(lib_data)
    unit_data["pins"] = [p for p in pins if keep(p)]
    unit_data["graphics"] = [g for g in lib_data.get("graphics") or [] if keep(g)]
    return unit_data


def find_pin_by_identifier(pins, identifier):
    """
    Find a pin by its ID, number, or name.

    Args:
        pins: List of pin dictionaries from the library data
        identifier: String identifier that could be a pin_id, number, or name

    Returns:
        The matching pin dictionary or None if not found
    """
    # An empty identifier would match every unnamed pin
    if identifier is None or str(identifier) == "":
        return None

    # Try by pin_id
    pin = next((p for p in pins if str(p.get("pin_id")) == identifier), None)
    if pin:
        return pin

    # Try by pin number
    pin = next((p for p in pins if str(p.get("number")) == identifier), None)
    if pin:
        return pin

    # Try by pin name
    pin = next((p for p in pins if p.get("name") == identifier), None)
    if pin:
        return pin

    return None


def validate_arc_geometry(start, mid, end):
    """
    Validate that an arc has valid geometry.

    Args:
        start: [x, y] coordinates of arc start
        mid: [x, y] coordinates of arc midpoint (can be None)
        end: [x, y] coordinates of arc end

    Returns:
        Tuple of (is_valid, corrected_mid) where corrected_mid is calculated if needed
    """
    # Check if start and end are the same
    if start == end:
        return False, None

    # Check if midpoint is missing or invalid
    if mid is None or mid == [0, 0] or mid == start or mid == end:
        # Calculate a valid midpoint
        calc_mid = [(start[0] + end[0]) / 2, (start[1] + end[1]) / 2]

        # Calculate perpendicular offset for a reasonable arc
        dx = end[0] - start[0]
        dy = end[1] - start[1]
        length = math.sqrt(dx * dx + dy * dy)

        if length > 0:
            # Normalize and create perpendicular vector
            dx_norm = dx / length
            dy_norm = dy / length
            perp_x = -dy_norm * length * 0.2  # 20% offset for visible arc
            perp_y = dx_norm * length * 0.2

            calc_mid[0] += perp_x
            calc_mid[1] += perp_y

            return True, calc_mid
        else:
            return False, None

    # Check collinearity
    v1x = mid[0] - start[0]
    v1y = mid[1] - start[1]
    v2x = end[0] - start[0]
    v2y = end[1] - start[1]

    cross = v1x * v2y - v1y * v2x
    if abs(cross) < 0.001:  # Nearly collinear
        # Adjust midpoint slightly to create a valid arc
        perp_x = -v2y * 0.1
        perp_y = v2x * 0.1
        new_mid = [mid[0] + perp_x, mid[1] + perp_y]
        return True, new_mid

    return True, mid


class SchematicWriter:
    """
    Builds a KiCad schematic using the new KiCad API.
    This version uses ComponentManager and PlacementEngine for better integration.
    """

    def __init__(
        self,
        circuit: Circuit,
        circuit_dict: dict,
        instance_naming_map: dict,
        paper_size: str = "A4",
        project_name: str = None,
        hierarchical_path: list = None,
        reference_manager: IntegratedReferenceManager = None,
        draw_bounding_boxes: bool = False,
        uuid: str = None,
        draw_wires: bool = False,
    ):
        """
        :param circuit: The Circuit object (subcircuit or top-level) to be written.
        :param circuit_dict: Dict of all subcircuits keyed by subcircuit name -> Circuit
        :param instance_naming_map: For advanced usage (unused here).
        :param paper_size: Paper size to use for the schematic (e.g., "A4", "A3")
        :param project_name: The actual KiCad project name (for instances block)
        :param hierarchical_path: List of UUIDs representing the full path from root
        :param reference_manager: Optional shared reference manager for global uniqueness
        :param uuid: Optional UUID for the schematic (if not provided, generates a new one)
        :param draw_wires: Draw real wires inside small component groups instead of labels only
        """
        self.circuit = circuit
        self.all_subcircuits = circuit_dict
        self.instance_naming_map = instance_naming_map
        self.uuid_top = uuid if uuid else str(uuid_module.uuid4())
        self.paper_size = paper_size
        self.project_name = project_name or circuit.name
        self.hierarchical_path = hierarchical_path or []
        self.draw_bounding_boxes = draw_bounding_boxes
        self.draw_wires = draw_wires
        self._wiring_planned: List[wiring_plan.PlannedGroup] = []
        self._wiring_lib: Dict[str, dict] = {}
        self._wiring_nets: list = []
        self._wiring_routed: List[wiring_plan.RoutedGroup] = []
        self._wiring_links: Optional[wiring_plan.RoutedLinks] = None
        self._wiring_pin_counts: Dict[str, int] = {}
        self._wiring_excluded: Set[str] = set()
        # Pin-level labels by (ref, pin number), filled by step 3.
        self._pin_labels: Dict[Tuple[str, str], Label] = {}
        self._component_labels: Dict[str, List[Label]] = {}
        # Parent-side bus stubs held back for stage 2 (draw_wires only):
        # (stub pins, obstacle rects, outward) per child sheet edge.
        self._deferred_parent_stubs: List[
            Tuple[List[StubPin], List[Rect], Tuple[int, int]]
        ] = []

        # Create KiCad API Schematic object using create() factory method
        self.schematic = Schematic.create(
            name=self.project_name,
            version="20250114",
            generator="circuit_synth",
            generator_version="0.8.36",
            paper=self.paper_size,
            uuid=self.uuid_top,
        )

        # Initialize KiCad API managers
        self.component_manager = ComponentManager(
            self.schematic, project_name=self.project_name
        )
        self.placement_engine = PlacementEngine(self.schematic)

        # Initialize S-expression parser
        self.parser = SExpressionParser()

        # Initialize the reference manager for compatibility
        # Use provided reference manager for global uniqueness, or create a new one
        if reference_manager is not None:
            self.reference_manager = reference_manager
            logger.debug(f"  - Using shared reference manager")
        else:
            self.reference_manager = IntegratedReferenceManager()
            logger.info(f"  - Created new reference manager")

        # Initialize component to UUID mapping for symbol_instances table
        self.component_uuid_map = {}

        # Initialize sheet symbol tracking for hierarchical references
        self.sheet_symbol_map = {}  # Maps subcircuit name to sheet symbol UUID

        # Log initialization details
        logger.debug(f"SchematicWriter initialized for circuit '{circuit.name}'")
        logger.debug(f"  - Using KiCad API Phase 2 integration")
        logger.debug(f"  - Hierarchical path: {self.hierarchical_path}")
        logger.debug(f"  - Self UUID (uuid_top): {self.uuid_top}")
        logger.debug(f"  - Project name: {self.project_name}")

        # CRITICAL DEBUG: Log hierarchical path for UUID fix verification
        import sys

        print(
            f"\n🔍 WRITER_INIT: Circuit='{circuit.name}'", file=sys.stderr, flush=True
        )
        print(
            f"🔍 WRITER_INIT:   Hierarchical path={self.hierarchical_path}",
            file=sys.stderr,
            flush=True,
        )
        print(
            f"🔍 WRITER_INIT:   Self UUID={self.uuid_top}", file=sys.stderr, flush=True
        )
        if self.hierarchical_path and len(self.hierarchical_path) > 0:
            print(
                f"🔍 WRITER_INIT:   Root UUID (path[0])={self.hierarchical_path[0]}",
                file=sys.stderr,
                flush=True,
            )

    @staticmethod
    def _escape_kicad_string(text: str) -> str:
        r"""
        Escape a string for safe inclusion in KiCad S-expression format.

        KiCad's S-expression parser expects:
        - Backslashes to be escaped: \ -> \\
        - Quotes to be escaped: " -> \"
        - Newlines to be escaped: \n (actual newline) -> \\n (escaped newline)

        Unicode characters (including box-drawing characters and symbols) are preserved
        as they are valid in UTF-8 strings.

        Args:
            text: The raw string to escape

        Returns:
            The escaped string safe for KiCad S-expression format
        """
        if not isinstance(text, str):
            text = str(text)

        # Escape backslashes first (must be done before other replacements)
        text = text.replace("\\", "\\\\")

        # Escape quotes
        text = text.replace('"', '\\"')

        # Escape newlines (convert actual newlines to escaped representation)
        text = text.replace("\n", "\\n")

        # Escape carriage returns
        text = text.replace("\r", "\\r")

        # Escape tabs
        text = text.replace("\t", "\\t")

        return text

    @quick_time("Generate S-Expression")
    def generate_s_expr(self) -> list:
        """
        Create the full top-level (kicad_sch ...) list structure for this circuit.

        PERFORMANCE MONITORING: Times each major operation.
        """
        with open("/tmp/circuit_synth_debug.log", "a") as f:
            f.write(f"generate_s_expr called for circuit {self.circuit.name}\n")
        start_time = time.perf_counter()
        logger.info(
            f"🚀 GENERATE_S_EXPR: Starting schematic generation for circuit '{self.circuit.name}'"
        )
        logger.info(
            f"📊 GENERATE_S_EXPR: Components: {len(self.circuit.components)}, Nets: {len(self.circuit.nets)}"
        )
        logger.info(f"🐍 GENERATE_S_EXPR: Using Python implementation for components")

        # Add components using the new API - time this critical operation
        comp_start = time.perf_counter()
        logger.info(f"⚡ STEP 1/8: Adding {len(self.circuit.components)} components...")
        self._add_components()
        comp_time = time.perf_counter() - comp_start
        logger.info(f"✅ STEP 1/8: Components added in {comp_time*1000:.2f}ms")

        # Place components using the placement engine
        place_start = time.perf_counter()
        logger.info("⚡ STEP 2/8: Placing components...")
        self._place_components()
        place_time = time.perf_counter() - place_start
        logger.info(f"✅ STEP 2/8: Components placed in {place_time*1000:.2f}ms")

        # Add pin-level net labels
        labels_start = time.perf_counter()
        logger.info(
            f"⚡ STEP 3/8: Adding pin-level net labels for {len(self.circuit.nets)} nets..."
        )
        component_labels = self._add_pin_level_net_labels()
        self._add_no_connect_flags()
        labels_time = time.perf_counter() - labels_start
        logger.info(f"✅ STEP 3/8: Net labels added in {labels_time*1000:.2f}ms")
        logger.debug(
            f"  Label tracking: {len(component_labels)} components with labels"
        )

        # Add subcircuit sheets if needed
        sheets_start = time.perf_counter()
        subcircuit_count = (
            len(self.circuit.child_instances) if self.circuit.child_instances else 0
        )
        logger.info(f"⚡ STEP 4/8: Adding {subcircuit_count} subcircuit sheets...")
        self._add_subcircuit_sheets()
        self._add_bus_drawings()
        sheets_time = time.perf_counter() - sheets_start
        logger.info(f"✅ STEP 4/8: Subcircuit sheets added in {sheets_time*1000:.2f}ms")

        # Create ComponentUnits (bundles component + labels + bbox)
        units_start = time.perf_counter()
        logger.info(
            f"⚡ STEP 5/8: Creating ComponentUnits for {len(self.circuit.components)} components..."
        )
        component_units = self._create_component_units(component_labels)
        units_time = time.perf_counter() - units_start
        logger.info(f"✅ STEP 5/8: ComponentUnits created in {units_time*1000:.2f}ms")

        # Draw bounding boxes if enabled
        bbox_start = time.perf_counter()
        if self.draw_bounding_boxes:
            logger.info(
                f"⚡ STEP 6/8: Drawing bounding boxes for {len(component_units)} ComponentUnits..."
            )
            self._draw_component_unit_bboxes(component_units)
            bbox_time = time.perf_counter() - bbox_start
            logger.info(f"✅ STEP 6/8: Bounding boxes drawn in {bbox_time*1000:.2f}ms")
        else:
            logger.info("⏭️  STEP 6/8: Bounding boxes disabled, skipping")
            bbox_time = 0

        # Add text annotations (TextBox, TextProperty, etc.)
        self._add_annotations()

        # Polish frame margins and collision-free Reference/Value/power text placement
        from .layout_polish import polish_schematic_layout

        self.paper_size = polish_schematic_layout(
            self.schematic,
            self.paper_size,
            getattr(self, "_power_symbols_to_fix", None),
            allow_wire_extensions=self.draw_wires,
        )

        # Populate lib_symbols from the symbol cache
        lib_start = time.perf_counter()
        logger.info("⚡ STEP 7/8: Populating symbol library definitions...")
        self._populate_lib_symbols()
        lib_time = time.perf_counter() - lib_start
        logger.info(f"✅ STEP 7/8: Symbol library populated in {lib_time*1000:.2f}ms")

        total_time = time.perf_counter() - start_time

        logger.info("🏁 STEP 8/8: Schematic generation complete!")
        logger.info(f"✅ GENERATE_S_EXPR: ✅ TOTAL TIME: {total_time*1000:.2f}ms")

        # Performance breakdown
        logger.info("📈 PERFORMANCE_BREAKDOWN:")
        logger.info(
            f"  🔧 Components: {comp_time*1000:.2f}ms ({comp_time/total_time*100:.1f}%)"
        )
        logger.info(
            f"  📍 Placement: {place_time*1000:.2f}ms ({place_time/total_time*100:.1f}%)"
        )
        logger.info(
            f"  🏷️  Labels: {labels_time*1000:.2f}ms ({labels_time/total_time*100:.1f}%)"
        )
        logger.info(
            f"  📄 Sheets: {sheets_time*1000:.2f}ms ({sheets_time/total_time*100:.1f}%)"
        )
        if bbox_time > 0:
            logger.info(
                f"  📦 Bounding boxes: {bbox_time*1000:.2f}ms ({bbox_time/total_time*100:.1f}%)"
            )
        logger.info(
            f"  📚 Lib symbols: {lib_time*1000:.2f}ms ({lib_time/total_time*100:.1f}%)"
        )

        logger.info(f"⚡ PERFORMANCE: Completed in {total_time*1000:.2f}ms")

        # Return the Schematic object instead of S-expression
        return self.schematic

    @quick_time("Add Components to Schematic")
    def _add_components(self):
        """
        Add all components from the circuit using the ComponentManager.
        """
        logger.debug(f"=== ADDING COMPONENTS FOR CIRCUIT: {self.circuit.name} ===")

        # circuit.components is a list of SchematicSymbols (from circuit_loader.py Circuit class)
        # This contains only components that belong directly to THIS circuit
        direct_components = self.circuit.components

        logger.debug(f"  Number of direct components: {len(direct_components)}")

        # Track reference mapping for net updates
        self.reference_mapping = {}
        self._no_connect_pins_by_ref: Dict[str, List[str]] = {}

        for idx, comp in enumerate(direct_components):
            comp_start = time.perf_counter()
            comp_details = {
                "reference": comp.reference,
                "lib_id": comp.lib_id,
                "circuit": self.circuit.name,
            }

            logger.debug(
                f"  [{idx}] Processing component: {comp.reference} ({comp.lib_id})"
            )

            # Store the original reference
            original_ref = comp.reference

            # For reference assignment, we need to check if this should be reassigned
            # The main circuit should get lower numbers than subcircuits
            if hasattr(
                self.reference_manager, "should_reassign"
            ) and self.reference_manager.should_reassign(comp.reference):
                # Force a new reference assignment
                new_ref = self.reference_manager.get_next_reference_for_type(
                    comp.lib_id
                )
                logger.debug(
                    f"      Reassigning reference: {comp.reference} -> {new_ref}"
                )
            else:
                # Use the existing reference assignment logic
                new_ref = self.reference_manager.get_reference_for_symbol(comp)
            logger.debug(f"      Assigned reference: {new_ref}")

            # Track the mapping
            self.reference_mapping[original_ref] = new_ref
            no_connect_pins = getattr(comp, "_cs_no_connect_pins", None)
            if no_connect_pins:
                self._no_connect_pins_by_ref[new_ref] = list(no_connect_pins)

            # Extract user properties from SchematicSymbol.properties
            # At this point, comp is a SchematicSymbol loaded from JSON
            # Properties were already extracted by circuit_loader.py
            from ..property_utils import filter_user_properties

            user_properties = (
                filter_user_properties(comp.properties)
                if hasattr(comp, "properties")
                else {}
            )

            # Check if DNP flag is set via properties or flags
            dnp_value = False
            if "DNP" in user_properties:
                dnp_str = user_properties["DNP"]
                dnp_value = (
                    dnp_str.lower() in ("true", "yes", "1")
                    if isinstance(dnp_str, str)
                    else bool(dnp_str)
                )
            elif hasattr(comp, "in_bom") and not comp.in_bom:
                # If in_bom is False, component is DNP
                dnp_value = True

            logger.debug(
                f"      Component properties: {len(user_properties)} user properties"
            )
            if user_properties:
                logger.debug(f"      Property keys: {list(user_properties.keys())}")

            # Check if this is a multi-unit component
            symbol_cache = get_symbol_cache()
            symbol_def = symbol_cache.get_symbol(comp.lib_id)
            # Use 'units' attribute which contains the number of units
            unit_count = getattr(symbol_def, "units", 1) if symbol_def else 1

            logger.debug(f"      Component {comp.lib_id} has {unit_count} unit(s)")

            # Add component using the API - for multi-unit, add each unit separately
            # Time the component manager operation
            with timed_operation(
                f"add_component[{comp.lib_id}]", threshold_ms=20, details=comp_details
            ):
                # For multi-unit components, add each unit as a separate symbol instance
                if unit_count > 1:
                    logger.debug(
                        f"      Adding multi-unit component with {unit_count} units"
                    )
                    # Add each unit with a vertical offset
                    unit_spacing = (
                        12.7  # 0.5 inch (12.7mm) vertical spacing between units
                    )
                    for unit_num in range(1, unit_count + 1):
                        unit_position = (
                            comp.position.x,
                            comp.position.y + (unit_num - 1) * unit_spacing,
                        )
                        logger.debug(
                            f"        Adding unit {unit_num} at position {unit_position}"
                        )
                        api_component = self.component_manager.add_component(
                            library_id=comp.lib_id,
                            reference=new_ref,
                            value=comp.value,
                            position=unit_position,
                            placement_strategy=PlacementStrategy.AUTO,  # Position is explicit so it will be used
                            footprint=comp.footprint,
                            snap_to_grid=True,  # Snap to grid for proper alignment
                            unit=unit_num,  # Specify the unit number
                            **user_properties,  # Pass user properties
                        )

                        if api_component and unit_num == 1:
                            # Store the first unit as the main component for mapping
                            first_api_component = api_component
                else:
                    # Single-unit component - add as before
                    api_component = self.component_manager.add_component(
                        library_id=comp.lib_id,
                        reference=new_ref,
                        value=comp.value,
                        position=(comp.position.x, comp.position.y),
                        placement_strategy=PlacementStrategy.AUTO,
                        footprint=comp.footprint,
                        unit=1,  # Explicitly set unit 1
                        **user_properties,  # Pass user properties
                    )
                    first_api_component = api_component

            if first_api_component:
                # Update our mapping (use the first unit for UUID mapping)
                self.component_uuid_map[new_ref] = first_api_component.uuid

                # Update the original component reference
                comp.reference = new_ref

                # Copy additional properties to first unit
                first_api_component.rotation = comp.rotation
                # Note: unit is already set during add_component call
                first_api_component.in_bom = getattr(comp, "in_bom", True)
                first_api_component.on_board = getattr(comp, "on_board", True)
                # dnp and mirror may not exist in kicad-sch-api SchematicSymbol
                if hasattr(first_api_component, "dnp") and hasattr(comp, "dnp"):
                    first_api_component.dnp = comp.dnp
                if hasattr(first_api_component, "mirror") and hasattr(comp, "mirror"):
                    first_api_component.mirror = comp.mirror

                # Store hierarchy path and project name for instances generation
                if self.hierarchical_path:
                    first_api_component.properties["hierarchy_path"] = "/" + "/".join(
                        self.hierarchical_path
                    )

                # Store project name for the instances section in new KiCad format
                first_api_component.properties["project_name"] = self.project_name

                # CRITICAL: Store root UUID for instances path generation
                # The parser needs this to create correct instance paths
                if self.hierarchical_path and len(self.hierarchical_path) > 0:
                    root_uuid = self.hierarchical_path[0]
                    first_api_component.properties["root_uuid"] = root_uuid
                    logger.debug(f"  Storing root_uuid property: {root_uuid}")

                # Create instances for the new KiCad format (20250114+)
                # The path should contain only sheet UUIDs, not component UUID
                logger.debug(f"=== CREATING INSTANCE FOR COMPONENT {new_ref} ===")
                logger.debug(f"  Component lib_id: {comp.lib_id}")
                logger.debug(f"  Component UUID: {first_api_component.uuid}")
                logger.debug(f"  Current circuit: {self.circuit.name}")
                logger.debug(f"  Hierarchical path: {self.hierarchical_path}")
                logger.debug(
                    f"  Hierarchical path length: {len(self.hierarchical_path) if self.hierarchical_path else 0}"
                )

                # Add path validation
                if self.hierarchical_path:
                    logger.debug(f"  Path UUIDs:")
                    for i, uuid in enumerate(self.hierarchical_path):
                        logger.debug(f"    [{i}]: {uuid}")

                # CRITICAL FIX FOR KICAD ANNOTATION:
                # Component instances MUST use the FULL hierarchical path
                # This includes the root UUID + all sheet symbol UUIDs in the path
                # For KiCad to properly annotate references (avoid "?" display)
                if self.hierarchical_path and len(self.hierarchical_path) > 0:
                    # Use the FULL hierarchical path (root + all sheet symbols)
                    # The hierarchical_path contains [root_uuid, sheet_symbol_uuid, sub_sheet_symbol_uuid, ...]
                    # For USB_Port: [root_uuid, usb_port_sheet_symbol_uuid]
                    # For nested sheets like LED_Blinker: [root_uuid, esp32_mcu_sheet_symbol_uuid, led_blinker_sheet_symbol_uuid]
                    instance_path = "/" + "/".join(self.hierarchical_path)
                    logger.debug(
                        f"  Creating SUB-SHEET component instance with FULL hierarchical path: {instance_path}"
                    )
                    logger.debug(
                        f"    Full hierarchical path: {self.hierarchical_path}"
                    )
                    logger.debug(f"    Number of levels: {len(self.hierarchical_path)}")
                else:
                    # Root sheet - use schematic UUID in path
                    instance_path = f"/{self.schematic.uuid}"
                    logger.debug(
                        f"  Creating ROOT SHEET instance with path: {instance_path}"
                    )

                # Clear any existing instances that might have been added by component_manager
                # We need to control the project name ourselves
                api_component.instances.clear()

                # Create the instance
                # CRITICAL FIX: Use consistent project naming for ALL components
                # The inconsistency between component and sheet instances causes KiCad GUI annotation issues
                # UNIVERSAL SOLUTION: Always use the actual project name for consistency
                instance_project = self.project_name or "default_project"
                logger.debug(
                    f"🔧 UNIVERSAL_PROJECT_NAMING: Using consistent project name: '{instance_project}'"
                )

                instance = SymbolInstance(
                    path=instance_path,
                    reference=new_ref,
                    unit=comp.unit,
                )
                api_component.instances.append(instance)

                # Multi-unit parts: ``api_component`` is the LAST unit added, so
                # give every unit its own instance carrying its own unit number
                # (otherwise KiCad merges all units' pins into unit 1).
                _sym_def = get_symbol_cache().get_symbol(comp.lib_id)
                _units = getattr(_sym_def, "units", 1) or 1
                if _units > 1:
                    for unit_no in range(1, _units + 1):
                        unit_comp = self.component_manager.find_component_unit(
                            new_ref, unit_no
                        )
                        if unit_comp is None:
                            continue
                        unit_comp.instances.clear()
                        unit_comp.instances.append(
                            SymbolInstance(
                                path=instance_path, reference=new_ref, unit=unit_no
                            )
                        )

                logger.debug(f"  Instance created:")
                logger.debug(f"    - Path: {instance.path}")
                logger.debug(f"    - Reference: {instance.reference}")
                logger.debug(f"    - Unit: {instance.unit}")
                logger.debug(
                    f"  Total instances on component: {len(api_component.instances)}"
                )
                logger.debug(f"=== END INSTANCE CREATION FOR {new_ref} ===")

                logger.debug(
                    f"Added component {new_ref} ({comp.lib_id}) at ({comp.position.x}, {comp.position.y})"
                )
            else:
                logger.error(f"Failed to add component {comp.reference}")

        # Update net connections with new references
        logger.debug("Updating net connections with new references")
        if hasattr(self, "reference_mapping"):
            for net in self.circuit.nets:
                updated_connections = []
                for comp_ref, pin_identifier in net.connections:
                    # Use the reference mapping to find the new reference
                    if comp_ref in self.reference_mapping:
                        new_ref = self.reference_mapping[comp_ref]
                        updated_connections.append((new_ref, pin_identifier))
                    else:
                        # If not in mapping, keep the original
                        updated_connections.append((comp_ref, pin_identifier))

                net.connections = updated_connections

    def _order_placement_items_by_connectivity(
        self,
        component_bboxes: List[Tuple[str, float, float]],
        placement_key_map: Dict[str, object],
    ) -> Optional[List[Tuple[str, float, float]]]:
        """Order text-flow placement items by directed signal flow and shared nets.

        Places signal sources left of their sinks (respecting ``output``/``power_out``
        -> ``input``/``power_in`` pin directionality) and keeps strongly connected
        groups adjacent so inter-group links stay short and directly routable.
        Returns ``None`` if no cross-item non-power connectivity exists.
        """
        from collections import defaultdict
        from ..kicad_symbol_cache import SymbolLibCache

        item_map: Dict[str, Tuple[str, float, float]] = {
            k: (k, w, h) for k, w, h in component_bboxes
        }
        if len(item_map) < 2:
            return None

        # Map each component reference to its placement key
        ref_to_key: Dict[str, str] = {}
        for pg in getattr(self, "_wiring_planned", []) or []:
            if pg.key in item_map:
                for ref in pg.layout.placed:
                    ref_to_key[ref] = pg.key
        for pkey, comp in placement_key_map.items():
            if pkey in item_map:
                ref_to_key[comp.reference] = pkey

        comp_by_ref = {c.reference: c for c in self.schematic.components}
        power_net_names = {
            n.name for n in (getattr(self, "_wiring_nets", []) or []) if n.is_power
        }

        def _is_ground_name(name: str) -> bool:
            low = (name or "").strip().lower()
            return low in ("gnd", "vss", "agnd", "dgnd", "pgnd", "earth", "com", "0v") or low.startswith(
                ("gnd_", "vss_", "agnd_", "dgnd_", "pgnd_")
            )

        # Child sheet non-power net memberships
        sheet_nets: Dict[str, set] = {}
        if hasattr(self.circuit, "child_instances") and self.circuit.child_instances:
            for child in self.circuit.child_instances:
                sk = child.get("placement_ref")
                sub_circ = self.all_subcircuits.get(child["sub_name"])
                if sk in item_map and sub_circ is not None:
                    sub_nets = (
                        sub_circ.nets.values()
                        if isinstance(sub_circ.nets, dict)
                        else sub_circ.nets
                    )
                    sheet_nets[sk] = {
                        n.name
                        for n in sub_nets
                        if n.name not in power_net_names and not _is_ground_name(n.name)
                    }

        shared: Dict[str, Dict[str, int]] = defaultdict(lambda: defaultdict(int))
        dir_w: Dict[str, Dict[str, int]] = defaultdict(lambda: defaultdict(int))

        circuit_nets = (
            self.circuit.nets.values()
            if isinstance(self.circuit.nets, dict)
            else self.circuit.nets
        )
        for net in circuit_nets:
            if (
                net.name in power_net_names
                or getattr(net, "is_power", False)
                or _is_ground_name(net.name)
            ):
                continue
            touching: set = set()
            sources: set = set()
            sinks: set = set()
            for comp_ref, pin_id in net.connections:
                k = ref_to_key.get(comp_ref)
                if k is None:
                    continue
                touching.add(k)
                comp = comp_by_ref.get(comp_ref)
                if comp is None:
                    continue
                lib_data = SymbolLibCache.get_symbol_data(comp.lib_id)
                if not lib_data:
                    continue
                pin_dict = find_pin_by_identifier(lib_data.get("pins", []), pin_id)
                if not pin_dict:
                    continue
                ptype = str(pin_dict.get("type", "")).lower()
                if ptype in ("output", "power_out"):
                    sources.add(k)
                elif ptype in ("input", "power_in"):
                    sinks.add(k)
            for sk, snets in sheet_nets.items():
                if net.name in snets:
                    touching.add(sk)
                    if sources:
                        sinks.add(sk)
            if len(touching) < 2:
                continue
            tlist = sorted(touching)
            for i, u in enumerate(tlist):
                for v in tlist[i + 1 :]:
                    shared[u][v] += 1
                    shared[v][u] += 1
            for u in sources:
                for v in sinks:
                    if u != v:
                        dir_w[u][v] += 1

        if not shared and not dir_w:
            return None

        # Net directed precedence u -> v (strict majority breaks bidirectional pairs)
        prec: Dict[str, set] = {k: set() for k in item_map}
        for u, nbrs in dir_w.items():
            for v, w_uv in nbrs.items():
                if w_uv > dir_w.get(v, {}).get(u, 0):
                    prec[u].add(v)

        area = {k: w * h for k, w, h in component_bboxes}
        width = {k: w for k, w, h in component_bboxes}
        remaining = list(item_map.keys())
        ordered: List[str] = []

        while remaining:
            rem_set = set(remaining)
            in_deg = {
                k: sum(1 for p in rem_set if k in prec[p]) for k in remaining
            }
            min_in = min(in_deg.values())
            ready = [k for k in remaining if in_deg[k] == min_in]

            if not ordered:
                best = max(
                    ready,
                    key=lambda k: (
                        1 if prec[k] else 0,
                        1 if shared[k] else 0,
                        sum(shared[k].values()),
                        area[k],
                        width[k],
                        k,
                    ),
                )
            else:
                last = ordered[-1]
                best = max(
                    ready,
                    key=lambda k: (
                        sum(1 for p in ordered if k in prec[p]),
                        shared[last].get(k, 0),
                        sum(shared[p].get(k, 0) for p in ordered),
                        1 if prec[k] else 0,
                        area[k],
                        width[k],
                        k,
                    ),
                )
            ordered.append(best)
            remaining.remove(best)

        return [item_map[k] for k in ordered]

    def _place_components(self):
        """
        Use text-flow placement algorithm for component arrangement.

        Places components left-to-right, wrapping to new rows when needed.
        Automatically selects appropriate sheet size (A4 or A3).
        """
        import sys

        print("=" * 80, file=sys.stderr, flush=True)
        print(
            "🔤 TEXT-FLOW PLACEMENT _place_components() called!",
            file=sys.stderr,
            flush=True,
        )
        print("=" * 80, file=sys.stderr, flush=True)

        if not self.schematic.components:
            logger.debug("No components to place")
            print("⚠️  No components to place!", file=sys.stderr, flush=True)
            return

        start_time = time.perf_counter()
        print(
            f"🚀 PLACE_COMPONENTS: Starting placement of {len(self.schematic.components)} components",
            file=sys.stderr,
            flush=True,
        )
        print(
            f"🔤 PLACE_COMPONENTS: Using text-flow placement algorithm",
            file=sys.stderr,
            flush=True,
        )
        logger.info(
            f"🚀 PLACE_COMPONENTS: Starting placement of {len(self.schematic.components)} components"
        )
        logger.info(f"🔤 PLACE_COMPONENTS: Using text-flow placement algorithm")

        # Print current positions
        print("\n🔍 Component positions before placement:")
        for comp in self.schematic.components:
            print(f"  {comp.reference}: ({comp.position.x:.1f}, {comp.position.y:.1f})")

        # Use text-flow placement for ALL components (ignore existing positions)
        # One entry per placed *unit*: the component collection can hold a
        # multi-unit part under one reference, which left units 2..n at the
        # fixed offset they were added with, piled on top of each other.
        components_needing_placement = list(
            self.component_manager._component_index.values()
        )
        indexed = {id(c) for c in components_needing_placement}
        indexed_refs = {c.reference for c in components_needing_placement}
        for comp in self.schematic.components:
            if comp.reference not in indexed_refs and id(comp) not in indexed:
                components_needing_placement.append(comp)

        print(
            f"\n📊 Components to place with text-flow: {len(components_needing_placement)}"
        )

        logger.info(
            f"🔧 PLACE_COMPONENTS: {len(components_needing_placement)} components need placement"
        )

        # Use text-flow placement
        # placement_stage names whichever step is in flight when an exception
        # is caught below, so the error log attributes the failure to the
        # right step instead of always blaming text-flow placement (text-flow
        # placement and local-wiring group placement/routing share this one
        # try/except; a single static message can't describe both).
        placement_stage = "text-flow placement"
        try:
            from ..kicad_symbol_cache import SymbolLibCache
            from ..schematic.text_flow_placement import (
                place_with_text_flow,
                snap_to_grid,
            )
            from .symbol_geometry import SymbolBoundingBoxCalculator

            placement_start = time.perf_counter()

            # Get accurate bounding boxes using SymbolBoundingBoxCalculator
            # (same method used to draw the bbox rectangles)
            component_bboxes = []

            # Index every net connection by component ref once, so each
            # component's bounding box can be sized for its *actual*
            # attached net-label text -- without this, every pin falls
            # into calculate_bounding_box()'s "no net match" fallback
            # (a fixed 3-character placeholder) regardless of the real net
            # name's length, so any component touching a long net name
            # (routine for rail/signal names in a real board, e.g.
            # "lan9645_vdd_ah_3v3_sw") gets placed with far too little
            # room and visually overlaps its neighbor once the real label
            # is drawn later.
            connections_by_ref: dict = {}
            circuit_nets_for_sizing = (
                self.circuit.nets.values()
                if isinstance(self.circuit.nets, dict)
                else self.circuit.nets
            )
            for net in circuit_nets_for_sizing:
                for comp_ref, pin_identifier in net.connections:
                    connections_by_ref.setdefault(comp_ref, []).append(
                        (pin_identifier, net.name)
                    )

            # In wiring mode, grouped components are replaced by one item per group
            group_of: Dict[str, wiring_plan.PlannedGroup] = {}
            if self.draw_wires:
                placement_stage = "local wiring group inference"
                self._plan_local_wiring()
                placement_stage = "text-flow placement"
                group_of = {
                    ref: pg for pg in self._wiring_planned for ref in pg.layout.placed
                }
            added_groups: set = set()

            # Add components individually (multi-unit components will be placed side-by-side)
            # Create unique placement keys for multi-unit components
            placement_key_map = {}  # Maps unique placement key -> component
            # Offset of the bbox center from the symbol origin (schematic coords).
            # Label-heavy symbols have asymmetric bboxes, so the origin is not the center.
            bbox_center_offsets = {}
            for comp in components_needing_placement:
                pg = group_of.get(comp.reference)
                if pg is not None:
                    if pg.key not in added_groups:
                        added_groups.add(pg.key)
                        bbox = pg.layout.bbox
                        component_bboxes.append((pg.key, bbox.width, bbox.height))
                        logger.debug(
                            f"  {pg.key}: group bbox {bbox.width:.1f}x{bbox.height:.1f}mm"
                        )
                    continue
                # Create unique key for placement (reference + unit number)
                unit_num = getattr(comp, "unit", 1)
                placement_key = f"{comp.reference}_U{unit_num}"
                placement_key_map[placement_key] = comp

                # Get symbol library data
                lib_data = SymbolLibCache.get_symbol_data(comp.lib_id)
                if not lib_data:
                    logger.warning(
                        f"No symbol data found for {comp.lib_id}, using fallback size"
                    )
                    # Fallback to reasonable defaults
                    width, height = 10.0, 10.0
                else:
                    # Calculate accurate bounding box including pin labels for proper collision detection
                    import sys

                    print(
                        f"\n🔍 PLACEMENT: About to calculate bbox for {placement_key} ({comp.lib_id})",
                        file=sys.stderr,
                        flush=True,
                    )
                    pin_net_map = {}
                    for pin_identifier, net_name in connections_by_ref.get(
                        comp.reference, []
                    ):
                        pin_dict = find_pin_by_identifier(
                            lib_data["pins"], pin_identifier
                        )
                        if pin_dict:
                            pin_net_map[str(pin_dict.get("number", ""))] = net_name
                    min_x, min_y, max_x, max_y = (
                        SymbolBoundingBoxCalculator.calculate_bounding_box(
                            _unit_symbol_data(lib_data, unit_num),
                            include_properties=True,
                            pin_net_map=pin_net_map,
                        )
                    )
                    width = max_x - min_x
                    height = max_y - min_y
                    # Library coords are y-up, schematic coords are y-down
                    bbox_center_offsets[placement_key] = (
                        (min_x + max_x) / 2,
                        -(min_y + max_y) / 2,
                    )
                    print(
                        f"🔍 PLACEMENT: Calculated bbox for {placement_key}: {width:.2f} x {height:.2f} mm",
                        file=sys.stderr,
                        flush=True,
                    )

                component_bboxes.append((placement_key, width, height))
                logger.debug(f"  {placement_key}: bbox {width:.1f}x{height:.1f}mm")

            # Add sheets (if any)
            if (
                hasattr(self.circuit, "child_instances")
                and self.circuit.child_instances
            ):
                print(f"\n📄 Found {len(self.circuit.child_instances)} sheets to place")
                logger.debug(
                    f"Found {len(self.circuit.child_instances)} sheets to place"
                )

                for child in self.circuit.child_instances:
                    sub_name = child["sub_name"]

                    # Calculate sheet dimensions (same logic as main_generator.py)
                    sub_circ = self.all_subcircuits.get(sub_name)
                    if sub_circ:
                        pin_count = len(sub_circ.nets)

                        # Calculate height based on pin count
                        pin_spacing = 2.54
                        min_height = 20.32
                        padding = 5.08
                        calculated_height = (pin_count * pin_spacing) + (2 * padding)
                        sheet_height = max(min_height, calculated_height)

                        # Calculate width based on name and labels
                        min_width = 25.4
                        char_width = 1.5
                        name_width = len(sub_name) * char_width + 10

                        # Find longest net or bus label name
                        bus_label_lengths = [
                            len(self._bus_text(net.bus.label))
                            for net in sub_circ.nets
                            if getattr(net, "bus", None) is not None
                        ]
                        max_label_length = max(
                            [len(net.name) for net in sub_circ.nets]
                            + bus_label_lengths,
                            default=0,
                        )

                        # Calculate bbox including labels that extend beyond sheet
                        label_char_width = 1.27
                        label_width = max_label_length * label_char_width + 10

                        # Bbox width = sheet width + label extension
                        sheet_width = max(min_width, name_width)
                        bbox_width = sheet_width + label_width

                        print(
                            f"🔍 PLACEMENT: Sheet {sub_name}: sheet={sheet_width:.1f}mm, labels={label_width:.1f}mm, bbox={bbox_width:.1f}x{sheet_height:.1f}mm"
                        )
                        logger.debug(
                            f"  Sheet {sub_name}: bbox {bbox_width:.1f}x{sheet_height:.1f}mm"
                        )

                        # Store dimensions for later use
                        child["sheet_width"] = sheet_width
                        child["sheet_height"] = sheet_height
                        child["bbox_width"] = bbox_width
                        child["bbox_height"] = sheet_height
                    else:
                        # Use defaults
                        sheet_width = 50.8
                        sheet_height = 25.4
                        bbox_width = sheet_width + 20  # Add some space for labels
                        child["sheet_width"] = sheet_width
                        child["sheet_height"] = sheet_height
                        child["bbox_width"] = bbox_width
                        child["bbox_height"] = sheet_height

                    # Add to placement list using a sheet identifier
                    sheet_ref = f"SHEET_{sub_name}"
                    component_bboxes.append((sheet_ref, bbox_width, sheet_height))
                    child["placement_ref"] = sheet_ref

            # The cell text flow reserves for each item, keyed, so link
            # routing can rebuild the keepouts it placed items inside.
            reserved: Dict[str, Tuple[float, float]] = {
                key: (width, height) for key, width, height in component_bboxes
            }

            # Run text-flow placement algorithm
            # Use larger spacing to account for hierarchical labels (not included in placement bbox)
            ordered_bboxes = (
                self._order_placement_items_by_connectivity(
                    component_bboxes, placement_key_map
                )
                if self.draw_wires and self._wiring_planned and len(component_bboxes) >= 2
                else None
            )
            if ordered_bboxes is not None:
                from ..schematic.text_flow_placement import SHEET_SIZES, TextFlowPlacer

                size_rank = {s.name: i for i, s in enumerate(SHEET_SIZES)}
                probe = TextFlowPlacer(spacing=15.0)
                _, default_sheet = probe.place_components(
                    component_bboxes, preserve_order=False
                )
                _, conn_sheet = probe.place_components(
                    ordered_bboxes, preserve_order=True
                )
                if size_rank.get(conn_sheet, 99) <= size_rank.get(default_sheet, 99):
                    placements, selected_sheet = place_with_text_flow(
                        ordered_bboxes, spacing=15.0, preserve_order=True
                    )
                else:
                    placements, selected_sheet = place_with_text_flow(
                        component_bboxes, spacing=15.0
                    )
            else:
                placements, selected_sheet = place_with_text_flow(
                    component_bboxes, spacing=15.0
                )

            logger.info(f"📄 PLACE_COMPONENTS: Selected sheet size: {selected_sheet}")

            # place_with_text_flow may have picked a bigger sheet than the
            # paper_size this writer was constructed with (callers all pass
            # a fixed default) -- write that back so the schematic's own
            # (paper ...) header matches where components actually landed,
            # instead of silently drawing content past a smaller page border.
            if selected_sheet != self.paper_size:
                self.paper_size = selected_sheet
                self.schematic.set_paper_size(selected_sheet)

            # Apply placements to components and sheets
            placement_map = {ref: (x, y) for ref, x, y in placements}

            # KiCad draws hierarchical Sheetname ~3.5 mm above a sheet rectangle's
            # top edge; when a child sheet lands on the top row (y1 = 12.7 mm),
            # reserve 5.08 mm of top headroom before group/link routing so both
            # the Sheetname and the link keepout stay cleanly inside the frame.
            if (
                hasattr(self.circuit, "child_instances")
                and self.circuit.child_instances
            ):
                min_sheet_top = min(
                    (
                        placement_map[c["placement_ref"]][1]
                        - float(c.get("bbox_height", 20.32)) / 2.0
                        for c in self.circuit.child_instances
                        if c.get("placement_ref") in placement_map
                    ),
                    default=999.0,
                )
                if min_sheet_top < 17.78:
                    import math

                    dy = math.ceil((17.78 - min_sheet_top) / 2.54 - 1e-9) * 2.54
                    placement_map = {
                        k: (px, round(py + dy, 4)) for k, (px, py) in placement_map.items()
                    }

            # Apply to components (each unit placed independently using unique keys)
            for placement_key, comp in placement_key_map.items():
                if placement_key in placement_map:
                    center_x, center_y = placement_map[placement_key]
                    offset_x, offset_y = bbox_center_offsets.get(
                        placement_key, (0.0, 0.0)
                    )
                    x = snap_to_grid(center_x - offset_x)
                    y = snap_to_grid(center_y - offset_y)
                    comp.position = Point(x, y)
                    logger.debug(
                        f"      Applied position to {comp.reference} unit {getattr(comp, 'unit', 1)}: ({x}, {y})"
                    )

            if self._wiring_planned:
                placement_stage = "local wiring group placement/routing"
                self._place_and_route_groups(placement_map)

            # The link pass gets its own exception boundary: the placement
            # handler below falls back to grid placement, which would throw
            # away every group layout. A link-routing failure must only cost
            # the links, so group placement and wiring stand either way.
            try:
                self._route_sheet_links(placement_map, reserved)
            except Exception as link_error:
                logger.warning(
                    "Sheet-scope link routing failed; falling back to labels: %s",
                    link_error,
                )
                self._wiring_links = None

            placement_stage = "sheet placement"

            # Apply to sheets
            if (
                hasattr(self.circuit, "child_instances")
                and self.circuit.child_instances
            ):
                for child in self.circuit.child_instances:
                    sheet_ref = child.get("placement_ref")
                    if sheet_ref and sheet_ref in placement_map:
                        x, y = placement_map[sheet_ref]
                        child["x"] = x
                        child["y"] = y
                        print(
                            f"📄 Placed sheet {child['sub_name']} at ({x:.1f}, {y:.1f})"
                        )
                        logger.debug(
                            f"Placed sheet {child['sub_name']} at ({x:.1f}, {y:.1f})"
                        )

            placement_time = time.perf_counter() - placement_start
            logger.info(
                f"✅ PLACE_COMPONENTS: Component placement completed in {placement_time*1000:.2f}ms"
            )

            # Log final positions
            logger.debug("🔧 PLACE_COMPONENTS: Final component positions:")
            for comp in components_needing_placement:
                logger.debug(
                    f"  {comp.reference}: ({comp.position.x:.1f}, {comp.position.y:.1f})"
                )

        except Exception as e:
            placement_error_time = time.perf_counter() - start_time
            logger.error(
                f"❌ PLACE_COMPONENTS: {placement_stage.upper()} FAILED "
                f"after {placement_error_time*1000:.2f}ms: {e}"
            )
            logger.warning("🔄 PLACE_COMPONENTS: Using fallback grid placement")
            self._wiring_routed = []  # grid placement invalidates group layouts
            self._wiring_links = None  # and the link geometry built on them

            # Fallback to simple grid placement
            try:
                self.placement_engine._arrange_grid(components_needing_placement)
                logger.info("✅ PLACE_COMPONENTS: Fallback grid placement completed")
            except Exception as fallback_error:
                logger.error(
                    f"❌ PLACE_COMPONENTS: Even fallback placement failed: {fallback_error}"
                )
                # Leave components at their current positions

        total_time = time.perf_counter() - start_time
        logger.info(
            f"🏁 PLACE_COMPONENTS: ✅ PLACEMENT COMPLETE in {total_time*1000:.2f}ms"
        )

    def _plan_local_wiring(self) -> None:
        """Infer local-wiring groups for this sheet and lay them out.

        Fills ``self._wiring_planned`` (hub-relative layouts), ``self._wiring_lib``
        and ``self._wiring_nets``. Multi-unit components and components without
        symbol pin data stay ungrouped.
        """
        symbol_cache = get_symbol_cache()
        lib: Dict[str, Optional[dict]] = {}
        excluded: set = set()
        unit_seen: Dict[str, int] = {}
        for comp in self.schematic.components:
            ref = comp.reference
            unit_seen[ref] = unit_seen.get(ref, 0) + 1
            lib_data = SymbolLibCache.get_symbol_data(comp.lib_id)
            lib[ref] = lib_data
            if lib_data is not None:
                if (lib_data.get("unit_count", 1) or 1) > 1:
                    excluded.add(ref)
            else:
                symbol_def = symbol_cache.get_symbol(comp.lib_id)
                if (getattr(symbol_def, "units", 1) if symbol_def else 1) > 1:
                    excluded.add(ref)
        excluded.update(ref for ref, n in unit_seen.items() if n > 1)

        circuit_nets = (
            self.circuit.nets.values()
            if isinstance(self.circuit.nets, dict)
            else self.circuit.nets
        )
        usable = {ref: data for ref, data in lib.items() if data}
        self._wiring_nets = wiring_plan.build_net_infos(
            (
                (net.name, bool(getattr(net, "is_power", False)), net.connections)
                for net in circuit_nets
            ),
            usable,
            find_pin_by_identifier,
        )
        self._wiring_lib = usable
        self._wiring_excluded = set(excluded)
        # Multi-unit and pin-dataless refs are absent from the pin counts,
        # which is what makes find_links() refuse them as link endpoints.
        self._wiring_pin_counts = {
            ref: wiring_plan.pin_count(data)
            for ref, data in usable.items()
            if ref not in excluded
        }
        self._wiring_planned = wiring_plan.plan_groups(lib, excluded, self._wiring_nets)

    def _place_and_route_groups(self, placement_map: Dict[str, tuple]) -> None:
        """Move each planned group to its text-flow center and route its wires.

        Args:
            placement_map: Text-flow result, item key -> (center_x, center_y).
        """
        placed: List[wiring_plan.PlannedGroup] = []
        for pg in self._wiring_planned:
            if pg.key not in placement_map:
                logger.warning(f"Group {pg.key} was not placed by text-flow")
                continue
            cx, cy = placement_map[pg.key]
            layout = wiring_plan.center_layout(pg.layout, cx, cy)
            for ref, member in layout.placed.items():
                comp = self.component_manager.find_component(ref)
                if comp is None:
                    logger.warning(f"Group member {ref} not found on sheet")
                    continue
                comp.position = Point(member.x, member.y)
                comp.rotation = member.rotation
            placed.append(wiring_plan.PlannedGroup(pg.group, layout))
        self._wiring_routed = wiring_plan.route_groups(
            placed,
            self._wiring_lib,
            self._wiring_nets,
            self._globally_shared_net_names(),
        )

    def _route_sheet_links(
        self,
        placement_map: Dict[str, tuple],
        reserved: Dict[str, Tuple[float, float]],
    ) -> None:
        """Wire two-pin signal nets that span two text-flow placement items.

        Builds one ``LinkItem`` per placement item on this sheet -- a routed
        group, a standalone component, or a child sheet -- plus the position
        of every component the router may not touch, then hands the whole
        sheet to ``wiring_plan``. Multi-unit components get a keepout but no
        ``Placed`` entry: this codebase computes no per-unit pin geometry, so
        their pin positions would be wrong; the keepout is what puts their
        pins out of a link's reach.

        Does nothing (leaving ``self._wiring_links`` at ``None``) when the
        sheet has no resolvable net connectivity. Standalone components and
        child sheets are placement items whether or not a group exists, so
        this must not key off group planning.

        Fails closed: the link router has no autorouter and is only safe
        because every placement item on the sheet has a keepout, which is
        what makes the space between keepouts known-empty. If any item
        cannot be given one -- no symbol pin data, no text-flow cell --
        this logs a warning naming the item and abandons the whole pass,
        leaving ``self._wiring_links`` at ``None`` so the sheet falls back
        to labels everywhere. Routing against an incomplete obstacle map
        would instead risk a wire landing on an unseen pin and silently
        shorting two nets.

        Args:
            placement_map: Text-flow result, item key -> (center_x, center_y).
            reserved: Text-flow cell size per item key, (width, height).
        """
        if not self._wiring_nets:
            return

        group_of: Dict[str, wiring_plan.RoutedGroup] = {
            ref: routed
            for routed in self._wiring_routed
            for ref in routed.layout.placed
        }
        items: Dict[str, wiring_plan.LinkItem] = {}
        for routed in self._wiring_routed:
            key = wiring_plan.group_key(routed.group.hub)
            items[key] = wiring_plan.link_item(
                key, routed.layout.placed, [routed.layout.bbox]
            )

        pin_nets = {
            (p.ref, p.pin): net.name for net in self._wiring_nets for p in net.pins
        }
        placed: Dict[str, Placed] = {}
        for comp in self.schematic.components:
            ref = comp.reference
            lib_data = self._wiring_lib.get(ref)
            if not lib_data:
                # No pin geometry here, so no keepout can be built -- but
                # KiCad draws this symbol from its own cache (get_symbol_cache)
                # and may well give it pins. Routing on would treat that
                # symbol's cell as free space.
                logger.warning(
                    "Sheet link routing abandoned: component %s has no symbol "
                    "pin data, so it cannot be given a keepout; this sheet "
                    "falls back to labels",
                    ref,
                )
                return
            if ref not in self._wiring_excluded:
                placed[ref] = Placed(
                    ref, comp.position.x, comp.position.y, comp.rotation
                )
            if ref in group_of:
                continue  # already covered by its group's item
            key = f"{ref}_U{getattr(comp, 'unit', 1)}"
            if key not in placement_map or key not in reserved:
                logger.warning(
                    "Sheet link routing abandoned: standalone item %s has no "
                    "text-flow cell, so it cannot be given a keepout; this "
                    "sheet falls back to labels",
                    key,
                )
                return
            pin_net_map = {
                str(pin.get("number")): pin_nets[(ref, str(pin.get("number")))]
                for pin in lib_data.get("pins", [])
                if (ref, str(pin.get("number"))) in pin_nets
            }
            symbol = symbol_rect(lib_data, comp.rotation, pin_net_map, True).translated(
                comp.position.x, comp.position.y
            )
            # cell_rect rebuilds the reserved cell around the *post-snap*
            # centre text-flow wrote back, not the raw centre it reserved
            # against, so this box can sit up to 1.27 mm (half the 2.54 mm
            # snap grid) off the cell text flow actually reserved on each
            # axis. The union with the symbol rect is what keeps the keepout
            # covering the symbol regardless.
            items[key] = wiring_plan.link_item(
                key,
                [ref],
                [symbol, wiring_plan.cell_rect(*placement_map[key], *reserved[key])],
            )

        for child in getattr(self.circuit, "child_instances", None) or []:
            key = child.get("placement_ref")
            if not key or key not in placement_map:
                # Sheets have drawable pins; without a cell there is no
                # keepout to put them out of a link's reach.
                logger.warning(
                    "Sheet link routing abandoned: child sheet %s has no "
                    "text-flow cell, so it cannot be given a keepout; this "
                    "sheet falls back to labels",
                    key or child.get("sub_name", "<unnamed>"),
                )
                return
            # Same post-snap caveat as the standalone cell above, except a
            # sheet's keepout is this cell alone.
            items[key] = wiring_plan.link_item(
                key,
                (),
                [
                    wiring_plan.cell_rect(
                        *placement_map[key],
                        child["bbox_width"],
                        child["bbox_height"],
                    )
                ],
            )

        self._wiring_links = wiring_plan.route_sheet_links(
            wiring_plan.plan_links(
                items,
                self._wiring_nets,
                self._wiring_pin_counts,
                self._wiring_routed,
            ),
            items,
            placed,
            self._wiring_lib,
            self._wiring_nets,
            wiring_plan.usable_area(self.paper_size),
            self._wiring_routed,
            self._globally_shared_net_names(),
        )

    def _globally_shared_net_names(self) -> set:
        """
        Cached wrapper around globally_shared_net_names() for this writer's
        whole-project circuit registry (self.all_subcircuits includes the
        root circuit and every subcircuit at every depth).
        """
        cached = getattr(self, "_globally_shared_net_names_cache", None)
        if cached is None:
            cached = globally_shared_net_names(self.all_subcircuits.values())
            self._globally_shared_net_names_cache = cached
        return cached

    def _bus_text(self, label: str) -> str:
        """Text to write for bus label ``label``: ``{ALIAS}`` for wide group buses.

        ``label`` is a bus's own label (``BusRef.label``), which stays the key
        everywhere else in the writer; only the written text is replaced (see
        :func:`bus_labels.alias_label`). Any other text is returned unchanged.
        """
        texts = getattr(self, "_bus_label_texts_cache", None)
        if texts is None:
            texts = bus_label_texts(self.all_subcircuits.values())
            self._bus_label_texts_cache = texts
        return texts.get(label, label)

    def _add_no_connect_flags(self) -> None:
        """Put a KiCad no-connect flag on every pin marked with Component.no_connect()."""
        no_connects = self.schematic._data.setdefault("no_connects", [])
        for ref, pin_numbers in self._no_connect_pins_by_ref.items():
            comp = self.component_manager.find_component(ref)
            if comp is None:
                continue
            lib_data = SymbolLibCache.get_symbol_data(comp.lib_id)
            if not lib_data or "pins" not in lib_data:
                logger.warning(f"No pin data for {ref}; skipping its no-connect flags")
                continue
            for number in pin_numbers:
                pin_dict = find_pin_by_identifier(lib_data["pins"], number)
                if not pin_dict:
                    logger.warning(f"{ref}: no-connect pin {number} not found in symbol")
                    continue
                unit_comp = comp
                if pin_dict.get("unit"):
                    unit_comp = (
                        self.component_manager.find_component_unit(
                            ref, int(pin_dict["unit"])
                        )
                        or comp
                    )
                x, y = pin_position(
                    unit_comp.position.x,
                    unit_comp.position.y,
                    unit_comp.rotation,
                    pin_dict,
                )
                no_connects.append(
                    {
                        "uuid": str(uuid_module.uuid4()),
                        "position": {"x": round(x, 4), "y": round(y, 4)},
                    }
                )

    def _is_net_hierarchical(self, net_obj):
        """
        Check if a net should have a hierarchical label (vs local label).

        A net needs a hierarchical label if it:
        1. Is shared with the parent circuit (passed as parameter), OR
        2. Is used by any child circuit (needs to connect down to children)

        Local labels are ONLY for nets that are purely internal to this sheet.

        Args:
            net_obj: The Net object to check

        Returns:
            bool: True if net should have hierarchical label, False for local label
        """
        # A label is hierarchical exactly when its net becomes a sheet pin
        # on this sheet's symbol in a parent sheet -- the same decision the
        # parent makes (sheet_pins.shared_net_names), so every hierarchical
        # label has a matching sheet pin. Nets used only on this sheet, or
        # passed down to children, get local labels (a child's sheet pin
        # connects to a same-named local label here).
        return net_obj.name in self._parent_sheet_pin_names()

    def _parent_sheet_pin_names(self) -> set:
        """Names of the nets the parent sheet(s) expose as sheet pins for this circuit."""
        cached = getattr(self, "_parent_sheet_pin_names_cache", None)
        if cached is None:
            cached = set()
            for parent, child_info in parent_instances(
                self.circuit, self.all_subcircuits
            ):
                cached.update(
                    shared_net_names(parent, child_info, self.all_subcircuits)
                )
            self._parent_sheet_pin_names_cache = cached
        return cached

    def _add_power_symbol(
        self,
        lib_id: str,
        reference: str,
        value: str,
        position: Tuple[float, float],
        rotation: float = 0.0,
    ) -> Optional[str]:
        """
        Add a KiCad power symbol component.

        Args:
            lib_id: Power symbol library ID (e.g., "power:GND")
            reference: Power symbol reference (e.g., "#PWR01")
            value: Net name (e.g., "GND")
            position: (x, y) position to place symbol
            rotation: Rotation angle in degrees (default: 0.0)

        Returns:
            UUID of the created power symbol, or None if failed

        Example:
            >>> self._add_power_symbol("power:GND", "#PWR01", "GND", (100, 100), rotation=180)
        """
        logger.debug(
            f"Adding power symbol {lib_id} at {position} with value '{value}' rotation={rotation}"
        )

        try:
            # Add power symbol as a component
            # Power symbols must be placed exactly at pin positions, not snapped to grid
            power_comp = self.component_manager.add_component(
                library_id=lib_id,
                reference=reference,
                value=value,
                position=position,
                placement_strategy=PlacementStrategy.AUTO,
                footprint="",  # Power symbols have no footprint
                snap_to_grid=False,  # Power symbols need exact positioning at pin locations
            )

            if power_comp:
                # Set rotation after creation
                power_comp.rotation = rotation

                # Power symbols are always in BOM but not on board
                power_comp.in_bom = True
                power_comp.on_board = True
                power_comp.dnp = False

                # Fix Value property position - kicad-sch-api places it incorrectly
                # The Value should be positioned based on symbol rotation:
                # - 0° (up): Value above symbol
                # - 90° (left): Value to the left
                # - 180° (down): Value below symbol
                # - 270° (right): Value to the right
                # Standard offset is ~5.08mm from symbol center
                if (
                    hasattr(power_comp, "properties")
                    and "Value" in power_comp.properties
                ):
                    value_prop = power_comp.properties["Value"]
                    if hasattr(value_prop, "position"):
                        # Calculate correct position based on rotation
                        offset = (
                            5.08  # Standard KiCad offset for power symbol value text
                        )

                        if rotation == 0:  # Pointing up
                            value_prop.position = Point(
                                position[0], position[1] - offset
                            )
                        elif rotation == 90:  # Pointing left
                            value_prop.position = Point(
                                position[0] - offset, position[1]
                            )
                        elif rotation == 180:  # Pointing down
                            value_prop.position = Point(
                                position[0], position[1] + offset
                            )
                        elif rotation == 270:  # Pointing right
                            value_prop.position = Point(
                                position[0] + offset, position[1]
                            )

                logger.debug(
                    f"Created power symbol {reference} (UUID: {power_comp.uuid}) rotation={rotation}"
                )

                # Track power symbol for post-processing text positions
                if not hasattr(self, "_power_symbols_to_fix"):
                    self._power_symbols_to_fix = []
                self._power_symbols_to_fix.append(
                    {
                        "uuid": power_comp.uuid,
                        "position": position,
                        "rotation": rotation,
                        "value": value,
                        "lib_id": lib_id,  # Track symbol type for text positioning
                    }
                )

                return power_comp.uuid
            else:
                logger.warning(f"Failed to create power symbol {reference}")
                return None

        except Exception as e:
            logger.error(f"Error creating power symbol {reference}: {e}")
            return None

    def _fix_power_symbol_text_positions(self, sch_file_path: str):
        """
        Post-process schematic file to fix power symbol Value property positions.
        kicad-sch-api doesn't expose property positioning API, so we fix it in the file.
        """
        if not hasattr(self, "_power_symbols_to_fix") or not self._power_symbols_to_fix:
            return

        logger.debug(
            f"Fixing Value positions for {len(self._power_symbols_to_fix)} power symbols..."
        )

        import re

        with open(sch_file_path, "r") as f:
            content = f.read()

        for symbol_info in self._power_symbols_to_fix:
            uuid = symbol_info["uuid"]
            pos = symbol_info["position"]
            rotation = symbol_info["rotation"]
            value = symbol_info["value"]
            lib_id = symbol_info.get("lib_id", "")

            # Calculate correct Value position based on rotation AND symbol type
            offset = 5.08  # Standard KiCad offset

            # GND-type symbols point DOWN by default, so invert the offset direction
            is_gnd_type = "GND" in lib_id or "VSS" in lib_id

            if rotation == 0:
                if is_gnd_type:
                    # GND at rotation 0 points DOWN, text goes below
                    value_x, value_y = pos[0], pos[1] + offset
                else:
                    # VCC at rotation 0 points UP, text goes above
                    value_x, value_y = pos[0], pos[1] - offset
            elif rotation == 90:
                if is_gnd_type:
                    # GND at rotation 90 points LEFT, text goes right (away from symbol)
                    value_x, value_y = pos[0] + offset, pos[1]
                else:
                    # VCC at rotation 90 points RIGHT, text goes left (away from symbol)
                    value_x, value_y = pos[0] - offset, pos[1]
            elif rotation == 180:
                if is_gnd_type:
                    # GND at rotation 180 points UP, text goes above
                    value_x, value_y = pos[0], pos[1] - offset
                else:
                    # VCC at rotation 180 points DOWN, text goes below
                    value_x, value_y = pos[0], pos[1] + offset
            elif rotation == 270:
                if is_gnd_type:
                    # GND at rotation 270 points RIGHT, text goes left (away from symbol)
                    value_x, value_y = pos[0] - offset, pos[1]
                else:
                    # VCC at rotation 270 points LEFT, text goes right (away from symbol)
                    value_x, value_y = pos[0] + offset, pos[1]
            else:
                continue  # Skip non-cardinal angles

            # Find this symbol's Value property and fix the position
            # Pattern: Find the symbol with this UUID, then find its Value property
            symbol_pattern = rf'(\(symbol.*?uuid "{uuid}".*?property "Value" "{re.escape(value)}".*?\(at )[\d.]+\s+[\d.]+(\s+[\d.]+\))'

            def replace_value_position(match):
                return f"{match.group(1)}{value_x} {value_y}{match.group(2)}"

            content = re.sub(
                symbol_pattern, replace_value_position, content, flags=re.DOTALL
            )

        # Write back
        with open(sch_file_path, "w") as f:
            f.write(content)

        logger.debug(f"Fixed Value positions in {sch_file_path}")
        self._power_symbols_to_fix = []  # Clear for next use

    def _append_net_label(
        self, net, net_name: str, global_x: float, global_y: float, global_angle: float
    ) -> Label:
        """Append one signal-net label (type per ``_is_net_hierarchical``) at a point.

        Args:
            net: The circuit net object.
            net_name: Label text.
            global_x: Label x in schematic coordinates.
            global_y: Label y in schematic coordinates.
            global_angle: Label rotation in degrees (direction the label points).

        Returns:
            The created label.
        """
        # Determine label type: hierarchical if shared with parent OR used by children
        # Local labels are ONLY for nets that are purely internal to this sheet
        # Bus members always get local labels: they connect by name to the
        # sheet's vector bus label, not through their own sheet pins.
        is_hierarchical = getattr(
            net, "bus", None
        ) is None and self._is_net_hierarchical(net)
        label_type = LabelType.HIERARCHICAL if is_hierarchical else LabelType.LOCAL

        # Create label using the API
        label = Label(
            uuid=str(uuid_module.uuid4()),
            position=Point(global_x, global_y),
            text=net_name,
            label_type=label_type,
            rotation=float(global_angle),
        )

        # Add to schematic _data directly to bypass kicad-sch-api methods
        if not hasattr(self.schematic, "_data"):
            self.schematic.labels.append(label)
        else:
            # Hierarchical labels go in separate list
            if label.label_type == LabelType.HIERARCHICAL:
                if "hierarchical_labels" not in self.schematic._data:
                    self.schematic._data["hierarchical_labels"] = []

                # Use canonical justification calculation from label_utils
                from ..schematic.label_utils import calculate_hierarchical_label_justify

                justify = calculate_hierarchical_label_justify(label.rotation)

                label_dict = {
                    "uuid": label.uuid,
                    "position": {"x": label.position.x, "y": label.position.y},
                    "text": label.text,
                    "rotation": label.rotation,
                    "size": label.size,
                    "shape": (
                        label.shape if label.shape else "input"
                    ),  # Default to "input" if None
                    "justify": justify,
                }
                self.schematic._data["hierarchical_labels"].append(label_dict)
            else:
                if "labels" not in self.schematic._data:
                    self.schematic._data["labels"] = []
                from ..schematic.label_utils import calculate_hierarchical_label_justify

                justify_h = calculate_hierarchical_label_justify(label.rotation)
                label_dict = {
                    "uuid": label.uuid,
                    "position": {"x": label.position.x, "y": label.position.y},
                    "text": label.text,
                    "label_type": (
                        label.label_type.value
                        if hasattr(label.label_type, "value")
                        else label.label_type
                    ),
                    "rotation": label.rotation,
                    "size": label.size,
                    "justify_h": justify_h,
                    "justify_v": "bottom",
                }
                self.schematic._data["labels"].append(label_dict)

        return label

    def _add_pin_level_net_labels(self):
        """
        Add local net labels or power symbols at component pins for all nets.

        For power nets (is_power=True):
            - Generate KiCad power symbol components
            - Use #PWR reference prefix
            - Creates global connection (not sheet-local)

        For regular nets:
            - Generate hierarchical labels (current behavior)
            - Sheet-local connection

        Returns:
            Dict[str, List[Label]]: Mapping of component reference to list of labels created for it.
                                   Example: {"U1": [Label("RUN"), Label("USB_DP"), ...], "C1": [...]}
        """
        logger.debug(f"Adding pin-level net labels for circuit '{self.circuit.name}'.")

        # Track which labels belong to which component
        component_labels = {}  # Dict[str, List[Label]]
        # Stage 2 bus wiring (_plan_bus_rows) removes the labels of the pins
        # it wires, by (ref, pin number), from the sheet and from here.
        self._component_labels = component_labels
        self._pin_labels = {}

        # Counter for power symbol references (#PWR01, #PWR02, etc.)
        power_symbol_counter = 1

        # Get component lookup from the API
        # Handle both dict and list forms of .nets
        circuit_nets = (
            self.circuit.nets.values()
            if isinstance(self.circuit.nets, dict)
            else self.circuit.nets
        )

        # Pins joined by local wires get no label of their own (wiring mode)
        wired_pins = wiring_plan.wired_pin_set(self._wiring_routed, self._wiring_links)
        dp_labelled: set = set()  # wired differential-pair nets already labelled

        for net in circuit_nets:
            net_name = net.name
            logger.debug(
                f"Processing net '{net_name}' with {len(net.connections)} connections"
            )

            for comp_ref, pin_identifier in net.connections:
                label_start = time.perf_counter()
                label_details = {
                    "net": net_name,
                    "component": comp_ref,
                    "pin": str(pin_identifier),
                }

                # Don't use reference mapping here - net connections have already been updated
                actual_ref = comp_ref

                # Find component using the API
                comp = self.component_manager.find_component(actual_ref)

                if not comp:
                    logger.debug(f"Component {actual_ref} not found for net {net_name}")
                    continue

                # Get pin position from library data
                # Time symbol data lookup
                sym_start = time.perf_counter()
                lib_data = SymbolLibCache.get_symbol_data(comp.lib_id)
                sym_time = (time.perf_counter() - sym_start) * 1000
                if PERF_DEBUG and sym_time > 10:
                    log_symbol_lookup(
                        comp.lib_id, lib_data is not None, sym_time, "SymbolLibCache"
                    )

                if not lib_data or "pins" not in lib_data:
                    logger.warning(
                        f"No pin data found for component {comp_ref} ({comp.lib_id})"
                    )
                    continue

                # Find the pin
                pin_dict = find_pin_by_identifier(lib_data["pins"], pin_identifier)

                if not pin_dict:
                    logger.warning(
                        f"Pin {pin_identifier} not found for component {comp_ref} in net {net_name}"
                    )
                    continue

                if (actual_ref, str(pin_dict.get("number"))) in wired_pins:
                    # A wired net gets no label, so KiCad names it after a pin
                    # ("Net-(U11-S0_TXP)"). Differential-pair legs must keep
                    # their <pair>_P/_N name -- KiCad's diff-pair router, DRC
                    # skew rules and external routers pair nets by name -- so
                    # each wired pair leg keeps exactly one label.
                    if not getattr(net, "differential_pair", None) or net_name in dp_labelled:
                        continue
                    dp_labelled.add(net_name)

                # Multi-unit parts: the label belongs on the unit that owns the pin
                pin_unit = pin_dict.get("unit")
                if pin_unit:
                    comp = (
                        self.component_manager.find_component_unit(
                            actual_ref, int(pin_unit)
                        )
                        or comp
                    )

                pin_angle = float(pin_dict.get("orientation", 0.0))

                logger.debug(f"INITIAL LABEL: {actual_ref} pin {pin_identifier}")
                logger.debug(f"  pin_dict: {pin_dict}")
                logger.debug(
                    f"  component position: ({comp.position.x}, {comp.position.y})"
                )
                logger.debug(f"  component rotation: {comp.rotation}°")

                # This call site is shared by label mode and wire mode: it
                # runs unconditionally for every net connection. local_wiring's
                # pin_position() uses the opposite rotation sign convention
                # from GeometryUtils.calculate_pin_label_position_from_dict()
                # (see the divergence comment at geometry_utils.py:315); they
                # only agree at rotation 0/180. In label mode, comp.rotation
                # is currently always 0 here -- nothing in the fresh-generation
                # label-mode path can set an ordinary component's rotation.
                # That invariant is pinned by
                # test_label_mode_pin_position_sees_only_zero_rotation in
                # tests/generation/test_kicad_oracle.py; if it ever fails,
                # this call site -- not local_wiring's convention -- is what
                # needs to change.
                global_x, global_y = pin_position(
                    comp.position.x, comp.position.y, comp.rotation, pin_dict
                )

                # Calculate label angle (opposite to pin orientation for correct text direction)
                # Pin orientation indicates direction pin points FROM component
                # Label needs opposite angle to point toward connection (text reads correctly)
                label_angle = (pin_angle + 180) % 360
                global_angle = (label_angle + comp.rotation) % 360

                logger.debug(f"  → label position: ({global_x}, {global_y})")
                logger.debug(f"  → label angle: {global_angle}°")

                # Check if this is a power net
                if (
                    hasattr(net, "is_power")
                    and net.is_power
                    and hasattr(net, "power_symbol")
                ):
                    # Generate power symbol instead of hierarchical label
                    power_ref = f"#PWR0{power_symbol_counter:02d}"
                    power_symbol_counter += 1

                    logger.debug(
                        f"Generating power symbol {power_ref} for net {net_name} "
                        f"at component {actual_ref}.{pin_identifier}"
                    )

                    # Place power symbol directly at pin location
                    # The power symbol's connection point should be exactly at the pin
                    power_x = global_x
                    power_y = global_y

                    # DEBUG: Log power symbol placement (uncomment for debugging)
                    # logger.debug(f"POWER SYMBOL: {power_ref} for {net_name} - "
                    #             f"placing at ({power_x}, {power_y}) from pin {actual_ref}.{pin_identifier}")

                    # Power symbols use hierarchical label rotation with -90° adjustment
                    # Different power symbols have different internal pin orientations:
                    # - VCC/positive: pin at 90° (UP) - use (global_angle - 90)
                    # - GND/negative: pin at 270° (DOWN) - need +180° to flip
                    base_rotation = (global_angle - 90) % 360

                    # Check if this is a GND-type symbol (inverted)
                    if "GND" in net.power_symbol or "VSS" in net.power_symbol:
                        # GND symbols are inverted, need 180° flip
                        power_rotation = float((base_rotation + 180) % 360)
                    else:
                        power_rotation = float(base_rotation)

                    # DEBUG: Log pin angle calculation (uncomment for debugging)
                    # logger.debug(f"POWER SYMBOL ROTATION: {net_name} on {actual_ref}.{pin_identifier}")
                    # logger.debug(f"   pin_angle={pin_angle}° comp.rotation={comp.rotation}°")
                    # logger.debug(f"   label_angle={(pin_angle + 180) % 360}° global_angle={global_angle}°")
                    # logger.debug(f"   → power_rotation={power_rotation}°")

                    # Add power symbol at offset position
                    self._add_power_symbol(
                        lib_id=net.power_symbol,
                        reference=power_ref,
                        value=net_name,
                        position=(power_x, power_y),
                        rotation=power_rotation,
                    )

                    # Power symbols don't create labels - skip the rest
                    continue

                label = self._append_net_label(
                    net, net_name, global_x, global_y, global_angle
                )

                # Track that this label belongs to this component
                if actual_ref not in component_labels:
                    component_labels[actual_ref] = []
                component_labels[actual_ref].append(label)

                label_time = (time.perf_counter() - label_start) * 1000
                if PERF_DEBUG and label_time > 5:
                    log_net_label_creation(
                        net_name, actual_ref, str(pin_identifier), label_time
                    )
                logger.debug(
                    f"Added hierarchical label for net {net_name} at component {actual_ref}.{pin_identifier}"
                )
                self._pin_labels[(actual_ref, str(pin_dict.get("number")))] = label

        if self._wiring_routed or self._wiring_links:
            self._add_local_wiring({net.name: net for net in circuit_nets})

        return component_labels

    def _add_bus_hierarchical_labels(self) -> None:
        """Add one vector hierarchical label per bus shared with the parent sheet."""
        from ..schematic.label_utils import calculate_hierarchical_label_justify

        buses = buses_shared_with_parent(self.circuit, self.all_subcircuits)
        if not buses:
            return
        if "hierarchical_labels" not in self.schematic._data:
            self.schematic._data["hierarchical_labels"] = []
        # Rotation 0: the flag sits at the anchor and the text runs right, so
        # the label stays inside the drawing frame (a 180-degree label at the
        # frame corner would run left across the border). y = 15.24 keeps them
        # above the pin labels of a typical top component row (y ~ 25 mm).
        rotation = 0.0
        for k, ref in enumerate(buses):
            self.schematic._data["hierarchical_labels"].append(
                {
                    "uuid": str(uuid_module.uuid4()),
                    "position": {"x": 25.4, "y": 15.24 + 2.54 * k},
                    "text": self._bus_text(ref.label),
                    "rotation": rotation,
                    "size": 1.27,
                    "shape": "bidirectional",
                    "justify": calculate_hierarchical_label_justify(rotation),
                }
            )
            logger.debug(f"Added bus hierarchical label {ref.label}")

    def _pinned_net_names(self, include_child_sheets: bool) -> Set[str]:
        """Nets with a component pin on this sheet, optionally plus child-sheet nets.

        Args:
            include_child_sheets: Also count nets that continue into a child
                sheet of this sheet (its sheet pins).
        """
        nets = (
            self.circuit.nets.values()
            if isinstance(self.circuit.nets, dict)
            else self.circuit.nets
        )
        pinned = {net.name for net in nets if getattr(net, "connections", None)}
        if include_child_sheets:
            for child_info in self.circuit.child_instances or []:
                pinned.update(
                    shared_net_names(self.circuit, child_info, self.all_subcircuits)
                )
        return pinned

    def _append_local_label(
        self, text: str, x: float, y: float, rotation: float
    ) -> None:
        """Append a local label dict in the same format as ``_append_net_label``."""
        from ..schematic.label_utils import calculate_hierarchical_label_justify

        self.schematic._data.setdefault("labels", []).append(
            {
                "uuid": str(uuid_module.uuid4()),
                "position": {"x": x, "y": y},
                "text": text,
                "label_type": LabelType.LOCAL.value,
                "rotation": float(rotation),
                "size": 1.27,
                "justify_h": calculate_hierarchical_label_justify(rotation),
                "justify_v": "bottom",
            }
        )

    def _write_bus_drawing(
        self, drawing: BusDrawing, hierarchical: bool, named: bool = True
    ) -> None:
        """Write one bus stub to the sheet's ``_data``.

        Bus segments go to ``wires`` as two-point ``wire_type="bus"`` entries
        (KiCad refuses longer buses), bus entries to ``bus_entries``, member
        wires to ``wires`` and member labels through ``_append_net_label``.
        The bus is named by a local label at ``drawing.bus_label`` or, with
        ``hierarchical=True``, by a bidirectional hierarchical label at
        ``drawing.anchor`` pointing away from the bus.

        Every drawing is built from the drawn bus text (:meth:`_bus_text`,
        e.g. ``{ALIAS}``), so its geometry matches what is written.

        Args:
            drawing: Stub geometry in sheet coordinates.
            hierarchical: True on a child sheet (the stub carries the sheet's
                hierarchical label), False on the parent.
            named: False writes no bus label at all (the bus is named
                elsewhere on its net).
        """
        data = self.schematic._data
        wires = data.setdefault("wires", [])
        for x1, y1, x2, y2 in drawing.bus_segments:
            wires.append(
                {
                    "uuid": str(uuid_module.uuid4()),
                    "points": [{"x": x1, "y": y1}, {"x": x2, "y": y2}],
                    "wire_type": "bus",
                }
            )
        entries = data.setdefault("bus_entries", [])
        for ax, ay, sx, sy in drawing.entries:
            entries.append(
                {
                    "uuid": str(uuid_module.uuid4()),
                    "position": {"x": ax, "y": ay},
                    "size": {"x": sx, "y": sy},
                    "stroke_width": 0.0,
                    "stroke_type": "default",
                }
            )
        for x1, y1, x2, y2 in drawing.member_wires:
            wires.append(
                {
                    "uuid": str(uuid_module.uuid4()),
                    "points": [{"x": x1, "y": y1}, {"x": x2, "y": y2}],
                }
            )
        nets = (
            self.circuit.nets.values()
            if isinstance(self.circuit.nets, dict)
            else self.circuit.nets
        )
        nets_by_name = {net.name: net for net in nets}
        for lab in drawing.member_labels:
            self._append_net_label(
                nets_by_name.get(lab.text), lab.text, lab.x, lab.y, lab.rotation
            )
        if not named:
            return
        if hierarchical:
            # Point away from the bus: the opposite of the lead's direction.
            self._append_hierarchical_label(
                bus_drawing.LabelSpec(
                    drawing.bus_label.text,
                    *drawing.anchor,
                    bus_drawing.hierarchical_rotation(drawing),
                )
            )
        else:
            lab = drawing.bus_label
            self._append_local_label(lab.text, lab.x, lab.y, lab.rotation)

    def _append_hierarchical_label(self, lab: bus_drawing.LabelSpec) -> None:
        """Write a bidirectional bus hierarchical label to the sheet's ``_data``.

        Args:
            lab: Anchor, text and rotation (the direction the label points
                away from its bus).
        """
        from ..schematic.label_utils import calculate_hierarchical_label_justify

        self.schematic._data.setdefault("hierarchical_labels", []).append(
            {
                "uuid": str(uuid_module.uuid4()),
                "position": {"x": lab.x, "y": lab.y},
                "text": lab.text,
                "rotation": lab.rotation,
                "size": 1.27,
                "shape": "bidirectional",
                "justify": calculate_hierarchical_label_justify(lab.rotation),
            }
        )

    def _bus_obstacles(
        self, exclude_refs: AbstractSet[str] = frozenset()
    ) -> Tuple[List[Rect], Dict[str, Rect]]:
        """Collision data for bus drawings: every box on the sheet so far.

        Used by the sheet-pin stubs, the parent joins and the routes to a
        hub row. Hub rows themselves use the tighter :meth:`_row_obstacles`.

        Args:
            exclude_refs: References whose symbol box (with margins) and
                routed group box stay out of the obstacles, for a drawing
                that is wired to their pins. Their body and pins
                (``content_rects``) still count.

        Returns:
            ``(obstacles, keepout per reference)``. Obstacles are the boxes of
            all drawn elements (``layout_polish.content_rects``), each
            component's symbol box with pin-label and property margins, and
            every routed group's layout box. The keepout of a reference is
            its own symbol box (all its units).
        """
        from .layout_polish import content_rects

        obstacles = content_rects(
            self.schematic, getattr(self, "_power_symbols_to_fix", None) or []
        )
        nets = (
            self.circuit.nets.values()
            if isinstance(self.circuit.nets, dict)
            else self.circuit.nets
        )
        pin_nets: Dict[Tuple[str, str], str] = {}
        for net in nets:
            for ref, pin in getattr(net, "connections", None) or []:
                pin_nets[(ref, str(pin))] = net.name
        keepouts: Dict[str, Rect] = {}
        for comp in self.schematic.components:
            lib_data = SymbolLibCache.get_symbol_data(comp.lib_id)
            if not lib_data:
                continue
            unit_data = _unit_symbol_data(lib_data, int(getattr(comp, "unit", 1) or 1))
            net_map = {}
            for pin in unit_data.get("pins", []):
                for key in (str(pin.get("number")), str(pin.get("name"))):
                    if (comp.reference, key) in pin_nets:
                        net_map[str(pin.get("number"))] = pin_nets[
                            (comp.reference, key)
                        ]
            rect = symbol_rect(unit_data, comp.rotation, net_map, True).translated(
                comp.position.x, comp.position.y
            )
            prev = keepouts.get(comp.reference)
            keepouts[comp.reference] = prev.union(rect) if prev else rect
            if comp.reference not in exclude_refs:
                obstacles.append(rect)
        obstacles.extend(
            routed.layout.bbox
            for routed in self._wiring_routed
            if not exclude_refs & set(routed.layout.placed)
        )
        return obstacles, keepouts

    def _row_obstacles(self, exclude_refs: AbstractSet[str]) -> List[Rect]:
        """Collision boxes for a row drawing: what is really drawn on the sheet.

        Unlike :meth:`_bus_obstacles` this uses no symbol keep-outs with
        pin-label and property margins: the real pin labels are already in
        the sheet's labels (``layout_polish.content_rects``), so the margins
        would count them twice and block rows that fit. Each regular
        component's Reference and Value text is added at its library
        default position (``kicad_sch_api`` places them there until layout
        polish moves them). Routed groups' layout boxes count unless they
        hold one of ``exclude_refs``.
        """
        from kicad_sch_api.core.property_positioning import get_property_position

        from .layout_polish import _is_power_component, _property_rect, content_rects

        obstacles = content_rects(
            self.schematic, getattr(self, "_power_symbols_to_fix", None) or []
        )
        for comp in self.schematic.components:
            if _is_power_component(comp):
                continue  # content_rects already boxes its value
            for name, text in (("Reference", comp.reference), ("Value", comp.value)):
                if not text:
                    continue
                x, y, _ = get_property_position(
                    comp.lib_id,
                    name,
                    (float(comp.position.x), float(comp.position.y)),
                    float(comp.rotation or 0.0),
                )
                dx = x - float(comp.position.x)
                justify = "left" if dx > 0.01 else "right" if dx < -0.01 else "center"
                obstacles.append(_property_rect(x, y, str(text), justify))
        obstacles.extend(
            routed.layout.bbox
            for routed in self._wiring_routed
            if not exclude_refs & set(routed.layout.placed)
        )
        return obstacles

    def _bus_member_pins(
        self, refs: AbstractSet[str], members: Sequence[str]
    ) -> List[Tuple[str, str, str, float, float, Tuple[int, int]]]:
        """Every pin of ``refs`` on a net in ``members``.

        Returns:
            ``(ref, pin number, net, x, y, outward)`` per pin, in net order.
        """
        nets = (
            self.circuit.nets.values()
            if isinstance(self.circuit.nets, dict)
            else self.circuit.nets
        )
        wanted = set(members)
        out = []
        for net in nets:
            if net.name not in wanted:
                continue
            for ref, pin_id in net.connections:
                if ref not in refs:
                    continue
                comp = self.component_manager.find_component(ref)
                lib_data = SymbolLibCache.get_symbol_data(comp.lib_id) if comp else None
                if not lib_data:
                    continue
                pin = find_pin_by_identifier(lib_data.get("pins", []), pin_id)
                if not pin:
                    continue
                if pin.get("unit"):
                    comp = (
                        self.component_manager.find_component_unit(
                            ref, int(pin["unit"])
                        )
                        or comp
                    )
                x, y = pin_position(
                    comp.position.x, comp.position.y, comp.rotation, pin
                )
                out.append(
                    (
                        ref,
                        str(pin.get("number")),
                        net.name,
                        x,
                        y,
                        pin_outward(comp.rotation, pin),
                    )
                )
        return out

    def _add_bus_drawings(self) -> None:
        """Draw the sheet's bus stubs: one per bus crossing a sheet boundary.

        A stub carries each bus this sheet shares with its parent: these go
        left of everything already on the sheet (components, labels, wires,
        child sheets), stacked top to bottom; layout polish later shifts the
        sheet back inside the frame. A boundary stub has an entry and member
        label for every member with a pin on this sheet (a member only
        passing through into a child sheet stays inside the bus). A bus that
        crosses no sheet boundary here gets no drawing; its members keep
        their pin labels. With ``bus_drawing.ENABLED`` False the
        free-floating hierarchical labels of earlier versions are written
        instead.

        Stage 2 (``draw_wires=True``, :meth:`_plan_bus_rows`): the bus hub
        of a bus crossing a sheet boundary is wired straight to its member
        pins (a hub row); the members on that row get no entry at the
        boundary stubs, and each boundary stub of the bus is routed to the
        hub's row where a clean path exists. On
        a child sheet the hub row replaces the stub where it fits
        (:meth:`_try_bus_row`): its lead carries the other members' entries
        and the hierarchical label.

        A pass-through sheet (the bus comes from the parent and goes on into
        a child sheet here, :meth:`_pass_through_buses`) draws no separate
        child stub: its hierarchical label ends a 2.54 mm lead on the bus
        joined to the child's sheet pin (:meth:`_join_parent_bus`). A hub row
        joined to no sheet pin carries its bus label at its lead end.
        """
        if not bus_drawing.ENABLED:
            self._add_bus_hierarchical_labels()
            return
        rows: List[Tuple[str, FrozenSet[str], BusDrawing]] = []
        hub_rows: Dict[str, BusDrawing] = {}
        hier_rows: Set[str] = set()
        through = self._pass_through_buses()
        if self.draw_wires:
            rows, hub_rows, hier_rows = self._plan_bus_rows(through)
        row_members: Dict[str, Set[str]] = {}
        for label, _, drawing in rows:
            row_members.setdefault(label, set()).update(
                lab.text for lab in drawing.member_labels
            )
        pending = [drawing for _, _, drawing in rows]
        hier_done, loose_hubs = self._add_deferred_parent_stubs(
            row_members, hub_rows, pending, through
        )
        self._add_child_bus_stubs(
            row_members, hub_rows, pending, hier_rows | hier_done, set(through)
        )
        for i, (label, refs, drawing) in enumerate(rows):
            if drawing is hub_rows.get(label) and label in loose_hubs:
                drawing = bus_drawing.label_at_lead_end(drawing)
                rows[i] = (label, refs, drawing)
                logger.info(
                    f"Hub row of bus {self._bus_text(label)} is joined to no "
                    f"sheet pin; its bus label moves to the lead end at "
                    f"{drawing.anchor} (label join)"
                )
        for label, refs, drawing in rows:
            self._write_bus_drawing(drawing, hierarchical=label in hier_rows)
            logger.info(
                f"Wired bus {self._bus_text(label)} straight to the pins of "
                f"{sorted(refs)}: {len(drawing.entries)} entries"
                + (", hierarchical label at its lead" if label in hier_rows else "")
            )

    def _pass_through_buses(self) -> Dict[str, BusRef]:
        """Buses shared with the parent that also continue into a child sheet here.

        Their hierarchical label is joined to the bus at the child's sheet
        pin (:meth:`_join_parent_bus`), not drawn as a separate stub.

        Returns:
            Bus label -> bus, for each bus with a held-back child sheet pin.
        """
        child_pins = {
            label
            for stub_pins, _, _ in self._deferred_parent_stubs
            for _, _, label, _ in stub_pins
        }
        return {
            ref.label: ref
            for ref in buses_shared_with_parent(self.circuit, self.all_subcircuits)
            if ref.label in child_pins
        }

    def _child_stub_members(
        self, ref: BusRef, row_members: Dict[str, Set[str]]
    ) -> List[str]:
        """Members of ``ref`` the child-side drawing of the bus gives an entry.

        Those crossing into the parent with a component pin on this sheet,
        except the ones already wired at a pin row, in bus order.
        """
        crossing: Set[str] = set()
        for parent, child_info in parent_instances(self.circuit, self.all_subcircuits):
            crossing.update(shared_net_names(parent, child_info, self.all_subcircuits))
        nets = (
            self.circuit.nets.values()
            if isinstance(self.circuit.nets, dict)
            else self.circuit.nets
        )
        names = [
            net.name
            for net in nets
            if getattr(net, "bus", None) is not None
            and net.bus.name == ref.name
            and net.name in crossing
            and net.name not in row_members.get(ref.label, ())
        ]
        # Members passing through into a child sheet get no entry (spec
        # ruling R5: KiCad flags their labels as dangling).
        pinned = self._pinned_net_names(include_child_sheets=False)
        return members_with_pins(ref, names, pinned)

    def _add_child_bus_stubs(
        self,
        row_members: Dict[str, Set[str]],
        hub_rows: Dict[str, BusDrawing],
        pending: Sequence[BusDrawing],
        hier_rows: AbstractSet[str] = frozenset(),
        through: AbstractSet[str] = frozenset(),
    ) -> None:
        """Draw the stub carrying each bus this sheet shares with its parent.

        Args:
            row_members: Bus label -> members wired at a pin row (no entry
                at the stub for those).
            hub_rows: Bus label -> the hub's row drawing to route the stub to.
            pending: Row drawings not yet written to the sheet.
            hier_rows: Bus labels whose hierarchical label is drawn already
                (at the hub row, or joined to a child sheet pin): no stub
                for those.
            through: Pass-through bus labels (a child sheet pin here).
        """
        buses = buses_shared_with_parent(self.circuit, self.all_subcircuits)
        if not buses:
            return
        from .layout_polish import _compute_content_bounds

        content = _compute_content_bounds(
            self.schematic, getattr(self, "_power_symbols_to_fix", None) or []
        )
        for drawing in pending:
            content = content.union(drawing.bbox()) if content else drawing.bbox()
        right_x = (content.x1 if content else 50.8) - 5.08
        top_y = content.y1 if content else 25.4
        for ref in buses:
            if ref.label in hier_rows:
                continue
            members = self._child_stub_members(ref, row_members)
            if (
                not members
                and hub_rows.get(ref.label) is None
                and ref.label not in through
            ):
                logger.warning(
                    f"Bus {self._bus_text(ref.label)} crosses into the parent but "
                    f"has neither entries nor a child sheet pin here; drawing a "
                    f"bare stub"
                )
            drawing, extent = stub_left_of(
                right_x, top_y, self._bus_text(ref.label), members
            )
            route = self._route_to_hub(drawing, hub_rows.get(ref.label), pending)
            self._write_bus_drawing(drawing, hierarchical=True)
            self._write_bus_segments(route)
            top_y = extent.y2 + 2.54
            logger.info(
                f"Drew bus stub {self._bus_text(ref.label)} with {len(members)} "
                f"entries at ({drawing.anchor[0]}, {drawing.anchor[1]})"
            )

    def _add_deferred_parent_stubs(
        self,
        row_members: Dict[str, Set[str]],
        hub_rows: Dict[str, BusDrawing],
        pending: Sequence[BusDrawing],
        through: Optional[Dict[str, BusRef]] = None,
    ) -> Tuple[Set[str], Set[str]]:
        """Join the bus sheet pins :meth:`_add_subcircuit_sheets` held back.

        Per bus, the sheet pins (and, with ``draw_wires``, the hub row's lead
        end) are joined into one bus net by :meth:`_join_parent_bus`. A bus
        with a single sheet pin and no hub row gets a labelled stub, as
        before, unless it is a pass-through bus (``through``): that one is
        always joined, so its hierarchical label sits on the sheet pin's bus.
        Members wired at a pin row get no entry here.

        Args:
            row_members: Bus label -> members wired at a pin row.
            hub_rows: Bus label -> the hub's row drawing.
            pending: Row drawings not yet written to the sheet.
            through: Pass-through buses (:meth:`_pass_through_buses`).

        Returns:
            ``(hierarchical, loose hubs)``: the pass-through bus labels whose
            hierarchical label was written here (no child stub for those),
            and the bus labels whose hub row was joined to no sheet pin.
        """
        through = through or {}
        hier_done: Set[str] = set()
        loose_hubs: Set[str] = set()
        deferred, self._deferred_parent_stubs = self._deferred_parent_stubs, []
        by_label: Dict[str, List[_ParentBusPin]] = {}
        for stub_pins, join_rects, outward in deferred:
            for x, y, label, members in stub_pins:
                by_label.setdefault(label, []).append(
                    _ParentBusPin(x, y, label, list(members), outward, join_rects)
                )
        hubs = {
            label: hub_rows.get(label) if self.draw_wires else None
            for label in by_label
        }
        alone = {
            label
            for label, pins in by_label.items()
            if len(pins) == 1 and hubs[label] is None and label not in through
        }
        # A bus with one sheet pin and nothing to join: today's stub, built per
        # sheet edge so the stubs of one edge nest (boundary_stubs).
        pending_rects = [r for d in pending for r in bus_drawing.drawing_rects(d)]
        for stub_pins, join_rects, outward in deferred:
            pins = [pin for pin in stub_pins if pin[2] in alone]
            for _, drawing in self._sheet_pin_stubs(
                pins, [*join_rects, *pending_rects], outward
            ):
                self._write_bus_drawing(drawing, hierarchical=False)
                logger.info(
                    f"Drew bus stub {drawing.bus_label.text} at sheet pin "
                    f"({drawing.anchor[0]}, {drawing.anchor[1]}) with "
                    f"{len(drawing.entries)} entries"
                )
        for label, pins in by_label.items():
            if label in alone:
                continue
            wired = row_members.get(label, set())
            members: List[str] = []
            for pin in pins:
                members.extend(
                    m for m in pin.members if m not in wired and m not in members
                )
            ref = through.get(label)
            fallback = members
            if ref is not None:
                # Members crossing into the parent get their entry here too.
                crossing = self._child_stub_members(ref, row_members)
                both = list(dict.fromkeys([*members, *crossing]))
                members = members_with_pins(ref, both, set(both))
                # Without the join the child stub carries the crossing ones.
                fallback = [m for m in fallback if m not in crossing]
            hier, hub_joined = self._join_parent_bus(
                label,
                pins,
                members,
                hubs[label],
                pending,
                through=ref is not None,
                fallback_members=fallback,
            )
            if hier:
                hier_done.add(label)
            if hubs[label] is not None and not hub_joined:
                loose_hubs.add(label)
        return hier_done, loose_hubs

    def _write_sheet_pin_stubs(
        self,
        pins: Sequence[_ParentBusPin],
        members: Sequence[str],
        pending: Sequence[BusDrawing],
    ) -> None:
        """Write a labelled stub at each of ``pins``; the first carries ``members``.

        The stubs join the rest of their bus through their bus label. Each
        stub keeps clear of the ones written before it.
        """
        extra = [r for d in pending for r in bus_drawing.drawing_rects(d)]
        for i, pin in enumerate(pins):
            keyed = self._sheet_pin_stubs(
                [(pin.x, pin.y, pin.label, list(members) if i == 0 else [])],
                [*pin.join_rects, *extra],
                pin.outward,
            )
            for _, drawing in keyed:
                self._write_bus_drawing(drawing, hierarchical=False)
                extra.extend(bus_drawing.drawing_rects(drawing))
                logger.info(
                    f"Drew bus stub {drawing.bus_label.text} at sheet pin "
                    f"({drawing.anchor[0]}, {drawing.anchor[1]}) with "
                    f"{len(drawing.entries)} entries"
                )

    def _join_parent_bus(
        self,
        label: str,
        pins: Sequence[_ParentBusPin],
        members: Sequence[str],
        hub: Optional[BusDrawing],
        pending: Sequence[BusDrawing],
        through: bool = False,
        fallback_members: Optional[Sequence[str]] = None,
    ) -> Tuple[bool, bool]:
        """Join one bus's sheet pins (and hub row) on this sheet with bus lines.

        Anchors (:func:`bus_drawing.join_bus`): the hub row's lead end
        first, else the leftmost sheet pin; then the other sheet pins, left
        to right. ``members`` (pins on this sheet, not at a row) get entries
        on a compact stub at the first anchor; the joins start at its lead
        end. With ``draw_wires`` the joins are routed (:func:`route_bus`);
        without it only straight lines that clear every box are drawn
        (:func:`bus_drawing.straight_route`). The joined net gets one bus
        label, at the middle of its longest line (the hub row carries its
        own). The pins it cannot reach are joined among themselves the same
        way, as further bus nets with their own label (the shared label
        joins them); a sheet pin joined to nothing keeps a labelled stub.

        With ``through`` (a pass-through sheet: the bus also comes from the
        parent) the first anchor's 2.54 mm seed lead ends in the sheet's
        hierarchical label instead (:func:`bus_drawing.join_bus` with
        ``keep_seed``); it is drawn even when nothing else joins it, and the
        first group gets no local label.

        Args:
            label: The bus label.
            pins: The bus's sheet pins on this sheet.
            members: Members to give entries here, in bus order.
            hub: The hub's row drawing (not yet written), or None.
            pending: Row drawings not yet written to the sheet.
            through: Write the hierarchical label at the seed's end.
            fallback_members: The members to give entries on the labelled
                sheet-pin stubs when the entries find no room (default
                ``members``). On a pass-through sheet the child stub then
                carries the members crossing into the parent, so they are
                left out here: no member gets two entries.

        Returns:
            ``(hierarchical label written, hub row joined)``. The hub row
            counts as joined when its lead end carries a bus line.
        """
        text = self._bus_text(label)
        net = _bus_net(text)
        pins = sorted(pins, key=lambda p: (p.x, p.y))
        first: Tuple[float, float, Tuple[int, int]]
        if hub is not None:
            (ax, ay), (cx, cy) = hub.anchor, hub.bus_segments[0][2:]
            first = (ax, ay, ((ax > cx) - (ax < cx), (ay > cy) - (ay < cy)))
            rest = list(pins)
        else:
            first = (pins[0].x, pins[0].y, pins[0].outward)
            rest = list(pins[1:])

        others = [d for d in pending if d is not hub]
        obstacles = self._bus_obstacles()[0]
        obstacles.extend(r for d in others for r in bus_drawing.drawing_rects(d))
        if hub is not None:
            obstacles.extend(
                bus_drawing.drawing_rects(dataclasses.replace(hub, bus_segments=()))
            )
        for pin in pins:
            obstacles.extend(pin.join_rects)

        breakout: Optional[BusDrawing] = None
        if members:
            breakout = self._breakout_stub(first, text, members, obstacles)
            if breakout is None:
                logger.info(
                    f"No room for the {text} entries at "
                    f"({first[0]}, {first[1]}); keeping labelled stubs"
                )
                self._write_sheet_pin_stubs(
                    pins,
                    members if fallback_members is None else fallback_members,
                    pending,
                )
                return False, False
            first = (*breakout.bus_segments[0][2:], first[2])
            obstacles.extend(
                bus_drawing.drawing_rects(
                    dataclasses.replace(breakout, bus_segments=()),
                    with_bus_label=False,
                )
            )

        # Group 0 starts at the first anchor (hub row or leftmost pin, with
        # the entries). Pins it cannot reach form further groups, joined to
        # each other where they can be and to the rest by the bus label.
        group: List[
            Tuple[Tuple[float, float, Tuple[int, int]], Optional[_ParentBusPin]]
        ] = [
            (first, None if hub is not None else pins[0]),
            *(((p.x, p.y, p.outward), p) for p in rest),
        ]
        hier: Optional[bus_drawing.LabelSpec] = None
        if through:
            hier, seed = self._pass_through_label(
                text, [a for a, _ in group], obstacles, fixed=breakout is not None
            )
            group.insert(0, group.pop(seed))
            obstacles.append(bus_drawing.hierarchical_label_box(hier))
        # Only the hub row's anchor has no sheet pin.
        hub_entry = next((g for g in group if g[1] is None), None)
        if self.draw_wires:
            route = self._join_router(
                net, [a for a, _ in group], hub, breakout, others, obstacles
            )
        else:
            route = bus_drawing.straight_route(obstacles)
        stubs: List[_ParentBusPin] = []
        stub_members: Sequence[str] = ()
        first_round = True
        hub_joined = False
        while len(group) > 1 or (first_round and hier is not None):
            keep = first_round and hier is not None
            segments, failed, junctions = bus_drawing.join_bus(
                [a for a, _ in group], route, keep_seed=keep
            )
            if len(failed) == len(group) - 1 and not keep:
                # Nothing reaches the first anchor: it is left out.
                head = group[0][1]
                if head is not None:
                    stubs.append(head)
                if first_round and breakout is not None and hub is None:
                    breakout, stub_members = None, members
                group = group[1:]
                first_round = False
                continue
            if first_round and breakout is not None:
                junctions = bus_drawing.t_points(
                    [*segments, *breakout.bus_segments],
                    [*junctions, breakout.bus_segments[0][2:]],
                )
            self._write_bus_segments(segments)
            self._write_junctions(junctions)
            # The hub row's own bus label names a net it is joined to.
            with_hub = hub_entry in group and group.index(hub_entry) not in failed
            if keep:
                self._append_hierarchical_label(hier)
                logger.info(
                    f"Hierarchical label {text} joined to the bus at "
                    f"({hier.x}, {hier.y})"
                )
            elif not with_hub:
                self._label_longest(text, segments)
            if with_hub:
                hub_joined = True
            if not self.draw_wires:
                obstacles.extend(bus_drawing.segment_rects(segments))
            logger.info(
                f"Joined bus {text}: {len(group) - 1 - len(failed)} of "
                f"{len(group) - 1} anchors"
                + (" (one is the hub row)" if with_hub else "")
                + f" by {len(segments)} bus lines, {len(junctions)} junctions"
            )
            group = [group[i] for i in failed]
            first_round = False
        if group and group[0][1] is not None:
            stubs.append(group[0][1])
        if breakout is not None:
            self._write_bus_drawing_parts(breakout)
            logger.info(
                f"Drew {len(breakout.entries)} {text} entries at "
                f"({breakout.anchor[0]}, {breakout.anchor[1]})"
            )
        for pin in stubs:
            logger.info(
                f"No clean bus line from the {text} sheet pin at "
                f"({pin.x}, {pin.y}); it keeps a labelled stub"
            )
        self._write_sheet_pin_stubs(stubs, stub_members, pending)
        return hier is not None, hub_joined

    def _pass_through_label(
        self,
        text: str,
        anchors: Sequence[Tuple[float, float, Tuple[int, int]]],
        obstacles: Sequence[Rect],
        fixed: bool,
    ) -> Tuple[bus_drawing.LabelSpec, int]:
        """Place a pass-through sheet's hierarchical label on a join's seed.

        The label goes 2.54 mm out from an anchor, at the end of its seed
        lead, pointing away from the bus. The first anchor whose label box
        clears ``obstacles`` is chosen; with ``fixed`` (the entries hang on
        the first anchor) only the first is tried.

        Returns:
            The label and the index in ``anchors`` of the anchor it sits on.
        """
        options = []
        for x, y, (ox, oy) in anchors[:1] if fixed else anchors:
            lab = bus_drawing.LabelSpec(
                text,
                snap(x + ox * 2.54),
                snap(y + oy * 2.54),
                bus_drawing.away_rotation((ox, oy)),
            )
            options.append(lab)
            box = bus_drawing.hierarchical_label_box(lab)
            if not any(box.intersects(o) for o in obstacles):
                if len(options) > 1:
                    logger.debug(
                        f"Hierarchical label {text} moves to the seed of "
                        f"anchor {len(options) - 1}: the first one is crowded"
                    )
                return lab, len(options) - 1
        logger.warning(
            f"Hierarchical label {text} at ({options[0].x}, {options[0].y}) "
            f"touches another element"
        )
        return options[0], 0

    def _label_longest(self, text: str, segments: Sequence[Seg]) -> None:
        """Name a joined bus net: a local label mid-way along its longest line."""
        x1, y1, x2, y2 = max(
            segments, key=lambda s: abs(s[2] - s[0]) + abs(s[3] - s[1])
        )
        mx, my = snap((x1 + x2) / 2), snap((y1 + y2) / 2)
        self._append_local_label(text, mx, my, 0.0 if y1 == y2 else 90.0)

    def _breakout_stub(
        self,
        anchor: Tuple[float, float, Tuple[int, int]],
        text: str,
        members: Sequence[str],
        obstacles: Sequence[Rect],
    ) -> Optional[BusDrawing]:
        """A compact stub with ``members``' entries at a join's first anchor.

        It leaves the anchor with a 2.54 mm lead (grown, or turned the other
        way, until it clears ``obstacles``; no bus label: the joined net is
        labelled elsewhere).

        Returns:
            The drawing, or None when no lead up to 25.4 mm clears them.
        """
        x, y, outward = anchor
        eps = 0.01
        # The sheet symbol (or row box) the stub starts on holds its anchor.
        boxes = [
            r
            for r in obstacles
            if not (r.x1 - eps <= x <= r.x2 + eps and r.y1 - eps <= y <= r.y2 + eps)
        ]
        (drawing,) = bus_drawing.boundary_stubs(
            [(x, y, text, list(members))],
            boxes,
            max_lead=25.4,
            outward=outward,
            first_lead=2.54,
            with_bus_label=False,
        )
        rects = bus_drawing.drawing_rects(drawing, with_bus_label=False)
        if any(r.intersects(o) for r in rects for o in boxes):
            return None
        return drawing

    def _join_router(
        self,
        net: str,
        anchors: Sequence[Tuple[float, float, Tuple[int, int]]],
        hub: Optional[BusDrawing],
        breakout: Optional[BusDrawing],
        others: Sequence[BusDrawing],
        obstacles: Sequence[Rect],
    ) -> bus_drawing.RouteFn:
        """A stateful :func:`route_bus` for :func:`bus_drawing.join_bus`.

        The router holds everything on the sheet, ``others``, the hub row,
        the breakout stub and every anchor's 2.54 mm lead (these as the
        bus's own net, so a path touches them only at its ends);
        ``obstacles`` are keepouts. Each path found is added to it.
        """
        own = [*_drawing_segments(others)]
        for d in (hub, breakout):
            if d is not None:
                own.extend((seg, net) for seg in d.bus_segments)
        for x, y, (ox, oy) in anchors:
            own.append(((x, y, snap(x + ox * 2.54), snap(y + oy * 2.54)), net))
        router = self._bus_router(own=own, keepouts=obstacles)

        def route(
            start: Tuple[float, float], target: Tuple[float, float]
        ) -> Optional[List[Seg]]:
            path = bus_drawing.route_bus(router, start, target, net)
            if path is not None:
                router.segments.extend(Segment(*seg, net) for seg in path)
            return path

        return route

    def _write_bus_drawing_parts(self, drawing: BusDrawing) -> None:
        """Write a drawing's bus lines, entries, member wires and labels only."""
        self._write_bus_drawing(drawing, hierarchical=False, named=False)

    def _write_junctions(self, points: Sequence[Tuple[float, float]]) -> None:
        """Write junction dots at ``points`` to the sheet's ``_data``."""
        junctions = self.schematic._data.setdefault("junctions", [])
        for x, y in points:
            junctions.append(
                {
                    "uuid": str(uuid_module.uuid4()),
                    "position": {"x": x, "y": y},
                    "diameter": 0,
                }
            )

    def _sheet_pin_stubs(
        self,
        pins: Sequence[Tuple[float, float, str, Sequence[str]]],
        extra_obstacles: Sequence[Rect] = (),
        outward: Tuple[int, int] = (1, 0),
    ) -> List[Tuple[str, BusDrawing]]:
        """Build the stubs leaving one sheet symbol's bus pins (not written).

        Each stub is drawn with the bus's drawn text (:meth:`_bus_text`) and
        kept clear of every box on the sheet so far (components with their
        label margins, other sheet symbols, wires, buses and labels, see
        :meth:`_bus_obstacles`) except the sheet symbol it starts on, and of
        ``extra_obstacles``.

        Args:
            pins: ``(x, y, bus label, members)`` per bus sheet pin, all on
                one edge of one sheet symbol.
            extra_obstacles: Further boxes (e.g. sibling-join labels and
                drawings not on the sheet yet).
            outward: Direction the stubs leave that edge: ``(1, 0)`` for
                the right edge, ``(-1, 0)`` for the left.

        Returns:
            ``(bus label, drawing)`` per pin, in the order of ``pins``.
        """
        if not pins:
            return []
        eps = 0.01
        anchors = [(x, y) for x, y, _, _ in pins]
        obstacles = [
            rect
            for rect in self._bus_obstacles()[0]
            # The sheet symbol the stubs start on holds their anchors.
            if not any(
                rect.x1 - eps <= x <= rect.x2 + eps
                and rect.y1 - eps <= y <= rect.y2 + eps
                for x, y in anchors
            )
        ]
        obstacles.extend(extra_obstacles)
        drawings = boundary_stubs(
            [(x, y, self._bus_text(label), members) for x, y, label, members in pins],
            obstacles,
            outward=outward,
        )
        return [(pin[2], drawing) for pin, drawing in zip(pins, drawings)]

    def _write_bus_segments(self, segments: Optional[Sequence[Seg]]) -> None:
        """Write two-point ``(bus ...)`` segments to the sheet's ``_data``."""
        wires = self.schematic._data.setdefault("wires", [])
        for x1, y1, x2, y2 in segments or ():
            wires.append(
                {
                    "uuid": str(uuid_module.uuid4()),
                    "points": [{"x": x1, "y": y1}, {"x": x2, "y": y2}],
                    "wire_type": "bus",
                }
            )

    def _sheet_bus_members(self) -> Dict[str, Tuple[BusRef, List[str]]]:
        """Bus label -> (bus, member nets with a component pin here, bus order)."""
        nets = (
            self.circuit.nets.values()
            if isinstance(self.circuit.nets, dict)
            else self.circuit.nets
        )
        buses: Dict[str, Tuple[BusRef, List[str]]] = {}
        for net in nets:
            bus = getattr(net, "bus", None)
            if bus is None:
                continue
            if any(
                self.component_manager.find_component(ref) is not None
                for ref, _ in getattr(net, "connections", None) or []
            ):
                buses.setdefault(bus.label, (bus, []))[1].append(net.name)
        return {
            label: (bus, members_with_pins(bus, names, set(names)))
            for label, (bus, names) in buses.items()
        }

    def _plan_bus_rows(
        self,
        through: AbstractSet[str] = frozenset(),
    ) -> Tuple[
        List[Tuple[str, FrozenSet[str], BusDrawing]], Dict[str, BusDrawing], Set[str]
    ]:
        """Stage 2: pick the bus hubs wired straight to their member pin rows.

        The candidate is the bus hub of each bus that crosses a sheet
        boundary here (goal 3). A candidate is wired when the member pins of
        its best side (:func:`bus_drawing.best_side`) pass
        :func:`bus_drawing.pin_row`, every one of them carries a pin-level
        label (so none is wired already), and the drawing touches nothing
        (:meth:`_row_fits`). Its row pin labels are removed from the sheet;
        a candidate that does not fit keeps them and its stage 1 stub.

        Args:
            through: Pass-through bus labels (:meth:`_pass_through_buses`):
                their row is a plain hub row; the hierarchical label joins
                the bus at the child's sheet pin instead of the row's lead.

        Returns:
            ``(rows, hub rows, hierarchical)``: ``(bus label, group refs,
            drawing)`` per wired group, not yet written; bus label -> the
            drawing of the group holding the bus hub, where that group is
            wired; and the bus labels whose row drawing carries the child's
            hierarchical label and breakout (no separate stub for those).
        """
        shared = {
            ref.label: ref
            for ref in buses_shared_with_parent(self.circuit, self.all_subcircuits)
        }
        boundary = set(shared)
        boundary.update(
            label
            for stub_pins, _, _ in self._deferred_parent_stubs
            for _, _, label, _ in stub_pins
        )
        rows: List[Tuple[str, FrozenSet[str], BusDrawing]] = []
        hub_rows: Dict[str, BusDrawing] = {}
        hierarchical: Set[str] = set()
        multi_unit = set(self._wiring_excluded)
        for label, (bus, members) in sorted(self._sheet_bus_members().items()):
            if label not in boundary:
                continue
            all_pins = self._bus_member_pins(
                {comp.reference for comp in self.schematic.components}, members
            )
            member_pins: Dict[str, List[Tuple[str, str]]] = {}
            for ref, number, net, _, _, _ in all_pins:
                member_pins.setdefault(ref, []).append((net, number))
            groups = [(set(member_pins), members)]
            hub = bus_drawing.bus_hub(groups, member_pins, multi_unit)
            if hub is None:
                continue
            refs = frozenset({hub})
            found = self._try_bus_row(
                label,
                refs,
                members,
                [d for _, _, d in rows],
                None if label in through else shared.get(label),
            )
            if found is None:
                continue
            drawing, rest, at_row = found
            rows.append((label, refs, drawing))
            hub_rows[label] = drawing
            if at_row:
                hierarchical.add(label)
            logger.debug(
                f"Bus {self._bus_text(label)}: row at {hub} wired; "
                f"members off it: {rest}"
            )
        return rows, hub_rows, hierarchical

    def _try_bus_row(
        self,
        label: str,
        refs: FrozenSet[str],
        members: Sequence[str],
        pending: Sequence[BusDrawing],
        child_bus: Optional[BusRef] = None,
    ) -> Optional[Tuple[BusDrawing, List[str], bool]]:
        """Wire ``refs``' member pins of bus ``label`` at their row, if possible.

        The row is the side holding most member pins
        (:func:`bus_drawing.best_side`); it may have gaps, and the bus line
        keeps clear of the pin labels of the pins it passes
        (:meth:`_skipped_row_labels`). On success the row pins' pin-level
        labels are removed from the sheet (the member labels sit on the new
        wires instead); every other member pin keeps its label.

        With ``child_bus`` (the bus this sheet shares with its parent) the
        row is first tried as the child's whole drawing (goal 6): a one-pitch
        lead, the entries of the members its child stub would carry
        (:meth:`_child_stub_members`) on that lead
        (:func:`bus_drawing.breakout_on_lead`) and room for the hierarchical
        label at its end. If that does not fit, the plain row is tried.

        Returns:
            ``(row drawing, members off the row, carries the hierarchical
            label)``, or None. The drawing is not yet written; the members
            are those of ``members`` with no pin in the row.
        """
        text = self._bus_text(label)
        pins = self._bus_member_pins(refs, members)
        best = bus_drawing.best_side([(n, x, y, o) for _, _, n, x, y, o in pins])
        side = best[0][3] if best else None
        pins = [p for p in pins if p[5] == side]
        keys = [(ref, number) for ref, number, _, _, _, _ in pins]
        if not pins or any(key not in self._pin_labels for key in keys):
            logger.debug(
                f"Bus {text} at {sorted(refs)}: a member pin has no pin label "
                f"(wired or power); keeping its stage 1 stub"
            )
            return None
        row = [(net, x, y, out) for _, _, net, x, y, out in pins]
        if not bus_drawing.pin_row(row):
            logger.debug(
                f"Bus {text} at {sorted(refs)}: member pins form no row; "
                f"keeping its stage 1 stub"
            )
            return None
        skipped = self._skipped_row_labels(refs, pins)
        reach = self._skipped_wire_reach(refs, pins)
        offset = bus_drawing.row_offset(
            [net for net, _, _, _ in row], skipped, clear=reach
        )
        on_row = {net for net, _, _, _ in row}
        rest = [m for m in members if m not in on_row]
        removed = self._take_pin_labels(keys)
        if child_bus is not None:
            breakout = self._child_stub_members(child_bus, {label: on_row})
            for far_end, along in _ROW_LEADS:
                drawing = bus_drawing.breakout_on_lead(
                    bus_drawing.row_wiring(
                        row, text, offset, lead=2.54, along=along, far_end=far_end
                    ),
                    breakout,
                )
                if self._row_fits(drawing, label, refs, pending, hierarchical=True):
                    logger.info(
                        f"Bus {text}: hierarchical label at the {sorted(refs)} "
                        f"row, {len(breakout)} breakout entries on its lead"
                    )
                    return drawing, rest, True
            logger.info(
                f"Bus {text} at {sorted(refs)}: no room for the hierarchical "
                f"label and breakout at the row; keeping the child stub"
            )
        # Lead away from the row first; beside a close neighbour, along it;
        # then the same two from the row's far end.
        for far_end, along in _ROW_LEADS:
            drawing = bus_drawing.row_wiring(
                row, text, offset, along=along, far_end=far_end
            )
            if self._row_fits(drawing, label, refs, pending):
                if far_end:
                    logger.debug(f"Bus {text} at {sorted(refs)}: lead at the far end")
                return drawing, rest, False
        self._restore_pin_labels(removed)
        logger.info(
            f"Bus {text} at {sorted(refs)}: row wiring collides; "
            f"keeping its stage 1 stub"
        )
        return None

    def _skipped_row_labels(
        self,
        refs: AbstractSet[str],
        row: Sequence[Tuple[str, str, str, float, float, Tuple[int, int]]],
    ) -> List[str]:
        """Pin-label texts of the other pins of ``refs`` the row's bus passes.

        A pin-level label counts when it sits on the row's line (labels sit
        at their pin) strictly between the row's first and last pin and
        belongs to a pin facing the row's way: on that line only such pins
        reach it.

        Args:
            refs: The row's component(s).
            row: ``(ref, pin number, net, x, y, outward)`` per row pin.
        """
        ox, _ = row[0][5]
        across = round(row[0][3] if ox else row[0][4], 4)
        along = [round(p[4] if ox else p[3], 4) for p in row]
        lo, hi = min(along), max(along)
        in_row = {(p[0], p[1]) for p in row}
        texts = []
        for (ref, number), lab in self._pin_labels.items():
            if ref not in refs or (ref, number) in in_row:
                continue
            x, y = float(lab.position.x), float(lab.position.y)
            on_line = abs((x if ox else y) - across) < 1e-4
            inside = lo + 1e-4 < (y if ox else x) < hi - 1e-4
            if on_line and inside:
                texts.append(lab.text)
        return texts

    def _skipped_wire_reach(
        self,
        refs: AbstractSet[str],
        row: Sequence[Tuple[str, str, str, float, float, Tuple[int, int]]],
    ) -> float:
        """How far wires on the row's skipped pins reach outward, in mm.

        Skipped pins are the other pins of ``refs`` on the row's line,
        strictly between its first and last pin. From each, the drawn wires
        joined to it end to end are followed; the reach is the largest
        distance of any of their points beyond the row line, along the
        row's outward direction. A wire network reaching further than
        :data:`_MAX_SKIP_REACH` is not cleared (0 is counted for it): the
        row's bus would end up far from the pins, and :meth:`_row_fits`
        rejects the crossing instead.

        Args:
            refs: The row's component(s).
            row: ``(ref, pin number, net, x, y, outward)`` per row pin.
        """
        ox, oy = row[0][5]
        across = row[0][3] if ox else row[0][4]
        along = [p[4] if ox else p[3] for p in row]
        lo, hi = min(along), max(along)
        in_row = {(p[0], p[1]) for p in row}
        starts: List[Tuple[float, float]] = []
        for ref in refs:
            comp = self.component_manager.find_component(ref)
            lib_data = SymbolLibCache.get_symbol_data(comp.lib_id) if comp else None
            for pin in (lib_data or {}).get("pins", []):
                if (ref, str(pin.get("number"))) in in_row:
                    continue
                x, y = pin_position(
                    comp.position.x, comp.position.y, comp.rotation, pin
                )
                on_line = abs((x if ox else y) - across) < 1e-4
                inside = lo + 1e-4 < (y if ox else x) < hi - 1e-4
                if on_line and inside:
                    starts.append((round(x, 2), round(y, 2)))
        if not starts:
            return 0.0
        segs = []
        for wire in self.schematic._data.get("wires", []):
            if wire.get("wire_type") == "bus":
                continue
            pts = [
                (round(float(p["x"]), 2), round(float(p["y"]), 2))
                for p in wire.get("points", [])
            ]
            segs.extend(zip(pts, pts[1:]))
        reach = 0.0
        for start in starts:
            seen = {start}
            todo = [start]
            far = 0.0
            while todo:
                p = todo.pop()
                far = max(far, (p[0] - across) * ox + (p[1] - across) * oy)
                for a, b in segs:
                    for q, r in ((a, b), (b, a)):
                        if q == p and r not in seen:
                            seen.add(r)
                            todo.append(r)
            if far > _MAX_SKIP_REACH:
                logger.debug(
                    f"Wire on skipped pin at {start} reaches {far} mm out; "
                    f"not cleared by the row offset"
                )
                continue
            reach = max(reach, far)
        return reach

    def _take_pin_labels(
        self, keys: Sequence[Tuple[str, str]]
    ) -> List[Tuple[Tuple[str, str], Label, str, dict]]:
        """Remove the pin-level labels at ``keys`` from the sheet.

        Returns:
            What :meth:`_restore_pin_labels` needs to put them back.
        """
        data = self.schematic._data
        removed = []
        for key in keys:
            label = self._pin_labels.pop(key)
            for kind in ("labels", "hierarchical_labels"):
                entries = data.get(kind, [])
                for i, entry in enumerate(entries):
                    if entry.get("uuid") == label.uuid:
                        removed.append((key, label, kind, entries.pop(i)))
                        break
                else:
                    continue
                break
            owned = self._component_labels.get(key[0], [])
            if label in owned:
                owned.remove(label)
        return removed

    def _restore_pin_labels(
        self, removed: Sequence[Tuple[Tuple[str, str], Label, str, dict]]
    ) -> None:
        """Put back labels taken by :meth:`_take_pin_labels`."""
        data = self.schematic._data
        for key, label, kind, entry in removed:
            data.setdefault(kind, []).append(entry)
            self._pin_labels[key] = label
            self._component_labels.setdefault(key[0], []).append(label)

    def _bus_router(
        self,
        own: Sequence[Tuple[Seg, str]] = (),
        keepouts: Sequence[Rect] = (),
    ) -> Router:
        """A sheet-wide :class:`Router` holding everything drawn so far.

        Bodies and pins come from every single-unit component with pin data;
        labels and sheet pins are foreign points; each drawn wire or bus is
        a segment of a net of its own (so any contact with it is foreign)
        unless it is listed in ``own``.

        Args:
            own: ``(segment, net)`` of segments not on the sheet yet, or to
                be given that net (matched by end points).
            keepouts: Boxes no new segment may enter.
        """
        placed = {
            comp.reference: Placed(
                comp.reference, comp.position.x, comp.position.y, comp.rotation
            )
            for comp in self.schematic.components
            if comp.reference in self._wiring_lib
            and comp.reference not in self._wiring_excluded
        }
        data = self.schematic._data
        points: List[Tuple[Tuple[float, float], Optional[str]]] = []
        for kind in ("labels", "hierarchical_labels", "global_labels"):
            for entry in data.get(kind, []):
                pos = entry.get("position") or {}
                points.append(
                    (
                        (float(pos.get("x", 0.0)), float(pos.get("y", 0.0))),
                        entry.get("text"),
                    )
                )
        for sheet in data.get("sheets", []):
            for pin in sheet.get("pins", []):
                pos = pin.get("position") or {}
                points.append(
                    (
                        (float(pos.get("x", 0.0)), float(pos.get("y", 0.0))),
                        pin.get("name"),
                    )
                )
        router = Router(
            placed,
            self._wiring_lib,
            self._wiring_nets,
            Rect(-1.0e5, -1.0e5, 1.0e5, 1.0e5),
            keepouts={f"k{i}": rect for i, rect in enumerate(keepouts)},
            extra_points=points,
        )

        def key(seg: Seg) -> Tuple[float, ...]:
            a, b = (round(seg[0], 2), round(seg[1], 2)), (
                round(seg[2], 2),
                round(seg[3], 2),
            )
            return (*min(a, b), *max(a, b))

        own_net = {key(seg): net for seg, net in own}
        for wire in data.get("wires", []):
            pts = [(float(p["x"]), float(p["y"])) for p in wire.get("points", [])]
            for p, q in zip(pts, pts[1:]):
                seg = (*p, *q)
                net = own_net.pop(key(seg), f"~{wire.get('uuid')}")
                router.segments.append(Segment(*seg, net))
        for seg, net in own:
            if key(seg) in own_net:
                router.segments.append(Segment(*seg, net))
        return router

    def _row_fits(
        self,
        drawing: BusDrawing,
        label: str,
        refs: FrozenSet[str],
        pending: Sequence[BusDrawing],
        hierarchical: bool = False,
    ) -> bool:
        """True if a row drawing for ``refs`` touches nothing on the sheet.

        Its bus line, entries and labels must clear every element drawn on
        the sheet and every component's Reference and Value text
        (:meth:`_row_obstacles`; ``refs``' own routed group box, which it
        replaces, does not count) and every pending drawing; its bus segments and member
        wires must pass :func:`bus_drawing.segment_clear` (no symbol body,
        foreign pin or label point, and no touching or crossing another
        net's wire). With ``hierarchical=True`` the drawing is named by a
        hierarchical label at its anchor instead of its bus label, and that
        label's box must clear the same boxes.
        """
        obstacles = self._row_obstacles(refs)
        obstacles.extend(r for d in pending for r in bus_drawing.drawing_rects(d))
        rects = bus_drawing.drawing_rects(
            drawing, with_bus_label=not hierarchical, with_member_wires=False
        )
        if hierarchical:
            rects.append(
                bus_drawing.hierarchical_label_rect(
                    drawing, bus_drawing.hierarchical_rotation(drawing)
                )
            )
        bus_text = drawing.bus_label.text
        hit = next(((r, o) for r in rects for o in obstacles if r.intersects(o)), None)
        if hit is not None:
            logger.debug(
                f"Bus {bus_text} row at {sorted(refs)}: {hit[0]} "
                f"overlaps a sheet element at {hit[1]}"
            )
            return False
        router = self._bus_router(own=_drawing_segments(pending))
        # Same pseudo-net as _drawing_segments: keyed by the drawn text.
        bus_net = _bus_net(drawing.bus_label.text)
        for seg in drawing.bus_segments:
            if not bus_drawing.segment_clear(router, seg, bus_net):
                logger.debug(f"Bus {bus_text} row at {sorted(refs)}: bus {seg} blocked")
                return False
        for wire, lab in zip(drawing.member_wires, drawing.member_labels):
            if not bus_drawing.segment_clear(router, wire, lab.text):
                logger.debug(
                    f"Bus {bus_text} row at {sorted(refs)}: wire {wire} blocked"
                )
                return False
        return True

    def _route_to_hub(
        self,
        source: BusDrawing,
        target: Optional[BusDrawing],
        others: Sequence[BusDrawing],
    ) -> Optional[List[Seg]]:
        """A bus path from a boundary stub's end to the hub row's lead end.

        Neither drawing is on the sheet yet; ``others`` are further drawings
        not on it yet. The path may not enter any box on the sheet or of
        ``others``, nor the entries, member wires and labels of ``source``
        and ``target``, and passes :func:`bus_drawing.segment_clear`.

        Returns:
            The path's segments, or None (the drawings then stay joined by
            their shared bus label only).
        """
        if target is None:
            return None
        others = [d for d in others if d is not target and d is not source]
        label = source.bus_label.text
        net = _bus_net(label)
        obstacles, _ = self._bus_obstacles()
        obstacles.extend(r for d in others for r in bus_drawing.drawing_rects(d))
        # Their entries, wires and label texts block too; their bus segments
        # are on the router as the bus's own net (joined only at the ends).
        # A bus label's text ends at the lead's free end, so a path arriving
        # there does not enter it.
        for d in (source, target):
            obstacles.extend(
                bus_drawing.drawing_rects(dataclasses.replace(d, bus_segments=()))
            )
        own = [
            *_drawing_segments(others),
            *_drawing_segments((source, target)),
        ]
        router = self._bus_router(own=own, keepouts=obstacles)
        start = source.bus_segments[-1][2:]
        route = bus_drawing.route_bus(router, start, target.anchor, net)
        if route is None:
            logger.info(
                f"No clean bus path from the {label} stub at {source.anchor} to "
                f"its hub row; both keep the {label} label"
            )
        else:
            logger.info(f"Routed bus {label} to its hub row in {len(route)} segments")
        return route

    def _write_wiring_result(
        self, wiring: WiringResult, nets_by_name: Dict[str, object]
    ) -> None:
        """Write one WiringResult's wires, junctions and labels to the sheet.

        Args:
            wiring: Routed wiring in sheet coordinates (a group's or the
                sheet's links').
            nets_by_name: Circuit nets of this sheet keyed by name.
        """
        wires = self.schematic._data.setdefault("wires", [])
        junctions = self.schematic._data.setdefault("junctions", [])
        for seg in wiring.segments:
            wires.append(
                {
                    "uuid": str(uuid_module.uuid4()),
                    "points": [
                        {"x": seg.x1, "y": seg.y1},
                        {"x": seg.x2, "y": seg.y2},
                    ],
                }
            )
        for x, y in wiring.junctions:
            junctions.append(
                {
                    "uuid": str(uuid_module.uuid4()),
                    "position": {"x": x, "y": y},
                    "diameter": 0,
                }
            )
        for anchor in wiring.labels:
            # LabelAnchor rotation is the direction the label points away
            # from its stub, the same convention as pin labels above.
            self._append_net_label(
                nets_by_name[anchor.net],
                anchor.net,
                anchor.x,
                anchor.y,
                anchor.rotation,
            )

    def _add_local_wiring(self, nets_by_name: Dict[str, object]) -> None:
        """Write routed wires, junctions and one label per labelled wired net.

        Args:
            nets_by_name: Circuit nets of this sheet keyed by name.
        """
        for routed in self._wiring_routed:
            self._write_wiring_result(routed.wiring, nets_by_name)
            logger.info(
                f"Wrote group {routed.group.hub}: {len(routed.wiring.segments)} wires, "
                f"{len(routed.wiring.junctions)} junctions, "
                f"{len(routed.wiring.labels)} labels"
            )
        if self._wiring_links is not None:
            wiring = self._wiring_links.wiring
            self._write_wiring_result(wiring, nets_by_name)
            # RoutedLinks.links holds every *candidate*, so reporting its
            # length alone would read like success on a sheet where every
            # link fell back to labels. The sheet router starts with an
            # empty wired set and a routed link wires exactly its two
            # pins, so wired_pins counts what actually got wires.
            routed = len(wiring.wired_pins) // 2
            logger.info(
                f"Wrote {routed} of {len(self._wiring_links.links)} "
                f"detected sheet links: {len(wiring.segments)} wires, "
                f"{len(wiring.junctions)} junctions, "
                f"{len(wiring.labels)} labels"
            )

    def _add_subcircuit_sheets(self):
        """
        For each child subcircuit instance, add a sheet using the KiCad API.
        """
        if not self.circuit.child_instances:
            logger.debug(
                "Circuit '%s' has no child subcircuits, skipping sheets.",
                self.circuit.name,
            )
            return

        logger.debug(
            "Circuit '%s' has %d child subcircuits. Adding sheet symbols...",
            self.circuit.name,
            len(self.circuit.child_instances),
        )

        plans = [
            self._sheet_plan(child_info) for child_info in self.circuit.child_instances
        ]
        sides = self._bus_pin_sides(plans)
        for plan, bus_side in zip(plans, sides):
            child_info = plan.child_info
            sub_name = child_info["sub_name"]
            usage_label = child_info["instance_label"]
            pin_list, child_nets, bus_pins = (
                plan.pin_list,
                plan.child_nets,
                plan.bus_pins,
            )
            cx, cy, width, height = plan.cx, plan.cy, plan.width, plan.height
            sheet_x, sheet_y = plan.sheet_x, plan.sheet_y

            # Create sheet using the API
            sheet = Sheet(
                uuid=str(uuid_module.uuid4()),
                position=Point(sheet_x, sheet_y),
                size=Point(width, height),  # size is a Point, not a tuple
                name=usage_label,
                filename=f"{sub_name}.kicad_sch",
            )

            # Add project name to sheet for instances generation
            sheet._project_name = self.project_name

            # Add pins for all child's net names
            grid_size = 1.27  # KiCad 50mil grid
            sheet_right = sheet_x + width
            pin_spacing = 2.54  # 100mil spacing
            start_y = sheet_y + 2.54

            # Sibling-join labels (below) go on nets shared across sheets; a
            # bus pin needs one when any of its members is shared, so collapse
            # the shared subset the same way as the pin names.
            globally_shared = self._globally_shared_net_names()
            join_names = set(
                collapse_bus_pins(
                    [n for n in pin_list if n in globally_shared], child_nets
                )
            )
            # Edge (1 right, -1 left) -> bus sheet pins on it.
            stub_pins: Dict[int, List[StubPin]] = {1: [], -1: []}
            join_label_rects: List[object] = []
            left_pins: Set[str] = set()
            pin_list = collapse_bus_pins(pin_list, child_nets)
            for net_name, side, i in self._edge_pin_order(pin_list, bus_side):
                # Ensure pin positions are grid-aligned
                pin_x = sheet_right if side == 1 else sheet_x
                pin_y = round((start_y + (i * pin_spacing)) / grid_size) * grid_size

                # Create sheet pin (a right-edge pin sits 1.27 mm inside the
                # edge; KiCad snaps it onto the edge)
                sheet_pin = SheetPin(
                    uuid=str(uuid_module.uuid4()),
                    name=self._bus_text(net_name),
                    position=Point(pin_x - 1.27 if side == 1 else pin_x, pin_y),
                    # pin_type defaults to BIDIRECTIONAL
                    # size defaults to 1.27
                )
                if side == -1:
                    left_pins.add(sheet_pin.uuid)

                sheet.pins.append(sheet_pin)
                logger.debug(
                    f"Created sheet pin '{net_name}' at position ({pin_x}, {pin_y})"
                    f" on the {'right' if side == 1 else 'left'} edge"
                )

                # A sheet pin alone does not connect to a *sibling* sheet's
                # same-named pin -- sheet pins only ever carry a net down
                # into their own sheet's hierarchical label, or up to
                # whatever the parent does with that name on the parent's
                # own page. For a net shared between two siblings (not just
                # parent/child), the only thing that actually joins them is
                # ordinary same-page net-label name-matching on the parent
                # page itself. A previous version of this code placed a
                # HIERARCHICAL-type Label at the pin's position instead,
                # but hierarchical labels have no defined connectivity
                # meaning outside an actual sheet boundary and were
                # producing wrong/dropped nets when two sibling sheets
                # shared a net (see
                # docs/notes/circuit-synth-hierarchical-sheet-net-bug.md in
                # the pcb_design_test project for the reproduction). A plain
                # LOCAL label at the same position -- only for nets actually
                # shared with a sibling, not every exposed net -- fixes it:
                # local labels of the same name anywhere on one page connect
                # without a wire, which is exactly what's needed here since
                # every sibling's sheet pin for this net lives on this same
                # parent page.
                if net_name in bus_pins:
                    # The bus stub (below) carries the bus label instead.
                    bus, names = bus_pins[net_name]
                    members = members_with_pins(
                        bus,
                        names,
                        self._pinned_net_names(include_child_sheets=False),
                    )
                    stub_pins[side].append((pin_x, pin_y, net_name, members))
                    continue
                if net_name in join_names:
                    join_label_rects.append(
                        bus_drawing.label_text_rect(
                            bus_drawing.LabelSpec(
                                self._bus_text(net_name), pin_x, pin_y, 0.0
                            )
                        )
                    )
                    sibling_join_label = Label(
                        uuid=str(uuid_module.uuid4()),
                        position=Point(pin_x, pin_y),
                        text=self._bus_text(net_name),
                        label_type=LabelType.LOCAL,
                        rotation=0.0,
                    )
                    if not hasattr(self.schematic, "_data"):
                        self.schematic.labels.append(sibling_join_label)
                    else:
                        if "labels" not in self.schematic._data:
                            self.schematic._data["labels"] = []
                        self.schematic._data["labels"].append(
                            {
                                "uuid": sibling_join_label.uuid,
                                "position": {
                                    "x": sibling_join_label.position.x,
                                    "y": sibling_join_label.position.y,
                                },
                                "text": sibling_join_label.text,
                                "label_type": sibling_join_label.label_type.value,
                                "rotation": sibling_join_label.rotation,
                                "size": sibling_join_label.size,
                            }
                        )

            for side, edge_pins in stub_pins.items():
                if edge_pins:
                    # Joined with the other sheets' pins of the same bus (and,
                    # with draw_wires, the hub row) in _add_bus_drawings.
                    self._deferred_parent_stubs.append(
                        (edge_pins, join_label_rects, (side, 0))
                    )

            # Add sheet to schematic _data directly to bypass kicad-sch-api methods
            if not hasattr(self.schematic, "_data"):
                self.schematic.sheets.append(sheet)
            else:
                if "sheets" not in self.schematic._data:
                    self.schematic._data["sheets"] = []
                # Convert Sheet to dict for storage
                sheet_dict = {
                    "uuid": sheet.uuid,
                    "position": {"x": sheet.position.x, "y": sheet.position.y},
                    "size": {
                        "width": sheet.size.x,
                        "height": sheet.size.y,
                    },  # Parser expects width/height
                    "name": sheet.name,
                    "filename": sheet.filename,
                    "pins": [
                        {
                            "uuid": pin.uuid,
                            "name": pin.name,
                            "position": {"x": pin.position.x, "y": pin.position.y},
                            "pin_type": (
                                pin.pin_type.value
                                if hasattr(pin.pin_type, "value")
                                else pin.pin_type
                            ),
                            "size": pin.size,
                            **(
                                {"rotation": 180, "justify": "left"}
                                if pin.uuid in left_pins
                                else {}
                            ),
                        }
                        for pin in sheet.pins
                    ],
                    "project_name": self.project_name
                    or "",  # Add project name for instances
                    "page_number": "2",  # Default page number for sub-sheets
                }
                self.schematic._data["sheets"].append(sheet_dict)

            # Draw bounding box around sheet if requested
            if self.draw_bounding_boxes:
                # Get bbox dimensions (includes label extensions)
                bbox_width = child_info.get("bbox_width", width + 20)
                bbox_height = child_info.get("bbox_height", height)

                # Calculate bbox corners from center position
                bbox_min_x = cx - (bbox_width / 2)
                bbox_min_y = cy - (bbox_height / 2)
                bbox_max_x = cx + (bbox_width / 2)
                bbox_max_y = cy + (bbox_height / 2)

                # TODO: Add Rectangle graphic for sheet bbox
                # Rectangle drawing not yet supported in kicad-sch-api
                # bbox_rect = Rectangle(
                #     top_left=Point(bbox_min_x, bbox_max_y),
                #     bottom_right=Point(bbox_max_x, bbox_min_y),
                # )

                logger.debug(
                    f"  Drew sheet bbox: ({bbox_min_x:.1f}, {bbox_min_y:.1f}) to "
                    f"({bbox_max_x:.1f}, {bbox_max_y:.1f})"
                )

            # Track sheet symbol UUID for hierarchical references
            self.sheet_symbol_map[sub_name] = sheet.uuid

            # Debug logging for sheet creation
            logger.debug(f"=== ADDING SHEET SYMBOL ===")
            logger.debug(f"  Sheet name: {usage_label}")
            logger.debug(f"  Sheet symbol UUID: {sheet.uuid}")
            logger.debug(f"  Target schematic file: {sheet.filename}")
            logger.debug(f"  Target subcircuit: {sub_name}")
            logger.debug(f"  Current hierarchical path: {self.hierarchical_path}")
            logger.debug(f"  Stored mapping: {sub_name} -> {sheet.uuid}")
            logger.debug(f"  Added sheet '{usage_label}' with {len(pin_list)} pins")

    def _sheet_plan(self, child_info: dict) -> _SheetPlan:
        """Place one child sheet symbol and collect its pin nets.

        Args:
            child_info: One entry of ``self.circuit.child_instances``.

        Returns:
            The sheet's box (snapped to the 1.27 mm grid), its shared nets and
            its bus pins.
        """
        child_circ = self.all_subcircuits[child_info["sub_name"]]

        # Sheet pins: nets shared between this circuit and the child (single
        # source of truth, also used for the child's bus hierarchical labels)
        pin_list = shared_net_names(self.circuit, child_info, self.all_subcircuits)
        child_nets = list(
            child_circ.nets.values()
            if isinstance(child_circ.nets, dict)
            else child_circ.nets
        )

        # Bus label -> (bus, crossing member names), for the parent stubs.
        bus_pins: Dict[str, Tuple[object, List[str]]] = {}
        if bus_drawing.ENABLED:
            for net in child_nets:
                bus = getattr(net, "bus", None)
                if bus is not None and net.name in pin_list:
                    bus_pins.setdefault(bus.label, (bus, []))[1].append(net.name)

        # Use pre-calculated position and size from placement
        # These were set by _place_components() text-flow algorithm
        cx = child_info.get("x", 50.0)
        cy = child_info.get("y", 50.0)
        width = child_info.get("sheet_width", child_info.get("width", 30.0))
        height = child_info.get("sheet_height", child_info.get("height", 30.0))
        if bus_pins:
            # A bus stub starts on a sheet edge: keep both edges on the
            # 1.27 mm grid so the stub and its entries are too.
            width = round(math.ceil(width / 1.27 - 1e-9) * 1.27, 4)

        # Calculate sheet position (upper-left corner) and snap to grid
        # KiCad uses 50mil (1.27mm) grid
        grid_size = 1.27
        sheet_x = round((cx - (width / 2)) / grid_size) * grid_size
        sheet_y = round((cy - (height / 2)) / grid_size) * grid_size
        return _SheetPlan(
            child_info,
            child_nets,
            pin_list,
            bus_pins,
            cx,
            cy,
            width,
            height,
            sheet_x,
            sheet_y,
        )

    def _bus_pin_sides(
        self, plans: Sequence[_SheetPlan]
    ) -> List[Dict[str, Tuple[int, float]]]:
        """Pick the edge of each bus sheet pin: the one facing its partners.

        The partners of a bus pin on one sheet are the other sheets with a
        pin for that bus and the components on this sheet holding member pins
        of it (their symbol box with label margins, the keepout of
        :meth:`_bus_obstacles`).

        Args:
            plans: All child sheets of this circuit.

        Returns:
            Per plan, bus label -> ``(edge, sort y)``: ``edge`` from
            :func:`bus_drawing.facing_side`, ``sort y`` the mean vertical
            centre of the partners (the sheet's own centre when it has none).
        """
        sides: List[Dict[str, Tuple[int, float]]] = [{} for _ in plans]
        if not any(plan.bus_pins for plan in plans):
            return sides
        keepouts = self._bus_obstacles()[1]
        nets = (
            self.circuit.nets.values()
            if isinstance(self.circuit.nets, dict)
            else self.circuit.nets
        )
        holders: Dict[str, Set[str]] = {}
        for net in nets:
            bus = getattr(net, "bus", None)
            if bus is None:
                continue
            for ref, _ in getattr(net, "connections", None) or []:
                if ref in keepouts:
                    holders.setdefault(bus.label, set()).add(ref)
        for i, plan in enumerate(plans):
            own = plan.rect
            for label in plan.bus_pins:
                partners = [
                    other.rect
                    for j, other in enumerate(plans)
                    if j != i and label in other.bus_pins
                ]
                partners.extend(keepouts[ref] for ref in sorted(holders.get(label, ())))
                side = facing_side(own, partners)
                sort_y = (
                    sum((r.y1 + r.y2) / 2 for r in partners) / len(partners)
                    if partners
                    else (own.y1 + own.y2) / 2
                )
                sides[i][label] = (side, sort_y)
                logger.debug(
                    f"Bus sheet pin {self._bus_text(label)} on sheet "
                    f"{plan.child_info['instance_label']}: "
                    f"{'right' if side == 1 else 'left'} edge, "
                    f"{len(partners)} partners"
                )
        return sides

    @staticmethod
    def _edge_pin_order(
        pin_list: Sequence[str], bus_side: Dict[str, Tuple[int, float]]
    ) -> List[Tuple[str, int, int]]:
        """Order the pins of one sheet symbol on its two edges.

        The right edge gets the non-bus pins in ``pin_list`` order, then the
        right-facing bus pins; the left edge the left-facing bus pins. Bus
        pins on an edge are sorted by their partners' mean vertical centre.

        Args:
            pin_list: Pin names (bus members collapsed into bus pins).
            bus_side: Bus label -> ``(edge, sort y)`` (:meth:`_bus_pin_sides`).

        Returns:
            ``(pin name, edge, index on that edge)`` per pin.
        """

        def bus_pins_on(edge: int) -> List[str]:
            names = [n for n in pin_list if n in bus_side and bus_side[n][0] == edge]
            return sorted(names, key=lambda n: bus_side[n][1])

        right = [n for n in pin_list if n not in bus_side] + bus_pins_on(1)
        left = bus_pins_on(-1)
        return [(n, 1, i) for i, n in enumerate(right)] + [
            (n, -1, i) for i, n in enumerate(left)
        ]

    def _create_component_units(
        self, component_labels: Dict[str, List[Label]]
    ) -> List[ComponentUnit]:
        """
        Create ComponentUnit objects for all components.

        Each ComponentUnit bundles a component with its labels and bounding box.
        The bbox is calculated once based on the component's connected labels,
        then the unit can be moved as a whole without recalculating dimensions.

        Args:
            component_labels: Mapping of component reference to its labels

        Returns:
            List of ComponentUnit objects
        """
        from .symbol_geometry import SymbolBoundingBoxCalculator

        units = []
        logger.debug(
            f"Creating ComponentUnits for {len(self.schematic.components)} components"
        )

        for comp in self.schematic.components:
            comp_ref = comp.reference
            labels = component_labels.get(comp_ref, [])

            logger.debug(
                f"  Creating ComponentUnit for {comp_ref} with {len(labels)} labels"
            )

            # 1. Get base bbox (component body + pins + labels) in local coordinates
            lib_data = SymbolLibCache.get_symbol_data(comp.lib_id)
            if not lib_data:
                logger.warning(
                    f"No symbol data for {comp_ref} ({comp.lib_id}), skipping"
                )
                continue

            base_bbox = SymbolBoundingBoxCalculator.calculate_bounding_box(
                lib_data, include_properties=True
            )

            # 2. Convert base bbox to global coordinates
            local_min_x, local_min_y, local_max_x, local_max_y = base_bbox
            global_min_x = comp.position.x + local_min_x
            global_min_y = comp.position.y + local_min_y
            global_max_x = comp.position.x + local_max_x
            global_max_y = comp.position.y + local_max_y

            # 3. Extend bbox to include this component's labels
            LABEL_CHAR_WIDTH = 1.27  # mm per character
            LABEL_PADDING = 2.54  # vertical padding around label

            logger.debug(
                f"  Base bbox (global): min=({global_min_x:.1f}, {global_min_y:.1f}), max=({global_max_x:.1f}, {global_max_y:.1f})"
            )

            for label in labels:
                label_length = len(label.text) * LABEL_CHAR_WIDTH
                logger.debug(
                    f"    Label '{label.text}' at ({label.position.x:.1f}, {label.position.y:.1f}), rotation={label.rotation}°, length={label_length:.1f}mm"
                )

                # Extend bbox based on label rotation
                # Labels extend IN THE DIRECTION the pin points (not opposite)
                if label.rotation == 0:  # Right pin → label extends RIGHT
                    old_max_x = global_max_x
                    global_max_x = max(global_max_x, label.position.x + label_length)
                    global_min_y = min(global_min_y, label.position.y - LABEL_PADDING)
                    global_max_y = max(global_max_y, label.position.y + LABEL_PADDING)
                    logger.debug(
                        f"      0° (right pin): extended max_x from {old_max_x:.1f} to {global_max_x:.1f}"
                    )

                elif label.rotation == 90:  # Up pin → label extends UP
                    old_min_y = global_min_y
                    global_min_y = min(global_min_y, label.position.y - label_length)
                    global_min_x = min(global_min_x, label.position.x - LABEL_PADDING)
                    global_max_x = max(global_max_x, label.position.x + LABEL_PADDING)
                    logger.debug(
                        f"      90° (up pin): extended min_y from {old_min_y:.1f} to {global_min_y:.1f}"
                    )

                elif label.rotation == 180:  # Left pin → label extends LEFT
                    old_min_x = global_min_x
                    global_min_x = min(global_min_x, label.position.x - label_length)
                    global_min_y = min(global_min_y, label.position.y - LABEL_PADDING)
                    global_max_y = max(global_max_y, label.position.y + LABEL_PADDING)
                    logger.debug(
                        f"      180° (left pin): extended min_x from {old_min_x:.1f} to {global_min_x:.1f}"
                    )

                elif label.rotation == 270:  # Down pin → label extends DOWN
                    old_max_y = global_max_y
                    global_max_y = max(global_max_y, label.position.y + label_length)
                    global_min_x = min(global_min_x, label.position.x - LABEL_PADDING)
                    global_max_x = max(global_max_x, label.position.x + LABEL_PADDING)
                    logger.debug(
                        f"      270° (down pin): extended max_y from {old_max_y:.1f} to {global_max_y:.1f}"
                    )

            # 4. Create ComponentUnit
            unit = ComponentUnit(
                component=comp,
                labels=labels,
                bbox_min_x=global_min_x,
                bbox_min_y=global_min_y,
                bbox_max_x=global_max_x,
                bbox_max_y=global_max_y,
                bbox_graphic=None,  # Will be created later if draw_bounding_boxes=True
            )

            units.append(unit)
            logger.debug(
                f"  Final bbox (global): min=({global_min_x:.1f}, {global_min_y:.1f}), max=({global_max_x:.1f}, {global_max_y:.1f})"
            )
            logger.debug(
                f"  Created ComponentUnit: {comp_ref} bbox={unit.width:.1f}×{unit.height:.1f}mm"
            )

        logger.info(f"Created {len(units)} ComponentUnits")
        return units

    def _draw_component_unit_bboxes(self, units: List[ComponentUnit]) -> None:
        """
        Draw bounding box rectangles for ComponentUnits.

        Creates a Rectangle graphic for each unit's bbox and adds it to the schematic.
        Much simpler than the old proximity-based approach - we already know the exact bbox!

        Args:
            units: List of ComponentUnit objects with calculated bboxes
        """
        logger.debug(f"Drawing bounding boxes for {len(units)} ComponentUnits")

        for unit in units:
            # TODO: Create Rectangle graphic from bbox coordinates
            # Rectangle drawing not yet supported in kicad-sch-api
            # bbox_rect = Rectangle(
            #     top_left=Point(unit.bbox_min_x, unit.bbox_max_y),
            #     bottom_right=Point(unit.bbox_max_x, unit.bbox_min_y),
            # )
            # unit.bbox_graphic = bbox_rect
            pass

            logger.debug(
                f"  Drew bbox for {unit.reference}: "
                f"({unit.bbox_min_x:.1f}, {unit.bbox_min_y:.1f}) to "
                f"({unit.bbox_max_x:.1f}, {unit.bbox_max_y:.1f})"
            )

        logger.info(f"Drew {len(units)} bounding box rectangles")

    def _add_component_bounding_boxes(self):
        """Add bounding box rectangles using KiCad API."""
        logger.debug(
            f"Adding bounding boxes for {len(self.schematic.components)} components"
        )

        # Check if labels are available
        import sys

        print(
            f"\n🔍 BBOX: Checking for labels in schematic", file=sys.stderr, flush=True
        )
        if hasattr(self.schematic, "labels"):
            print(
                f"🔍 BBOX: ✅ Has labels, count: {len(self.schematic.labels)}",
                file=sys.stderr,
                flush=True,
            )
            for i, label in enumerate(self.schematic.labels[:10]):
                print(f"🔍 BBOX:   Label[{i}]: {label}", file=sys.stderr, flush=True)
        else:
            print(f"🔍 BBOX: ❌ No labels attribute", file=sys.stderr, flush=True)

        # Use schematic components (with updated positions) instead of circuit components
        for comp in self.schematic.components:
            # Get precise bounding box from existing calculator
            lib_data = SymbolLibCache.get_symbol_data(comp.lib_id)
            if not lib_data:
                logger.warning(
                    f"No symbol data found for {comp.lib_id}, skipping bounding box"
                )
                continue

            try:
                from .symbol_geometry import SymbolBoundingBoxCalculator

                # Calculate component bbox including pin labels for accurate collision detection
                print(
                    f"\n🔍 BBOX: Calculating bbox for {comp.reference} at ({comp.position.x:.3f}, {comp.position.y:.3f})",
                    file=sys.stderr,
                    flush=True,
                )

                min_x, min_y, max_x, max_y = (
                    SymbolBoundingBoxCalculator.calculate_bounding_box(
                        lib_data, include_properties=True
                    )
                )

                print(
                    f"🔍 BBOX: Base component bbox: ({min_x:.2f}, {min_y:.2f}) to ({max_x:.2f}, {max_y:.2f})",
                    file=sys.stderr,
                    flush=True,
                )

                # Extend bbox to include all nearby hierarchical labels
                LABEL_CHAR_WIDTH = (
                    1.27  # mm per character (matches KiCad default font size)
                )
                LABEL_PROXIMITY = (
                    30.0  # Fixed proximity radius for detecting nearby labels
                )

                for label in self.schematic.labels:
                    if label.label_type.value != "hierarchical_label":
                        continue

                    # Calculate distance to component
                    dx = abs(label.position.x - comp.position.x)
                    dy = abs(label.position.y - comp.position.y)
                    dist = (dx**2 + dy**2) ** 0.5

                    if dist < LABEL_PROXIMITY:
                        # Calculate label dimensions
                        label_length = len(label.text) * LABEL_CHAR_WIDTH

                        # Extend bbox based on label rotation
                        label_rel_x = label.position.x - comp.position.x
                        label_rel_y = label.position.y - comp.position.y

                        # Horizontal label (0° or 180°)
                        if label.rotation in [0, 180]:
                            if label.rotation == 180:  # Label extends to the left
                                min_x = min(min_x, label_rel_x - label_length)
                            else:  # Label extends to the right
                                max_x = max(max_x, label_rel_x + label_length)
                            # Add small vertical padding
                            min_y = min(min_y, label_rel_y - 2.54)
                            max_y = max(max_y, label_rel_y + 2.54)
                        # Vertical label (90° or 270°)
                        else:
                            if label.rotation == 270:  # Label extends down (positive Y)
                                max_y = max(max_y, label_rel_y + label_length)
                            else:  # Label extends up (90°, negative Y)
                                min_y = min(min_y, label_rel_y - label_length)
                            # Add small horizontal padding
                            min_x = min(min_x, label_rel_x - 2.54)
                            max_x = max(max_x, label_rel_x + 2.54)

                        print(
                            f"🔍 BBOX:   Label '{label.text}' ({len(label.text)} chars, {label.rotation}°) at rel ({label_rel_x:.2f}, {label_rel_y:.2f})",
                            file=sys.stderr,
                            flush=True,
                        )

                print(
                    f"🔍 BBOX: Final bbox with labels: ({min_x:.2f}, {min_y:.2f}) to ({max_x:.2f}, {max_y:.2f})",
                    file=sys.stderr,
                    flush=True,
                )

                # TODO: Create Rectangle using API types
                # Rectangle drawing not yet supported in kicad-sch-api
                # bbox_rect = Rectangle(
                #     top_left=Point(comp.position.x + min_x, comp.position.y + max_y),
                #     bottom_right=Point(comp.position.x + max_x, comp.position.y + min_y),
                # )
                logger.debug(
                    f"Added bounding box for {comp.reference} at ({comp.position.x + min_x:.2f}, {comp.position.y + min_y:.2f}) to ({comp.position.x + max_x:.2f}, {comp.position.y + max_y:.2f})"
                )

            except Exception as e:
                logger.error(
                    f"Failed to add bounding box for {comp.reference} ({comp.lib_id}): {e}"
                )
                continue

    def _add_annotations(self):
        """Add text annotations (TextBox, TextProperty, etc.) to the schematic."""
        if not hasattr(self.circuit, "_annotations") or not self.circuit._annotations:
            return

        logger.debug(
            f"Adding {len(self.circuit._annotations)} annotations to schematic"
        )

        for annotation in self.circuit._annotations:
            try:
                # Handle both annotation objects and dictionary data
                if isinstance(annotation, dict):
                    annotation_type = annotation.get("type", "Unknown")
                elif hasattr(annotation, "__class__"):
                    annotation_type = annotation.__class__.__name__
                else:
                    annotation_type = type(annotation).__name__

                if annotation_type == "TextBox":
                    self._add_textbox_annotation(annotation)
                elif annotation_type == "TextProperty":
                    self._add_text_annotation(annotation)
                elif annotation_type == "Table":
                    self._add_table_annotation(annotation)
                elif annotation_type == "Image":
                    self._add_image_annotation(annotation)
                else:
                    logger.warning(f"Unknown annotation type: {annotation_type}")

            except Exception as e:
                logger.error(f"Failed to add annotation {annotation}: {e}")

    def _add_textbox_annotation(self, textbox):
        """Add a TextBox annotation as a KiCad text_box element."""
        from kicad_sch_api.core.types import Text

        # Handle both dictionary data and object data
        if isinstance(textbox, dict):
            text = textbox.get("text", "")
            position = textbox.get(
                "position", (184.0, 110.0)
            )  # Double the default coordinates
            text_size = textbox.get("text_size", 1.27)
            rotation = textbox.get("rotation", 0)
            size = textbox.get("size", (40.0, 20.0))
            margins = textbox.get("margins", (1.0, 1.0, 1.0, 1.0))
            background = textbox.get("background", True)
            background_color = textbox.get("background_color", "white")
            border = textbox.get("border", True)
            uuid = textbox.get("uuid", "")
        else:
            text = textbox.text
            position = textbox.position
            text_size = textbox.text_size
            rotation = textbox.rotation
            size = textbox.size
            margins = textbox.margins
            background = textbox.background
            background_color = textbox.background_color
            border = textbox.border
            uuid = textbox.uuid

        # Use add_text_box() method from kicad-sch-api
        import uuid as uuid_module

        # Don't escape here - kicad-sch-api should handle escaping during save
        # Passing raw text so it can be properly escaped when writing S-expressions

        textbox_uuid = self.schematic.add_text_box(
            text=text,
            position=Point(position[0], position[1]),
            size=Point(size[0], size[1]),
            rotation=rotation,
            font_size=text_size,
            margins=margins,
            exclude_from_sim=False,
        )

        logger.debug(f"Added TextBox annotation: '{text}' at {position}")

    def _add_text_annotation(self, text_prop):
        """Add a TextProperty annotation as a simple KiCad text element."""
        from kicad_sch_api.core.types import Text

        # Handle both dictionary data and object data
        if isinstance(text_prop, dict):
            text = text_prop.get("text", "")
            position = text_prop.get("position", (10.0, 10.0))
            size = text_prop.get("size", 1.27)
            rotation = text_prop.get("rotation", 0)
            bold = text_prop.get("bold", False)
            italic = text_prop.get("italic", False)
            color = text_prop.get("color", "black")
            uuid = text_prop.get("uuid", "")
        else:
            text = text_prop.text
            position = text_prop.position
            size = text_prop.size
            rotation = text_prop.rotation
            bold = text_prop.bold
            italic = text_prop.italic
            color = text_prop.color
            uuid = text_prop.uuid

        # Use add_text() method from kicad-sch-api with correct parameters
        text_uuid = self.schematic.add_text(
            text=text,
            position=Point(position[0], position[1]),
            rotation=rotation,
            size=size,
            exclude_from_sim=False,
        )

        logger.debug(f"Added TextProperty annotation: '{text}' at {position}")

    def _add_table_annotation(self, table):
        """Add a Table annotation as multiple text elements."""
        # Handle both dictionary data and object data
        if isinstance(table, dict):
            data = table.get("data", [])
            position = table.get("position", (10.0, 10.0))
            cell_width = table.get("cell_width", 20.0)
            cell_height = table.get("cell_height", 5.0)
            text_size = table.get("text_size", 1.0)
            header_bold = table.get("header_bold", True)
            uuid = table.get("uuid", "")
        else:
            data = table.data
            position = table.position
            cell_width = table.cell_width
            cell_height = table.cell_height
            text_size = table.text_size
            header_bold = table.header_bold
            uuid = table.uuid

        logger.debug(f"Adding Table annotation with {len(data)} rows at {position}")

        x_start, y_start = position

        for row_idx, row in enumerate(data):
            for col_idx, cell_text in enumerate(row):
                if cell_text:  # Skip empty cells
                    cell_x = x_start + (col_idx * cell_width)
                    cell_y = y_start + (row_idx * cell_height)

                    from kicad_sch_api.core.types import Text

                    text_element = Text(
                        uuid=f"{uuid}_{row_idx}_{col_idx}",
                        position=Point(cell_x, cell_y),
                        text=str(cell_text),
                        rotation=0.0,
                        size=text_size,
                        exclude_from_sim=False,
                    )

                    self.schematic.add_text(text_element)

    def _add_image_annotation(self, image):
        """Add an Image annotation as an embedded image in the schematic."""
        import base64
        from pathlib import Path

        # Handle both dictionary data and object data
        if isinstance(image, dict):
            image_path = image.get("image_path", "")
            position = image.get("position", (100.0, 100.0))
            scale = image.get("scale", 1.0)
            uuid = image.get("uuid", "")
        else:
            image_path = image.image_path
            position = image.position
            scale = image.scale
            uuid = image.uuid

        # Ensure position is a tuple (not a list) for kicad-sch-api
        # This can happen if the annotation was serialized/deserialized through JSON
        if isinstance(position, list):
            position = tuple(position)

        # Read and encode the image file
        try:
            image_file = Path(image_path)
            if not image_file.exists():
                logger.error(f"Image file not found: {image_path}")
                return

            # Validate file size (max 10MB to prevent bloating schematics)
            MAX_IMAGE_SIZE = 10 * 1024 * 1024  # 10MB
            file_size = image_file.stat().st_size
            if file_size > MAX_IMAGE_SIZE:
                logger.error(
                    f"Image file too large: {file_size / (1024*1024):.2f}MB "
                    f"(max {MAX_IMAGE_SIZE / (1024*1024):.0f}MB). "
                    f"File: {image_path}"
                )
                return

            # Validate file type by checking magic bytes
            with open(image_file, "rb") as f:
                header = f.read(8)

                # Check for common image formats by magic bytes
                is_valid_image = False
                image_type = "unknown"

                if header.startswith(b"\x89PNG\r\n\x1a\n"):
                    is_valid_image = True
                    image_type = "PNG"
                elif header.startswith(b"\xff\xd8\xff"):
                    is_valid_image = True
                    image_type = "JPEG"
                elif header.startswith(b"GIF87a") or header.startswith(b"GIF89a"):
                    is_valid_image = True
                    image_type = "GIF"
                elif header.startswith(b"BM"):
                    is_valid_image = True
                    image_type = "BMP"
                elif header.startswith(b"RIFF") and header[8:12] == b"WEBP":
                    is_valid_image = True
                    image_type = "WEBP"

                if not is_valid_image:
                    logger.error(
                        f"Invalid or unsupported image file format. "
                        f"Supported formats: PNG, JPEG, GIF, BMP, WEBP. "
                        f"File: {image_path}"
                    )
                    return

                logger.debug(
                    f"Validated {image_type} image: {image_path} ({file_size / 1024:.1f}KB)"
                )

                # Read full file for encoding
                f.seek(0)
                image_data = base64.b64encode(f.read()).decode("utf-8")

            # Add image using kicad-sch-api
            image_uuid = self.schematic.add_image(
                position=position, data=image_data, scale=scale
            )

            logger.debug(
                f"Added Image annotation: '{image_path}' at {position} with scale {scale}"
            )

        except Exception as e:
            logger.error(f"Failed to add image annotation from {image_path}: {e}")

    def _add_paper_size(self, schematic_expr: list):
        """Add paper size to the schematic expression."""
        # Find the right place to insert paper size
        for i, item in enumerate(schematic_expr):
            if isinstance(item, list) and item and item[0] == Symbol("uuid"):
                # Insert paper after uuid
                schematic_expr.insert(i + 1, [Symbol("paper"), self.paper_size])
                break

    def _populate_lib_symbols(self):
        """Populate lib_symbols dict in the Schematic object."""
        # For now, just use an empty dict
        # The kicad-sch-api will handle symbol definitions automatically
        self.schematic.lib_symbols = {}
        logger.debug("Populated lib_symbols (kicad-sch-api handles definitions)")

    def _add_symbol_definitions(self, schematic_expr: list):
        """
        Add symbol definitions to the lib_symbols section.
        """
        logger.info(
            f"🔍 _add_symbol_definitions: Starting with {len(self.schematic.components)} components"
        )

        # Find or create lib_symbols block
        lib_symbols_block = None
        for item in schematic_expr:
            if (
                isinstance(item, list)
                and item
                and isinstance(item[0], Symbol)
                and item[0].value() == "lib_symbols"
            ):
                lib_symbols_block = item
                logger.info(
                    f"✅ Found existing lib_symbols block at position {schematic_expr.index(item)}"
                )
                break

        if not lib_symbols_block:
            logger.warning("⚠️ No lib_symbols block found, creating new one")
            lib_symbols_block = [Symbol("lib_symbols")]
            # Insert after paper
            for i, item in enumerate(schematic_expr):
                if isinstance(item, list) and item and item[0] == Symbol("paper"):
                    schematic_expr.insert(i + 1, lib_symbols_block)
                    logger.info(
                        f"✅ Inserted lib_symbols block after paper at position {i+1}"
                    )
                    break

        # Clear any existing symbols in the lib_symbols block
        # Keep only the first element which is the Symbol("lib_symbols")
        if lib_symbols_block and len(lib_symbols_block) > 1:
            logger.info(
                f"🧹 Clearing {len(lib_symbols_block)-1} existing items from lib_symbols block"
            )
            lib_symbols_block[:] = [lib_symbols_block[0]]

        # Gather all lib_ids
        symbol_ids = set()
        for comp in self.schematic.components:
            symbol_ids.add(comp.lib_id)
            logger.debug(f"  Component {comp.reference}: lib_id = {comp.lib_id}")

        logger.info(
            f"📚 Processing {len(symbol_ids)} unique lib_ids: {sorted(symbol_ids)}"
        )

        for sym_id in sorted(symbol_ids):
            logger.info(f"📚 SCHEMATIC_WRITER: Fetching symbol data for '{sym_id}'")
            lib_data = SymbolLibCache.get_symbol_data(sym_id)
            if not lib_data:
                logger.error(
                    f"❌ No symbol library data found for '{sym_id}'. Skipping definition."
                )
                continue
            logger.debug(
                f"    ✅ SCHEMATIC_WRITER: Got symbol data for '{sym_id}' with properties: {list(lib_data.get('properties', {}).keys()) if isinstance(lib_data, dict) else 'N/A'}"
            )

            # Check if graphics data is missing from cache - if so, use Python fallback
            if "graphics" not in lib_data or not lib_data["graphics"]:
                logger.info(
                    f"Graphics data missing for {sym_id}, using Python fallback"
                )
                try:
                    python_lib_data = PythonSymbolLibCache.get_symbol_data(sym_id)
                    if python_lib_data and "graphics" in python_lib_data:
                        # Merge graphics data from Python cache into cache data
                        lib_data["graphics"] = python_lib_data["graphics"]
                        logger.info(
                            f"Added {len(python_lib_data['graphics'])} graphics elements from Python cache"
                        )
                    else:
                        logger.warning(
                            f"Python fallback also has no graphics for {sym_id}"
                        )
                except Exception as e:
                    logger.warning(
                        f"Failed to get graphics from Python fallback for {sym_id}: {e}"
                    )
            else:
                pass  # Graphics data already available

            if isinstance(lib_data, list):
                # It's already an S-expression block
                logger.info(f"✅ Adding S-expression symbol definition for {sym_id}")
                lib_symbols_block.append(lib_data)
            else:
                # Build from JSON-based library data
                logger.info(f"🔨 Building symbol definition from JSON for {sym_id}")
                new_sym_def = self._create_symbol_definition(sym_id, lib_data)
                if new_sym_def:
                    logger.info(
                        f"✅ Created symbol definition for {sym_id}, adding to lib_symbols"
                    )
                    if isinstance(new_sym_def[0], Symbol):
                        lib_symbols_block.append(new_sym_def)
                    else:
                        lib_symbols_block.extend(new_sym_def)
                else:
                    logger.error(f"❌ Failed to create symbol definition for {sym_id}")

        logger.info(
            f"📦 lib_symbols block now has {len(lib_symbols_block)} items (including header)"
        )
        # Only show error if we have components but no symbols
        if len(lib_symbols_block) <= 1 and len(self.schematic.components) > 0:
            logger.error(
                "❌❌❌ lib_symbols block is EMPTY - no symbol definitions added!"
            )
        elif len(lib_symbols_block) <= 1 and len(self.schematic.components) == 0:
            logger.info(
                "📋 No components in this sheet (hierarchical sheet with sub-sheets only)"
            )

    def _create_symbol_definition(self, lib_id: str, lib_data: dict):
        """
        Build a full KiCad (symbol ...) block from the library JSON data.
        """
        logger.debug(f"🔧 SCHEMATIC_WRITER: Creating symbol definition for '{lib_id}'")
        base_name = lib_id.split(":")[-1]

        symbol_block = [
            Symbol("symbol"),
            lib_id,
            [Symbol("pin_numbers"), Symbol("hide")],
            [Symbol("pin_names"), [Symbol("offset"), 0]],
            [Symbol("exclude_from_sim"), Symbol("no")],
            [Symbol("in_bom"), Symbol("yes")],
            [Symbol("on_board"), Symbol("yes")],
        ]

        # Properties
        props = lib_data.get("properties", {})
        logger.debug(
            f"    📋 SCHEMATIC_WRITER: Symbol '{lib_id}' has {len(props)} properties"
        )
        for prop_name, prop_value in props.items():
            logger.debug(
                f"        🏷️  SCHEMATIC_WRITER: Property '{prop_name}' = '{prop_value}' (type: {type(prop_value).__name__})"
            )
            hide_symbol = Symbol("no")
            if prop_name in (
                "Footprint",
                "Datasheet",
                "Description",
                "ki_keywords",
                "ki_fp_filters",
            ):
                hide_symbol = Symbol("yes")

            symbol_block.append(
                [
                    Symbol("property"),
                    prop_name,
                    prop_value,
                    [Symbol("at"), 0.0, 0.0, 0],
                    [
                        Symbol("effects"),
                        [Symbol("font"), [Symbol("size"), 1.27, 1.27]],
                        [Symbol("hide"), hide_symbol],
                    ],
                ]
            )

        # Graphics
        shapes = lib_data.get("graphics", [])
        if shapes:
            body_sym_name = f"{base_name}_0_1"
            body_sym_block = [Symbol("symbol"), body_sym_name]

            for g in shapes:
                shape_type = g.get("shape_type", "").lower()
                shape_expr = None

                if shape_type == "rectangle":
                    st = g.get("start", [0, 0])
                    en = g.get("end", [0, 0])
                    shape_expr = rectangle_s_expr(
                        start_x=st[0],
                        start_y=st[1],
                        end_x=en[0],
                        end_y=en[1],
                        stroke_width=g.get("stroke_width", 0.254),
                        fill_type=g.get("fill_type", "none"),
                    )
                elif shape_type == "polyline":
                    pts = g.get("points", [])
                    shape_expr = polyline_s_expr(
                        points=pts,
                        stroke_width=g.get("stroke_width", 0.254),
                        stroke_type=g.get("stroke_type", "default"),
                        fill_type=g.get("fill_type", "none"),
                    )
                elif shape_type == "circle":
                    cx, cy = g.get("center", [0, 0])
                    r = g.get("radius", 2.54)

                    # TestPoint handling
                    if "TestPoint" in lib_id:
                        r = r * TESTPOINT_RADIUS_SCALE_FACTOR

                    shape_expr = circle_s_expr(
                        center_x=cx,
                        center_y=cy,
                        radius=r,
                        stroke_width=g.get("stroke_width", 0.254),
                        fill_type=g.get("fill_type", "none"),
                    )
                elif shape_type == "arc":
                    start = g.get("start", [0, 0])
                    mid = g.get("mid", None)
                    end = g.get("end", [0, 0])

                    is_valid, corrected_mid = validate_arc_geometry(start, mid, end)

                    if not is_valid:
                        logger.warning(
                            f"Arc in '{lib_id}' has invalid geometry, skipping"
                        )
                        continue

                    if corrected_mid != mid:
                        mid = corrected_mid

                    shape_expr = arc_s_expr(
                        start_xy=start,
                        mid_xy=mid,
                        end_xy=end,
                        stroke_width=g.get("stroke_width", 0.254),
                    )

                if shape_expr:
                    body_sym_block.append(shape_expr)

            symbol_block.append(body_sym_block)

        # Pins
        pins = lib_data.get("pins", [])
        if pins:
            pin_sym_name = f"{base_name}_1_1"
            pin_sym_block = [Symbol("symbol"), pin_sym_name]

            for p in pins:
                pin_func = p.get("function", "passive")
                px = float(p.get("x", 0))
                py = float(p.get("y", 0))
                orientation = int(p.get("orientation", 0))
                length = float(p.get("length", 2.54))
                # Ensure pin names are always strings, even if they're numeric
                pin_name = str(p.get("name", "~"))
                pin_num = str(p.get("number", ""))

                pin_sym_block.append(
                    [
                        Symbol("pin"),
                        Symbol(pin_func),
                        Symbol("line"),
                        [Symbol("at"), px, py, orientation],
                        [Symbol("length"), length],
                        [
                            Symbol("name"),
                            pin_name,
                            [
                                Symbol("effects"),
                                [Symbol("font"), [Symbol("size"), 1.27, 1.27]],
                            ],
                        ],
                        [
                            Symbol("number"),
                            pin_num,
                            [
                                Symbol("effects"),
                                [Symbol("font"), [Symbol("size"), 1.27, 1.27]],
                            ],
                        ],
                    ]
                )

            symbol_block.append(pin_sym_block)

        return symbol_block

    def _add_sheet_instances(self, schematic_expr: list):
        """Add sheet_instances section or replace empty one."""
        # Use schematic UUID for proper reference assignment
        path = (
            f"/{self.schematic.uuid}"
            if hasattr(self.schematic, "uuid") and self.schematic.uuid
            else "/"
        )
        sheet_instances = [
            Symbol("sheet_instances"),
            [Symbol("path"), path, [Symbol("page"), "1"]],
        ]

        # Check if sheet_instances already exists
        for i, item in enumerate(schematic_expr):
            if isinstance(item, list) and item and item[0] == Symbol("sheet_instances"):
                # Replace empty sheet_instances with proper one
                if len(item) <= 1:  # Empty or header-only
                    schematic_expr[i] = sheet_instances
                    return
                else:
                    # Already has content, don't duplicate
                    return

        # Find where to insert (before symbol_instances if it exists)
        insert_pos = len(schematic_expr)
        for i, item in enumerate(schematic_expr):
            if (
                isinstance(item, list)
                and item
                and item[0] == Symbol("symbol_instances")
            ):
                insert_pos = i
                break

        schematic_expr.insert(insert_pos, sheet_instances)

    def _add_symbol_instances_table(self, schematic_expr: list):
        """
        Add the symbol_instances section at the end of the schematic.
        This is CRITICAL for KiCad to properly assign component references.
        """
        # Create the symbol_instances block
        symbol_instances = [Symbol("symbol_instances")]

        # Add an entry for each component
        for comp in self.schematic.components:
            # Get the component's UUID
            comp_uuid = comp.uuid

            # Construct hierarchical path
            # For hierarchical designs, we need to include the sheet UUID in the path
            # But we need to use the correct UUID - the sheet symbol UUID from the parent, not arbitrary UUIDs
            if self.hierarchical_path and len(self.hierarchical_path) > 0:
                # For sub-sheets in a hierarchy, use the hierarchical path
                # The path should be /<sheet_uuid>/<component_uuid>
                parent_uuid = self.hierarchical_path[-1]
                path = f"/{parent_uuid}/{comp_uuid}"
            else:
                # For flat designs or the root sheet, use just the component UUID
                path = f"/{comp_uuid}"

            # Create the instance entry
            instance = [
                Symbol("path"),
                path,
                [Symbol("reference"), comp.reference],
                [Symbol("unit"), comp.unit],
                [Symbol("value"), comp.value or ""],
                [Symbol("footprint"), comp.footprint or ""],
            ]
            symbol_instances.append(instance)

        # Append the symbol_instances block to the schematic
        schematic_expr.append(symbol_instances)
        logger.debug(
            f"Added symbol_instances table with {len(self.schematic.components)} entries"
        )


def write_schematic_file(schematic, out_path: str):
    """
    Save a kicad-sch-api Schematic object to a .kicad_sch file.

    Args:
        schematic: kicad-sch-api Schematic object
        out_path: Path to write the schematic file
    """
    from pathlib import Path

    logger.info(f"Writing schematic to {out_path}")

    try:
        # QUICK FIX: Hide all properties except Reference and Value
        # (We'll remove these properties entirely later)
        logger.debug("Hiding non-essential properties (all except Reference and Value)")
        for component in schematic.components:
            # Access the raw component data
            if hasattr(component, "_data"):
                comp_data = component._data
            else:
                comp_data = component

            # Mark all properties except Reference and Value as hidden
            if hasattr(comp_data, "hidden_properties"):
                for prop_name in list(component.properties.keys()):
                    if prop_name not in ("Reference", "Value"):
                        comp_data.hidden_properties.add(prop_name)

        # Sync ComponentCollection to _data before writing
        if hasattr(schematic, "_sync_components_to_data"):
            logger.debug(
                f"Syncing {len(schematic._components)} components to _data before writing"
            )
            schematic._sync_components_to_data()

        file_path = Path(out_path)

        # Convert data to S-expression using kicad-sch-api's parser
        sexp_data = schematic._parser._schematic_data_to_sexp(schematic._data)

        # Format using kicad-sch-api's formatter
        content = schematic._formatter.format(sexp_data)

        # Ensure directory exists
        file_path.parent.mkdir(parents=True, exist_ok=True)

        # Write to file
        with open(file_path, "w", encoding="utf-8") as f:
            f.write(content)

        logger.info(f"✅ Successfully wrote schematic to {out_path}")
    except Exception as e:
        logger.error(f"❌ Failed to write schematic: {e}")
        raise
