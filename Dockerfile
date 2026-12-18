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

RUN apt-get -y update
RUN apt-get -y upgrade
# ffmpeg for audio extraction/playback
RUN apt-get install -y ca-certificates ffmpeg

# yt-dlp needs a JS runtime (node/deno/bun) to solve YouTube signature
# challenges; the Debian nodejs package is too old (ejs dropped Node 20),
# so install the official NodeSource LTS build. curl is required by the
# NodeSource setup script and is not present in the slim base image.
ENV NODE_VERSION=26.15.1
RUN apt install -y curl
RUN unset PREFIX && curl -o- https://raw.githubusercontent.com/nvm-sh/nvm/v0.42.0/install.sh | bash
ENV NVM_DIR=/root/.nvm
RUN unset PREFIX && . "$NVM_DIR/nvm.sh" && nvm install ${NODE_VERSION}
RUN unset PREFIX && . "$NVM_DIR/nvm.sh" && nvm use v${NODE_VERSION}
RUN unset PREFIX && . "$NVM_DIR/nvm.sh" && nvm alias default v${NODE_VERSION}
ENV PATH="/root/.nvm/versions/node/v${NODE_VERSION}/bin/:${PATH}"

RUN python -m pip install --upgrade pip
RUN pip install -r requirements.txt

CMD [ "python", "-u", "main.py" ]