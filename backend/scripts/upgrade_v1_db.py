"""One-off upgrade for databases created by SECURIX v1 (create_all, no migrations).

Adds the columns introduced in v2 and creates the new tables; existing rows keep
working (legacy plaintext identity fields are still readable and are encrypted the
next time they are written). Idempotent - safe to run twice.
Usage:  DATABASE_URL=... python scripts/upgrade_v1_db.py
After this run `alembic stamp 0001` so future migrations apply cleanly.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
os.environ.setdefault("SECURIX_SECRET_KEY", "migration-only")
os.environ.setdefault("SECURIX_DATA_KEY", "migration-only")

from sqlalchemy import inspect, text  # noqa: E402

from app import bank_models, fraud_models, models  # noqa: E402,F401
from app.database import Base, engine  # noqa: E402

ADD = {
    "users": {"failed_logins": "INTEGER DEFAULT 0", "locked_until": "TIMESTAMP", "customer_ref": "VARCHAR"},
    "audit_logs": {"seq": "INTEGER", "prev_hash": "VARCHAR", "entry_hash": "VARCHAR"},
    "verifications": {"pad_score": "FLOAT DEFAULT 0", "pad_indicators": "TEXT DEFAULT ''",
                      "synthetic_identity_score": "FLOAT DEFAULT 0", "synthetic_identity_indicators": "TEXT DEFAULT ''"},
}

Base.metadata.create_all(bind=engine)  # new tables only; existing ones untouched
insp = inspect(engine)
with engine.begin() as conn:
    for table, cols in ADD.items():
        have = {c["name"] for c in insp.get_columns(table)}
        for name, ddl in cols.items():
            if name not in have:
                conn.execute(text(f'ALTER TABLE {table} ADD COLUMN {name} {ddl}'))
                print(f"added {table}.{name}")
print("done. Run: alembic stamp 0001")
