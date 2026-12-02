# Copyright (c) 2025 Mohd Zain. SurfMind Backend.
# Licensed under the PolyForm Noncommercial License 1.0.0 (see LICENSE).
# Commercial use requires a separate license: https://surfmind.docschat.in/contact

"""
This module defines the primary application controller for the FastAPI backend.
"""

import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text

from src.controller.admin_controller import router as admin_router
from src.controller.core_controller import redis_client
from src.controller.core_controller import router as core_router
from src.controller.saved_controller import router as saved_router
from src.controller.sync_controller import router as sync_router
from src.db.session import async_session_factory
from src.utility.db_log_handler import start_listener, stop_listener
from src.utility.logger import AppLogger
from src.utility.settings import APP_VERSION, DATA_SCHEMA_VERSION, settings

AppLogger.init(
    level=logging.DEBUG if settings.debug else logging.INFO,
    log_to_file=True,
)

logger = AppLogger.get_logger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Log Postgres/Redis reachability at startup instead of staying silent.

    Both clients connect lazily otherwise — the app would start and
    `/health` would report "ok" even with either fully unreachable, and
    the first sign of trouble would be a failed request. Doesn't block
    startup on a failed check: a dependency coming up slightly after the
    app shouldn't turn into a systemd restart loop.
    """
    try:
        async with async_session_factory() as db:
            await db.execute(text("SELECT 1"))
        logger.info("Postgres connected")
    except Exception as exc:
        logger.error(f"Postgres connection failed at startup: {exc}")

    try:
        await asyncio.to_thread(redis_client.ping)
        logger.info("Redis connected")
    except Exception as exc:
        logger.error(f"Redis connection failed at startup: {exc}")

    start_listener()
    yield
    stop_listener()


app = FastAPI(lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(core_router)
app.include_router(sync_router)
app.include_router(saved_router)
app.include_router(admin_router)


@app.get("/", tags=["Health"])
def root_health_check():
    """Simple root health endpoint confirming setup."""
    return {"status": "ok", "message": "Setup Successfull"}


@app.get("/health", tags=["Health"])
def health_check():
    """Secondary health endpoint to monitor FastAPI server state.

    `version` is this backend's own release version (`pyproject.toml`) —
    useful for confirming what's actually live on staging/prod at a
    glance. `dataSchemaVersion` is a separate, narrower signal: it lets a
    client detect a backend storage/ingestion change that could strand its
    already-"synced" local data (see `DATA_SCHEMA_VERSION`'s docstring) —
    compare against the last version it synced against and force a resync
    on mismatch. Don't conflate the two.
    """
    return {
        "status": "ok",
        "message": "Surfmind backend server running!",
        "version": APP_VERSION,
        "dataSchemaVersion": DATA_SCHEMA_VERSION,
    }
