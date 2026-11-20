FROM python:3.12-slim

WORKDIR /app

# ffmpeg is only used to shrink the offline clips to 32 kbps MP3 (~100 kB
# instead of ~1.3 MB, which would not fit in the board's 1 MB LittleFS).
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*
COPY backend/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt

COPY backend/main.py ./main.py

ENV PORT=8000
EXPOSE 8000

CMD ["sh", "-c", "uvicorn main:app --host 0.0.0.0 --port ${PORT:-8000}"]
