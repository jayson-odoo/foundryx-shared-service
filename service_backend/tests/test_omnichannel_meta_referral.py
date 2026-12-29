"""Meta ad-click referral kept at parse, stored, and sent at payload version 3
(Lead Capture plan 64 D10 / lane L6). Payload shapes follow Meta's documented examples:
WhatsApp Cloud API "received message from Click to WhatsApp ad" and the
Messenger ``messaging_referrals`` / ``message.referral`` reference.
"""
import json
from pathlib import Path

import pytest

from app.models import DEFAULT_TENANT_ID
from modules.omnichannel.adapters.messenger import MessengerAdapter
from modules.omnichannel.adapters.referral import normalise_meta_referral, normalise_whatsapp_referral
from modules.omnichannel.adapters.whatsapp_cloud import WhatsAppCloudAdapter
from modules.omnichannel.models import (
    Contact,
    ContactChannelIdentity,
    ConversationMessage,
    WebhookDelivery,
)
from modules.omnichannel.services import payload_version as pv
from modules.omnichannel.services import webhook_delivery as wd
from tests.test_omnichannel_api_gateway import _auth, _default_workspace_id, _mint, _seed_channel
from tests.test_omnichannel_channels_messenger import _fb_channel, _messenger_payload, _process as _process_fb
from tests.test_omnichannel_payload_snapshots import (  # noqa: F401 - fixtures
    _memory_idempotency,
    _tmp_media,
    posted,
)
from tests.test_omnichannel_webhooks import _process, _wa_payload

BASE = "/api/v1/omnichannel"
HOOK_V2 = "https://hooks.example.com/ref-v2"
HOOK_V3 = "https://hooks.example.com/ref-v3"

WA_AD_REFERRAL = {
    "source_url": "https://fb.me/ad-landing",
    "source_id": "120210000000001",
    "source_type": "ad",
    "headline": "Aircond promo",
    "body": "Chat to book a service",
    "media_type": "image",
    "image_url": "https://scontent.example/ad.jpg",
    "ctwa_clid": "ARAkLkA8rmlFeiCktEJQ-QTwRiyYHAFDLMNDBH0CD3qpjd0HR4irJ6LEkR7JwFF4XvnnaEPZ3L7OLhK6S8SXVkQvDvbjQQ",
}

MESSENGER_AD_REFERRAL = {
    "ref": "promo-dec",
    "ad_id": "6001234567890",
    "source": "ADS",
    "type": "OPEN_THREAD",
    "ads_context_data": {
        "ad_title": "Aircond promo",
        "photo_url": "https://scontent.example/ad.jpg",
        "video_url": "https://video.example/ad.mp4",
        "post_id": "9988",
    },
}


def _wa_with_referral(referral, wamid="wamid.ref-1", from_="60123450101"):
    payload = _wa_payload(wamid=wamid, from_=from_)
    payload["entry"][0]["changes"][0]["value"]["messages"][0]["referral"] = referral
    return payload


def _wa_events(payload):
    return WhatsAppCloudAdapter().parse_inbound(payload)


# ── normalisers ──────────────────────────────────────────────────────────────
def test_whatsapp_ad_referral_maps_every_documented_key():
    event = _wa_events(_wa_with_referral(WA_AD_REFERRAL))[0]
    assert event["referral"] == {
        "platform": "whatsapp",
        "sourceType": "ad",
        "adId": "120210000000001",
        "ctwaClid": WA_AD_REFERRAL["ctwa_clid"],
        "sourceUrl": "https://fb.me/ad-landing",
        "headline": "Aircond promo",
        "body": "Chat to book a service",
        "mediaType": "image",
        "imageUrl": "https://scontent.example/ad.jpg",
    }


def test_whatsapp_status_ad_without_ctwa_clid_still_gives_the_ad_id():
    raw = {k: v for k, v in WA_AD_REFERRAL.items() if k != "ctwa_clid"}
    referral = normalise_whatsapp_referral(raw)
    assert referral["adId"] == "120210000000001"
    assert "ctwaClid" not in referral


def test_whatsapp_post_referral_is_not_an_ad():
    referral = normalise_whatsapp_referral({"source_id": "55501", "source_type": "post", "source_url": "https://fb.me/p"})
    assert referral["sourceType"] == "post"
    assert referral["postId"] == "55501"
    assert "adId" not in referral


def test_whatsapp_message_without_referral_has_none():
    assert _wa_events(_wa_payload())[0]["referral"] is None


@pytest.mark.parametrize(
    "raw",
    [None, "ad", 7, [], {}, {"source_type": "ad"}, {"source_id": {"x": 1}, "headline": ["a"]}, {"source_id": True}],
)
def test_malformed_whatsapp_referral_never_raises_and_reads_as_none(raw):
    assert normalise_whatsapp_referral(raw) is None
    event = _wa_events(_wa_with_referral(raw))[0]
    assert event["referral"] is None and event["kind"] == "message"


def test_numeric_ad_id_is_stringified_and_long_text_clamped():
    referral = normalise_whatsapp_referral({"source_id": 120210000000001, "source_type": "ad", "headline": "h" * 5000})
    assert referral["adId"] == "120210000000001"
    assert len(referral["headline"]) == 2000


def _messenger(item, channel_type="FACEBOOK"):
    adapter = MessengerAdapter()
    adapter.channel_type = channel_type
    payload = {"object": "page", "entry": [{"id": "pg-701", "messaging": [item]}]}
    return adapter.parse_inbound(payload)


def test_messenger_message_referral_is_attached_with_ads_context():
    item = {
        "sender": {"id": "psid-1"},
        "recipient": {"id": "pg-701"},
        "timestamp": 1717550000000,
        "message": {"mid": "m.1", "text": "hi", "referral": MESSENGER_AD_REFERRAL},
    }
    (event,) = _messenger(item)
    assert event["kind"] == "message"
    assert event["referral"] == {
        "platform": "messenger",
        "sourceType": "ad",
        "adId": "6001234567890",
        "postId": "9988",
        "ref": "promo-dec",
        "source": "ADS",
        "type": "OPEN_THREAD",
        "adTitle": "Aircond promo",
        "photoUrl": "https://scontent.example/ad.jpg",
        "videoUrl": "https://video.example/ad.mp4",
    }


def test_messenger_postback_referral_is_attached():
    item = {
        "sender": {"id": "psid-1"},
        "timestamp": 1717550000000,
        "postback": {"title": "Get started", "payload": "GS", "referral": MESSENGER_AD_REFERRAL},
    }
    (event,) = _messenger(item)
    assert event["original_type"] == "postback"
    assert event["referral"]["adId"] == "6001234567890"


def test_instagram_reuses_the_messenger_parser_and_names_its_platform():
    item = {
        "sender": {"id": "ig-1"},
        "timestamp": 1717550000000,
        "message": {"mid": "m.ig", "text": "hi", "referral": MESSENGER_AD_REFERRAL},
    }
    (event,) = _messenger(item, channel_type="INSTAGRAM")
    assert event["referral"]["platform"] == "instagram"


def test_standalone_messenger_referral_is_its_own_event():
    item = {
        "sender": {"id": "psid-1"},
        "recipient": {"id": "pg-701"},
        "timestamp": 1717550000000,
        "referral": {"ref": "promo-dec", "ad_id": "6001234567890", "source": "ADS", "type": "OPEN_THREAD"},
    }
    (event,) = _messenger(item)
    assert event["kind"] == "referral"
    assert event["from"] == "psid-1"
    assert event["referral"]["adId"] == "6001234567890"


def test_messenger_post_referral_is_not_an_ad():
    referral = normalise_meta_referral(
        {"source": "SHORTLINK", "type": "OPEN_THREAD", "ref": "r1", "ads_context_data": {"post_id": "77"}},
        "facebook",
    )
    assert "sourceType" not in referral
    assert "adId" not in referral


@pytest.mark.parametrize(
    "raw",
    [None, "x", 3, [], {}, {"ads_context_data": "nope"}, {"ad_id": {"a": 1}}, {"ref": ["a"], "ads_context_data": [1]}],
)
def test_malformed_messenger_referral_never_raises(raw):
    assert normalise_meta_referral(raw, "messenger") is None
    item = {
        "sender": {"id": "psid-1"},
        "timestamp": 1,
        "message": {"mid": "m.bad", "text": "still lands", "referral": raw},
    }
    (event,) = _messenger(item)
    assert event["kind"] == "message" and "referral" not in event


# ── stored and sent ──────────────────────────────────────────────────────────
def test_first_whatsapp_message_stores_the_referral(client, session_factory):
    ws = _default_workspace_id(session_factory)
    channel_id = _seed_channel(session_factory, ws)
    _process(session_factory, channel_id, _wa_with_referral(WA_AD_REFERRAL, wamid="wamid.ref-store"))
    db = session_factory()
    try:
        row = db.query(ConversationMessage).filter(ConversationMessage.external_message_id == "wamid.ref-store").one()
        assert row.referral_json["adId"] == "120210000000001"
        assert row.referral_json["ctwaClid"] == WA_AD_REFERRAL["ctwa_clid"]
    finally:
        db.close()


def test_message_without_referral_stores_null(client, session_factory):
    ws = _default_workspace_id(session_factory)
    channel_id = _seed_channel(session_factory, ws)
    _process(session_factory, channel_id, _wa_payload(wamid="wamid.ref-none", from_="60123450102"))
    db = session_factory()
    try:
        row = db.query(ConversationMessage).filter(ConversationMessage.external_message_id == "wamid.ref-none").one()
        assert row.referral_json is None
    finally:
        db.close()


def _endpoint(client, hdr, url, version=None, events=("message.inbound", "contact.referral")):
    body = {"name": "w", "url": url, "events": list(events)}
    if version:
        body["payloadVersion"] = version
    res = client.post(f"{BASE}/webhooks", json=body, headers=hdr)
    assert res.status_code in (200, 201), res.text
    return res.json()


def _hdr(client, session_factory):
    ws = _default_workspace_id(session_factory)
    channel_id = _seed_channel(session_factory, ws)
    key = _mint(client, ws).json()["fullKey"]
    return {"Authorization": f"Bearer {key}"}, channel_id


def test_message_inbound_carries_referral_only_at_version_3(client, session_factory, posted):
    hdr, channel_id = _hdr(client, session_factory)
    _endpoint(client, hdr, HOOK_V2, version=2, events=("message.inbound",))
    _endpoint(client, hdr, HOOK_V3, version=3, events=("message.inbound",))
    _process(session_factory, channel_id, _wa_with_referral(WA_AD_REFERRAL, wamid="wamid.ref-wire", from_="60123450103"))
    bodies = {c["url"]: json.loads(c["content"]) for c in posted.drain(session_factory)}
    assert "referral" not in bodies[HOOK_V2]["data"]["message"]
    assert bodies[HOOK_V3]["data"]["message"]["referral"]["adId"] == "120210000000001"


def test_api_key_message_read_serves_referral_only_at_header_version_3(client, session_factory):
    hdr, channel_id = _hdr(client, session_factory)
    _process(session_factory, channel_id, _wa_with_referral(WA_AD_REFERRAL, wamid="wamid.ref-read", from_="60123450104"))
    from modules.omnichannel.models import Contact

    db = session_factory()
    try:
        contact_id = db.query(Contact).filter(Contact.phone.like("%60123450104")).one().id
    finally:
        db.close()
    url = f"{BASE}/contacts/{contact_id}/messages"
    v2 = client.get(url, headers={**hdr, "X-Fx-Api-Version": "2"}).json()
    v3 = client.get(url, headers={**hdr, "X-Fx-Api-Version": "3"}).json()
    assert v2["data"] and all("referral" not in m for m in v2["data"])
    assert any(m.get("referral", {}).get("adId") == "120210000000001" for m in v3["data"])


def test_standalone_referral_on_an_existing_thread_sends_contact_referral_at_version_3(
    client, session_factory, posted
):
    hdr, _ = _hdr(client, session_factory)
    fb = _fb_channel(session_factory, external_account_id="pg-ref-1")
    _process_fb(session_factory, fb, _messenger_payload(page_id="pg-ref-1", psid="psid-ref", mid="m.first"))
    _endpoint(client, hdr, HOOK_V2, version=2)
    _endpoint(client, hdr, HOOK_V3, version=3)
    posted.drain(session_factory)
    payload = {
        "object": "page",
        "entry": [
            {
                "id": "pg-ref-1",
                "messaging": [
                    {
                        "sender": {"id": "psid-ref"},
                        "recipient": {"id": "pg-ref-1"},
                        "timestamp": 1717550009000,
                        "referral": {"ref": "promo-dec", "ad_id": "6001234567890", "source": "ADS", "type": "OPEN_THREAD"},
                    }
                ],
            }
        ],
    }
    _process_fb(session_factory, fb, payload)
    calls = posted.drain(session_factory)
    urls = [c["url"] for c in calls if json.loads(c["content"])["type"] == "contact.referral"]
    assert urls == [HOOK_V3]
    body = json.loads(next(c["content"] for c in calls if c["url"] == HOOK_V3))
    assert body["data"]["referral"]["adId"] == "6001234567890"
    assert body["data"]["contact"]["id"]


def test_standalone_referral_from_an_unknown_contact_is_dropped_without_error(session_factory):
    fb = _fb_channel(session_factory, external_account_id="pg-ref-2")
    payload = {
        "object": "page",
        "entry": [
            {
                "id": "pg-ref-2",
                "messaging": [{"sender": {"id": "nobody"}, "timestamp": 1, "referral": {"ad_id": "1", "source": "ADS"}}],
            }
        ],
    }
    def counts():
        db = session_factory()
        try:
            return tuple(db.query(m).count() for m in (Contact, ContactChannelIdentity, WebhookDelivery, ConversationMessage))
        finally:
            db.close()

    before = counts()
    _process_fb(session_factory, fb, payload)
    assert counts() == before


# ── version gating and registry ──────────────────────────────────────────────
def test_version_3_gates_referral_and_leaves_versions_1_and_2_untouched():
    assert pv.GATED_KEYS["MessageItem"] == {"sender": pv.V2, "referral": pv.V3}
    assert pv.GATED_KEYS["ContactReferralPayload"] == {"referral": pv.V3}
    assert not pv.visible("MessageItem", "referral", pv.V2)
    assert pv.visible("MessageItem", "referral", pv.V3)
    assert pv.visible("MessageItem", "sender", pv.V2)
    assert pv.EVENT_MIN_VERSION == {"contact.referral": pv.V3}


def test_messenger_subscribed_fields_include_referrals_and_keep_the_rest():
    from modules.omnichannel.adapters.messenger import _SUBSCRIBED_FIELDS

    fields = _SUBSCRIBED_FIELDS.split(",")
    assert "messaging_referrals" in fields
    assert {"messages", "messaging_postbacks", "message_reads", "message_deliveries", "message_reactions"} <= set(fields)


def test_migration_is_the_single_head_and_the_column_is_nullable():
    import importlib

    from app.module_platform.drift_guard import module_code_head

    mod = importlib.import_module("modules.omnichannel.alembic.versions.0035_omni_msg_referral")
    merge = importlib.import_module("modules.omnichannel.alembic.versions.20261222_1258_omni_merge_heads")
    manifest = {**json.loads((Path(mod.__file__).parents[2] / "manifest.json").read_text()), "_dir": "omnichannel"}
    later, files, events, runs, hooks, joined, requests, items = (
        importlib.import_module(f"modules.omnichannel.alembic.versions.{name}")
        for name in (
            "20261227_1400_omni_host_keys",
            "20261228_0030_omni_wf_files",
            "20261228_0100_omni_host_events",
            "20261228_0200_omni_contact_runs",
            "20261228_0300_omni_hooks_in",
            "20261228_0400_omni_merge",
            "20261228_0500_omni_hook_requests",
            "20261228_0600_omni_key_items",
        )
    )
    assert module_code_head(manifest) == items.revision == "20261228_0600_omni_key_items"
    assert (items.down_revision, requests.down_revision) == (requests.revision, joined.revision)
    assert joined.down_revision == (files.revision, hooks.revision)
    chain = (hooks.down_revision, runs.down_revision, events.down_revision, files.down_revision)
    assert chain == (runs.revision, events.revision, later.revision, later.revision)
    assert all(len(m.revision) <= 32 for m in (files, events, runs, hooks, joined))
    assert later.down_revision == merge.revision == "20261222_1258_omni_merge_heads"
    assert len(merge.revision) <= 32
    assert mod.revision == "0035_omni_msg_referral"
    assert mod.down_revision == "0034_omni_run_retention"
    assert mod.revision in merge.down_revision
    assert ConversationMessage.__table__.c.referral_json.nullable is True


def test_module_update_resubscribes_connected_facebook_pages_once_each(session_factory, monkeypatch):
    """A Page connected before `messaging_referrals` joined the field set is
    re-subscribed by the module update, with the Page token and Page id."""
    from modules.omnichannel import bootstrap
    from modules.omnichannel.models import Channel
    from modules.omnichannel.security import encrypt_credentials

    fb = _fb_channel(session_factory, external_account_id="pg-resub-1")
    db = session_factory()
    try:
        db.query(Channel).filter(Channel.id == fb).update(
            {"credentials_json": encrypt_credentials({"access_token": "page-tok"})}
        )
        db.commit()
        seen = []
        monkeypatch.setattr(
            MessengerAdapter,
            "subscribe_webhook",
            lambda self, creds, page_id, url: seen.append((creds["access_token"], page_id, url)),
        )
        bootstrap._resubscribe_messenger_pages(db, DEFAULT_TENANT_ID)
    finally:
        db.close()
    assert seen == [("page-tok", "pg-resub-1", f"/omnichannel/webhooks/{fb}")]


def test_a_meta_refusal_on_one_page_does_not_stop_the_next_page_being_subscribed(session_factory, monkeypatch):
    from modules.omnichannel import bootstrap
    from modules.omnichannel.models import Channel
    from modules.omnichannel.security import encrypt_credentials

    refused = _fb_channel(session_factory, external_account_id="pg-resub-2")
    kept = _fb_channel(session_factory, external_account_id="pg-resub-3")
    db = session_factory()
    try:
        db.query(Channel).filter(Channel.id.in_([refused, kept])).update(
            {"credentials_json": encrypt_credentials({"access_token": "page-tok"})}, synchronize_session=False
        )
        db.commit()
        seen = []

        def subscribe(self, creds, page_id, url):
            seen.append(page_id)
            if page_id == "pg-resub-2":
                raise RuntimeError("Meta refused")

        monkeypatch.setattr(MessengerAdapter, "subscribe_webhook", subscribe)
        bootstrap._resubscribe_messenger_pages(db, DEFAULT_TENANT_ID)
    finally:
        db.close()
    assert sorted(seen) == ["pg-resub-2", "pg-resub-3"]
