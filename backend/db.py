import sqlite3
from contextlib import contextmanager
from backend.config import DB_PATH


def get_connection():
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


@contextmanager
def get_db():
    conn = get_connection()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db():
    with get_db() as conn:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS jobs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                company TEXT NOT NULL,
                location TEXT,
                date_posted TEXT,
                date_scraped TEXT DEFAULT (datetime('now')),
                jd_text TEXT,
                apply_url TEXT,
                salary TEXT,
                source TEXT NOT NULL,
                experience_range TEXT,
                ats_score REAL,
                status TEXT DEFAULT 'new',
                UNIQUE(company, title, source)
            );

            CREATE TABLE IF NOT EXISTS applications (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                job_id INTEGER REFERENCES jobs(id),
                date_applied TEXT DEFAULT (datetime('now')),
                status TEXT DEFAULT 'Applied',
                resume_version TEXT,
                score REAL,
                contact TEXT,
                notes TEXT,
                follow_up_date TEXT,
                company TEXT NOT NULL,
                role TEXT NOT NULL,
                source TEXT
            );

            CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status);
            CREATE INDEX IF NOT EXISTS idx_jobs_source ON jobs(source);
            CREATE INDEX IF NOT EXISTS idx_applications_status ON applications(status);
        """)
