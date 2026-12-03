FROM python:3.12-slim

WORKDIR /app
COPY pyproject.toml README.md ./
COPY wire ./wire

RUN pip install --no-cache-dir . \
    && useradd --create-home --uid 10001 wire
USER wire

ENV WIRE_HOST=0.0.0.0 \
    PORT=8765 \
    PYTHONUNBUFFERED=1

EXPOSE 8765

HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
    CMD python -c "import os, urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"PORT\", 8765)}/health', timeout=3)"

CMD ["python", "-m", "wire", "relay"]
