"""Cross-validation between the DuckDB catalog and the Lean 4 library.

`generate_bindings_check` writes a plain (non-`module`) Lean file that imports `Lean`, the
library root and every bound module, and runs one metaprogram per catalog row. Compiling it
with `lake env lean <file>` exits non-zero when any of the following holds:

1. a `lean_bindings` row names a declaration that does not exist;
2. the declaration kind differs from the row's `kind` (`def` | `theorem` | `structure`);
3. a bound declaration depends on an axiom other than `propext`, `Classical.choice` and
   `Quot.sound` (this also catches `sorry`, which elaborates to `sorryAx`), or the environment
   contains any axiom declared under the `InvariantDB` namespace or in an `InvariantDB` module;
4. an identifier used in a canonical invariant's `formal_sketch` does not resolve.

Rule 4 is a name check, not an elaboration of the sketch: a sketch may be a schematic statement
over placeholder variables (`ts`, `balances`, ...), which cannot be type-checked as written. See
`extract_sketch_identifiers` for exactly which tokens are checked. When every sketch in the
catalog is a closed Lean proposition, pass `elaborate_sketches=True` (`--elaborate-sketches`)
to have Lean elaborate each one as a `Prop` as well.

The Python-side gates `check_canonical_coverage` and `check_theorem_coverage` cover what a Lean
file cannot see: canonical invariants with no binding at all, or with no binding of kind
`theorem`.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

import duckdb

LEAN_ROOT_MODULE = "InvariantDB"
"""Library root. Imported by the generated file so the axiom scan sees every module."""

ALLOWED_AXIOMS: tuple[str, ...] = ("propext", "Classical.choice", "Quot.sound")
"""Axioms a bound declaration may depend on (Lean's three standard axioms)."""

SKETCH_OPEN_NAMESPACES: tuple[str, ...] = ("InvariantDB.Core", "InvariantDB.Core.Patterns")
"""Namespaces opened for every `formal_sketch`, in addition to the invariant's bound modules."""

_MODULE_NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_']*(?:\.[A-Za-z_][A-Za-z0-9_']*)*")

# A Lean identifier, possibly dotted: components start with a letter or underscore and continue
# with letters, digits, underscores, primes and subscripts. The lookbehind keeps the match from
# starting inside a longer token (`x.1.foo` yields `x` only).
_IDENT_COMPONENT = r"[^\W\d][\w']*"
_IDENT_RE = re.compile(rf"(?<![\w.'])({_IDENT_COMPONENT}(?:\.{_IDENT_COMPONENT})*)")

# Text between a binder keyword and the end of its binder group.
_BINDER_RE = re.compile(
    r"(?:\bfun\b|\bforall\b|\bexists\b|\blet\b|λ|∀|∃!?|Σ|∑|∏)([^,↦]*?)(?:=>|↦|,|:=)"
)

# Uppercase-initial tokens that are keywords or binder notation rather than declarations.
_SKETCH_NON_IDENTIFIERS = frozenset({"Prop", "Type", "Sort", "Σ", "Π"})

_LEAN_PRELUDE = """\
open Lean Elab Command

namespace BindingsCheck

/-- Axioms a bound declaration may depend on. -/
def allowedAxioms : List Name := [__ALLOWED_AXIOMS__]

/-- Comma-separated listing, so an error stays on one line whatever the message width. -/
def listing (items : Array String) : String := ", ".intercalate items.toList

/-- Declaration kind in the vocabulary of `lean_bindings.kind`, or `none` if `n` is undeclared. -/
def kindOf (env : Environment) (n : Name) : Option String :=
  match env.find? n with
  | some (.thmInfo _) => some "theorem"
  | some (.defnInfo _) => some "def"
  | some (.inductInfo _) => some (if isStructure env n then "structure" else "inductive")
  | some (.axiomInfo _) => some "axiom"
  | some (.opaqueInfo _) => some "opaque"
  | some (.ctorInfo _) => some "constructor"
  | some (.recInfo _) => some "recursor"
  | some (.quotInfo _) => some "quotient primitive"
  | none => none

/-- Rules 1-3: the bound declaration exists, has the recorded kind, and uses allowed axioms. -/
def checkBinding (invariantId declName expectedKind : String) : CommandElabM Unit := do
  let env ← getEnv
  let n := declName.toName
  let some actualKind := kindOf env n
    | throwError "lean_bindings[{invariantId}]: `{declName}` does not exist"
  unless actualKind == expectedKind do
    throwError "lean_bindings[{invariantId}]: `{declName}` is declared as `{actualKind}` but the row says kind `{expectedKind}`"
  let used ← collectAxioms n
  let disallowed := used.filter fun a => !allowedAxioms.contains a
  unless disallowed.isEmpty do
    throwError "lean_bindings[{invariantId}]: `{declName}` depends on axioms outside the allow-list: {listing (disallowed.map toString)}"

/-- Rule 3: nothing declared under `root` (by name or by defining module) is an axiom. -/
def checkNoLibraryAxioms (root : Name) : CommandElabM Unit := do
  let env ← getEnv
  let declaredUnderRoot (n : Name) : Bool :=
    root.isPrefixOf (privateToUserName n) ||
      match env.getModuleIdxFor? n with
      | some idx => root.isPrefixOf (env.header.moduleNames[idx.toNat]!)
      | none => false
  let found := env.constants.fold (init := (#[] : Array Name)) fun acc n info =>
    match info with
    | .axiomInfo _ => if declaredUnderRoot n then acc.push n else acc
    | _ => acc
  unless found.isEmpty do
    throwError "axioms declared in the `{root}` library: {listing (found.map toString)}"

/--
Rule 4: sketch identifiers resolve in the current scope (the caller opens the namespaces).
`required` tokens must name a declaration. `qualified` tokens are dotted names with a lowercase
head: they are projections on a placeholder variable when no prefix names a declaration, and
must resolve completely otherwise.
-/
def checkSketch (invariantId : String) (required qualified : Array String) :
    CommandElabM Unit := do
  let mut unresolved : Array String := #[]
  for tok in required do
    let candidates ← resolveGlobalName tok.toName
    unless candidates.any (·.2.isEmpty) do
      unresolved := unresolved.push tok
  for tok in qualified do
    let candidates ← resolveGlobalName tok.toName
    unless candidates.isEmpty || candidates.any (·.2.isEmpty) do
      unresolved := unresolved.push tok
  unless unresolved.isEmpty do
    throwError "canonical_invariants[{invariantId}]: formal_sketch identifiers do not resolve: {listing unresolved}"

end BindingsCheck
"""


def _lean_string(value: str) -> str:
    """Render `value` as a Lean string literal."""
    out = ['"']
    for ch in value:
        if ch == "\\":
            out.append("\\\\")
        elif ch == '"':
            out.append('\\"')
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\t":
            out.append("\\t")
        elif ch == "\r":
            out.append("\\r")
        elif ord(ch) < 0x20 or ord(ch) == 0x7F:
            out.append(f"\\x{ord(ch):02x}")
        else:
            out.append(ch)
    out.append('"')
    return "".join(out)


def _lean_string_array(values: list[str]) -> str:
    return "#[" + ", ".join(_lean_string(v) for v in values) + "]"


def _is_module_name(name: str) -> bool:
    return bool(_MODULE_NAME_RE.fullmatch(name))


def extract_sketch_identifiers(sketch: str) -> tuple[list[str], list[str]]:
    """Split a `formal_sketch` into the identifier tokens the Lean check must resolve.

    Returns `(required, qualified)`, each de-duplicated in order of first appearance:

    - `required`: every identifier whose first character is uppercase (`IsInvariant`,
      `Patterns.Conserved`, `Example.quorum_agreement`). Each must name a declaration.
    - `qualified`: dotted identifiers with a lowercase head (`totalSupply.sum`, `spec.balances`),
      except those whose head is bound by a binder in the sketch (`fun s => s.balance`). The Lean
      side treats one as a projection on a placeholder variable when no prefix of it names a
      declaration, and requires the whole name to resolve otherwise.

    Undotted lowercase identifiers are never checked: in a sketch they are placeholder or bound
    variables (`ts`, `balances`, `s`) and cannot be told apart from library functions by name.
    `Prop`, `Type` and `Sort` are skipped because they are keywords.
    """
    bound: set[str] = set()
    for group in _BINDER_RE.findall(sketch):
        for tok in _IDENT_RE.findall(group):
            if "." not in tok and not tok[0].isupper():
                bound.add(tok)

    required: list[str] = []
    qualified: list[str] = []
    for tok in _IDENT_RE.findall(sketch):
        if tok in _SKETCH_NON_IDENTIFIERS:
            continue
        head = tok.split(".", 1)[0]
        if head[0].isupper():
            if tok not in required:
                required.append(tok)
        elif "." in tok and head not in bound and tok not in qualified:
            qualified.append(tok)
    return required, qualified


def generate_bindings_check(
    conn: duckdb.DuckDBPyConnection,
    out_path: str | Path,
    *,
    elaborate_sketches: bool = False,
) -> int:
    """Write the Lean cross-check file for `conn` and return the number of bindings checked.

    The file is meant to be compiled, not imported: `cd lean && lake env lean <out_path>` after
    `lake build`. See the module docstring for the rules it enforces.

    With `elaborate_sketches`, each `formal_sketch` is additionally emitted as
    `example : Prop := (<sketch>)` under the same `open` namespaces, so Lean type-checks the
    whole statement. This is the only place catalog text is written into the file as code
    rather than as a string literal; it is off by default because schematic sketches with free
    placeholder variables do not elaborate.
    """
    bindings = conn.execute(
        """
        SELECT invariant_id, lean_module, lean_symbol, kind
        FROM lean_bindings
        ORDER BY lean_module ASC, lean_symbol ASC, binding_id ASC
        """
    ).fetchall()
    sketches = conn.execute(
        """
        SELECT invariant_id, formal_sketch
        FROM canonical_invariants
        ORDER BY invariant_id ASC
        """
    ).fetchall()

    bound_modules: dict[str, list[str]] = {}
    for invariant_id, module, _symbol, _kind in bindings:
        modules = bound_modules.setdefault(invariant_id, [])
        if module not in modules:
            modules.append(module)

    all_modules = sorted({module for _inv, module, _sym, _kind in bindings})
    valid_modules = [m for m in all_modules if _is_module_name(m)]
    invalid_modules = [m for m in all_modules if not _is_module_name(m)]

    allowed = ", ".join(f"``{axiom}" for axiom in ALLOWED_AXIOMS)
    lines: list[str] = [
        "/-",
        "Auto-generated by invariant_miner.lean_check. Do not edit.",
        "Regenerate: python -m invariant_miner.lean_check --data-dir data --out <this file>",
        "Run:        cd lean && lake env lean <this file>",
        "-/",
        "import Lean",
        f"import {LEAN_ROOT_MODULE}",
    ]
    lines.extend(f"import {module}" for module in valid_modules if module != LEAN_ROOT_MODULE)
    lines.append("")
    lines.append(_LEAN_PRELUDE.replace("__ALLOWED_AXIOMS__", allowed))

    for module in invalid_modules:
        message = _lean_string(f"lean_bindings: `{module}` is not a valid Lean module name")
        lines.append(f"run_cmd throwError {message}")

    lines.append("-- No axiom is declared anywhere in the library.")
    lines.append(f"run_cmd BindingsCheck.checkNoLibraryAxioms `{LEAN_ROOT_MODULE}")
    lines.append("")
    lines.append("-- lean_bindings: existence, declaration kind, axiom allow-list.")
    for invariant_id, module, symbol, kind in bindings:
        args = " ".join(
            _lean_string(arg) for arg in (invariant_id, f"{module}.{symbol}", kind or "")
        )
        lines.append(f"run_cmd BindingsCheck.checkBinding {args}")

    lines.append("")
    lines.append("-- canonical_invariants.formal_sketch: identifiers resolve.")
    sketch_count = 0
    for invariant_id, sketch in sketches:
        if not sketch or not sketch.strip():
            continue
        required, qualified = extract_sketch_identifiers(sketch)
        if not required and not qualified and not elaborate_sketches:
            continue
        sketch_count += 1
        namespaces = list(SKETCH_OPEN_NAMESPACES)
        for module in bound_modules.get(invariant_id, []):
            if _is_module_name(module) and module not in namespaces:
                namespaces.append(module)
        lines.append("section")
        lines.append(f"open {' '.join(namespaces)}")
        lines.append(
            "run_cmd BindingsCheck.checkSketch "
            f"{_lean_string(invariant_id)} {_lean_string_array(required)} "
            f"{_lean_string_array(qualified)}"
        )
        if elaborate_sketches:
            lines.append(f"example : Prop := ({' '.join(sketch.split())})")
        lines.append("end")

    lines.append("")
    summary = _lean_string(
        f"BindingsCheck: processed {len(bindings)} lean_bindings rows and "
        f"{sketch_count} formal sketches; any error above fails the check"
    )
    lines.append(f"run_cmd logInfo {summary}")

    dest = Path(out_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return len(bindings)


def check_canonical_coverage(conn: duckdb.DuckDBPyConnection) -> list[str]:
    """Return any `canonical_invariants` lacking at least one `lean_bindings` row."""
    rows = conn.execute(
        """
        SELECT ci.invariant_id
        FROM canonical_invariants AS ci
        LEFT JOIN lean_bindings AS lb
            ON lb.invariant_id = ci.invariant_id
        WHERE lb.binding_id IS NULL
        ORDER BY ci.invariant_id ASC
        """
    ).fetchall()
    return [row[0] for row in rows]


def check_theorem_coverage(conn: duckdb.DuckDBPyConnection) -> list[str]:
    """Return any `canonical_invariants` with no `lean_bindings` row of kind `theorem`.

    An invariant bound only to definitions or structures has a name in the library but no
    machine-checked statement about it.
    """
    rows = conn.execute(
        """
        SELECT ci.invariant_id
        FROM canonical_invariants AS ci
        WHERE NOT EXISTS (
            SELECT 1
            FROM lean_bindings AS lb
            WHERE lb.invariant_id = ci.invariant_id
              AND lb.kind = 'theorem'
        )
        ORDER BY ci.invariant_id ASC
        """
    ).fetchall()
    return [row[0] for row in rows]


_DECL_MODIFIERS = r"(?:private|protected|public|noncomputable|unsafe|partial|nonrec|meta)"
_DECL_KEYWORDS = (
    r"(?:theorem|lemma|def|abbrev|structure|class\s+inductive|class\s+abbrev|class|inductive"
    r"|instance|opaque|axiom|example)"
)
# A declaration that starts in column 0, with its optional attributes and modifiers.
_DECL_RE = re.compile(
    rf"^(?:@\[[^\]]*\]\s*)*(?:{_DECL_MODIFIERS}\s+)*{_DECL_KEYWORDS}\b"
    r"(?:\s+(?P<name>[^\s(){}\[\]:⦃]+))?"
)
# Column-0 lines that end the declaration above them: the next declaration (or its attributes,
# modifiers or docstring), a comment or section marker, or a scoping command.
_BOUNDARY_RE = re.compile(
    r"^(?:/-|--|@\[|#"
    r"|(?:namespace|section|end|open|export|universe|variable|mutual|set_option|attribute"
    r"|macro|macro_rules|syntax|notation|infix|infixl|infixr|prefix|postfix|elab|initialize"
    r"|scoped|local)\b"
    rf"|{_DECL_MODIFIERS}\b|{_DECL_KEYWORDS}\b)"
)
_ATTRIBUTE_LINE_RE = re.compile(r"^@\[[^\]]*\]\s*$")
_NAMESPACE_RE = re.compile(r"^namespace\s+(\S+)")
_SECTION_RE = re.compile(rf"^(?:@\[[^\]]*\]\s*)?(?:{_DECL_MODIFIERS}\s+)*(?:section|mutual)\b")
_END_RE = re.compile(r"^end\b")


def _block_comment_starts(lines: list[str]) -> list[bool]:
    """For each line, whether it begins inside a `/- ... -/` block comment or docstring."""
    inside: list[bool] = []
    depth = 0
    in_string = False
    for line in lines:
        inside.append(depth > 0)
        idx = 0
        n = len(line)
        while idx < n:
            if depth > 0:
                pair = line[idx : idx + 2]
                if pair == "/-":
                    depth += 1
                    idx += 2
                elif pair == "-/":
                    depth -= 1
                    idx += 2
                else:
                    idx += 1
            elif in_string:
                if line[idx] == "\\":
                    idx += 2
                elif line[idx] == '"':
                    in_string = False
                    idx += 1
                else:
                    idx += 1
            else:
                pair = line[idx : idx + 2]
                if pair == "--":
                    break
                if pair == "/-":
                    depth += 1
                    idx += 2
                elif line[idx] == '"':
                    in_string = True
                    idx += 1
                else:
                    idx += 1
    return inside


def extract_lean_snippet(lean_root: Path, module: str, symbol: str) -> str | None:
    """Return the full source of the declaration `module.symbol`, docstring included.

    The snippet runs from the declaration's docstring (or, without one, its first attribute or
    declaration line) up to, but not including, the next column-0 declaration, `namespace`,
    `section`, `end`, comment, section marker or docstring; trailing blank lines are dropped.

    The declared name is compared exactly, after qualifying it with the enclosing `namespace`
    blocks: `Example.quorum_agreement` in module `InvariantDB.Domains.Consensus` matches
    `theorem quorum_agreement` inside `namespace Example` of that module's namespace, and never
    a declaration whose name merely contains the symbol. For files whose outermost namespace is
    not the module name, a declaration also matches when `symbol` is its fully qualified name
    or its name relative to the file's outermost namespace. Only declarations that start in
    column 0 are considered.
    """
    rel = Path(*module.split("."))
    lean_file = lean_root / f"{rel}.lean"
    if not lean_file.is_file():
        return None
    lines = lean_file.read_text(encoding="utf-8").splitlines()
    in_comment = _block_comment_starts(lines)

    target = f"{module}.{symbol}"
    exact: int | None = None
    fallback: int | None = None
    scopes: list[str | None] = []  # namespace name, or None for a section / mutual block
    for idx, line in enumerate(lines):
        if in_comment[idx]:
            continue
        ns_match = _NAMESPACE_RE.match(line)
        if ns_match:
            scopes.append(ns_match.group(1))
            continue
        if _SECTION_RE.match(line):
            scopes.append(None)
            continue
        if _END_RE.match(line):
            if scopes:
                scopes.pop()
            continue
        decl = _DECL_RE.match(line)
        if not decl or not decl.group("name"):
            continue
        name = decl.group("name").rstrip(".")
        namespaces = [ns for ns in scopes if ns]
        if name.startswith("_root_."):
            qualified = relative = name[len("_root_.") :]
        else:
            qualified = ".".join([*namespaces, name])
            relative = ".".join([*namespaces[1:], name])
        if qualified == target:
            exact = idx
            break
        if fallback is None and symbol in (qualified, relative):
            fallback = idx

    decl_idx = exact if exact is not None else fallback
    if decl_idx is None:
        return None

    start = decl_idx
    while start > 0 and not in_comment[start - 1] and _ATTRIBUTE_LINE_RE.match(lines[start - 1]):
        start -= 1
    if start > 0 and lines[start - 1].rstrip().endswith("-/"):
        doc_start = start - 1
        while doc_start > 0 and in_comment[doc_start]:
            doc_start -= 1
        if lines[doc_start].startswith("/--"):
            start = doc_start

    end = decl_idx + 1
    while end < len(lines):
        if not in_comment[end] and _BOUNDARY_RE.match(lines[end]):
            break
        end += 1
    while end > start and not lines[end - 1].strip():
        end -= 1
    return "\n".join(lines[start:end])


def main(argv: list[str] | None = None) -> int:
    """Generate the Lean cross-check file from `data/` and run the Python-side coverage gates.

    Exits 1 when a canonical invariant has no binding, or (unless
    `--allow-missing-theorems`) no binding of kind `theorem`. The generated file is written
    either way so the Lean-side check can still be run.
    """
    from invariant_miner.snapshots import rebuild_db

    parser = argparse.ArgumentParser(
        prog="python -m invariant_miner.lean_check",
        description="Generate the Lean bindings cross-check and run the binding coverage gates.",
    )
    parser.add_argument("--data-dir", default="data", help="Path to the git-tracked data/.")
    parser.add_argument("--out", required=True, help="Path of the Lean file to generate.")
    parser.add_argument(
        "--allow-missing-theorems",
        action="store_true",
        help="Report invariants without a theorem binding but do not fail on them.",
    )
    parser.add_argument(
        "--elaborate-sketches",
        action="store_true",
        help="Also have Lean elaborate every formal_sketch as a Prop (needs closed sketches).",
    )
    args = parser.parse_args(argv)

    conn = rebuild_db(":memory:", data_dir=args.data_dir)
    try:
        missing_bindings = check_canonical_coverage(conn)
        missing_theorems = check_theorem_coverage(conn)
        checked = generate_bindings_check(
            conn, args.out, elaborate_sketches=args.elaborate_sketches
        )
    finally:
        conn.close()

    failed = bool(missing_bindings) or (bool(missing_theorems) and not args.allow_missing_theorems)
    print(
        json.dumps(
            {
                "status": "failed" if failed else "ok",
                "checked": checked,
                "out": str(args.out),
                "missing_bindings": missing_bindings,
                "missing_theorems": missing_theorems,
            },
            indent=2,
        )
    )
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
