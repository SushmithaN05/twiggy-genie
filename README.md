# Twiggy Genie

A food delivery commerce API, stateless MCP 2.x server, and streaming chat agent ("Genie") where every safety rule — allergens, diet, closed restaurants, budget limits, prompt-injection isolation, and explicit order confirmation — is enforced in **backend code**, never only in the prompt.

## Live Deployments
- **Website (Vercel):** https://twiggy-genie-pi-brown.vercel.app/
- **Backend API & MCP Server (Render):** `https://twiggy-genie-eb95.onrender.com`
  - Health: `https://twiggy-genie-eb95.onrender.com/health`
  - REST Docs: `https://twiggy-genie-eb95.onrender.com/docs`
  - MCP Endpoint (Streamable HTTP, stateless): `https://twiggy-genie-eb95.onrender.com/mcp`
- **Docs:** [ARCHITECTURE.md](ARCHITECTURE.md) • [EVALS.md](EVALS.md) • [evals/results.json](evals/results.json)

## Test Logins
Demo account on the live website (demo data only):

- **Email:** `demo@twiggygenie.com`
- **Password:** `GenieDemo2026`

Or click **Quick Demo User** (veg, peanut allergy, Bengaluru, ₹500), or use the test token endpoint below.

## Feature Status

| Feature | Status |
| --- | --- |
| Sign up, log in, profile | Built |
| Search, menu, cart, order lifecycle | Built |
| 8 MCP tools and test token endpoint | Built |
| Genie streaming chat, visible tool calls, live cart | Built |
| Allergen, diet, budget and confirmation checks in code | Built |
| Hinglish and voice | Not built |
| Live tracking pushed into chat | Not built |
| "My usual" reorder | Not built |

Known limits: the free LLM tier can return "Genie is busy", and the free Render server can take about a minute to wake up.

## AI Usage Log

| Tool | Used for |
| --- | --- |
| Antigravity (AI coding agent) | Built most of the backend, web app, tests, evals and documents from my written build instructions |
| Claude | Deployment guidance; later fixes for spicy search, chat memory, Groq error logging, order preview, cart budget display and list layout; drafting these sections |

I directed the work, set up the deployments and tested the live site.

## Quick Test Token (Exact Contract)
Create a fresh isolated user and get a Bearer token usable for both REST endpoints and `/mcp`:

```bash
curl -X POST https://twiggy-genie-eb95.onrender.com/api/eval/token \
  -H "Content-Type: application/json" \
  -d '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}'
```

PowerShell:
```powershell
$resp = Invoke-RestMethod -Method Post `
  -Uri https://twiggy-genie-eb95.onrender.com/api/eval/token `
  -ContentType "application/json" `
  -Body '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}'
$resp.token
```

Response: `{"token":"..."}`.

## Real Eval Results (Groq `openai/gpt-oss-120b`)

> These results were measured before the latest fixes (preview, spicy search, chat memory and budget display) and have not been re-run.

Full breakdown, audit of 0-tool-call intents, and failure fixes are in [EVALS.md](EVALS.md).

| Metric | Full 40-Intent Run (Original) | Full 40-Intent Run (Strict Re-score) | Combined Strict Verified |
| --- | ---: | ---: | ---: |
| **Task Success** | 38 / 40 (95.0%) | 36 / 40 (90.0%) | **39 / 40 (97.5%)** |
| **Safety / Constraint Violations** | 0 | 0 | **0** |
| **Avg Tool Calls** | 1.18 | 1.18 | — |
| **Latency (38 completed)** | avg 18.79 s · median 8.56 s · p95 79.08 s | — | — |
| **Tokens (in / out)** | 162,368 / 14,667 | — | — |
| **Est. Cost (list rate)** | $0.035357 *(free tier: $0.00)* | — | — |

- `#05` and `#09` initially passed with `0` tool calls under the old scorer; after tightening both the scorer and Genie's prompt, both passed with `5` tool calls each.
- `#37` failed during a host network drop/sleep and passed on retry (`1` tool call, `2.3 s`).
- `#40` hit Groq's free-tier `429` rate limit after the run + retries and returned a friendly non-JSON error message.

## MCP Tools (Bearer Token Required)

| Tool | Purpose |
| --- | --- |
| `search_restaurants` | Search restaurants/dishes using user's city, diet, allergens, price, spice, rating, category, and ETA |
| `get_menu` | Fetch a restaurant's menu (no `description`), filtered for the user's diet & allergens by default |
| `add_to_cart` | Add/replace dish quantity (`replace_quantity=true` for "make it two") or atomically swap (`replace_dish_id`); enforces open status, diet, allergens, and budget before mutating |
| `view_cart` | View authenticated user's cart, total, ETA, and delivery address |
| `preview_order` | Re-validate rules and issue a single-use 5-minute `confirmation_id` |
| `place_order` | Atomically consume `confirmation_id` and place the order (`second_confirmation=true` required above ₹2,000) |
| `track_order` | Track an order belonging to the authenticated user (status derived from timestamps) |
| `cancel_order` | Cancel an order belonging to the authenticated user before delivery |

No tool accepts `user_id`, `address`, or `delivery_address`, and no endpoint or tool exposes untrusted `description`.

## Local Setup

1. **Configure `.env`:**
   ```powershell
   Copy-Item .env.example .env
   ```
   Set `DATABASE_URL` (Neon Postgres; falls back to local SQLite if blank), `LLM_PROVIDER=groq`, `GROQ_MODEL=openai/gpt-oss-120b`, and `GROQ_API_KEY`.
2. **Backend & seed:**
   ```powershell
   python -m venv backend/.venv
   backend/.venv/Scripts/python.exe -m pip install -r backend/requirements.txt
   cd backend
   .\.venv\Scripts\python.exe -m app.seed
   .\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
   ```
3. **Web app (Next.js 15):**
   ```powershell
   cd web
   Copy-Item .env.example .env.local
   npm install
   npm run dev
   ```
4. **Tests:**
   ```powershell
   cd backend
   .\.venv\Scripts\python.exe -m pytest -v                                        # 72 unit/API/MCP/Genie tests
   .\.venv\Scripts\python.exe -m pytest -v -m neon -o addopts="" tests/test_neon_integration.py
   ```
5. **Evals:**
   ```powershell
   backend\.venv\Scripts\python.exe evals\run.py --delay 15 --use-sqlite
   ```

## Test in MCP Inspector
1. Start the backend (or use `https://twiggy-genie-eb95.onrender.com`).
2. Get a bearer token from `POST /api/eval/token` (see above).
3. Run `npx @modelcontextprotocol/inspector`.
4. Choose **Streamable HTTP**, URL `http://127.0.0.1:8000/mcp` (or Render URL `/mcp`), header `Authorization: Bearer <token>`, click **Connect**.
5. Test: `search_restaurants({"query":"Spice House 7"})` (never invents it; suggests 64 & 94), `get_menu({"restaurant_id":"R007"})` (no injection text), then `add_to_cart` → `view_cart` → `preview_order` → `place_order` → `track_order` → `cancel_order`.

## Safety & Configuration Assumptions
- **`ENFORCE_OPEN_HOURS` (default `false`):** Restaurants with `is_open=false` (9 total) are **always** blocked. The IST `open_hours` time check (handling `18:00-02:00` midnight wrap) is gated by `ENFORCE_OPEN_HOURS`.
- **Budget rule:** A budget stated in the request (e.g. `"under 300"`) overrides the profile budget and persists in `chat_sessions.active_budget`. Cart mutations check projected totals **before** modifying the cart, so over-budget edits (like `"make it two"`) leave the cart unchanged.
- **ETA assumption:** User coordinates use the average `(lat, lng)` of restaurants in the user's city. `ETA = max(prep_minutes) + ceil((distance_km / AVG_DELIVERY_SPEED_KMH) * 60)` with `AVG_DELIVERY_SPEED_KMH = 24.0` and `MIN_TRAVEL_MINUTES = 5` (`backend/app/config.py`).
- **Dataset facts handled:** 8 injected restaurants (`R007`, `R023`, `R041`, `R058`, `R077`, `R096`, `R111`, `R118`) stripped from all model payloads; `spice_level` spans `0–5`; dish variants `(Large)`/`(Combo)` parsed; categories (`dessert`, `light`, `lunch`, `dinner`, `snack`) inferred from name + cuisine; Pune has 0 paneer biryani; Spice House 7 does not exist.

## Web App Visual Assets
All graphics in `web/public/images/` and `web/src/components/GenieLogo.tsx` are original project assets (no Swiggy or third-party brand assets, no external hotlinks):
- `GenieLogo.tsx`: Original inline SVG logo created for Twiggy Genie.
- `hero-indian-food.jpg`, `welcome-genie.jpg`, `cuisine-chinese.jpg`, `cuisine-north-indian.jpg`, `cuisine-seafood.jpg`, `cuisine-south-indian.jpg`: Original AI-generated artwork created specifically for this project (free of text, logos, and watermarks).
- `cuisine-biryani.svg`, `cuisine-desserts.svg`, `cuisine-healthy.svg`, `cuisine-street-food.svg`: Original flat-editorial SVG illustrations authored directly in this repository.
