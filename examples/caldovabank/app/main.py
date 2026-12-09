import os
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, ConfigDict

from app.auth import mutation_operator, operator
from app.environment import current
from app.protocol import DEMO_WARNING, HA_ENABLED, TERMINAL, cancel, reconcile, start, validate_pair
from app.store import Busy, Store

app = FastAPI(title="Caldova Bank • Transaction Processing", docs_url=None, redoc_url=None, openapi_url=None)
ROOT = Path(__file__).resolve().parent
app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")
templates = Jinja2Templates(directory=ROOT / "templates")


@app.middleware("http")
async def response_headers(request, call_next):
    try:
        operator(request)
    except HTTPException as exc:
        from fastapi.responses import JSONResponse
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "same-origin"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; script-src 'self'; style-src 'self'; "
        "frame-ancestors 'none'; form-action 'self'; base-uri 'none'"
    )
    return response


def store():
    return Store()


class RunConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    clients: int = 64
    threads: int = 64
    warmup: int = 30
    duration: int = 300


class Maintenance(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    operation: str
    rows: int = 10_000_000
    confirmation: str


@app.exception_handler(Busy)
async def busy_handler(request, exc):
    from fastapi.responses import JSONResponse
    return JSONResponse(status_code=409, content={"detail": str(exc)})


@app.exception_handler(ValueError)
async def validation_handler(request, exc):
    from fastapi.responses import JSONResponse
    return JSONResponse(status_code=409, content={"detail": str(exc)})


@app.get("/healthz")
def health():
    return {"status": "ok", "configured": bool(os.getenv("BLOB_URL"))}


@app.get("/", response_class=HTMLResponse)
def index():
    return RedirectResponse("/dashboard", status_code=303)


@app.get("/dashboard", response_class=HTMLResponse)
def dashboard(request: Request, oid=Depends(operator)):
    return templates.TemplateResponse(request=request, name="index.html", context={
        "demo_warning": DEMO_WARNING,
        "access_label": {
            "entra": "ENTRA-PROTECTED DEMO", "public-demo": "PUBLIC DEMO",
            "ip-restricted": "IP-RESTRICTED DEMO",
        }[os.environ["APP_ACCESS_MODE"]],
        "scale": f"{current().scale:,}",
        "max_clients": 64 if current().resource_group == "caldovabank-krc-orcas-pl-rg" else 128,
        "topology_label": "Multi-zone compute HA on both targets." if HA_ENABLED
        else "No standby. Video versions and HA topology differ.",
    })


@app.get("/api/status")
def status(oid=Depends(operator), db=Depends(store)):
    try:
        result = reconcile(db)
    except Busy:
        from app.protocol import snapshot
        result = snapshot(db, db.read("active.json", {}))
    result["health"] = {t: db.read(f"health/{t}.json", {}) for t in ("selfhost", "horizon")}
    errors = validate_pair(result["health"])
    result["preflight"] = {"ready": not errors, "errors": errors}
    result["maintenance"] = db.read("maintenance.json", {})
    result["bootstrap"] = {
        t: db.read(f"bootstrap/{t}.json", {})
        for t in ("database", "selfhost", "horizon")
    }
    return result


@app.get("/api/events")
async def events(request: Request, oid=Depends(operator), db=Depends(store)):
    import asyncio
    import json
    async def stream():
        for _ in range(900):
            if await request.is_disconnected():
                break
            current = await asyncio.to_thread(status, oid, db)
            yield "data: " + json.dumps(current, allow_nan=False) + "\n\n"
            await asyncio.sleep(2)
    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"X-Accel-Buffering": "no"})


@app.post("/api/runs", status_code=202)
def run(config: RunConfig, oid=Depends(mutation_operator), db=Depends(store)):
    # Same control lease as maintenance to prevent reset/seed/start races.
    with db.locked("maintenance.json"):
        pending = db.read("maintenance.json", {})
        if pending and not pending.get("done"):
            raise Busy("Maintenance in progress")
        return start(db, config.model_dump(), oid)


@app.post("/api/runs/{run_id}/cancel")
def stop(run_id: str, oid=Depends(mutation_operator), db=Depends(store)):
    return cancel(db, run_id, oid)


@app.post("/api/maintenance", status_code=202)
def maintenance(config: Maintenance, oid=Depends(mutation_operator), db=Depends(store)):
    import time
    import uuid
    if config.operation not in ("bootstrap", "seed", "reset", "reinitialize"):
        raise ValueError("Unknown maintenance operation")
    from app.environment import current
    if config.confirmation != f"{current().resource_group}/caldova_bank":
        raise ValueError("Exact scoped confirmation required")
    if not 100000 <= config.rows <= 2_147_400_000 or config.rows % 100000:
        raise ValueError("rows must be a multiple of 100000 in 100000..2147400000")
    with db.locked("maintenance.json") as lock:
        with db.locked("active.json"):
            active = db.read("active.json", {})
            if active and active.get("phase") not in TERMINAL:
                raise Busy("Cannot maintain an active run")
            old = db.read("maintenance.json", {})
            if old and not old.get("done"):
                raise Busy("Maintenance already pending; inspect durable worker results")
            command = {
                **config.model_dump(), "id": str(uuid.uuid4()), "operator": oid,
                "created_at": time.time(), "done": False,
            }
            lock.write(db, "maintenance.json", command)
    return command


@app.get("/api/runs/{run_id}")
def historical(run_id: str, oid=Depends(operator), db=Depends(store)):
    import uuid
    from app.protocol import snapshot
    try:
        uuid.UUID(run_id)
    except ValueError as exc:
        raise HTTPException(400, "Invalid run ID") from exc
    # Advance shared state even when a CLI polls only a historical endpoint.
    try:
        reconcile(db)
    except Busy:
        pass
    manifest = db.read(f"runs/{run_id}/manifest.json")
    if manifest is None:
        raise HTTPException(404, "Run not found")
    return snapshot(db, manifest)
