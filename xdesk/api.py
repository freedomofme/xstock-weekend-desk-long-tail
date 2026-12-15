"""HTTP API and static web app. Run: uvicorn xdesk.api:app --port 8787"""
from __future__ import annotations

import hashlib
import logging
import re

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import actions, service, snapshot
from .config import ROOT, SETTINGS
from .http import UpstreamError

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
app = FastAPI(title="xStock Weekend Desk")


@app.middleware("http")
async def revalidate_static(request, call_next):
    """Browsers must revalidate the page and its assets, so an update is never hidden by a stale cache."""
    response = await call_next(request)
    if request.url.path == "/" or request.url.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-cache"
    return response
WEB = ROOT / "web"
BASE58 = re.compile(r"^[1-9A-HJ-NP-Za-km-z]{32,44}$")


def _guard(fn, *args):
    try:
        return JSONResponse(service.json_safe(fn(*args)))
    except KeyError as exc:
        raise HTTPException(404, f"unknown asset {exc}") from exc
    except UpstreamError as exc:
        raise HTTPException(503, f"upstream data unavailable: {exc}") from exc


@app.get("/api/health")
def health():
    return {"ok": True, "coingecko_plan": SETTINGS.cg_plan, "has_key": bool(SETTINGS.cg_api_key)}


@app.get("/api/overview")
def overview():
    return _guard(snapshot.with_fallback, "overview", service.overview)


@app.get("/api/asset/{asset_id}")
def asset(asset_id: str):
    if not re.fullmatch(r"[a-z0-9-]{2,80}", asset_id):
        raise HTTPException(400, "bad asset id")
    return _guard(snapshot.with_fallback, f"asset_{asset_id}", lambda: service.asset_view(asset_id))


@app.get("/api/wallet/{owner}")
def wallet(owner: str):
    if not BASE58.match(owner):
        raise HTTPException(400, "not a Solana address")
    return _guard(service.wallet_view, owner)


# ---------------------------------------------------------------- Solana Actions (Blinks)

def _base_url(request: Request) -> str:
    proto = request.headers.get("x-forwarded-proto", request.url.scheme)
    host = request.headers.get("x-forwarded-host", request.headers.get("host", request.url.netloc))
    return f"{proto}://{host}"


def _action_response(payload: dict, status: int = 200) -> JSONResponse:
    return JSONResponse(service.json_safe(payload), status_code=status, headers=actions.ACTION_HEADERS)


@app.get("/actions.json")
def actions_manifest():
    return _action_response(actions.actions_json())


@app.options("/api/actions/check/{symbol}")
@app.options("/actions.json")
def actions_preflight(symbol: str = ""):
    return Response(status_code=204, headers=actions.ACTION_HEADERS)


@app.get("/api/actions/check/{symbol}")
def action_card(symbol: str, request: Request):
    if not re.fullmatch(r"[A-Za-z0-9.]{2,16}", symbol):
        return _action_response({"message": "bad symbol"}, 400)
    try:
        return _action_response(actions.card(symbol, _base_url(request)))
    except actions.ActionError as exc:
        return _action_response({"message": str(exc)}, 400)
    except UpstreamError:
        return _action_response({"message": "market data is temporarily unavailable"}, 503)


@app.post("/api/actions/check/{symbol}")
async def action_tx(symbol: str, request: Request, pct: int = 25):
    try:
        body = await request.json()
    except ValueError:
        body = {}
    account = str(body.get("account", ""))
    if not BASE58.match(account) or not re.fullmatch(r"[A-Za-z0-9.]{2,16}", symbol):
        return _action_response({"message": "a valid Solana account is required"}, 400)
    try:
        return _action_response(actions.build_sell(symbol, account, pct))
    except actions.ActionError as exc:
        return _action_response({"message": str(exc)}, 400)
    except UpstreamError:
        return _action_response({"message": "could not reach Jupiter or Solana; try again"}, 503)


app.mount("/static", StaticFiles(directory=WEB), name="static")


@app.get("/")
def index():
    # Stamp asset URLs with a content hash so a new deploy is never masked by a cached file.
    digest = hashlib.sha1(b"".join((WEB / f).read_bytes() for f in ("app.js", "style.css"))).hexdigest()[:10]
    html = (WEB / "index.html").read_text().replace("{{v}}", digest)
    return HTMLResponse(html, headers={"Cache-Control": "no-cache"})
