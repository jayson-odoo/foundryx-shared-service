"""How many old public designs the daily clean-up would remove now. Prints only the count and changes nothing.

    python -m scripts.planner3d_guest_designs_dry_run
"""
from app.database import SessionLocal
from modules.planner3d.studio_adapter import guest_cleanup


def main() -> None:
    db = SessionLocal()
    try:
        print(guest_cleanup.count(db))
    finally:
        db.close()


if __name__ == "__main__":
    main()
