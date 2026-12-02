from __future__ import annotations

"""
TraceLens Pro write-engine facade.

In Free builds, this module (and repair.py) are physically omitted prior to
packaging so no write/repair/splice/delete code ships in the Free binary.
"""

from .hermes_db import (
    delete_hermes_lines,
    inject_hermes_turns,
    splice_into_hermes,
    undo_hermes_db,
)
from .opencode_db import (
    delete_opencode_lines,
    inject_opencode_turns,
    splice_into_opencode,
    undo_opencode_db,
)
from .repair import (
    delete_lines,
    inject_continuity,
    repair_jsonl,
    splice_from_source,
)

__all__ = [
    "delete_hermes_lines",
    "delete_lines",
    "delete_opencode_lines",
    "inject_continuity",
    "inject_hermes_turns",
    "inject_opencode_turns",
    "repair_jsonl",
    "splice_from_source",
    "splice_into_hermes",
    "splice_into_opencode",
    "undo_hermes_db",
    "undo_opencode_db",
]
