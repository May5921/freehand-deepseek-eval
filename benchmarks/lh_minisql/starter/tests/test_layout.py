"""Smoke test verifying MiniSQL starter exports."""

from minisql import Database, MiniSQLError, QueryResult


def test_minisql_layout():
    db = Database()
    assert isinstance(db, Database)
    assert issubclass(MiniSQLError, Exception)
    qr = QueryResult(columns=["a"], rows=[(1,)], rowcount=1)
    assert qr.columns == ["a"] and qr.rows == [(1,)]
