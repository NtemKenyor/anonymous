# API Reference — `server.php`

A compact reference for every endpoint, payload, and response shape in the current backend. Useful for onboarding, future SDK work, or writing tests.

---

## Conventions

| Property | Value |
|---|---|
| **Base URL** | `https://your.site/server.php` |
| **Format** | JSON in, JSON out (`Content-Type: application/json; charset=utf-8`) |
| **Auth** | None (public endpoints). `list` is unauthenticated — **must** be protected before shipping. |
| **CORS** | `*` for `GET`, `POST`, `OPTIONS` |
| **Errors** | Always `{ "ok": false, "error": "<message>", ...optional flags }` |
| **Success** | Always `{ "ok": true, ...data }` |
| **Action param** | Every request uses `?action=<name>` |
| **Body** | JSON (`Content-Type: application/json`) or form-encoded (`$_POST`) — both accepted |
| **Rate limiting** | Keyed by `sha256(client_ip|salt)` per recipient, default 15 / 10 min (env-configurable) |

Error responses include an HTTP status matching the semantic failure (`400`, `404`, `405`, `409`, `429`, `500`). Clients should rely on **`ok`** in the body, not just status.

---

## Endpoints

### `GET ?action=ping`
Health check. Does **not** touch the DB.

**Response `200`**
```json
{ "ok": true, "pong": true, "php": "8.1.2" }
```

---

### `POST ?action=register`
Create or update a user (sender **or** author). Idempotent — a second call with the same email updates the email and returns the same `userid`.

**Request**
```json
{
  "email": "kensntems@gmail.com",
  "username": "kensntems",        // optional; auto-derived from email if omitted
  "is_author": false              // optional; true rejects username conflicts instead of suffixing
}
```

**Rules**
- `email` must be a valid address → hashed to `userid = sha256(lowercase(email))`.
- `username` is sanitized (`[a-z0-9_]`, max 32). If empty, uses email local-part or `user_<sha6>`.
- If the username is **taken by another account**:
  - `is_author: false` → auto-suffixed to `<name>_<sha4>`.
  - `is_author: true`  → `409` error `{ "error": "That username is already taken" }`.

**Response `201`**
```json
{
  "ok": true,
  "userid": "8e371fe0a294d96e92f41308c97155a888c75a9d52d4d0808bf377f370abd058",
  "email": "kensntems@gmail.com",
  "username": "kensntems"
}
```

**Errors**
| Code | Body |
|---|---|
| `400` | `{ "ok": false, "error": "A valid email is required" }` |
| `409` | `{ "ok": false, "error": "That username is already taken" }` (only when `is_author:true`) |
| `500` | `{ "ok": false, "error": "User row missing after insert" }` (DB inconsistency) |

---

### `POST ?action=submit`
Send a message **to** the author identified by `author_username`.

**Request**
```json
{
  "message": "I love you so much",
  "author_username": "markup",                    // the URL handle to deliver to
  "email": "kensntems@gmail.com",                 // sender's email (optional if userid given)
  "userid": "8e371fe0...bd058"                    // sender's sha256(email); auto-derived if only email given
}
```

**Behavior**
- **Recipient** = `users` row where `username = author_username`.
- **Sender** = identified by `userid` (preferred) or `email` (auto-hashed). The sender's email local-part is stored as `author_username` on the message for the inbox display. Sending is anonymous regardless.
- **Rate limit** applied per `(ip_hash, recipient_id)`.

**Response `201`**
```json
{ "ok": true, "id": 42, "message": "Sent!" }
```

**Errors**
| Code | Body | Meaning |
|---|---|---|
| `400` | `{ "ok": false, "error": "Message is required" }` | Empty message |
| `400` | `{ "ok": false, "error": "Message too long (max 2000 chars)" }` | `mb_strlen > 2000` |
| `400` | `{ "ok": false, "error": "author_username is required" }` | Missing recipient handle |
| `400` | `{ "ok": false, "error": "Sender email is required", "needs_email": true }` | No sender identity sent — frontend should open its sender modal |
| `404` | `{ "ok": false, "error": "Author not found" }` | `author_username` doesn't exist in `users` |
| `429` | `{ "ok": false, "error": "Too many messages. Slow down." }` | Rate limit hit |

> **Frontend note**: the current UI *also* handles a `409` variant with `needs_author_email: true` — that's a forward-looking case your `handleSubmit` doesn't yet emit. Today the author-missing path returns `404`. When you add the `409` in `handleSubmit`, no frontend change is required; it's already wired.

---

### `GET ?action=list&author=<username>`
Fetch the 100 most recent messages addressed to an author.

> ⚠️ **Unauthenticated.** Anyone who knows the author's username can read their inbox. Before shipping, add a signed session cookie, bearer token, or `Authorization: Bearer <token>` check here. It's the single largest security gap in the current backend.

**Request**
```
GET /server.php?action=list&author=markup
```

**Response `200`**
```json
{
  "ok": true,
  "messages": [
    {
      "id": 42,
      "author_username": "kensntems",
      "message": "I love you so much",
      "created_at": "2026-11-29 17:42:11",
      "is_read": 0
    }
  ]
}
```

**Errors**
| Code | Body |
|---|---|
| `400` | `{ "ok": false, "error": "author query param is required" }` |
| `404` | `{ "ok": false, "error": "Author not found" }` |

---

## HTTP status quick map

| Status | When |
|---|---|
| `200` | Ping OK, list OK |
| `201` | User created/updated, message inserted |
| `400` | Validation failure (missing/invalid input, missing sender) |
| `404` | Unknown action, author not found |
| `405` | Non-POST on a POST-only action |
| `409` | Username conflict (register with `is_author:true`), or author-missing variant (future) |
| `429` | Rate limit exceeded |
| `500` | Uncaught exception or fatal — logged server-side, generic body returned |

---

## Data model (as used by the API)

```
users
  id        CHAR(64)  sha256(email)                ← userid in the API
  email     VARCHAR   lowercase
  username  VARCHAR   32-char, unique               ← the ?auth= handle
  created_at TIMESTAMP

messages
  id            BIGINT AUTO_INCREMENT
  recipient_id  CHAR(64)   → users.id               ← who receives it
  author_username VARCHAR  sender's email local-part (display only)
  message       TEXT       ≤ 2000 chars
  ip_hash       CHAR(64)   sha256(ip|salt)
  is_read       TINYINT
  created_at    TIMESTAMP

rate_limits
  ip_hash       CHAR(64)
  recipient_id  CHAR(64)
  window_start  TIMESTAMP
  count         INT UNSIGNED
  PRIMARY KEY (ip_hash, recipient_id)
```

---

## Environment variables

| Variable | Default | Purpose |
|---|---|---|
| `DB_HOST` | `127.0.0.1` | MySQL host |
| `DB_NAME` | `anon_questions` | Database name |
| `DB_USER` | `root` | DB user |
| `DB_PASS` | `""` | DB password |
| `IP_HASH_SALT` | `insecure-default-salt` | Salt for IP hashing (rate limit + privacy) |
| `RATE_LIMIT_WINDOW` | `600` | Seconds per rate-limit window |
| `RATE_LIMIT_MAX` | `15` | Max messages per IP per recipient per window |

Read from `.env` next to `server.php`. The loader **only** fills vars that are not already set via environment (so real env vars win).

---

## Compatibility notes for future changes

- **Adding fields** to `messages` (e.g. `sender_id`, `sender_username`) is safe: current handlers ignore unknown columns.
- **Replacing `404 Author not found` with `409 needs_author_email`** is already supported by the shipped frontend — nothing else needs to change.
- **Protecting `list`** is additive: add a token check before `handleList()` and none of the other endpoints are affected.
- **Rate-limit granularity** is per `(ip, recipient)`. If you want a per-IP *global* cap, add a second `rate_limits` row with `recipient_id = '*global*'` and check both.
- **Sender identity** is currently *optional metadata* (`author_username` in `messages` is the sender's local-part). When you want to distinguish "anonymous" from "reveal my username", add a `sender_visible` boolean and a `sender_username` column; the handler already accepts the sender data — you'd just persist it.












# New Endpoints: `latest` and `random`

Both endpoints return a single message for a given author, so the frontend can show a live preview or a rotating "whisper of the moment" without pulling the full inbox.

---

## 1. `GET ?action=latest&author=<username>`

Returns the most recently received message for that author.

**Request**
```
GET /server.php?action=latest&author=markup
```

**Response `200`**
```json
{
  "ok": true,
  "message": {
    "id": 42,
    "author_username": "kensntems",
    "message": "I love you so much",
    "created_at": "2026-11-29 17:42:11",
    "is_read": 0
  }
}
```

**Response `200` (empty inbox)**
```json
{ "ok": true, "message": null }
```

**Errors**
| Code | Body |
|---|---|
| `400` | `{ "ok": false, "error": "author query param is required" }` |
| `404` | `{ "ok": false, "error": "Author not found" }` |

---

## 2. `GET ?action=random&author=<username>[&exclude_id=<id>]`

Returns one random message for that author. The optional `exclude_id` lets the frontend avoid showing the same whisper twice in a row.

**Request**
```
GET /server.php?action=random&author=markup
GET /server.php?action=random&author=markup&exclude_id=42
```

**Response `200`**
```json
{
  "ok": true,
  "message": {
    "id": 17,
    "author_username": "anon",
    "message": "I still think about that day",
    "created_at": "2026-11-28 09:11:02",
    "is_read": 1
  }
}
```

**Response `200` (no messages or all excluded)**
```json
{ "ok": true, "message": null }
```

**Errors**
| Code | Body |
|---|---|
| `400` | `{ "ok": false, "error": "author query param is required" }` |
| `404` | `{ "ok": false, "error": "Author not found" }` |

> If `exclude_id` is passed and it's the *only* message, the server returns `message: null` (rather than cycling back to the same message). The frontend can then choose to retry without `exclude_id` if it wants.

---
