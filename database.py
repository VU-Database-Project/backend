
import sqlite3
import os

DATABASE = os.getenv("DATABASE_PATH", os.path.join("database", "learning.db"))


def get_connection():
    os.makedirs("database", exist_ok=True)

    conn = sqlite3.connect(DATABASE)
    conn.row_factory = sqlite3.Row

    return conn


def initialize_database():
    conn = get_connection()
    cursor = conn.cursor()

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS students (
            id INTEGER PRIMARY KEY,
            name TEXT NOT NULL,
            department TEXT,
            age INTEGER,
            cgpa REAL
        )
    """)

    cursor.execute("""
        INSERT OR IGNORE INTO students
        (id, name, department, age, cgpa)
        VALUES
        (1, 'Emon', 'CSE', 22, 3.75),
        (2, 'Rahim', 'EEE', 23, 3.50),
        (3, 'Karim', 'CSE', 21, 3.90),
        (4, 'Sakib', 'BBA', 24, 3.40)
    """)

    conn.commit()
    conn.close()


def reset_database():
    conn = get_connection()
    cursor = conn.cursor()

    try:
        cursor.execute("DELETE FROM students")

        cursor.execute("""
            INSERT INTO students
            (id, name, department, age, cgpa)
            VALUES
            (1, 'Emon', 'CSE', 22, 3.75),
            (2, 'Rahim', 'EEE', 23, 3.50),
            (3, 'Karim', 'CSE', 21, 3.90),
            (4, 'Sakib', 'BBA', 24, 3.40)
        """)

        conn.commit()

    finally:
        conn.close()


if __name__ == "__main__":
    initialize_database()
    print("Database initialized successfully!")
