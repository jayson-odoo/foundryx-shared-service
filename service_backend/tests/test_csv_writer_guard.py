"""FOSS-26 drift guard: every CSV the backend writes passes the formula guard.

A writer that emits stored text raw lets a cell like ``=HYPERLINK(...)`` run
as a formula when the file opens in Excel or Sheets. Each ``writerow(...)``
in the backend must be built from ``sanitize_row`` / ``sanitize_cell`` (or a
helper in this file's register that wraps them), or be literal-only. A new
module that writes CSV must be added to ``GUARDED_HELPERS`` on purpose.
"""
import ast
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[1]
SCAN_DIRS = ("app", "modules")

# path -> extra helper names that return guarded cells (beyond sanitize_*).
GUARDED_HELPERS = {
    "app/api/v1/documents.py": set(),  # hand-built lines, cells via sanitize_row
    "app/import_engine/service.py": set(),
    "app/services/ai_service.py": set(),
    "app/services/catalog_service.py": set(),
    "app/services/form_service.py": set(),
    "app/services/integration_service.py": set(),
    "app/services/role_service.py": set(),
    "app/services/tenant_service.py": set(),
    "app/services/user_service.py": set(),
    "modules/omnichannel/routers/channels.py": set(),
    "modules/omnichannel/routers/workspaces.py": set(),
    "modules/omnichannel/services/contact_export_service.py": {"_column_value"},
    "modules/omnichannel/services/migration_service.py": set(),
    "modules/omnichannel/services/report_export_service.py": {"_cell"},
}
_GUARDS = {"sanitize_row", "sanitize_cell"}


def _csv_writer_files():
    out = set()
    for d in SCAN_DIRS:
        for path in (ROOT / d).rglob("*.py"):
            if "/tests/" in path.as_posix():
                continue
            text = path.read_text(encoding="utf-8")
            if "writer(" not in text and "chr(34), chr(34) * 2" not in text:
                continue
            tree = ast.parse(text)
            hand_built = "chr(34), chr(34) * 2" in text
            if hand_built or any(_is_csv_writer_call(n) for n in ast.walk(tree)):
                out.add(path.relative_to(ROOT).as_posix())
    return out


def _is_csv_writer_call(node):
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "writer"
        and isinstance(node.func.value, ast.Name)
        and "csv" in node.func.value.id
    )


def _names_called(node):
    names = set()
    for n in ast.walk(node):
        if isinstance(n, ast.Call):
            f = n.func
            names.add(f.id if isinstance(f, ast.Name) else getattr(f, "attr", ""))
    return names


def _literal_only(node):
    return all(
        isinstance(n, (ast.List, ast.Tuple, ast.Constant, ast.Load, ast.Name))
        for n in ast.walk(node)
    ) and not any(isinstance(n, ast.Name) for n in ast.walk(node))


def test_every_csv_writer_module_is_registered():
    found = _csv_writer_files()
    assert found - set(GUARDED_HELPERS) == set(), (
        "new CSV writer: run every cell through sanitize_row/sanitize_cell "
        "and register the file in GUARDED_HELPERS"
    )
    assert set(GUARDED_HELPERS) - found == set(), "stale GUARDED_HELPERS entry"


def test_every_writerow_is_guarded():
    bad = []
    for rel, helpers in GUARDED_HELPERS.items():
        tree = ast.parse((ROOT / rel).read_text(encoding="utf-8"))
        allowed = _GUARDS | helpers
        for n in ast.walk(tree):
            if (
                isinstance(n, ast.Call)
                and isinstance(n.func, ast.Attribute)
                and n.func.attr == "writerow"
            ):
                arg = n.args[0]
                if _literal_only(arg):
                    continue
                elts = arg.elts if isinstance(arg, (ast.List, ast.Tuple)) else [arg]
                for e in elts:
                    if isinstance(e, ast.Constant):
                        continue
                    if not (_names_called(e) & allowed):
                        bad.append(f"{rel}:{n.lineno}")
                        break
    assert bad == [], f"writerow cells not passed through the formula guard: {bad}"
