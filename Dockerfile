# browser-agent: the console on port 8050 and the three demo sites (8051-8053, outside site 8059),
# with Playwright's own Chromium, installed at build time, so it needs no browser on the host.
# It builds for linux/amd64 and linux/arm64 (CI builds both; Playwright's Chromium has an arm64 Linux build).
#   docker build -t browser-agent:dev .
#   docker compose up --build
# The hosted version is the same image with PUBLIC_MODE=1: one port (8050), visitors bring their own key, the demo
# sites listen on 127.0.0.1 inside the container only (see the README, "Hosting it publicly"):
#   docker run -d --init -e PUBLIC_MODE=1 -p 127.0.0.1:8050:8050 browser-agent:dev
FROM python:3.15-slim

ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    BROWSER_AGENT_DATA=/data \
    PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1
WORKDIR /app

# 1. The dependencies, from the lock file only, so this layer is reused until uv.lock changes.
RUN --mount=from=ghcr.io/astral-sh/uv:0.13.10,source=/uv,target=/bin/uv \
    --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=uv.lock,target=uv.lock \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    uv sync --frozen --no-dev --no-install-project

# 2. Playwright's Chromium for the version just installed, and the system libraries it needs. Headless shell only:
#    a container has no screen. libatomic1 is for Playwright's bundled Node driver, which the slim image lacks.
RUN apt-get update && apt-get install -y --no-install-recommends libatomic1 \
 && playwright install --with-deps --only-shell chromium \
 && rm -rf /var/lib/apt/lists/*

# 3. The project itself.
COPY pyproject.toml uv.lock README.md ./
COPY src ./src
RUN --mount=from=ghcr.io/astral-sh/uv:0.13.10,source=/uv,target=/bin/uv \
    --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-editable

RUN useradd --create-home --uid 10001 app && mkdir -p /data && chown app:app /data
USER app
VOLUME ["/data"]
EXPOSE 8050 8051 8052 8053 8059
HEALTHCHECK --interval=15s --timeout=5s --start-period=20s --retries=3 \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8050/healthz', timeout=4)"]
CMD ["browser-agent", "serve", "--host", "0.0.0.0", "--port", "8050"]
