"""Create (or reset) the local SQLite database with 30 fictional PI cases.

uv run python scripts/seed_db.py
"""

from pi_toolkit.config import database_path
from pi_toolkit.db import connect, upcoming_deadlines
from pi_toolkit.seed import seed

if __name__ == "__main__":
    path = database_path()
    conn = connect(path)
    count = seed(conn)
    soon = upcoming_deadlines(conn, days=30)
    print(f"Seeded {count} fictional cases into {path}")
    print(f"{len(soon)} open deadlines in the next 30 days (or overdue).")
