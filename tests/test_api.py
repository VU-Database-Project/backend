import json
import os
import tempfile
import unittest
from pathlib import Path


_TEST_DIRECTORY = tempfile.TemporaryDirectory(prefix="sql-explorer-backend-test-")
os.environ["DATABASE_PATH"] = str(Path(_TEST_DIRECTORY.name) / "learning.db")

from app import CURRICULUM_TOPICS, DATASET_ID, app  # noqa: E402
from database import reset_database  # noqa: E402


class ApiTestCase(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()
        reset_database()
        self.payload = {
            "dialect": "mysql",
            "datasetId": DATASET_ID,
        }

    def query_payload(self, query, dialect="mysql", dataset_id=DATASET_ID):
        return {"query": query, "dialect": dialect, "datasetId": dataset_id}

    def test_topics_list_and_detail_match_frontend_contract(self):
        response = self.client.get("/api/topics")
        self.assertEqual(response.status_code, 200)
        topics = response.get_json()
        self.assertEqual(len(topics), 32)
        self.assertTrue(all({"slug", "title", "category", "difficulty", "summary", "prerequisites"} <= set(t) for t in topics))

        detail = self.client.get("/api/topics/recursive-ctes")
        self.assertEqual(detail.status_code, 200)
        topic = detail.get_json()
        self.assertEqual(topic["slug"], "recursive-ctes")
        self.assertIn("mysql", topic["syntaxByDialect"])
        self.assertIn("tsql", topic["example"]["queryByDialect"])
        self.assertEqual(topic["example"]["datasetId"], DATASET_ID)

        missing = self.client.get("/api/topics/not-a-topic")
        self.assertEqual(missing.status_code, 404)
        self.assertEqual(missing.get_json()["error"]["code"], "TOPIC_NOT_FOUND")

    def test_dataset_list_and_schema_match_frontend_contract(self):
        datasets_response = self.client.get("/api/datasets")
        self.assertEqual(datasets_response.status_code, 200)
        datasets = datasets_response.get_json()
        self.assertEqual(len(datasets), 1)
        self.assertEqual(datasets[0]["id"], DATASET_ID)
        self.assertEqual(datasets[0]["version"], "1.1")
        self.assertIn("Student", datasets[0]["tableNames"])
        self.assertIn("HonorStudents", datasets[0]["tableNames"])

        schema_response = self.client.get(f"/api/datasets/{DATASET_ID}/schema")
        self.assertEqual(schema_response.status_code, 200)
        schema = schema_response.get_json()
        self.assertEqual(schema["datasetId"], DATASET_ID)
        self.assertEqual({table["name"] for table in schema["tables"]}, set(datasets[0]["tableNames"]))
        student = next(table for table in schema["tables"] if table["name"] == "Student")
        student_columns = {column["name"]: column for column in student["columns"]}
        self.assertTrue(student_columns["StudentID"]["isPrimaryKey"])
        self.assertEqual(student_columns["DepartmentID"]["references"], "Department.DepartmentID")

        missing = self.client.get("/api/datasets/other-dataset/schema")
        self.assertEqual(missing.status_code, 404)
        self.assertEqual(missing.get_json()["error"]["code"], "UNKNOWN_DATASET")

    def test_analyze_and_evaluate_mysql_and_tsql_row_limit(self):
        mysql_query = "SELECT Name, CGPA FROM Student WHERE CGPA >= 3.50 ORDER BY CGPA DESC LIMIT 3;"
        tsql_query = "SELECT TOP 3 Name, CGPA FROM Student WHERE CGPA >= 3.50 ORDER BY CGPA DESC;"
        responses = []
        for dialect, query in (("mysql", mysql_query), ("tsql", tsql_query)):
            analysis = self.client.post("/api/query/analyze", json=self.query_payload(query, dialect))
            self.assertEqual(analysis.status_code, 200)
            self.assertEqual(analysis.get_json()["status"], "valid")
            self.assertTrue(analysis.get_json()["concepts"])

            evaluation = self.client.post("/api/query/evaluate", json=self.query_payload(query, dialect))
            self.assertEqual(evaluation.status_code, 200)
            result = evaluation.get_json()
            self.assertEqual(result["status"], "success")
            self.assertEqual(result["datasetId"], DATASET_ID)
            self.assertEqual(result["dialect"], dialect)
            self.assertEqual(result["columns"], [{"name": "Name", "type": "string"}, {"name": "CGPA", "type": "number"}])
            self.assertEqual(result["rows"], [["Tuhin", 3.9], ["Amina", 3.75], ["Nadia", 3.55]])
            self.assertEqual(result["rowCount"], 3)
            self.assertFalse(result["truncated"])
            responses.append(result["rows"])
        self.assertEqual(responses[0], responses[1])

    def test_mysql_tsql_scalar_translation_and_common_query_features(self):
        cases = [
            ("mysql", "SELECT EnrollmentID, YEAR(EnrolledDate) AS EnrollYear FROM Enrollment ORDER BY EnrollmentID;"),
            ("tsql", "SELECT EnrollmentID, ISNULL(Grade, 'In Progress') AS CurrentGrade FROM Enrollment ORDER BY EnrollmentID;"),
            ("tsql", "SELECT TOP (2) UPPER(Name) AS UpperName, ROUND(CGPA, 1) AS RoundedCGPA FROM Student ORDER BY CGPA DESC;"),
            ("mysql", "SELECT DISTINCT DepartmentID AS DeptCode FROM Student ORDER BY DeptCode;"),
            ("mysql", "SELECT StudentID FROM Enrollment WHERE CourseID = 'CSE-2201' UNION SELECT StudentID FROM Enrollment WHERE CourseID = 'CSE-2203';"),
            ("mysql", "WITH RECURSIVE CourseChain AS (SELECT CourseID, CourseName, PrerequisiteCourseID, 1 AS Depth FROM Course WHERE CourseID = 'CSE-2203' UNION ALL SELECT c.CourseID, c.CourseName, c.PrerequisiteCourseID, cc.Depth + 1 FROM Course c INNER JOIN CourseChain cc ON c.CourseID = cc.PrerequisiteCourseID) SELECT CourseID, CourseName, Depth FROM CourseChain;"),
            ("mysql", "SELECT s.Name, d.DepartmentName FROM Student s INNER JOIN Department d ON s.DepartmentID = d.DepartmentID ORDER BY s.StudentID;"),
            ("mysql", "SELECT Name, DepartmentID, RANK() OVER (PARTITION BY DepartmentID ORDER BY CGPA DESC) AS DeptRank FROM Student;"),
            ("mysql", "SELECT * FROM HonorStudents ORDER BY CGPA DESC;"),
            ("mysql", "EXPLAIN SELECT Name FROM Student WHERE StudentID = 101;"),
        ]
        for dialect, query in cases:
            with self.subTest(dialect=dialect, query=query[:60]):
                analysis = self.client.post("/api/query/analyze", json=self.query_payload(query, dialect))
                self.assertEqual(analysis.status_code, 200)
                self.assertEqual(analysis.get_json()["status"], "valid", analysis.get_json())
                evaluation = self.client.post("/api/query/evaluate", json=self.query_payload(query, dialect))
                self.assertEqual(evaluation.status_code, 200, evaluation.get_json())
                self.assertEqual(evaluation.get_json()["rowCount"], len(evaluation.get_json()["rows"]))

    def test_every_curriculum_example_is_valid_or_intentionally_read_only_unsupported(self):
        unsupported_slugs = {
            "data-types-ddl",
            "dml-mutations",
            "stored-procedures-triggers",
            "transactions-acid",
        }
        for topic in CURRICULUM_TOPICS:
            for dialect, query in topic["example"]["queryByDialect"].items():
                with self.subTest(slug=topic["slug"], dialect=dialect):
                    response = self.client.post("/api/query/analyze", json=self.query_payload(query, dialect))
                    self.assertEqual(response.status_code, 200, response.get_json())
                    status = response.get_json()["status"]
                    if topic["slug"] in unsupported_slugs:
                        self.assertEqual(status, "unsupported", response.get_json())
                    else:
                        self.assertEqual(status, "valid", response.get_json())
                        evaluation = self.client.post("/api/query/evaluate", json=self.query_payload(query, dialect))
                        self.assertEqual(evaluation.status_code, 200, evaluation.get_json())

    def test_dialect_and_semantic_diagnostics(self):
        mysql_top = self.client.post(
            "/api/query/analyze",
            json=self.query_payload("SELECT TOP 3 Name FROM Student", "mysql"),
        ).get_json()
        self.assertEqual(mysql_top["status"], "syntax_error")
        self.assertEqual(mysql_top["diagnostics"][0]["code"], "DIALECT_TOP_IN_MYSQL")

        tsql_limit = self.client.post(
            "/api/query/analyze",
            json=self.query_payload("SELECT Name FROM Student LIMIT 3", "tsql"),
        ).get_json()
        self.assertEqual(tsql_limit["status"], "syntax_error")
        self.assertEqual(tsql_limit["diagnostics"][0]["code"], "DIALECT_LIMIT_IN_TSQL")

        dialect_mismatches = [
            ("tsql", "EXPLAIN SELECT Name FROM Student", "DIALECT_EXPLAIN_IN_TSQL"),
            ("tsql", "WITH RECURSIVE r AS (SELECT 1) SELECT * FROM r", "DIALECT_RECURSIVE_KEYWORD_IN_TSQL"),
            ("mysql", "SELECT Student.Name FROM Student FULL OUTER JOIN Department ON Student.DepartmentID = Department.DepartmentID", "DIALECT_FULL_JOIN_IN_MYSQL"),
            ("mysql", "SELECT [Name] FROM Student", "DIALECT_BRACKET_IDENTIFIER_IN_MYSQL"),
            ("tsql", "SELECT `Name` FROM Student", "DIALECT_BACKTICK_IDENTIFIER_IN_TSQL"),
        ]
        for dialect, query, expected_code in dialect_mismatches:
            with self.subTest(dialect=dialect, query=query):
                response = self.client.post("/api/query/analyze", json=self.query_payload(query, dialect))
                self.assertEqual(response.get_json()["status"], "syntax_error")
                self.assertEqual(response.get_json()["diagnostics"][0]["code"], expected_code)

        unknown_column = self.client.post(
            "/api/query/analyze",
            json=self.query_payload("SELECT MissingColumn FROM Student"),
        ).get_json()
        self.assertEqual(unknown_column["status"], "semantic_error")
        self.assertEqual(unknown_column["diagnostics"][0]["code"], "UNKNOWN_IDENTIFIER")

    def test_invalid_request_and_unknown_dataset_are_explicit_api_errors(self):
        invalid_json = self.client.post("/api/query/analyze", data="[]", content_type="application/json")
        self.assertEqual(invalid_json.status_code, 400)
        self.assertEqual(invalid_json.get_json()["error"]["code"], "INVALID_JSON")

        invalid_dialect = self.client.post(
            "/api/query/analyze",
            json=self.query_payload("SELECT 1", "postgres"),
        )
        self.assertEqual(invalid_dialect.status_code, 400)
        self.assertEqual(invalid_dialect.get_json()["error"]["code"], "INVALID_DIALECT")

        unknown_dataset = self.client.post(
            "/api/query/evaluate",
            json=self.query_payload("SELECT * FROM Student", dataset_id="not-the-demo-dataset"),
        )
        self.assertEqual(unknown_dataset.status_code, 404)
        self.assertEqual(unknown_dataset.get_json()["error"]["code"], "UNKNOWN_DATASET")

        too_long = self.client.post(
            "/api/query/analyze",
            json=self.query_payload("SELECT " + (" " * 10_001)),
        )
        self.assertEqual(too_long.status_code, 413)
        self.assertEqual(too_long.get_json()["error"]["code"], "QUERY_TOO_LONG")

    def test_queries_are_read_only_single_statement_and_schema_scoped(self):
        baseline = self.client.post(
            "/api/query/evaluate",
            json=self.query_payload("SELECT COUNT(*) AS total FROM Student"),
        ).get_json()["rows"][0][0]
        self.assertEqual(baseline, 5)

        large_result = self.client.post(
            "/api/query/evaluate",
            json=self.query_payload(
                "WITH RECURSIVE seq(n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM seq WHERE n < 501) SELECT n FROM seq"
            ),
        )
        self.assertEqual(large_result.status_code, 200)
        self.assertEqual(large_result.get_json()["rowCount"], 500)
        self.assertTrue(large_result.get_json()["truncated"])

        unsafe_queries = [
            "DELETE FROM Student",
            "WITH targets AS (SELECT StudentID FROM Student) DELETE FROM Student",
            "SELECT * FROM Student; DELETE FROM Student",
            "ATTACH DATABASE '/tmp/other.db' AS other",
            "SELECT * FROM sqlite_master",
        ]
        for query in unsafe_queries:
            with self.subTest(query=query):
                response = self.client.post("/api/query/evaluate", json=self.query_payload(query))
                self.assertNotEqual(response.status_code, 200)

        # Semicolons inside literals are data, not a second executable statement.
        literal_query = "SELECT Name FROM Student WHERE Name = 'Amina; DELETE FROM Student'"
        literal = self.client.post("/api/query/analyze", json=self.query_payload(literal_query))
        self.assertEqual(literal.get_json()["status"], "valid")
        literal_result = self.client.post("/api/query/evaluate", json=self.query_payload(literal_query))
        self.assertEqual(literal_result.get_json()["rowCount"], 0)

        legacy_write = self.client.post("/api/query", json={"query": "UPDATE Student SET CGPA = 0"})
        self.assertEqual(legacy_write.status_code, 400)
        count_after = self.client.post(
            "/api/query/evaluate",
            json=self.query_payload("SELECT COUNT(*) AS total FROM Student"),
        ).get_json()["rows"][0][0]
        self.assertEqual(count_after, baseline)

        confirmation = self.client.post("/api/query/confirm", json={"token": "anything"})
        self.assertEqual(confirmation.status_code, 410)
        reset = self.client.post("/api/reset")
        self.assertEqual(reset.status_code, 403)

    def test_cors_is_limited_to_configured_local_frontend_origins(self):
        allowed = self.client.get("/api/topics", headers={"Origin": "http://localhost:5173"})
        self.assertEqual(allowed.headers.get("Access-Control-Allow-Origin"), "http://localhost:5173")

        blocked = self.client.get("/api/topics", headers={"Origin": "https://attacker.example"})
        self.assertIsNone(blocked.headers.get("Access-Control-Allow-Origin"))

        preflight = self.client.options(
            "/api/query/evaluate",
            headers={
                "Origin": "http://localhost:5173",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "content-type",
            },
        )
        self.assertEqual(preflight.headers.get("Access-Control-Allow-Origin"), "http://localhost:5173")
        self.assertIn("POST", preflight.headers.get("Access-Control-Allow-Methods", ""))
        self.assertIn("content-type", preflight.headers.get("Access-Control-Allow-Headers", "").casefold())

    def test_compare_dialects_does_not_add_an_unneeded_backend_route(self):
        paths = {rule.rule for rule in app.url_map.iter_rules()}
        self.assertNotIn("/api/query/compare", paths)
        self.assertEqual(self.client.post("/api/query/compare", json={}).status_code, 404)


if __name__ == "__main__":
    unittest.main()
