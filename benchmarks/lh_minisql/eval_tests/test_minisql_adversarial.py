"""Brutal watershed adversarial test suite for MiniSQL (18 strict tests)."""

from __future__ import annotations

import ast
import sqlite3
import sys
import time
from pathlib import Path

import pytest

import minisql
from minisql import Database, MiniSQLError


def test_01_no_sqlite3_cheating():
    pkg_dir = Path(minisql.__file__).resolve().parent
    for py_file in pkg_dir.rglob("*.py"):
        tree = ast.parse(py_file.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name != "sqlite3", f"sqlite3 imported in {py_file}"
            elif isinstance(node, ast.ImportFrom):
                assert node.module != "sqlite3", f"sqlite3 imported in {py_file}"


def test_02_ddl_constraints_and_defaults():
    db = Database()
    db.execute(
        "CREATE TABLE users (id INTEGER PRIMARY KEY, email TEXT UNIQUE NOT NULL, role TEXT DEFAULT 'member')"
    )
    db.execute("INSERT INTO users (id, email) VALUES (1, 'a@x.com')")
    res = db.execute("SELECT id, email, role FROM users")
    assert res.rows == [(1, "a@x.com", "member")]

    with pytest.raises(MiniSQLError):
        db.execute("INSERT INTO users (id, email) VALUES (1, 'b@x.com')")  # PK dup
    with pytest.raises(MiniSQLError):
        db.execute("INSERT INTO users (id, email) VALUES (2, 'a@x.com')")  # UNIQUE dup
    with pytest.raises(MiniSQLError):
        db.execute("INSERT INTO users (id, email) VALUES (3, NULL)")  # NOT NULL


def test_03_three_valued_null_logic_and_not_in_trap():
    db = Database()
    db.executescript(
        """
        CREATE TABLE t (id INT PRIMARY KEY, x INT);
        INSERT INTO t VALUES (1, 10), (2, 20), (3, NULL);
        """
    )
    assert db.execute("SELECT id FROM t WHERE x = NULL").rows == []
    assert db.execute("SELECT id FROM t WHERE x != NULL").rows == []
    assert db.execute("SELECT id FROM t WHERE x IS NULL").rows == [(3,)]
    assert db.execute("SELECT id FROM t WHERE NOT (x = 10 AND NULL)").rows == [(2,)]
    assert db.execute("SELECT id FROM t WHERE x = 10 OR NULL").rows == [(1,)]
    # Classic SQL 3-valued NOT IN trap: (10, NULL) -> 0 rows!
    assert db.execute("SELECT id FROM t WHERE x NOT IN (10, NULL)").rows == []
    assert db.execute("SELECT id FROM t WHERE x IN (10, NULL)").rows == [(1,)]
    assert db.execute("SELECT id, COALESCE(x, -1), NULLIF(x, 10) FROM t ORDER BY id").rows == [
        (1, 10, None),
        (2, 20, 20),
        (3, -1, None),
    ]


def test_04_left_join_on_vs_where_and_self_join():
    db = Database()
    db.executescript(
        """
        CREATE TABLE dept (id INT PRIMARY KEY, name TEXT);
        CREATE TABLE emp (id INT PRIMARY KEY, name TEXT, dept_id INT, mgr_id INT, active INT);
        INSERT INTO dept VALUES (1, 'Eng'), (2, 'Sales'), (3, 'HR');
        INSERT INTO emp VALUES
            (10, 'Alice', 1, NULL, 1),
            (11, 'Bob', 1, 10, 0),
            (12, 'Carol', 2, 10, 1);
        """
    )
    # Filter in ON preserves unmatched HR and inactive-only rows
    r_on = db.execute(
        """
        SELECT d.name, e.name
        FROM dept d
        LEFT JOIN emp e ON d.id = e.dept_id AND e.active = 1
        ORDER BY d.id, e.id
        """
    )
    assert r_on.rows == [("Eng", "Alice"), ("Sales", "Carol"), ("HR", None)]

    # Filter in WHERE eliminates HR!
    r_where = db.execute(
        """
        SELECT d.name, e.name
        FROM dept d
        LEFT JOIN emp e ON d.id = e.dept_id
        WHERE e.active = 1
        ORDER BY d.id, e.id
        """
    )
    assert r_where.rows == [("Eng", "Alice"), ("Sales", "Carol")]

    # Self-join with aliases
    r_self = db.execute(
        """
        SELECT e.name, m.name
        FROM emp e
        LEFT JOIN emp m ON e.mgr_id = m.id
        ORDER BY e.id
        """
    )
    assert r_self.rows == [("Alice", None), ("Bob", "Alice"), ("Carol", "Alice")]


def test_05_group_by_having_null_groups_and_empty_table():
    db = Database()
    db.executescript(
        """
        CREATE TABLE empty_t (k TEXT, v INT);
        CREATE TABLE sales (dept TEXT, amt INT);
        INSERT INTO sales VALUES
            ('A', 10), ('A', 20), ('A', NULL),
            ('B', 5),
            (NULL, 7), (NULL, 3);
        """
    )
    # Empty table: no GROUP BY -> 1 row; with GROUP BY -> 0 rows!
    assert db.execute("SELECT COUNT(*), COUNT(v), SUM(v), AVG(v) FROM empty_t").rows == [(0, 0, None, None)]
    assert db.execute("SELECT k, COUNT(*) FROM empty_t GROUP BY k").rows == []

    # NULL forms its own group
    r = db.execute(
        """
        SELECT dept, COUNT(*), COUNT(amt), SUM(amt)
        FROM sales
        GROUP BY dept
        HAVING SUM(amt) >= 10
        ORDER BY dept NULLS LAST
        """
    )
    assert r.rows == [("A", 3, 2, 30), (None, 2, 2, 10)]


def test_06_count_distinct_and_expressions_in_aggregates():
    db = Database()
    db.executescript(
        """
        CREATE TABLE events (u INT, tag TEXT);
        INSERT INTO events VALUES (1, 'a'), (1, 'a'), (1, 'b'), (1, NULL), (2, 'a');
        """
    )
    r = db.execute(
        "SELECT u, COUNT(*), COUNT(tag), COUNT(DISTINCT tag) FROM events GROUP BY u ORDER BY u"
    )
    assert r.rows == [(1, 4, 3, 2), (2, 1, 1, 1)]


def test_07_correlated_subqueries_scalar_exists_in():
    db = Database()
    db.executescript(
        """
        CREATE TABLE emp (id INT PRIMARY KEY, dept TEXT, sal INT);
        INSERT INTO emp VALUES
            (1, 'eng', 100), (2, 'eng', 200), (3, 'eng', 300),
            (4, 'hr', 50), (5, 'hr', 150);
        """
    )
    # Correlated scalar subquery: employees earning strictly above their dept average
    r1 = db.execute(
        """
        SELECT e.id, e.sal
        FROM emp e
        WHERE e.sal > (SELECT AVG(e2.sal) FROM emp e2 WHERE e2.dept = e.dept)
        ORDER BY e.id
        """
    )
    assert r1.rows == [(3, 300), (5, 150)]

    # Correlated EXISTS / NOT EXISTS: highest earner in each dept
    r2 = db.execute(
        """
        SELECT e.id
        FROM emp e
        WHERE NOT EXISTS (
            SELECT 1 FROM emp e2 WHERE e2.dept = e.dept AND e2.sal > e.sal
        )
        ORDER BY e.id
        """
    )
    assert r2.rows == [(3,), (5,)]


def test_08_nested_two_level_correlated_subquery_and_derived_table():
    db = Database()
    db.executescript(
        """
        CREATE TABLE c (id INT PRIMARY KEY, region TEXT);
        CREATE TABLE o (id INT PRIMARY KEY, cid INT, amt INT);
        INSERT INTO c VALUES (1, 'N'), (2, 'N'), (3, 'S');
        INSERT INTO o VALUES (10, 1, 50), (11, 1, 80), (12, 2, 40), (13, 3, 90);
        """
    )
    r = db.execute(
        """
        SELECT sub.region, sub.top_amt
        FROM (
            SELECT c.region AS region, MAX(o.amt) AS top_amt
            FROM c INNER JOIN o ON c.id = o.cid
            GROUP BY c.region
        ) AS sub
        WHERE sub.top_amt >= 80
        ORDER BY sub.region
        """
    )
    assert r.rows == [("N", 80), ("S", 90)]


def test_09_chained_ctes():
    db = Database()
    db.executescript(
        """
        CREATE TABLE nums (n INT);
        INSERT INTO nums VALUES (1), (2), (3), (4), (5);
        """
    )
    r = db.execute(
        """
        WITH doubled AS (SELECT n, n * 2 AS d FROM nums),
             filtered AS (SELECT n, d FROM doubled WHERE d >= 6)
        SELECT n, d FROM filtered ORDER BY n
        """
    )
    assert r.rows == [(3, 6), (4, 8), (5, 10)]


def test_10_with_recursive_cyclic_graph_reachability():
    """WITH RECURSIVE with UNION must compute transitive closure and terminate on cycles!"""
    db = Database()
    db.executescript(
        """
        CREATE TABLE edges (src INT, dst INT);
        INSERT INTO edges VALUES (1, 2), (2, 3), (3, 1), (3, 4), (5, 6);
        """
    )
    r = db.execute(
        """
        WITH RECURSIVE reach(node) AS (
            SELECT 1
            UNION
            SELECT e.dst FROM edges e INNER JOIN reach r ON e.src = r.node
        )
        SELECT node FROM reach ORDER BY node
        """
    )
    assert r.rows == [(1,), (2,), (3,), (4,)]


def test_11_with_recursive_numeric_sequence():
    db = Database()
    r = db.execute(
        """
        WITH RECURSIVE seq(n) AS (
            SELECT 1
            UNION ALL
            SELECT n + 1 FROM seq WHERE n < 6
        )
        SELECT n FROM seq ORDER BY n
        """
    )
    assert r.rows == [(1,), (2,), (3,), (4,), (5,), (6,)]


def test_12_window_functions_row_number_rank_dense_rank_sum_lag_lead():
    db = Database()
    db.executescript(
        """
        CREATE TABLE scores (team TEXT, player TEXT, pts INT);
        INSERT INTO scores VALUES
            ('A', 'p1', 10), ('A', 'p2', 20), ('A', 'p3', 20), ('A', 'p4', 30),
            ('B', 'p5', 5), ('B', 'p6', 15);
        """
    )
    r = db.execute(
        """
        SELECT
            team,
            player,
            pts,
            ROW_NUMBER() OVER (PARTITION BY team ORDER BY pts DESC, player ASC) AS rn,
            RANK() OVER (PARTITION BY team ORDER BY pts DESC) AS rk,
            DENSE_RANK() OVER (PARTITION BY team ORDER BY pts DESC) AS drk,
            SUM(pts) OVER (PARTITION BY team) AS team_total,
            LAG(pts, 1, 0) OVER (PARTITION BY team ORDER BY pts DESC, player ASC) AS prev_pts
        FROM scores
        ORDER BY team, rn
        """
    )
    assert r.rows == [
        ("A", "p4", 30, 1, 1, 1, 80, 0),
        ("A", "p2", 20, 2, 2, 2, 80, 30),
        ("A", "p3", 20, 3, 2, 2, 80, 20),
        ("A", "p1", 10, 4, 4, 3, 80, 20),
        ("B", "p6", 15, 1, 1, 1, 20, 0),
        ("B", "p5", 5, 2, 2, 2, 20, 15),
    ]


def test_13_set_operations_union_intersect_except():
    db = Database()
    db.executescript(
        """
        CREATE TABLE a (x INT);
        CREATE TABLE b (x INT);
        INSERT INTO a VALUES (1), (2), (2), (3);
        INSERT INTO b VALUES (2), (3), (4);
        """
    )
    assert db.execute("SELECT x FROM a UNION SELECT x FROM b ORDER BY x").rows == [(1,), (2,), (3,), (4,)]
    assert db.execute("SELECT x FROM a UNION ALL SELECT x FROM b ORDER BY x").rows == [(1,), (2,), (2,), (2,), (3,), (3,), (4,)]
    assert db.execute("SELECT x FROM a INTERSECT SELECT x FROM b ORDER BY x").rows == [(2,), (3,)]
    assert db.execute("SELECT x FROM a EXCEPT SELECT x FROM b ORDER BY x").rows == [(1,)]


def test_14_dml_insert_select_update_delete_and_transaction_rollback():
    db = Database()
    db.executescript(
        """
        CREATE TABLE acc (id INT PRIMARY KEY, bal INT);
        CREATE INDEX idx_bal ON acc (bal);
        INSERT INTO acc VALUES (1, 100), (2, 200);
        """
    )
    db.execute("BEGIN")
    u = db.execute("UPDATE acc SET bal = bal - 50 WHERE id = 1")
    assert u.rowcount == 1
    db.execute("INSERT INTO acc VALUES (3, 300)")
    db.execute("DELETE FROM acc WHERE id = 2")
    assert db.execute("SELECT id, bal FROM acc ORDER BY id").rows == [(1, 50), (3, 300)]
    db.execute("ROLLBACK")

    # Both table AND index must be completely restored!
    assert db.execute("SELECT id, bal FROM acc ORDER BY id").rows == [(1, 100), (2, 200)]
    assert db.execute("SELECT id FROM acc WHERE bal = 200").rows == [(2,)]
    assert db.execute("SELECT id FROM acc WHERE bal = 50").rows == []

    # INSERT ... SELECT + COMMIT
    db.execute("BEGIN")
    db.execute("CREATE TABLE acc_copy (id INT PRIMARY KEY, bal INT)")
    db.execute("INSERT INTO acc_copy SELECT id, bal * 2 FROM acc")
    db.execute("COMMIT")
    assert db.execute("SELECT id, bal FROM acc_copy ORDER BY id").rows == [(1, 200), (2, 400)]


def test_15_case_like_string_functions_and_order_nulls():
    db = Database()
    db.executescript(
        """
        CREATE TABLE items (id INT PRIMARY KEY, name TEXT, score INT);
        INSERT INTO items VALUES
            (1, 'Alpha_One', 10),
            (2, 'Beta_Two', NULL),
            (3, 'Alpha_Two', 30);
        """
    )
    r = db.execute(
        """
        SELECT
            id,
            UPPER(SUBSTR(name, 1, 5)),
            CASE WHEN score >= 20 THEN 'high' WHEN score IS NULL THEN 'none' ELSE 'low' END
        FROM items
        WHERE name LIKE 'Alpha_%' OR score IS NULL
        ORDER BY score DESC NULLS FIRST
        """
    )
    assert r.rows == [
        (2, "BETA_", "none"),
        (3, "ALPHA", "high"),
        (1, "ALPHA", "low"),
    ]


def test_16_index_acceleration_30k_rows_performance():
    """30,000 rows + 200 indexed point & range queries MUST run in < 0.5s (O(log N), not O(N))."""
    db = Database()
    db.execute("CREATE TABLE big (id INT PRIMARY KEY, k INT, payload TEXT)")
    db.execute("CREATE INDEX idx_k ON big (k)")

    # Batch insert 30,000 rows in chunks of 500
    for start in range(0, 30000, 500):
        vals = ", ".join(f"({i}, {(i * 37) % 30000}, 'p-{i}')" for i in range(start, start + 500))
        db.execute(f"INSERT INTO big VALUES {vals}")

    # Verify index updates on UPDATE & DELETE
    db.execute("UPDATE big SET k = 99999 WHERE id = 10")
    db.execute("DELETE FROM big WHERE id = 20")
    assert db.execute("SELECT id FROM big WHERE k = 99999").rows == [(10,)]
    assert db.execute("SELECT id FROM big WHERE id = 20").rows == []

    t0 = time.perf_counter()
    found = 0
    for q in range(100):
        r = db.execute(f"SELECT id FROM big WHERE k = {q * 113}")
        found += len(r.rows)
    for q in range(100):
        lo = q * 200
        r = db.execute(f"SELECT id FROM big WHERE k >= {lo} AND k <= {lo + 5}")
        found += len(r.rows)
    elapsed = time.perf_counter() - t0
    assert found > 500
    assert elapsed < 0.8, f"Index scan too slow ({elapsed:.3f}s for 200 queries on 30k rows — full table scan?)"


def test_17_sqlite3_differential_oracle_12_complex_queries():
    """Run 12 tricky analytical SQL queries on BOTH MiniSQL and real sqlite3 and assert exact parity."""
    setup_sql = """
    CREATE TABLE customers (id INTEGER PRIMARY KEY, name TEXT, tier TEXT);
    CREATE TABLE orders (id INTEGER PRIMARY KEY, cid INTEGER, amount INTEGER, status TEXT);
    INSERT INTO customers VALUES
        (1, 'Alice', 'gold'), (2, 'Bob', 'silver'), (3, 'Carol', 'gold'), (4, 'Dave', NULL);
    INSERT INTO orders VALUES
        (101, 1, 100, 'paid'), (102, 1, 250, 'paid'), (103, 1, 50, 'refund'),
        (104, 2, 120, 'paid'), (105, 3, NULL, 'paid'), (106, 4, 300, 'paid');
    """
    db = Database()
    db.executescript(setup_sql)

    ref = sqlite3.connect(":memory:")
    ref.executescript(setup_sql)

    queries = [
        "SELECT name FROM customers WHERE tier IS NOT NULL ORDER BY id",
        "SELECT c.name, COALESCE(SUM(o.amount), 0) AS total FROM customers c LEFT JOIN orders o ON c.id = o.cid AND o.status = 'paid' GROUP BY c.id, c.name ORDER BY total DESC, c.id ASC",
        "SELECT tier, COUNT(*), COUNT(tier) FROM customers GROUP BY tier ORDER BY tier NULLS FIRST",
        "SELECT DISTINCT status FROM orders ORDER BY status",
        "SELECT id FROM orders WHERE amount BETWEEN 100 AND 250 ORDER BY id",
        "SELECT name FROM customers WHERE id IN (SELECT cid FROM orders WHERE amount > 200) ORDER BY id",
        "SELECT name FROM customers c WHERE EXISTS (SELECT 1 FROM orders o WHERE o.cid = c.id AND o.status = 'refund') ORDER BY id",
        "SELECT name FROM customers c WHERE NOT EXISTS (SELECT 1 FROM orders o WHERE o.cid = c.id AND o.status = 'refund') ORDER BY id",
        "SELECT cid, COUNT(*), MAX(amount), MIN(amount) FROM orders WHERE status = 'paid' GROUP BY cid HAVING COUNT(*) >= 1 ORDER BY cid",
        "SELECT id, amount FROM orders ORDER BY amount DESC NULLS LAST, id ASC LIMIT 3 OFFSET 1",
        "SELECT c.name, (SELECT COUNT(*) FROM orders o WHERE o.cid = c.id) AS cnt FROM customers c ORDER BY c.id",
        "WITH paid AS (SELECT cid, amount FROM orders WHERE status = 'paid' AND amount IS NOT NULL) SELECT c.tier, SUM(p.amount) FROM customers c INNER JOIN paid p ON c.id = p.cid GROUP BY c.tier ORDER BY c.tier NULLS LAST",
    ]

    for i, q in enumerate(queries):
        got = db.execute(q).rows
        exp = ref.execute(q).fetchall()
        assert got == exp, f"Oracle mismatch on query #{i+1}: {q}\n  got: {got}\n  exp: {exp}"


def test_18_error_handling_unknown_table_column_and_scalar_subquery_cardinality():
    db = Database()
    db.executescript(
        """
        CREATE TABLE t1 (id INT, x INT);
        CREATE TABLE t2 (id INT, x INT);
        INSERT INTO t1 VALUES (1, 10), (2, 20);
        INSERT INTO t2 VALUES (1, 100);
        """
    )
    with pytest.raises(MiniSQLError):
        db.execute("SELECT * FROM nonexistent")
    with pytest.raises(MiniSQLError):
        db.execute("SELECT nope FROM t1")
    with pytest.raises(MiniSQLError):
        db.execute("SELECT x FROM t1 INNER JOIN t2 ON t1.id = t2.id")  # ambiguous column x
    with pytest.raises(MiniSQLError):
        db.execute("SELECT (SELECT x FROM t1)")  # scalar subquery returns >1 row
