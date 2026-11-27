
import re
import sqlite3
from database import get_connection


def sql_authorizer(action, arg1, arg2, database, source):
    """Simple authorizer that blocks reads of internal sqlite tables.
    All other actions are permitted.
    """
    if action == sqlite3.SQLITE_READ:
        if isinstance(arg1, str) and arg1.lower().startswith("sqlite_"):
            return sqlite3.SQLITE_DENY
    return sqlite3.SQLITE_OK

def execute_query(query, confirmed=False):

    # 1. Validate query
    if not isinstance(query, str) or not query.strip():
        return {
            "success": False,
            "error": "Query cannot be empty"
        }

    query = query.strip()

    if len(query) > 10000:
        return {
            "success": False,
            "error": "Query is too long"
        }

    # 2. Check UPDATE and DELETE
    normalized_query = query.rstrip(";").strip()

    update_delete_pattern = r"^(UPDATE|DELETE)\b"

    if re.match(update_delete_pattern, normalized_query, re.IGNORECASE):

        has_where = re.search(
            r"\bWHERE\b",
            normalized_query,
            re.IGNORECASE
        )

        if not has_where and not confirmed:
            return {
                "success": False,
                "confirmation_required": True,
                "message": "This query has no WHERE clause and may affect all records.",
                "query": query
            }

    # 3. Connect to database
    conn = get_connection()

    try:
        conn.set_authorizer(sql_authorizer)

        cursor = conn.cursor()

        # 4. Execute query
        cursor.execute(query)

        # 5. Handle SELECT results
        if cursor.description:

            columns = [
                description[0]
                for description in cursor.description
            ]

            rows = [
                dict(row)
                for row in cursor.fetchall()
            ]

            return {
                "success": True,
                "columns": columns,
                "rows": rows,
                "total_records": len(rows)
            }

        # 6. Handle INSERT, UPDATE and DELETE
        conn.commit()

        return {
            "success": True,
            "message": "Query executed successfully",
            "rows_affected": cursor.rowcount
        }

    except sqlite3.Error as e:

        conn.rollback()

        return {
            "success": False,
            "error": str(e)
        }

    finally:
        conn.close()
