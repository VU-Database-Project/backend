import os
import re
import secrets
import threading
from datetime import datetime, timedelta, timezone

from flask import Flask, jsonify, request
from flask_cors import CORS

from database import get_connection, initialize_database, reset_database
from query_executor import execute_query

app = Flask(__name__)

# Allow production Vercel frontend, local Vite/React dev servers, and optional env override
allowed_origins = {
    "https://sql-explorer-ruddy.vercel.app",
    "http://localhost:5173",
    "http://localhost:3000",
}
env_origin = os.getenv("FRONTEND_ORIGIN", "").strip()
if env_origin:
    for origin in env_origin.split(","):
        if origin.strip():
            allowed_origins.add(origin.strip().rstrip("/"))

CORS(
    app,
    resources={r"/*": {"origins": list(allowed_origins)}},
    methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Content-Type", "Authorization"],
)

# ---------------------------------------------------------------------------
# Token store – in-memory, thread-safe dictionary (for legacy /api/query)
# ---------------------------------------------------------------------------
_TOKEN_LOCK = threading.Lock()
_CONFIRM_TOKENS: dict[str, dict] = {}
_TOKEN_EXPIRY_SECONDS = 10


def _store_token(query: str) -> str:
    token = secrets.token_urlsafe(32)
    expires = datetime.now(timezone.utc) + timedelta(seconds=_TOKEN_EXPIRY_SECONDS)
    with _TOKEN_LOCK:
        _CONFIRM_TOKENS[token] = {"query": query, "expires": expires}
    return token


def _validate_and_pop_token(token: str) -> str | None:
    with _TOKEN_LOCK:
        data = _CONFIRM_TOKENS.get(token)
        if not data:
            return None
        if datetime.now(timezone.utc) > data["expires"]:
            del _CONFIRM_TOKENS[token]
            return None
        del _CONFIRM_TOKENS[token]
        return data["query"]


# ---------------------------------------------------------------------------
# Initialise DB on start-up
# ---------------------------------------------------------------------------
initialize_database()

DATASET_ID = "university-demo-v1"

# Starter curriculum topics for /api/topics (full 32 topics served by frontend)
CURRICULUM_TOPICS = [
    {
        "slug": "select",
        "title": "SELECT & Column Projection",
        "category": "Stage 1: Foundations",
        "difficulty": "Beginner",
        "summary": "Retrieve specific columns or all columns (*) from a relational table.",
        "prerequisites": [],
        "overview": "The SELECT clause specifies which columns appear in the output table, while FROM identifies the source relation.",
        "whyItExists": "Fetching only required columns reduces network payload and keeps query intent explicit.",
        "syntaxByDialect": {
            "mysql": "SELECT col1, col2 FROM TableName;",
            "tsql": "SELECT col1, col2 FROM TableName;",
        },
        "components": [
            {"token": "SELECT", "meaning": "Defines the output projection list."},
            {"token": "FROM", "meaning": "Specifies the base table to read rows from."},
        ],
        "example": {
            "id": "ex-select-1",
            "title": "List student names and CGPAs",
            "datasetId": DATASET_ID,
            "queryByDialect": {
                "mysql": "SELECT Name, CGPA FROM Student;",
                "tsql": "SELECT Name, CGPA FROM Student;",
            },
            "explanation": "Projects Name and CGPA for every row in Student.",
        },
        "variations": ["SELECT * FROM Student;", "SELECT StudentID, Name, Email FROM Student;"],
        "relatedSlugs": ["where", "order-by"],
    },
    {
        "slug": "where",
        "title": "WHERE Row Filtering",
        "category": "Stage 1: Foundations",
        "difficulty": "Beginner",
        "summary": "Filter rows using comparison operators (=, >, <, >=, <=, <>) and AND/OR logic.",
        "prerequisites": ["select"],
        "overview": "WHERE evaluates a boolean predicate per row before projection and discards rows that do not match.",
        "whyItExists": "Allows isolating specific records instead of scanning and returning entire tables.",
        "syntaxByDialect": {
            "mysql": "SELECT col1 FROM TableName WHERE condition;",
            "tsql": "SELECT col1 FROM TableName WHERE condition;",
        },
        "components": [
            {"token": "WHERE", "meaning": "Filters candidate rows based on boolean predicates."},
        ],
        "example": {
            "id": "ex-where-1",
            "title": "Students with CGPA above 3.42",
            "datasetId": DATASET_ID,
            "queryByDialect": {
                "mysql": "SELECT Name, CGPA FROM Student WHERE CGPA > 3.42;",
                "tsql": "SELECT Name, CGPA FROM Student WHERE CGPA > 3.42;",
            },
            "explanation": "Filters Student rows where CGPA strictly exceeds 3.42.",
        },
        "variations": ["SELECT * FROM Course WHERE Credit >= 3.0;"],
        "relatedSlugs": ["select", "pattern-range-filtering"],
    },
    {
        "slug": "order-by",
        "title": "ORDER BY & Row Caps (LIMIT / TOP)",
        "category": "Stage 1: Foundations",
        "difficulty": "Beginner",
        "summary": "Sort query output ascending or descending and cap the number of returned rows.",
        "prerequisites": ["select"],
        "overview": "ORDER BY sorts rows after filtering; MySQL caps rows with LIMIT N while T-SQL uses SELECT TOP N.",
        "whyItExists": "Relational tables have no guaranteed physical order unless explicitly sorted.",
        "syntaxByDialect": {
            "mysql": "SELECT Name, CGPA FROM Student ORDER BY CGPA DESC LIMIT 3;",
            "tsql": "SELECT TOP 3 Name, CGPA FROM Student ORDER BY CGPA DESC;",
        },
        "components": [
            {"token": "ORDER BY", "meaning": "Sorts result rows by one or more expressions."},
            {"token": "LIMIT / TOP", "meaning": "Caps the maximum number of returned rows."},
        ],
        "example": {
            "id": "ex-order-1",
            "title": "Top 3 highest CGPA students",
            "datasetId": DATASET_ID,
            "queryByDialect": {
                "mysql": "SELECT Name, CGPA FROM Student ORDER BY CGPA DESC LIMIT 3;",
                "tsql": "SELECT TOP 3 Name, CGPA FROM Student ORDER BY CGPA DESC;",
            },
            "explanation": "Sorts students by CGPA descending and keeps the top 3 rows.",
        },
        "variations": ["SELECT Name FROM Student ORDER BY Name ASC;"],
        "relatedSlugs": ["select", "where"],
    },
    {
        "slug": "joins",
        "title": "INNER & LEFT JOIN",
        "category": "Stage 3: Multi-Table Joins",
        "difficulty": "Intermediate",
        "summary": "Combine related rows across tables using foreign key equality predicates.",
        "prerequisites": ["select", "where"],
        "overview": "INNER JOIN keeps matching pairs across both tables; LEFT JOIN preserves all left rows with NULLs when unmatched.",
        "whyItExists": "Normalized schemas split entities across tables to eliminate redundancy.",
        "syntaxByDialect": {
            "mysql": "SELECT s.Name, d.DepartmentName FROM Student s INNER JOIN Department d ON s.DepartmentID = d.DepartmentID;",
            "tsql": "SELECT s.Name, d.DepartmentName FROM Student s INNER JOIN Department d ON s.DepartmentID = d.DepartmentID;",
        },
        "components": [
            {"token": "INNER JOIN ... ON", "meaning": "Matches rows satisfying the join key equality."},
        ],
        "example": {
            "id": "ex-join-1",
            "title": "Students with their Department names",
            "datasetId": DATASET_ID,
            "queryByDialect": {
                "mysql": "SELECT s.Name, d.DepartmentName FROM Student s INNER JOIN Department d ON s.DepartmentID = d.DepartmentID;",
                "tsql": "SELECT s.Name, d.DepartmentName FROM Student s INNER JOIN Department d ON s.DepartmentID = d.DepartmentID;",
            },
            "explanation": "Joins Student and Department on DepartmentID.",
        },
        "variations": ["SELECT s.Name, d.DepartmentName FROM Student s LEFT JOIN Department d ON s.DepartmentID = d.DepartmentID;"],
        "relatedSlugs": ["select", "group-by-having"],
    },
    {
        "slug": "group-by-having",
        "title": "GROUP BY, Aggregates & HAVING",
        "category": "Stage 2: Aggregation",
        "difficulty": "Intermediate",
        "summary": "Bucket rows by key and compute COUNT, SUM, AVG, MIN, and MAX per group.",
        "prerequisites": ["where"],
        "overview": "GROUP BY collapses rows sharing identical key values into summary buckets, filtered afterward by HAVING.",
        "whyItExists": "Enables per-category analytics such as average CGPA per department.",
        "syntaxByDialect": {
            "mysql": "SELECT DepartmentID, COUNT(*) AS Total, AVG(CGPA) AS AvgCGPA FROM Student GROUP BY DepartmentID;",
            "tsql": "SELECT DepartmentID, COUNT(*) AS Total, AVG(CGPA) AS AvgCGPA FROM Student GROUP BY DepartmentID;",
        },
        "components": [
            {"token": "GROUP BY", "meaning": "Partitions rows into distinct groups."},
            {"token": "HAVING", "meaning": "Filters aggregated groups after calculation."},
        ],
        "example": {
            "id": "ex-group-1",
            "title": "Student count and average CGPA per department",
            "datasetId": DATASET_ID,
            "queryByDialect": {
                "mysql": "SELECT DepartmentID, COUNT(*) AS StudentCount, ROUND(AVG(CGPA), 2) AS AvgCGPA FROM Student GROUP BY DepartmentID;",
                "tsql": "SELECT DepartmentID, COUNT(*) AS StudentCount, ROUND(AVG(CGPA), 2) AS AvgCGPA FROM Student GROUP BY DepartmentID;",
            },
            "explanation": "Groups Student rows by DepartmentID and aggregates counts and average CGPA.",
        },
        "variations": [],
        "relatedSlugs": ["where", "joins"],
    },
]


# ---------------------------------------------------------------------------
# Internal Helpers for v2 Schema, Analysis, and Dialect Execution
# ---------------------------------------------------------------------------
def _fetch_live_schema() -> dict:
    conn = get_connection()
    cursor = conn.cursor()
    try:
        cursor.execute(
            """
            SELECT name, type
            FROM sqlite_master
            WHERE type IN ('table', 'view')
              AND name NOT LIKE 'sqlite_%'
            ORDER BY rowid ASC
            """
        )
        relations = cursor.fetchall()
        tables = []
        for rel in relations:
            rel_name = rel["name"]
            rel_type = rel["type"]
            safe_name = rel_name.replace('"', '""')

            cursor.execute(f'PRAGMA foreign_key_list("{safe_name}")')
            fk_map = {
                fk["from"]: f'{fk["table"]}.{fk["to"]}'
                for fk in cursor.fetchall()
            }

            cursor.execute(f'PRAGMA table_info("{safe_name}")')
            cols = []
            for col in cursor.fetchall():
                col_name = col["name"]
                col_entry = {
                    "name": col_name,
                    "dataType": col["type"] or "TEXT",
                    "nullable": not bool(col["notnull"]),
                    "description": f"{col_name} ({col['type'] or 'TEXT'})",
                    "isPrimaryKey": bool(col["pk"]),
                }
                if col_name in fk_map:
                    col_entry["references"] = fk_map[col_name]
                cols.append(col_entry)

            tables.append(
                {
                    "name": rel_name,
                    "description": (
                        f"Database view {rel_name}"
                        if rel_type == "view"
                        else f"University sample table {rel_name}"
                    ),
                    "columns": cols,
                }
            )
        return {
            "datasetId": DATASET_ID,
            "name": "University Sample Database",
            "description": "Live SQLite academic schema with departments, students, courses, enrollments, and teachers.",
            "tables": tables,
        }
    finally:
        conn.close()


def _prepare_sqlite_query(sql: str, dialect: str) -> str:
    """Translate MySQL/T-SQL scalar and row-cap syntax into SQLite-compatible SQL."""
    cleaned = sql.strip().rstrip(";").strip()

    # Translate YEAR(), MONTH(), DAY() into SQLite strftime equivalents
    cleaned = re.sub(
        r"\bYEAR\s*\(([^()]+)\)",
        r"CAST(strftime('%Y', \1) AS INTEGER)",
        cleaned,
        flags=re.IGNORECASE,
    )
    cleaned = re.sub(
        r"\bMONTH\s*\(([^()]+)\)",
        r"CAST(strftime('%m', \1) AS INTEGER)",
        cleaned,
        flags=re.IGNORECASE,
    )
    cleaned = re.sub(
        r"\bDAY\s*\(([^()]+)\)",
        r"CAST(strftime('%d', \1) AS INTEGER)",
        cleaned,
        flags=re.IGNORECASE,
    )

    if dialect == "tsql":
        cleaned = re.sub(r"\bISNULL\s*\(", "IFNULL(", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\bLEN\s*\(", "LENGTH(", cleaned, flags=re.IGNORECASE)
        top_match = re.match(
            r"^SELECT\s+(DISTINCT\s+)?TOP\s+(\d+)\s+(.+)$",
            cleaned,
            flags=re.IGNORECASE | re.DOTALL,
        )
        if top_match:
            distinct_kw = top_match.group(1) or ""
            limit_num = top_match.group(2)
            rest = top_match.group(3)
            if not re.search(r"\bLIMIT\s+\d+\s*$", rest, flags=re.IGNORECASE):
                cleaned = f"SELECT {distinct_kw}{rest} LIMIT {limit_num}"

    return cleaned


def _analyze_sql(query: str, dialect: str, dataset_id: str) -> dict:
    raw = (query or "").strip()
    if not raw:
        return {
            "status": "incomplete",
            "queryId": f"q-{int(datetime.now().timestamp() * 1000)}",
            "datasetId": dataset_id,
            "dialect": dialect,
            "concepts": [],
            "explanation": "Waiting for a SQL query.",
            "breakdown": [],
            "diagnostics": [
                {
                    "code": "EMPTY_QUERY",
                    "message": "Start typing a SELECT query or choose a quick example.",
                    "severity": "info",
                }
            ],
        }

    no_semi = re.sub(r";+\s*$", "", raw).strip()
    first_word = no_semi.split()[0].upper() if no_semi.split() else ""

    # Handle DDL, DML, and multi-line Transaction blocks in Read-Only Sandbox Inspection Mode
    if first_word in {
        "CREATE",
        "ALTER",
        "DROP",
        "INSERT",
        "UPDATE",
        "DELETE",
        "TRUNCATE",
        "BEGIN",
        "START",
        "COMMIT",
        "ROLLBACK",
    }:
        is_tx = first_word in {"BEGIN", "START", "COMMIT", "ROLLBACK"}
        return {
            "status": "unsupported",
            "queryId": f"q-{int(datetime.now().timestamp() * 1000)}",
            "datasetId": dataset_id,
            "dialect": dialect,
            "concepts": [
                {
                    "id": "transactions-acid" if is_tx else "dml-ddl",
                    "label": f"TRANSACTION / {first_word}" if is_tx else f"DDL / DML ({first_word})",
                    "topicSlug": "transactions-acid" if is_tx else "dml-mutations",
                }
            ],
            "explanation": f"Parsed {first_word} statement in Read-Only Sandbox Inspection Mode.",
            "breakdown": [
                {
                    "id": "stmt-1",
                    "sourceText": no_semi.splitlines()[0],
                    "title": "Atomic Transaction Control" if is_tx else f"{first_word} Statement",
                    "explanation": "Live execution in the public sandbox is restricted to read-only SELECT and EXPLAIN queries.",
                }
            ],
            "diagnostics": [
                {
                    "code": "SANDBOX_READ_ONLY_MODE",
                    "message": "Sandbox Inspection Mode: Live execution is restricted to read-only SELECT and EXPLAIN queries.",
                    "severity": "warning",
                }
            ],
        }

    if ";" in no_semi:
        return {
            "status": "unsupported",
            "queryId": f"q-{int(datetime.now().timestamp() * 1000)}",
            "datasetId": dataset_id,
            "dialect": dialect,
            "concepts": [],
            "explanation": "Multiple statements are blocked.",
            "breakdown": [],
            "diagnostics": [
                {
                    "code": "MULTIPLE_STATEMENTS",
                    "message": "Only one SQL query is allowed at a time.",
                    "severity": "error",
                }
            ],
        }

    if first_word not in {"SELECT", "WITH", "EXPLAIN"}:
        return {
            "status": "syntax_error",
            "queryId": f"q-{int(datetime.now().timestamp() * 1000)}",
            "datasetId": dataset_id,
            "dialect": dialect,
            "concepts": [],
            "explanation": "Queries must start with SELECT, WITH, or EXPLAIN.",
            "breakdown": [],
            "diagnostics": [
                {
                    "code": "EXPECTED_SELECT",
                    "message": "Queries must start with SELECT, WITH, or EXPLAIN.",
                    "severity": "error",
                }
            ],
        }

    if dialect == "tsql" and re.search(r"\bLIMIT\s+\d+\s*$", no_semi, flags=re.IGNORECASE):
        return {
            "status": "syntax_error",
            "queryId": f"q-{int(datetime.now().timestamp() * 1000)}",
            "datasetId": dataset_id,
            "dialect": dialect,
            "concepts": [],
            "explanation": "T-SQL uses SELECT TOP N instead of LIMIT N.",
            "breakdown": [],
            "diagnostics": [
                {
                    "code": "DIALECT_LIMIT_IN_TSQL",
                    "message": "T-SQL does not support LIMIT. Use SELECT TOP N ... instead.",
                    "severity": "error",
                }
            ],
        }

    if dialect == "mysql" and re.search(r"^SELECT\s+(?:DISTINCT\s+)?TOP\s+\d+\b", no_semi, flags=re.IGNORECASE):
        return {
            "status": "syntax_error",
            "queryId": f"q-{int(datetime.now().timestamp() * 1000)}",
            "datasetId": dataset_id,
            "dialect": dialect,
            "concepts": [],
            "explanation": "MySQL uses LIMIT N at the end instead of SELECT TOP N.",
            "breakdown": [],
            "diagnostics": [
                {
                    "code": "DIALECT_TOP_IN_MYSQL",
                    "message": "MySQL does not support SELECT TOP. Use LIMIT N at the end instead.",
                    "severity": "error",
                }
            ],
        }

    # Validate against SQLite's query planner (EXPLAIN QUERY PLAN) without modifying data
    sqlite_sql = _prepare_sqlite_query(no_semi, dialect)
    plan_sql = (
        sqlite_sql
        if re.match(r"^EXPLAIN\b", sqlite_sql, flags=re.IGNORECASE)
        else f"EXPLAIN QUERY PLAN {sqlite_sql}"
    )

    conn = get_connection()
    cursor = conn.cursor()
    try:
        cursor.execute(plan_sql)
        cursor.fetchall()
    except Exception as exc:
        err_msg = str(exc)
        is_semantic = "no such table" in err_msg.lower() or "no such column" in err_msg.lower()
        return {
            "status": "semantic_error" if is_semantic else "syntax_error",
            "queryId": f"q-{int(datetime.now().timestamp() * 1000)}",
            "datasetId": dataset_id,
            "dialect": dialect,
            "concepts": [],
            "explanation": err_msg,
            "breakdown": [],
            "diagnostics": [
                {
                    "code": "UNKNOWN_IDENTIFIER" if is_semantic else "SQL_SYNTAX_ERROR",
                    "message": err_msg,
                    "severity": "error",
                }
            ],
        }
    finally:
        conn.close()

    # Build detected SQL concepts and clause breakdown
    concepts = [{"id": "select", "label": "SELECT", "topicSlug": "select"}]
    breakdown = []

    if re.match(r"^WITH\b", no_semi, flags=re.IGNORECASE):
        is_rec = bool(re.search(r"\bUNION\s+ALL\b", no_semi, flags=re.IGNORECASE))
        concepts.append(
            {
                "id": "recursive-ctes" if is_rec else "ctes",
                "label": "RECURSIVE CTE" if is_rec else "WITH CTE",
                "topicSlug": "recursive-ctes" if is_rec else "ctes",
            }
        )

    from_match = re.search(r"\bFROM\s+([a-zA-Z0-9_]+)", no_semi, flags=re.IGNORECASE)
    if from_match:
        breakdown.append(
            {
                "id": "from-clause",
                "sourceText": f"FROM {from_match.group(1)}",
                "title": "Read source relation",
                "explanation": f"Reads candidate rows from {from_match.group(1)}.",
            }
        )

    if re.search(r"\bJOIN\b", no_semi, flags=re.IGNORECASE):
        concepts.append({"id": "joins", "label": "JOIN", "topicSlug": "joins"})
        breakdown.append(
            {
                "id": "join-clause",
                "sourceText": "JOIN ... ON ...",
                "title": "Combine related tables",
                "explanation": "Matches rows across tables using the ON key condition.",
            }
        )

    where_match = re.search(
        r"\bWHERE\s+(.+?)(?=\bGROUP\s+BY\b|\bHAVING\b|\bORDER\s+BY\b|\bLIMIT\b|$)",
        no_semi,
        flags=re.IGNORECASE | re.DOTALL,
    )
    if where_match:
        concepts.append({"id": "where", "label": "WHERE", "topicSlug": "where"})
        breakdown.append(
            {
                "id": "where-clause",
                "sourceText": f"WHERE {where_match.group(1).strip()}",
                "title": "Filter candidate rows",
                "explanation": f"Keeps rows matching {where_match.group(1).strip()}.",
            }
        )

    if re.search(r"\bOVER\s*\(", no_semi, flags=re.IGNORECASE):
        concepts.append({"id": "window-ranking", "label": "WINDOW FUNCTION", "topicSlug": "window-ranking"})

    if re.search(r"\b(COUNT|SUM|AVG|MIN|MAX)\s*\(", no_semi, flags=re.IGNORECASE):
        concepts.append({"id": "aggregate-functions", "label": "AGGREGATES", "topicSlug": "group-by-having"})

    if re.search(r"\bGROUP\s+BY\b", no_semi, flags=re.IGNORECASE):
        concepts.append({"id": "group-by-having", "label": "GROUP BY", "topicSlug": "group-by-having"})

    select_match = re.search(r"\bSELECT\s+(.+?)\s+FROM\b", no_semi, flags=re.IGNORECASE | re.DOTALL)
    if select_match:
        breakdown.append(
            {
                "id": "select-clause",
                "sourceText": f"SELECT {select_match.group(1).strip()}",
                "title": "Project output columns",
                "explanation": f"Projects {select_match.group(1).strip()} into the final result table.",
            }
        )

    order_match = re.search(r"\bORDER\s+BY\s+(.+?)(?=\bLIMIT\b|$)", no_semi, flags=re.IGNORECASE | re.DOTALL)
    if order_match:
        concepts.append({"id": "order-by", "label": "ORDER BY", "topicSlug": "order-by"})
        breakdown.append(
            {
                "id": "order-clause",
                "sourceText": f"ORDER BY {order_match.group(1).strip()}",
                "title": "Sort output rows",
                "explanation": f"Sorts results by {order_match.group(1).strip()}.",
            }
        )

    return {
        "status": "valid",
        "queryId": f"q-{int(datetime.now().timestamp() * 1000)}",
        "datasetId": dataset_id,
        "dialect": dialect,
        "concepts": concepts,
        "explanation": f"Valid {dialect.upper()} query verified against the live SQLite schema.",
        "breakdown": breakdown,
        "diagnostics": [],
    }


# ---------------------------------------------------------------------------
# v2 Frontend Routes (Used by explorerApi.ts)
# ---------------------------------------------------------------------------
@app.route("/api/topics", methods=["GET"])
def api_get_topics():
    summaries = [
        {
            "slug": t["slug"],
            "title": t["title"],
            "category": t["category"],
            "difficulty": t["difficulty"],
            "summary": t["summary"],
            "prerequisites": t["prerequisites"],
        }
        for t in CURRICULUM_TOPICS
    ]
    return jsonify(summaries)


@app.route("/api/topics/<slug>", methods=["GET"])
def api_get_topic_by_slug(slug):
    topic = next((t for t in CURRICULUM_TOPICS if t["slug"] == slug), None)
    if not topic:
        return jsonify({"status": "error", "error": {"code": "TOPIC_NOT_FOUND", "message": f'Topic "{slug}" not found.'}}), 404
    return jsonify(topic)


@app.route("/api/datasets", methods=["GET"])
def api_get_datasets():
    schema = _fetch_live_schema()
    return jsonify(
        [
            {
                "id": DATASET_ID,
                "name": schema["name"],
                "version": "1.1",
                "description": schema["description"],
                "tableNames": [t["name"] for t in schema["tables"]],
            }
        ]
    )


@app.route("/api/datasets/<dataset_id>/schema", methods=["GET"])
def api_get_dataset_schema(dataset_id):
    if dataset_id != DATASET_ID:
        return jsonify({"status": "error", "error": {"code": "UNKNOWN_DATASET", "message": f'Unknown dataset "{dataset_id}".'}}), 404
    return jsonify(_fetch_live_schema())


@app.route("/api/query/analyze", methods=["POST"])
def api_analyze_query():
    data = request.get_json(silent=True) or {}
    query = data.get("query", "")
    dialect = data.get("dialect", "mysql")
    dataset_id = data.get("datasetId", DATASET_ID)
    return jsonify(_analyze_sql(query, dialect, dataset_id))


@app.route("/api/query/evaluate", methods=["POST"])
def api_evaluate_query():
    data = request.get_json(silent=True) or {}
    query = data.get("query", "")
    dialect = data.get("dialect", "mysql")
    dataset_id = data.get("datasetId", DATASET_ID)

    analysis = _analyze_sql(query, dialect, dataset_id)
    if analysis["status"] != "valid":
        msg = analysis["diagnostics"][0]["message"] if analysis["diagnostics"] else "Invalid SQL query."
        return jsonify({"status": "error", "error": {"code": "INVALID_QUERY", "message": msg}}), 400

    exec_sql = _prepare_sqlite_query(query, dialect)
    result = execute_query(exec_sql, confirmed=True)

    if not result.get("success", False):
        return (
            jsonify(
                {
                    "status": "error",
                    "error": {
                        "code": "EXECUTION_ERROR",
                        "message": result.get("error", "Query execution failed."),
                    },
                }
            ),
            400,
        )

    raw_cols = result.get("columns", [])
    raw_rows = result.get("rows", [])

    # Normalize rows into ResultCell[][] regardless of whether execute_query returns list[dict] or list[list]
    formatted_rows = []
    for row in raw_rows:
        if isinstance(row, dict):
            formatted_rows.append([row.get(col) for col in raw_cols])
        else:
            formatted_rows.append(list(row))

    sample_row = formatted_rows[0] if formatted_rows else []
    formatted_cols = []
    for idx, col_name in enumerate(raw_cols):
        sample_val = sample_row[idx] if idx < len(sample_row) else None
        col_type = "number" if isinstance(sample_val, (int, float)) and not isinstance(sample_val, bool) else "string"
        formatted_cols.append({"name": col_name, "type": col_type})

    return jsonify(
        {
            "status": "success",
            "datasetId": dataset_id,
            "dialect": dialect,
            "columns": formatted_cols,
            "rows": formatted_rows,
            "rowCount": len(formatted_rows),
        }
    )


# ---------------------------------------------------------------------------
# Legacy v1 Routes (Preserved for compatibility)
# ---------------------------------------------------------------------------
@app.route("/", methods=["GET"])
def home():
    return jsonify({"message": "Interactive SQL Learning Tool Backend", "status": "Running"})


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
            (table_name,),
        )
        if cursor.fetchone() is None:
            return jsonify({"success": False, "error": "Table not found"}), 404
        cursor.execute(f'PRAGMA table_info("{table_name}")')
        columns = [
            {
                "name": row["name"],
                "type": row["type"],
                "primary_key": bool(row["pk"]),
                "not_null": bool(row["notnull"]),
            }
            for row in cursor.fetchall()
        ]
        return jsonify({"success": True, "table": table_name, "columns": columns})
    finally:
        conn.close()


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
            (table_name,),
        )
        if cursor.fetchone() is None:
            return jsonify({"success": False, "error": "Table not found"}), 404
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


@app.route("/api/query", methods=["POST"])
def run_query():
    data = request.get_json(silent=True) or {}
    query = data.get("query")
    if not isinstance(query, str) or not query.strip():
        return jsonify({"success": False, "error": "SQL query is required"}), 400

    precheck = execute_query(query, confirmed=False)
    if precheck.get("confirmation_required"):
        token = _store_token(query)
        return (
            jsonify(
                {
                    "success": False,
                    "confirmation_required": True,
                    "confirmation_token": token,
                    "message": precheck.get("message", "Confirmation required"),
                }
            ),
            200,
        )

    return jsonify(execute_query(query, confirmed=True))


@app.route("/api/query/confirm", methods=["POST"])
def confirm_query():
    data = request.get_json(silent=True) or {}
    token = data.get("token")
    if not isinstance(token, str) or not token:
        return jsonify({"success": False, "error": "Confirmation token is required"}), 400
    stored_query = _validate_and_pop_token(token)
    if not stored_query:
        return jsonify({"success": False, "error": "Invalid, expired, or already-used token"}), 400
    return jsonify(execute_query(stored_query, confirmed=True))


@app.route("/api/reset", methods=["POST"])
def reset_db():
    try:
        reset_database()
        return jsonify({"success": True, "message": "Database reset successfully"})
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500


if __name__ == "__main__":
    app.run(debug=True, port=5000)
