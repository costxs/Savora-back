FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir --require-hashes -r requirements.txt

COPY app ./app

RUN useradd --system --uid 10001 pdv
USER pdv

EXPOSE 3001

# Um único processo: o canal de eventos e o limite de tentativas ficam em memória.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "3001", "--workers", "1", "--no-server-header"]
