"""Planner 3D pull worker (Mac). The claude-procedural engine it shares with Shared Service
lives in ``service_backend/planner3d_engine``; put that directory on the import path when it
is not installed (a checkout of the repo runs as-is)."""

import os as _os
import sys as _sys

try:  # pragma: no cover - import-path wiring
    import planner3d_engine as _engine  # noqa: F401
except ImportError:  # pragma: no cover
    _sys.path.insert(0, _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "service_backend"))
