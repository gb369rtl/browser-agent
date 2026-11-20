"""The contact-sheet viewer: runs, their steps and screenshots, and the checker's verdict."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles

from .store import Store

WEB = Path(__file__).with_name("web")


def app(db: str | Path, shots: str | Path) -> FastAPI:
    store = Store(db)
    shots = Path(shots).resolve()
    api = FastAPI(title="browser-agent")
    api.mount("/static", StaticFiles(directory=WEB), name="static")

    @api.get("/", response_class=HTMLResponse)
    def index() -> str:
        return (WEB / "sheet.html").read_text(encoding="utf-8")

    @api.get("/api/runs")
    def runs() -> list[dict[str, Any]]:
        return store.runs()

    @api.get("/api/runs/{run_id}")
    def run(run_id: str) -> dict[str, Any]:
        try:
            return store.run(run_id)
        except KeyError:
            raise HTTPException(404, "no such run") from None

    @api.get("/shots/{path:path}")
    def shot(path: str) -> FileResponse:
        target = (shots / path).resolve()
        if shots not in target.parents or target.suffix != ".png" or not target.exists():
            raise HTTPException(404, "no such screenshot")
        return FileResponse(target, media_type="image/png")

    return api
