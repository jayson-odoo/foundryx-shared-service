"""FOSS-26: generated files never carry an outsider's formula or a path escape.

CSV: a public-form answer, a form name or a tenant-typed label that starts with
``= + - @`` / tab / CR opens as a formula in Excel or Sheets. Every cell (and
header) of a CSV export goes through the one guard ``sanitize_cell``.

ZIP: a Drive file name such as ``../../x.txt`` or ``C:\\x`` became a
path-escaping archive entry. The ZIP writer emits base names only, inside the
folder the archive is extracted to.
"""
import csv
import io
import os
import zipfile

import pytest

from app.import_engine.sanitize import sanitize_cell
from tests.conftest import ACTIVE_EMAIL, ACTIVE_PASSWORD

ATTACKS = ["=1+1", "+cmd", "-2+3", "@SUM(1)", "\t=1+1", "\r=1+1"]


def _admin(client):
    res = client.post("/auth/login", json={"email": ACTIVE_EMAIL, "password": ACTIVE_PASSWORD})
    assert res.status_code == 200, res.text
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


def _rows(text):
    return list(csv.reader(io.StringIO(text)))


def _assert_no_formula(cells):
    for cell in cells:
        if cell and cell[0] in ("=", "+", "@", "\t", "\r"):
            raise AssertionError(f"formula cell reached the CSV: {cell!r}")
        if cell.startswith("-") and not cell.lstrip("-").replace(".", "", 1).isdigit():
            raise AssertionError(f"formula cell reached the CSV: {cell!r}")


def _note_doc(label="Note"):
    return {
        "schemaVersion": 1,
        "pages": [
            {
                "id": "p1",
                "title": "Page",
                "sections": [
                    {
                        "id": "s1",
                        "fields": [
                            {"id": "f1", "type": "text", "key": "note", "label": label, "required": False},
                        ],
                    }
                ],
            }
        ],
    }


def _public_form(client, h, name="Feedback"):
    res = client.post("/forms", json={"name": name, "access": "public"}, headers=h)
    assert res.status_code == 201, res.text
    form = res.json()
    assert client.patch(f"/forms/{form['id']}", json={"draftDefinition": _note_doc()}, headers=h).status_code == 200
    assert client.post(f"/forms/{form['id']}/publish", headers=h).status_code == 200
    return form


# ---- the guard itself ----


def test_guard_prefixes_every_formula_lead():
    for value in ATTACKS:
        assert sanitize_cell(value) == "'" + value


def test_guard_keeps_plain_numbers_readable():
    assert sanitize_cell("-5") == "-5"
    assert sanitize_cell("-12.50") == "-12.50"
    assert sanitize_cell(-3) == "-3"
    assert sanitize_cell(-1.25) == "-1.25"
    assert sanitize_cell("2026-12-21") == "2026-12-21"
    # Still a formula, still guarded.
    assert sanitize_cell("-5\n=1+1") == "'-5\n=1+1"
    assert sanitize_cell("-5+1") == "'-5+1"
    assert sanitize_cell("-") == "'-"


# ---- form exports through the routes ----


def test_submission_export_cells_are_formula_safe(client):
    h = _admin(client)
    form = _public_form(client, h)
    for value in ATTACKS:
        res = client.post(
            f"/public/forms/default/{form['slug']}/submissions",
            json={"answers": {"note": value}},
        )
        assert res.status_code == 204, res.text

    res = client.get(
        f"/forms/{form['id']}/submissions/export?columns=answers.note,respondent,=HEADER()",
        headers=h,
    )
    assert res.status_code == 200, res.text
    assert res.headers["content-type"].startswith("text/csv")
    rows = _rows(res.text)
    _assert_no_formula([c for row in rows for c in row])
    assert rows[0][2] == "'=HEADER()"
    notes = sorted(r[0] for r in rows[1:])
    # Each attack arrives as literal text, the value after the guard's `'`.
    stored = {n[1:] for n in notes if n.startswith("'")}
    assert {"=1+1", "+cmd", "-2+3", "@SUM(1)"} <= stored


def test_submission_export_keeps_plain_negative_number(client):
    h = _admin(client)
    form = _public_form(client, h)
    res = client.post(
        f"/public/forms/default/{form['slug']}/submissions",
        json={"answers": {"note": "-5"}},
    )
    assert res.status_code == 204, res.text
    res = client.get(f"/forms/{form['id']}/submissions/export?columns=answers.note", headers=h)
    assert _rows(res.text)[1] == ["-5"]


def test_forms_list_export_cells_are_formula_safe(client):
    h = _admin(client)
    _public_form(client, h, name="=HYPERLINK(\"http://example.invalid\",\"x\")")
    res = client.get("/forms/export?columns=name,status,access", headers=h)
    assert res.status_code == 200, res.text
    cells = [c for row in _rows(res.text) for c in row]
    _assert_no_formula(cells)
    assert "'=HYPERLINK(\"http://example.invalid\",\"x\")" in cells


def test_roles_export_cells_are_formula_safe(client):
    h = _admin(client)
    res = client.post("/roles", json={"name": "@SUM(1) role", "description": "=1+1"}, headers=h)
    assert res.status_code in (200, 201), res.text
    res = client.post("/roles/export", json={"columns": ["name", "description"]}, headers=h)
    assert res.status_code == 200, res.text
    cells = [c for row in _rows(res.text) for c in row]
    _assert_no_formula(cells)
    assert "'@SUM(1) role" in cells and "'=1+1" in cells


def test_drive_type_and_share_exports_are_formula_safe(client):
    h = _admin(client)
    res = client.post(
        "/documents/types",
        json={"name": "=1+1 type", "description": "@SUM(1)", "allowedExts": ["pdf"], "maxMb": 5},
        headers=h,
    )
    assert res.status_code == 201, res.text
    job = client.post("/documents/types/export", json={}, headers=h)
    assert job.status_code == 202, job.text
    res = client.get(f"/documents/download-jobs/{job.json()['id']}/content", headers=h)
    assert res.status_code == 200, res.text
    cells = [c for row in _rows(res.text) for c in row]
    _assert_no_formula(cells)
    assert "'=1+1 type" in cells and "'@SUM(1)" in cells

    import uuid

    folder = client.post(
        "/documents/folders", json={"name": f"S-{uuid.uuid4().hex[:8]}", "parentId": None}, headers=h
    ).json()
    up = _upload(client, h, "seed.txt", TEXT, folder["id"])
    assert client.patch(f"/documents/files/{up['id']}", json={"name": "+cmd.txt"}, headers=h).status_code == 200
    share = client.post(
        "/documents/shares/ensure", json={"targetKind": "file", "targetId": up["id"]}, headers=h
    )
    assert share.status_code == 200, share.text
    job = client.post("/documents/shares/export", json={}, headers=h)
    assert job.status_code == 202, job.text
    res = client.get(f"/documents/download-jobs/{job.json()['id']}/content", headers=h)
    assert res.status_code == 200, res.text
    cells = [c for row in _rows(res.text) for c in row]
    _assert_no_formula(cells)
    assert "'+cmd.txt" in cells


# ---- Drive ZIP names ----

PDF = b"%PDF-1.4\n%test\n" + b"0" * 64
TEXT = b"hello,world\n"


def _upload(client, h, filename, content, folder_id):
    res = client.post(
        "/documents/files",
        files={"file": (filename, content, "application/octet-stream")},
        data={"folder_id": folder_id},
        headers=h,
    )
    assert res.status_code in (200, 201), res.text
    return res.json()


def _zip_for(client, h, names, tmp_path):
    import uuid

    folder = client.post(
        "/documents/folders", json={"name": f"Zip-{uuid.uuid4().hex[:8]}", "parentId": None}, headers=h
    )
    assert folder.status_code == 201, folder.text
    fid = folder.json()["id"]
    for i, name in enumerate(names):
        up = _upload(client, h, f"seed-{i}.txt", TEXT, fid)
        res = client.patch(f"/documents/files/{up['id']}", json={"name": name}, headers=h)
        assert res.status_code == 200, res.text
    job = client.post("/documents/download-jobs", json={"folderIds": [fid]}, headers=h)
    assert job.status_code == 201, job.text
    assert job.json()["status"] == "ready", job.json()
    content = client.get(f"/documents/download-jobs/{job.json()['id']}/content", headers=h)
    assert content.status_code == 200
    return zipfile.ZipFile(io.BytesIO(content.content))


def _extract_inside(zf, tmp_path):
    root = tmp_path / "out"
    root.mkdir()
    real_root = os.path.realpath(root)
    for info in zf.infolist():
        # Manual, unsafe-by-design extraction: what a naive unzip tool does.
        target = os.path.realpath(os.path.join(root, info.filename))
        assert os.path.commonpath([real_root, target]) == real_root, info.filename
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with open(target, "wb") as fh:
            fh.write(zf.read(info))
    return sorted(os.listdir(root))


def test_zip_entries_never_escape_the_extract_folder(client, tmp_path):
    h = _admin(client)
    names = ["../../x.txt", "/etc/x", "C:\\x", "evil\x00.txt", "a/b/../../c.txt", "..", "\x01\x1f", "b.txt:ads", "z.txt. "]
    zf = _zip_for(client, h, names, tmp_path)
    for info in zf.infolist():
        name = info.filename
        assert "/" not in name and "\\" not in name, name
        assert name not in ("", ".", ".."), name
        assert not any(ord(ch) < 32 or ord(ch) == 127 for ch in name), name
        assert ":" not in name, name
        assert not name.endswith((".", " ")), name
    extracted = _extract_inside(zf, tmp_path)
    assert len(extracted) == len(names)
    assert "x.txt" in extracted and "c.txt" in extracted


def test_zip_ordinary_names_are_byte_identical(client, tmp_path):
    h = _admin(client)
    names = ["Laporan bulanan Disember.txt", "报告 2026.txt", "v1.2.final.txt", "notes.txt", "notes.txt"]
    zf = _zip_for(client, h, names, tmp_path)
    got = sorted(i.filename for i in zf.infolist())
    assert got == sorted(
        ["Laporan bulanan Disember.txt", "报告 2026.txt", "v1.2.final.txt", "notes.txt", "notes (1).txt"]
    )


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("../../x.txt", "x.txt"),
        ("/etc/x", "x"),
        ("C:\\x", "x"),
        ("C:x.txt", "x.txt"),
        ("evil\x00.txt", "evil.txt"),
        ("..", "file"),
        ("...", "file"),
        ("report.txt. ", "report.txt"),
        ("a.txt:evil", "a.txt_evil"),
        ("CON", "_CON"),
        ("nul.txt", "_nul.txt"),
        ("fdp\u202eexe.pdf", "fdpexe.pdf"),
        ("\x85x.txt", "x.txt"),
        ("", "file"),
        ("   ", "file"),
        ("报告.pdf", "报告.pdf"),
        ("Laporan bulanan.txt", "Laporan bulanan.txt"),
    ],
)
def test_safe_zip_name(raw, expected):
    from app.services.document_service import safe_zip_name

    assert safe_zip_name(raw) == expected


def test_safe_zip_name_caps_length_and_keeps_extension():
    from app.services.document_service import safe_zip_name

    out = safe_zip_name("a" * 400 + ".pdf")
    assert out.endswith(".pdf")
    assert len(out.encode("utf-8")) <= 200


def test_zip_dedup_is_case_insensitive_and_capped():
    from app.services.document_service import ZIP_NAME_MAX_BYTES, _unique_zip_name, safe_zip_name

    used: set = set()
    assert _unique_zip_name("Report.txt", used) == "Report.txt"
    assert _unique_zip_name("report.txt", used) == "report (1).txt"
    long = safe_zip_name("b" * 400 + ".pdf")
    assert _unique_zip_name(long, used) == long
    second = _unique_zip_name(long, used)
    assert second.endswith(" (1).pdf")
    assert len(second.encode("utf-8")) <= ZIP_NAME_MAX_BYTES


def test_submission_export_fills_the_ui_columns(client):
    """The Submissions tab's Export now calls the server route with its own
    column keys, segment sentinel and sort (form-submissions-tab.tsx)."""
    h = _admin(client)
    form = _public_form(client, h)
    assert client.post(
        f"/public/forms/default/{form['slug']}/submissions", json={"answers": {"note": "=1+1"}}
    ).status_code == 204
    res = client.get(
        f"/forms/{form['id']}/submissions/export"
        "?columns=respondent,statusLabel,versionNumber,submittedAt,answers.note"
        "&segment=all&sort_by=submittedAt&sort_dir=desc&search=",
        headers=h,
    )
    assert res.status_code == 200, res.text
    rows = _rows(res.text)
    assert rows[0] == ["respondent", "statusLabel", "versionNumber", "submittedAt", "answers.note"]
    respondent, status_label, version, submitted_at, note = rows[1]
    assert respondent == "Anonymous"
    assert status_label and version and submitted_at
    assert note == "'=1+1"


def test_forms_list_export_fills_the_ui_columns(client):
    """The Forms list Export calls the server route with the list config's
    column keys (use-forms-list-config.tsx)."""
    h = _admin(client)
    form = _public_form(client, h, name="Plain list form")
    res = client.get(
        "/forms/export?columns=name,slug,status,access,submissionCount,updatedAt&status_view=active",
        headers=h,
    )
    assert res.status_code == 200, res.text
    rows = _rows(res.text)
    assert rows[0] == ["name", "slug", "status", "access", "submissionCount", "updatedAt"]
    row = next(r for r in rows[1:] if r[0] == "Plain list form")
    assert row[1] == form["slug"] and row[3] == "public" and row[4] == "0"
    assert row[2] and row[5]


def test_form_exports_write_dates_as_iso_utc(client):
    """The Export buttons switched from the browser builder (ISO `...Z` from
    the API) to the server routes; dates must keep that same Z form."""
    import re

    iso_z = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?Z$")
    h = _admin(client)
    form = _public_form(client, h, name="Dated form")
    assert client.post(
        f"/public/forms/default/{form['slug']}/submissions", json={"answers": {"note": "x"}}
    ).status_code == 204
    subs = _rows(
        client.get(f"/forms/{form['id']}/submissions/export?columns=submittedAt", headers=h).text
    )
    assert iso_z.match(subs[1][0]), subs[1][0]
    forms = _rows(client.get("/forms/export?columns=name,updatedAt", headers=h).text)
    row = next(r for r in forms[1:] if r[0] == "Dated form")
    assert iso_z.match(row[1]), row[1]


# ---- xlsx import template dropdowns (same cause: tenant text in a formula) ----


def _template_validations(options):
    import openpyxl

    from app.import_engine.registry import ImportColumn
    from app.import_engine.service import ImportService

    col = ImportColumn(key="tier", label="Tier", type="enum", options=options)
    content, _, _ = ImportService(None)._build_xlsx_template([col], ["Tier"])
    ws = openpyxl.load_workbook(io.BytesIO(content)).active
    return [dv.formula1 for dv in ws.data_validations.dataValidation]


def test_template_dropdown_escapes_quotes():
    formulas = _template_validations(['Gold "VIP"', "Silver"])
    assert formulas == ['"Gold ""VIP"",Silver"']


def test_template_dropdown_strips_control_characters():
    formulas = _template_validations(["Gold\x00\x1f", "Sil\nver"])
    assert formulas == ['"Gold,Silver"']


def test_template_dropdown_skipped_when_options_cannot_be_listed():
    # A comma would split one option into two; over 255 chars Excel refuses it.
    assert _template_validations(["Gold, plus", "Silver"]) == []
    assert _template_validations(["x" * 200, "y" * 60]) == []
    # 255 is the limit after escaping: 127 quotes double to 254, plus "a" = 255.
    assert _template_validations(['"' * 127 + "a"]) == ['"' + '""' * 127 + 'a"']
    assert _template_validations(['"' * 128]) == []


def test_template_dropdown_ordinary_options_unchanged():
    assert _template_validations(["Gold", "Silver", "Emas Muda", "金卡"]) == ['"Gold,Silver,Emas Muda,金卡"']
