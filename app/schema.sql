-- Database schema. Every statement must be safe to run again
-- (CREATE TABLE IF NOT EXISTS), because init_db runs at every app start.
-- Later units add their tables here.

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
