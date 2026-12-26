FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    JOBOS_API_ENV=production \
    JOBOS_API_HOST=0.0.0.0 \
    JOBOS_API_PORT=8000

WORKDIR /app

# Create non-root runtime user
RUN groupadd --system jobos && useradd --system --gid jobos --create-home jobos

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY main.py ./
COPY shared ./shared
COPY layers ./layers
COPY cli ./cli
COPY api ./api
COPY config ./config

RUN mkdir -p /app/data/logs /app/data/runtime /app/data/exports /app/data/letters /app/data/drafts \
    && chown -R jobos:jobos /app

USER jobos

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/v1/system/health/live', timeout=3).read()"

CMD ["uvicorn", "api.main:app", "--host", "0.0.0.0", "--port", "8000"]
