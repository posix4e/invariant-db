"""Bug-fix diff miner extracting newly introduced guards and constraints."""

from __future__ import annotations

import subprocess
from pathlib import Path

from invariant_miner.extractors import (
    EXT_LANGUAGE,
    extract_predicates_from_text,
    is_boilerplate_predicate,
    is_unit_test_path,
)
from invariant_miner.models import MinedPredicate


def extract_guards_from_diff(
    diff_text: str,
    *,
    repo_id: str,
    commit_sha: str | None = None,
    is_permissive: bool = True,
) -> list[MinedPredicate]:
    """Parse a unified git diff and extract newly added guard/constraint predicates."""
    current_file: str | None = None
    removed_lines: set[str] = set()
    added_by_file: dict[str, list[tuple[int, str]]] = {}
    new_line_no = 0

    for line in diff_text.splitlines():
        if line.startswith("+++ b/"):
            current_file = line[6:].strip()
            removed_lines.clear()
            continue
        if line.startswith("--- "):
            continue
        if line.startswith("@@ "):
            # Parse +start[,count] from hunk header
            try:
                plus_part = line.split("+", 1)[1].split(" ", 1)[0]
                new_line_no = int(plus_part.split(",", 1)[0])
            except (IndexError, ValueError):
                new_line_no = 1
            continue
        if current_file is None:
            continue
        if line.startswith("-") and not line.startswith("---"):
            removed_lines.add(line[1:].strip())
            continue
        if line.startswith("+") and not line.startswith("+++"):
            added = line[1:]
            stripped = added.strip()
            # Ignore lines that were merely moved/reformatted with identical content
            if stripped and stripped not in removed_lines:
                added_by_file.setdefault(current_file, []).append((new_line_no, added))
            new_line_no += 1
            continue
        if not line.startswith("\\"):
            new_line_no += 1

    results: list[MinedPredicate] = []
    seen_ids: set[str] = set()
    for rel_path, numbered_lines in added_by_file.items():
        if is_unit_test_path(rel_path):
            continue
        ext = Path(rel_path).suffix.lower()
        lang = EXT_LANGUAGE.get(ext)
        if lang is None:
            continue

        synthetic_text = "\n".join(text for _, text in numbered_lines)
        preds = extract_predicates_from_text(
            synthetic_text,
            repo_id=repo_id,
            rel_path=rel_path,
            commit_sha=commit_sha,
            is_permissive=is_permissive,
            language=lang,
        )
        for pred in preds:
            idx = (pred.line_start or 1) - 1
            actual_line = numbered_lines[idx][0] if 0 <= idx < len(numbered_lines) else pred.line_start
            expr_for_check = pred.raw_expression or pred.normalized_expr or ""
            if is_boilerplate_predicate(expr_for_check):
                continue
            updated = pred.model_copy(
                update={
                    "source_kind": "bugfix_diff",
                    "line_start": actual_line,
                    "line_end": actual_line,
                }
            )
            if updated.predicate_id not in seen_ids:
                seen_ids.add(updated.predicate_id)
                results.append(updated)

    return results


def mine_git_repo_bugfix_diffs(
    repo_dir: str | Path,
    *,
    repo_id: str,
    is_permissive: bool = True,
    max_commits: int = 30,
) -> list[MinedPredicate]:
    """Scan recent bug-fix commits in a cloned git repository for newly added guards."""
    try:
        log_proc = subprocess.run(
            [
                "git",
                "-C",
                str(repo_dir),
                "log",
                f"-n{max_commits}",
                "--grep=fix\\|bug\\|guard\\|check\\|overflow\\|prevent\\|assert\\|invariant",
                "-i",
                "--format=%H",
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=20,
        )
    except subprocess.TimeoutExpired:
        return []
    if log_proc.returncode != 0:
        return []

    shas = [line.strip() for line in log_proc.stdout.splitlines() if line.strip()]
    collected: list[MinedPredicate] = []
    seen_ids: set[str] = set()
    for sha in shas:
        try:
            show_proc = subprocess.run(
                ["git", "-C", str(repo_dir), "show", "--unified=0", "--format=", sha],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
                timeout=20,
            )
        except subprocess.TimeoutExpired:
            continue
        if show_proc.returncode != 0 or len(show_proc.stdout) > 500_000:
            continue
        preds = extract_guards_from_diff(
            show_proc.stdout,
            repo_id=repo_id,
            commit_sha=sha,
            is_permissive=is_permissive,
        )
        for p in preds:
            if p.predicate_id not in seen_ids:
                seen_ids.add(p.predicate_id)
                collected.append(p)
    return collected
