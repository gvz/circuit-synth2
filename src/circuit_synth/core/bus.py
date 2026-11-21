"""Vector signal buses (e.g. ``DATA[0..7]``) built from ordinary nets."""

import re
from dataclasses import dataclass
from typing import Any, Dict, Iterator, List

from loguru import logger

from .net import Net

_BUS_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


@dataclass(frozen=True)
class BusRef:
    """Identifies a net as member ``index`` of a bus of ``width`` nets."""

    name: str
    width: int
    index: int

    @property
    def label(self) -> str:
        """KiCad bus label text, e.g. ``DATA[0..7]``."""
        return f"{self.name}[0..{self.width - 1}]"

    def to_dict(self) -> Dict[str, Any]:
        """Serialize to a plain dict for JSON encoding."""
        return {"name": self.name, "width": self.width, "index": self.index}

    @staticmethod
    def from_dict(d: Dict[str, Any]) -> "BusRef":
        """Deserialize from the dict produced by :meth:`to_dict`."""
        return BusRef(name=d["name"], width=d["width"], index=d["index"])


class Bus:
    """A vector of ``width`` nets named ``f"{name}{i}"`` for i in 0..width-1.

    Members are created eagerly and registered with the active circuit.

    Example:
        >>> data = Bus("DATA", 8)
        >>> data[0].name
        'DATA0'
        >>> data.label
        'DATA[0..7]'

    Raises:
        ValueError: If ``name`` is not an identifier not ending in a digit, or
            ``width`` is not an int >= 1 (bool and float are rejected).
    """

    def __init__(self, name: str, width: int) -> None:
        if not isinstance(name, str) or not _BUS_NAME_RE.match(name):
            raise ValueError(
                f"Invalid bus name {name!r}: must match [A-Za-z_][A-Za-z0-9_]*"
            )
        if name[-1].isdigit():
            raise ValueError(f"Invalid bus name {name!r}: must not end in a digit")
        if isinstance(width, bool) or not isinstance(width, int) or width < 1:
            raise ValueError(f"Invalid bus width {width!r}: must be an int >= 1")

        self.name = name
        self.width = width
        self._nets: List[Net] = []
        for i in range(width):
            net = Net(f"{name}{i}")
            net.bus = BusRef(name, width, i)
            self._nets.append(net)
        logger.debug(f"Created bus {self.label}")

    @property
    def label(self) -> str:
        """KiCad bus label text, e.g. ``DATA[0..7]``."""
        return f"{self.name}[0..{self.width - 1}]"

    def __getitem__(self, i: int) -> Net:
        if not isinstance(i, int) or isinstance(i, bool) or not 0 <= i < self.width:
            raise IndexError(
                f"Bus {self.name} index {i!r} out of range 0..{self.width - 1}"
            )
        return self._nets[i]

    def __iter__(self) -> Iterator[Net]:
        return iter(self._nets)

    def __len__(self) -> int:
        return self.width

    def __repr__(self) -> str:
        return f"<Bus {self.label}>"
