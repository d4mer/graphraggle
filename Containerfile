FROM python:3.11-slim

RUN apt-get update && apt-get install -y --no-install-recommends     poppler-utils     libmagic1     curl     && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app /app/app
# The operational scripts run inside this container, not on the host: the paths they read and
# write (state/ingest.db, source_docs/, processed_docs/) are the container's, because that is what
# the worker recorded in documents.path. Running them on the host would store host paths the
# worker cannot resolve.
COPY scripts /app/scripts

ENV PYTHONUNBUFFERED=1

CMD ["uvicorn", "app.api:app", "--host", "0.0.0.0", "--port", "8000"]
