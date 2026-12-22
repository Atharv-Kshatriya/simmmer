FROM python:3.12-slim

# ffmpeg: voice notes as OGG/Opus; postgresql-client: pg_dump backups;
# fonts: Devanagari/Gujarati glyphs if anything is rendered server-side; libgomp1: LightGBM.
RUN apt-get update && apt-get install -y --no-install-recommends \
        ffmpeg postgresql-client fonts-noto-core libgomp1 \
    && rm -rf /var/lib/apt/lists/*

# A new named volume copies the owner of /data from the image, so the app user can write to it.
RUN useradd --create-home --uid 1000 simmmer \
    && mkdir -p /data && chown simmmer:simmmer /data
WORKDIR /app
COPY pyproject.toml README.md ./
COPY simmmer ./simmmer
RUN pip install --no-cache-dir ".[postgres,model]"

USER simmmer
ENV SIMMMER_MEDIA_DIR=/data/media \
    SIMMMER_OUTBOX_DIR=/data/outbox \
    SIMMMER_BACKUP_DIR=/data/backups \
    SIMMMER_SCOREBOARD_DIR=/data/scoreboard \
    SIMMMER_VOICE_DIR=/data/voice \
    SIMMMER_CORRECTION_DIR=/data/models/area \
    PYTHONUNBUFFERED=1
EXPOSE 8000
CMD ["simmmer", "serve", "--host", "0.0.0.0", "--port", "8000", "--forwarded-allow-ips", "*"]
