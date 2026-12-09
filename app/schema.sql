-- Database schema. Every statement must be safe to run again
-- (CREATE TABLE IF NOT EXISTS), because init_db runs at every app start.
-- Later units add their tables here.

-- Members (REQ-001). Email addresses are unique, ignoring case (Q-020).
-- `address_verified` and `address_verified_on` (an ISO 8601 date) record the
-- front desk's proof-of-address check (REQ-004, DEC-002); nothing about the
-- proof document itself is stored. init_db adds these two columns to
-- databases created before them (see ADDED_COLUMNS in app/db.py).
CREATE TABLE IF NOT EXISTS members (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    email TEXT NOT NULL UNIQUE COLLATE NOCASE,
    phone TEXT NOT NULL,
    home_address TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    address_verified INTEGER NOT NULL DEFAULT 0,
    address_verified_on TEXT
);

-- Tools in the catalog (REQ-005). Tools are loaded outside the website
-- (ASM-001, Q-003). `photo` is a file name under app/static/photos/ (Q-019).
-- The allowed categories and statuses are also listed in app/tools.py.
-- Databases created before Cleaning was a category are rebuilt by
-- db.allow_all_tool_categories().
CREATE TABLE IF NOT EXISTS tools (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    photo TEXT NOT NULL,
    description TEXT NOT NULL,
    category TEXT NOT NULL CHECK (
        category IN (
            'Garden', 'Power tools', 'Hand tools', 'Ladders', 'Cleaning', 'Other'
        )
    ),
    status TEXT NOT NULL DEFAULT 'available' CHECK (
        status IN ('available', 'reserved', 'borrowed', 'in_repair')
    )
);

-- Volunteer accounts (REQ-020). Q-017 (assumption): a volunteer account is
-- separate from member accounts, with its own email address and password,
-- and logs in on the same login page. Accounts are created by U-024.
-- REQ-021 (DEC-008): the coordinator is a volunteer with `is_coordinator`
-- set; a deactivated volunteer has `active` = 0 and can no longer log in.
-- Databases created before these two columns existed get them from
-- db.add_missing_columns().
CREATE TABLE IF NOT EXISTS volunteers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    email TEXT NOT NULL UNIQUE COLLATE NOCASE,
    password_hash TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    is_coordinator INTEGER NOT NULL DEFAULT 0,
    active INTEGER NOT NULL DEFAULT 1
);

-- Reservations (REQ-008). `reserved_at` is when the reservation was made,
-- as an ISO 8601 UTC timestamp; U-008 uses it to end reservations after 2 days.
-- `deposit_due` is 1 for a power-tool reservation made from the waiting list
-- (REQ-014, DEC-006): its deposit is paid afterwards through the link in the
-- email, and the tool cannot be picked up until a 'paid' row in `deposits`
-- points to the reservation. Databases created before this column existed
-- get it from db.add_missing_columns().
CREATE TABLE IF NOT EXISTS reservations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tool_id INTEGER NOT NULL REFERENCES tools (id),
    member_id INTEGER NOT NULL REFERENCES members (id),
    reserved_at TEXT NOT NULL,
    deposit_due INTEGER NOT NULL DEFAULT 0
);

-- Waiting lists (REQ-017). One row per member waiting for a tool; a member
-- is on a tool's list at most once. The list is ordered by `id` (the order
-- of joining); U-016 hands the tool to the first member in line (REQ-026).
CREATE TABLE IF NOT EXISTS waiting_list (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tool_id INTEGER NOT NULL REFERENCES tools (id),
    member_id INTEGER NOT NULL REFERENCES members (id),
    joined_at TEXT NOT NULL,
    UNIQUE (tool_id, member_id)
);

-- Loans (REQ-018, REQ-010). A loan starts when a volunteer marks a reserved
-- tool as picked up, for the member who reserved it. `picked_up_at` and
-- `returned_at` are ISO 8601 UTC timestamps; `due_date` is an ISO 8601 date
-- (ASM-004, Q-006: 14 days after the pickup day). A loan is current while
-- `returned_at` is NULL.
CREATE TABLE IF NOT EXISTS loans (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tool_id INTEGER NOT NULL REFERENCES tools (id),
    member_id INTEGER NOT NULL REFERENCES members (id),
    reservation_id INTEGER NOT NULL REFERENCES reservations (id),
    picked_up_at TEXT NOT NULL,
    due_date TEXT NOT NULL,
    returned_at TEXT
);

-- Outbox of emails produced by the website (REQ-026). An email is
-- "produced" when it is recorded here; `sent_at` stays NULL until real
-- delivery (U-018, held by Q-013) sends it. `created_at` is an ISO 8601 UTC
-- timestamp.
CREATE TABLE IF NOT EXISTS outbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    member_id INTEGER NOT NULL REFERENCES members (id),
    to_address TEXT NOT NULL,
    subject TEXT NOT NULL,
    body TEXT NOT NULL,
    created_at TEXT NOT NULL,
    sent_at TEXT
);

-- Loan extensions (REQ-011). A loan can be extended once: one row per
-- extended loan. Extending moves `loans.due_date` 14 days later, so
-- `loans.due_date` is always the current due date.
CREATE TABLE IF NOT EXISTS loan_extensions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    loan_id INTEGER NOT NULL UNIQUE REFERENCES loans (id),
    extended_at TEXT NOT NULL
);

-- Damage notes (REQ-019). A volunteer who marks a tool as returned damaged
-- writes a note; the tool then has the status 'in_repair' until a volunteer
-- marks it as repaired (ASM-008, Q-015), which sets `repaired_at`.
-- `loan_id` is the loan that ended with the damaged return. `created_at`
-- and `repaired_at` are ISO 8601 UTC timestamps.
CREATE TABLE IF NOT EXISTS damage_notes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tool_id INTEGER NOT NULL REFERENCES tools (id),
    loan_id INTEGER REFERENCES loans (id),
    volunteer_id INTEGER REFERENCES volunteers (id),
    note TEXT NOT NULL,
    created_at TEXT NOT NULL,
    repaired_at TEXT
);

-- Outbox of produced emails (REQ-015, REQ-026). Producing an email records
-- it here; delivering it through the email service is U-018 (REQ-016), which
-- can set `sent_at` once an email is delivered. `created_at` is an ISO 8601
-- UTC timestamp.
CREATE TABLE IF NOT EXISTS emails (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    member_id INTEGER NOT NULL REFERENCES members (id),
    to_address TEXT NOT NULL,
    subject TEXT NOT NULL,
    body TEXT NOT NULL,
    created_at TEXT NOT NULL,
    sent_at TEXT
);

-- Deposits for power-tool reservations (REQ-012), paid by card through
-- Stripe Checkout (DEC-003). One row per checkout opened. `status` is
-- 'pending' while the member is on Stripe's page, then 'paid' (payment
-- captured, `reservation_id` set), 'cancelled' or 'failed'; 'processing' is
-- short-lived while the return from Stripe is handled. `payment_id` is the
-- Stripe PaymentIntent id, which refunds (U-020) use. `amount_cents` and
-- `currency` are what was charged (DEC-004). Times are ISO 8601 UTC.
-- When the member's account is deleted, the row is kept with `member_id` and
-- `reservation_id` set to NULL (REQ-003, DEC-009). Databases created while
-- `member_id` was NOT NULL are rebuilt by db.allow_null_deposit_member().
CREATE TABLE IF NOT EXISTS deposits (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    checkout_session_id TEXT NOT NULL UNIQUE,
    tool_id INTEGER NOT NULL REFERENCES tools (id),
    member_id INTEGER REFERENCES members (id),
    amount_cents INTEGER NOT NULL,
    currency TEXT NOT NULL,
    status TEXT NOT NULL CHECK (
        status IN ('pending', 'processing', 'paid', 'cancelled', 'failed')
    ),
    payment_id TEXT,
    reservation_id INTEGER REFERENCES reservations (id),
    created_at TEXT NOT NULL,
    paid_at TEXT
);

-- Deposit refunds (REQ-013, DEC-005): at most one per deposit. `kept_cents`
-- is what a volunteer kept for damage (0 unless returned damaged) and
-- `refunded_cents` the rest, sent back through Stripe. `status` is
-- 'refunded' (`refund_id` is Stripe's refund id), 'kept' (the whole deposit
-- was kept, nothing to refund), 'failed' (Stripe could not refund, Q-026) or
-- 'processing' while the refund is being made. Times are ISO 8601 UTC.
CREATE TABLE IF NOT EXISTS deposit_refunds (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    deposit_id INTEGER NOT NULL UNIQUE REFERENCES deposits (id),
    kept_cents INTEGER NOT NULL,
    refunded_cents INTEGER NOT NULL,
    status TEXT NOT NULL CHECK (
        status IN ('processing', 'refunded', 'kept', 'failed')
    ),
    refund_id TEXT,
    created_at TEXT NOT NULL
);

-- Due-date reminders already produced (REQ-015): at most one per loan and
-- due date, so running the reminder job again never produces the same
-- reminder twice (Q-018). An extended loan has a new due date and gets its
-- own reminder for it.
CREATE TABLE IF NOT EXISTS loan_reminders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    loan_id INTEGER NOT NULL REFERENCES loans (id),
    due_date TEXT NOT NULL,
    email_id INTEGER NOT NULL REFERENCES emails (id),
    UNIQUE (loan_id, due_date)
);

-- Account closing requests (REQ-003, DEC-001). A member who asks to close
-- their account while they still have a tool out keeps it until the last
-- tool is returned; this row records the request until then. `requested_at`
-- is an ISO 8601 UTC timestamp.
CREATE TABLE IF NOT EXISTS account_closures (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    member_id INTEGER NOT NULL UNIQUE REFERENCES members (id),
    requested_at TEXT NOT NULL
);
