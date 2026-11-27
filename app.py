import json
import secrets
import threading
from datetime import datetime, timedelta, timezone

from flask import Flask, jsonify, request
from flask_cors import CORS

from database import get_connection, initialize_database, reset_database
from query_executor import execute_query

app = Flask(__name__)
import os
# Configure CORS: only allow the frontend origin defined in environment
frontend_origin = os.getenv('FRONTEND_ORIGIN', 'http://localhost:3000')
CORS(app, origins=[frontend_origin])

# ---------------------------------------------------------------------------
# Token store – in‑memory, thread‑safe dictionary
# ---------------------------------------------------------------------------
_TOKEN_LOCK = threading.Lock()
_CONFIRM_TOKENS: dict[str, dict] = {}
_TOKEN_EXPIRY_SECONDS = 10  # longer expiry for reliability in tests


def _store_token(query: str) -> str:
    """Generate a one‑time token and store the associated query.

    Args:
        query: The original SQL statement that requires confirmation.

    Returns:
        A URL‑safe token string.
    """
    token = secrets.token_urlsafe(32)
    expires = datetime.now(timezone.utc) + timedelta(seconds=_TOKEN_EXPIRY_SECONDS)
    with _TOKEN_LOCK:
        _CONFIRM_TOKENS[token] = {"query": query, "expires": expires}
    return token


def _validate_and_pop_token(token: str) -> str | None:
    """Validate a token, ensure it hasn't expired, and remove it.

    Returns the stored query if the token is valid, otherwise ``None``.
    """
    with _TOKEN_LOCK:
        data = _CONFIRM_TOKENS.get(token)
        if not data:
            return None
        # Expiration check
        if datetime.now(timezone.utc) > data["expires"]:
            # Token expired – remove it
            del _CONFIRM_TOKENS[token]
            return None
        # Valid – remove to make it one‑time use
        del _CONFIRM_TOKENS[token]
        return data["query"]

# ---------------------------------------------------------------------------
# Initialise DB on start‑up
# ---------------------------------------------------------------------------
initialize_database()

# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------
@app.route("/", methods=["GET"])
def home():
    return jsonify({"message": "Interactive SQL Learning Tool Backend", "status": "Running"})

# Get all available tables
@app.route("/api/tables", methods=["GET"])
def get_tables():
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute(
        """
        SELECT name
        FROM sqlite_master
        WHERE type = 'table'
        AND name NOT LIKE 'sqlite_%'
        """
    )
    tables = [row["name"] for row in cursor.fetchall()]
    conn.close()
    return jsonify({"success": True, "tables": tables})

# Get table schema
@app.route("/api/schema/<table_name>", methods=["GET"])
def get_schema(table_name):
    conn = get_connection()
    cursor = conn.cursor()
    try:
        cursor.execute(
            """
            SELECT name FROM sqlite_master
            WHERE type = 'table' AND name = ?
            """,
            (table_name,)
        )
        if cursor.fetchone() is None:
            return (
                jsonify({"success": False, "error": "Table not found"}),
                404,
            )
        cursor.execute(f'PRAGMA table_info("{table_name}")')
        columns = []
        for row in cursor.fetchall():
            columns.append(
                {
                    "name": row["name"],
                    "type": row["type"],
                    "primary_key": bool(row["pk"]),
                    "not_null": bool(row["notnull"]),
                }
            )
        return jsonify({"success": True, "table": table_name, "columns": columns})
    finally:
        conn.close()

# Get table data
@app.route("/api/data/<table_name>", methods=["GET"])
def get_data(table_name):
    conn = get_connection()
    cursor = conn.cursor()
    try:
        cursor.execute(
            """
            SELECT name FROM sqlite_master
            WHERE type = 'table' AND name = ?
            """,
            (table_name,)
        )
        if cursor.fetchone() is None:
            return (
                jsonify({"success": False, "error": "Table not found"}),
                404,
            )
        safe_name = table_name.replace('"', '""')
        cursor.execute(f'SELECT * FROM "{safe_name}"')
        rows = [dict(row) for row in cursor.fetchall()]
        columns = [description[0] for description in cursor.description]
        return jsonify(
            {
                "success": True,
                "table": table_name,
                "columns": columns,
                "total_records": len(rows),
                "rows": rows,
            }
        )
    finally:
        conn.close()

# ---------------------------------------------------------------------------
# Primary query endpoint – may request confirmation
# ---------------------------------------------------------------------------
@app.route("/api/query", methods=["POST"])
def run_query():
    data = request.get_json(silent=True) or {}
    query = data.get("query")
    if not isinstance(query, str) or not query.strip():
        return jsonify({"success": False, "error": "SQL query is required"}), 400

    # Pre‑check for confirmation requirement without executing.
    precheck = execute_query(query, confirmed=False)
    if precheck.get("confirmation_required"):
        token = _store_token(query)
        response = {
            "success": False,
            "confirmation_required": True,
            "confirmation_token": token,
            "message": precheck.get("message", "Confirmation required"),
        }
        return jsonify(response), 200

    # No confirmation needed – run now.
    result = execute_query(query, confirmed=True)
    return jsonify(result)

# ---------------------------------------------------------------------------
# Confirmation endpoint – token‑only
# ---------------------------------------------------------------------------
@app.route("/api/query/confirm", methods=["POST"])
def confirm_query():
    data = request.get_json(silent=True) or {}
    token = data.get("token")
    if not isinstance(token, str) or not token:
        return (
            jsonify({"success": False, "error": "Confirmation token is required"}),
            400,
        )
    stored_query = _validate_and_pop_token(token)
    if not stored_query:
        return (
            jsonify({"success": False, "error": "Invalid, expired, or already‑used token"}),
            400,
        )
    result = execute_query(stored_query, confirmed=True)
    return jsonify(result)

# Reset endpoint – unchanged
@app.route("/api/reset", methods=["POST"])
def reset_db():
    try:
        reset_database()
        return jsonify({"success": True, "message": "Database reset successfully"})
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500

if __name__ == "__main__":
    # NOTE: In‑memory tokens are lost on server restart and are not suitable for
    # multi‑worker production deployments.  For production you would move the
    # token store to a shared datastore (Redis, DB, etc.) and enable proper
    # persistence.
    app.run(debug=True, port=5000)