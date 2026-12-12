"""Celery app. Run the worker with the beat scheduler embedded (dev):

    celery -A config worker -B -l info

In production run `celery -A config beat` as exactly one process, plus any
number of `celery -A config worker` processes.
"""

import os

from celery import Celery

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

app = Celery("config")
app.config_from_object("django.conf:settings", namespace="CELERY")
app.autodiscover_tasks()
