"""An MP4 that holds only sound (issue #543).

The tracks of the file decide whether it is sound or video, not its brand and
not its name. Every sample is a made-up tone or test picture written by the same
ffmpeg the send task uses, so the boxes and the conversion are the real ones.
"""
import struct
import subprocess
import tempfile
from functools import lru_cache
from pathlib import Path

import pytest

from app.models import DEFAULT_TENANT_ID
from modules.omnichannel.services import media_pipeline
from modules.omnichannel.services.media_pipeline import (
    MediaRejected,
    detect_media_mime,
    sniff_and_validate,
    transcode_voice,
)
from tests.test_omnichannel_rich_messages import (  # noqa: F401 - autouse fixtures
    _auth,
    _default_workspace_id,
    _memory_idempotency,
    _mint_key,
    _seed_channel,
    _seed_contact,
    _tmp_media,
)

CAP = 16 * 1024 * 1024
FRAGMENTED = ("-movflags", "frag_keyframe+empty_moov+default_base_moof")
FASTSTART = ("-movflags", "+faststart")


@lru_cache(maxsize=None)
def _make(codec="aac", brand="isom", *, video=False, sound=True, fmt="mp4", extra=()) -> bytes:
    args = [media_pipeline._ffmpeg_exe(), "-nostdin", "-loglevel", "error", "-y"]
    if sound:
        args += ["-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000"]
    if video:
        args += ["-f", "lavfi", "-i", "testsrc=size=64x64:rate=10", "-c:v", "mpeg4"]
    if sound:
        args += ["-c:a", codec, "-ac", "1"]
    args += ["-t", "1", *extra, "-f", fmt]
    if brand:
        args += ["-brand", brand]
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "out"
        subprocess.run([*args, str(out)], check=True, capture_output=True)
        return out.read_bytes()


def _probe(content: bytes) -> str:
    """What ffmpeg says about the streams of a file."""
    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp) / "in"
        src.write_bytes(content)
        return subprocess.run(
            [media_pipeline._ffmpeg_exe(), "-nostdin", "-hide_banner", "-i", str(src)],
            capture_output=True,
        ).stderr.decode("utf-8", "replace")


def _box(kind: bytes, payload: bytes) -> bytes:
    return struct.pack(">I4s", 8 + len(payload), kind) + payload


def _replace_moov(content: bytes, payload: bytes) -> bytes:
    """The same file with another ``moov`` payload."""
    pos = 0
    while pos < len(content):
        size, kind = struct.unpack_from(">I4s", content, pos)
        if kind == b"moov":
            return content[:pos] + _box(b"moov", payload) + content[pos + size:]
        pos += size
    raise AssertionError("no moov box")


def _refusal(kind: str, content: bytes, filename: str = "sound.mp4") -> MediaRejected:
    with pytest.raises(MediaRejected) as caught:
        sniff_and_validate(kind, content, filename=filename, max_bytes=CAP)
    assert caught.value.code == "unsupported_media"
    return caught.value


AAC_FILES = {
    "isom": dict(brand="isom"),
    "iso5": dict(brand="iso5"),
    "mp42": dict(brand="mp42"),
    "m4a": dict(brand=None, fmt="ipod"),
    "3gp": dict(brand=None, fmt="3gp"),
    "moov-first": dict(extra=FASTSTART),
    "fragmented": dict(brand="iso5", extra=FRAGMENTED),
}
OPUS_FILES = {
    "isom": dict(codec="libopus", brand="isom"),
    "fragmented": dict(codec="libopus", brand="isom", extra=FRAGMENTED),
}


# ── Only sound ───────────────────────────────────────────────────────────────
@pytest.mark.parametrize("name", AAC_FILES)
def test_aac_only_is_sound_for_audio_and_voice(name):
    content = _make(**AAC_FILES[name])
    assert detect_media_mime(content) == "audio/mp4"
    for kind in ("AUDIO", "VOICE"):
        sniffed = sniff_and_validate(kind, content, filename="a.mp4", max_bytes=CAP)
        assert sniffed.mime == "audio/mp4"
        assert sniffed.content == content


@pytest.mark.parametrize("name", OPUS_FILES)
def test_opus_only_is_a_voice_input(name):
    content = _make(**OPUS_FILES[name])
    assert detect_media_mime(content) == "audio/mp4"
    assert sniff_and_validate("VOICE", content, filename="a.mp4", max_bytes=CAP).mime == "audio/mp4"


@pytest.mark.parametrize("name", OPUS_FILES)
def test_opus_only_is_refused_as_audio_with_the_reason(name):
    message = _refusal("AUDIO", _make(**OPUS_FILES[name])).message
    assert "AAC" in message and "voice" in message


def test_alac_is_refused_as_audio_and_works_as_voice():
    content = _make(codec="alac", brand=None, fmt="ipod")
    assert "AAC" in _refusal("AUDIO", content).message
    assert sniff_and_validate("VOICE", content, filename="a.m4a", max_bytes=CAP).mime == "audio/mp4"
    assert "Audio: opus" in _probe(transcode_voice(content))


def test_amr_in_3gp_is_refused_as_audio_and_works_as_voice(tmp_path):
    # ffmpeg has no AMR encoder of its own: 50 frames (one second) of empty 12.2 kbit/s sound.
    raw, out = tmp_path / "a.amr", tmp_path / "a.3gp"
    raw.write_bytes(b"#!AMR\n" + (b"\x3c" + b"\x00" * 31) * 50)
    subprocess.run(
        [media_pipeline._ffmpeg_exe(), "-nostdin", "-loglevel", "error", "-i", str(raw),
         "-c", "copy", "-f", "3gp", str(out)],
        check=True,
    )
    content = out.read_bytes()
    assert "AAC" in _refusal("AUDIO", content).message
    assert sniff_and_validate("VOICE", content, filename="a.3gp", max_bytes=CAP).mime == "audio/mp4"
    assert "Audio: opus" in _probe(transcode_voice(content))


def test_mp3_in_mp4_is_refused_as_audio():
    assert "AAC" in _refusal("AUDIO", _make(codec="libmp3lame")).message


@pytest.mark.parametrize("filename", ["film.mp4", "photo.png", "voice.webm", "x.exe", None])
def test_the_file_name_does_not_decide(filename):
    assert detect_media_mime(_make(), filename) == "audio/mp4"
    assert detect_media_mime(_make(video=True), filename) == "video/mp4"


# ── Real video ───────────────────────────────────────────────────────────────
@pytest.mark.parametrize(
    "options, mime",
    [
        (dict(video=True), "video/mp4"),
        (dict(video=True, extra=FRAGMENTED), "video/mp4"),
        (dict(video=True, codec="libopus"), "video/mp4"),
        (dict(video=True, sound=False), "video/mp4"),
        (dict(video=True, brand="M4A "), "video/mp4"),
        (dict(video=True, brand=None, fmt="3gp"), "video/3gpp"),
    ],
)
def test_a_video_stays_a_video(options, mime):
    content = _make(**options)
    assert detect_media_mime(content, "sound.m4a") == mime
    assert sniff_and_validate("VIDEO", content, filename="a.mp4", max_bytes=CAP).mime == mime
    _refusal("AUDIO", content)
    _refusal("VOICE", content)


# ── Broken, cut and odd files ────────────────────────────────────────────────
@pytest.mark.parametrize("options", [{}, dict(extra=FASTSTART), dict(codec="libopus", extra=FRAGMENTED)])
def test_a_cut_file_is_refused(options):
    content = _make(**options)
    for part in (0.3, 0.6, 0.95):
        cut = content[: int(len(content) * part)]
        _refusal("AUDIO", cut)
        _refusal("VOICE", cut)


def test_a_recording_cut_before_its_first_sound_is_refused():
    content = _make(codec="libopus", extra=FRAGMENTED)
    _refusal("VOICE", content[: content.index(b"moof") - 4])


def test_a_cut_m4a_is_not_a_voice_input():
    content = _make(brand=None, fmt="ipod")
    cut = content[: len(content) // 2]
    assert detect_media_mime(cut) == "audio/mp4"  # by its brand, as before
    _refusal("VOICE", cut)


def test_an_unreadable_file_keeps_the_type_of_its_brand():
    for brand, mime in ((b"isom", "video/mp4"), (b"M4A ", "audio/mp4"), (b"3gp4", "video/3gpp")):
        assert detect_media_mime(_box(b"ftyp", brand + b"\x00" * 4) + b"\xff" * 64) == mime


@pytest.mark.parametrize(
    "moov",
    [
        b"",
        struct.pack(">I4s", 4, b"trak"),  # a size smaller than its own header
        struct.pack(">I4s", 0, b"trak"),
        struct.pack(">I4s", 0x7FFFFFFF, b"trak"),  # a size past the end
        struct.pack(">I4sQ", 1, b"trak", 2**63),
        struct.pack(">I4sQ", 1, b"trak", 0),
        struct.pack(">I4s", 1, b"trak"),
        _box(b"trak", b""),
        _box(b"trak", _box(b"mdia", _box(b"hdlr", b"\x00" * 4))),
        _box(b"free", b"") * 300_000,  # more boxes than a real file has
        _box(b"trak", _box(b"mdia", _box(b"hdlr", b"\x00" * 8 + b"soun"))) * 5_000,
    ],
)
def test_odd_boxes_are_never_sound(moov):
    content = _replace_moov(_make(), moov)
    assert detect_media_mime(content) == "video/mp4"
    _refusal("VOICE", content)


def test_nested_boxes_do_not_recurse():
    nested = b""
    for _ in range(3_000):
        nested = _box(b"trak", nested)
    assert detect_media_mime(_replace_moov(_make(), nested)) == "video/mp4"


# ── The real conversion ──────────────────────────────────────────────────────
@pytest.mark.parametrize("options", [{}, *OPUS_FILES.values()])
def test_transcode_voice_makes_ogg_opus(options):
    ogg = transcode_voice(_make(**options))
    assert detect_media_mime(ogg) == "audio/ogg"
    report = _probe(ogg)
    assert "Audio: opus" in report and "Video:" not in report


def test_transcode_voice_leaves_out_a_cover_picture(tmp_path):
    sound, cover, out = tmp_path / "a.m4a", tmp_path / "c.png", tmp_path / "o.m4a"
    sound.write_bytes(_make(brand=None, fmt="ipod"))
    exe = media_pipeline._ffmpeg_exe()
    quiet = [exe, "-nostdin", "-loglevel", "error", "-y"]
    subprocess.run([*quiet, "-f", "lavfi", "-i", "testsrc=size=64x64", "-frames:v", "1", str(cover)], check=True)
    subprocess.run(
        [*quiet, "-i", str(sound), "-i", str(cover), "-map", "0:a", "-map", "1:v", "-c", "copy",
         "-disposition:v:0", "attached_pic", "-f", "ipod", str(out)],
        check=True,
    )
    content = out.read_bytes()
    assert "attached pic" in _probe(content)
    assert sniff_and_validate("VOICE", content, filename="a.m4a", max_bytes=CAP).mime == "audio/mp4"
    report = _probe(transcode_voice(content))
    assert "Audio: opus" in report and "Video:" not in report


def test_the_conversion_has_a_time_limit(monkeypatch):
    assert media_pipeline.TRANSCODE_TIMEOUT_SECONDS == 120
    content = _make()
    monkeypatch.setattr(media_pipeline, "TRANSCODE_TIMEOUT_SECONDS", 0.0001)
    with pytest.raises(MediaRejected) as caught:
        transcode_voice(content)
    assert caught.value.code == "transcode_failed"


# ── Through the send ─────────────────────────────────────────────────────────
def _thread(session_factory):
    ws = _default_workspace_id(session_factory)
    _seed_channel(session_factory, ws)
    return ws, _seed_contact(session_factory, ws)


def _send(client, contact_id, content, kind):
    return client.post(
        f"/omnichannel/contacts/{contact_id}/media",
        files={"file": ("recording.mp4", content, "video/mp4")},
        data={"kind": kind},
        headers=_auth(client),
    )


def _uploads(monkeypatch):
    from modules.omnichannel.adapters.whatsapp_cloud import WhatsAppCloudAdapter

    seen = []
    monkeypatch.setattr(
        WhatsAppCloudAdapter,
        "upload_media",
        lambda self, creds, phone_id, content, mime, *a, **k: seen.append((content, mime)) or "media-1",
    )
    return seen


def test_voice_is_sent_as_ogg(client, session_factory, monkeypatch):
    _ws, cid = _thread(session_factory)
    seen = _uploads(monkeypatch)
    res = _send(client, cid, _make(**OPUS_FILES["fragmented"]), "voice")
    assert res.status_code == 201, res.text
    body = res.json()
    assert (body["deliveryStatus"], body["mediaMime"]) == ("SENT", "audio/ogg")
    assert [mime for _content, mime in seen] == ["audio/ogg"]
    assert "Audio: opus" in _probe(seen[0][0])


def test_voice_is_shown_before_it_is_sent(client, session_factory, monkeypatch):
    """The stored recording plays as sound while the send still waits."""
    from modules.omnichannel.services.message_service import MessageService

    _ws, cid = _thread(session_factory)
    monkeypatch.setattr(
        MessageService,
        "_enqueue_and_finalize",
        lambda self, row, contact: self.conversations.message_items([row])[0],
    )
    content = _make(**OPUS_FILES["fragmented"])
    body = _send(client, cid, content, "voice").json()
    assert (body["deliveryStatus"], body["messageType"]) == ("QUEUED", "VOICE")
    assert (body["mediaMime"], body["voice"]) == ("audio/mp4", True)
    shown = client.get(body["mediaUrl"], headers=_auth(client))
    assert shown.status_code == 200
    assert shown.headers["content-type"] == "audio/mp4"
    assert shown.content == content


def test_aac_audio_is_sent_unchanged(client, session_factory, monkeypatch):
    _ws, cid = _thread(session_factory)
    seen = _uploads(monkeypatch)
    content = _make()
    res = _send(client, cid, content, "audio")
    assert res.status_code == 201, res.text
    assert res.json()["deliveryStatus"] == "SENT"
    assert seen == [(content, "audio/mp4")]


def test_opus_audio_is_refused_at_the_gateway(client, session_factory):
    import json

    ws, _cid = _thread(session_factory)
    res = client.post(
        "/api/v1/omnichannel/messages",
        files={"file": ("recording.mp4", _make(**OPUS_FILES["fragmented"]), "audio/mp4")},
        data={"payload": json.dumps({"to": "+60123456700", "type": "audio"})},
        headers={"Authorization": f"Bearer {_mint_key(client, ws)}"},
    )
    assert res.status_code == 422, res.text
    assert res.json()["error"]["code"] == "unsupported_media"
    assert "AAC" in res.json()["error"]["message"]


# ── A workflow file and Messenger ────────────────────────────────────────────
def test_workflow_file_kinds():
    from modules.omnichannel.services.workflow_files import WorkflowFileError, kind_for

    assert kind_for(_make(video=True), "a.mp4") == ("VIDEO", "video/mp4")
    assert kind_for(_make(), "a.mp4") == ("AUDIO", "audio/mp4")
    with pytest.raises(WorkflowFileError, match="convert it to AAC first") as caught:
        kind_for(_make(**OPUS_FILES["isom"]), "a.mp4")
    assert "voice" not in str(caught.value)  # a workflow file has no voice kind


def test_a_workflow_file_stored_as_video_loads_as_sound(session_factory):
    """A file uploaded before its tracks were read keeps working."""
    from modules.omnichannel.services import workflow_files

    ws = _default_workspace_id(session_factory)
    db = session_factory()
    try:
        row = workflow_files.store_upload(
            db, DEFAULT_TENANT_ID, ws, content=_make(), filename="a.mp4", created_by=None
        )
        row.kind, row.mime_type = "VIDEO", "video/mp4"
        db.commit()
        kind, content, _name = workflow_files.load(db, DEFAULT_TENANT_ID, ws, row.id)
        assert (kind, content) == ("AUDIO", _make())
    finally:
        db.close()


@pytest.mark.parametrize("video, mime", [(True, "video/mp4"), (False, "audio/mp4")])
def test_messenger_attachment(monkeypatch, video, mime):
    import httpx

    from modules.omnichannel.adapters import messenger

    content = _make(video=video)
    monkeypatch.setattr(messenger, "assert_deliverable", lambda *a, **k: None)
    client = httpx.Client(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, content=content))
    )
    adapter = messenger.MessengerAdapter(client=client)
    got = adapter._fetch_media_once(
        "https://cdn.fbsbx.com/a", {}, kind="VIDEO" if video else "AUDIO"
    )
    assert got == {"content": content, "mime_type": mime}
