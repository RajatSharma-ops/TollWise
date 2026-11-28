from contextlib import asynccontextmanager
from datetime import datetime, timezone
import logging
import os
import time
import uuid

from dotenv import load_dotenv

# Automatically load environment variables from .env file
load_dotenv(override=True)

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware

from src.annual_pass.controller import get_annual_pass_controller
from src.annual_pass.router import router as annual_pass_router
from src.routes.router import router as routes_router

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s"
)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """
    Loads the persisted local NHAI eligible toll-plaza JSON dataset into memory once at startup.
    Never performs network calls or launches a browser.
    """
    controller = get_annual_pass_controller()
    controller.load_dataset()
    yield


app = FastAPI(
    title="TollWise API",
    description="FastAPI service for calculating route tolls and NHAI Annual Pass savings.",
    version="1.0.0",
    lifespan=lifespan,
)


@app.middleware("http")
async def request_correlation_and_timing_middleware(request: Request, call_next):
    """
    Assigns a correlation ID, records request start timestamp and processing duration,
    logs structured request/error metadata (never request bodies or credentials),
    and returns X-Correlation-ID in the response header.
    """
    correlation_id = request.headers.get("X-Correlation-ID") or str(uuid.uuid4())
    start_ts = datetime.now(timezone.utc).isoformat()
    start_perf = time.perf_counter()

    try:
        response = await call_next(request)
    except Exception as exc:
        duration_ms = (time.perf_counter() - start_perf) * 1000.0
        logger.error(
            "Request failed: correlation_id=%s start=%s method=%s path=%s duration_ms=%.2f error=%s",
            correlation_id,
            start_ts,
            request.method,
            request.url.path,
            duration_ms,
            exc,
        )
        raise

    duration_ms = (time.perf_counter() - start_perf) * 1000.0
    response.headers["X-Correlation-ID"] = correlation_id
    logger.info(
        "Request completed: correlation_id=%s start=%s method=%s path=%s status=%d duration_ms=%.2f",
        correlation_id,
        start_ts,
        request.method,
        request.url.path,
        response.status_code,
        duration_ms,
    )
    return response


# CORS middleware configuration
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Include routers
app.include_router(routes_router)
app.include_router(annual_pass_router)


@app.get("/", tags=["Health"])
def health_check():
    return {
        "status": "healthy",
        "service": "TollWise API",
        "version": "1.0.0"
    }


if __name__ == "__main__":
    import uvicorn

    host = os.getenv("HOST", "127.0.0.1")
    port = int(os.getenv("PORT", 8000))
    uvicorn.run("main:app", host=host, port=port, reload=True)
