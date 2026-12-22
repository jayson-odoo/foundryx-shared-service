import logging
import os

from planner3d_runner.server import serve

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
serve(port=int(os.environ.get("PLANNER3D_RUNNER_PORT", "8012")))
