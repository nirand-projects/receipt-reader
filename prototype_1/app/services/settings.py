"""App-wide values, and the spreadsheet test shown on the Settings page."""

from datetime import datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.jobs import handler
from app.models import Job, Setting
from app.services import sheets
from app.services.google import GoogleError

SPREADSHEET = "spreadsheet"  # {"id", "title"}
SHEET_TEST = "sheet_test"
TEST_ID = "TEST"


def get(db: Session, key: str) -> dict | None:
    row = db.get(Setting, key)
    return row.value if row else None


def put(db: Session, key: str, value: dict) -> None:
    db.merge(Setting(key=key, value=value))
    db.commit()


def last_test(db: Session) -> Job | None:
    return db.scalar(select(Job).where(Job.kind == SHEET_TEST).order_by(Job.created_at.desc()).limit(1))


@handler(SHEET_TEST)
def run_test(db: Session, job: Job, ctx) -> None:
    """Write one row with amount 0. Running it again updates the same row."""
    chosen = get(db, SPREADSHEET)
    if not chosen:
        raise GoogleError("No spreadsheet chosen yet.")
    now = datetime.now().replace(microsecond=0)
    done = sheets.sync_receipt(ctx.runner.google, chosen["id"], TEST_ID, [{
        "Line ID": f"{TEST_ID}-01", "Receipt ID": TEST_ID, "Date": now.date(), "Vendor": "Receipt reader",
        "Description": "ทดสอบ / connection test (safe to delete)", "Qty": 1, "Net amount": Decimal(0),
        "Type": "test", "Sent at": now}])
    job.message = "Added the test row." if done["added"] else "Updated the existing test row, no duplicate."
