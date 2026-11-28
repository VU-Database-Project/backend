import os
from datetime import date

import psycopg2


DATABASE_ERRORS = (psycopg2.Error,)


def is_postgres() -> bool:
    return bool((os.environ.get("DATABASE_URL") or "").strip())


def get_connection():
    database_url = (os.environ.get("DATABASE_URL") or "").strip()
    if not database_url:
        raise RuntimeError(
            "DATABASE_URL is required; SQLite and JSON database fallbacks are disabled."
        )
    return psycopg2.connect(
        database_url,
        connect_timeout=5,
        options="-c search_path=public",
        sslmode="require",
    )


def _seed_rows(cursor) -> None:
    statements = [
        (
            "INSERT INTO department (departmentid, departmentname) "
            "VALUES (%s, %s) "
            "ON CONFLICT DO NOTHING;",
            [
                (10, "Computer Science & Engineering"),
                (20, "Electrical & Electronic Engineering"),
                (30, "Business Administration"),
            ],
        ),
        (
            "INSERT INTO student "
            "(studentid, name, email, cgpa, departmentid) "
            "VALUES (%s, %s, %s, %s, %s) ON CONFLICT DO NOTHING;",
            [
                (101, "Amina", "amina@demo.edu", 3.75, 10),
                (102, "Rafi", "rafi@demo.edu", 3.20, 20),
                (103, "Nadia", "nadia@demo.edu", 3.55, 10),
                (104, "Sami", "sami@demo.edu", 3.42, 30),
                (105, "Tuhin", "tuhin@demo.edu", 3.90, 20),
            ],
        ),
        (
            "INSERT INTO course "
            "(courseid, coursename, credit, departmentid, prerequisitecourseid) "
            "VALUES (%s, %s, %s, %s, %s) ON CONFLICT DO NOTHING;",
            [
                ("CSE-1101", "Structured Programming", 3.0, 10, None),
                ("CSE-2201", "Database Management Systems", 3.0, 10, "CSE-1101"),
                ("CSE-2203", "Computer Algorithms", 3.0, 10, "CSE-2201"),
                ("EEE-2101", "Digital Logic Design", 3.0, 20, None),
                ("BBA-1101", "Principles of Management", 3.0, 30, None),
            ],
        ),
        (
            "INSERT INTO enrollment "
            "(enrollmentid, studentid, courseid, semester, enrolleddate, grade) "
            "VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING;",
            [
                (1, 101, "CSE-2201", "Fall-2026", date(2026, 9, 1), "A"),
                (2, 101, "CSE-2203", "Fall-2026", date(2026, 9, 2), "A-"),
                (3, 102, "EEE-2101", "Fall-2026", date(2026, 9, 3), "B+"),
                (4, 103, "CSE-2201", "Fall-2026", date(2026, 9, 4), "A-"),
                (5, 105, "EEE-2101", "Fall-2026", date(2026, 9, 5), "A+"),
                (6, 104, "BBA-1101", "Spring-2027", date(2027, 1, 15), None),
            ],
        ),
        (
            "INSERT INTO teacher "
            "(teacherid, name, designation, departmentid, salary) "
            "VALUES (%s, %s, %s, %s, %s) ON CONFLICT DO NOTHING;",
            [
                (501, "Dr. Farhana Rahman", "Associate Professor", 10, 125000),
                (502, "Tanvir Ahmed", "Assistant Professor", 20, 105000),
                (503, "Nusrat Jahan", "Lecturer", 30, 82000),
                (504, "Dr. Mahmudul Hasan", "Professor", 10, 148000),
            ],
        ),
    ]

    for statement, rows in statements:
        cursor.executemany(statement, rows)


def _assert_relation_type(cursor, relation_name: str, expected_type: str) -> None:
    cursor.execute(
        """
        SELECT table_name, table_type
        FROM information_schema.tables
        WHERE table_schema = 'public'
          AND lower(table_name) = lower(%s)
        """,
        (relation_name,),
    )
    matches = cursor.fetchall()
    if not matches:
        return
    if len(matches) != 1 or matches[0][0] != relation_name:
        raise RuntimeError(
            f"Found a case-variant of public.{relation_name}; "
            "rename it manually before starting the PostgreSQL backend."
        )
    if matches[0][1] != expected_type:
        raise RuntimeError(
            f"public.{relation_name} exists as {matches[0][1]}, "
            f"not {expected_type}; refusing to replace it."
        )


def _has_single_column_constraint(
    cursor, table_name: str, column_name: str, constraint_type: str
) -> bool:
    cursor.execute(
        """
        SELECT EXISTS (
            SELECT 1
            FROM information_schema.table_constraints AS tc
            JOIN information_schema.key_column_usage AS kcu
              USING (constraint_catalog, constraint_schema, constraint_name,
                     table_schema, table_name)
            WHERE tc.table_schema = 'public'
              AND tc.table_name = %s
              AND tc.constraint_type = %s
            GROUP BY tc.constraint_name
            HAVING COUNT(*) = 1 AND MIN(kcu.column_name) = %s
        )
        """,
        (table_name, constraint_type, column_name),
    )
    return bool(cursor.fetchone()[0])


def _has_foreign_key(
    cursor,
    table_name: str,
    column_name: str,
    referenced_table: str,
    referenced_column: str,
) -> bool:
    cursor.execute(
        """
        SELECT EXISTS (
            SELECT 1
            FROM information_schema.table_constraints AS tc
            JOIN information_schema.key_column_usage AS kcu
              USING (constraint_catalog, constraint_schema, constraint_name,
                     table_schema, table_name)
            JOIN information_schema.constraint_column_usage AS ccu
              USING (constraint_catalog, constraint_schema, constraint_name)
            WHERE tc.constraint_type = 'FOREIGN KEY'
              AND tc.table_schema = 'public'
              AND tc.table_name = %s
              AND kcu.column_name = %s
              AND ccu.table_schema = 'public'
              AND ccu.table_name = %s
              AND ccu.column_name = %s
            GROUP BY tc.constraint_name
            HAVING COUNT(*) = 1
        )
        """,
        (table_name, column_name, referenced_table, referenced_column),
    )
    return bool(cursor.fetchone()[0])


def _ensure_constraints(cursor) -> None:
    primary_keys = (
        ("department", "departmentid"),
        ("student", "studentid"),
        ("course", "courseid"),
        ("enrollment", "enrollmentid"),
        ("teacher", "teacherid"),
    )
    for table_name, column_name in primary_keys:
        if not _has_single_column_constraint(
            cursor, table_name, column_name, "PRIMARY KEY"
        ):
            cursor.execute(
                f"ALTER TABLE public.{table_name} "
                f"ADD CONSTRAINT pk_{table_name} PRIMARY KEY ({column_name})"
            )

    if not _has_single_column_constraint(cursor, "student", "email", "UNIQUE"):
        cursor.execute(
            "ALTER TABLE public.student "
            "ADD CONSTRAINT uq_student_email UNIQUE (email)"
        )

    foreign_keys = (
        ("student", "departmentid", "department", "departmentid"),
        ("course", "departmentid", "department", "departmentid"),
        ("course", "prerequisitecourseid", "course", "courseid"),
        ("enrollment", "studentid", "student", "studentid"),
        ("enrollment", "courseid", "course", "courseid"),
        ("teacher", "departmentid", "department", "departmentid"),
    )
    for table_name, column_name, referenced_table, referenced_column in foreign_keys:
        if _has_foreign_key(
            cursor,
            table_name,
            column_name,
            referenced_table,
            referenced_column,
        ):
            continue
        constraint_name = f"fk_{table_name}_{column_name}"
        cursor.execute(
            f"ALTER TABLE public.{table_name} "
            f"ADD CONSTRAINT {constraint_name} "
            f"FOREIGN KEY ({column_name}) "
            f"REFERENCES public.{referenced_table} ({referenced_column}) NOT VALID"
        )
        cursor.execute(
            f"ALTER TABLE public.{table_name} "
            f"VALIDATE CONSTRAINT {constraint_name}"
        )


def _validate_required_columns(cursor) -> None:
    expected_types = {
        "department": {
            "departmentid": {"smallint", "integer", "bigint"},
            "departmentname": {"character varying", "text", "character"},
        },
        "student": {
            "studentid": {"smallint", "integer", "bigint"},
            "name": {"character varying", "text", "character"},
            "email": {"character varying", "text", "character"},
            "cgpa": {"numeric", "real", "double precision"},
            "departmentid": {"smallint", "integer", "bigint"},
        },
        "course": {
            "courseid": {"character varying", "text", "character"},
            "coursename": {"character varying", "text", "character"},
            "credit": {"numeric", "real", "double precision"},
            "departmentid": {"smallint", "integer", "bigint"},
            "prerequisitecourseid": {"character varying", "text", "character"},
        },
        "enrollment": {
            "enrollmentid": {"smallint", "integer", "bigint"},
            "studentid": {"smallint", "integer", "bigint"},
            "courseid": {"character varying", "text", "character"},
            "semester": {"character varying", "text", "character"},
            "enrolleddate": {"date"},
            "grade": {"character varying", "text", "character"},
        },
        "teacher": {
            "teacherid": {"smallint", "integer", "bigint"},
            "name": {"character varying", "text", "character"},
            "designation": {"character varying", "text", "character"},
            "departmentid": {"smallint", "integer", "bigint"},
            "salary": {"numeric", "real", "double precision"},
        },
    }
    cursor.execute(
        """
        SELECT table_name, column_name, data_type, is_nullable
        FROM information_schema.columns
        WHERE table_schema = 'public'
          AND table_name = ANY(%s)
        """,
        (list(expected_types),),
    )
    actual_types = {
        (table_name, column_name): (data_type, is_nullable)
        for table_name, column_name, data_type, is_nullable in cursor.fetchall()
    }
    nullable_columns = {
        ("course", "prerequisitecourseid"),
        ("enrollment", "grade"),
    }
    issues = []
    for table_name, columns in expected_types.items():
        for column_name, compatible_types in columns.items():
            actual_column = actual_types.get((table_name, column_name))
            if actual_column is None:
                issues.append(f"{table_name}.{column_name} is missing")
                continue
            actual_type, is_nullable = actual_column
            if actual_type not in compatible_types:
                issues.append(
                    f"{table_name}.{column_name} has incompatible type {actual_type}"
                )
            elif (table_name, column_name) not in nullable_columns and is_nullable == "YES":
                cursor.execute(
                    f"SELECT EXISTS (SELECT 1 FROM public.{table_name} "
                    f"WHERE {column_name} IS NULL)"
                )
                if cursor.fetchone()[0]:
                    issues.append(
                        f"{table_name}.{column_name} contains NULL values"
                    )
                else:
                    cursor.execute(
                        f"ALTER TABLE public.{table_name} "
                        f"ALTER COLUMN {column_name} SET NOT NULL"
                    )
    if issues:
        raise RuntimeError(
            "Existing PostgreSQL schema needs a manual, data-preserving migration: "
            + "; ".join(issues)
        )


def _initialize_postgres(conn) -> None:
    cursor = conn.cursor()
    for relation_name in (
        "department",
        "student",
        "course",
        "enrollment",
        "teacher",
        "honorstudents",
    ):
        _assert_relation_type(
            cursor,
            relation_name,
            "VIEW" if relation_name == "honorstudents" else "BASE TABLE",
        )

    schema_statements = [
        """
        CREATE TABLE IF NOT EXISTS department (
            departmentid INTEGER CONSTRAINT pk_department PRIMARY KEY,
            departmentname VARCHAR(100) NOT NULL
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS student (
            studentid INTEGER CONSTRAINT pk_student PRIMARY KEY,
            name VARCHAR(100) NOT NULL,
            email VARCHAR(150) NOT NULL UNIQUE,
            cgpa NUMERIC(3,2) NOT NULL,
            departmentid INTEGER NOT NULL REFERENCES department(departmentid)
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS course (
            courseid VARCHAR(20) CONSTRAINT pk_course PRIMARY KEY,
            coursename VARCHAR(150) NOT NULL,
            credit NUMERIC(2,1) NOT NULL,
            departmentid INTEGER NOT NULL REFERENCES department(departmentid),
            prerequisitecourseid VARCHAR(20) REFERENCES course(courseid)
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS enrollment (
            enrollmentid INTEGER CONSTRAINT pk_enrollment PRIMARY KEY,
            studentid INTEGER NOT NULL REFERENCES student(studentid),
            courseid VARCHAR(20) NOT NULL REFERENCES course(courseid),
            semester VARCHAR(20) NOT NULL,
            enrolleddate DATE NOT NULL,
            grade VARCHAR(5)
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS teacher (
            teacherid INTEGER CONSTRAINT pk_teacher PRIMARY KEY,
            name VARCHAR(100) NOT NULL,
            designation VARCHAR(80) NOT NULL,
            departmentid INTEGER NOT NULL REFERENCES department(departmentid),
            salary NUMERIC(10,2) NOT NULL
        )
        """,
    ]
    for statement in schema_statements:
        cursor.execute(statement)

    cursor.execute(
        "ALTER TABLE public.course "
        "ADD COLUMN IF NOT EXISTS prerequisitecourseid VARCHAR(20)"
    )
    cursor.execute(
        "ALTER TABLE public.enrollment "
        "ADD COLUMN IF NOT EXISTS grade VARCHAR(5)"
    )
    _validate_required_columns(cursor)
    _ensure_constraints(cursor)

    for statement in (
        "CREATE INDEX IF NOT EXISTS ix_student_departmentid ON public.student (departmentid)",
        "CREATE INDEX IF NOT EXISTS ix_course_departmentid ON public.course (departmentid)",
        "CREATE INDEX IF NOT EXISTS ix_course_prerequisitecourseid ON public.course (prerequisitecourseid)",
        "CREATE INDEX IF NOT EXISTS ix_enrollment_studentid ON public.enrollment (studentid)",
        "CREATE INDEX IF NOT EXISTS ix_enrollment_courseid ON public.enrollment (courseid)",
        "CREATE INDEX IF NOT EXISTS ix_teacher_departmentid ON public.teacher (departmentid)",
    ):
        cursor.execute(statement)

    cursor.execute(
        """
        SELECT column_name
        FROM information_schema.columns
        WHERE table_schema = 'public' AND table_name = 'honorstudents'
        ORDER BY ordinal_position
        """
    )
    view_columns = [row[0] for row in cursor.fetchall()]
    if not view_columns:
        cursor.execute(
            """
            CREATE VIEW public.honorstudents AS
            SELECT studentid, name, cgpa, departmentid
            FROM public.student
            WHERE cgpa >= 3.50
            """
        )
    elif not {"studentid", "name", "cgpa", "departmentid"}.issubset(view_columns):
        raise RuntimeError(
            "Existing public.honorstudents view has incompatible columns; "
            "it was not replaced."
        )

    _seed_rows(cursor)
    cursor.close()


def initialize_database():
    conn = get_connection()
    try:
        with conn:
            _initialize_postgres(conn)
    finally:
        conn.close()


def reset_database():
    raise RuntimeError("Database reset is disabled to protect PostgreSQL data.")


if __name__ == "__main__":
    initialize_database()
    print("PostgreSQL database initialized successfully.")
