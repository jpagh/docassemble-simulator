"""Standard-library compatibility shims for the supported Python range.

The simulator requires CPython 3.12, so ``tomllib`` and ``StrEnum`` are always
available; the module remains as the single import point for them so callers do
not depend on the version-specific spelling.
"""

from __future__ import annotations

import tomllib
from enum import StrEnum

__all__ = ["StrEnum", "tomllib"]
