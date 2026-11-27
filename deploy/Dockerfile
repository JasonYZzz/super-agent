FROM ghcr.io/astral-sh/uv:0.12.5 AS uv
FROM python:3.11-slim
COPY --from=uv /uv /usr/local/bin/uv
WORKDIR /app
ENV UV_LINK_MODE=copy PYTHONUNBUFFERED=1 PATH=/app/.venv/bin:$PATH HARNESS_DATA_DIR=/var/lib/harness
COPY pyproject.toml uv.lock ./
COPY src ./src
RUN uv sync --frozen --no-dev --extra k8s --no-editable && \
    useradd --system --uid 10001 --create-home harness && \
    install -d -m 0700 -o harness /var/lib/harness
USER harness
EXPOSE 8000
CMD ["uvicorn","super_agent.app:build_app","--factory","--host","0.0.0.0","--port","8000","--no-proxy-headers","--no-access-log"]
