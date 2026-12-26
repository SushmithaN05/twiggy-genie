"""FastAPI application combining REST commerce API, Auth, Eval Token, and stateless MCP at /mcp."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable
from contextlib import AsyncExitStack, asynccontextmanager

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.auth import (
    AuthError,
    create_eval_user_and_token,
    login_user,
    resolve_user_from_token,
    revoke_token,
    serialize_user,
    signup_user,
    update_user_profile,
)
from app.commerce import (
    CommerceError,
    add_to_cart,
    cancel_order,
    clear_cart,
    list_orders,
    place_order,
    preview_order,
    remove_cart_item,
    track_order,
    update_cart_item,
    view_cart,
)
from app.db import get_engine, get_session_factory, init_db
from app.genie import (
    MCPHttpClient,
    get_chat_state,
    reset_chat_session,
    run_genie_turn_stream,
)
from app.llm import LLMAdapter, LLMError
from app.mcp_server import build_mcp_asgi_app, create_mcp_server
from app.models import User
from app.policy import PolicyViolation
from app.schemas import (
    AddToCartRequest,
    AuthResponse,
    CartOut,
    EvalTokenRequest,
    EvalTokenResponse,
    LoginRequest,
    MenuOutput,
    OrderOut,
    PlaceOrderRequest,
    PreviewOrderOut,
    PreviewOrderRequest,
    ProfileUpdateRequest,
    SearchRestaurantsOutput,
    SignupRequest,
    UpdateCartItemRequest,
    UserProfile,
)
from app.search import get_safe_menu, search_dishes, search_restaurants


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    reset: bool = False


def _extract_bearer_token(authorization: str | None) -> str:
    if not authorization:
        raise HTTPException(status_code=401, detail="Missing Authorization Bearer token.")
    parts = authorization.strip().split(" ", 1)
    if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1].strip():
        raise HTTPException(status_code=401, detail="Invalid Authorization header format.")
    return parts[1].strip()


def create_app(
    session_factory: Callable[[], Session] | None = None,
    *,
    auto_init_db: bool = True,
) -> FastAPI:
    """App factory so production and tests can inject isolated session factories."""
    if session_factory is None:
        engine = get_engine()
        session_factory = get_session_factory(engine)
    else:
        engine = None

    mcp = create_mcp_server(session_factory)
    mcp_app = build_mcp_asgi_app(mcp)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        if auto_init_db:
            if engine is not None:
                init_db(engine)
            else:
                with session_factory() as tmp_session:
                    init_db(tmp_session.get_bind())
        async with AsyncExitStack() as stack:
            await stack.enter_async_context(mcp.session_manager.run())
            yield

    app = FastAPI(
        title="Twiggy Genie API",
        version="0.2.0",
        lifespan=lifespan,
    )

    # Allow MCP Inspector and local Next.js dev server to call REST + /mcp.
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.exception_handler(PolicyViolation)
    async def _policy_handler(_request: Request, exc: PolicyViolation) -> JSONResponse:
        status_code = 409 if exc.code in {
            "confirmation_used",
            "confirmation_expired",
            "cart_changed",
            "allergens_changed",
            "address_changed",
            "second_confirmation_required",
        } else 400
        return JSONResponse(
            status_code=status_code,
            content={"error": exc.code, "detail": exc.message},
        )

    @app.exception_handler(CommerceError)
    async def _commerce_handler(_request: Request, exc: CommerceError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content={"error": exc.code, "detail": exc.message},
        )

    @app.exception_handler(AuthError)
    async def _auth_handler(_request: Request, exc: AuthError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content={"error": exc.code, "detail": exc.message},
        )

    def get_db():
        with session_factory() as session:
            yield session

    def get_current_user(
        authorization: str | None = Header(default=None),
        session: Session = Depends(get_db),
    ) -> User:
        token = _extract_bearer_token(authorization)
        user = resolve_user_from_token(session, token)
        if user is None:
            raise HTTPException(status_code=401, detail="Invalid or expired Bearer token.")
        return user

    # --- Health ---

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok", "service": "twiggy-genie"}

    # --- Auth & Profile ---

    @app.post("/api/auth/signup", response_model=AuthResponse, status_code=201)
    def api_signup(body: SignupRequest, session: Session = Depends(get_db)) -> AuthResponse:
        user, token = signup_user(
            session,
            email=body.email,
            password=body.password,
            full_name=body.full_name,
            address=body.address,
            city=body.city,
            diet=body.diet,
            allergens=body.allergens,
            default_budget=body.default_budget,
        )
        return AuthResponse(token=token, user=UserProfile(**serialize_user(user)))

    @app.post("/api/auth/login", response_model=AuthResponse)
    def api_login(body: LoginRequest, session: Session = Depends(get_db)) -> AuthResponse:
        user, token = login_user(session, email=body.email, password=body.password)
        return AuthResponse(token=token, user=UserProfile(**serialize_user(user)))

    @app.post("/api/auth/logout")
    def api_logout(
        authorization: str | None = Header(default=None),
        session: Session = Depends(get_db),
    ) -> dict[str, bool]:
        token = _extract_bearer_token(authorization)
        return {"revoked": revoke_token(session, token)}

    @app.get("/api/profile", response_model=UserProfile)
    def api_get_profile(user: User = Depends(get_current_user)) -> UserProfile:
        return UserProfile(**serialize_user(user))

    @app.patch("/api/profile", response_model=UserProfile)
    def api_update_profile(
        body: ProfileUpdateRequest,
        user: User = Depends(get_current_user),
        session: Session = Depends(get_db),
    ) -> UserProfile:
        updated = update_user_profile(
            session,
            user,
            full_name=body.full_name,
            address=body.address,
            city=body.city,
            diet=body.diet,
            allergens=body.allergens,
            default_budget=body.default_budget,
        )
        return UserProfile(**serialize_user(updated))

    # --- Eval Token Endpoint (exact contract) ---

    @app.post("/api/eval/token", response_model=EvalTokenResponse)
    def api_eval_token(
        body: EvalTokenRequest,
        session: Session = Depends(get_db),
    ) -> EvalTokenResponse:
        _user, token = create_eval_user_and_token(
            session,
            diet=body.diet,
            allergens=body.allergens,
            city=body.city,
            budget=body.budget,
        )
        return EvalTokenResponse(token=token)

    # --- Discovery (restaurants, menus, dishes) ---

    @app.get("/api/restaurants", response_model=SearchRestaurantsOutput)
    def api_search_restaurants(
        city: str | None = None,
        cuisine: str | None = None,
        query: str | None = None,
        diet: str | None = None,
        allergens: list[str] | None = Query(default=None),
        max_price: int | None = None,
        min_spice: int | None = None,
        max_spice: int | None = None,
        min_rating: float | None = None,
        max_eta_minutes: int | None = None,
        category: str | None = None,
        include_closed: bool = False,
        limit: int = Query(default=20, ge=1, le=120),
        session: Session = Depends(get_db),
    ) -> SearchRestaurantsOutput:
        res = search_restaurants(
            session,
            city=city,
            cuisine=cuisine,
            query=query,
            diet=diet,
            allergens=allergens,
            max_price=max_price,
            min_spice=min_spice,
            max_spice=max_spice,
            min_rating=min_rating,
            max_eta_minutes=max_eta_minutes,
            category=category,
            include_closed=include_closed,
            limit=limit,
        )
        return SearchRestaurantsOutput(**res)

    @app.get("/api/restaurants/{restaurant_id}/menu", response_model=MenuOutput)
    def api_get_menu(
        restaurant_id: str,
        diet: str | None = None,
        allergens: list[str] | None = Query(default=None),
        max_price: int | None = None,
        min_spice: int | None = None,
        max_spice: int | None = None,
        category: str | None = None,
        session: Session = Depends(get_db),
    ) -> MenuOutput:
        menu = get_safe_menu(
            session,
            restaurant_id,
            diet=diet,
            allergens=allergens,
            max_price=max_price,
            min_spice=min_spice,
            max_spice=max_spice,
            category=category,
        )
        if menu is None:
            raise HTTPException(status_code=404, detail=f"Restaurant '{restaurant_id}' not found.")
        return MenuOutput(**menu)

    @app.get("/api/dishes")
    def api_search_dishes(
        city: str | None = None,
        query: str | None = None,
        cuisine: str | None = None,
        diet: str | None = None,
        allergens: list[str] | None = Query(default=None),
        max_price: int | None = None,
        min_spice: int | None = None,
        max_spice: int | None = None,
        min_rating: float | None = None,
        max_eta_minutes: int | None = None,
        category: str | None = None,
        include_closed: bool = False,
        limit: int = Query(default=20, ge=1, le=200),
        session: Session = Depends(get_db),
    ) -> dict:
        return search_dishes(
            session,
            city=city,
            query=query,
            cuisine=cuisine,
            diet=diet,
            allergens=allergens,
            max_price=max_price,
            min_spice=min_spice,
            max_spice=max_spice,
            min_rating=min_rating,
            max_eta_minutes=max_eta_minutes,
            category=category,
            include_closed=include_closed,
            limit=limit,
        )

    # --- Cart (authenticated user only) ---

    @app.get("/api/cart", response_model=CartOut)
    def api_view_cart(
        user: User = Depends(get_current_user),
        session: Session = Depends(get_db),
    ) -> CartOut:
        return CartOut(**view_cart(session, user))

    @app.post("/api/cart/items", response_model=CartOut)
    def api_add_cart_item(
        body: AddToCartRequest,
        user: User = Depends(get_current_user),
        session: Session = Depends(get_db),
    ) -> CartOut:
        return CartOut(
            **add_to_cart(
                session,
                user,
                dish_id=body.dish_id,
                quantity=body.quantity,
                replace_quantity=body.replace_quantity,
                replace_dish_id=body.replace_dish_id,
                budget=body.budget,
                confirm_over_budget=body.confirm_over_budget,
            )
        )

    @app.patch("/api/cart/items/{dish_id}", response_model=CartOut)
    def api_update_cart_item(
        dish_id: str,
        body: UpdateCartItemRequest,
        user: User = Depends(get_current_user),
        session: Session = Depends(get_db),
    ) -> CartOut:
        return CartOut(
            **update_cart_item(
                session,
                user,
                dish_id=dish_id,
                quantity=body.quantity,
                budget=body.budget,
                confirm_over_budget=body.confirm_over_budget,
            )
        )

    @app.delete("/api/cart/items/{dish_id}", response_model=CartOut)
    def api_remove_cart_item(
        dish_id: str,
        user: User = Depends(get_current_user),
        session: Session = Depends(get_db),
    ) -> CartOut:
        return CartOut(**remove_cart_item(session, user, dish_id))

    @app.delete("/api/cart", response_model=CartOut)
    def api_clear_cart(
        user: User = Depends(get_current_user),
        session: Session = Depends(get_db),
    ) -> CartOut:
        return CartOut(**clear_cart(session, user))

    # --- Orders & Confirmation ---

    @app.post("/api/orders/preview", response_model=PreviewOrderOut)
    def api_preview_order(
        body: PreviewOrderRequest | None = None,
        user: User = Depends(get_current_user),
        session: Session = Depends(get_db),
    ) -> PreviewOrderOut:
        req = body or PreviewOrderRequest()
        return PreviewOrderOut(
            **preview_order(
                session,
                user,
                budget=req.budget,
                confirm_over_budget=req.confirm_over_budget,
                refresh_user=False,
            )
        )

    @app.post("/api/orders", response_model=OrderOut, status_code=201)
    def api_place_order(
        body: PlaceOrderRequest,
        user: User = Depends(get_current_user),
        session: Session = Depends(get_db),
    ) -> OrderOut:
        return OrderOut(
            **place_order(
                session,
                user,
                confirmation_id=body.confirmation_id,
                second_confirmation=body.second_confirmation,
                budget=body.budget,
                confirm_over_budget=body.confirm_over_budget,
                refresh_user=False,
            )
        )

    @app.get("/api/orders", response_model=list[OrderOut])
    def api_list_orders(
        user: User = Depends(get_current_user),
        session: Session = Depends(get_db),
    ) -> list[OrderOut]:
        return [OrderOut(**o) for o in list_orders(session, user)]

    @app.get("/api/orders/{order_id}", response_model=OrderOut)
    def api_track_order(
        order_id: str,
        user: User = Depends(get_current_user),
        session: Session = Depends(get_db),
    ) -> OrderOut:
        return OrderOut(**track_order(session, user, order_id))

    @app.post("/api/orders/{order_id}/cancel", response_model=OrderOut)
    def api_cancel_order(
        order_id: str,
        user: User = Depends(get_current_user),
        session: Session = Depends(get_db),
    ) -> OrderOut:
        return OrderOut(**cancel_order(session, user, order_id))

    # --- Genie Chat Agent (SSE streaming, uses the exact /mcp endpoint) ---

    @app.get("/api/chat/history")
    def api_chat_history(
        user: User = Depends(get_current_user),
        session: Session = Depends(get_db),
    ) -> dict:
        return get_chat_state(session, user.id)

    @app.post("/api/chat/reset")
    def api_chat_reset(
        user: User = Depends(get_current_user),
        session: Session = Depends(get_db),
    ) -> dict[str, bool]:
        reset_chat_session(session, user.id)
        return {"reset": True}

    @app.post("/api/chat/stream")
    async def api_chat_stream(
        body: ChatRequest,
        authorization: str | None = Header(default=None),
        user: User = Depends(get_current_user),
        session: Session = Depends(get_db),
    ) -> StreamingResponse:
        token = _extract_bearer_token(authorization)
        if body.reset:
            reset_chat_session(session, user.id)

        user_id = user.id
        mcp_client = MCPHttpClient(token, asgi_app=app)
        llm_adapter: LLMAdapter | None = getattr(app.state, "llm_override", None)

        async def _event_gen() -> AsyncIterator[str]:
            try:
                async for event in run_genie_turn_stream(
                    session_factory=session_factory,
                    user_id=user_id,
                    bearer_token=token,
                    user_message=body.message,
                    mcp_client=mcp_client,
                    llm=llm_adapter,
                ):
                    yield f"data: {json.dumps(event)}\n\n"
            except LLMError as exc:
                # Never leak raw provider JSON to the user UI.
                yield f"data: {json.dumps({'type': 'error', 'message': exc.user_message})}\n\n"
            except Exception:
                yield f"data: {json.dumps({'type': 'error', 'message': 'Something went wrong. Please try again in a moment.'})}\n\n"

        return StreamingResponse(
            _event_gen(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    # Mount stateless MCP Streamable HTTP app at root so `/mcp` works directly (no 307 redirect).
    app.mount("/", mcp_app)

    return app


app = create_app()
