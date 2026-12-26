# Saved links and pinned searches — API contract

Backend 1.82.0. All endpoints are `POST` with the browser id in the JSON body (same
reason as the rest of the API: MV3 service workers don't reliably send `Origin` on GET).
`browser_uuid` and `browserUuid` are both accepted. Saved links belong to the **sync
account**, so they appear on every linked browser.

## Saved links

### `POST /v1/saved/add`
```json
{ "browser_uuid": "...", "url": "https://...", "title": "...",
  "source_type": "history|bookmark|<other: stored as unknown>",
  "saved_from_query": "semantic layer pricing", "snippet": "..." }
```
Only `browser_uuid` and `url` are required. Response `200`:
```json
{ "item": { "id": 7, "url": "...", "title": "...", "domain": "example.com",
            "source_type": "bookmark", "saved_from_query": "...", "snippet": "...",
            "created_at": "2026-12-02T10:00:00+00:00" },
  "count": 8, "limit": 20, "already_saved": false }
```
- **Idempotent.** The same page saved again (even with `utm_*` params, a `#fragment`, a
  trailing slash, or different host casing) returns the existing row with
  `already_saved: true` and an unchanged `count`. Safe to retry.
- Already-saved links still succeed when the account is at its cap.
- `domain` is derived by the server; send whatever you have for the rest. An unrecognised
  `source_type` is stored as `"unknown"`. Long `title` (512), `snippet` (1000) and
  `saved_from_query` (512) are trimmed, not rejected.

### `POST /v1/saved/list`
Body `{ "browser_uuid": "..." }` →
`{ "items": [ ...newest first... ], "count": 8, "limit": 20 }`
(`items` use the same shape as `item` above).

### `POST /v1/saved/remove`
Body `{ "browser_uuid": "...", "id": 7 }` or `{ "browser_uuid": "...", "url": "..." }` →
`{ "removed": true, "count": 7, "limit": 20 }`. Removing something that is already gone
returns `200` with `removed: false` (two browsers, or a retry, is not an error).
Undo = call `add` again with the same data.

### Errors
`detail` is an object; switch on `code`.

| Status | `detail` | When |
|---|---|---|
| 409 | `{"code": "limit_reached", "resource": "saved_links", "limit": 20, "count": 20}` | add at the cap |
| 422 | `{"code": "invalid_url"}` | not http/https, empty, or over 2048 chars |

The error never mentions Pro or upgrades; the client chooses the wording.

## Pinned searches

### `POST /v1/recent-searches/pin`
```json
{ "browser_uuid": "...", "id": 42, "pinned": true }
```
`id` is the Recent Searches row `id`. `pinned: false` unpins. Response `200`:
```json
{ "pinned": true, "pinned_count": 3, "pinned_limit": 5, "evicted": false }
```
- Pinning keeps the stored answer/results exactly as they were; it never re-runs the query.
- Pinning an already-pinned search succeeds and doesn't double count.
- **Unpinning** returns the search to the normal recent list. If that list is already full
  and this search is the oldest, it is dropped immediately: `evicted: true` and `pinned:
  false`. Remove it from the UI in that case.
- `409 {"code": "limit_reached", "resource": "pinned_searches", "limit": 5, "count": 5}`
  at the cap; `404 {"code": "not_found"}` for an unknown id or another account's search.

### `POST /v1/recent-searches` (changed — additive only)
Each search now has `pinned` (bool). The response gains `pinned_count` and `pinned_limit`:
```json
{ "searches": [ {"id": 42, "query": "...", "pinned": true, ...}, ... ],
  "pinned_count": 1, "pinned_limit": 5 }
```
- **Pinned searches come first** (most recently pinned first), then the newest `limit`
  unpinned ones. Pinned rows are always returned, however old, and are **not** counted in
  `limit`. Group the list on `pinned`.
- Old extension builds ignore the new fields and keep working.

### `POST /v1/recent-searches/clear` (new)
```json
{ "browser_uuid": "...", "keep_pinned": true }
```
→ `{ "removed": 4, "kept_pinned": true }`. `keep_pinned` defaults to `true`. Does not touch
saved links or synced history.

## What clears what

| Action | Saved links | Pinned searches |
|---|---|---|
| Clear History (`DELETE /v1/user/history`) | kept | kept |
| Clear Recent Searches | kept | kept (unless `keep_pinned: false`) |
| Clear All Data (`DELETE /v1/user/data`) | **removed** | **removed** |
| Account deleted by admin | removed | removed |

Say so in the Clear All Data confirmation: it removes saved links too.

## Limits (free tier, today)
20 saved links, 5 pinned searches. Read them from `limit` / `pinned_limit` in responses;
never hardcode them (Pro will raise them).

## URL normalization

The server's rules are pinned by `docs/url_normalization_cases.json` (valid
inputs with expected output, plus inputs that must be rejected). A client-side
port must pass every case. Notably, `www.` is **not** stripped. Check the server
side with `python -m scripts.check_url_cases` (also run in CI).
