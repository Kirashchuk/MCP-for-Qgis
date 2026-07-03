FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    QGIS_MONITOR_RUNTIME=/data

WORKDIR /app
COPY pyproject.toml README.md ./
COPY codex_qgis_mcp ./codex_qgis_mcp
RUN pip install --no-cache-dir . && \
    useradd --create-home --uid 10001 agro && \
    mkdir -p /data && chown -R agro:agro /data

USER agro
EXPOSE 8765
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8765/healthz', timeout=3)"
CMD ["python", "-m", "codex_qgis_mcp.preview_server", "--host", "0.0.0.0", "--port", "8765", "--with-scheduler"]
