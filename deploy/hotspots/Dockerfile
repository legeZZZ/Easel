FROM python:3.12-slim
WORKDIR /app
COPY deploy/hotspots/requirements.txt /app/requirements.txt
ARG PIP_INDEX_URL=https://pypi.org/simple
RUN --mount=type=bind,source=deploy/hotspots,target=/build-deps \
    if [ -d /build-deps/wheels ]; then \
        pip install --no-cache-dir --no-index --find-links=/build-deps/wheels -r /app/requirements.txt; \
    else \
        pip install --no-cache-dir -r /app/requirements.txt; \
    fi \
    && install -d -o 10001 -g 10001 /data
COPY --chown=10001:10001 easel/__init__.py easel/timeouts.py /app/easel/
COPY --chown=10001:10001 easel/trends /app/easel/trends
COPY --chown=10001:10001 config/trend-monitor.example.json /app/config/
USER 10001:10001
ENV HOTSPOT_DB=/data/hotspots.sqlite3 PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
EXPOSE 8080
CMD ["python", "-m", "uvicorn", "easel.trends.cloud:create_app", "--factory", "--host", "0.0.0.0", "--port", "8080"]
