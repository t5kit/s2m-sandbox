-- Database schema. Every statement must be safe to run again
-- (CREATE TABLE IF NOT EXISTS), because init_db runs at every app start.
-- Later units add their tables here.

-- Members (REQ-001). Email addresses are unique, ignoring case (Q-019).
CREATE TABLE IF NOT EXISTS members (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    email TEXT NOT NULL UNIQUE COLLATE NOCASE,
    phone TEXT NOT NULL,
    home_address TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
