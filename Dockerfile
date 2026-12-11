FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    APP_ENV=production \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

RUN groupadd --gid 10001 sehat && useradd --uid 10001 --gid sehat --create-home sehat

COPY requirements.txt requirements.txt
RUN python -m pip install --no-cache-dir -r requirements.txt

COPY app.py wsgi.py gunicorn.conf.py ./
COPY services ./services
COPY scripts ./scripts
COPY static ./static
COPY templates ./templates
COPY docs ./docs
COPY README.md README.txt LICENSE CONTRIBUTORS.md ./

RUN mkdir -p /tmp/sehat-meta /app/instance && chown -R sehat:sehat /app /tmp/sehat-meta

USER sehat

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import os,urllib.request; port=os.getenv('PORT','8080'); urllib.request.urlopen('http://127.0.0.1:'+port+'/api/liveness',timeout=3).read()" || exit 1

CMD ["sh","-c","exec gunicorn -c gunicorn.conf.py wsgi:app"]
