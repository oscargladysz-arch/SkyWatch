"""Offline data for SkyWatch: ``seed`` replays the demo history of ``--seed-demo``, and ``mock_api`` is the in-process
fake of the source that ``--seed-demo`` and ``--mock-api`` ask. Its prices come from ``pricing``, its flights from
``flights``, and every random draw from ``draw``.

Nothing in this package touches the network or the live ``data/`` directory. Callers import from the
submodule that defines a name.
"""
