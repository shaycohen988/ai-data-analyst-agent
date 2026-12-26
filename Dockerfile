# One image per service, holding only the code and the packages of that service.
FROM ghcr.io/astral-sh/uv:0.11.26 AS uv

FROM debian:trixie-slim AS base
COPY --from=uv /uv /usr/local/bin/uv
# uv installs the same Python, with the same SQLite, that the tests and the evaluation use.
ENV UV_PYTHON_INSTALL_DIR=/opt/python UV_LINK_MODE=copy UV_COMPILE_BYTECODE=1 \
    PATH=/app/.venv/bin:$PATH PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
RUN useradd --uid 10001 app && mkdir -p /app /warehouse /index /traces \
    && chown app /warehouse /index /traces
WORKDIR /app
COPY .python-version pyproject.toml uv.lock ./
RUN uv python install

FROM base AS service
ARG SERVICE
ENV SERVICE=$SERVICE
RUN uv sync --frozen --no-default-groups --group $SERVICE
COPY contracts contracts
COPY services/__init__.py services/
COPY services/$SERVICE services/$SERVICE
USER app
CMD ["sh", "-c", "exec uvicorn --factory services.$SERVICE.api:app --host 0.0.0.0 --port 8000"]

FROM base AS embedding
RUN apt-get update && apt-get install --yes --no-install-recommends ca-certificates
ENV SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt
COPY services/retrieval/model_files.py ./
RUN uv run --no-project python model_files.py /models

FROM service AS retrieval
COPY --from=embedding /models /models
ENV EMBEDDING_PATH=/models

FROM base AS jobs
RUN uv sync --frozen --no-default-groups --group jobs
COPY jobs jobs
COPY sample sample
COPY services/__init__.py services/
COPY services/retrieval/__init__.py services/retrieval/build.py services/retrieval/embed.py \
    services/retrieval/model_files.py services/retrieval/text.py services/retrieval/
COPY --from=embedding /models /models
ENV EMBEDDING_PATH=/models
USER app

FROM base AS fake-model
RUN uv sync --frozen --no-default-groups --group sql
COPY tests/fake_model tests/fake_model
USER app
CMD ["uvicorn", "--factory", "tests.fake_model.server:demo", "--host", "0.0.0.0", "--port", "8000"]
