"""The claude-procedural 3D engine, shared by the Mac pull worker (``planner3d_worker``)
and the Shared Service Claude worker (``modules.planner3d.services.claude_worker``).

Pure: no ``app`` / ``modules`` imports, so the separate ``planner3d_runner`` image and the
Mac worker can import it without the Shared Service backend."""
