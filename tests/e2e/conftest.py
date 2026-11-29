"""Shared fixtures for end-to-end tests."""

from pathlib import Path
from typing import Callable, Iterator

import kicad_sch_api.library.cache as ksa_cache
import pytest

import circuit_synth.core.symbol_cache as core_symbol_cache
import circuit_synth.kicad.core.symbol_cache as kicad_core_symbol_cache
from circuit_synth.kicad.kicad_symbol_cache import SymbolLibCache


def _reset_symbol_caches() -> None:
    """Forget every loaded symbol library so the next lookup re-reads the env."""
    SymbolLibCache._library_data.clear()
    SymbolLibCache._symbol_index.clear()
    SymbolLibCache._library_index.clear()
    SymbolLibCache._library_categories.clear()
    SymbolLibCache._index_built = False
    core_symbol_cache._symbol_cache = None
    kicad_core_symbol_cache._symbol_cache = None
    ksa_cache._global_cache = None


@pytest.fixture
def private_symbol_library(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Callable[[str, str], Path]]:
    """Serve symbols from a test-local library only, without leaking it.

    The symbol caches are process-wide, so a test that points
    KICAD_SYMBOL_DIR at its own library must reset them on the way in (or it
    sees the real libraries) and on the way out (or later tests see only its
    library). The on-disk cache goes to tmp_path for the same reason.

    Yields a function ``add(name, text)`` that writes ``<name>.kicad_sym``
    into the private library and returns its path.
    """
    libdir = tmp_path / "syms"
    libdir.mkdir()
    monkeypatch.setenv("KICAD_SYMBOL_DIR", str(libdir))
    monkeypatch.setenv("CIRCUIT_SYNTH_CACHE_DIR", str(tmp_path / "symbol_cache"))
    _reset_symbol_caches()

    def add(name: str, text: str) -> Path:
        path = libdir / f"{name}.kicad_sym"
        path.write_text(text)
        return path

    try:
        yield add
    finally:
        _reset_symbol_caches()
