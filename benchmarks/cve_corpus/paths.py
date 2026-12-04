"""Which files of a fix commit count as source, for every stage of the CVE corpus.

One definition, so the archive's `n_source_files` and the evaluation's queries agree. The
vendored/generated rules and the test-path rule are the miner's own, not a second copy.
"""

from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "miner" / "src"))

from invariant_miner.extractors import is_unit_test_path
from invariant_miner.harvest import _GENERATED_SUFFIXES, SKIP_DIRS

SOURCE_EXT = frozenset(
    {
        ".py", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".go", ".rs", ".java", ".kt",
        ".rb", ".php", ".c", ".h", ".cc", ".cpp", ".hpp", ".cs", ".sol", ".swift", ".scala",
        ".ex", ".exs", ".erl", ".ml", ".hs", ".lua", ".pl", ".sh",
    }
)  # fmt: skip


def language_ext(path: str) -> str | None:
    """The file's extension when it is a source language we archive, else None."""
    ext = Path(path).suffix.lower()
    return ext if ext in SOURCE_EXT else None


def is_vendored(path: str) -> bool:
    """Vendored, built or generated code: not something the project's authors wrote."""
    low = path.replace("\\", "/").lower()
    if low.endswith(_GENERATED_SUFFIXES):
        return True
    return any(part in SKIP_DIRS for part in low.split("/")[:-1])


def is_source(path: str) -> bool:
    """A source file the project's authors wrote (may be a test)."""
    return language_ext(path) is not None and not is_vendored(path)


def is_query_source(path: str) -> bool:
    """Source a defender would be reading when the bug was live: no tests, no vendored code."""
    return is_source(path) and not is_unit_test_path(path)
