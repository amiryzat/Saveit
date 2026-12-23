FROM python:3.13-slim AS base
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg && rm -rf /var/lib/apt/lists/* \
 && useradd --system --uid 10001 --home-dir /nonexistent --shell /usr/sbin/nologin app
COPY --from=ghcr.io/astral-sh/uv:0.13 /uv /usr/local/bin/uv
ENV UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never PYTHONUNBUFFERED=1 PATH=/srv/.venv/bin:$PATH
WORKDIR /srv
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev
COPY saveit saveit
COPY web web
COPY maint maint

# `docker build --target test .` runs the suite with the exact ffmpeg and packages that ship.
FROM base AS test
RUN uv sync --locked
COPY tests tests
COPY .github .github
RUN chown -R app /srv && setpriv --reuid=app --regid=app --clear-groups env HOME=/tmp python -m pytest -q -n 4 -p no:cacheprovider

FROM base AS app
ENV HOST=0.0.0.0 PORT=8080 DATA_DIR=/data HOME=/tmp
EXPOSE 8080
# Root only long enough to hand the mounted volume to the unprivileged user.
CMD ["sh", "-c", "mkdir -p /data && chown -R app:app /data && exec setpriv --reuid=app --regid=app --clear-groups --no-new-privs python -m saveit"]
