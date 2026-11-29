"""Differential pairs and differential-pair buses with strict ``_P`` / ``_N`` naming.

KiCad's differential pair router pairs nets that share a base prefix and end in
matching polarity suffixes.  To keep naming consistent and unambiguous across
all schematics and PCBs, ``circuit-synth`` enforces **strictly uppercase**
``_P`` and ``_N`` suffixes on all differential pairs:

- :class:`DifferentialPair` creates ``<name>_P`` and ``<name>_N``.
- :class:`DifferentialBus` (also available via :meth:`Bus.differential`) creates
  indexed pairs (``<name>0_P`` / ``<name>0_N``, ...) or named-lane pairs
  (``<name>_TX_P`` / ``<name>_TX_N``, ...) backed by a KiCad group bus
  ``{NET0_P NET0_N ...}`` so hierarchical sheets collapse to a single bus pin
  while every electrical net ends strictly in ``_P`` or ``_N``.
"""

import re
from typing import Any, Dict, Iterator, List, Optional, Sequence, Tuple, Union

from loguru import logger

from .bus import BusRef
from .decorators import get_current_circuit
from .net import Net

_BASE_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_LANE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_]*$")

# Suffixes that indicate the caller passed a polarity-bearing leg name or a
# non-canonical convention instead of a clean differential-pair base name.
_FORBIDDEN_BASE_SUFFIXES: Tuple[str, ...] = (
    "_P",
    "_N",
    "_DP",
    "_DN",
    "_DM",
    "_POS",
    "_NEG",
    "_PLUS",
    "_MINUS",
)

# Bare tokens rejected as named lanes (e.g. lanes=("P", "N") would yield
# NAME_P_P / NAME_P_N).
_FORBIDDEN_LANE_TOKENS = frozenset(
    {"P", "N", "DP", "DN", "DM", "POS", "NEG", "PLUS", "MINUS"}
)


def is_differential_pair_net_name(name: str) -> bool:
    """Return True iff ``name`` strictly ends in uppercase ``_P`` or ``_N``.

    The prefix before ``_P`` / ``_N`` must be a non-empty valid identifier that
    does not end with ``_`` and does not itself end with a polarity suffix.
    """
    if not isinstance(name, str) or len(name) < 3:
        return False
    if not (name.endswith("_P") or name.endswith("_N")):
        return False
    base = name[:-2]
    if not _BASE_NAME_RE.match(base) or base.endswith("_"):
        return False
    upper_base = base.upper()
    if any(upper_base.endswith(sfx) for sfx in _FORBIDDEN_BASE_SUFFIXES):
        return False
    return True


def validate_differential_pair_name(name: str) -> str:
    """Validate a differential-pair base name and return it unchanged.

    Rejects empty strings, invalid characters (including ``+`` and ``-``),
    trailing underscores, and names that already end in a polarity suffix
    (``_P``, ``_N``, ``_p``, ``_n``, ``_DP``, ``_DN``, ``_DM``, ``_POS``,
    ``_NEG``, ``_PLUS``, ``_MINUS``).
    """
    if not isinstance(name, str) or not name:
        raise ValueError(
            f"Invalid differential pair base name {name!r}: must be a non-empty string"
        )
    if name.endswith(("+", "-")):
        raise ValueError(
            f"Invalid differential pair base name {name!r}: '+'/'-' notation is not "
            f"allowed; pass the base name without polarity so legs end strictly in '_P' and '_N'"
        )
    if not _BASE_NAME_RE.match(name):
        raise ValueError(
            f"Invalid differential pair base name {name!r}: must match [A-Za-z_][A-Za-z0-9_]*"
        )
    if name.endswith("_"):
        raise ValueError(
            f"Invalid differential pair base name {name!r}: must not end with '_'"
        )
    upper = name.upper()
    for sfx in _FORBIDDEN_BASE_SUFFIXES:
        if upper.endswith(sfx):
            orig_sfx = name[len(name) - len(sfx) :]
            suggested = name[: len(name) - len(sfx)]
            hint = f" (e.g. {suggested!r})" if suggested else ""
            raise ValueError(
                f"Invalid differential pair base name {name!r}: must not include polarity "
                f"suffix {orig_sfx!r}; pass the base name{hint} so legs are named "
                f"'<name>_P' and '<name>_N'"
            )
    return name


def validate_differential_pair_nets(p_name: str, n_name: str) -> Tuple[str, str]:
    """Verify two net names form a strictly uppercase ``<base>_P`` / ``<base>_N`` pair.

    Returns ``(p_name, n_name)`` on success, or raises ``ValueError``.
    """
    if not isinstance(p_name, str) or not isinstance(n_name, str):
        raise ValueError(
            f"Differential pair net names must be strings, got {p_name!r} and {n_name!r}"
        )
    if not p_name.endswith("_P") or not n_name.endswith("_N"):
        raise ValueError(
            f"Differential pair nets ({p_name!r}, {n_name!r}) must strictly end in "
            f"uppercase '_P' and '_N'"
        )
    p_base = p_name[:-2]
    n_base = n_name[:-2]
    if p_base != n_base:
        raise ValueError(
            f"Differential pair nets ({p_name!r}, {n_name!r}) have mismatched prefixes "
            f"({p_base!r} != {n_base!r})"
        )
    validate_differential_pair_name(p_base)
    return p_name, n_name


def _check_net_names_free(label_desc: str, member_names: Sequence[str]) -> None:
    """Raise ValueError if any target net name already exists in the active circuit."""
    circuit = get_current_circuit()
    existing = getattr(circuit, "_nets", None) or {}
    for member in member_names:
        net = existing.get(member)
        if net is None:
            continue
        other_bus = getattr(net, "bus", None)
        if other_bus is not None:
            raise ValueError(
                f"Cannot create {label_desc}: net {member!r} is already member "
                f"{other_bus.index} of bus {other_bus.label} in this circuit; "
                f"use a different name or reuse the existing bus"
            )
        other_dp = getattr(net, "differential_pair", None)
        if other_dp is not None:
            raise ValueError(
                f"Cannot create {label_desc}: net {member!r} already belongs to "
                f"differential pair {other_dp!r} in this circuit; use a different "
                f"name or reuse the existing pair"
            )
        raise ValueError(
            f"Cannot create {label_desc}: a plain net {member!r} already exists "
            f"in this circuit; reuse the differential pair member instead of "
            f"creating Net({member!r})"
        )


class DifferentialPair:
    """A differential signal pair whose legs are strictly named ``<name>_P`` and ``<name>_N``.

    Both nets are created eagerly, registered with the active circuit, and
    forced to ``is_power=False`` so they are never misclassified as global power
    symbols.

    Example:
        >>> usb = DifferentialPair("USB", impedance=90)
        >>> usb.p.name, usb.n.name
        ('USB_P', 'USB_N')
        >>> p, n = usb
        >>> p is usb.p and n is usb.n
        True

    Args:
        name: Base name (e.g. ``"USB"``, ``"ETH0_MDI0"``, ``"PCIE_TX0"``).
            Must not include a polarity suffix.
        impedance: Optional target differential impedance in ohms (e.g. ``90``, ``100``).
        trace_current: Optional maximum current in milliamps (mA).
        grouped: If True, attach a KiCad group :class:`BusRef` ``{<name>_P <name>_N}``
            so the pair collapses to a single hierarchical sheet pin across sheets.
            Defaults to False (two explicit ``<name>_P`` / ``<name>_N`` sheet pins).
        **properties: Custom net properties applied to both legs.
    """

    def __init__(
        self,
        name: str,
        impedance: Optional[float] = None,
        trace_current: Optional[float] = None,
        *,
        grouped: bool = False,
        **properties: Any,
    ) -> None:
        validate_differential_pair_name(name)
        p_name = f"{name}_P"
        n_name = f"{name}_N"
        _check_net_names_free(f"differential pair {name!r}", (p_name, n_name))

        self.name: str = name
        self.grouped: bool = bool(grouped)
        self.p: Net = Net(
            name=p_name,
            is_power=False,
            trace_current=trace_current,
            impedance=impedance,
            **dict(properties),
        )
        self.n: Net = Net(
            name=n_name,
            is_power=False,
            trace_current=trace_current,
            impedance=impedance,
            **dict(properties),
        )
        self.p.differential_pair = name
        self.n.differential_pair = name

        if self.grouped:
            members = (p_name, n_name)
            self.p.bus = BusRef(name, 2, 0, members=members)
            self.n.bus = BusRef(name, 2, 1, members=members)

        logger.debug(f"Created differential pair {self.name} ({p_name}, {n_name})")

    @classmethod
    def _from_existing_nets(
        cls, name: str, p_net: Net, n_net: Net, *, grouped: bool = True
    ) -> "DifferentialPair":
        """Wrap two already-created ``_P`` / ``_N`` nets (used by :class:`DifferentialBus`)."""
        obj = object.__new__(cls)
        obj.name = name
        obj.grouped = grouped
        obj.p = p_net
        obj.n = n_net
        return obj

    @property
    def nets(self) -> Tuple[Net, Net]:
        """Return ``(self.p, self.n)``."""
        return (self.p, self.n)

    @property
    def label(self) -> Optional[str]:
        """KiCad group bus label if ``grouped=True``, otherwise ``None``."""
        if self.p.bus is not None:
            return self.p.bus.label
        return None

    def __getitem__(self, key: Union[int, str]) -> Net:
        if isinstance(key, bool):
            raise KeyError(f"Invalid differential pair key {key!r}: use 0/1 or 'P'/'N'")
        if isinstance(key, int):
            if key == 0:
                return self.p
            if key == 1:
                return self.n
            raise IndexError(
                f"DifferentialPair {self.name!r} index {key!r} out of range 0..1"
            )
        if key == "P":
            return self.p
        if key == "N":
            return self.n
        raise KeyError(
            f"Invalid differential pair key {key!r}: must be uppercase 'P' or 'N' (or 0/1)"
        )

    def __iter__(self) -> Iterator[Net]:
        yield self.p
        yield self.n

    def __len__(self) -> int:
        return 2

    def __repr__(self) -> str:
        return f"<DifferentialPair {self.name} ({self.p.name}, {self.n.name})>"


def _validate_lane_names(lanes: Sequence[str]) -> Tuple[str, ...]:
    if isinstance(lanes, (str, bytes)) or not isinstance(lanes, Sequence):
        raise ValueError(
            f"Invalid lanes {lanes!r}: must be a non-empty sequence of lane name strings"
        )
    if len(lanes) == 0:
        raise ValueError("Invalid lanes: must contain at least one lane name")
    seen = set()
    validated: List[str] = []
    for lane in lanes:
        if not isinstance(lane, str) or not _LANE_NAME_RE.match(lane):
            raise ValueError(
                f"Invalid lane name {lane!r}: must match [A-Za-z0-9][A-Za-z0-9_]*"
            )
        if lane.endswith("_"):
            raise ValueError(f"Invalid lane name {lane!r}: must not end with '_'")
        upper = lane.upper()
        if upper in _FORBIDDEN_LANE_TOKENS or any(
            upper.endswith(sfx) for sfx in _FORBIDDEN_BASE_SUFFIXES
        ):
            raise ValueError(
                f"Invalid lane name {lane!r}: lane names must not encode polarity; "
                f"'_P' and '_N' are appended automatically"
            )
        if lane in seen:
            raise ValueError(f"Duplicate lane name {lane!r} in differential bus")
        seen.add(lane)
        validated.append(lane)
    return tuple(validated)


class DifferentialBus:
    """A bus of :class:`DifferentialPair`s whose nets strictly end in ``_P`` and ``_N``.

    Supports two forms:
    - **Indexed lanes**: ``DifferentialBus("ETH0_MDI", 4, impedance=100)`` creates
      pairs ``ETH0_MDI0`` .. ``ETH0_MDI3`` with nets ``ETH0_MDI0_P``, ``ETH0_MDI0_N``, ...,
      ``ETH0_MDI3_P``, ``ETH0_MDI3_N``.
    - **Named lanes**: ``DifferentialBus("SGMII", lanes=("TX", "RX"), impedance=100)``
      creates pairs ``SGMII_TX`` and ``SGMII_RX`` with nets ``SGMII_TX_P``,
      ``SGMII_TX_N``, ``SGMII_RX_P``, ``SGMII_RX_N``.

    All member nets share a KiCad group :class:`BusRef` (``{NET0_P NET0_N ...}``)
    so hierarchical sheet boundaries collapse to a single bus sheet pin while
    preserving exact ``_P`` / ``_N`` net names in KiCad's netlist and PCB router.
    """

    def __init__(
        self,
        name: str,
        width: Optional[int] = None,
        *,
        lanes: Optional[Sequence[str]] = None,
        impedance: Optional[float] = None,
        trace_current: Optional[float] = None,
        **properties: Any,
    ) -> None:
        if (width is None) == (lanes is None):
            raise ValueError(
                "DifferentialBus requires exactly one of 'width' (int >= 1) or 'lanes' (sequence of lane names)"
            )

        validate_differential_pair_name(name)

        lane_names: Optional[Tuple[str, ...]] = None
        if width is not None:
            if name[-1].isdigit():
                raise ValueError(
                    f"Invalid indexed differential bus name {name!r}: must not end in a digit "
                    f"(use lanes=(...) if you want a separator after a digit)"
                )
            if isinstance(width, bool) or not isinstance(width, int) or width < 1:
                raise ValueError(
                    f"Invalid differential bus width {width!r}: must be an int >= 1"
                )
            pair_bases = [f"{name}{i}" for i in range(width)]
        else:
            assert lanes is not None
            lane_names = _validate_lane_names(lanes)
            pair_bases = [f"{name}_{lane}" for lane in lane_names]

        # Validate every generated base name and build exact member list
        for base in pair_bases:
            validate_differential_pair_name(base)

        member_names = tuple(
            leg for base in pair_bases for leg in (f"{base}_P", f"{base}_N")
        )
        _check_net_names_free(f"differential bus {name!r}", member_names)

        self.name: str = name
        self.width: int = len(pair_bases)
        self.lanes: Optional[Tuple[str, ...]] = lane_names

        bus_width = len(member_names)
        pairs: List[DifferentialPair] = []
        nets: List[Net] = []
        by_lane: Dict[str, DifferentialPair] = {}

        for pair_idx, base in enumerate(pair_bases):
            p_idx = 2 * pair_idx
            n_idx = p_idx + 1
            p_net = Net(
                name=f"{base}_P",
                is_power=False,
                trace_current=trace_current,
                impedance=impedance,
                **dict(properties),
            )
            n_net = Net(
                name=f"{base}_N",
                is_power=False,
                trace_current=trace_current,
                impedance=impedance,
                **dict(properties),
            )
            p_net.differential_pair = base
            n_net.differential_pair = base
            p_net.bus = BusRef(name, bus_width, p_idx, members=member_names)
            n_net.bus = BusRef(name, bus_width, n_idx, members=member_names)

            pair = DifferentialPair._from_existing_nets(
                base, p_net, n_net, grouped=True
            )
            pairs.append(pair)
            nets.extend((p_net, n_net))
            if lane_names is not None:
                by_lane[lane_names[pair_idx]] = pair

        self._pairs: Tuple[DifferentialPair, ...] = tuple(pairs)
        self._nets: Tuple[Net, ...] = tuple(nets)
        self._by_lane: Dict[str, DifferentialPair] = by_lane
        self._members: Tuple[str, ...] = member_names

        logger.debug(f"Created differential bus {self.name}: {self.label}")

    @property
    def label(self) -> str:
        """KiCad group bus label text, e.g. ``{ETH0_MDI0_P ETH0_MDI0_N ...}``."""
        return "{" + " ".join(self._members) + "}"

    @property
    def pairs(self) -> Tuple[DifferentialPair, ...]:
        """All differential pairs in this bus."""
        return self._pairs

    @property
    def nets(self) -> Tuple[Net, ...]:
        """All member nets in ``(p0, n0, p1, n1, ...)`` order."""
        return self._nets

    def __getitem__(self, key: Union[int, str]) -> DifferentialPair:
        if isinstance(key, bool):
            raise IndexError(
                f"DifferentialBus {self.name!r} index {key!r} must be an int or lane name"
            )
        if isinstance(key, int):
            if not 0 <= key < self.width:
                raise IndexError(
                    f"DifferentialBus {self.name!r} index {key!r} out of range 0..{self.width - 1}"
                )
            return self._pairs[key]
        if isinstance(key, str):
            if key in self._by_lane:
                return self._by_lane[key]
            raise KeyError(
                f"DifferentialBus {self.name!r} has no lane {key!r}"
                + (
                    f" (available lanes: {list(self._by_lane)})"
                    if self._by_lane
                    else " (indexed bus; use integer index 0..width-1)"
                )
            )
        raise TypeError(
            f"DifferentialBus {self.name!r} indices must be int or str, not {type(key).__name__}"
        )

    def __iter__(self) -> Iterator[DifferentialPair]:
        return iter(self._pairs)

    def __len__(self) -> int:
        return self.width

    def __repr__(self) -> str:
        return f"<DifferentialBus {self.name} ({self.width} pairs): {self.label}>"
