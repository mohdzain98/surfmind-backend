# Copyright (c) 2025 Mohd Zain. SurfMind Backend.
# Licensed under the PolyForm Noncommercial License 1.0.0 (see LICENSE).
# Commercial use requires a separate license: https://surfmind.docschat.in/contact

"""Saved links routes: add, list, remove.

Every endpoint is POST with the browser id in the body — GET requests from an
MV3 service worker don't reliably carry an `Origin` header, which breaks
nginx's allowlist. Errors carry an object `detail` with a `code` the client
switches on. Logs hold counts only, never a URL, title, or query.
"""

from typing import Any, Dict

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from src.db.session import get_db
from src.models.core import SavedAddRequest, SavedListRequest, SavedRemoveRequest
from src.services.saved_service.saved import (
    InvalidSavedUrl,
    SavedLimitReached,
    add_saved_item,
    count_saved_items,
    get_tier,
    list_saved_items,
    remove_saved_item,
    serialize,
)
from src.services.sync_service.sync import resolve_sync_account_id
from src.utility.logger import AppLogger
from src.utility.settings import settings

logger = AppLogger.get_logger(__name__)

router = APIRouter(prefix="/v1/saved", tags=["Saved"])


@router.post("/add", response_model=Dict[str, Any])
async def add_route(payload: SavedAddRequest, db: AsyncSession = Depends(get_db)):
    """Save a link. Idempotent per normalized URL; 409 `limit_reached` at the cap."""
    user_id = await resolve_sync_account_id(browser_uuid=payload.browser_uuid, db=db)
    tier = await get_tier(user_id, db)
    try:
        item, count, limit, already_saved = await add_saved_item(
            user_id=user_id,
            tier=tier,
            url=payload.url,
            title=payload.title,
            source_type=payload.source_type,
            saved_from_query=payload.saved_from_query,
            snippet=payload.snippet,
            db=db,
        )
    except InvalidSavedUrl as exc:
        raise HTTPException(422, detail={"code": "invalid_url"}) from exc
    except SavedLimitReached as exc:
        logger.info("saved add blocked at cap: account=%s limit=%d", user_id, exc.limit)
        raise HTTPException(
            409,
            detail={
                "code": "limit_reached",
                "resource": exc.resource,
                "limit": exc.limit,
                "count": exc.count,
            },
        ) from exc
    logger.info(
        "saved add: account=%s count=%d limit=%d already_saved=%s",
        user_id,
        count,
        limit,
        already_saved,
    )
    return {
        "item": serialize(item),
        "count": count,
        "limit": limit,
        "already_saved": already_saved,
    }


@router.post("/list", response_model=Dict[str, Any])
async def list_route(payload: SavedListRequest, db: AsyncSession = Depends(get_db)):
    """All of the account's saved links, newest first, with count and limit."""
    user_id = await resolve_sync_account_id(browser_uuid=payload.browser_uuid, db=db)
    tier = await get_tier(user_id, db)
    items = await list_saved_items(user_id, db)
    return {
        "items": [serialize(item) for item in items],
        "count": len(items),
        "limit": settings.saved_links_limit(tier),
    }


@router.post("/remove", response_model=Dict[str, Any])
async def remove_route(payload: SavedRemoveRequest, db: AsyncSession = Depends(get_db)):
    """Remove by `id` or `url`; removing something already gone still succeeds."""
    user_id = await resolve_sync_account_id(browser_uuid=payload.browser_uuid, db=db)
    tier = await get_tier(user_id, db)
    removed = await remove_saved_item(user_id, payload.id, payload.url, db)
    count = await count_saved_items(user_id, db)
    logger.info("saved remove: account=%s count=%d removed=%s", user_id, count, removed)
    return {
        "removed": removed,
        "count": count,
        "limit": settings.saved_links_limit(tier),
    }
