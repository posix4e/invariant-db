"""Bug-fix commit miner: guards that a fix commit introduced into an existing file.

For each candidate fix commit the miner extracts predicates from the file *after* the commit
and keeps only those that (a) sit on lines the commit added and (b) did not exist in the file
*before* the commit. Commits at the boundary of a shallow clone are skipped, because git
reports their whole tree as added.
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

from invariant_miner.extractors import (
    EXT_LANGUAGE,
    extract_predicates_from_text,
    is_excluded_path,
    is_unit_test_path,
)
from invariant_miner.extractors.filters import GENERATED_SUFFIXES, SKIP_DIRS
from invariant_miner.models import MinedPredicate

_FIX_SUBJECT = re.compile(
    r"\b(?:fix(?:es|ed)?|bug|overflow|underflow|reentranc\w*|vulnerab\w*|exploit|cve-\d+"
    r"|off[- ]by[- ]one|missing (?:check|validation|guard|bounds)|sanity check|bounds? check"
    r"|prevent|guard against|validate)\b",
    re.IGNORECASE,
)
_NOT_A_FIX = re.compile(
    r"\bfix(?:es|ed)?\s+(?:a\s+|the\s+|some\s+)?(?:typos?|lints?|clippy|fmt|format\w*|ci|docs?"
    r"|comments?|tests?|flak\w*|warnings?|build|deps?|dependenc\w*|readme|changelog|nits?|style"
    r"|spelling|links?)\b",
    re.IGNORECASE,
)
_HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")
MAX_DIFF_BYTES = 400_000
MAX_FILES_PER_COMMIT = 30


def is_fix_subject(subject: str) -> bool:
    """True when a commit subject reads like a behavioural bug fix."""
    return bool(_FIX_SUBJECT.search(subject)) and not _NOT_A_FIX.search(subject)


def added_line_ranges(diff_text: str) -> dict[str, list[tuple[int, int]]]:
    """Map each modified file in a unified diff to the (first, last) line ranges it added.

    Newly created and deleted files are ignored: only edits to pre-existing files count as a
    fix introducing a guard.
    """
    ranges: dict[str, list[tuple[int, int]]] = {}
    current: str | None = None
    old_path: str | None = None
    for line in diff_text.splitlines():
        if line.startswith("--- "):
            old_path = line[4:].strip()
            continue
        if line.startswith("+++ "):
            new_path = line[4:].strip()
            if old_path == "/dev/null" or new_path == "/dev/null" or not new_path.startswith("b/"):
                current = None
            else:
                current = new_path[2:]
            continue
        if current is None:
            continue
        m = _HUNK_RE.match(line)
        if m:
            start = int(m.group(1))
            count = int(m.group(2)) if m.group(2) is not None else 1
            if count > 0:
                ranges.setdefault(current, []).append((start, start + count - 1))
    return ranges


def new_guards_between(
    old_text: str,
    new_text: str,
    added: list[tuple[int, int]],
    *,
    repo_id: str,
    rel_path: str,
    commit_sha: str | None,
    is_permissive: bool = True,
) -> list[MinedPredicate]:
    """Predicates present after a change, on added lines, and absent before it."""
    before = {
        p.normalized_expr
        for p in extract_predicates_from_text(
            old_text, repo_id=repo_id, rel_path=rel_path, is_permissive=True
        )
    }
    out: list[MinedPredicate] = []
    for pred in extract_predicates_from_text(
        new_text, repo_id=repo_id, rel_path=rel_path, commit_sha=commit_sha, is_permissive=True
    ):
        if pred.normalized_expr in before:
            continue
        first, last = pred.line_start or 0, pred.line_end or pred.line_start or 0
        if not any(a <= last and first <= b for a, b in added):
            continue
        out.append(pred)
    if is_permissive:
        return [p.model_copy(update={"source_kind": "bugfix_diff"}) for p in out]
    # Re-extract in stripped form so no verbatim text is ever attached to the record.
    keep = {p.predicate_id for p in out}
    stripped = extract_predicates_from_text(
        new_text, repo_id=repo_id, rel_path=rel_path, commit_sha=commit_sha, is_permissive=False
    )
    return [
        p.model_copy(update={"source_kind": "bugfix_diff"})
        for p in stripped
        if p.predicate_id in keep
    ]


def run_git(repo_dir: str | Path, *args: str, timeout: int = 30) -> str | None:
    """Run a git subcommand inside `repo_dir`, returning stdout on success or None."""
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_LFS_SKIP_SMUDGE": "1"}
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo_dir), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            check=False,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return None
    return proc.stdout if proc.returncode == 0 else None


def _shallow_boundary(repo_dir: str | Path) -> set[str]:
    git_dir = run_git(repo_dir, "rev-parse", "--git-dir")
    if not git_dir:
        return set()
    path = Path(git_dir.strip())
    if not path.is_absolute():
        path = Path(repo_dir) / path
    shallow = path / "shallow"
    if not shallow.is_file():
        return set()
    return {line.strip() for line in shallow.read_text().splitlines() if line.strip()}


def mine_git_repo_bugfix_diffs(
    repo_dir: str | Path,
    *,
    repo_id: str,
    is_permissive: bool = True,
    max_commits: int = 40,
    exclude: tuple[str, ...] = (),
) -> list[MinedPredicate]:
    """Scan fix commits reachable in a (possibly shallow) clone for newly introduced guards."""
    log = run_git(repo_dir, "log", "-n", "400", "--no-merges", "--format=%H%x09%s")
    if not log:
        return []
    boundary = _shallow_boundary(repo_dir)
    shas: list[str] = []
    for line in log.splitlines():
        sha, _, subject = line.partition("\t")
        if sha in boundary or not is_fix_subject(subject):
            continue
        shas.append(sha)
        if len(shas) >= max_commits:
            break

    collected: dict[str, MinedPredicate] = {}
    for sha in shas:
        diff = run_git(repo_dir, "show", "--unified=0", "--no-renames", "--format=", sha)
        if diff is None or len(diff) > MAX_DIFF_BYTES:
            continue
        ranges = added_line_ranges(diff)
        if not ranges or len(ranges) > MAX_FILES_PER_COMMIT:
            continue
        for rel_path, added in ranges.items():
            path_obj = Path(rel_path)
            if path_obj.suffix.lower() not in EXT_LANGUAGE:
                continue
            if path_obj.name.lower().endswith(GENERATED_SUFFIXES):
                continue
            if any(part in SKIP_DIRS for part in rel_path.replace("\\", "/").split("/")[:-1]):
                continue
            if is_unit_test_path(rel_path) or is_excluded_path(rel_path, exclude):
                continue
            new_text = run_git(repo_dir, "show", f"{sha}:{rel_path}")
            old_text = run_git(repo_dir, "show", f"{sha}^:{rel_path}")
            if new_text is None or old_text is None:
                continue
            for pred in new_guards_between(
                old_text,
                new_text,
                added,
                repo_id=repo_id,
                rel_path=rel_path,
                commit_sha=sha,
                is_permissive=is_permissive,
            ):
                collected.setdefault(pred.predicate_id, pred)
    return list(collected.values())
