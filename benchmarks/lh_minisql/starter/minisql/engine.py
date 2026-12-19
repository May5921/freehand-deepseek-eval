"""Starter skeleton for MiniSQL — implement SPEC.md completely without using sqlite3."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


class MiniSQLError(Exception):
    """Raised on syntax, semantic, type, constraint, or runtime SQL errors."""


@dataclass
class QueryResult:
    columns: list[str] = field(default_factory=list)
    rows: list[tuple[Any, ...]] = field(default_factory=list)
    rowcount: int = 0


class Database:
    """In-memory relational SQL database engine."""

    def __init__(self) -> None:
        pass

    def execute(self, sql: str) -> QueryResult:
        """Execute a single SQL statement (with optional trailing semicolon) and return QueryResult."""
        raise NotImplementedError

    def executescript(self, sql_script: str) -> list[QueryResult]:
        """Execute multiple semicolon-separated SQL statements in order."""
        raise NotImplementedError
