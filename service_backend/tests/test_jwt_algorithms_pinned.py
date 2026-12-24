"""FOSS-29: JWTs are PyJWT (python-jose and ecdsa had advisories with no
fixed release and are gone). This pins the rules that keep algorithm
confusion out of reach:

- every ``jwt.decode`` names a literal ``algorithms=`` list of HMAC
  algorithms, never ``none``;
- every ``jwt.encode`` signs with a named HMAC algorithm;
- signature checks are never switched off, except the unverified read of
  ``iss`` that picks the omnichannel embed connection whose secret then
  verifies the same assertion, and the refusal-text choice in
  ``app/assertions.py`` for an assertion that already failed;
- nothing imports python-jose or ecdsa, and ``jwt`` is PyJWT.
"""
from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCES = [p for d in ("app", "modules", "scripts") for p in (ROOT / d).rglob("*.py")]

# The only places an unverified decode is allowed: the issuer lookup that
# picks the connection, and the refusal-text choice for an assertion that
# already failed verification (FOSS-27).
UNVERIFIED_READS = {"modules/omnichannel/services/embed_session_service.py", "app/assertions.py"}


def _calls(name: str):
    for path in SOURCES:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                if node.func.attr == name and isinstance(node.func.value, ast.Name) and node.func.value.id == "jwt":
                    yield path, node


def _hmac_name(node: ast.AST, settings_ok: bool = True) -> bool:
    if isinstance(node, ast.Constant):
        return isinstance(node.value, str) and node.value.startswith("HS")
    # settings.jwt_algorithm / a module constant: checked at runtime below.
    return settings_ok and isinstance(node, (ast.Attribute, ast.Name))


def test_every_jwt_decode_names_hmac_algorithms():
    found = list(_calls("decode"))
    assert found, "no jwt.decode call found: the scan is broken"
    for path, node in found:
        where = f"{path}:{node.lineno}"
        kw = {k.arg: k.value for k in node.keywords}
        assert "algorithms" in kw, f"{where} jwt.decode without algorithms="
        value = kw["algorithms"]
        assert isinstance(value, ast.List) and value.elts, f"{where} algorithms= must be a literal list"
        for elt in value.elts:
            assert _hmac_name(elt), f"{where} non-HMAC algorithm"
            if isinstance(elt, ast.Constant):
                assert str(elt.value).lower() != "none", where


def test_every_jwt_encode_signs_with_a_named_hmac_algorithm():
    found = list(_calls("encode"))
    assert found, "no jwt.encode call found: the scan is broken"
    for path, node in found:
        kw = {k.arg: k.value for k in node.keywords}
        assert "algorithm" in kw and _hmac_name(kw["algorithm"]), f"{path}:{node.lineno}"


def test_signature_checks_are_never_switched_off_outside_the_issuer_lookup():
    for path, node in _calls("decode"):
        kw = {k.arg: k.value for k in node.keywords}
        options = kw.get("options")
        if not isinstance(options, ast.Dict):
            continue
        for key, value in zip(options.keys, options.values):
            if isinstance(key, ast.Constant) and key.value == "verify_signature":
                rel = path.relative_to(ROOT).as_posix()
                assert rel in UNVERIFIED_READS, f"{rel}:{node.lineno} turns off the signature check"
                assert isinstance(value, ast.Constant) and value.value is False


def test_module_level_algorithm_constants_are_hmac():
    from app.config import settings
    from modules.planner3d.studio_adapter import auth as studio_auth

    assert settings.jwt_algorithm.startswith("HS")
    assert studio_auth._ALG.startswith("HS")


def test_nothing_uses_python_jose_or_ecdsa_and_jwt_is_pyjwt():
    import jwt

    assert hasattr(jwt, "PyJWTError"), "the jwt module is not PyJWT"
    for path in SOURCES:
        text = path.read_text(encoding="utf-8")
        for banned in ("from jose", "import jose", "import ecdsa", "from ecdsa"):
            assert banned not in text, f"{path}: {banned}"
