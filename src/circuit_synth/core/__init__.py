"""
Core circuit primitives and utilities
"""

from .bus import Bus, BusRef
from .circuit import Circuit
from .component import Component
from .component_replacement import (
    ReplacementResult,
    find_replaceable_components,
    replace_components,
    replace_multiple,
)
from .decorators import circuit
from .dependency_injection import (
    DependencyContainer,
    IDependencyContainer,
    ServiceLocator,
)
from .differential_pair import (
    DifferentialBus,
    DifferentialPair,
    is_differential_pair_net_name,
    validate_differential_pair_name,
    validate_differential_pair_nets,
)
from .exception import CircuitSynthError, ComponentError, ValidationError
from .net import Net
from .pin import Pin

__all__ = [
    "Circuit",
    "Component",
    "Net",
    "Bus",
    "BusRef",
    "DifferentialPair",
    "DifferentialBus",
    "is_differential_pair_net_name",
    "validate_differential_pair_name",
    "validate_differential_pair_nets",
    "Pin",
    "circuit",
    "ComponentError",
    "ValidationError",
    "CircuitSynthError",
    "DependencyContainer",
    "ServiceLocator",
    "IDependencyContainer",
    # Component replacement
    "replace_components",
    "replace_multiple",
    "find_replaceable_components",
    "ReplacementResult",
]
