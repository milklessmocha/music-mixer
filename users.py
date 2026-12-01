"""Who may use the bot: a SQLite table of Telegram user ids with a role, plus the owner from OWNER_ID. The owner is
always an admin and can't be removed or changed, so a lost or broken database never locks them out."""
import os
import sqlite3
from datetime import datetime, timezone

ROLES = ("admin", "user")
db = None
owner = None


def init(path, owner_id):
    """Open (or create) the database. On the very first start, ids still in ALLOWED_USERS become users."""
    global db, owner
    owner = int(owner_id)
    db = sqlite3.connect(path, isolation_level=None)  # autocommit: every change is saved at once
    db.row_factory = sqlite3.Row
    db.execute("CREATE TABLE IF NOT EXISTS users (id INTEGER PRIMARY KEY, "
               "role TEXT NOT NULL CHECK (role IN ('admin', 'user')), name TEXT, added_by INTEGER, added_at TEXT)")
    if not db.execute("SELECT 1 FROM users LIMIT 1").fetchone():
        for x in os.environ.get("ALLOWED_USERS", "").split(","):
            if x.strip().isdigit() and int(x) != owner:
                add(int(x), "user", None, owner)


def role(user_id):
    """'admin', 'user', or None for someone who may not use the bot."""
    if user_id == owner:
        return "admin"
    row = db.execute("SELECT role FROM users WHERE id = ?", (user_id,)).fetchone()
    return row["role"] if row else None


def add(user_id, new_role, name, added_by):
    """Add a user, or change the role (and name, if given) of an existing one. Returns the previous role or None."""
    if user_id == owner:
        raise ValueError("That's the owner, who is always an admin.")
    if new_role not in ROLES:
        raise ValueError(f"The role must be one of: {', '.join(ROLES)}.")
    before = role(user_id)
    db.execute("INSERT INTO users VALUES (?, ?, ?, ?, ?) ON CONFLICT (id) DO UPDATE SET role = excluded.role, "
               "name = COALESCE(excluded.name, users.name)",
               (user_id, new_role, name, added_by, datetime.now(timezone.utc).isoformat(timespec="seconds")))
    return before


def remove(user_id):
    """Remove a user. Returns whether there was one."""
    if user_id == owner:
        raise ValueError("The owner can't be removed.")
    return db.execute("DELETE FROM users WHERE id = ?", (user_id,)).rowcount > 0


def all_users():
    """Stored users, admins first, then by when they were added. The owner is not in the table."""
    return db.execute("SELECT * FROM users ORDER BY role = 'user', added_at").fetchall()
