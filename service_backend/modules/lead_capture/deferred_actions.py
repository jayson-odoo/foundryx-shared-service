"""Lead Capture's deferred (grace-window) actions (lane L-D, AC-64-57).

The Lead Capture screens' destructive row actions (revoke a key, remove a
receiver) park on the CORE grace-window engine instead of a confirm dialog.
Each handler calls the existing service function; registered from
``bootstrap.register_engine_entities()``. Same permissions as the staff routes.
"""
from __future__ import annotations

from sqlalchemy.orm import Session

from app.deferred_actions.registry import DeferredActionDef, register_deferred_action

MODULE_NAME = "lead_capture"
KEYS_MANAGE = "lead_capture.keys.manage"
MANAGE = "lead_capture.manage"


def _key_exists(db: Session, tenant_id: str, entity_id: str) -> bool:
    from .models import LcApiKey

    return (
        db.query(LcApiKey.id)
        .filter(LcApiKey.id == entity_id, LcApiKey.tenant_id == tenant_id, LcApiKey.revoked_at.is_(None))
        .first()
        is not None
    )


def _key_revoke(db: Session, tenant_id: str, entity_id: str, payload: dict, actor_user_id: str) -> None:
    from .services import key_service

    try:
        key_service.revoke(db, tenant_id, entity_id)
    except key_service.KeyNotFound:
        raise ValueError("Key no longer exists.") from None


def _receiver_exists(db: Session, tenant_id: str, entity_id: str) -> bool:
    from .services import delivery_service

    try:
        delivery_service.get_endpoint(db, tenant_id, entity_id)
    except delivery_service.DeliveryError:
        return False
    return True


def _receiver_remove(db: Session, tenant_id: str, entity_id: str, payload: dict, actor_user_id: str) -> None:
    from .services import delivery_service

    try:
        delivery_service.delete_endpoint(db, tenant_id, entity_id)
    except delivery_service.DeliveryError as exc:
        raise ValueError(exc.message) from None


# The field list is one per company: the entity id is this fixed name.
FIELD_LIST_ENTITY_ID = "fields"


def _field_list_exists(db: Session, tenant_id: str, entity_id: str) -> bool:
    return entity_id == FIELD_LIST_ENTITY_ID


def _fields_reset(db: Session, tenant_id: str, entity_id: str, payload: dict, actor_user_id: str) -> None:
    from .services import field_service

    # The same function as PUT /fields with [] (both doors): the list goes back
    # to the defaults and map lines to removed fields are pruned with it.
    field_service.set_fields(db, tenant_id, [])


# One clean-up setting per company, like the field list.
CLEAN_UP_ENTITY_ID = "undelivered"


def _undelivered_exist(db: Session, tenant_id: str, entity_id: str) -> bool:
    from .services import clean_up_service

    return entity_id == CLEAN_UP_ENTITY_ID and clean_up_service.setting_item(db, tenant_id).undelivered > 0


def _undelivered_delete(db: Session, tenant_id: str, entity_id: str, payload: dict, actor_user_id: str) -> None:
    from .services import clean_up_service

    try:
        days = (payload or {}).get("days")
        deleted = clean_up_service.clean_undelivered(
            db, tenant_id, str((payload or {}).get("countedAt") or ""), days if type(days) is int else 0
        )
        if not deleted:
            raise clean_up_service.CleanUpError("Nothing was deleted: these leads changed meanwhile.")
    except clean_up_service.CleanUpError as exc:
        raise ValueError(str(exc)) from None
    except Exception:  # noqa: BLE001 - a database error's text can hold row values
        db.rollback()
        raise ValueError("Could not delete the leads. Please try again.") from None


KEY_REVOKE = DeferredActionDef(
    key="lead_capture_keys.revoke",
    module=MODULE_NAME,
    entity_type="lead_capture_key",
    permission=KEYS_MANAGE,
    window="destructive",
    label="Revoke",
    execute=_key_revoke,
    exists=_key_exists,
    gone_message="This key was already revoked.",
)
RECEIVER_REMOVE = DeferredActionDef(
    key="lead_capture_receivers.remove",
    module=MODULE_NAME,
    entity_type="lead_capture_receiver",
    permission=MANAGE,
    window="destructive",
    label="Remove",
    execute=_receiver_remove,
    exists=_receiver_exists,
    gone_message="This receiver was already removed.",
)


FIELDS_RESET = DeferredActionDef(
    key="lead_capture_fields.reset",
    module=MODULE_NAME,
    entity_type="lead_capture_fields",
    permission=MANAGE,
    window="destructive",
    label="Use defaults",
    execute=_fields_reset,
    exists=_field_list_exists,
)


UNDELIVERED_DELETE = DeferredActionDef(
    key="lead_capture_clean_up.delete_undelivered",
    module=MODULE_NAME,
    entity_type="lead_capture_clean_up",
    permission=MANAGE,
    window="destructive",
    label="Delete undelivered leads",
    execute=_undelivered_delete,
    exists=_undelivered_exist,
    gone_message="There are no undelivered leads left to delete.",
)


def register_lead_capture_deferred_actions() -> None:
    for action_def in (KEY_REVOKE, RECEIVER_REMOVE, FIELDS_RESET, UNDELIVERED_DELETE):
        register_deferred_action(action_def)
