"""Who changed an integration connection, and when (its History tab).

Append-only. ``fields_json`` holds the NAMES of the changed fields, never a
value: a connection's fields include secrets. ``connection_id`` is no foreign
key, so the trail outlives a disconnect.
"""
import uuid

from sqlalchemy import JSON, Column, ForeignKey, Index, String
from sqlalchemy.sql import func

from app.database import Base
from app.models.utc_datetime import UTCDateTime

CONNECTION_CONNECTED = "connected"
CONNECTION_CHANGED = "changed"
CONNECTION_SET_ACTIVE = "set_active"
CONNECTION_DISCONNECTED = "disconnected"
# As the History tab writes them, so a search finds what is on the screen.
CONNECTION_ACTION_WORDS = {
    CONNECTION_CONNECTED: "Connected",
    CONNECTION_CHANGED: "Changed",
    CONNECTION_SET_ACTIVE: "Set as active",
    CONNECTION_DISCONNECTED: "Disconnected",
}


class ConnectionEvent(Base):
    __tablename__ = "connection_events"
    __table_args__ = (Index("ix_connection_events_connection", "tenant_id", "connection_id", "created_at"),)

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    tenant_id = Column(String, ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False)
    connection_id = Column(String, nullable=False)
    action = Column(String(32), nullable=False)
    fields_json = Column(JSON(none_as_null=True), nullable=True)
    actor_user_id = Column(String, nullable=True)
    created_at = Column(UTCDateTime(), server_default=func.now(), nullable=False)
