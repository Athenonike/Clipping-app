# Media service image: API (default) or worker (`media-worker`). Build from the repo root:
#   docker build -f services/media/Dockerfile -t clipping-media .
FROM python:3.12-slim

RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg fonts-inter fonts-dejavu-core fonts-liberation \
 && rm -rf /var/lib/apt/lists/*
COPY --from=ghcr.io/astral-sh/uv:0.11 /uv /usr/local/bin/uv

WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PROJECT_ENVIRONMENT=/opt/venv PATH=/opt/venv/bin:$PATH
COPY packages/contracts/python /app/packages/contracts/python
COPY services/media/pyproject.toml services/media/uv.lock /app/services/media/
WORKDIR /app/services/media
RUN uv sync --frozen --no-dev --no-install-project
COPY services/media/src ./src
RUN uv sync --frozen --no-dev

EXPOSE 8000
CMD ["media-api"]
