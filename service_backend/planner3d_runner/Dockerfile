# Planner 3D script runner: runs the Python a Claude model wrote to build a 3D product.
# Build context = service_backend (copies ONLY planner3d_engine + planner3d_runner: no app
# code, no secrets). Deployed non-root, read-only, no capabilities, on an internal-only
# network (docker-compose.yml `planner3d_runner`).
FROM python:3.12-slim
COPY planner3d_runner/requirements.txt /tmp/req.txt
RUN pip install --no-cache-dir -r /tmp/req.txt && rm /tmp/req.txt
RUN useradd -r -u 10002 -s /usr/sbin/nologin runner
WORKDIR /runner
COPY planner3d_engine /runner/planner3d_engine
COPY planner3d_runner /runner/planner3d_runner
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONPATH=/runner PLANNER3D_RUNNER_CONTAINER=1 PLANNER3D_RUNNER_SWEEP=1
USER runner
EXPOSE 8012
HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if b'true' in urllib.request.urlopen('http://127.0.0.1:8012/health', timeout=3).read() else 1)"
ENTRYPOINT ["python", "-m", "planner3d_runner"]
