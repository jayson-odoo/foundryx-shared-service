# PO-FURTHER-DESC - the AutoCount further description reaches the CRM lines

Owner R1554 (30 Dec). Cause: `AUTOCOUNT_SINK_LINE_NOTES` is off (`app/config.py:764`), so every bulk push
drops `further_description_rtf`. The CRM side is ready.

## Facts (AutoCount AED_SORENTO, SELECT only, 30 Dec; documents dated from 2026-01-01)
Sizes count only the notes under the 2 MiB per-line cap, in characters (RTF is almost all ASCII, so about bytes).

| | documents | over 8 MiB | over 20 MiB | largest document | total |
|---|---|---|---|---|---|
| PO | 3,186 | 41 | 4 | 153 MB | 2.4 GB |
| SO | 52,203 | 0 | 0 | 1.7 MB | 6 MB |

- The CRM image's nginx takes 50 MB (`sorento_crm_frontend/nginx.conf` `client_max_body_size 50m`); no app cap on
  the ingest route. The host nginx in front is not in any repo: UNVERIFIED, crew reads it before the switch.
- Without a cap the largest PO is one request over 50 MB: refused, so its quantities stop syncing too.
- 118 PO lines hold one note over 2 MiB each; those are never sent (existing rule).

## Acceptance criteria
- AC-1 One document's notes total at most 20 MiB on the wire, measured as sent. Over it, the largest notes are left
  out (key absent, so the CRM keeps its copy) with one warning naming the document; every other field and note is sent.
- AC-2 A dry run is split by note size exactly like the push.
- AC-3 The SO and PO line check also reads the notes, so a note-only change re-sends its document.
- AC-4 Existing SO and PO tasks on the preset line check move to the new text and their stored checks reset (the next
  run seeds; nothing is re-sent). A hand-edited check is left alone with one warning.
- AC-5 The switch stays off by default; turning it on is a server setting.

## Line check cost
Two values per document: the total note length, and a checksum over notes up to 8,000 bytes. Longer notes (pictures)
count by length only: reading them on every check would be slow. A same-length edit inside such a note is still caught
when AutoCount stamps the header `LastModified` (a compared column by default). SPO is unchanged (it sends no notes).

## Rollout (crew, after merge)
1. Read the host nginx `client_max_body_size` for the CRM host; it must be at least 25m.
2. Deploy SS with `AUTOCOUNT_SINK_LINE_NOTES=true`.
3. Fill the reported PO only (below); read its 4 lines through the CRM API.
4. Run `further_description_repull` with `max_documents` small first, then the rest. Its `cursor` metadata picks the start:
   `{"entity": "po", "after": "<id>"}` skips the 52,203 sales orders, and with `max_documents: 1` and the id just below a
   PO it fills that PO alone. It stores about 2.4 GB for 2026
   POs, so check free disk and the replica first.

Reuse ladder: rung 1 (setting) for the send; rung 4 (small change to the existing chunker and line check) because one
document can exceed any request limit.
