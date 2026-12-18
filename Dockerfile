FROM python:3.12-slim

WORKDIR /birbia-station

# Secrets (BOT_TOKEN, BOT_DEV_TOKEN, AI_MODEL_AUTH_TOKEN) are injected at
# runtime via the .env file passed by docker-compose, never baked into the image.
ENV ENV_IS_DEV=False
ENV PREFIX="birbia"
ENV DEV_PREFIX="birbia-beta"
ENV DISCONNECT_DELAY=600
ENV CMD_TIMEOUT=2
ENV MAX_CACHE_ENTRIES=20
ENV LANGUAGE=en
ENV LOG_LEVEL="INFO"

COPY . .

# ffmpeg for audio extraction/playback, and Node.js for yt-dlp JavaScript support.
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates curl ffmpeg gnupg libopus0 \
    && curl -fsSL https://deb.nodesource.com/setup_22.x -o /tmp/nodesource_setup.sh \
    && bash /tmp/nodesource_setup.sh \
    && apt-get install -y --no-install-recommends nodejs \
    && rm /tmp/nodesource_setup.sh \
    && rm -rf /var/lib/apt/lists/*

RUN python -m pip install --upgrade pip
RUN pip install -r requirements.txt

CMD [ "python", "-u", "main.py" ]