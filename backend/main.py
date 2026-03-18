"""
FastAPI Application Entry Point
Serves API + static frontend from a single process.
"""
import logging
from contextlib import asynccontextmanager
from fastapi import FastAPI, Request
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, JSONResponse

from backend.config import FRONTEND_DIR, UPDATED_DIR, APP_SECRET
from backend.db import init_db
from backend.routers import optimizer, aggregator, dashboard

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app):
    logger.info("Initializing database...")
    init_db()
    if APP_SECRET:
        logger.info(f"Access control enabled. Share URL with ?token={APP_SECRET}")
    else:
        logger.info("No APP_SECRET set — app is open (fine for local use)")
    logger.info("Database ready. Server started.")
    yield
    # Cleanup: close Playwright browser if it was started
    try:
        from backend.scrapers.browser import BrowserManager
        await BrowserManager.close()
    except Exception:
        pass


app = FastAPI(title="Job Application Pipeline", version="2.0.0", lifespan=lifespan)


# Optional token-based auth middleware
# Set APP_SECRET in .env to restrict access when deploying publicly
@app.middleware("http")
async def auth_middleware(request: Request, call_next):
    if not APP_SECRET:
        return await call_next(request)

    # Allow health checks and docs without auth
    path = request.url.path
    if path in ("/docs", "/openapi.json", "/redoc"):
        return await call_next(request)

    # Check for token in query param or cookie
    token = request.query_params.get("token", "")
    cookie_token = request.cookies.get("app_token", "")

    if token == APP_SECRET or cookie_token == APP_SECRET:
        response = await call_next(request)
        # Set cookie so the user doesn't need ?token= on every request
        if token == APP_SECRET and not cookie_token:
            response.set_cookie("app_token", APP_SECRET, httponly=True, samesite="lax", max_age=86400 * 30)
        return response

    return JSONResponse(
        status_code=401,
        content={"detail": "Access denied. Add ?token=<secret> to the URL."},
    )


# API routers
app.include_router(optimizer.router, prefix="/api", tags=["optimizer"])
app.include_router(aggregator.router, prefix="/api", tags=["aggregator"])
app.include_router(dashboard.router, prefix="/api", tags=["dashboard"])

# Serve generated resumes
app.mount("/downloads", StaticFiles(directory=str(UPDATED_DIR)), name="downloads")

# Serve frontend
app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")


@app.get("/")
async def index():
    return FileResponse(str(FRONTEND_DIR / "index.html"))


if __name__ == "__main__":
    import uvicorn
    from backend.config import HOST, PORT
    uvicorn.run("backend.main:app", host=HOST, port=PORT, reload=True)
