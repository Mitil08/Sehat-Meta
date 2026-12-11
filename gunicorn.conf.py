import os

bind = f"0.0.0.0:{os.getenv('PORT', '8080')}"
workers = max(1, min(4, int(os.getenv("GUNICORN_WORKERS", "2"))))
timeout = max(30, int(os.getenv("GUNICORN_TIMEOUT_SECONDS", "120")))
graceful_timeout = max(5, int(os.getenv("GUNICORN_GRACEFUL_TIMEOUT_SECONDS", "30")))
keepalive = 5
accesslog = "-"
errorlog = "-"
