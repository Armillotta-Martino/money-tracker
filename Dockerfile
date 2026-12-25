# Works on the Raspberry Pi 4 (arm64) and on a PC (amd64).
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    DATA_DIR=/data

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .
RUN DEBUG=0 SECRET_KEY=build-only python manage.py collectstatic --noinput

# Run as a normal user. UID 1000 is the first user on Raspberry Pi OS, so the
# ./data folder on the Pi stays readable and writable by you.
RUN useradd --uid 1000 --create-home app \
    && mkdir -p /data \
    && chown -R app:app /data /app/staticfiles
USER app

# Database, uploads and backups live in a volume, outside the container.
VOLUME ["/data"]
EXPOSE 8000

HEALTHCHECK --interval=60s --timeout=10s --start-period=60s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/login/', timeout=8)" || exit 1

# Apply migrations at start, then serve with 2 workers (enough for 2 people).
# The net worth history can take a few seconds on the Pi: 120 s timeout.
CMD ["sh", "-c", "python manage.py migrate --noinput && exec gunicorn config.wsgi:application --bind 0.0.0.0:8000 --workers 2 --timeout 120 --access-logfile -"]
