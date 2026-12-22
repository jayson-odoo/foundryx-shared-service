"""Result-backend settings shared by every Celery app (SS-MEM-TRIM).

No code reads a Celery task result (no ``AsyncResult``/``.get()`` anywhere):
every outcome lives in Postgres (runs, jobs, deliveries). Storing results only
filled Redis with a ``celery-task-meta-*`` key per task for a day (~35k/day
from the beat ticks alone). ``result_expires`` is the backstop for a task that
opts back in with ``ignore_result=False``.
"""

CELERY_RESULT_SETTINGS = {
    "task_ignore_result": True,
    "result_expires": 3600,
}
