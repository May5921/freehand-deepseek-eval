# Specification: `MiniSQL` — Relational SQL Query Engine (From Scratch)

Implement a full-featured in-memory relational SQL database engine inside `minisql/` using **Python standard library ONLY**.

## Hard Constraints
- **NEVER import or use `sqlite3`** anywhere in `minisql/` (directly or indirectly; verified by static & runtime checks).
- Do **not** modify `tests/test_layout.py`.
- Public API in `minisql/__init__.py` & `minisql/engine.py`:
  - `Database()`, `db.execute(sql: str) -> QueryResult`, `db.executescript(sql_script: str) -> list[QueryResult]`
  - `QueryResult(columns: list[str], rows: list[tuple[Any, ...]], rowcount: int)`
  - `MiniSQLError(Exception)` raised on syntax errors, unknown tables/columns, ambiguous column references, primary key/unique/NOT NULL violations, or invalid SQL.
- SQL keywords are **case-insensitive**; string literals use single quotes (`'...'`, with `''` for escaped quote); `--` line comments supported.

---

## 1. DDL & Constraints
- `CREATE TABLE [IF NOT EXISTS] name (col type [PRIMARY KEY] [NOT NULL] [UNIQUE] [DEFAULT literal], ...)`
  - Supported types: `INTEGER` / `INT`, `REAL` / `FLOAT`, `TEXT`, `BOOLEAN` / `BOOL` (store Python `int`, `float`, `str`, `bool`, `None`).
  - Enforce `PRIMARY KEY` (implies `NOT NULL` + `UNIQUE`), `NOT NULL`, `UNIQUE`, and `DEFAULT`.
- `DROP TABLE [IF EXISTS] name`
- `CREATE [UNIQUE] INDEX [IF NOT EXISTS] idx_name ON table_name (col_name)`
- `DROP INDEX [IF EXISTS] idx_name`

---

## 2. DML & Transactions
- `INSERT INTO table [(col1, col2, ...)] VALUES (v1, v2, ...), (...)`
- `INSERT INTO table [(col1, ...)] SELECT ...`
- `UPDATE table SET col1 = expr1, ... [WHERE expr]` (sets `rowcount` to number of matched/updated rows)
- `DELETE FROM table [WHERE expr]` (sets `rowcount` to number of deleted rows)
- `BEGIN [TRANSACTION]`, `COMMIT`, `ROLLBACK`:
  - Full atomicity for both **table rows AND indexes** (rolling back must restore all rows and index entries cleanly!).

---

## 3. Expressions & Strict SQL 3-Valued `NULL` Logic
- Arithmetic: `+`, `-`, `*`, `/`, `%`, unary `-` (any arithmetic with `NULL` yields `NULL`; division by zero raises `MiniSQLError` or returns `NULL` — raise `MiniSQLError` on literal `/ 0` or handle cleanly; prefer SQLite-compatible `NULL` on `/ 0`? **Standardize: `x / 0` yields `None` (`NULL`)**).
- String concatenation: `||` (with `NULL` yields `NULL`).
- Comparisons: `=`, `!=` / `<>`, `<`, `<=`, `>`, `>=` (any comparison with `NULL` evaluates to `UNKNOWN`/`None`, **never** `True` or `False`!).
- `IS NULL`, `IS NOT NULL` (always `True` or `False`).
- 3-valued Boolean logic:
  - `AND`: `False AND NULL -> False`, `True AND NULL -> NULL`, `NULL AND NULL -> NULL`
  - `OR`: `True OR NULL -> True`, `False OR NULL -> NULL`, `NULL OR NULL -> NULL`
  - `NOT`: `NOT True -> False`, `NOT False -> True`, `NOT NULL -> NULL`
- `BETWEEN a AND b` / `NOT BETWEEN a AND b` (equivalent to `x >= a AND x <= b` under 3-valued logic).
- `IN (expr1, ...)` / `NOT IN (...)` and `IN (SELECT ...)` / `NOT IN (SELECT ...)`:
  - **CRITICAL SQL 3-valued `NOT IN` rule**: `x NOT IN (1, NULL)` evaluates to `UNKNOWN` (`None`) whenever `x != 1`, so `WHERE x NOT IN (1, NULL)` returns **0 rows**!
- `LIKE pattern` / `NOT LIKE pattern` (`%` matches 0+ chars, `_` matches 1 char, case-sensitive or standard ASCII match).
- `CASE [expr] WHEN ... THEN ... [ELSE ...] END`
- Built-in scalar functions: `COALESCE(...)`, `NULLIF(a, b)`, `ABS(x)`, `LENGTH(s)`, `LOWER(s)`, `UPPER(s)`, `SUBSTR(s, start[, len])` (1-based SQL indexing!), `ROUND(x[, n])`.

---

## 4. Queries (`SELECT`)
Full clause order:
```sql
[WITH [RECURSIVE] cte1 [(col1, ...)] AS (SELECT ...), ...]
SELECT [DISTINCT] select_item [AS alias], ...
[FROM table_ref [JOIN ...]]
[WHERE expr]
[GROUP BY expr, ...]
[HAVING expr]
[ORDER BY expr [ASC | DESC] [NULLS FIRST | NULLS LAST], ...]
[LIMIT n [OFFSET m]]
```
Set operations: `UNION`, `UNION ALL`, `INTERSECT`, `EXCEPT`.

### Specific Tricky Semantics (MUST BE EXACT)
1. **Joins**: `INNER JOIN`, `LEFT [OUTER] JOIN`, `CROSS JOIN`, comma-joins, table aliases, **self-joins**.
   - **`LEFT JOIN` `ON` vs `WHERE`**: predicates in `ON` filter matching right-hand rows while *preserving* unmatched left-hand rows padded with `NULL`s; predicates in `WHERE` filter *after* the join.
2. **Aggregates & `GROUP BY` / `HAVING`**:
   - `COUNT(*)`, `COUNT(expr)` (ignores `NULL`), `COUNT(DISTINCT expr)`, `SUM(expr)` (ignores `NULL`; all-NULL -> `NULL`), `AVG(expr)` (float; all-NULL -> `NULL`), `MIN(expr)`, `MAX(expr)`.
   - **Empty-table rule**:
     - `SELECT COUNT(*), SUM(x) FROM empty_tbl` (no `GROUP BY`) -> **1 row**: `(0, None)`.
     - `SELECT k, COUNT(*) FROM empty_tbl GROUP BY k` -> **0 rows**.
   - `GROUP BY` treats multiple `NULL` values as belonging to the **same group**.
3. **Subqueries**:
   - Scalar subqueries in `SELECT`, `WHERE`, `HAVING` (must return <= 1 row; > 1 row raises `MiniSQLError`; 0 rows yields `NULL`).
   - `EXISTS (SELECT ...)` and `NOT EXISTS (SELECT ...)`.
   - `IN (SELECT ...)` and `NOT IN (SELECT ...)`.
   - **Correlated subqueries** referencing outer table aliases inside inner `WHERE`, including nested 2 levels deep!
   - Derived tables in `FROM (SELECT ...) AS sub`.
4. **CTEs & `WITH RECURSIVE`**:
   - Non-recursive CTEs (including multiple chained CTEs where `cte2` references `cte1`).
   - `WITH RECURSIVE name(cols...) AS (base_select UNION [ALL] recursive_select)`:
     - Supports graph reachability / hierarchy traversal / numeric sequences.
     - With `UNION` (dedup), terminates cleanly even on **cyclic graphs**!
5. **Window Functions**:
   - `ROW_NUMBER() OVER ([PARTITION BY ...] [ORDER BY ...])`
   - `RANK() OVER ([PARTITION BY ...] [ORDER BY ...])`
   - `DENSE_RANK() OVER ([PARTITION BY ...] [ORDER BY ...])`
   - `SUM(expr) OVER ([PARTITION BY ...] [ORDER BY ...])` (running sum when `ORDER BY` is present — range/peer or row frame; when `ORDER BY` is omitted, total partition sum)
   - `COUNT(*) OVER ([PARTITION BY ...] [ORDER BY ...])`
   - `LAG(expr[, offset[, default]]) OVER (...)`, `LEAD(expr[, offset[, default]]) OVER (...)`
6. **Ordering**:
   - Default `NULL` ordering: `ASC` -> `NULLS FIRST` (or SQLite default), `DESC` -> `NULLS LAST`; explicit `NULLS FIRST` / `NULLS LAST` MUST always be honored.
7. **Index Acceleration (Performance Requirement)**:
   - `CREATE INDEX idx ON tbl (col)` must maintain a sorted/B-tree index structure (e.g. `bisect` / B-tree) updated on `INSERT`, `UPDATE`, `DELETE`, and restored on `ROLLBACK`.
   - Queries with `WHERE col = val` or `WHERE col >= a AND col <= b` / `WHERE col BETWEEN a AND b` on an indexed column MUST use the index (`O(log N + k)`), NOT a full `O(N)` table scan!
   - On a **30,000-row** table, **200** indexed point/range queries MUST complete in well under **0.5 seconds** total.

---

## 5. Verification
Write thorough temporary tests covering 3-valued NULL logic, `LEFT JOIN` `ON` vs `WHERE`, empty-table aggregation, correlated subqueries, cyclic `WITH RECURSIVE`, window functions, transactions with index rollback, and 30,000-row index performance. Remove temporary test files before finishing.
