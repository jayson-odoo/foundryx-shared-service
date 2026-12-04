"""Events relay DB foundation - schema-isolated metadata (``app_events_relay``).

Separate declarative base so core Alembic never sees these tables. Cross-schema
references into core (tenants, connections) are plain indexed columns (BL-030).
Every table carries ``tenant_id`` and every query filters it.
"""
from sqlalchemy.orm import declarative_base

EVENTS_RELAY_SCHEMA = "app_events_relay"

EventsRelayBase = declarative_base()
EventsRelayBase.metadata.schema = EVENTS_RELAY_SCHEMA
