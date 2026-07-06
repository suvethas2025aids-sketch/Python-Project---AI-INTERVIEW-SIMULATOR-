import sqlite3
import os

DB_PATH = os.path.join(os.path.dirname(__file__), "interview.db")

def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    conn = get_db()
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS users (
            id       INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT UNIQUE NOT NULL,
            password TEXT NOT NULL,
            created  TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS history (
            id        INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id   INTEGER NOT NULL,
            subject   TEXT,
            subtopic  TEXT,
            mode      TEXT,
            score     INTEGER,
            max_score INTEGER,
            pct       INTEGER,
            grade     TEXT,
            answered  INTEGER,
            total     INTEGER,
            created   TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(user_id) REFERENCES users(id)
        );
        CREATE TABLE IF NOT EXISTS question_cache (
            key       TEXT PRIMARY KEY,
            questions TEXT NOT NULL,
            created   TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
    """)
    conn.commit()
    conn.close()

init_db()
