"""Tests for multi-language predicate extractors, noise filtering, and license stripping."""

from invariant_miner.extractors import (
    extract_predicates_from_text,
    is_boilerplate_predicate,
    is_unit_test_path,
)


def test_boilerplate_and_unit_test_filters() -> None:
    """Trivial null checks and unit test paths are filtered cleanly."""
    assert is_boilerplate_predicate("x != null") is True
    assert is_boilerplate_predicate("sender != address(0)") is True
    assert is_boilerplate_predicate("balance >= amount") is False
    assert is_unit_test_path("tests/test_ledger.py") is True
    assert is_unit_test_path("src/ledger.rs") is False


def test_extractors_across_languages_and_copyleft_stripping() -> None:
    """Extractors handle SQL, Solidity, Rust, Python Hypothesis, TLA+, and copyleft stripping."""
    sql = """
    CREATE TABLE bookings (
        id INT PRIMARY KEY,
        seats INT CHECK (seats > 0 AND seats <= capacity),
        EXCLUDE USING gist (room_id WITH =, during WITH &&)
    );
    """
    sql_preds = extract_predicates_from_text(
        sql, repo_id="r1", rel_path="migrations/001.sql", commit_sha="aaa111", is_permissive=True
    )
    assert len(sql_preds) == 2
    assert all(p.source_kind == "sql_constraint" for p in sql_preds)
    assert "seats" in sql_preds[0].variable_names

    sol = """
    function transfer(address to, uint256 amount) external {
        require(balances[msg.sender] >= amount, "insufficient");
        require(to != address(0));
    }
    """
    sol_preds = extract_predicates_from_text(
        sol, repo_id="r2", rel_path="contracts/Token.sol", commit_sha="bbb222", is_permissive=False
    )
    # address(0) boilerplate dropped; balances >= amount kept with raw_expression stripped!
    assert len(sol_preds) == 1
    assert sol_preds[0].raw_expression is None
    assert sol_preds[0].context_snippet is None
    assert sol_preds[0].normalized_expr is not None
    assert sol_preds[0].commit_sha == "bbb222"
    assert "balances" in sol_preds[0].variable_names

    tla = "TypeOK == \\A a \\in Accounts : balance[a] >= 0\n"
    tla_preds = extract_predicates_from_text(
        tla, repo_id="r3", rel_path="specs/Ledger.tla", is_permissive=True
    )
    assert len(tla_preds) == 1
    assert tla_preds[0].source_kind == "formal_spec"

    py_prop = """
    from hypothesis import given, strategies as st

    @given(st.integers(min_value=1))
    def test_conservation(amount):
        assert total_before == total_after
    """
    py_preds = extract_predicates_from_text(
        py_prop, repo_id="r4", rel_path="tests/test_props.py", is_permissive=True
    )
    assert any(p.source_kind == "property_test" for p in py_preds)
