# Copyright (c) 2025 Mohd Zain. SurfMind Backend.
# Licensed under the PolyForm Noncommercial License 1.0.0 (see LICENSE).
# Commercial use requires a separate license: https://surfmind.docschat.in/contact

"""Persists and reads snapshots of completed searches ("recent searches").

`persist_search` runs as a fire-and-forget background task after a
`/search` or `/search-stream` response has already gone out, so it opens
its own `AsyncSession` rather than reusing the request-scoped one, which
may already be torn down by the time the background task runs.
"""

from typing import Any, Dict, List, Optional

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.db.models import SearchHistory
from src.db.session import async_session_factory
from src.services.saved_service.saved import SavedLimitReached, lock_account
from src.utility.logger import AppLogger
from src.utility.settings import settings

logger = AppLogger.get_logger(__name__)


async def persist_search(
    user_id: str,
    query: str,
    flag: str,
    answer: Optional[str],
    sources: List[dict],
    duration_ms: Optional[int] = None,
    mode: str = "standard",
    fast_strictness: Optional[str] = None,
) -> None:
    """Store a completed search and trim to the configured retention cap.

    `answer` is `None` for a fast search — there's no LLM-written text, only
    `sources` (the ranked result list). Swallows and logs any failure —
    recent-searches storage is a nice-to-have, never worth failing or
    retrying a search over.
    """
    try:
        async with async_session_factory() as db:
            db.add(
                SearchHistory(
                    user_id=int(user_id),
                    query=query,
                    flag=flag,
                    answer=answer,
                    sources=sources,
                    duration_ms=duration_ms,
                    mode=mode,
                    fast_strictness=fast_strictness,
                )
            )
            await db.flush()
            await _trim_to_cap(user_id=int(user_id), db=db)
            await db.commit()
    except Exception as exc:
        logger.warning("Failed to persist search history: %s", exc)


async def _trim_to_cap(user_id: int, db: AsyncSession) -> None:
    """Evict this user's oldest-by-`created_at` unpinned rows beyond the cap.

    Pinned rows are neither counted toward the cap nor evicted — they have
    their own cap (`saved.pinned_searches`).
    """
    cap = settings.search_history_retention_cap
    overflow = (
        select(SearchHistory.id)
        .where(SearchHistory.user_id == user_id, SearchHistory.pinned.is_(False))
        .order_by(SearchHistory.created_at.desc())
        .offset(cap)
    )
    evict_ids = [row[0] for row in (await db.execute(overflow))]
    if evict_ids:
        await db.execute(delete(SearchHistory).where(SearchHistory.id.in_(evict_ids)))


def _serialize(row: SearchHistory) -> Dict[str, Any]:
    """The API shape of one stored search."""
    return {
        "id": row.id,
        "query": row.query,
        "flag": row.flag,
        "answer": row.answer,
        "sources": row.sources,
        "mode": row.mode,
        "fast_strictness": row.fast_strictness,
        "pinned": row.pinned,
        "created_at": row.created_at.isoformat(),
    }


async def get_recent_searches(
    user_id: str, limit: int, db: AsyncSession
) -> List[Dict[str, Any]]:
    """Return every pinned search (most recently pinned first), then the
    newest `limit` unpinned ones.

    Pinned rows are returned in full regardless of age or `limit` — an old
    pinned search must not drop out of the list just because newer searches
    pushed it past `limit`. Each row carries `pinned` so the client can group.
    """
    pinned = await db.execute(
        select(SearchHistory)
        .where(SearchHistory.user_id == int(user_id), SearchHistory.pinned.is_(True))
        .order_by(SearchHistory.pinned_at.desc(), SearchHistory.id.desc())
    )
    recent = await db.execute(
        select(SearchHistory)
        .where(SearchHistory.user_id == int(user_id), SearchHistory.pinned.is_(False))
        .order_by(SearchHistory.created_at.desc())
        .limit(limit)
    )
    return [_serialize(row) for row in (*pinned.scalars(), *recent.scalars())]


class SearchNotFound(Exception):
    """No stored search with this id on this account."""


async def set_pinned(
    user_id: int, search_id: int, pinned: bool, tier: str, db: AsyncSession
) -> Dict[str, Any]:
    """Pin or unpin one stored search; returns `{pinned, pinned_count,
    pinned_limit, evicted}`.

    Pinning serializes on the account row lock (same as saved links) so the
    cap holds under concurrent pins; raises `SavedLimitReached` at the cap.
    Already-pinned stays pinned without counting twice. Unpinning returns
    the row to the normal recents, so the retention cap is re-applied and
    `evicted` says whether it was old enough to fall off immediately.
    """
    limit = settings.pinned_searches_limit(tier)
    await lock_account(user_id, db)
    row = (
        await db.execute(
            select(SearchHistory).where(
                SearchHistory.id == search_id, SearchHistory.user_id == user_id
            )
        )
    ).scalar_one_or_none()
    if row is None:
        await db.rollback()
        raise SearchNotFound()

    count = (
        await db.execute(
            select(func.count())
            .select_from(SearchHistory)
            .where(SearchHistory.user_id == user_id, SearchHistory.pinned.is_(True))
        )
    ).scalar_one()

    evicted = False
    if pinned and not row.pinned:
        if count >= limit:
            await db.rollback()
            raise SavedLimitReached("pinned_searches", limit, count)
        row.pinned = True
        row.pinned_at = func.now()
        count += 1
    elif not pinned and row.pinned:
        row.pinned = False
        row.pinned_at = None
        count -= 1
        await db.flush()
        await _trim_to_cap(user_id, db)
        evicted = (
            await db.execute(
                select(SearchHistory.id).where(SearchHistory.id == search_id)
            )
        ).scalar_one_or_none() is None
    await db.commit()
    return {
        "pinned": pinned and not evicted,
        "pinned_count": count,
        "pinned_limit": limit,
        "evicted": evicted,
    }


async def clear_recent_searches(
    user_id: int, keep_pinned: bool, db: AsyncSession
) -> int:
    """Delete this account's Recent Searches, optionally keeping pinned ones.

    Returns how many rows were removed. Separate from `clear_all_data`,
    which wipes everything (pinned included) along with pages.
    """
    stmt = delete(SearchHistory).where(SearchHistory.user_id == user_id)
    if keep_pinned:
        stmt = stmt.where(SearchHistory.pinned.is_(False))
    result = await db.execute(stmt)
    await db.commit()
    return result.rowcount
