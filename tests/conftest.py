"""
Shared pytest configuration and fixtures for circuit-synth tests.

Test Organization:
- tests/unit/ - Fast unit tests (pure Python, no I/O)
- tests/integration/ - Integration tests (file I/O, no external tools)
- tests/e2e/ - End-to-end tests (external tools like kicad-cli allowed)
- tests/fixtures/ - Centralized test data and fixtures

This conftest.py provides shared fixtures used across all test categories.
"""
import os
import shutil
from pathlib import Path

import pytest


# The default suite covers schematic design: circuit/component/net model, KiCad
# schematic generation, netlists, KiCad import/sync. PCB layout, manufacturing
# export, AI/agent and metrics tests are skipped unless --all-tests is given.
NON_CORE_DIRS = (
    "bidirectional",
    "cache",
    "manufacturing",
    "pcb",
    "pcb_generation",
    "performance",
    "test_bidirectional_automated",
)
NON_CORE_FILES = (
    "e2e/test_gerber_export.py",
    "e2e/test_pdf_export.py",
    "integration/test_blank_pcb_generation.py",
    "integration/test_fast_jlc_integration.py",
    "integration/test_fmea_integration.py",
    "integration/test_openrouter.py",
    "integration/test_pcb_synchronization.py",
    "unit/test_fast_jlc_search.py",
    "unit/test_pcb_synchronizer.py",
    "unit/test_system_metrics.py",
    "unit/test_test_plan_agent.py",
)


def pytest_addoption(parser):
    """Add --all-tests to include the non-core (PCB, manufacturing, AI) tests."""
    parser.addoption(
        "--all-tests",
        action="store_true",
        default=False,
        help="Also collect non-core tests (PCB, manufacturing, AI, metrics).",
    )


def pytest_ignore_collect(collection_path, config):
    """
    Ignore Test* classes from src/ (domain classes, not pytest tests) and, unless
    --all-tests is given, the non-core test directories and files.
    """
    path_str = str(collection_path)
    # Ignore any file in src/ directory
    if "/src/" in path_str or "\\src\\" in path_str:
        return True
    if config.getoption("--all-tests"):
        return False
    tests_root = Path(__file__).parent.resolve()
    try:
        rel = Path(collection_path).resolve().relative_to(tests_root)
    except ValueError:
        return False
    if rel.parts and rel.parts[0] in NON_CORE_DIRS:
        return True
    return rel.as_posix() in NON_CORE_FILES

from circuit_synth.core.circuit import Circuit
from circuit_synth.core.decorators import get_current_circuit, set_current_circuit
from circuit_synth.kicad.kicad_symbol_cache import SymbolLibCache


@pytest.fixture(scope="session", autouse=True)
def configure_kicad_paths():
    """
    Configure KiCad paths and clear symbol cache for tests.

    Now that KiCad is installed in CI, we can use real KiCad symbols everywhere.
    """
    # Clear any existing cache
    cache_dir = SymbolLibCache._get_cache_dir()
    if cache_dir.exists():
        shutil.rmtree(cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)

    # Clear in-memory cache
    SymbolLibCache._library_data.clear()
    SymbolLibCache._symbol_index.clear()
    SymbolLibCache._library_index.clear()
    SymbolLibCache._index_built = False

    yield

    # Clean up after tests
    cache_dir = SymbolLibCache._get_cache_dir()
    if cache_dir.exists():
        shutil.rmtree(cache_dir)


@pytest.fixture(autouse=True, scope="function")
def mock_active_circuit():
    """
    Automatically create a throwaway circuit before each test,
    so that Component(...) does not fail with 'No active circuit found'.
    """
    old_circuit = get_current_circuit()
    set_current_circuit(Circuit(name="TestCircuit"))
    try:
        yield
    finally:
        set_current_circuit(old_circuit)
