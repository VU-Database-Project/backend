import os
import sqlite3
from datetime import date
from pathlib import Path

import psycopg2


BASE_DIR = Path(__file__).resolve().parent
DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
DATABASE = Path(
    os.getenv("DATABASE_PATH", str(BASE_DIR / "database" / "learning.db"))
).expanduser()
DATABASE_ERRORS = (sqlite3.Error, psycopg2.Error)


def is_postgres() -> bool:
    return bool(DATABASE_URL)


def get_connection():
    if is_postgres():
        return psycopg2.connect(
            DATABASE_URL,
            connect_timeout=5,
            options="-c search_path=public",
        )

    DATABASE.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DATABASE), timeout=5.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA busy_timeout = 5000;")
    return conn


def _seed_schema(cursor):
    cursor.executescript(
        """
        DROP VIEW IF EXISTS HonorStudents;
        DROP TABLE IF EXISTS Enrollment;
        DROP TABLE IF EXISTS Teacher;
        DROP TABLE IF EXISTS Course;
        DROP TABLE IF EXISTS Student;
        DROP TABLE IF EXISTS Department;

        CREATE TABLE Department (
            DepartmentID INT PRIMARY KEY,
            DepartmentName VARCHAR(100) NOT NULL
        );

        CREATE TABLE Student (
            StudentID INT PRIMARY KEY,
            Name VARCHAR(100) NOT NULL,
            Email VARCHAR(150) NOT NULL UNIQUE,
            CGPA DECIMAL(3,2) NOT NULL,
            DepartmentID INT NOT NULL,
            FOREIGN KEY (DepartmentID) REFERENCES Department(DepartmentID)
        );

        CREATE TABLE Course (
            CourseID VARCHAR(20) PRIMARY KEY,
            CourseName VARCHAR(150) NOT NULL,
            Credit DECIMAL(2,1) NOT NULL,
            DepartmentID INT NOT NULL,
            PrerequisiteCourseID VARCHAR(20) NULL,
            FOREIGN KEY (DepartmentID) REFERENCES Department(DepartmentID),
            FOREIGN KEY (PrerequisiteCourseID) REFERENCES Course(CourseID)
        );

        CREATE TABLE Enrollment (
            EnrollmentID INT PRIMARY KEY,
            StudentID INT NOT NULL,
            CourseID VARCHAR(20) NOT NULL,
            Semester VARCHAR(20) NOT NULL,
            EnrolledDate DATE NOT NULL,
            Grade VARCHAR(5) NULL,
            FOREIGN KEY (StudentID) REFERENCES Student(StudentID),
            FOREIGN KEY (CourseID) REFERENCES Course(CourseID)
        );

        CREATE TABLE Teacher (
            TeacherID INT PRIMARY KEY,
            Name VARCHAR(100) NOT NULL,
            Designation VARCHAR(80) NOT NULL,
            DepartmentID INT NOT NULL,
            Salary DECIMAL(10,2) NOT NULL,
            FOREIGN KEY (DepartmentID) REFERENCES Department(DepartmentID)
        );

        CREATE VIEW HonorStudents AS
        SELECT StudentID, Name, CGPA, DepartmentID
        FROM Student
        WHERE CGPA >= 3.50;
        """
    )
    _seed_rows(cursor, "?")


def _seed_rows(cursor, placeholder: str) -> None:
    statements = [
        (
            f"INSERT INTO {('department' if is_postgres() else 'Department')} "
            f"(DepartmentID, DepartmentName) VALUES ({placeholder}, {placeholder}) "
            "ON CONFLICT DO NOTHING;",
            [
                (10, "Computer Science & Engineering"),
                (20, "Electrical & Electronic Engineering"),
                (30, "Business Administration"),
            ],
        ),
        (
            f"INSERT INTO {('student' if is_postgres() else 'Student')} "
            f"(StudentID, Name, Email, CGPA, DepartmentID) "
            f"VALUES ({', '.join([placeholder] * 5)}) ON CONFLICT DO NOTHING;",
            [
                (101, "Amina", "amina@demo.edu", 3.75, 10),
                (102, "Rafi", "rafi@demo.edu", 3.20, 20),
                (103, "Nadia", "nadia@demo.edu", 3.55, 10),
                (104, "Sami", "sami@demo.edu", 3.42, 30),
                (105, "Tuhin", "tuhin@demo.edu", 3.90, 20),
            ],
        ),
        (
            f"INSERT INTO {('course' if is_postgres() else 'Course')} "
            f"(CourseID, CourseName, Credit, DepartmentID, PrerequisiteCourseID) "
            f"VALUES ({', '.join([placeholder] * 5)}) ON CONFLICT DO NOTHING;",
            [
                ("CSE-1101", "Structured Programming", 3.0, 10, None),
                ("CSE-2201", "Database Management Systems", 3.0, 10, "CSE-1101"),
                ("CSE-2203", "Computer Algorithms", 3.0, 10, "CSE-2201"),
                ("EEE-2101", "Digital Logic Design", 3.0, 20, None),
                ("BBA-1101", "Principles of Management", 3.0, 30, None),
            ],
        ),
        (
            f"INSERT INTO {('enrollment' if is_postgres() else 'Enrollment')} "
            f"(EnrollmentID, StudentID, CourseID, Semester, EnrolledDate, Grade) "
            f"VALUES ({', '.join([placeholder] * 6)}) ON CONFLICT DO NOTHING;",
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
            f"INSERT INTO {('teacher' if is_postgres() else 'Teacher')} "
            f"(TeacherID, Name, Designation, DepartmentID, Salary) "
            f"VALUES ({', '.join([placeholder] * 5)}) ON CONFLICT DO NOTHING;",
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


def _initialize_postgres(conn) -> None:
    schema_statements = [
        """
        CREATE TABLE IF NOT EXISTS department (
            departmentid INTEGER PRIMARY KEY,
            departmentname VARCHAR(100) NOT NULL
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS student (
            studentid INTEGER PRIMARY KEY,
            name VARCHAR(100) NOT NULL,
            email VARCHAR(150) NOT NULL UNIQUE,
            cgpa NUMERIC(3,2) NOT NULL,
            departmentid INTEGER NOT NULL REFERENCES department(departmentid)
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS course (
            courseid VARCHAR(20) PRIMARY KEY,
            coursename VARCHAR(150) NOT NULL,
            credit NUMERIC(2,1) NOT NULL,
            departmentid INTEGER NOT NULL REFERENCES department(departmentid),
            prerequisitecourseid VARCHAR(20) REFERENCES course(courseid)
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS enrollment (
            enrollmentid INTEGER PRIMARY KEY,
            studentid INTEGER NOT NULL REFERENCES student(studentid),
            courseid VARCHAR(20) NOT NULL REFERENCES course(courseid),
            semester VARCHAR(20) NOT NULL,
            enrolleddate DATE NOT NULL,
            grade VARCHAR(5)
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS teacher (
            teacherid INTEGER PRIMARY KEY,
            name VARCHAR(100) NOT NULL,
            designation VARCHAR(80) NOT NULL,
            departmentid INTEGER NOT NULL REFERENCES department(departmentid),
            salary NUMERIC(10,2) NOT NULL
        )
        """,
        """
        CREATE OR REPLACE VIEW honorstudents AS
        SELECT studentid, name, cgpa, departmentid
        FROM student
        WHERE cgpa >= 3.50
        """,
    ]
    with conn.cursor() as cursor:
        for statement in schema_statements:
            cursor.execute(statement)
        _seed_rows(cursor, "%s")
    conn.commit()


def initialize_database():
    conn = get_connection()
    try:
        if is_postgres():
            _initialize_postgres(conn)
            return

        cursor = conn.cursor()
        cursor.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='Department';"
        )
        if cursor.fetchone() is None:
            _seed_schema(cursor)
            conn.commit()
    except DATABASE_ERRORS:
        conn.rollback()
        raise
    finally:
        conn.close()


def reset_database():
    """Reset the local SQLite sample data. PostgreSQL databases are never reset here."""
    if is_postgres():
        raise RuntimeError("Database reset is disabled for PostgreSQL databases.")

    conn = get_connection()
    try:
        _seed_schema(conn.cursor())
        conn.commit()
    finally:
        conn.close()


if __name__ == "__main__":
    initialize_database()
    print(f"Database initialized successfully using {'PostgreSQL' if is_postgres() else DATABASE}")
