"""planner3d_runner - the separately deployed host that runs model-written 3D scripts.

Shared Service never runs a script Claude wrote in its own processes (they hold the
database URL, the Fernet key and the decrypted Anthropic key). The Claude worker posts
the script here; this container is non-root, read-only, has no capabilities, sits only on
an internal network (no internet) and is given no secrets. Each script still runs through
``planner3d_engine.sandbox.run_script`` (AST check, empty environment, rlimits, wall /
RSS / disk kill)."""
