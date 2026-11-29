FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    STORAGE_ROOT=/app/storage \
    SEED_STORAGE_ROOT=/app/seed_storage

RUN useradd -m -u 1000 user

WORKDIR /app

COPY requirements-backend.txt /app/requirements-backend.txt
RUN pip install --no-cache-dir -r /app/requirements-backend.txt

COPY main.py /app/main.py
COPY core /app/core
COPY routers /app/routers
COPY scripts /app/scripts
COPY seed_data /app/seed_data

RUN mkdir -p /app/storage /app/seed_storage && \
    chown -R user:user /app

USER user

RUN python /app/scripts/build_seed_snapshots.py

EXPOSE 7860

CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "7860"]
