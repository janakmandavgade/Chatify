import os

bind = f"0.0.0.0:{os.environ.get('PORT', '5001')}"
workers = int(os.environ.get("GUNICORN_WORKERS", "2"))
threads = int(os.environ.get("GUNICORN_THREADS", "4"))
# LLM calls can take a while, especially on free models.
timeout = int(os.environ.get("GUNICORN_TIMEOUT", "180"))
accesslog = "-"
