# Copyright (c) 2025 Mohd Zain. SurfMind Backend.
# Licensed under the PolyForm Noncommercial License 1.0.0 (see LICENSE).
# Commercial use requires a separate license: https://surfmind.docschat.in/contact

"""Saved links: add, list, remove, scoped to a sync account.

Every function takes the resolved `sync_account_id` (as `user_id`, matching
the column name). Adds serialize per account on a row lock so the cap holds
even when two linked browsers save at the same moment.
"""

from typing import Optional

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.db.models import SavedItem, SyncAccount
from src.utility.settings import settings
from src.utility.url import domain_of, normalize_url

_SOURCE_TYPES = {"history", "bookmark"}
_MAX_TITLE = 512
_MAX_SNIPPET = 1000
_MAX_QUERY = 512


class InvalidSavedUrl(ValueError):
    """The URL is empty, too long, or not a usable http/https link."""


class SavedLimitReached(Exception):
    """Adding would exceed the account's cap for `resource`."""

    def __init__(self, resource: str, limit: int, count: int):
        super().__init__(f"{resource} limit reached ({count}/{limit})")
        self.resource = resource
        self.limit = limit
        self.count = count


async def get_tier(user_id: int, db: AsyncSession) -> str:
    """The account's tier, defaulting to "free" for a missing row."""
    result = await db.execute(select(SyncAccount.tier).where(SyncAccount.id == user_id))
    return result.scalar_one_or_none() or "free"


async def lock_account(user_id: int, db: AsyncSession) -> None:
    """Row-lock the account until the transaction ends.

    Counting then inserting is not safe on its own: under Postgres's default
    isolation two concurrent transactions both see 19 of 20 and both insert.
    Holding this lock makes the count-then-insert atomic per account.
    """
    await db.execute(
        select(SyncAccount.id).where(SyncAccount.id == user_id).with_for_update()
    )


async def count_saved_items(user_id: int, db: AsyncSession) -> int:
    """How many links this account has saved."""
    result = await db.execute(
        select(func.count()).select_from(SavedItem).where(SavedItem.user_id == user_id)
    )
    return result.scalar_one()


def serialize(item: SavedItem) -> dict:
    """The API shape of one saved link."""
    return {
        "id": item.id,
        "url": item.url,
        "title": item.title,
        "domain": item.domain,
        "source_type": item.source_type,
        "saved_from_query": item.saved_from_query,
        "snippet": item.snippet,
        "created_at": item.created_at.isoformat() if item.created_at else None,
    }


def _clip(value: Optional[str], limit: int) -> Optional[str]:
    """Trim whitespace and cap length; `None` stays `None`."""
    if value is None:
        return None
    return value.strip()[:limit]


async def add_saved_item(
    user_id: int,
    tier: str,
    url: str,
    title: Optional[str],
    source_type: Optional[str],
    saved_from_query: Optional[str],
    snippet: Optional[str],
    db: AsyncSession,
) -> tuple[SavedItem, int, int, bool]:
    """Save a link, returning `(item, count, limit, already_saved)`.

    Idempotent: a URL whose normalized form is already saved returns the
    existing row untouched. Raises `InvalidSavedUrl` for an unusable URL and
    `SavedLimitReached` at the cap. `domain` is derived here, not trusted
    from the client; an unrecognized `source_type` becomes "unknown".
    """
    try:
        normalized = normalize_url(url)
    except ValueError as exc:
        raise InvalidSavedUrl(str(exc)) from exc
    limit = settings.saved_links_limit(tier)

    await lock_account(user_id, db)
    existing = await db.execute(
        select(SavedItem).where(
            SavedItem.user_id == user_id, SavedItem.normalized_url == normalized
        )
    )
    item = existing.scalar_one_or_none()
    if item is not None:
        count = await count_saved_items(user_id, db)
        # Nothing to write; commit just releases the row lock. Not rollback,
        # which would expire `item` and break serializing it afterwards.
        await db.commit()
        return item, count, limit, True

    count = await count_saved_items(user_id, db)
    if count >= limit:
        await db.rollback()
        raise SavedLimitReached("saved_links", limit, count)

    item = SavedItem(
        user_id=user_id,
        url=url.strip(),
        normalized_url=normalized,
        title=_clip(title, _MAX_TITLE) or "",
        domain=domain_of(url),
        source_type=source_type if source_type in _SOURCE_TYPES else "unknown",
        saved_from_query=_clip(saved_from_query, _MAX_QUERY) or None,
        snippet=_clip(snippet, _MAX_SNIPPET) or None,
    )
    db.add(item)
    await db.commit()
    await db.refresh(item)
    return item, count + 1, limit, False


async def list_saved_items(user_id: int, db: AsyncSession) -> list[SavedItem]:
    """All of the account's saved links, newest first (the cap keeps this small)."""
    result = await db.execute(
        select(SavedItem)
        .where(SavedItem.user_id == user_id)
        .order_by(SavedItem.created_at.desc(), SavedItem.id.desc())
    )
    return list(result.scalars())


async def remove_saved_item(
    user_id: int, item_id: Optional[int], url: Optional[str], db: AsyncSession
) -> bool:
    """Remove by `item_id` or by URL; returns whether anything was removed.

    A missing item is not an error — removing twice (two browsers, or a
    retry) must just succeed.
    """
    condition = None
    if item_id is not None:
        condition = SavedItem.id == item_id
    elif url:
        try:
            condition = SavedItem.normalized_url == normalize_url(url)
        except ValueError:
            return False
    if condition is None:
        return False
    result = await db.execute(
        delete(SavedItem).where(SavedItem.user_id == user_id, condition)
    )
    await db.commit()
    return result.rowcount > 0
