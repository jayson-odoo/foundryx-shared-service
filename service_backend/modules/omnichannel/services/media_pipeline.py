"""Uniform upload-by-id media pipeline (plan 12 §Locked D-Q2, AC-12-02/04/12).

ONE path for every outbound media source (inbox file · gateway multipart ·
gateway url→fetch): bytes → sniff mime (magic bytes; the declared type lies) →
per-workspace cap check (clamped ≤ Meta ceiling) → StorageService (``media_key``)
→ the send task later uploads to Meta ``/{phone}/media`` → ``media_id`` →
``adapter.send``.

Voice recordings arrive from the browser as webm or mp4 and are transcoded to
ogg/opus with **ffmpeg** in the send task (AC-12-04). This module owns the sniff,
cap and transcode primitives; the send task (``send_runner``) owns the Meta
upload + ``adapter.send``.
"""
from __future__ import annotations

import os
import shutil
import struct
import subprocess
import tempfile
from dataclasses import dataclass
from typing import FrozenSet, Iterator, List, NamedTuple, Optional, Tuple

# ── WhatsApp Cloud API hard ceilings (bytes) - never exceed these ────────────
# https://developers.facebook.com/docs/whatsapp/cloud-api/reference/media
META_CEILINGS = {
    "IMAGE": 5 * 1024 * 1024,
    "VIDEO": 16 * 1024 * 1024,
    "AUDIO": 16 * 1024 * 1024,
    "VOICE": 16 * 1024 * 1024,
    "DOCUMENT": 100 * 1024 * 1024,
    "STICKER": 500 * 1024,  # animated cap (static is 100KB)
}

# Accepted mimes per kind - Meta's fixed set (NOT tenant-configurable). For VOICE
# the browser sends webm or mp4; the accepted set here is what we upload AFTER transcode.
ACCEPTED_MIMES = {
    "IMAGE": {"image/jpeg", "image/png"},
    "VIDEO": {"video/mp4", "video/3gpp"},
    "AUDIO": {"audio/aac", "audio/mpeg", "audio/mp4", "audio/amr", "audio/ogg"},
    "VOICE": {"audio/ogg"},
    "DOCUMENT": {
        "application/pdf",
        "application/zip",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        "text/plain",
    },
    "STICKER": {"image/webp"},
}

# The raw recording mimes we accept as VOICE INPUT (pre-transcode).
_VOICE_INPUT_MIMES = {"video/webm", "audio/webm", "audio/ogg", "audio/mp4"}

# Firm limits for reading the tracks of an ISO file. A long browser recording has
# a few boxes per fragment; a file with more than this is not read.
_MAX_ISO_BOXES = 100_000
_MAX_ISO_TRACKS = 64
_ISO_VIDEO_HANDLERS = {b"vide", b"auxv", b"pict"}
# MPEG-4 AAC and the three MPEG-2 AAC profiles (ISO/IEC 14496-1 object types).
_AAC_OBJECT_TYPES = {0x40, 0x66, 0x67, 0x68}

# The most time one voice conversion may take.
TRANSCODE_TIMEOUT_SECONDS = 120


class MediaRejected(Exception):
    """Sniff / cap / transcode rejection. ``code`` is the stable machine code the
    gateway/inbox surfaces (``oversize`` | ``unsupported_media`` | ``transcode_failed``)."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass
class SniffedMedia:
    content: bytes
    mime: str
    size: int


class _IsoUnreadable(Exception):
    """The boxes are cut, malformed or over a limit."""


class _IsoTracks(NamedTuple):
    video: bool
    sound: FrozenSet[str]  # "aac" or the sample entry's own code, one per format


def _iso_boxes(
    data: bytes, pos: int, end: int, budget: List[int]
) -> Iterator[Tuple[bytes, int, int]]:
    """``(type, payload start, payload end)`` of each box in ``data[pos:end]``.
    Only headers are read, nothing is copied; a box must fit its parent."""
    while end - pos >= 8:
        budget[0] -= 1
        if budget[0] < 0:
            raise _IsoUnreadable
        size, kind = struct.unpack_from(">I4s", data, pos)
        header = 8
        if size == 1:  # 64-bit size
            if end - pos < 16:
                raise _IsoUnreadable
            size, header = struct.unpack_from(">Q", data, pos + 8)[0], 16
        elif size == 0 and end == len(data):  # the last box runs to the end of the file
            size = end - pos
        if size < header or size > end - pos:
            raise _IsoUnreadable
        yield kind, pos + header, pos + size
        pos += size


def _iso_child(
    data: bytes, span: Tuple[int, int], path: Tuple[bytes, ...], budget: List[int]
) -> Tuple[int, int]:
    """The payload span of the first box at ``path`` below ``span``."""
    for name in path:
        for kind, start, end in _iso_boxes(data, *span, budget):
            if kind == name:
                span = (start, end)
                break
        else:
            raise _IsoUnreadable
    return span


def _is_aac(data: bytes, esds: Tuple[int, int]) -> bool:
    """Whether an ``esds`` box (ISO/IEC 14496-14) describes AAC; ``mp4a`` can
    hold other formats too, such as MP3."""
    body = data[esds[0] : min(esds[1], esds[0] + 512)]

    def descriptor(pos: int, tag: int) -> int:
        if body[pos] != tag:
            raise _IsoUnreadable
        pos += 1
        for _ in range(3):  # the length takes 1 to 4 bytes
            if not body[pos] & 0x80:
                break
            pos += 1
        return pos + 1

    try:
        pos = descriptor(4, 0x03)
        flags = body[pos + 2]
        pos += 3
        if flags & 0x80:
            pos += 2
        if flags & 0x40:
            pos += 1 + body[pos]
        if flags & 0x20:
            pos += 2
        return body[descriptor(pos, 0x04)] in _AAC_OBJECT_TYPES
    except IndexError as exc:
        raise _IsoUnreadable from exc


def _sound_formats(data: bytes, mdia: Tuple[int, int], budget: List[int]) -> List[str]:
    stsd = _iso_child(data, mdia, (b"minf", b"stbl", b"stsd"), budget)
    formats = []
    for kind, start, end in _iso_boxes(data, stsd[0] + 8, stsd[1], budget):
        if kind == b"mp4a":
            esds = _iso_child(data, (start + 28, end), (b"esds",), budget)
            formats.append("aac" if _is_aac(data, esds) else "mp4a")
        else:
            formats.append(kind.decode("latin-1"))
    if not formats:
        raise _IsoUnreadable
    return formats


def _iso_tracks(data: bytes) -> Optional[_IsoTracks]:
    """What an ISO file (mp4 / m4a / 3gp) holds, from its own track boxes
    (moov/trak/mdia/hdlr). The ``moov`` box may be first (a browser recording) or
    last. None when the file is cut, malformed, over a limit or has no media."""
    budget = [_MAX_ISO_BOXES]
    moov, has_media = None, False
    try:
        # The whole top level is walked, so a file that was cut is noticed.
        for kind, start, end in _iso_boxes(data, 0, len(data), budget):
            if kind == b"moov" and moov is None:
                moov = (start, end)
            elif kind == b"mdat" and end > start:
                has_media = True
        if moov is None or not has_media:
            return None
        handlers, sound = [], set()
        for kind, start, end in _iso_boxes(data, *moov, budget):
            if kind != b"trak":
                continue
            if len(handlers) >= _MAX_ISO_TRACKS:
                return None
            mdia = _iso_child(data, (start, end), (b"mdia",), budget)
            hdlr = _iso_child(data, mdia, (b"hdlr",), budget)
            if hdlr[1] - hdlr[0] < 12:
                return None
            handler = data[hdlr[0] + 8 : hdlr[0] + 12]
            handlers.append(handler)
            if handler == b"soun":
                sound.update(_sound_formats(data, mdia, budget))
    except _IsoUnreadable:
        return None
    return _IsoTracks(any(h in _ISO_VIDEO_HANDLERS for h in handlers), frozenset(sound))


def mp4_audio_refusal(content: bytes, *, voice_possible: bool = True) -> Optional[str]:
    """Why an ``audio/mp4`` file cannot go out as AUDIO, or None. WhatsApp plays
    AAC in an MP4 and no other sound format. ``voice_possible`` is False where the
    sender cannot choose a voice message."""
    tracks = _iso_tracks(content)
    if tracks is None or tracks.sound <= {"aac"}:
        return None
    advice = (
        "Send this file as a voice message, or convert it to AAC first."
        if voice_possible
        else "Please convert it to AAC first."
    )
    return f"An MP4 sent as audio must hold AAC sound. {advice}"


def detect_media_mime(content: bytes, filename: Optional[str] = None) -> Optional[str]:
    """Sniff a WhatsApp media blob by magic bytes. Returns the detected mime or
    None (= reject). The declared content-type is IGNORED - browsers derive it
    from the extension, which lies."""
    if not content:
        return None
    if content.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if content.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if content[:4] == b"RIFF" and content[8:12] == b"WEBP":
        return "image/webp"
    if content[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if content.startswith(b"%PDF-"):
        return "application/pdf"
    if content[:4] == b"OggS":
        return "audio/ogg"
    if content[:5] == b"#!AMR":
        return "audio/amr"
    if content[:3] == b"ID3" or content[:2] in (b"\xff\xfb", b"\xff\xf3", b"\xff\xf2"):
        return "audio/mpeg"
    if content[:2] in (b"\xff\xf1", b"\xff\xf9"):
        return "audio/aac"
    # EBML (webm / matroska) - the browser MediaRecorder voice/video format.
    if content[:4] == b"\x1aE\xdf\xa3":
        return "video/webm"
    # ISO Base Media File Format (mp4 / m4a / 3gp): 'ftyp' box at offset 4. The
    # tracks decide between sound and video; the brand only when they cannot be read.
    if content[4:8] == b"ftyp":
        brand = content[8:12]
        tracks = _iso_tracks(content)
        has_video = tracks is not None and tracks.video
        if tracks is not None and tracks.sound and not has_video:
            return "audio/mp4"
        if brand[:3] == b"3gp":
            return "video/3gpp"
        if brand[:3] in (b"M4A", b"M4B") and not has_video:
            return "audio/mp4"
        return "video/mp4"
    # Office/zip container (document family). The office sub-type is refined from
    # the extension WITHIN the magic-verified zip family (never a security call).
    if content[:4] in (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08"):
        ext = os.path.splitext(filename or "")[1].lower()
        return {
            ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        }.get(ext, "application/zip")
    # Block executables outright before the text fallback.
    if content[:2] == b"MZ" or content[:4] == b"\x7fELF":
        return None
    head = content[:512].lstrip().lower()
    if head.startswith(b"<") :  # SVG/HTML/XML - script-bearing markup
        return None
    try:
        content.decode("utf-8")
    except (UnicodeDecodeError, AttributeError):
        return None
    return "text/plain"


def sniff_and_validate(
    kind: str,
    content: bytes,
    *,
    filename: Optional[str],
    max_bytes: int,
) -> SniffedMedia:
    """Sniff + cap-check a raw upload for ``kind`` (IMAGE/VIDEO/AUDIO/VOICE/
    DOCUMENT/STICKER). Raises ``MediaRejected`` on a wrong mime or oversize.
    VOICE is validated against the raw recording mimes (transcode happens later
    in the send task)."""
    kind = (kind or "").upper()
    if kind not in META_CEILINGS:
        raise MediaRejected("unsupported_media", f"Unsupported media kind '{kind}'.")
    size = len(content or b"")
    if size == 0:
        raise MediaRejected("unsupported_media", "The uploaded file is empty.")
    if size > max_bytes:
        raise MediaRejected(
            "oversize",
            f"File is {size} bytes; the limit for {kind.lower()} is {max_bytes} bytes.",
        )
    mime = detect_media_mime(content, filename)
    if mime is None:
        raise MediaRejected("unsupported_media", "The file type could not be verified.")
    allowed = _VOICE_INPUT_MIMES if kind == "VOICE" else ACCEPTED_MIMES[kind]
    if mime not in allowed:
        raise MediaRejected(
            "unsupported_media",
            f"'{mime}' is not an accepted {kind.lower()} type.",
        )
    if mime == "audio/mp4":
        if kind == "VOICE":
            # The brand alone is not enough: the conversion needs a readable sound track.
            tracks = _iso_tracks(content)
            refusal = None if tracks and tracks.sound else "The sound in this file could not be read."
        else:
            refusal = mp4_audio_refusal(content)
        if refusal:
            raise MediaRejected("unsupported_media", refusal)
    return SniffedMedia(content=content, mime=mime, size=size)


def _ffmpeg_exe() -> str:
    """Resolve an ffmpeg binary. Prefer a system ffmpeg on PATH (the Docker image
    ships a full build); otherwise fall back to the static binary bundled by the
    ``imageio-ffmpeg`` pip dependency, so a native local boot (no brew/apt ffmpeg)
    still transcodes voice notes. Returns ``"ffmpeg"`` if neither resolves, so the
    subprocess still raises a clean FileNotFoundError → transcode_failed."""
    system = shutil.which("ffmpeg")
    if system:
        return system
    try:
        import imageio_ffmpeg  # optional; installed via requirements

        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return "ffmpeg"


def transcode_voice(content: bytes) -> bytes:
    """Transcode a browser voice recording (webm or mp4) → ogg/opus via ffmpeg so
    WhatsApp treats it as a true voice note (AC-12-04). A failure raises
    ``MediaRejected('transcode_failed')`` - never a silent no-op. ``-vn`` leaves
    out the cover picture an M4A can carry. Tests monkeypatch this."""
    with tempfile.TemporaryDirectory() as tmp:
        src = os.path.join(tmp, "in")
        dst = os.path.join(tmp, "out.ogg")
        with open(src, "wb") as fh:
            fh.write(content)
        try:
            subprocess.run(
                [_ffmpeg_exe(), "-y", "-i", src, "-vn", "-c:a", "libopus", "-b:a", "32k", dst],
                capture_output=True,
                check=True,
                timeout=TRANSCODE_TIMEOUT_SECONDS,
            )
        except (
            FileNotFoundError,
            subprocess.CalledProcessError,
            subprocess.TimeoutExpired,
        ) as exc:
            raise MediaRejected(
                "transcode_failed", "Could not process the voice recording."
            ) from exc
        with open(dst, "rb") as fh:
            return fh.read()
