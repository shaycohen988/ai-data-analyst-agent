"""Retrieval service: finds the tables, definitions and stored values a question needs."""

import logging
import os
from pathlib import Path
from typing import Annotated

from fastapi import FastAPI, Header

from contracts import TRACE_HEADER
from contracts.retrieval import SearchRequest, SearchResponse, ValuesRequest, ValuesResponse
from services.retrieval import embed
from services.retrieval.index import Index

log = logging.getLogger("uvicorn.error")
TraceId = Annotated[str, Header(alias=TRACE_HEADER)]


def create_app(index: Index) -> FastAPI:
    app = FastAPI(title="Retrieval service")

    @app.get("/health")
    def health() -> dict:
        return {"status": "ok", "tables": index.table_count}

    @app.post("/search")
    def search(request: SearchRequest, trace_id: TraceId = "-") -> SearchResponse:
        response = index.search(request.query, request.tables, request.definitions)
        log.info("trace=%s search: %s tables", trace_id, len(response.tables))
        return response

    @app.post("/values")
    def values(request: ValuesRequest, trace_id: TraceId = "-") -> ValuesResponse:
        response = index.values(request.text, request.table, request.column, request.limit)
        log.info("trace=%s values: %s matches", trace_id, len(response.matches))
        return response

    return app


def app() -> FastAPI:
    path = Path(os.environ.get("INDEX_PATH", "/data/index.db"))
    return create_app(Index(path, embed.load()))
