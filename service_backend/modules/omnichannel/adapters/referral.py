"""Meta ad-click referral normalisation (Lead Capture plan 64 D10 / lane L6).

A customer who taps a Click-to-WhatsApp, Click-to-Messenger or Click-to-
Instagram ad arrives with a ``referral`` object naming the ad. Each platform
spells it differently; both normalisers return ONE camelCase shape so the
stored column, the wire ``MessageItem.referral`` and the ``contact.referral``
webhook carry the same keys on every channel.

Webhook payloads are attacker-controllable: nothing here raises. Anything that
is not a string is dropped, strings are clamped, and a referral that carries no
usable identifier comes back as ``None``.

Sources:
- WhatsApp Cloud API ``messages[].referral`` (``source_url``, ``source_id``,
  ``source_type`` ad|post, ``headline``, ``body``, ``media_type``,
  ``image_url``, ``video_url``, ``thumbnail_url``, ``ctwa_clid``):
  https://developers.facebook.com/docs/whatsapp/cloud-api/webhooks/payload-examples#received-message-from-click-to-whatsapp-ad
- Messenger ``messaging_referrals`` and ``message.referral`` /
  ``postback.referral`` (``ref``, ``source``, ``type``, ``ad_id``,
  ``ads_context_data``): https://developers.facebook.com/docs/messenger-platform/webhook/reference/messaging_referrals
"""
from typing import Any, Dict, Optional

MAX_FIELD_LEN = 2000

PLATFORM_WHATSAPP = "whatsapp"
PLATFORM_MESSENGER = "messenger"
PLATFORM_INSTAGRAM = "instagram"


def _s(value: Any) -> Optional[str]:
    """A non-empty string clamped to ``MAX_FIELD_LEN``; an int id (Meta
    sometimes sends ids as numbers) is stringified; everything else is None."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        value = str(value)
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value[:MAX_FIELD_LEN] if value else None


def _compact(shape: Dict[str, Any]) -> Dict[str, Any]:
    return {k: v for k, v in shape.items() if v is not None}


def normalise_whatsapp_referral(raw: Any) -> Optional[Dict[str, Any]]:
    """``messages[].referral`` of a Click-to-WhatsApp message. A Status ad has
    no ``ctwa_clid``; a post (``source_type`` post) is not an ad, so its id is
    ``postId`` and ``adId`` stays unset."""
    if not isinstance(raw, dict):
        return None
    source_type = (_s(raw.get("source_type")) or "").lower()
    source_type = source_type if source_type in ("ad", "post") else None
    source_id = _s(raw.get("source_id"))
    shape = _compact(
        {
            "platform": PLATFORM_WHATSAPP,
            "sourceType": source_type,
            "adId": source_id if source_type == "ad" else None,
            "postId": source_id if source_type == "post" else None,
            "ctwaClid": _s(raw.get("ctwa_clid")),
            "sourceUrl": _s(raw.get("source_url")),
            "headline": _s(raw.get("headline")),
            "body": _s(raw.get("body")),
            "mediaType": _s(raw.get("media_type")),
            "imageUrl": _s(raw.get("image_url")),
            "videoUrl": _s(raw.get("video_url")),
            "thumbnailUrl": _s(raw.get("thumbnail_url")),
        }
    )
    return _usable(shape)


def normalise_meta_referral(raw: Any, platform: str) -> Optional[Dict[str, Any]]:
    """``referral`` of a Messenger or Instagram message, postback or standalone
    ``messaging_referrals`` event."""
    if not isinstance(raw, dict):
        return None
    ads_context = raw.get("ads_context_data")
    if not isinstance(ads_context, dict):
        ads_context = {}
    ad_id = _s(raw.get("ad_id"))
    source = _s(raw.get("source"))
    is_ad = ad_id is not None or (source or "").upper() == "ADS"
    shape = _compact(
        {
            "platform": platform,
            "sourceType": "ad" if is_ad else None,
            "adId": ad_id,
            "postId": _s(ads_context.get("post_id")),
            "ref": _s(raw.get("ref")),
            "source": source,
            "type": _s(raw.get("type")),
            "adTitle": _s(ads_context.get("ad_title")),
            "photoUrl": _s(ads_context.get("photo_url")),
            "videoUrl": _s(ads_context.get("video_url")),
            "sourceUrl": _s(raw.get("referer_uri")),
        }
    )
    return _usable(shape)


def _usable(shape: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """A referral with no identifier or text names nothing worth keeping; the
    platform and a bare source type alone do not count."""
    return shape if set(shape) - {"platform", "sourceType"} else None
