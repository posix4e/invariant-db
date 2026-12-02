"""Tests for multi-language predicate extractors, scope filtering and license stripping."""

import textwrap

from invariant_miner.extractors import (
    extract_predicates_from_text,
    is_boilerplate_predicate,
    is_unit_test_path,
)
from invariant_miner.lexing import is_balanced
from invariant_miner.normalizer import abstract_identifiers, is_abstracted_shape


def _extract(text: str, path: str, **kwargs):  # type: ignore[no-untyped-def]
    return extract_predicates_from_text(
        textwrap.dedent(text), repo_id="r", rel_path=path, commit_sha="a" * 40, **kwargs
    )


def test_boilerplate_and_unit_test_filters() -> None:
    """Trivial null/truthiness checks and test, sample and tooling paths are filtered."""
    assert is_boilerplate_predicate("x != null") is True
    assert is_boilerplate_predicate("sender != address(0)") is True
    assert is_boilerplate_predicate('session_id == ""') is True
    assert is_boilerplate_predicate("result.is_ok()") is True
    assert is_boilerplate_predicate("conn->issuer_id") is True
    assert is_boilerplate_predicate("exists") is True
    assert is_boilerplate_predicate("balance >= amount") is False
    assert is_boilerplate_predicate("hasRole(ADMIN, msg.sender)") is False

    assert is_unit_test_path("tests/test_ledger.py") is True
    assert is_unit_test_path("src/clients/node/src/conformance_test.ts") is True
    assert is_unit_test_path("src/clients/rust/samples/basic/main.rs") is True
    assert is_unit_test_path("src/main/java/FooTest.java") is True
    assert is_unit_test_path("test/Token.t.sol") is True
    assert is_unit_test_path("scripts/release.mjs") is True
    assert is_unit_test_path("src/foo.spec.ts") is True
    assert is_unit_test_path("src/ledger.rs") is False
    assert is_unit_test_path("src/contest.py") is False


def test_extractors_across_languages_and_copyleft_stripping() -> None:
    """Extractors handle SQL, Solidity, TLA+ and Hypothesis, and strip non-permissive text."""
    sql = """
    CREATE TABLE bookings (
        id INT PRIMARY KEY,
        seats INT CHECK (seats > 0 AND seats <= capacity),
        EXCLUDE USING gist (room_id WITH =, during WITH &&)
    );
    """
    sql_preds = _extract(sql, "migrations/001.sql")
    assert len(sql_preds) == 2
    assert all(p.source_kind == "sql_constraint" for p in sql_preds)
    assert "seats" in sql_preds[0].variable_names
    assert sql_preds[1].normalized_expr.endswith("during WITH &&)")

    sol = """
    contract T { function transfer(address to, uint256 amount) external {
        require(balances[msg.sender] >= amount, "insufficient");
        require(to != address(0));
    } }
    """
    sol_preds = _extract(sol, "contracts/Token.sol", is_permissive=False)
    # address(0) boilerplate dropped; balances >= amount kept with all upstream text stripped
    assert len(sol_preds) == 1
    assert sol_preds[0].raw_expression is None
    assert sol_preds[0].context_snippet is None
    assert sol_preds[0].normalized_expr == "v1[msg.sender] >= v2"
    assert is_abstracted_shape(sol_preds[0].normalized_expr)
    assert sol_preds[0].commit_sha == "a" * 40
    assert sol_preds[0].variable_names == sorted(sol_preds[0].variable_names)
    assert "balances" in sol_preds[0].variable_names

    tla_preds = _extract("TypeOK == \\A a \\in Accounts : balance[a] >= 0\n", "specs/Ledger.tla")
    assert len(tla_preds) == 1
    assert tla_preds[0].source_kind == "formal_spec"

    py_prop = """
    from hypothesis import given, strategies as st

    @given(st.integers(min_value=1))
    def test_conservation(amount):
        assert total_before == total_after
    """
    py_preds = _extract(py_prop, "tests/test_props.py")
    assert [p.source_kind for p in py_preds] == ["property_test"]
    assert py_preds[0].raw_expression == "assert total_before == total_after"


def test_no_declaration_lines_are_captured() -> None:
    """Decorators, macro headers and function headers are never stored as predicates."""
    py = """
    @given(st.integers())
    def test_p(x):
        y = x + 1
    """
    assert _extract(py, "tests/test_p.py") == []
    ts = "fc.assert(fc.property(fc.integer(), (n) => { const m = n + 1; }));\n"
    assert _extract(ts, "test/a.spec.ts") == []
    sol = "contract T { function invariant_supply() public view { uint x = 1; } }\n"
    assert _extract(sol, "test/T.t.sol") == []
    cvl = "rule transferIntegrity(env e) {\n    uint256 before = balanceOf(e.msg.sender);\n}\n"
    assert _extract(cvl, "specs/T.spec") == []


def test_assertion_relation_is_preserved_and_messages_dropped() -> None:
    """Equality macros keep their relation; multi-line calls are whole; messages are dropped."""
    rust = """
    fn settle(total_before: u64, total_after: u64, fee: u64, owner: Key) {
        assert_eq!(total_before,
                   total_after + fee, "conservation {}", fee);
        debug_assert_ne!(owner, Key::default());
        assert!(xs.len() <= cap && c != '(',
                "s) {}", z);
        require_gte!(vault.amount, amount, MyErr::Low);
    }
    """
    preds = _extract(rust, "src/lib.rs")
    by_raw = {p.raw_expression: p for p in preds}
    assert by_raw["assert_eq!(total_before, total_after + fee)"].normalized_expr == (
        "total_before == total_after + fee"
    )
    assert by_raw["debug_assert_ne!(owner, Key::default())"].normalized_expr == (
        "owner != Key::default()"
    )
    assert "assert!(xs.len() <= cap && c != '(')" in by_raw
    assert by_raw["require_gte!(vault.amount, amount)"].normalized_expr == "vault.amount >= amount"
    assert by_raw["assert_eq!(total_before, total_after + fee)"].line_start == 3
    assert by_raw["assert_eq!(total_before, total_after + fee)"].line_end == 4
    assert all(is_balanced(p.normalized_expr) for p in preds)

    ts = "export function f(a: number, b: number) { assert.strictEqual(a, b, 'same'); }\n"
    (pred,) = _extract(ts, "src/a.ts")
    assert pred.normalized_expr == "a == b"


def test_unit_test_scopes_are_excluded_but_property_tests_kept() -> None:
    """Inline test modules, test functions and test blocks are skipped; PBT bodies are kept."""
    rust = """
    fn guard(a: u64, b: u64) { assert!(a <= b); }
    #[cfg(test)]
    mod tests {
        #[test]
        fn unit() { assert_eq!(compute(1), 2); }
        proptest! {
            #[test]
            fn prop(x in 0u32..9, y in 0u32..9) { prop_assert!(x + y >= x); }
        }
    }
    """
    kinds = {p.raw_expression: p.source_kind for p in _extract(rust, "src/lib.rs")}
    assert kinds == {
        "assert!(a <= b)": "runtime_guard",
        "prop_assert!(x + y >= x)": "property_test",
    }

    ts = """
    describe("x", () => {
      it("unit", () => { assert.strictEqual(sum(1, 2), 3); });
      it("prop", () => {
        fc.assert(fc.property(fc.integer(), fc.integer(), (n, m) => {
          expect(add(n, m)).toBe(add(m, n));
          return decode(encode(n)) === n;
        }));
      });
    });
    """
    preds = _extract(ts, "src/a.ts")
    assert sorted(p.normalized_expr for p in preds) == [
        "add(n, m) == add(m, n)",
        "decode(encode(n)) == n",
    ]
    assert {p.source_kind for p in preds} == {"property_test"}

    zig = 'fn f(a: u32) void { assert(a > 0); }\ntest "t" { assert(1 == 1); }\n'
    assert [p.raw_expression for p in _extract(zig, "src/a.zig")] == ["assert(a > 0)"]

    java = """
    class A {
      @Test void t() { assert total == 3; }
      void f(int count, int capacity) { if (count > capacity) { throw new IllegalStateException(); } }
    }
    """
    assert [p.normalized_expr for p in _extract(java, "src/main/java/A.java")] == [
        "not (count > capacity)"
    ]
    # guards in test, sample and tooling paths are dropped altogether
    assert _extract("fn f(a: u8, b: u8) { assert!(a < b); }", "tests/it.rs") == []
    assert _extract("fn f(a: u8, b: u8) { assert!(a < b); }", "samples/basic/main.rs") == []


def test_early_exit_guards_are_recorded_as_negated_conditions() -> None:
    """`if cond <exit>` guards across languages become `not (cond)`; error plumbing is skipped."""
    go = """
    package p
    func F(a, max int) error {
    	if a < 0 || a > max {
    		return fmt.Errorf("out of range %d", a)
    	}
    	if err := g(); err != nil {
    		return err
    	}
    	if x == nil {
    		return errors.New("nil")
    	}
    	if epoch < s.lastEpoch {
    		panic("epoch regressed")
    	}
    	return nil
    }
    """
    assert [p.normalized_expr for p in _extract(go, "pkg/a.go")] == [
        "not (a < <NUM> or a > max)",
        "not (epoch < s.lastEpoch)",
    ]

    rust = (
        "fn f(amount: u64, bal: u64) -> R { if amount > bal { return Err(E::Low.into()); } Ok(()) }"
    )
    assert [p.normalized_expr for p in _extract(rust, "src/a.rs")] == ["not (amount > bal)"]

    py = """
    def f(a, b):
        if a < 0 or a > b:
            raise ValueError("bad")
        if not isinstance(a, int):
            raise TypeError("t")
    """
    assert [p.raw_expression for p in _extract(py, "pkg/m.py")] == ["if a < 0 or a > b: raise"]

    sol = """
    contract C { function f(uint a, address to) external {
        if (a > max) revert TooBig(a);
        if (to == address(0)) revert Zero();
    } }
    """
    assert [p.normalized_expr for p in _extract(sol, "src/C.sol")] == ["not (a > max)"]


def test_specification_clauses_are_whole_and_balanced() -> None:
    """Dafny, Verus, TLA+, CVL and SQL captures run to their real end, across lines."""
    dafny = """
    method M(a: array<int>, s: set<int>) returns (r: int)
      requires s != {} && forall x :: x in s ==> x >= 0
      ensures forall i {:trigger a[i]} :: 0 <= i < a.Length ==>
                a[i] <= r
      decreases a.Length
    { }
    lemma L() requires P() ensures false
    """
    assert [p.raw_expression for p in _extract(dafny, "src/M.dfy")] == [
        "requires s != {} && forall x :: x in s ==> x >= 0",
        "ensures forall i {:trigger a[i]} :: 0 <= i < a.Length ==> a[i] <= r",
    ]

    verus = """
    verus! {
    fn f(s: Seq<int>, o: Option<u8>) -> (res: u8)
        requires
            forall|i: int, j: int| 0 <= i < j < s.len() ==> s[i] <= s[j],
            s.len() > 0,
        ensures
            res == (match o { Some(x) => x, None => 0u8 }),
    {
        0
    }
    }
    """
    assert [p.raw_expression for p in _extract(verus, "src/v.rs")] == [
        "requires forall|i: int, j: int| 0 <= i < j < s.len() ==> s[i] <= s[j]",
        "requires s.len() > 0",
        "ensures res == (match o { Some(x) => x, None => 0u8 })",
    ]

    tla = """
    ---- MODULE M ----
    TypeOK == /\\ pc \\in [Proc -> {"a", "b"}]   \\* comment
              /\\ votes \\in SUBSET Node
    Inv == TypeOK
    Init == pc = [p \\in Proc |-> "a"]
    ====
    """
    (pred,) = _extract(tla, "specs/M.tla")
    assert (
        pred.raw_expression
        == 'TypeOK == /\\ pc \\in [Proc -> {"a", "b"}] /\\ votes \\in SUBSET Node'
    )
    assert (pred.line_start, pred.line_end) == (3, 4)

    cvl = """
    invariant totalIsSumBalances()
        totalSupply() == sumBalances
        { preserved { require true; } }
    rule transferIntegrity(env e, address to, uint256 amt) {
        uint256 before = balanceOf(to);
        transfer(e, to, amt);
        assert balanceOf(to) == before + amt, "inc";
    }
    """
    assert [p.normalized_expr for p in _extract(cvl, "specs/T.spec")] == [
        "invariant totalIsSumBalances: totalSupply() == sumBalances",
        "rule transferIntegrity: assert balanceOf(to) == before + amt",
    ]

    sql = """
    CREATE TABLE t (name TEXT CHECK (length(name) > 0 AND (a OR b)), -- CHECK (ignored)
      CONSTRAINT fk FOREIGN KEY (client_id, nid) REFERENCES public.client(id, nid)
        ON DELETE CASCADE);
    """
    assert [p.raw_expression for p in _extract(sql, "db/schema.sql")] == [
        "CHECK (length(name) > 0 AND (a OR b))",
        "FOREIGN KEY (client_id, nid) REFERENCES public.client(id, nid) ON DELETE CASCADE",
    ]


def test_identifier_abstraction_keeps_shape_only() -> None:
    """Non-permissive rows keep operators and structure but none of the upstream names."""
    shape = abstract_identifiers("reserveCache.currLiquidityRate <= maxRate and not paused")
    assert shape == "v1.v2 <= v3 and not v4"
    assert is_abstracted_shape(shape)
    assert not is_abstracted_shape("reserveCache.currLiquidityRate <= maxRate")
    go = "package p\nfunc F(quota, used int) error {\n\tif used > quota {\n\t\treturn ErrOver\n\t}\n\treturn nil\n}\n"
    (pred,) = _extract(go, "pkg/q.go", is_permissive=False)
    assert pred.normalized_expr == "not (v1 > v2)"
    assert pred.raw_expression is None and pred.context_snippet is None
    assert pred.variable_names == ["quota", "used"]
