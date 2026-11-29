"""
Schematic validation utilities for design checking.

Provides validation functions to check schematics for:
- Missing or incomplete component properties
- Manufacturing readiness
- Naming convention compliance
- Design standards

Example:
    >>> import circuit_synth as cs
    >>> circuit = cs.Circuit("MyCircuit")
    >>> r1 = cs.Component("Device:R", ref="R", value="10k")
    >>> circuit.add_component(r1)
    >>> circuit.finalize_references()
    >>>
    >>> # Validate properties
    >>> issues = cs.validate_properties(circuit, required=['MPN', 'Package'])
    >>> for issue in issues:
    ...     print(f"[{issue.severity}] {issue.component}: {issue.message}")
    >>>
    >>> # Validate manufacturing readiness
    >>> mfg_issues = cs.validate_manufacturing(circuit)
    >>>
    >>> # Run all validations
    >>> all_issues = cs.validate(circuit)
"""

from dataclasses import dataclass
from typing import List, Optional

from ..core.circuit import Circuit


@dataclass
class ValidationIssue:
    """
    Represents a validation issue found in a schematic.

    Attributes:
        severity: Issue severity ('error', 'warning', 'info')
        component: Component reference (if applicable)
        message: Human-readable issue description
        location: Position in schematic (if applicable)
        check_type: Type of check that found this issue
    """

    severity: str
    message: str
    check_type: str
    component: Optional[str] = None
    location: Optional[tuple] = None

    def __str__(self) -> str:
        """Format issue as string."""
        comp_str = f"{self.component}: " if self.component else ""
        return f"[{self.severity.upper()}] {comp_str}{self.message}"


def validate_properties(
    circuit: Circuit, required: Optional[List[str]] = None
) -> List[ValidationIssue]:
    """
    Check components have required properties.

    Validates that all components in the circuit have the specified properties.
    Default required properties are MPN, Package, and Datasheet.

    Args:
        circuit: Circuit to validate
        required: List of required property names. If None, uses default list.

    Returns:
        List of validation issues found

    Example:
        >>> circuit = cs.Circuit("Test")
        >>> r1 = cs.Component("Device:R", ref="R", value="10k")
        >>> circuit.add_component(r1)
        >>> circuit.finalize_references()
        >>> issues = cs.validate_properties(circuit, required=['MPN', 'Tolerance'])
        >>> for issue in issues:
        ...     print(issue)
        [WARNING] R1: Missing property: MPN
        [WARNING] R1: Missing property: Tolerance
    """
    issues = []
    required = required or ["MPN", "Package", "Datasheet"]

    # Iterate over component objects (not keys)
    for comp in circuit.components.values():
        for prop in required:
            # Check if component has this property (stored in _extra_fields)
            # Properties are accessed as attributes via __getattr__
            if not hasattr(comp, prop) or getattr(comp, prop, None) is None:
                issues.append(
                    ValidationIssue(
                        severity="warning",
                        component=comp.ref,
                        message=f"Missing property: {prop}",
                        check_type="properties",
                    )
                )

    return issues


def validate_manufacturing(circuit: Circuit) -> List[ValidationIssue]:
    """
    Check manufacturing readiness.

    Validates that the circuit is ready for manufacturing by checking:
    - All components have footprints (ERROR if missing)
    - All components have MPN (WARNING if missing)
    - Resistors have power ratings (WARNING if missing)
    - Capacitors have voltage ratings (WARNING if missing)

    Args:
        circuit: Circuit to validate

    Returns:
        List of validation issues found

    Example:
        >>> circuit = cs.Circuit("Test")
        >>> r1 = cs.Component("Device:R", ref="R", value="10k")
        >>> circuit.add_component(r1)
        >>> circuit.finalize_references()
        >>> issues = cs.validate_manufacturing(circuit)
        >>> errors = [i for i in issues if i.severity == 'error']
        >>> if errors:
        ...     print(f"Found {len(errors)} manufacturing errors")
    """
    issues = []

    for comp in circuit.components.values():
        # Missing footprint is an error (blocks manufacturing)
        if not comp.footprint:
            issues.append(
                ValidationIssue(
                    severity="error",
                    component=comp.ref,
                    message="Missing footprint (required for manufacturing)",
                    check_type="manufacturing",
                )
            )

        # Missing MPN is a warning (makes sourcing harder)
        if not hasattr(comp, "MPN") or not getattr(comp, "MPN", None):
            issues.append(
                ValidationIssue(
                    severity="warning",
                    component=comp.ref,
                    message="Missing MPN",
                    check_type="manufacturing",
                )
            )

        # Component-specific checks based on symbol
        if "Device:R" in comp.symbol or "Resistor" in comp.symbol:
            # Resistors should have power rating
            if not hasattr(comp, "Power") or not getattr(comp, "Power", None):
                issues.append(
                    ValidationIssue(
                        severity="warning",
                        component=comp.ref,
                        message="Missing power rating",
                        check_type="manufacturing",
                    )
                )

        elif "Device:C" in comp.symbol or "Capacitor" in comp.symbol:
            # Capacitors should have voltage rating
            if not hasattr(comp, "Voltage") or not getattr(comp, "Voltage", None):
                issues.append(
                    ValidationIssue(
                        severity="warning",
                        component=comp.ref,
                        message="Missing voltage rating",
                        check_type="manufacturing",
                    )
                )

    return issues


def validate_naming(circuit: Circuit) -> List[ValidationIssue]:
    """
    Validate reference designator naming conventions.

    Checks that components follow standard naming conventions:
    - Resistors start with 'R'
    - Capacitors start with 'C'
    - Inductors start with 'L'
    - Diodes start with 'D'
    - ICs start with 'U'
    - Connectors start with 'J'

    Args:
        circuit: Circuit to validate

    Returns:
        List of validation issues found

    Example:
        >>> circuit = cs.Circuit("Test")
        >>> r1 = cs.Component("Device:R", ref="R", value="10k")
        >>> circuit.add_component(r1)
        >>> circuit.finalize_references()
        >>> issues = cs.validate_naming(circuit)
        >>> for issue in issues:
        ...     print(issue)
    """
    issues = []

    # Expected prefix mapping
    prefix_map = {
        "Device:R": "R",
        "Resistor": "R",
        "Device:C": "C",
        "Capacitor": "C",
        "Device:L": "L",
        "Inductor": "L",
        "Device:D": "D",
        "Diode": "D",
        "Device:LED": "D",  # LEDs typically use D prefix
        "Connector": "J",
    }

    for comp in circuit.components.values():
        # Check if symbol matches any known patterns
        expected_prefix = None
        for lib_pattern, prefix in prefix_map.items():
            if lib_pattern in comp.symbol:
                expected_prefix = prefix
                break

        if expected_prefix:
            if not comp.ref.startswith(expected_prefix):
                issues.append(
                    ValidationIssue(
                        severity="warning",
                        component=comp.ref,
                        message=f"Expected prefix '{expected_prefix}' for {comp.symbol}",
                        check_type="naming",
                    )
                )

    # Check for sequential numbering gaps (informational)
    by_prefix = {}
    for comp in circuit.components.values():
        # Extract prefix and number
        prefix = "".join(c for c in comp.ref if not c.isdigit())
        number_str = "".join(c for c in comp.ref if c.isdigit())
        if number_str:
            by_prefix.setdefault(prefix, []).append(int(number_str))

    for prefix, numbers in by_prefix.items():
        numbers.sort()
        expected = list(range(1, len(numbers) + 1))
        if numbers != expected:
            issues.append(
                ValidationIssue(
                    severity="info",
                    message=f"Non-sequential numbering for {prefix}: {numbers}",
                    check_type="naming",
                )
            )

    issues.extend(validate_differential_pairs(circuit))

    return issues


def _iter_circuit_hierarchy(circuit: Circuit):
    """Yield ``circuit`` and all descendant subcircuits."""
    yield circuit
    for sub in getattr(circuit, "subcircuits", []) or []:
        yield from _iter_circuit_hierarchy(sub)


def _iter_nets(circuit: Circuit):
    nets = getattr(circuit, "nets", None)
    if nets is None:
        return []
    return list(nets.values()) if isinstance(nets, dict) else list(nets)


def validate_differential_pairs(circuit: Circuit) -> List[ValidationIssue]:
    """Validate that all differential pairs strictly end in uppercase ``_P`` and ``_N``.

    Flags:
    - Any net tagged with ``differential_pair`` whose name does not strictly end
      in uppercase ``_P`` / ``_N`` matching its base name, or whose opposite leg
      is missing.
    - Any pair of nets using non-canonical differential suffixes:
      lowercase/mixed ``_p``/``_n``, ``_DP``/``_DN``/``_DM``, trailing ``+``/``-``,
      ``_POS``/``_NEG``, or ``_PLUS``/``_MINUS``.

    Single-ended active-low nets (e.g. ``RESET_N`` with no ``RESET_P``) and
    power rails with leading signs (e.g. ``+3V3``, ``-5V``) are not flagged.
    """
    from ..core.differential_pair import is_differential_pair_net_name

    issues: List[ValidationIssue] = []

    all_nets = []
    for circ in _iter_circuit_hierarchy(circuit):
        all_nets.extend(_iter_nets(circ))

    net_names = {n.name for n in all_nets if getattr(n, "name", None)}

    # 1) Validate explicitly tagged differential-pair nets
    declared_bases = set()
    for net in all_nets:
        dp_base = getattr(net, "differential_pair", None)
        if dp_base is None:
            continue
        declared_bases.add(dp_base)
        name = getattr(net, "name", "") or ""
        if name not in (f"{dp_base}_P", f"{dp_base}_N") or not is_differential_pair_net_name(name):
            issues.append(
                ValidationIssue(
                    severity="error",
                    message=(
                        f"Differential pair net '{name}' must strictly be named "
                        f"'{dp_base}_P' or '{dp_base}_N' (uppercase '_P'/'_N' only)"
                    ),
                    check_type="naming",
                )
            )

    for dp_base in sorted(declared_bases):
        p_expected = f"{dp_base}_P"
        n_expected = f"{dp_base}_N"
        missing = [n for n in (p_expected, n_expected) if n not in net_names]
        if missing:
            issues.append(
                ValidationIssue(
                    severity="error",
                    message=(
                        f"Incomplete differential pair '{dp_base}': missing leg(s) "
                        f"{', '.join(missing)}"
                    ),
                    check_type="naming",
                )
            )

    # 2) Detect non-canonical differential-pair naming patterns across net names
    # Group candidate suffixes by normalized (case-insensitive) prefix
    non_canonical_pairs = (
        ("_DP", "_DN"),
        ("_DP", "_DM"),
        ("+", "-"),
        ("_POS", "_NEG"),
        ("_PLUS", "_MINUS"),
    )

    by_upper = {name.upper(): name for name in net_names}

    # 2a) Lowercase or mixed-case _p / _n pairs
    seen_pn_bases = set()
    for name in sorted(net_names):
        if len(name) < 3:
            continue
        suffix = name[-2:]
        if suffix.upper() not in ("_P", "_N"):
            continue
        base = name[:-2]
        base_key = base.upper()
        if base_key in seen_pn_bases:
            continue
        # Find all nets matching <base>_p / <base>_P / <base>_n / <base>_N (case-insensitive on base)
        pos_matches = [
            n for n in net_names if len(n) > 2 and n[:-2].upper() == base_key and n[-2:].upper() == "_P"
        ]
        neg_matches = [
            n for n in net_names if len(n) > 2 and n[:-2].upper() == base_key and n[-2:].upper() == "_N"
        ]
        if pos_matches and neg_matches:
            seen_pn_bases.add(base_key)
            bad = [
                n
                for n in sorted(pos_matches + neg_matches)
                if not (n.endswith("_P") or n.endswith("_N"))
            ]
            if bad:
                canonical_base = pos_matches[0][:-2]
                issues.append(
                    ValidationIssue(
                        severity="error",
                        message=(
                            f"Differential pair uses non-canonical lowercase suffix "
                            f"({', '.join(bad)}); differential pairs must strictly end in "
                            f"uppercase '_P' and '_N' (use '{canonical_base}_P' and "
                            f"'{canonical_base}_N' or DifferentialPair('{canonical_base}'))"
                        ),
                        check_type="naming",
                    )
                )

    # 2b) _DP/_DN, _DP/_DM, +/-, _POS/_NEG, _PLUS/_MINUS pairs
    reported = set()
    for pos_sfx, neg_sfx in non_canonical_pairs:
        for upper_name, orig_pos in sorted(by_upper.items()):
            if not upper_name.endswith(pos_sfx):
                continue
            prefix_upper = upper_name[: -len(pos_sfx)]
            if not prefix_upper:
                continue
            neg_upper = prefix_upper + neg_sfx
            if neg_upper not in by_upper:
                continue
            orig_neg = by_upper[neg_upper]
            pair_key = (orig_pos, orig_neg)
            if pair_key in reported:
                continue
            reported.add(pair_key)
            orig_prefix = orig_pos[: -len(pos_sfx)].rstrip("_")
            suggestion = (
                f" (use '{orig_prefix}_P' and '{orig_prefix}_N' or "
                f"DifferentialPair('{orig_prefix}'))"
                if orig_prefix
                else ""
            )
            issues.append(
                ValidationIssue(
                    severity="error",
                    message=(
                        f"Differential pair ('{orig_pos}', '{orig_neg}') uses non-canonical "
                        f"'{pos_sfx}'/'{neg_sfx}' suffixes; differential pairs must strictly "
                        f"end in uppercase '_P' and '_N'{suggestion}"
                    ),
                    check_type="naming",
                )
            )

    return issues


def validate(
    circuit: Circuit, checks: Optional[List[str]] = None
) -> List[ValidationIssue]:
    """
    Run multiple validation checks on a circuit.

    Convenience function that runs specified validation checks and returns
    all issues found.

    Args:
        circuit: Circuit to validate
        checks: List of check types to run. Available:
            - 'properties': Check required properties
            - 'manufacturing': Check manufacturing readiness
            - 'naming': Check naming conventions
            - 'all': Run all checks (default)

    Returns:
        List of all validation issues found

    Example:
        >>> circuit = cs.Circuit("Test")
        >>> r1 = cs.Component("Device:R", ref="R", value="10k")
        >>> circuit.add_component(r1)
        >>> circuit.finalize_references()
        >>>
        >>> # Run all checks
        >>> all_issues = cs.validate(circuit)
        >>>
        >>> # Run specific checks
        >>> mfg_issues = cs.validate(circuit, checks=['manufacturing'])
        >>>
        >>> # Display results
        >>> for issue in all_issues:
        ...     print(issue)
    """
    checks = checks or ["all"]
    all_issues = []

    if "all" in checks or "properties" in checks:
        all_issues.extend(validate_properties(circuit))

    if "all" in checks or "manufacturing" in checks:
        all_issues.extend(validate_manufacturing(circuit))

    if "all" in checks or "naming" in checks:
        all_issues.extend(validate_naming(circuit))

    return all_issues
