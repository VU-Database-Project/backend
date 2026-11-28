import sqlite3
import time
from datetime import date, datetime, time as datetime_time
from decimal import Decimal
from typing import Any

from database import DATABASE_ERRORS, get_connection, is_postgres


MAX_QUERY_LENGTH = 10_000
MAX_RESULT_ROWS = 500
QUERY_TIMEOUT_SECONDS = 1.0
_SAFE_FUNCTIONS = {
    "abs",
    "avg",
    "coalesce",
    "count",
    "date",
    "datetime",
    "dense_rank",
    "first_value",
    "glob",
    "group_concat",
    "ifnull",
    "iif",
    "instr",
    "lag",
    "last_value",
    "length",
    "like",
    "lower",
    "ltrim",
    "max",
    "min",
    "nullif",
    "nth_value",
    "ntile",
    "percent_rank",
    "replace",
    "rank",
    "round",
    "row_number",
    "rtrim",
    "strftime",
    "substr",
    "sum",
    "time",
    "total",
    "trim",
    "typeof",
    "unixepoch",
    "upper",
}
_ALLOWED_ACTIONS = {
    sqlite3.SQLITE_SELECT,
    sqlite3.SQLITE_READ,
    sqlite3.SQLITE_FUNCTION,
}
if hasattr(sqlite3, "SQLITE_RECURSIVE"):
    _ALLOWED_ACTIONS.add(sqlite3.SQLITE_RECURSIVE)


def sql_authorizer(action: int, arg1: str | None, arg2: str | None, database: str | None, source: str | None) -> int:
    """Permit reads from any user table/view in main while blocking sqlite_* system tables and unsafe functions."""
    if action == sqlite3.SQLITE_READ:
        relation = (arg1 or "").casefold()
        if relation.startswith("sqlite_"):
            return sqlite3.SQLITE_DENY
        if database not in (None, "main"):
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    if action == sqlite3.SQLITE_FUNCTION:
        # SQLite reports the function name in arg2 for SQLITE_FUNCTION callbacks.
        function_name = (arg2 or arg1 or "").casefold()
        return (
            sqlite3.SQLITE_OK
            if function_name in _SAFE_FUNCTIONS
            else sqlite3.SQLITE_DENY
        )

    return sqlite3.SQLITE_OK if action in _ALLOWED_ACTIONS else sqlite3.SQLITE_DENY


def _prepare_read_only_connection():
    conn = get_connection()
    if is_postgres():
        conn.set_session(readonly=True)
        with conn.cursor() as cursor:
            cursor.execute("SET LOCAL statement_timeout = '1000ms'")
    else:
        # query_only and the authorizer protect local SQLite execution.
        conn.execute("PRAGMA query_only = ON;")
        conn.set_authorizer(sql_authorizer)
        started_at = time.monotonic()
        conn.set_progress_handler(
            lambda: int(time.monotonic() - started_at > QUERY_TIMEOUT_SECONDS),
            1_000,
        )
    return conn


def validate_read_only_query(query: str) -> None:
    """Compile a query without executing it, rejecting writes and system objects."""
    if not isinstance(query, str) or not query.strip():
        raise ValueError("Query cannot be empty")
    if len(query) > MAX_QUERY_LENGTH:
        raise ValueError("Query is too long")

    sql = query.strip()
    is_explain = sql[:7].casefold() == "explain"
    if is_explain:
        plan_sql = sql
    elif is_postgres():
        plan_sql = f"EXPLAIN {sql}"
    else:
        plan_sql = f"EXPLAIN QUERY PLAN {sql}"
    conn = _prepare_read_only_connection()
    try:
        cursor = conn.cursor()
        cursor.execute(plan_sql)
        cursor.fetchall()
    finally:
        conn.close()


def serialize_cell(value: Any) -> str | int | float | bool | None:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (date, datetime, datetime_time)):
        return value.isoformat()
    if isinstance(value, bytes):
        return "0x" + value.hex()
    return str(value)


def execute_query(query: str, confirmed: bool = False) -> dict:
    """Execute a single read-only query and return bounded, JSON-compatible rows."""
    del confirmed

    if not isinstance(query, str) or not query.strip():
        return {"success": False, "error": "Query cannot be empty"}
    if len(query) > MAX_QUERY_LENGTH:
        return {"success": False, "error": "Query is too long"}

    conn = _prepare_read_only_connection()
    try:
        cursor = conn.cursor()
        cursor.execute(query.strip())
        if cursor.description is None:
            return {
                "success": False,
                "error": "Only read-only SELECT, CTE SELECT, and EXPLAIN queries are allowed.",
            }

        columns = [
            description.name
            if hasattr(description, "name")
            else description[0]
            for description in cursor.description
        ]
        fetched = cursor.fetchmany(MAX_RESULT_ROWS + 1)
        truncated = len(fetched) > MAX_RESULT_ROWS
        rows = [
            [serialize_cell(value) for value in row]
            for row in fetched[:MAX_RESULT_ROWS]
        ]
        return {
            "success": True,
            "columns": columns,
            "rows": rows,
            "total_records": len(rows),
            "truncated": truncated,
        }
    except DATABASE_ERRORS as exc:
        message = str(exc)
        if "not authorized" in message.casefold() or "read-only transaction" in message.casefold():
            message = "This statement is not permitted in the learning playground."
        elif "interrupted" in message.casefold() or "statement timeout" in message.casefold():
            message = "Query exceeded the execution time limit."
        return {"success": False, "error": message}
    finally:
        conn.close()
