"""Compare KiCad ERC error counts between label mode and wire mode.

Wiring must never introduce new KiCad ERC errors: for every fixture, the
error count in wire mode (draw_wires=True) must be <= the error count in
label mode (the existing default).
"""

import shutil

import pytest

from .kicad_oracle import erc_error_count, generate
from .wiring_fixtures import FIXTURES

pytestmark = pytest.mark.skipif(
    shutil.which("kicad-cli") is None, reason="kicad-cli not installed"
)


@pytest.mark.parametrize("name", sorted(FIXTURES))
def test_wiring_adds_no_erc_errors(name, tmp_path):
    a = generate(FIXTURES[name], tmp_path / "labels")
    b = generate(FIXTURES[name], tmp_path / "wires", draw_wires=True)
    assert erc_error_count(b.root_sch) <= erc_error_count(a.root_sch)
