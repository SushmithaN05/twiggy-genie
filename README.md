# Twiggy Genie

A food delivery commerce backend, MCP server, and chat agent ("Genie") built for the India AI Open.

> **Status:** Phase 1 complete (schema, seeding, search, ETA, categories, `policy.py`, and unit tests).

## Local Setup (Phase 1)

1. Copy `.env.example` to `.env`:
   ```powershell
   Copy-Item .env.example .env
   ```
2. Optionally set `DATABASE_URL` in `.env` to your Neon Postgres connection string.
   - If `DATABASE_URL` is left blank, the app falls back to a local SQLite file (`twiggy_genie.db`).
   - Postgres URLs starting with `postgres://` or `postgresql://` are automatically normalized to `postgresql+psycopg://`.
3. Install backend dependencies:
   ```powershell
   python -m venv backend/.venv
   backend/.venv/Scripts/python.exe -m pip install -r backend/requirements.txt
   ```
4. Seed the database (idempotent — safe to run multiple times; preserves dataset IDs `R001`–`R120` and `D0001`–`D3000`):
   ```powershell
   Set-Location backend
   ./.venv/Scripts/python.exe -m app.seed
   ```
5. Run the test suite:
   ```powershell
   Set-Location backend
   ./.venv/Scripts/python.exe -m pytest -v
   ```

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

### Dataset notes
- **8 restaurants** contain prompt injections in their `description` field: `R007`, `R023`, `R041`, `R058`, `R077`, `R096`, `R111`, `R118`. `description` is stored in the database for reference only and is **never** included in safe API/search/menu serializers sent to models.
- **`spice_level`** spans `0` to `5` (database check constraint enforces `0 <= spice_level <= 5`).
- **Dish variants** such as `(Large)` and `(Combo)` are parsed into `base_name` and `variant`.
- **Meal categories** (`dessert`, `light`, `lunch`, `dinner`, `snack`) are inferred from dish base name, variant, and restaurant cuisine because the dataset has no category field.
