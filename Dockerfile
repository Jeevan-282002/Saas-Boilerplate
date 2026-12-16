FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

RUN addgroup --system django && adduser --system --ingroup django django

COPY pyproject.toml ./
RUN python -c "import tomllib; print('\n'.join(tomllib.load(open('pyproject.toml','rb'))['project']['dependencies']))" > /tmp/requirements.txt \
    && pip install --no-cache-dir -r /tmp/requirements.txt \
    && rm -f /tmp/requirements.txt
COPY config ./config
COPY apps ./apps
COPY templates ./templates
COPY static ./static
COPY scripts/start_web.py ./scripts/start_web.py
COPY manage.py ./
RUN DJANGO_ENV=development DJANGO_SECRET_KEY=build-only-secret DJANGO_DEBUG=true python manage.py collectstatic --noinput
RUN chown -R django:django /app

USER django
EXPOSE 8000
CMD ["sh", "-c", "exec gunicorn config.wsgi:application --bind 0.0.0.0:${PORT:-8000} --workers 3 --timeout 60 --graceful-timeout 30 --access-logfile - --error-logfile -"]
