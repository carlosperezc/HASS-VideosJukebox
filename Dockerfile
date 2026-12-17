# MV Jukebox: Music Assistant playlists played as Kodi music videos, controlled from Home Assistant.
# Secrets (MA_TOKEN, MQTT_PASS, KODI_PASS) are passed at run time, never baked into the image.
FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    DATA_DIR=/data

WORKDIR /app
COPY pyproject.toml README.md ./
COPY src ./src
# ffmpeg + Intel VAAPI drivers (i965: up to Broadwell, iHD: newer): live conversion for Pi players
RUN apt-get update && apt-get install -y --no-install-recommends openssh-client ffmpeg \
        i965-va-driver intel-media-va-driver \
    && rm -rf /var/lib/apt/lists/* \
    && pip install . && useradd --uid 1000 --home-dir /tmp --no-create-home jukebox \
    && mkdir -p /data && chown jukebox /data

USER jukebox
VOLUME ["/data"]
CMD ["mv-jukebox"]
