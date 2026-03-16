from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import BackgroundTasks, Depends, FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import SessionLocal, get_session, init_db
from app.services.ingest import (
    get_latest_run,
    latest_rankings_payload,
    latest_venue_prices_payload,
    latest_run_payload,
    mark_stale_runs_failed,
    run_refresh_job,
)


BASE_DIR = Path(__file__).resolve().parent
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    startup_session = SessionLocal()
    try:
        mark_stale_runs_failed(startup_session)
    finally:
        startup_session.close()
    yield


app = FastAPI(title="Wetherspoons Pint Rankings", lifespan=lifespan)


@app.get("/", response_class=HTMLResponse)
def index(request: Request, session: Session = Depends(get_session)) -> HTMLResponse:
    latest_run = get_latest_run(session)
    payload = latest_rankings_payload(session)
    return templates.TemplateResponse(
        request=request,
        name="index.html",
        context={
            "request": request,
            "rankings": payload["rankings"],
            "latest_run": latest_run,
            "latest_payload": payload,
            "settings": get_settings(),
        },
    )


@app.get("/map", response_class=HTMLResponse)
def map_view(request: Request, session: Session = Depends(get_session)) -> HTMLResponse:
    latest_run = get_latest_run(session)
    payload = latest_rankings_payload(session)
    map_points = [
        ranking
        for ranking in payload["rankings"]
        if ranking["latitude"] is not None and ranking["longitude"] is not None
    ]
    return templates.TemplateResponse(
        request=request,
        name="map.html",
        context={
            "request": request,
            "latest_run": latest_run,
            "latest_payload": payload,
            "map_points": map_points,
            "settings": get_settings(),
        },
    )


@app.get("/venues/{venue_ref}", response_class=HTMLResponse)
def venue_detail(
    venue_ref: int,
    request: Request,
    session: Session = Depends(get_session),
) -> HTMLResponse:
    payload = latest_venue_prices_payload(session, venue_ref)
    if payload is None:
        raise HTTPException(status_code=404, detail="Venue pricing not found")
    return templates.TemplateResponse(
        request=request,
        name="venue.html",
        context={
            "request": request,
            "venue_payload": payload,
            "settings": get_settings(),
        },
    )


@app.post("/refresh")
def refresh(
    background_tasks: BackgroundTasks,
    session: Session = Depends(get_session),
    confirm: str = Form("1"),
) -> RedirectResponse:
    if not confirm:
        return RedirectResponse(url="/", status_code=303)
    if latest_run := get_latest_run(session):
        if latest_run.status == "running":
            return RedirectResponse(url="/", status_code=303)
    background_tasks.add_task(run_refresh_job)
    return RedirectResponse(url="/", status_code=303)


@app.get("/api/rankings", response_class=JSONResponse)
def api_rankings(session: Session = Depends(get_session)) -> JSONResponse:
    return JSONResponse(latest_rankings_payload(session))


@app.get("/api/status", response_class=JSONResponse)
def api_status(session: Session = Depends(get_session)) -> JSONResponse:
    return JSONResponse(latest_run_payload(session))


@app.get("/api/runs/latest", response_class=JSONResponse)
def api_latest_run(session: Session = Depends(get_session)) -> JSONResponse:
    return JSONResponse(latest_run_payload(session))


@app.get("/api/venues/{venue_ref}", response_class=JSONResponse)
def api_venue_prices(venue_ref: int, session: Session = Depends(get_session)) -> JSONResponse:
    payload = latest_venue_prices_payload(session, venue_ref)
    if payload is None:
        raise HTTPException(status_code=404, detail="Venue pricing not found")
    return JSONResponse(payload)
