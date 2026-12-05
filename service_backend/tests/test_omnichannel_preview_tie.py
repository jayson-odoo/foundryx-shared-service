"""SS-INBOX-PREVIEW-TIE: an internal note (SYSTEM) never shows as a chat's
preview line, even when it shares its created_at with a real message.

`previews_for` must leave SYSTEM out of the row fetch at the latest time, not
only out of the latest-time query - else the id tie-break can pick the note.
Invented data only (public repo).
"""
from datetime import datetime, timezone

from app.models import DEFAULT_TENANT_ID
from tests.test_omnichannel_conversations import _seed_thread

SAME_SECOND = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)


def _add(db, contact_id, *, msg_id, sender_type, body):
    from modules.omnichannel.models import Channel, ConversationMessage

    db.add(
        ConversationMessage(
            id=msg_id,
            tenant_id=DEFAULT_TENANT_ID,
            contact_id=contact_id,
            # Real internal notes carry no channel.
            channel_id=None if sender_type == "SYSTEM" else db.query(Channel).first().id,
            sender_type=sender_type,
            message_type="TEXT",
            body=body,
            created_at=SAME_SECOND,
        )
    )


def test_note_tied_with_message_never_wins_preview(session_factory):
    from modules.omnichannel.repositories.contact_repository import ContactRepository

    cid = _seed_thread(session_factory, name="Tie Thread", phone="+60100000001")
    db = session_factory()
    # The note sorts AFTER the message by id, so the id tie-break would pick it.
    _add(db, cid, msg_id="00000000-aaaa", sender_type="CONTACT", body="customer says hi")
    _add(db, cid, msg_id="ffffffff-zzzz", sender_type="SYSTEM", body="internal note")
    db.commit()

    preview = ContactRepository(db).previews_for([cid], DEFAULT_TENANT_ID)
    assert preview[cid].body == "customer says hi"
    assert preview[cid].sender_type == "CONTACT"
    db.close()


def test_notes_only_chat_keeps_no_preview(session_factory):
    """Guard only: today's behaviour (no preview) must hold after the fix."""
    from modules.omnichannel.repositories.contact_repository import ContactRepository

    cid = _seed_thread(session_factory, name="Notes Only", phone="+60100000002")
    db = session_factory()
    _add(db, cid, msg_id="11111111-note", sender_type="SYSTEM", body="note one")
    _add(db, cid, msg_id="22222222-note", sender_type="SYSTEM", body="note two")
    db.commit()

    assert ContactRepository(db).previews_for([cid], DEFAULT_TENANT_ID) == {}
    db.close()
