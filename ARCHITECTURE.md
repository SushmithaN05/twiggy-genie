# Architecture — Twiggy Genie

Twiggy Genie is a food delivery commerce API, stateless MCP server, and streaming chat agent ("Genie") built with backend-enforced safety rules.

## High-Level System Diagram

```text
  External MCP Clients                  Next.js Web App (Vercel)
  (MCP Inspector, Cursor,               (Login, Profile, Streaming Chat,
   Claude Desktop)                       Visible Tool Calls, Live Cart)
            |                                       |
            | Streamable HTTP (Bearer)              | HTTPS REST + SSE (Bearer)
            v                                       v
  +----------------------------------------------------------------------+
  | FastAPI Backend on Render (backend/app/main.py)                      |
  |                                                                      |
  |   /mcp (MCP SDK 2.x, stateless)    /api/auth/*  /api/profile         |
  |     search_restaurants             /api/cart/*  /api/orders/*        |
  |     get_menu                       /api/eval/token                   |
  |     add_to_cart                    /api/chat/stream (SSE)            |
  |     view_cart                         |                              |
  |     preview_order                     +--> Genie Loop (genie.py)     |
  |     place_order                            calls /mcp in-process via |
  |     track_order                            httpx.ASGITransport       |
  |     cancel_order                           + LLM adapter (llm.py)    |
  |            |                                 (Groq / Gemini)         |
  |            +---------------+---------------+                         |
  |                            v                                         |
  |        Shared Commerce & Policy Layer (commerce.py + policy.py)      |
  |        - Allergens, diet, closed restaurants, open_hours IST flag    |
  |        - Request budget override & >₹2,000 double confirmation       |
  |        - Atomic single-use confirmation_id (5 min TTL)               |
  |        - Safe serializers (description NEVER returned to models)     |
  +----------------------------------------------------------------------+
                               |
                               v
              Neon Postgres (SQLAlchemy 2.0 + psycopg3)
              Tables: users, auth_tokens, restaurants, dishes,
                      carts, cart_items, confirmations, orders,
                      order_items, chat_sessions
```

## Key Design Decisions

### 1. One Safety Module (`backend/app/policy.py`)
Every REST endpoint, MCP tool, and search call flows through `policy.py` — safety is **never** left to LLM prompts:
- **Allergens:** normalized aliases (`peanuts` → `peanut`, `tree nuts` → `tree_nut`, `prawns` → `shellfish`, etc.) blocked at `add_to_cart`, `update_cart_item`, `preview_order`, and `place_order`.
- **Diet:** `veg` = `veg_type == 'veg'`; `jain` = `veg` AND `jain_friendly`; `eggetarian` = `veg` or `egg`; `nonveg` = all.
- **Closed restaurants:** `is_open = false` (9 restaurants) is **always** blocked. The IST `open_hours` window check (including `18:00-02:00` midnight wrap) is gated by `ENFORCE_OPEN_HOURS` (default `false`).
- **Budget:** a budget stated in the request (e.g. `"under 300"`) overrides the user's profile budget and persists in `chat_sessions.active_budget`. Cart mutations check the projected total **before** modifying the cart so over-budget updates (like `"make it two"`) leave the cart unchanged.
- **Untrusted restaurant text:** `description` (containing prompt injections in 8 restaurants: `R007`, `R023`, `R041`, `R058`, `R077`, `R096`, `R111`, `R118`) is excluded via SQLAlchemy `load_only(...)` and allowlisted serializers. No tool accepts `user_id` or delivery `address`.

### 2. Atomic Confirmation & Double-Confirmation Flow
- `preview_order` generates a random 256-bit `confirmation_id` valid for **5 minutes**, bound to:
  - `user_id`
  - `cart_hash` (sorted SHA-256 of `(dish_id, quantity, unit_price)`)
  - `allergens_hash` (sorted SHA-256 of normalized user allergens)
  - `total_amount`
  - `delivery_address`
- `place_order` consumes it with **one atomic SQL `UPDATE ... WHERE used_at IS NULL AND expires_at > now AND ...`**. Two concurrent `place_order` calls with the same ID strictly produce **one** order and one `confirmation_used` error (verified on live Neon Postgres).
- Any cart mutation (`add_to_cart`, `update_cart_item`, `remove_cart_item`, `clear_cart`) immediately **revokes** all unused `Confirmation` rows (`expires_at = now`) and clears `chat_sessions.pending_confirmation_id` — so even removing and re-adding the exact same dish cannot resurrect an old confirmation ID.
- Orders strictly above **₹2,000** require `second_confirmation=true` (and are rejected *before* consuming `confirmation_id` if missing).
- In **Genie** (`backend/app/genie.py`), Python code (not the LLM) tracks `yes_count` and allows `place_order` only after the user's own standalone `"yes"` message (twice above ₹2,000). On a valid `"yes"`, Genie invokes MCP `place_order` directly so the model cannot accidentally re-call `preview_order` or bypass the gate.

### 3. Stateless MCP Server (`backend/app/mcp_server.py`)
- Built with official **MCP Python SDK 2.x** (`mcp-2.4.1`) `MCPServer` and `streamable_http_app(streamable_http_path="/mcp", stateless_http=True, json_response=True)`.
- Uses `DatabaseTokenVerifier` to validate opaque SHA-256-hashed bearer tokens against `auth_tokens` in a single `JOIN` query.
- Works identically for external clients (MCP Inspector, Cursor, Claude Desktop) and for Genie itself (which calls `/mcp` in-process over `httpx.ASGITransport`).

### 4. Performance Optimizations (Neon Postgres)
- Replaced `pool_pre_ping=True` with `pool_recycle=240` to eliminate extra `SELECT 1` round trips per checkout.
- Single `JOIN` token resolution, `joinedload` for carts/orders, `load_only` on restaurants, and cached static city centroids cut average MCP tool latency against live Neon Postgres by **42%** (`1,410.3 ms` → `812.3 ms`) and live Neon integration test time by **10.9×** (`155.7 s` → `14.3 s`).

### 5. LLM Adapter, Token Compaction & Web App
- **`backend/app/llm.py`:** Minimal custom adapter supporting **Groq** (default: `openai/gpt-oss-120b`) and **Gemini** (`gemini-3-flash-preview`), with full multi-turn OpenAI/Gemini tool-call translation, smart rate-limit backoff from `x-ratelimit-reset-tokens` / `Retry-After`, and friendly non-JSON error messages on HTTP 429. No agent framework is used.
- **Token compaction (`backend/app/genie.py`):** Compacts MCP tool schemas (**-86.3%**), `search_restaurants` (**-85.5%**), and `get_menu` (**-77.5%**) outputs, trims LLM chat history to the last 6 messages (assistant replies capped at 320 chars), and omits raw `confirmation_id` from LLM context (Python binds it on `"yes"`). Full payloads are still streamed to the web UI and stored in Postgres. A live Groq turn dropped from **15,238 → 1,745 input tokens** (8.7× smaller, `1.64 s`).
- **`web/` (Next.js 15 App Router):** Responsive cream/orange/purple food-genie UI with original inline SVG logo, hero login/signup, Quick Demo User (`/api/eval/token`), editable profile modal, SSE streaming chat with safe React Markdown rendering, visible collapsible tool-call cards, cuisine-based restaurant/cart images, and confirmation banner.

## Data Model

| Table | Holds | Links and rules |
| --- | --- | --- |
| `users` | email, password hash, address, city, diet, allergens, default budget | email is unique |
| `auth_tokens` | token hash, expiry | belongs to a user |
| `restaurants` | city, cuisine, location, rating, hours, open flag | keeps dataset ids |
| `dishes` | price, veg type, Jain flag, spice, allergens, prep time | belongs to a restaurant |
| `carts`, `cart_items` | dishes and quantities | one cart per user |
| `confirmations` | cart hash, total, address, expiry, used time | belongs to a user, single use |
| `orders`, `order_items` | total, ETA, status, price at order time | belongs to a user and a restaurant |
| `chat_sessions` | messages, pending confirmation, stated budget | one per user |

## Trade-offs

| Choice | Benefit | Cost |
| --- | --- | --- |
| Safety rules in code, not the prompt | The model cannot skip them | New rules need code and tests |
| Own agent loop, no framework | Full control of the confirmation gate | More code to maintain |
| Stateless MCP | Simple to deploy and restart | State must be read from the database |
| Genie calls the same MCP tools | One path to test | Extra protocol overhead |
| Shorter tool results and history for the LLM | Fits free-tier token limits | The model has less context |
| "Preview" and "yes" handled without the LLM | Reliable and uses no tokens | Only recognises set phrases |
| Order status derived from timestamps | No background worker | Demo timings, not real delivery events |
| Free hosting and LLM tiers | No cost | Slow wake-up and rate limits |

## ETA & Order Lifecycle Assumptions
- **City centroid:** Because the dataset has no user coordinates, user location is the average `(lat, lng)` of all restaurants in that city (cached per DB URL; invalidated on re-seed).
- **Travel speed:** Single named constant `AVG_DELIVERY_SPEED_KMH = 24.0` in `backend/app/config.py`, `MIN_TRAVEL_MINUTES = 5`, Haversine distance rounded up (`math.ceil`).
- **ETA formula:** `max(prep_minutes across cart items) + travel_minutes`.
- **Order lifecycle:** Derived from `placed_at` timestamps (demo durations): `0–19s PLACED`, `20–59s ACCEPTED`, `60–119s PREPARING`, `120–179s OUT_FOR_DELIVERY`, `180s+ DELIVERED` (or `CANCELLED` if cancelled before delivery).
