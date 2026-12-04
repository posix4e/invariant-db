"""Tests for the DuckDB-to-Lean cross-validator and Lean snippet extraction.

The tests that compile the generated file need a built Lean library, so they only run when
`INVARIANT_DB_LEAN_CHECK_ROOT` points at a checkout whose `lean/` has been built with
`lake build` (and whose `data/` matches it). The Lean workflow sets it to the repository root.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import duckdb
import pytest

from invariant_miner.db import init_db
from invariant_miner.lean_check import (
    check_canonical_coverage,
    check_theorem_coverage,
    extract_lean_snippet,
    extract_sketch_identifiers,
    generate_bindings_check,
    main,
)
from invariant_miner.snapshots import rebuild_db

REPO_ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = REPO_ROOT / "data"


def _add_invariant(
    conn: duckdb.DuckDBPyConnection, invariant_id: str, sketch: str | None = None
) -> None:
    conn.execute(
        """
        INSERT INTO canonical_invariants
            (invariant_id, name, structural_pattern, summary, formal_sketch)
        VALUES (?, ?, 'Bounded', 'test invariant', ?)
        """,
        [invariant_id, invariant_id, sketch],
    )


def _add_binding(
    conn: duckdb.DuckDBPyConnection, invariant_id: str, module: str, symbol: str, kind: str
) -> None:
    conn.execute(
        """
        INSERT INTO lean_bindings (binding_id, invariant_id, lean_module, lean_symbol, kind)
        VALUES (?, ?, ?, ?, ?)
        """,
        [f"test:{invariant_id}:{module}.{symbol}:{kind}", invariant_id, module, symbol, kind],
    )


# --------------------------------------------------------------------------------------------
# Generated cross-check file
# --------------------------------------------------------------------------------------------


def test_generate_bindings_check_and_coverage(tmp_path: Path) -> None:
    """Every `lean_bindings` row of the repository data gets a kind-aware check."""
    conn = rebuild_db(":memory:", data_dir=DATA_DIR)
    try:
        assert check_canonical_coverage(conn) == []

        out_file = tmp_path / "BindingsCheck.lean"
        count = generate_bindings_check(conn, out_file)
        rows = conn.execute(
            "SELECT invariant_id, lean_module, lean_symbol, kind FROM lean_bindings"
        ).fetchall()
    finally:
        conn.close()

    assert count == len(rows) >= 11
    content = out_file.read_text(encoding="utf-8")
    assert content.startswith("/-\nAuto-generated")
    assert "import Lean\n" in content
    assert "import InvariantDB\n" in content
    assert "#check" not in content
    assert "collectAxioms" in content
    assert "run_cmd BindingsCheck.checkNoLibraryAxioms `InvariantDB" in content
    assert "run_cmd BindingsCheck.checkSketch " in content
    for invariant_id, module, symbol, kind in rows:
        assert f"import {module}\n" in content
        assert (
            f'run_cmd BindingsCheck.checkBinding "{invariant_id}" "{module}.{symbol}" "{kind}"'
            in content
        )


def test_generated_file_carries_kind_and_sketch_namespaces(tmp_path: Path) -> None:
    conn = init_db(":memory:")
    try:
        _add_invariant(conn, "t.one", "IsInvariant ts (Foo bar) ∧ Patterns.Bounded ts f")
        _add_invariant(conn, "t.two", None)
        _add_binding(conn, "t.one", "InvariantDB.Domains.Ledger", "Foo", "def")
        _add_binding(conn, "t.one", "InvariantDB.Domains.Auth", "Example.foo_holds", "theorem")
        _add_binding(conn, "t.two", "InvariantDB.Domains.Ledger", "Spec", "structure")
        out_file = tmp_path / "nested" / "Check.lean"
        assert generate_bindings_check(conn, out_file) == 3
    finally:
        conn.close()

    content = out_file.read_text(encoding="utf-8")
    assert "allowedAxioms : List Name := [``propext, ``Classical.choice, ``Quot.sound]" in content
    assert (
        'run_cmd BindingsCheck.checkBinding "t.one" "InvariantDB.Domains.Ledger.Foo" "def"'
        in content
    )
    assert (
        'run_cmd BindingsCheck.checkBinding "t.one" '
        '"InvariantDB.Domains.Auth.Example.foo_holds" "theorem"' in content
    )
    assert (
        'run_cmd BindingsCheck.checkBinding "t.two" "InvariantDB.Domains.Ledger.Spec" "structure"'
        in content
    )
    # The sketch is resolved with Core, Patterns and both bound modules opened.
    assert (
        "open InvariantDB.Core InvariantDB.Core.Patterns "
        "InvariantDB.Domains.Auth InvariantDB.Domains.Ledger\n"
        'run_cmd BindingsCheck.checkSketch "t.one" '
        '#["IsInvariant", "Foo", "Patterns.Bounded"] #[]' in content
    )
    # An invariant without a sketch gets no sketch check.
    assert 'checkSketch "t.two"' not in content


def test_generated_file_never_interpolates_data_outside_string_literals(tmp_path: Path) -> None:
    conn = init_db(":memory:")
    try:
        _add_invariant(conn, 'q"uote', "Good")
        _add_binding(conn, 'q"uote', "Bad Module; #eval 1", "Sym", "def")
        _add_binding(conn, 'q"uote', "InvariantDB.Core.Patterns", 'x"\n#eval 1 --', "def")
        out_file = tmp_path / "Check.lean"
        generate_bindings_check(conn, out_file)
    finally:
        conn.close()

    content = out_file.read_text(encoding="utf-8")
    # The malformed module is neither imported nor opened; it becomes a failing command.
    assert "import Bad" not in content
    assert "open InvariantDB.Core InvariantDB.Core.Patterns\n" in content
    assert (
        'run_cmd throwError "lean_bindings: `Bad Module; #eval 1` is not a valid Lean module name"'
        in content
    )
    # Quotes and newlines in data stay inside one escaped literal.
    assert '"InvariantDB.Core.Patterns.x\\"\\n#eval 1 --"' in content
    assert not any(line.startswith("#eval") for line in content.splitlines())


def test_sketch_elaboration_is_opt_in(tmp_path: Path) -> None:
    conn = init_db(":memory:")
    try:
        _add_invariant(conn, "t.closed", "∀ n : Nat,\n  n = n")
        plain, elaborated = tmp_path / "Plain.lean", tmp_path / "Elaborated.lean"
        generate_bindings_check(conn, plain)
        generate_bindings_check(conn, elaborated, elaborate_sketches=True)
    finally:
        conn.close()

    assert "example" not in plain.read_text(encoding="utf-8")
    assert (
        "open InvariantDB.Core InvariantDB.Core.Patterns\n"
        'run_cmd BindingsCheck.checkSketch "t.closed" #["Nat"] #[]\n'
        "example : Prop := (∀ n : Nat, n = n)\n"
        "end\n" in elaborated.read_text(encoding="utf-8")
    )


def test_coverage_gates() -> None:
    conn = init_db(":memory:")
    try:
        for invariant_id in ("t.proved", "t.defs_only", "t.unbound"):
            _add_invariant(conn, invariant_id)
        _add_binding(conn, "t.proved", "M", "P", "def")
        _add_binding(conn, "t.proved", "M", "p_holds", "theorem")
        _add_binding(conn, "t.defs_only", "M", "Q", "def")
        _add_binding(conn, "t.defs_only", "M", "QSpec", "structure")

        assert check_canonical_coverage(conn) == ["t.unbound"]
        assert check_theorem_coverage(conn) == ["t.defs_only", "t.unbound"]
    finally:
        conn.close()


def test_main_fails_on_missing_theorems(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def fake_rebuild(db_path: str, data_dir: str) -> duckdb.DuckDBPyConnection:
        conn = init_db(db_path)
        _add_invariant(conn, "t.defs_only", "Q x")
        _add_binding(conn, "t.defs_only", "M", "Q", "def")
        return conn

    monkeypatch.setattr("invariant_miner.snapshots.rebuild_db", fake_rebuild)
    out_file = tmp_path / "Check.lean"

    assert main(["--data-dir", "unused", "--out", str(out_file)]) == 1
    assert '"missing_theorems": [\n    "t.defs_only"\n  ]' in capsys.readouterr().out
    assert out_file.is_file()

    args = ["--data-dir", "unused", "--out", str(out_file), "--allow-missing-theorems"]
    assert main(args) == 0
    assert '"status": "ok"' in capsys.readouterr().out


# --------------------------------------------------------------------------------------------
# formal_sketch identifier extraction
# --------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("sketch", "required", "qualified"),
    [
        (
            "IsInvariant ts (CapacityBound alloc capacity) ∧ IsInvariant ts (DisjointBookings b)",
            ["IsInvariant", "CapacityBound", "DisjointBookings"],
            [],
        ),
        # Undotted lowercase names are placeholders or bound variables, never checked.
        ("Conserved ts (fun s => totalSupply (balances s))", ["Conserved"], []),
        ("OpenLedgerSpec / FeeLedgerSpec", ["OpenLedgerSpec", "FeeLedgerSpec"], []),
        # Dotted names: uppercase heads are required, bound-variable projections are dropped,
        # other lowercase heads are left for Lean to classify.
        (
            "∀ s, Patterns.Monotonic ts epoch ∧ s.decided ⊆ spec.proposed s ∧ totalSupply.sum = 0",
            ["Patterns.Monotonic"],
            ["spec.proposed", "totalSupply.sum"],
        ),
        ("∀ (s : State) (a : Act), s.balance a ≤ Example.cap", ["State", "Act", "Example.cap"], []),
        # Keywords and binder notation are not declarations.
        ("∃ x : Type, (P x : Prop) ∧ x'.val₁ = Nat.zero", ["P", "Nat.zero"], ["x'.val₁"]),
        ("", [], []),
    ],
)
def test_extract_sketch_identifiers(sketch: str, required: list[str], qualified: list[str]) -> None:
    assert extract_sketch_identifiers(sketch) == (required, qualified)


# --------------------------------------------------------------------------------------------
# Snippet extraction
# --------------------------------------------------------------------------------------------

DEMO_LEAN = """\
/-
Copyright header mentioning theorem quorum_agreement and def Frame in prose.
-/

module

public import Mathlib.Data.Set.Basic

@[expose] public section

namespace Demo.Lib

open Demo.Core

universe u v

/-- Frame isolation: untouched projections are unchanged. -/
def Frame {State : Type u} (touched : Set State) (s s' : State) : Prop :=
  s ∉ touched → s' = s

/-- A lemma whose name merely contains the word `Frame`. -/
theorem NonNegative.isInductive_of_frame (h : True) : True := h

/-- Specification bundle for a closed ledger. -/
structure ClosedLedgerSpec (Account : Type u) where
  /-- Mapping from states to balances. -/
  balances : Account → Nat
  /-- Accounts exempt from non-negativity. -/
  exempt : Set Account
  deriving Inhabited

/--
If all initial states have zero balances,
total supply remains zero on all reachable states.
-/
@[simp]
theorem ClosedLedgerSpec.zero_net_supply {Account : Type u}
    (spec : ClosedLedgerSpec Account) :
    True := by
  trivial

def FrameCodec : Nat := 1
-- A trailing remark about FrameCodec.

/-! ### Worked Example -/

namespace Example

/-- Quorum state. -/
structure QuorumState where
  decided : Set Nat

/-- Agreement holds on all reachable states. -/
theorem quorum_agreement (Node Val : Type) :
    True := by
  refine ?_
  · cases (0 : Nat) with
    | zero =>
        -- a comment inside the proof
        trivial
    | succ n =>

        dsimp
        split
        · next h =>
            trivial
        · exact trivial


section Helpers

private theorem helper : True := trivial

end Helpers

end Example

namespace Other.Example

/-- A different declaration with the same short name. -/
theorem quorum_agreement : False → True := fun _ => trivial

end Other.Example

end Demo.Lib
"""


@pytest.fixture
def lean_root(tmp_path: Path) -> Path:
    path = tmp_path / "lean" / "Demo" / "Lib.lean"
    path.parent.mkdir(parents=True)
    path.write_text(DEMO_LEAN, encoding="utf-8")
    return tmp_path / "lean"


def test_snippet_long_theorem_is_returned_whole(lean_root: Path) -> None:
    snippet = extract_lean_snippet(lean_root, "Demo.Lib", "Example.quorum_agreement")
    assert snippet is not None
    lines = snippet.splitlines()
    assert lines[0] == "/-- Agreement holds on all reachable states. -/"
    assert lines[1] == "theorem quorum_agreement (Node Val : Type) :"
    # More than the old fixed 19-line window would hold, blank line inside the proof included.
    assert "        dsimp" in lines
    assert lines[-1] == "        · exact trivial"
    assert "section Helpers" not in snippet
    assert "helper" not in snippet


def test_snippet_short_def_stops_before_next_declaration(lean_root: Path) -> None:
    snippet = extract_lean_snippet(lean_root, "Demo.Lib", "Frame")
    assert snippet == (
        "/-- Frame isolation: untouched projections are unchanged. -/\n"
        "def Frame {State : Type u} (touched : Set State) (s s' : State) : Prop :=\n"
        "  s ∉ touched → s' = s"
    )


def test_snippet_matches_declared_name_exactly(lean_root: Path) -> None:
    # `Frame` must not match `FrameCodec` or `NonNegative.isInductive_of_frame`.
    codec = extract_lean_snippet(lean_root, "Demo.Lib", "FrameCodec")
    assert codec == "def FrameCodec : Nat := 1"
    assert extract_lean_snippet(lean_root, "Demo.Lib", "Fram") is None
    assert extract_lean_snippet(lean_root, "Demo.Lib", "isInductive_of_frame") is None
    assert extract_lean_snippet(lean_root, "Demo.Lib", "agreement") is None


def test_snippet_dotted_symbols(lean_root: Path) -> None:
    dotted = extract_lean_snippet(lean_root, "Demo.Lib", "ClosedLedgerSpec.zero_net_supply")
    assert dotted == (
        "/--\n"
        "If all initial states have zero balances,\n"
        "total supply remains zero on all reachable states.\n"
        "-/\n"
        "@[simp]\n"
        "theorem ClosedLedgerSpec.zero_net_supply {Account : Type u}\n"
        "    (spec : ClosedLedgerSpec Account) :\n"
        "    True := by\n"
        "  trivial"
    )
    # The namespace path decides between two declarations with the same short name.
    in_example = extract_lean_snippet(lean_root, "Demo.Lib", "Example.quorum_agreement")
    in_other = extract_lean_snippet(lean_root, "Demo.Lib", "Other.Example.quorum_agreement")
    assert in_example is not None and in_example.endswith("· exact trivial")
    assert in_other == (
        "/-- A different declaration with the same short name. -/\n"
        "theorem quorum_agreement : False → True := fun _ => trivial"
    )


def test_snippet_structure_keeps_field_docstrings(lean_root: Path) -> None:
    snippet = extract_lean_snippet(lean_root, "Demo.Lib", "ClosedLedgerSpec")
    assert snippet == (
        "/-- Specification bundle for a closed ledger. -/\n"
        "structure ClosedLedgerSpec (Account : Type u) where\n"
        "  /-- Mapping from states to balances. -/\n"
        "  balances : Account → Nat\n"
        "  /-- Accounts exempt from non-negativity. -/\n"
        "  exempt : Set Account\n"
        "  deriving Inhabited"
    )


def test_snippet_stops_at_section_marker_and_namespace_end(lean_root: Path) -> None:
    # `FrameCodec` is followed by a comment and a `/-! ... -/` marker; `QuorumState` by a
    # docstring; the private helper by `end Helpers`.
    quorum_state = extract_lean_snippet(lean_root, "Demo.Lib", "Example.QuorumState")
    assert quorum_state == (
        "/-- Quorum state. -/\nstructure QuorumState where\n  decided : Set Nat"
    )
    helper = extract_lean_snippet(lean_root, "Demo.Lib", "Example.helper")
    assert helper == "private theorem helper : True := trivial"


def test_snippet_missing_module_or_symbol(lean_root: Path) -> None:
    assert extract_lean_snippet(lean_root, "Demo.Missing", "Frame") is None
    assert extract_lean_snippet(lean_root, "Demo.Lib", "NoSuchDeclaration") is None


def test_every_bound_symbol_has_a_snippet() -> None:
    """`get-lean-template` and the site can show source for every binding in the repository."""
    conn = rebuild_db(":memory:", data_dir=DATA_DIR)
    try:
        rows = conn.execute(
            "SELECT lean_module, lean_symbol FROM lean_bindings ORDER BY 1, 2"
        ).fetchall()
    finally:
        conn.close()
    missing = [
        f"{module}.{symbol}"
        for module, symbol in rows
        if extract_lean_snippet(REPO_ROOT / "lean", module, symbol) is None
    ]
    assert missing == []


def test_block_comment_starts_respects_line_comments_and_strings(tmp_path: Path) -> None:
    """`/-` inside `--` line comments or string literals must not open a block comment."""
    lean_file = tmp_path / "lean" / "Demo" / "Comments.lean"
    lean_file.parent.mkdir(parents=True)
    lean_file.write_text(
        'def first : String := "/- not a comment \\" /- still string"\n'
        "-- line comment mentioning /- should not hide the next theorem\n"
        "theorem after_comment : True := trivial\n",
        encoding="utf-8",
    )
    assert (
        extract_lean_snippet(tmp_path / "lean", "Demo.Comments", "after_comment")
        == "theorem after_comment : True := trivial"
    )


def test_lean_check_module_emits_no_runpy_warning() -> None:
    """`python -m invariant_miner.lean_check` must not warn about pre-imported submodules."""
    proc = subprocess.run(
        [sys.executable, "-m", "invariant_miner.lean_check", "--help"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0
    assert "RuntimeWarning" not in proc.stderr


# --------------------------------------------------------------------------------------------
# Compiling the generated file (opt-in: needs a built Lean library)
# --------------------------------------------------------------------------------------------

_LEAN_CHECK_ROOT = os.environ.get("INVARIANT_DB_LEAN_CHECK_ROOT")

needs_lean = pytest.mark.skipif(
    not _LEAN_CHECK_ROOT or shutil.which("lake") is None,
    reason="set INVARIANT_DB_LEAN_CHECK_ROOT to a checkout with a built lean/ (and lake on PATH)",
)


def _compile(lean_file: Path) -> subprocess.CompletedProcess[str]:
    assert _LEAN_CHECK_ROOT is not None
    return subprocess.run(
        ["lake", "env", "lean", str(lean_file)],
        cwd=Path(_LEAN_CHECK_ROOT) / "lean",
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.fixture
def built_conn() -> Iterator[duckdb.DuckDBPyConnection]:
    assert _LEAN_CHECK_ROOT is not None
    conn = rebuild_db(":memory:", data_dir=Path(_LEAN_CHECK_ROOT) / "data")
    yield conn
    conn.close()


def _some_binding(conn: duckdb.DuckDBPyConnection, kind: str) -> tuple[str, str, str]:
    row = conn.execute(
        "SELECT invariant_id, lean_module, lean_symbol FROM lean_bindings WHERE kind = ? "
        "ORDER BY binding_id LIMIT 1",
        [kind],
    ).fetchone()
    assert row is not None, f"no binding of kind {kind} in the data"
    return row[0], row[1], row[2]


@needs_lean
def test_lean_accepts_repository_bindings(
    built_conn: duckdb.DuckDBPyConnection, tmp_path: Path
) -> None:
    out_file = tmp_path / "BindingsCheck.lean"
    generate_bindings_check(built_conn, out_file)
    proc = _compile(out_file)
    assert proc.returncode == 0, proc.stdout + proc.stderr


@needs_lean
def test_lean_rejects_missing_symbol(built_conn: duckdb.DuckDBPyConnection, tmp_path: Path) -> None:
    invariant_id, module, _symbol = _some_binding(built_conn, "def")
    _add_binding(built_conn, invariant_id, module, "NoSuchSymbolAnywhere", "def")
    out_file = tmp_path / "BindingsCheck.lean"
    generate_bindings_check(built_conn, out_file)
    proc = _compile(out_file)
    assert proc.returncode != 0
    assert f"`{module}.NoSuchSymbolAnywhere` does not exist" in proc.stdout + proc.stderr


@needs_lean
@pytest.mark.parametrize(("actual", "recorded"), [("def", "theorem"), ("theorem", "def")])
def test_lean_rejects_wrong_kind(
    built_conn: duckdb.DuckDBPyConnection, tmp_path: Path, actual: str, recorded: str
) -> None:
    invariant_id, module, symbol = _some_binding(built_conn, actual)
    _add_binding(built_conn, invariant_id, module, symbol, recorded)
    out_file = tmp_path / "BindingsCheck.lean"
    generate_bindings_check(built_conn, out_file)
    proc = _compile(out_file)
    assert proc.returncode != 0
    assert (
        f"`{module}.{symbol}` is declared as `{actual}` but the row says kind `{recorded}`"
        in proc.stdout + proc.stderr
    )


@needs_lean
def test_lean_rejects_unknown_sketch_identifier(
    built_conn: duckdb.DuckDBPyConnection, tmp_path: Path
) -> None:
    _invariant_id, module, symbol = _some_binding(built_conn, "def")
    # `IsInvariant` and the bound symbol resolve; `ts.step` is a projection on a placeholder;
    # `NoSuchPredicate` and the dangling `IsInvariant.noSuchLemma` do not resolve.
    _add_invariant(
        built_conn,
        "selftest.bad_sketch",
        f"IsInvariant ts ({symbol} x) ∧ NoSuchPredicate (ts.step a) ∧ IsInvariant.noSuchLemma",
    )
    _add_binding(built_conn, "selftest.bad_sketch", module, symbol, "def")
    out_file = tmp_path / "BindingsCheck.lean"
    generate_bindings_check(built_conn, out_file)
    proc = _compile(out_file)
    assert proc.returncode != 0
    assert (
        "canonical_invariants[selftest.bad_sketch]: formal_sketch identifiers do not resolve: "
        "NoSuchPredicate, IsInvariant.noSuchLemma\n" in proc.stdout + proc.stderr
    )


@needs_lean
def test_lean_elaborates_closed_sketches_on_request(tmp_path: Path) -> None:
    def compile_sketch(sketch: str) -> subprocess.CompletedProcess[str]:
        conn = init_db(":memory:")
        try:
            _add_invariant(conn, "selftest.sketch", sketch)
            out_file = tmp_path / "Sketch.lean"
            generate_bindings_check(conn, out_file, elaborate_sketches=True)
        finally:
            conn.close()
        return _compile(out_file)

    closed = compile_sketch(
        "∀ (σ α : Type) (ts : TransitionSystem σ α), IsInvariant ts (fun _ => True)"
    )
    assert closed.returncode == 0, closed.stdout + closed.stderr

    # Every identifier resolves, so the name check passes; only elaboration sees that `ts` is
    # unbound and that the statement is not a proposition.
    schematic = compile_sketch("IsInvariant ts")
    assert schematic.returncode != 0
    assert "do not resolve" not in schematic.stdout + schematic.stderr


_AXIOM_SELFTEST = """
axiom InvariantDB.Selftest.fake : (1 : Nat) = 2
theorem InvariantDB.Selftest.uses_fake : (1 : Nat) = 2 := InvariantDB.Selftest.fake
theorem InvariantDB.Selftest.uses_sorry : (1 : Nat) = 2 := by sorry
run_cmd BindingsCheck.checkBinding "t" "InvariantDB.Selftest.uses_fake" "theorem"
run_cmd BindingsCheck.checkBinding "t" "InvariantDB.Selftest.uses_sorry" "theorem"
run_cmd BindingsCheck.checkNoLibraryAxioms `InvariantDB
"""


@needs_lean
def test_lean_rejects_custom_axioms_and_sorry(
    built_conn: duckdb.DuckDBPyConnection, tmp_path: Path
) -> None:
    out_file = tmp_path / "BindingsCheck.lean"
    generate_bindings_check(built_conn, out_file)
    out_file.write_text(out_file.read_text(encoding="utf-8") + _AXIOM_SELFTEST, encoding="utf-8")
    proc = _compile(out_file)
    output = proc.stdout + proc.stderr
    assert proc.returncode != 0
    assert (
        "`InvariantDB.Selftest.uses_fake` depends on axioms outside the allow-list: "
        "InvariantDB.Selftest.fake\n" in output
    )
    assert (
        "`InvariantDB.Selftest.uses_sorry` depends on axioms outside the allow-list: sorryAx\n"
        in output
    )
    assert "axioms declared in the `InvariantDB` library: InvariantDB.Selftest.fake\n" in output
