"""Offline data for SkyWatch: ``--seed-demo`` (synthetic history) and ``--mock-api`` (fake providers).

Nothing in this package touches the network or the live ``data/`` directory.
Attributes are imported lazily so ``skywatch.demo.mock_api`` stays importable on its own.
"""

from __future__ import annotations

from typing import Any

__all__ = [
    "DEFAULT_DEMO_SEED",
    "MOCK_SERPAPI_KEY",
    "MOCK_TP_TOKEN",
    "MockWorld",
    "VirtualClock",
    "mock_transport",
    "seed_demo",
]

_LAZY = {
    "seed_demo": ("seed", "seed_demo"),
    "DEFAULT_DEMO_SEED": ("seed", "DEFAULT_DEMO_SEED"),
    "mock_transport": ("mock_api", "mock_transport"),
    "MockWorld": ("mock_api", "MockWorld"),
    "VirtualClock": ("mock_api", "VirtualClock"),
    "MOCK_TP_TOKEN": ("mock_api", "MOCK_TP_TOKEN"),
    "MOCK_SERPAPI_KEY": ("mock_api", "MOCK_SERPAPI_KEY"),
}


def __getattr__(name: str) -> Any:
    if name not in _LAZY:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    from importlib import import_module

    module, attr = _LAZY[name]
    return getattr(import_module(f"{__name__}.{module}"), attr)
