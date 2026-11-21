"""Regenerate label-mode golden snapshots.

Usage: python tests/generation/make_golden.py [fixture ...]
Defaults to all fixtures. Run from the repository root with KICAD_SYMBOL_DIR set.
"""

import sys
import tempfile
from pathlib import Path
from typing import List

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from tests.generation.kicad_oracle import generate, strip_uuids  # noqa: E402
from tests.generation.wiring_fixtures import FIXTURES  # noqa: E402

GOLDEN = Path(__file__).parent / "golden"


def main(names: List[str]) -> None:
    """Write stripped golden files for the named fixtures (default: all)."""
    for name in names or sorted(FIXTURES):
        with tempfile.TemporaryDirectory() as tmp:
            proj = generate(FIXTURES[name], Path(tmp))
            out = GOLDEN / name
            out.mkdir(parents=True, exist_ok=True)
            for sheet in proj.sheets:
                (out / f"{sheet.name}.stripped").write_text(
                    strip_uuids(sheet.read_text())
                )
        print(f"wrote golden for {name}")


if __name__ == "__main__":
    main(sys.argv[1:])
