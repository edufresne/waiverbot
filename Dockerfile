FROM python:3.13-slim
COPY --from=ghcr.io/astral-sh/uv:0.5.12 /uv /bin/uv
WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project
COPY src ./src
RUN uv sync --frozen --no-dev \
 && useradd --system app && mkdir /data && chown app /data
USER app
ENV PATH="/app/.venv/bin:$PATH" DB_PATH=/data/waiverbot.db
EXPOSE 8000
CMD ["uvicorn", "waiverbot.main:app", "--host", "0.0.0.0", "--port", "8000"]
