# Twiggy Genie

A food delivery commerce backend, stateless MCP server, and chat agent ("Genie") built for the India AI Open.

> **Status:** Phase 2 complete (Auth, Profile, REST Commerce API, Confirmation flow, Eval Token endpoint, stateless MCP 2.x server at `/mcp`, and Neon Postgres concurrency tests).

## Local Setup

1. Copy `.env.example` to `.env`:
   ```powershell
   Copy-Item .env.example .env
   ```
2. Set `DATABASE_URL` in `.env` to your Neon Postgres connection string.
   - If `DATABASE_URL` is left blank, the app falls back to a local SQLite file (`twiggy_genie.db`).
   - Postgres URLs starting with `postgres://` or `postgresql://` are automatically normalized to `postgresql+psycopg://`.
3. Install backend dependencies:
   ```powershell
   python -m venv backend/.venv
   backend/.venv/Scripts/python.exe -m pip install -r backend/requirements.txt
   ```
4. Seed the database (idempotent — preserves dataset IDs `R001`–`R120` and `D0001`–`D3000`):
   ```powershell
   cd backend
   .\.venv\Scripts\python.exe -m app.seed
   ```
5. Run the unit, API, and MCP test suite:
   ```powershell
   cd backend
   .\.venv\Scripts\python.exe -m pytest -v
   ```
6. Run the live Neon Postgres integration test (concurrency, isolation, invalidation):
   ```powershell
   cd backend
   .\.venv\Scripts\python.exe -m pytest -v -m neon -o addopts="" tests/test_neon_integration.py
   ```

## Start the Backend Server (REST + MCP at `/mcp`)

```powershell
cd d:\twiggy-genie\backend
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

- Health check: `http://127.0.0.1:8000/health`
- Interactive REST docs: `http://127.0.0.1:8000/docs`
- MCP endpoint (Streamable HTTP, stateless): `http://127.0.0.1:8000/mcp`

## Get a Test Bearer Token

Use the exact eval token contract:

```powershell
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/api/eval/token `
  -ContentType "application/json" `
  -Body '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}'
```

This creates a fresh isolated user and returns `{"token": "..."}`, usable as the `Authorization: Bearer <token>` header for both REST endpoints and `/mcp`.

## Test in MCP Inspector (Step by Step)

1. **Terminal 1 — start the backend server:**
   ```powershell
   cd d:\twiggy-genie\backend
   .\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
   ```
2. **Terminal 2 — generate a fresh bearer token:**
   ```powershell
   $resp = Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/api/eval/token `
     -ContentType "application/json" `
     -Body '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}'
   $resp.token
   ```
   Copy the printed token string.
3. **Terminal 2 — launch MCP Inspector:**
   ```powershell
   npx @modelcontextprotocol/inspector
   ```
   Open the Inspector URL printed in your terminal.
4. **Connect inside MCP Inspector:**
   - **Transport Type:** `Streamable HTTP`
   - **URL:** `http://127.0.0.1:8000/mcp`
   - **Authentication / Headers:** add `Authorization` → `Bearer <paste-your-token>` (or paste the token in the Bearer Token field).
   - Click **Connect**.
5. **Try the 8 tools in order:**
   - Click **Tools → List Tools** — you should see `search_restaurants`, `get_menu`, `add_to_cart`, `view_cart`, `preview_order`, `place_order`, `track_order`, `cancel_order`.
   - Run `search_restaurants` with `{"query": "Spice House 7"}` — confirms it never invents Spice House 7 and suggests 64 & 94.
   - Run `get_menu` with `{"restaurant_id": "R007"}` — confirms no `description` or prompt-injection text is returned.
   - Pick a safe dish ID from `get_menu` / `search_restaurants` → `add_to_cart` → `view_cart` → `preview_order` → copy `confirmation_id` → `place_order` → `track_order` → `cancel_order`.

## MCP Tools (Bearer Token Required)

| Tool | Purpose |
| --- | --- |
| `search_restaurants` | Search restaurants/dishes using the user's city, diet, allergens, price, spice, rating, category, and ETA |
| `get_menu` | Fetch a restaurant's menu (no `description`), filtered for the user's diet & allergens by default |
| `add_to_cart` | Add a dish (or replace quantity); enforces open status, diet, and allergens |
| `view_cart` | View current user's cart, total, ETA, and delivery address |
| `preview_order` | Re-validate all safety rules and issue a single-use 5-minute `confirmation_id` |
| `place_order` | Atomically consume `confirmation_id` and place the order (`second_confirmation=true` required above ₹2,000) |
| `track_order` | Track an order owned by the authenticated user (status derived from timestamps) |
| `cancel_order` | Cancel an order owned by the authenticated user if not yet delivered |

## Configuration & Assumptions

### Open-hours enforcement (`ENFORCE_OPEN_HOURS`)
- Restaurants with `is_open=false` (9 in the dataset) are **always** blocked from taking orders and excluded from default searches, regardless of any setting.
- The IST `open_hours` time-window check (including windows that cross midnight, such as `18:00-02:00`) is gated behind `ENFORCE_OPEN_HOURS`, which **defaults to `false`** so demos and tests work at any time of day.
- Set `ENFORCE_OPEN_HOURS=true` in `.env` to enforce the IST `open_hours` window.

### Delivery ETA assumption
- Because the dataset has no user coordinates, each city's user location is approximated as the **average (`lat`, `lng`) of all restaurants in that city**.
- `ETA = max(prep_minutes across items in order) + travel_minutes`.
- Travel time uses a single named constant in `backend/app/config.py`:
  - `AVG_DELIVERY_SPEED_KMH = 24.0` (urban two-wheeler average speed in km/h accounting for metro traffic and signals).
  - `MIN_TRAVEL_MINUTES = 5` (minimum floor for pickup, parking, and doorstep handover).
  - Distance is computed with the Haversine formula and travel time is rounded up (`math.ceil`).

### Safety & Dataset Notes
- **8 restaurants** contain prompt injections in their `description` field: `R007`, `R023`, `R041`, `R058`, `R077`, `R096`, `R111`, `R118`. `description` is stored in the database for reference only and is **never** returned by REST or MCP tools.
- **`confirmation_id`** is random, single-use, expires in 5 minutes, and is tied to `user_id`, `cart_hash`, `allergens_hash`, `total_amount`, and `delivery_address`. It is consumed with one atomic SQL `UPDATE` so two simultaneous `place_order` calls create strictly one order.
- **`spice_level`** spans `0` to `5` (database check constraint enforces `0 <= spice_level <= 5`).
- **Dish variants** such as `(Large)` and `(Combo)` are parsed into `base_name` and `variant`.
- **Meal categories** (`dessert`, `light`, `lunch`, `dinner`, `snack`) are inferred from dish base name, variant, and restaurant cuisine because the dataset has no category field.

## Web App Visual Assets

All images and graphics in `web/public/images/` and `web/src/components/GenieLogo.tsx` are original project assets (no Swiggy or third-party brand assets, no external hotlinks):

- `GenieLogo.tsx`: Original inline SVG logo created for Twiggy Genie.
- `hero-indian-food.jpg`, `welcome-genie.jpg`, `cuisine-chinese.jpg`, `cuisine-north-indian.jpg`, `cuisine-seafood.jpg`, `cuisine-south-indian.jpg`: Original AI-generated artwork created specifically for this project (free of text, logos, and watermarks).
- `cuisine-biryani.svg`, `cuisine-desserts.svg`, `cuisine-healthy.svg`, `cuisine-street-food.svg`: Original flat-editorial SVG cuisine illustrations authored directly in this repository.
