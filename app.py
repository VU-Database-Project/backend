import json
import os
import re
import uuid
from pathlib import Path

from flask import Flask, jsonify, request
from flask_cors import CORS

from database import (
    DATABASE_ERRORS,
    get_connection,
    initialize_database,
    is_postgres,
    reset_database,
)
from query_executor import (
    MAX_QUERY_LENGTH,
    MAX_RESULT_ROWS,
    execute_query,
    serialize_cell,
    validate_read_only_query,
)


BASE_DIR = Path(__file__).resolve().parent
DATASET_ID = "university-demo-v1"
DATASET_NAME = "University Academic Records"
DATASET_VERSION = "1.1"
DATASET_DESCRIPTION = (
    "Complete undergraduate relational dataset with departments, students, courses "
    "(with prerequisites), enrollments (with dates), faculty (with salaries), and "
    "the HonorStudents view."
)
DIALECTS = {"mysql", "tsql"}
DML_DDL_KEYWORDS = {"CREATE", "ALTER", "DROP", "TRUNCATE", "INSERT", "UPDATE", "DELETE"}
POSTGRES_DATASET_RELATIONS = (
    "department",
    "student",
    "course",
    "enrollment",
    "teacher",
    "honorstudents",
)

with (BASE_DIR / "curriculum.json").open(encoding="utf-8") as curriculum_file:
    CURRICULUM_TOPICS = json.load(curriculum_file)

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 64 * 1024

_default_origins = {
    "https://sql-explorer-ruddy.vercel.app",
    "http://localhost:5173",
    "http://127.0.0.1:5173",
}
_configured_origins = os.getenv(
    "FRONTEND_ORIGINS", os.getenv("FRONTEND_ORIGIN", "")
)
if _configured_origins.strip():
    allowed_origins = _default_origins | {
        origin.strip().rstrip("/")
        for origin in _configured_origins.split(",")
        if origin.strip()
    }
else:
    allowed_origins = _default_origins

CORS(
    app,
    resources={
        r"/api/.*": {
            "origins": sorted(allowed_origins),
            "methods": ["GET", "POST", "OPTIONS"],
            "allow_headers": ["Content-Type"],
        }
    },
)

# Initialize the configured dataset before the WSGI application serves requests.
initialize_database()


# ---------------------------------------------------------------------------
# SQL tokenization and the small MySQL/T-SQL compatibility layer
# ---------------------------------------------------------------------------
def _consume_quoted(sql: str, start: int, opener: str, closer: str | None = None) -> int:
    closer = closer or opener
    index = start + 1
    while index < len(sql):
        char = sql[index]
        if char == "\\" and opener == "'" and index + 1 < len(sql):
            index += 2
            continue
        if char == closer:
            if index + 1 < len(sql) and sql[index + 1] == closer:
                index += 2
                continue
            return index + 1
        index += 1
    return len(sql)


def _skip_sql_atom(sql: str, index: int) -> int:
    if sql.startswith("--", index):
        newline = sql.find("\n", index + 2)
        return len(sql) if newline < 0 else newline + 1
    if sql.startswith("/*", index):
        end = sql.find("*/", index + 2)
        return len(sql) if end < 0 else end + 2
    char = sql[index]
    if char in "'\"`":
        return _consume_quoted(sql, index, char)
    if char == "[":
        return _consume_quoted(sql, index, "[", "]")
    return index


def _tokenize_sql(sql: str) -> list[dict]:
    """Return source-positioned tokens while excluding comments and quoted content."""
    tokens: list[dict] = []
    index = 0
    depth = 0

    while index < len(sql):
        char = sql[index]
        if char.isspace():
            index += 1
            continue
        if sql.startswith("--", index) or sql.startswith("/*", index):
            index = _skip_sql_atom(sql, index)
            continue
        if char in "'\"`[":
            end = _skip_sql_atom(sql, index)
            kind = "string" if char == "'" else "quoted_identifier"
            tokens.append({"text": sql[index:end], "kind": kind, "start": index, "end": end, "depth": depth})
            index = end
            continue
        if char.isalpha() or char == "_":
            end = index + 1
            while end < len(sql) and (sql[end].isalnum() or sql[end] in "_$"):
                end += 1
            tokens.append({"text": sql[index:end], "kind": "word", "start": index, "end": end, "depth": depth})
            index = end
            continue
        if char.isdigit():
            end = index + 1
            while end < len(sql) and (sql[end].isalnum() or sql[end] in "._+-"):
                if sql[end] in "+-" and sql[end - 1].casefold() not in {"e"}:
                    break
                end += 1
            tokens.append({"text": sql[index:end], "kind": "number", "start": index, "end": end, "depth": depth})
            index = end
            continue
        if char == "(":
            tokens.append({"text": char, "kind": "symbol", "start": index, "end": index + 1, "depth": depth})
            depth += 1
            index += 1
            continue
        if char == ")":
            depth = max(0, depth - 1)
            tokens.append({"text": char, "kind": "symbol", "start": index, "end": index + 1, "depth": depth})
            index += 1
            continue
        tokens.append({"text": char, "kind": "symbol", "start": index, "end": index + 1, "depth": depth})
        index += 1

    return tokens


def _word(token: dict) -> str:
    return token["text"].upper() if token["kind"] == "word" else ""


def _find_matching_parenthesis(sql: str, open_index: int) -> int | None:
    depth = 0
    index = open_index
    while index < len(sql):
        if sql.startswith("--", index) or sql.startswith("/*", index) or sql[index] in "'\"`[":
            index = _skip_sql_atom(sql, index)
            continue
        if sql[index] == "(":
            depth += 1
        elif sql[index] == ")":
            depth -= 1
            if depth == 0:
                return index
        index += 1
    return None


def _rewrite_sql_functions(sql: str, dialect: str, backend: str = "sqlite") -> str:
    """Translate only code tokens, leaving quoted strings, identifiers, and comments intact."""
    out: list[str] = []
    index = 0
    date_formats = {"YEAR": "%Y", "MONTH": "%m", "DAY": "%d"}
    function_names = {
        "IFNULL": "COALESCE" if backend == "postgres" else "IFNULL",
        "ISNULL": "COALESCE" if backend == "postgres" else "IFNULL",
        "LEN": "LENGTH",
    }

    while index < len(sql):
        if sql.startswith("--", index) or sql.startswith("/*", index) or sql[index] in "'\"`[":
            end = _skip_sql_atom(sql, index)
            out.append(sql[index:end])
            index = end
            continue

        char = sql[index]
        if char.isalpha() or char == "_":
            end = index + 1
            while end < len(sql) and (sql[end].isalnum() or sql[end] in "_$"):
                end += 1
            name = sql[index:end]
            upper_name = name.upper()
            next_code = end
            while next_code < len(sql) and sql[next_code].isspace():
                next_code += 1

            if upper_name in date_formats and next_code < len(sql) and sql[next_code] == "(":
                close = _find_matching_parenthesis(sql, next_code)
                if close is not None:
                    argument = _rewrite_sql_functions(
                        sql[next_code + 1 : close], dialect, backend
                    ).strip()
                    if backend == "postgres":
                        out.append(
                            f"CAST(EXTRACT({upper_name} FROM {argument}) AS INTEGER)"
                        )
                    else:
                        out.append(
                            f"CAST(strftime('{date_formats[upper_name]}', {argument}) AS INTEGER)"
                        )
                    index = close + 1
                    continue

            if upper_name in function_names and (
                dialect == "tsql" or upper_name == "IFNULL"
            ):
                following = next_code < len(sql) and sql[next_code] == "("
                out.append(function_names[upper_name] if following else name)
            else:
                out.append(name)
            index = end
            continue

        out.append(char)
        index += 1

    return "".join(out)


def _find_top_clauses(tokens: list[dict]) -> list[dict]:
    clauses = []
    for index, token in enumerate(tokens):
        if _word(token) != "SELECT":
            continue
        cursor = index + 1
        if cursor < len(tokens) and _word(tokens[cursor]) == "DISTINCT":
            cursor += 1
        if cursor >= len(tokens) or _word(tokens[cursor]) != "TOP":
            continue

        top_token = tokens[cursor]
        cursor += 1
        if cursor < len(tokens) and tokens[cursor]["text"] == "(":
            cursor += 1
            if cursor >= len(tokens) or tokens[cursor]["kind"] != "number":
                continue
            count_token = tokens[cursor]
            cursor += 1
            if cursor >= len(tokens) or tokens[cursor]["text"] != ")":
                continue
            end = tokens[cursor]["end"]
        else:
            if cursor >= len(tokens) or tokens[cursor]["kind"] != "number":
                continue
            count_token = tokens[cursor]
            end = count_token["end"]

        if not re.fullmatch(r"\d+", count_token["text"]):
            continue
        clauses.append(
            {
                "depth": token["depth"],
                "start": top_token["start"],
                "end": end,
                "count": int(count_token["text"]),
            }
        )
    return clauses


def _rewrite_tsql_top(sql: str, dialect: str) -> str:
    prepared = sql.strip()
    if dialect == "tsql":
        tokens = _tokenize_sql(prepared)
        top_clause = next((clause for clause in _find_top_clauses(tokens) if clause["depth"] == 0), None)
        if top_clause:
            last_token = tokens[-1] if tokens else None
            insertion = (
                last_token["start"]
                if last_token and last_token["text"] == ";" and last_token["depth"] == 0
                else last_token["end"] if last_token else len(prepared)
            )
            removal_length = top_clause["end"] - top_clause["start"]
            without_top = prepared[: top_clause["start"]] + prepared[top_clause["end"] :]
            if top_clause["end"] <= insertion:
                insertion -= removal_length
            prepared = (
                without_top[:insertion]
                + f" LIMIT {top_clause['count']}"
                + without_top[insertion:]
            )
    return prepared


def _prepare_sqlite_query(sql: str, dialect: str) -> str:
    """Translate dialect-specific syntax for local SQLite execution."""
    return _rewrite_sql_functions(_rewrite_tsql_top(sql, dialect), dialect)


def _rewrite_postgres_quoted_identifiers(sql: str) -> str:
    replacements = []
    for token in _tokenize_sql(sql):
        if token["kind"] != "quoted_identifier":
            continue
        text = token["text"]
        closer = "]" if text.startswith("[") else text[0]
        identifier = text[1:-1] if text.endswith(closer) else text[1:]
        identifier = identifier.replace(closer * 2, closer).lower()
        quoted_identifier = '"' + identifier.replace('"', '""') + '"'
        replacements.append((token["start"], token["end"], quoted_identifier))

    for start, end, replacement in reversed(replacements):
        sql = sql[:start] + replacement + sql[end:]
    return sql


def _prepare_postgresql_query(sql: str, dialect: str) -> str:
    """Translate the supported MySQL/T-SQL subset to PostgreSQL syntax."""
    prepared = _rewrite_tsql_top(sql, dialect)
    prepared = _rewrite_sql_functions(prepared, dialect, backend="postgres")
    return _rewrite_postgres_quoted_identifiers(prepared)


def _prepare_mutation_sql(sql: str, dialect: str) -> str:
    """Normalize MySQL/T-SQL mutation syntax for the configured database."""
    cleaned = sql.strip().rstrip(";").strip()
    if is_postgres():
        cleaned = _rewrite_postgres_quoted_identifiers(cleaned)
        if dialect == "tsql":
            cleaned = re.sub(
                r"\bIDENTITY\s*\(\s*\d+\s*,\s*\d+\s*\)",
                "GENERATED BY DEFAULT AS IDENTITY",
                cleaned,
                flags=re.IGNORECASE,
            )
        else:
            cleaned = re.sub(
                r"\bAUTO_INCREMENT\b",
                "GENERATED BY DEFAULT AS IDENTITY",
                cleaned,
                flags=re.IGNORECASE,
            )
        cleaned = re.sub(r"\bISNULL\s*\(", "COALESCE(", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\bIFNULL\s*\(", "COALESCE(", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\bLEN\s*\(", "LENGTH(", cleaned, flags=re.IGNORECASE)
        return cleaned

    if dialect == "tsql":
        cleaned = re.sub(
            r"\bIDENTITY\s*\(\s*\d+\s*,\s*\d+\s*\)",
            "AUTOINCREMENT",
            cleaned,
            flags=re.IGNORECASE,
        )
        cleaned = re.sub(r"\bISNULL\s*\(", "IFNULL(", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\bLEN\s*\(", "LENGTH(", cleaned, flags=re.IGNORECASE)
    else:
        cleaned = re.sub(r"\bAUTO_INCREMENT\b", "AUTOINCREMENT", cleaned, flags=re.IGNORECASE)
    return cleaned


def _extract_target_table(tokens: list[dict], first_word: str) -> str | None:
    """Identify the target table name in an INSERT, UPDATE, DELETE, or TRUNCATE statement."""
    if len(tokens) < 2:
        return None
    if first_word == "INSERT":
        for i, tok in enumerate(tokens[:-1]):
            if _word(tok) == "INTO":
                nxt = tokens[i + 1]
                return nxt["text"].strip('"`[]')
        nxt = tokens[1]
        return nxt["text"].strip('"`[]') if nxt["kind"] in {"word", "quoted_identifier"} else None
    if first_word == "UPDATE":
        nxt = tokens[1]
        return nxt["text"].strip('"`[]') if nxt["kind"] in {"word", "quoted_identifier"} else None
    if first_word == "DELETE":
        for i, tok in enumerate(tokens[:-1]):
            if _word(tok) == "FROM":
                nxt = tokens[i + 1]
                return nxt["text"].strip('"`[]')
    if first_word == "TRUNCATE":
        idx = 2 if len(tokens) > 2 and _word(tokens[1]) == "TABLE" else 1
        if idx < len(tokens):
            nxt = tokens[idx]
            return nxt["text"].strip('"`[]') if nxt["kind"] in {"word", "quoted_identifier"} else None
    return None


def _contains_phrase(tokens: list[dict], phrase: tuple[str, ...], top_level: bool = False) -> bool:
    for index in range(len(tokens) - len(phrase) + 1):
        candidate = tokens[index : index + len(phrase)]
        if tuple(_word(token) for token in candidate) != phrase:
            continue
        if top_level and any(token["depth"] != 0 for token in candidate):
            continue
        return True
    return False


def _make_diagnostic(code: str, message: str, severity: str = "error") -> dict:
    return {"code": code, "message": message, "severity": severity}


def _analysis_result(
    query: str,
    dialect: str,
    status: str,
    explanation: str,
    diagnostics: list[dict] | None = None,
    concepts: list[dict] | None = None,
    breakdown: list[dict] | None = None,
) -> dict:
    return {
        "status": status,
        "queryId": f"q-{uuid.uuid4().hex}",
        "datasetId": DATASET_ID,
        "dialect": dialect,
        "concepts": concepts or [],
        "explanation": explanation,
        "breakdown": breakdown or [],
        "diagnostics": diagnostics or [],
    }


def _unsupported_statement(query: str, dialect: str, first_word: str) -> dict:
    statement_topics = {
        "MERGE": ("dml-mutations", "MERGE statement"),
        "BEGIN": ("transactions-acid", "transaction control"),
        "START": ("transactions-acid", "transaction control"),
        "COMMIT": ("transactions-acid", "transaction control"),
        "ROLLBACK": ("transactions-acid", "transaction control"),
        "CREATEPROCEDURE": ("stored-procedures-triggers", "stored procedure"),
        "CREATETRIGGER": ("stored-procedures-triggers", "trigger"),
    }
    slug, label = statement_topics.get(first_word, ("", f"{first_word or 'SQL'} statement"))
    concept = {"id": slug or "unsupported-sql", "label": label.upper()}
    if slug:
        concept["topicSlug"] = slug
    message = (
        f"Parsed {label} in inspection mode. Multi-statement transaction blocks, stored procedures, "
        "and triggers are explained as learning topics; single SELECT, INSERT, UPDATE, DELETE, "
        "CREATE, ALTER, and DROP statements execute directly on the live database."
    )
    return _analysis_result(
        query,
        dialect,
        "unsupported",
        message,
        [_make_diagnostic("SANDBOX_INSPECTION_ONLY", message, "warning")],
        [concept],
        [
            {
                "id": "statement-1",
                "sourceText": query.strip().splitlines()[0][:240],
                "title": label,
                "explanation": message,
            }
        ],
    )


def _clause_occurrences(tokens: list[dict], phrases: list[tuple[str, ...]]) -> list[dict]:
    occurrences: list[dict] = []
    for phrase in phrases:
        for index in range(len(tokens) - len(phrase) + 1):
            candidate = tokens[index : index + len(phrase)]
            if tuple(_word(token) for token in candidate) != phrase:
                continue
            if any(token["depth"] != 0 for token in candidate):
                continue
            occurrences.append(
                {"phrase": phrase, "start": candidate[0]["start"], "end": candidate[-1]["end"]}
            )
    return sorted(occurrences, key=lambda item: item["start"])


def _build_breakdown(query: str, tokens: list[dict]) -> list[dict]:
    breakdown: list[dict] = []
    if not tokens:
        return breakdown

    statement_end = next(
        (token["start"] for token in tokens if token["text"] == ";" and token["depth"] == 0),
        len(query),
    )
    top_select = next(
        (token for token in tokens if _word(token) == "SELECT" and token["depth"] == 0),
        None,
    )
    first_word = _word(tokens[0])
    if first_word == "WITH" and top_select:
        source = query[tokens[0]["start"] : top_select["start"]].strip()
        if source:
            breakdown.append(
                {
                    "id": "with-clause",
                    "sourceText": source,
                    "title": "Define a common table expression",
                    "explanation": "Names an intermediate result that the main SELECT can query.",
                }
            )

    if top_select:
        phrases = [("FROM",), ("WHERE",), ("GROUP", "BY"), ("HAVING",), ("ORDER", "BY"), ("LIMIT",), ("UNION",), ("INTERSECT",), ("EXCEPT",)]
        clauses = [
            occurrence
            for occurrence in _clause_occurrences(tokens, phrases)
            if occurrence["start"] > top_select["start"] and occurrence["start"] < statement_end
        ]
        starts = [{"phrase": ("SELECT",), "start": top_select["start"], "end": top_select["end"]}, *clauses]
        for index, item in enumerate(starts):
            next_start = starts[index + 1]["start"] if index + 1 < len(starts) else statement_end
            source = query[item["start"] : next_start].strip().rstrip(";").strip()
            phrase = item["phrase"]
            if not source:
                continue
            if phrase == ("SELECT",):
                title, explanation = "Project output columns", "Chooses the expressions that appear in each result row."
                item_id = "select-clause"
            elif phrase == ("FROM",):
                title, explanation = "Read source relations", "Chooses the input table or view; JOIN clauses can combine related rows."
                item_id = "from-clause"
            elif phrase == ("WHERE",):
                title, explanation = "Filter candidate rows", "Keeps rows that satisfy the row-level predicate."
                item_id = "where-clause"
            elif phrase == ("GROUP", "BY"):
                title, explanation = "Group rows", "Forms groups used by aggregate expressions."
                item_id = "group-by-clause"
            elif phrase == ("HAVING",):
                title, explanation = "Filter groups", "Applies a predicate after aggregation."
                item_id = "having-clause"
            elif phrase == ("ORDER", "BY"):
                title, explanation = "Sort result rows", "Defines the requested ordering of the returned rows."
                item_id = "order-by-clause"
            elif phrase == ("LIMIT",):
                title, explanation = "Limit returned rows", "Caps the result size using the active dialect's row-limit syntax."
                item_id = "limit-clause"
            else:
                title, explanation = "Combine result sets", "Combines compatible query results using a set operator."
                item_id = f"set-{phrase[0].casefold()}-clause"
            breakdown.append(
                {
                    "id": item_id,
                    "sourceText": source,
                    "title": title,
                    "explanation": explanation,
                }
            )

    join_token = next(
        (token for token in tokens if _word(token) == "JOIN" and token["start"] < statement_end),
        None,
    )
    if join_token:
        prior = next((token for token in reversed(tokens) if token["end"] <= join_token["start"]), None)
        join_start = prior["start"] if prior and _word(prior) in {"INNER", "LEFT", "RIGHT", "FULL", "CROSS", "OUTER"} else join_token["start"]
        end = next(
            (token["start"] for token in tokens if token["start"] > join_token["end"] and _word(token) in {"WHERE", "GROUP", "HAVING", "ORDER", "LIMIT", "UNION", "INTERSECT", "EXCEPT"}),
            statement_end,
        )
        breakdown.append(
            {
                "id": "join-clause",
                "sourceText": query[join_start:end].strip().rstrip(";").strip(),
                "title": "Combine related tables",
                "explanation": "Matches rows from more than one relation using the join condition.",
            }
        )

    return breakdown


def _build_concepts(query: str, tokens: list[dict]) -> list[dict]:
    concepts: list[dict] = []
    seen: set[str] = set()

    def add(slug: str, label: str) -> None:
        if slug in seen:
            return
        seen.add(slug)
        concepts.append({"id": slug, "label": label, "topicSlug": slug})

    if any(_word(token) == "SELECT" for token in tokens):
        add("select", "SELECT")
    words = [_word(token) for token in tokens]
    if words and words[0] == "WITH":
        recursive = "RECURSIVE" in words or _contains_phrase(tokens, ("UNION", "ALL"))
        add("recursive-ctes" if recursive else "ctes", "RECURSIVE CTE" if recursive else "WITH CTE")
    if any(_word(token) == "DISTINCT" for token in tokens):
        add("distinct-aliases", "DISTINCT / ALIASES")
    if any(_word(token) == "WHERE" for token in tokens):
        add("where", "WHERE")
    if any(_word(token) == "JOIN" for token in tokens):
        add("joins", "JOIN")
    if _contains_phrase(tokens, ("GROUP", "BY")):
        add("group-by-having", "GROUP BY / HAVING")
    if any(_word(token) in {"COUNT", "SUM", "AVG", "MIN", "MAX"} for token in tokens):
        add("aggregate-functions", "AGGREGATE FUNCTIONS")
    if any(_word(token) == "OVER" for token in tokens):
        add("window-ranking", "WINDOW FUNCTIONS")
    if _contains_phrase(tokens, ("ORDER", "BY")) or any(
        clause["depth"] == 0 for clause in _find_top_clauses(tokens)
    ) or any(_word(token) == "LIMIT" for token in tokens):
        add("order-by", "ORDER BY / ROW LIMIT")
    if any(_word(token) == "CASE" for token in tokens):
        add("case-expressions", "CASE")
    if any(_word(token) == "EXISTS" for token in tokens):
        add("correlated-subqueries-exists", "EXISTS SUBQUERY")
    elif sum(1 for token in tokens if _word(token) == "SELECT") > 1:
        add("scalar-in-subqueries", "SUBQUERY")
    if any(_word(token) in {"UNION", "INTERSECT", "EXCEPT"} for token in tokens):
        add("set-operations", "SET OPERATORS")
    if any(_word(token) in {"YEAR", "MONTH", "DAY", "DATE", "DATETIME", "STRFTIME"} for token in tokens):
        add("date-time-functions", "DATE / TIME FUNCTIONS")
    if any(_word(token) in {"UPPER", "LOWER", "ROUND", "ABS", "LENGTH", "LEN"} for token in tokens):
        add("string-numeric-functions", "STRING / NUMERIC FUNCTIONS")
    if any(_word(token) in {"COALESCE", "IFNULL", "ISNULL", "NULLIF"} for token in tokens):
        add("null-handling-functions", "NULL HANDLING")
    if words and words[0] == "EXPLAIN":
        add("indexes-explain", "EXPLAIN PLAN")

    return concepts


def _analyze_sql(query: str, dialect: str, dataset_id: str) -> dict:
    raw = query.strip()
    tokens = _tokenize_sql(raw)
    if not tokens:
        return _analysis_result(
            query,
            dialect,
            "incomplete",
            "Waiting for a SQL query.",
            [_make_diagnostic("EMPTY_QUERY", "Start typing a SQL query or choose a quick example.", "info")],
        )

    words = [_word(token) for token in tokens if token["kind"] == "word"]
    first_word = words[0] if words else ""
    if first_word == "CREATE" and len(words) > 1:
        if words[1] in {"PROCEDURE", "PROC"}:
            first_word = "CREATEPROCEDURE"
        elif words[1] == "TRIGGER":
            first_word = "CREATETRIGGER"

    non_executable_words = {
        "MERGE", "BEGIN", "START", "COMMIT", "ROLLBACK", "CREATEPROCEDURE", "CREATETRIGGER",
    }
    if first_word in non_executable_words:
        return _unsupported_statement(raw, dialect, first_word)

    # Reject multiple semicolon-separated statements in a single call
    semicolons = [tok for tok in tokens if tok["text"] == ";" and tok["depth"] == 0]
    if len(semicolons) > 1 or (len(semicolons) == 1 and semicolons[0] != tokens[-1]):
        message = "Execute one SQL statement at a time."
        return _analysis_result(
            raw,
            dialect,
            "syntax_error",
            message,
            [_make_diagnostic("MULTIPLE_STATEMENTS", message)],
        )

    # Live DML / DDL support (INSERT, UPDATE, DELETE, CREATE, ALTER, DROP, TRUNCATE)
    if first_word in DML_DDL_KEYWORDS:
        is_ddl = first_word in {"CREATE", "ALTER", "DROP"}
        slug = "data-types-ddl" if is_ddl else "dml-mutations"
        label = f"DDL / {first_word}" if is_ddl else f"DML / {first_word}"
        diagnostics: list[dict] = []

        if first_word in {"UPDATE", "DELETE"} and "WHERE" not in words:
            diagnostics.append(
                _make_diagnostic(
                    "UNFILTERED_MUTATION",
                    f"Warning: {first_word} has no WHERE clause and will affect every row in the table.",
                    "warning",
                )
            )

        target_table = _extract_target_table(tokens, first_word)
        breakdown = [
            {
                "id": "mutation-statement",
                "sourceText": raw.rstrip(";").strip(),
                "title": f"Execute {first_word} {'Schema' if is_ddl else 'Table'} Update",
                "explanation": (
                    f"Modifies {target_table} in the live database and displays the updated rows."
                    if target_table and not is_ddl
                    else "Applies this change directly to the live database."
                ),
            }
        ]
        if "WHERE" in words:
            where_tok = next(tok for tok in tokens if _word(tok) == "WHERE")
            breakdown.append(
                {
                    "id": "where-clause",
                    "sourceText": raw[where_tok["start"] :].rstrip(";").strip(),
                    "title": "Target matching rows",
                    "explanation": "Restricts which rows are updated or deleted.",
                }
            )

        return _analysis_result(
            raw,
            dialect,
            "valid",
            f"Valid {first_word} statement ready to modify the live {DATASET_NAME} database.",
            diagnostics=diagnostics,
            concepts=[{"id": slug, "label": label, "topicSlug": slug}],
            breakdown=breakdown,
        )

    if first_word == "EXPLAIN":
        explain_words = words[1:]
        if explain_words[:2] == ["QUERY", "PLAN"]:
            explain_words = explain_words[2:]
        if not explain_words or explain_words[0] not in {"SELECT", "WITH"}:
            return _unsupported_statement(raw, dialect, "EXPLAIN")
    elif first_word not in {"SELECT", "WITH"}:
        return _unsupported_statement(raw, dialect, first_word)

    if dialect == "mysql" and _find_top_clauses(tokens):
        message = "MySQL does not support SELECT TOP. Use LIMIT N at the end instead."
        return _analysis_result(
            raw,
            dialect,
            "syntax_error",
            message,
            [_make_diagnostic("DIALECT_TOP_IN_MYSQL", message)],
        )
    if dialect == "tsql" and any(_word(token) == "LIMIT" for token in tokens):
        message = "T-SQL does not support LIMIT. Use SELECT TOP N ... instead."
        return _analysis_result(
            raw,
            dialect,
            "syntax_error",
            message,
            [_make_diagnostic("DIALECT_LIMIT_IN_TSQL", message)],
        )
    if dialect == "tsql" and first_word == "EXPLAIN":
        message = "T-SQL does not use the MySQL EXPLAIN statement; inspect the SQL Server execution plan instead."
        return _analysis_result(
            raw,
            dialect,
            "syntax_error",
            message,
            [_make_diagnostic("DIALECT_EXPLAIN_IN_TSQL", message)],
        )
    if dialect == "tsql" and first_word == "WITH" and len(words) > 1 and words[1] == "RECURSIVE":
        message = "T-SQL recursive CTEs use WITH without the RECURSIVE keyword."
        return _analysis_result(
            raw,
            dialect,
            "syntax_error",
            message,
            [_make_diagnostic("DIALECT_RECURSIVE_KEYWORD_IN_TSQL", message)],
        )
    if dialect == "mysql" and (
        _contains_phrase(tokens, ("FULL", "OUTER", "JOIN"))
        or _contains_phrase(tokens, ("FULL", "JOIN"))
    ):
        message = "MySQL does not support FULL OUTER JOIN directly; use LEFT/RIGHT joins with a set operation."
        return _analysis_result(
            raw,
            dialect,
            "syntax_error",
            message,
            [_make_diagnostic("DIALECT_FULL_JOIN_IN_MYSQL", message)],
        )
    if dialect == "mysql" and any(
        token["kind"] == "quoted_identifier" and token["text"].startswith("[")
        for token in tokens
    ):
        message = "MySQL uses backticks for quoted identifiers; square-bracket identifiers are T-SQL syntax."
        return _analysis_result(
            raw,
            dialect,
            "syntax_error",
            message,
            [_make_diagnostic("DIALECT_BRACKET_IDENTIFIER_IN_MYSQL", message)],
        )
    if dialect == "tsql" and any(
        token["kind"] == "quoted_identifier" and token["text"].startswith("`")
        for token in tokens
    ):
        message = "T-SQL uses square brackets or quoted identifiers, not MySQL backticks."
        return _analysis_result(
            raw,
            dialect,
            "syntax_error",
            message,
            [_make_diagnostic("DIALECT_BACKTICK_IDENTIFIER_IN_TSQL", message)],
        )

    prepared_sql = (
        _prepare_postgresql_query(raw, dialect)
        if is_postgres()
        else _prepare_sqlite_query(raw, dialect)
    )
    try:
        validate_read_only_query(prepared_sql)
    except ValueError as exc:
        return _analysis_result(raw, dialect, "syntax_error", str(exc), [_make_diagnostic("INVALID_QUERY", str(exc))])
    except DATABASE_ERRORS as exc:
        error_message = str(exc)
        lowered = error_message.casefold()
        if (
            "not authorized" in lowered
            or "permission denied" in lowered
            or "prohibited" in lowered
        ):
            return _analysis_result(
                raw,
                dialect,
                "unsupported",
                "This query uses a system table or function that is not permitted in the learning playground.",
                [_make_diagnostic("SANDBOX_PROHIBITED_OBJECT", "System tables and restricted SQLite functions cannot be queried.", "warning")],
            )
        if (
            "no such table" in lowered
            or "no such column" in lowered
            or "ambiguous column" in lowered
            or "does not exist" in lowered
            or "ambiguous" in lowered
        ):
            status = "semantic_error"
            code = "UNKNOWN_IDENTIFIER"
        elif "interrupted" in lowered or "statement timeout" in lowered:
            status = "unsupported"
            code = "QUERY_TIMEOUT"
            error_message = "Query analysis exceeded the execution time limit."
        else:
            status = "syntax_error"
            code = "SQL_SYNTAX_ERROR"
        return _analysis_result(raw, dialect, status, error_message, [_make_diagnostic(code, error_message)])

    concepts = _build_concepts(raw, tokens)
    breakdown = _build_breakdown(raw, tokens)
    dialect_label = "MySQL" if dialect == "mysql" else "T-SQL"
    return _analysis_result(
        raw,
        dialect,
        "valid",
        f"Valid {dialect_label} query verified against the {DATASET_NAME} schema.",
        concepts=concepts,
        breakdown=breakdown,
    )


# ---------------------------------------------------------------------------
# API request validation and response helpers
# ---------------------------------------------------------------------------
def _api_error(code: str, message: str, status_code: int):
    return jsonify({"status": "error", "error": {"code": code, "message": message}}), status_code


@app.errorhandler(413)
def request_too_large(_error):
    return _api_error("REQUEST_TOO_LARGE", "Request payload is too large.", 413)


def _read_query_payload():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return None, _api_error("INVALID_JSON", "Send a JSON object with query, dialect, and datasetId.", 400)

    query = data.get("query")
    dialect = data.get("dialect")
    dataset_id = data.get("datasetId")
    if not isinstance(query, str):
        return None, _api_error("INVALID_QUERY", "The query field must be a string.", 400)
    if len(query) > MAX_QUERY_LENGTH:
        return None, _api_error("QUERY_TOO_LONG", f"Queries must be at most {MAX_QUERY_LENGTH} characters.", 413)
    if dialect not in DIALECTS:
        return None, _api_error("INVALID_DIALECT", "Dialect must be either 'mysql' or 'tsql'.", 400)
    if not isinstance(dataset_id, str):
        return None, _api_error("INVALID_DATASET", "The datasetId field must be a string.", 400)
    if dataset_id != DATASET_ID:
        return None, _api_error("UNKNOWN_DATASET", f'Unknown dataset "{dataset_id}".', 404)

    return {"query": query, "dialect": dialect, "datasetId": dataset_id}, None


def _fetch_live_schema() -> dict:
    conn = get_connection()
    cursor = conn.cursor()
    try:
        if is_postgres():
            cursor.execute(
                """
                SELECT table_name,
                       CASE WHEN table_type = 'VIEW' THEN 'view' ELSE 'table' END
                FROM information_schema.tables
                WHERE table_schema = 'public'
                  AND table_type IN ('BASE TABLE', 'VIEW')
                  AND table_name = ANY(%s)
                ORDER BY table_name
                """,
                (list(POSTGRES_DATASET_RELATIONS),),
            )
            relations = cursor.fetchall()
            tables = []
            for relation_name, relation_type in relations:
                cursor.execute(
                    """
                    SELECT kcu.column_name, ccu.table_name, ccu.column_name
                    FROM information_schema.key_column_usage AS kcu
                    JOIN information_schema.constraint_column_usage AS ccu
                      ON ccu.constraint_catalog = kcu.constraint_catalog
                     AND ccu.constraint_schema = kcu.constraint_schema
                     AND ccu.constraint_name = kcu.constraint_name
                    WHERE kcu.table_schema = 'public'
                      AND kcu.table_name = %s
                      AND kcu.position_in_unique_constraint IS NOT NULL
                    """,
                    (relation_name,),
                )
                foreign_keys = {
                    row[0]: f"{row[1]}.{row[2]}" for row in cursor.fetchall()
                }
                cursor.execute(
                    """
                    SELECT c.column_name, c.data_type, c.is_nullable,
                           EXISTS (
                               SELECT 1
                               FROM information_schema.key_column_usage AS kcu
                               JOIN information_schema.table_constraints AS tc
                                 ON tc.constraint_catalog = kcu.constraint_catalog
                                AND tc.constraint_schema = kcu.constraint_schema
                                AND tc.constraint_name = kcu.constraint_name
                               WHERE tc.constraint_type = 'PRIMARY KEY'
                                 AND kcu.table_schema = c.table_schema
                                 AND kcu.table_name = c.table_name
                                 AND kcu.column_name = c.column_name
                           )
                    FROM information_schema.columns AS c
                    WHERE c.table_schema = 'public'
                      AND c.table_name = %s
                    ORDER BY c.ordinal_position
                    """,
                    (relation_name,),
                )
                columns = []
                for column_name, data_type, nullable, is_primary_key in cursor.fetchall():
                    entry = {
                        "name": column_name,
                        "dataType": data_type or "TEXT",
                        "nullable": nullable == "YES",
                        "description": f"{column_name} ({data_type or 'TEXT'})",
                        "isPrimaryKey": bool(is_primary_key),
                    }
                    if column_name in foreign_keys:
                        entry["references"] = foreign_keys[column_name]
                    columns.append(entry)

                tables.append(
                    {
                        "name": relation_name,
                        "description": (
                            "Virtual view of students with CGPA >= 3.50"
                            if relation_type == "view"
                            else f"University sample table {relation_name}"
                        ),
                        "columns": columns,
                    }
                )

            return {
                "datasetId": DATASET_ID,
                "name": DATASET_NAME,
                "description": DATASET_DESCRIPTION,
                "tables": tables,
            }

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
        for relation in relations:
            relation_name = relation["name"]
            relation_type = relation["type"]
            safe_name = relation_name.replace('"', '""')

            cursor.execute(f'PRAGMA foreign_key_list("{safe_name}")')
            foreign_keys = {
                foreign_key["from"]: f'{foreign_key["table"]}.{foreign_key["to"]}'
                for foreign_key in cursor.fetchall()
            }
            cursor.execute(f'PRAGMA table_info("{safe_name}")')
            columns = []
            for column in cursor.fetchall():
                column_name = column["name"]
                entry = {
                    "name": column_name,
                    "dataType": column["type"] or "TEXT",
                    "nullable": not bool(column["notnull"]),
                    "description": f"{column_name} ({column['type'] or 'TEXT'})",
                    "isPrimaryKey": bool(column["pk"]),
                }
                if column_name in foreign_keys:
                    entry["references"] = foreign_keys[column_name]
                columns.append(entry)

            tables.append(
                {
                    "name": relation_name,
                    "description": (
                        "Virtual view of students with CGPA >= 3.50"
                        if relation_type == "view"
                        else f"University sample table {relation_name}"
                    ),
                    "columns": columns,
                }
            )

        return {
            "datasetId": DATASET_ID,
            "name": DATASET_NAME,
            "description": DATASET_DESCRIPTION,
            "tables": tables,
        }
    finally:
        conn.close()


def _quote_dataset_table(table_name: str | None) -> str | None:
    if not table_name:
        return None
    resolved_name = table_name
    if is_postgres():
        resolved_name = next(
            (
                table["name"]
                for table in _fetch_live_schema()["tables"]
                if table["name"].casefold() == table_name.casefold()
            ),
            "",
        )
        if resolved_name not in POSTGRES_DATASET_RELATIONS[:-1]:
            return None
    return '"' + resolved_name.replace('"', '""') + '"'


# ---------------------------------------------------------------------------
# v2 frontend endpoints
# ---------------------------------------------------------------------------
@app.get("/api/topics")
def api_get_topics():
    return jsonify(
        [
            {
                "slug": topic["slug"],
                "title": topic["title"],
                "category": topic["category"],
                "difficulty": topic["difficulty"],
                "summary": topic["summary"],
                "prerequisites": topic["prerequisites"],
            }
            for topic in CURRICULUM_TOPICS
        ]
    )


@app.get("/api/topics/<slug>")
def api_get_topic_by_slug(slug: str):
    topic = next((item for item in CURRICULUM_TOPICS if item["slug"] == slug), None)
    if topic is None:
        return _api_error("TOPIC_NOT_FOUND", f'Topic "{slug}" not found.', 404)
    return jsonify(topic)


@app.get("/api/health/db")
def api_database_health():
    if not is_postgres():
        return _api_error(
            "DATABASE_NOT_CONFIGURED",
            "PostgreSQL is not configured for this service.",
            503,
        )

    conn = None
    try:
        conn = get_connection()
        conn.set_session(readonly=True)
        with conn.cursor() as cursor:
            cursor.execute("SET LOCAL statement_timeout = '5000ms'")
            cursor.execute("SELECT 1")
            connection_check = cursor.fetchone()[0]
            cursor.execute("SELECT COUNT(*) FROM student")
            student_count = cursor.fetchone()[0]
        return jsonify(
            {
                "status": "ok",
                "database": "postgresql",
                "checks": {
                    "select_1": connection_check,
                    "student_count": student_count,
                },
            }
        )
    except DATABASE_ERRORS as exc:
        app.logger.error("Database health check failed (%s)", type(exc).__name__)
        return _api_error(
            "DATABASE_CHECK_FAILED",
            "Unable to verify the configured PostgreSQL connection.",
            503,
        )
    finally:
        if conn is not None:
            conn.close()


@app.get("/api/datasets")
def api_get_datasets():
    schema = _fetch_live_schema()
    return jsonify(
        [
            {
                "id": DATASET_ID,
                "name": DATASET_NAME,
                "version": DATASET_VERSION,
                "description": DATASET_DESCRIPTION,
                "tableNames": [table["name"] for table in schema["tables"]],
            }
        ]
    )


@app.get("/api/datasets/<dataset_id>/schema")
def api_get_dataset_schema(dataset_id: str):
    if dataset_id != DATASET_ID:
        return _api_error("UNKNOWN_DATASET", f'Unknown dataset "{dataset_id}".', 404)
    return jsonify(_fetch_live_schema())


@app.post("/api/query/analyze")
def api_analyze_query():
    payload, error_response = _read_query_payload()
    if error_response:
        return error_response
    return jsonify(_analyze_sql(payload["query"], payload["dialect"], payload["datasetId"]))


@app.post("/api/query/evaluate")
def api_evaluate_query():
    payload, error_response = _read_query_payload()
    if error_response:
        return error_response

    analysis = _analyze_sql(payload["query"], payload["dialect"], payload["datasetId"])
    if analysis["status"] != "valid":
        message = analysis["diagnostics"][0]["message"] if analysis["diagnostics"] else "Invalid SQL query."
        return _api_error("INVALID_QUERY", message, 400)

    tokens = _tokenize_sql(payload["query"].strip())
    words = [_word(token) for token in tokens if token["kind"] == "word"]
    first_word = words[0] if words else ""

    # Execute live DML / DDL mutations and return updated table rows immediately
    if first_word in DML_DDL_KEYWORDS:
        exec_sql = _prepare_mutation_sql(payload["query"], payload["dialect"])
        target_table = _extract_target_table(tokens, first_word)
        quoted_target = _quote_dataset_table(target_table)

        if is_postgres() and first_word in {"INSERT", "UPDATE", "DELETE", "TRUNCATE"}:
            if quoted_target is None:
                return _api_error(
                    "INVALID_TARGET",
                    "PostgreSQL mutations are limited to the configured learning dataset tables.",
                    400,
                )

        conn = get_connection()
        cursor = conn.cursor()
        try:
            if first_word == "TRUNCATE":
                if not target_table:
                    raise ValueError("Invalid TRUNCATE syntax. Use: TRUNCATE TABLE TableName;")
                safe_tbl = quoted_target or (
                    '"' + target_table.replace('"', '""') + '"'
                )
                exec_sql = (
                    f"TRUNCATE TABLE {safe_tbl}"
                    if is_postgres()
                    else f"DELETE FROM {safe_tbl}"
                )

            cursor.execute(exec_sql)
            affected = cursor.rowcount if cursor.rowcount is not None and cursor.rowcount >= 0 else 0
            conn.commit()

            if target_table and first_word in {"INSERT", "UPDATE", "DELETE", "TRUNCATE"}:
                safe_tbl = quoted_target or (
                    '"' + target_table.replace('"', '""') + '"'
                )
                cursor.execute(f"SELECT * FROM {safe_tbl} LIMIT {MAX_RESULT_ROWS + 1}")
                col_names = [
                    description.name
                    if hasattr(description, "name")
                    else description[0]
                    for description in (cursor.description or [])
                ]
                fetched = [
                    [serialize_cell(value) for value in row]
                    for row in cursor.fetchmany(MAX_RESULT_ROWS)
                ]
                truncated = cursor.fetchone() is not None
                sample = fetched[0] if fetched else []
                formatted_cols = []
                for idx, col in enumerate(col_names):
                    val = sample[idx] if idx < len(sample) else None
                    if isinstance(val, bool):
                        c_type = "boolean"
                    elif isinstance(val, (int, float)):
                        c_type = "number"
                    elif isinstance(val, str):
                        c_type = "string"
                    else:
                        c_type = "unknown"
                    formatted_cols.append({"name": col, "type": c_type})

                return jsonify(
                    {
                        "status": "success",
                        "datasetId": payload["datasetId"],
                        "dialect": payload["dialect"],
                        "columns": formatted_cols,
                        "rows": fetched,
                        "rowCount": len(fetched),
                        "truncated": truncated,
                    }
                )
        except DATABASE_ERRORS as exc:
            conn.rollback()
            return _api_error("EXECUTION_ERROR", str(exc), 400)
        except ValueError as exc:
            conn.rollback()
            return _api_error("INVALID_QUERY", str(exc), 400)
        finally:
            conn.close()

        return jsonify(
            {
                "status": "success",
                "datasetId": payload["datasetId"],
                "dialect": payload["dialect"],
                "columns": [
                    {"name": "Operation", "type": "string"},
                    {"name": "RowsAffected", "type": "number"},
                    {"name": "Status", "type": "string"},
                ],
                "rows": [[first_word, affected, "Schema updated in live database"]],
                "rowCount": 1,
                "truncated": False,
            }
        )

    prepared_sql = (
        _prepare_postgresql_query(payload["query"], payload["dialect"])
        if is_postgres()
        else _prepare_sqlite_query(payload["query"], payload["dialect"])
    )
    result = execute_query(prepared_sql)
    if not result.get("success"):
        message = result.get("error", "Query execution failed.")
        return _api_error("EXECUTION_ERROR", message, 400)

    columns = result["columns"]
    rows = result["rows"]
    sample_row = rows[0] if rows else []
    formatted_columns = []
    for index, name in enumerate(columns):
        value = sample_row[index] if index < len(sample_row) else None
        if isinstance(value, bool):
            column_type = "boolean"
        elif isinstance(value, (int, float)):
            column_type = "number"
        elif isinstance(value, str):
            column_type = "string"
        else:
            column_type = "unknown"
        formatted_columns.append({"name": name, "type": column_type})

    return jsonify(
        {
            "status": "success",
            "datasetId": payload["datasetId"],
            "dialect": payload["dialect"],
            "columns": formatted_columns,
            "rows": rows,
            "rowCount": len(rows),
            "truncated": result["truncated"],
        }
    )


# ---------------------------------------------------------------------------
# Legacy v1 routes
# ---------------------------------------------------------------------------
@app.get("/")
def home():
    return jsonify({"message": "Interactive SQL Learning Tool Backend", "status": "Running"})


@app.get("/api/tables")
def get_tables():
    schema = _fetch_live_schema()
    table_names = [table["name"] for table in schema["tables"] if table["name"] != "HonorStudents"]
    return jsonify({"success": True, "tables": table_names})


@app.get("/api/schema/<table_name>")
def get_schema(table_name: str):
    schema = _fetch_live_schema()
    table = next((item for item in schema["tables"] if item["name"] == table_name), None)
    if table is None or table_name == "HonorStudents":
        return jsonify({"success": False, "error": "Table not found"}), 404
    return jsonify(
        {
            "success": True,
            "table": table_name,
            "columns": [
                {
                    "name": column["name"],
                    "type": column["dataType"],
                    "primary_key": column.get("isPrimaryKey", False),
                    "not_null": not column["nullable"],
                }
                for column in table["columns"]
            ],
        }
    )


@app.get("/api/data/<table_name>")
def get_data(table_name: str):
    schema = _fetch_live_schema()
    valid_names = {table["name"] for table in schema["tables"]}
    if table_name not in valid_names:
        return jsonify({"success": False, "error": "Table not found"}), 404
    conn = get_connection()
    try:
        safe_name = table_name.replace('"', '""')
        cursor = conn.cursor()
        cursor.execute(f'SELECT * FROM "{safe_name}" LIMIT {MAX_RESULT_ROWS + 1}')
        columns = [
            description.name
            if hasattr(description, "name")
            else description[0]
            for description in cursor.description
        ]
        rows = [
            {
                column: serialize_cell(value)
                for column, value in zip(columns, row)
            }
            for row in cursor.fetchmany(MAX_RESULT_ROWS)
        ]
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


@app.post("/api/query")
def run_legacy_query():
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or not isinstance(data.get("query"), str):
        return jsonify({"success": False, "error": "A SQL query string is required"}), 400

    result = execute_query(data["query"])
    if not result.get("success"):
        return jsonify(result), 400
    object_rows = [dict(zip(result["columns"], row)) for row in result["rows"]]
    return jsonify(
        {
            "success": True,
            "columns": result["columns"],
            "rows": object_rows,
            "total_records": result["total_records"],
            "truncated": result["truncated"],
        }
    )


@app.post("/api/query/confirm")
def confirm_legacy_query():
    return _api_error(
        "DIRECT_EXECUTION_ENABLED",
        "Mutations execute directly via /api/query/evaluate without a separate confirmation token.",
        410,
    )


@app.post("/api/reset")
def reset_db():
    if is_postgres():
        return _api_error(
            "RESET_DISABLED",
            "Database reset is disabled for PostgreSQL/Supabase to protect stored data.",
            403,
        )
    try:
        reset_database()
        return jsonify(
            {
                "status": "success",
                "success": True,
                "message": "Database reset to initial university-demo-v1 state.",
            }
        )
    except Exception as exc:
        return _api_error("RESET_ERROR", str(exc), 500)


if __name__ == "__main__":
    app.run(
        host=os.getenv("HOST", "127.0.0.1"),
        port=int(os.getenv("PORT", "5000")),
        debug=False,
    )
