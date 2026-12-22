"""How many leads and deliveries the next lead clean-up would empty. Changes nothing.

    python -m scripts.lead_clean_up_count
"""
from __future__ import annotations


def main() -> None:
    from app.database import SessionLocal
    from modules.lead_capture.services.clean_up_service import count_due

    db = SessionLocal()
    try:
        leads, deliveries = count_due(db)
    finally:
        db.close()
    print(f"Leads due: {leads}")
    print(f"Deliveries due: {deliveries}")


if __name__ == "__main__":
    main()
