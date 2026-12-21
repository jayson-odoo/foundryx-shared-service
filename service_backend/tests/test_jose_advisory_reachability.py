"""FOSS-29: python-jose and ecdsa carry advisories with no fixed release
(GHSA-3qf3-8w2g-rqmx: HMAC key confusion when ``algorithms`` is not
restricted; GHSA-wj6h-64fc-37mp: ECDSA signing timing; PYSEC-2025-185: JWE
decompression). requirements.txt pins the latest versions; this test keeps
every one of them unreachable: each ``jwt.decode`` names an HMAC-only
``algorithms=`` list, and nothing uses ``jose.jwe`` or ECDSA keys.
"""
from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCES = [p for d in ("app", "modules", "scripts") for p in (ROOT / d).rglob("*.py")]


def _calls(name: str):
    for path in SOURCES:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                if node.func.attr == name and isinstance(node.func.value, ast.Name) and node.func.value.id == "jwt":
                    yield path, node


def test_every_jwt_decode_restricts_algorithms():
    found = list(_calls("decode"))
    assert found, "no jwt.decode call found: the scan is broken"
    for path, node in found:
        kw = {k.arg: k.value for k in node.keywords}
        assert "algorithms" in kw, f"{path}:{node.lineno} jwt.decode without algorithms="
        value = kw["algorithms"]
        assert isinstance(value, ast.List) and value.elts, f"{path}:{node.lineno} algorithms= must be a literal list"
        for elt in value.elts:
            if isinstance(elt, ast.Constant):
                assert str(elt.value).startswith("HS"), f"{path}:{node.lineno} non-HMAC algorithm"


def test_the_configured_jwt_algorithm_is_hmac():
    from app.config import settings

    assert settings.jwt_algorithm.startswith("HS")


def test_nothing_uses_jwe_or_ecdsa():
    for path in SOURCES:
        text = path.read_text(encoding="utf-8")
        assert "jose import jwe" not in text and "jose.jwe" not in text, path
        assert "import ecdsa" not in text and "from ecdsa" not in text, path
