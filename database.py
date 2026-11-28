import os
import sqlite3
from pathlib import Path


BASE_DIR = Path(__file__).resolve().parent
DATABASE = Path(
    os.getenv("DATABASE_PATH", str(BASE_DIR / "database" / "learning.db"))
).expanduser()


def get_connection():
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

    cursor.executemany(
        "INSERT INTO Department (DepartmentID, DepartmentName) VALUES (?, ?);",
        [
            (10, "Computer Science & Engineering"),
            (20, "Electrical & Electronic Engineering"),
            (30, "Business Administration"),
        ],
    )

    cursor.executemany(
        "INSERT INTO Student (StudentID, Name, Email, CGPA, DepartmentID) VALUES (?, ?, ?, ?, ?);",
        [
            (101, "Amina", "amina@demo.edu", 3.75, 10),
            (102, "Rafi", "rafi@demo.edu", 3.20, 20),
            (103, "Nadia", "nadia@demo.edu", 3.55, 10),
            (104, "Sami", "sami@demo.edu", 3.42, 30),
            (105, "Tuhin", "tuhin@demo.edu", 3.90, 20),
        ],
    )

    cursor.executemany(
        "INSERT INTO Course (CourseID, CourseName, Credit, DepartmentID, PrerequisiteCourseID) VALUES (?, ?, ?, ?, ?);",
        [
            ("CSE-1101", "Structured Programming", 3.0, 10, None),
            ("CSE-2201", "Database Management Systems", 3.0, 10, "CSE-1101"),
            ("CSE-2203", "Computer Algorithms", 3.0, 10, "CSE-2201"),
            ("EEE-2101", "Digital Logic Design", 3.0, 20, None),
            ("BBA-1101", "Principles of Management", 3.0, 30, None),
        ],
    )

    cursor.executemany(
        "INSERT INTO Enrollment (EnrollmentID, StudentID, CourseID, Semester, EnrolledDate, Grade) VALUES (?, ?, ?, ?, ?, ?);",
        [
            (1, 101, "CSE-2201", "Fall-2026", "2026-09-01", "A"),
            (2, 101, "CSE-2203", "Fall-2026", "2026-09-02", "A-"),
            (3, 102, "EEE-2101", "Fall-2026", "2026-09-03", "B+"),
            (4, 103, "CSE-2201", "Fall-2026", "2026-09-04", "A-"),
            (5, 105, "EEE-2101", "Fall-2026", "2026-09-05", "A+"),
            (6, 104, "BBA-1101", "Spring-2027", "2027-01-15", None),
        ],
    )

    cursor.executemany(
        "INSERT INTO Teacher (TeacherID, Name, Designation, DepartmentID, Salary) VALUES (?, ?, ?, ?, ?);",
        [
            (501, "Dr. Farhana Rahman", "Associate Professor", 10, 125000),
            (502, "Tanvir Ahmed", "Assistant Professor", 20, 105000),
            (503, "Nusrat Jahan", "Lecturer", 30, 82000),
            (504, "Dr. Mahmudul Hasan", "Professor", 10, 148000),
        ],
    )


def initialize_database():
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='Department';"
        )
        if cursor.fetchone() is None:
            _seed_schema(cursor)
            conn.commit()
    finally:
        conn.close()


def reset_database():
    """Reset the synthetic sample data. Intended for local tests, not exposed over HTTP."""
    conn = get_connection()
    try:
        _seed_schema(conn.cursor())
        conn.commit()
    finally:
        conn.close()


if __name__ == "__main__":
    initialize_database()
    print(f"Database initialized successfully at {DATABASE}")
