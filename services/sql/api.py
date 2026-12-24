"""SQL service: runs one read-only query."""

import logging
import os
from pathlib import Path
from typing import Annotated

from fastapi import FastAPI, Header

from contracts import TRACE_HEADER
from contracts.sql import RunRequest, RunResponse
from services.sql.warehouse import Warehouse

log = logging.getLogger("uvicorn.error")


def create_app(warehouse: Warehouse) -> FastAPI:
    app = FastAPI(title="SQL service")

    @app.get("/health")
    def health() -> dict:
        return {"status": "ok", "tables": len(warehouse.schema)}

    @app.post("/run")
    def run(
        request: RunRequest, trace_id: Annotated[str, Header(alias=TRACE_HEADER)] = "-"
    ) -> RunResponse:
        response = warehouse.run(request.sql, request.max_rows)
        outcome = response.error.kind if response.error else f"{len(response.rows)} rows"
        log.info("trace=%s run: %s in %s ms", trace_id, outcome, response.elapsed_ms)
        return response

    return app


def app() -> FastAPI:
    return create_app(Warehouse(Path(os.environ.get("WAREHOUSE_PATH", "/data/warehouse.db"))))
