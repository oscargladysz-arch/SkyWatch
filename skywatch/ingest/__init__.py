"""Fare ingestion from Kiwi.com's public MCP server (ARCHITECTURE.md §5).

Modules: ``http`` (the HTTP client of one run), ``wire`` (messages), ``plan`` (what a run asks for), ``provider``
(what the source did), ``kiwi`` (the search loop) and ``pipeline`` (``run_ingestion``). Callers import from the
submodule that defines a name.
"""
