"""Optional FastAPI application.

Importing this package does not import FastAPI. Use ``loopbuster.api.server``
or ``from loopbuster.api import app`` when the dashboard extra is installed.
"""

from __future__ import annotations

from typing import Any

__all__ = ["app"]


def __getattr__(name: str) -> Any:
    if name == "app":
        from loopbuster.api.server import app

        return app
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
