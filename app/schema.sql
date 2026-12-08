-- Database schema. Every statement must be safe to run again
-- (CREATE TABLE IF NOT EXISTS), because init_db runs at every app start.
-- Later units add their tables here.

-- Members (REQ-001). Email addresses are unique, ignoring case (Q-020).
CREATE TABLE IF NOT EXISTS members (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    email TEXT NOT NULL UNIQUE COLLATE NOCASE,
    phone TEXT NOT NULL,
    home_address TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- Tools in the catalog (REQ-005). Tools are loaded outside the website
-- (ASM-001, Q-003). `photo` is a file name under app/static/photos/ (Q-019).
-- The allowed categories and statuses are also listed in app/tools.py.
CREATE TABLE IF NOT EXISTS tools (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    photo TEXT NOT NULL,
    description TEXT NOT NULL,
    category TEXT NOT NULL CHECK (
        category IN ('Garden', 'Power tools', 'Hand tools', 'Ladders', 'Other')
    ),
    status TEXT NOT NULL DEFAULT 'available' CHECK (
        status IN ('available', 'reserved', 'borrowed', 'in_repair')
    )
);

-- Reservations (REQ-008). `reserved_at` is when the reservation was made,
-- as an ISO 8601 UTC timestamp; U-008 uses it to end reservations after 2 days.
CREATE TABLE IF NOT EXISTS reservations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tool_id INTEGER NOT NULL REFERENCES tools (id),
    member_id INTEGER NOT NULL REFERENCES members (id),
    reserved_at TEXT NOT NULL
);
