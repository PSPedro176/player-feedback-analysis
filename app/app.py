"""Player Feedback Analysis — FastAPI entry point.

The backend serves the API (/api/*) and the built React frontend (frontend/dist).
"""
import os

from fastapi import FastAPI
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from server.routes.api import router as api_router

app = FastAPI(title="Player Feedback Analysis")

app.include_router(api_router, prefix="/api")


@app.on_event("startup")
def _startup():
    """Ensures the registration table exists in Lakebase (idempotent); does not bring the app down if it fails."""
    try:
        from server import lakebase
        lakebase.ensure_games_table()
    except Exception as e:  # noqa: BLE001
        print(f"[startup] ensure_games_table failed (continuing anyway): {e}")


@app.get("/api/health")
def health():
    return {"status": "ok"}


# --- Serve the built React frontend ---
FRONTEND_DIST = os.path.join(os.path.dirname(__file__), "frontend", "dist")

if os.path.isdir(FRONTEND_DIST):
    app.mount(
        "/assets",
        StaticFiles(directory=os.path.join(FRONTEND_DIST, "assets")),
        name="assets",
    )

    @app.get("/{full_path:path}")
    def serve_spa(full_path: str):
        if full_path.startswith("api/"):
            return JSONResponse({"detail": "Not found"}, status_code=404)
        candidate = os.path.join(FRONTEND_DIST, full_path)
        if full_path and os.path.isfile(candidate):
            return FileResponse(candidate)
        return FileResponse(os.path.join(FRONTEND_DIST, "index.html"))
