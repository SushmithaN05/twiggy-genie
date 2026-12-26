"""Shared commerce service layer used by both REST endpoints and MCP tools.

All safety rules flow through `policy.py`. User identity always comes from the
authenticated `User` object resolved from the bearer token.
"""

from __future__ import annotations

import secrets
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session, joinedload

from app.config import CONFIRMATION_TTL_MINUTES
from app.eta import estimate_eta_minutes, get_cached_city_centroid
from app.models import (
    Cart,
    CartItem,
    ChatSession,
    Confirmation,
    Dish,
    Order,
    OrderItem,
    Restaurant,
    User,
)
from app.policy import (
    PolicyViolation,
    can_accept_orders,
    compute_allergens_hash,
    compute_cart_hash,
    derive_order_status,
    ensure_diet_allowed,
    ensure_no_allergens,
    ensure_restaurant_open,
    ensure_within_budget,
    requires_second_confirmation,
    resolve_budget,
    serialize_restaurant_safe,
)


class CommerceError(ValueError):
    """Structured error with HTTP status code for REST/MCP mapping."""

    def __init__(self, code: str, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


def _utc_now(now: datetime | None = None) -> datetime:
    if now is None:
        return datetime.now(timezone.utc)
    return now if now.tzinfo else now.replace(tzinfo=timezone.utc)


def _get_or_create_cart(session: Session, user_id: str) -> Cart:
    """Load cart + items + dishes + restaurants in ONE single JOIN query."""
    stmt = (
        select(Cart)
        .where(Cart.user_id == user_id)
        .options(joinedload(Cart.items).joinedload(CartItem.dish).joinedload(Dish.restaurant))
        .execution_options(populate_existing=True)
    )
    cart = session.scalars(stmt).unique().first()
    if cart is None:
        cart = Cart(user_id=user_id)
        session.add(cart)
        session.flush()
        # Brand new cart has no items; avoid a second round trip.
        cart.items = []
    return cart


def _validate_cart_items(
    items: list[CartItem],
    user: User,
    *,
    enforce_open_hours: bool | None = None,
    now: datetime | None = None,
) -> Restaurant:
    """Re-verify every item against live restaurant open state, user diet, and allergens."""
    if not items:
        raise CommerceError("empty_cart", "Your cart is empty.", status_code=400)

    restaurant_ids = {item.dish.restaurant_id for item in items}
    if len(restaurant_ids) > 1:
        raise CommerceError(
            "mixed_restaurants",
            "Cart can only contain items from one restaurant at a time.",
            status_code=400,
        )

    restaurant = items[0].dish.restaurant
    ensure_restaurant_open(
        restaurant.name,
        restaurant.is_open,
        restaurant.open_hours,
        now=now,
        enforce_open_hours=enforce_open_hours,
    )
    for item in items:
        ensure_diet_allowed(
            item.dish.name,
            user.diet,
            item.dish.veg_type,
            item.dish.jain_friendly,
        )
        ensure_no_allergens(
            item.dish.name,
            item.dish.allergens,
            user.allergens,
        )
    return restaurant


def _display_budget(session: Session, user: User) -> int:
    """Budget shown in the cart panel: the one stated in chat, else the profile's."""
    cs = session.get(ChatSession, user.id)
    if cs is not None and cs.active_budget is not None:
        return int(cs.active_budget)
    return int(user.default_budget)


def _build_cart_payload(
    session: Session,
    items: list[CartItem],
    user: User,
    *,
    enforce_open_hours: bool | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    if not items:
        return {
            "restaurant": None,
            "items": [],
            "item_count": 0,
            "total_amount": 0,
            "eta_minutes": None,
            "delivery_address": user.address,
            "effective_budget": _display_budget(session, user),
            "requires_second_confirm": False,
        }

    restaurant = items[0].dish.restaurant
    user_lat, user_lng = get_cached_city_centroid(session, restaurant.city)
    accepting, closed_reason = can_accept_orders(
        restaurant.is_open,
        restaurant.open_hours,
        now=now,
        enforce_open_hours=enforce_open_hours,
    )
    prep_list = [item.dish.prep_minutes for item in items]
    eta_minutes = estimate_eta_minutes(
        prep_list, restaurant.lat, restaurant.lng, user_lat, user_lng
    )
    items_payload = []
    total_amount = 0
    item_count = 0
    for item in sorted(items, key=lambda x: x.dish_id):
        line_total = int(item.dish.price) * int(item.quantity)
        total_amount += line_total
        item_count += int(item.quantity)
        items_payload.append(
            {
                "dish_id": item.dish.id,
                "name": item.dish.name,
                "variant": item.dish.variant,
                "veg_type": item.dish.veg_type,
                "jain_friendly": bool(item.dish.jain_friendly),
                "spice_level": int(item.dish.spice_level),
                "allergens": list(item.dish.allergens or []),
                "unit_price": int(item.dish.price),
                "quantity": int(item.quantity),
                "line_total": line_total,
                "prep_minutes": int(item.dish.prep_minutes),
            }
        )

    return {
        "restaurant": serialize_restaurant_safe(
            restaurant,
            eta_minutes=eta_minutes,
            accepting_orders=accepting,
            closed_reason=closed_reason,
        ),
        "items": items_payload,
        "item_count": item_count,
        "total_amount": total_amount,
        "eta_minutes": eta_minutes,
        "delivery_address": user.address,
        "effective_budget": _display_budget(session, user),
        "requires_second_confirm": requires_second_confirmation(total_amount),
    }


def view_cart(
    session: Session,
    user: User,
    *,
    enforce_open_hours: bool | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    cart = _get_or_create_cart(session, user.id)
    return _build_cart_payload(
        session, list(cart.items), user, enforce_open_hours=enforce_open_hours, now=now
    )


def _invalidate_pending_confirmations(session: Session, user_id: str, now: datetime) -> None:
    """Revoke all unused DB confirmations AND clear the ChatSession preview box on cart change."""
    session.execute(
        update(Confirmation)
        .where(
            Confirmation.user_id == user_id,
            Confirmation.used_at.is_(None),
            Confirmation.expires_at > now,
        )
        .values(expires_at=now)
    )
    session.execute(
        update(ChatSession)
        .where(ChatSession.user_id == user_id)
        .values(
            pending_confirmation_id=None,
            pending_total=None,
            pending_requires_second=False,
            yes_count=0,
            updated_at=now,
        )
    )


def add_to_cart(
    session: Session,
    user: User,
    *,
    dish_id: str,
    quantity: int = 1,
    replace_quantity: bool = False,
    replace_dish_id: str | None = None,
    budget: int | None = None,
    confirm_over_budget: bool = False,
    enforce_open_hours: bool | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    if quantity <= 0:
        raise CommerceError("invalid_quantity", "Quantity must be at least 1.", status_code=400)

    target_dish_id = dish_id.strip().upper()
    swap_out_id = replace_dish_id.strip().upper() if replace_dish_id and replace_dish_id.strip() else None

    dish = session.scalars(
        select(Dish)
        .where(Dish.id == target_dish_id)
        .options(joinedload(Dish.restaurant))
    ).first()
    if dish is None:
        raise CommerceError("dish_not_found", f"Dish '{dish_id}' not found.", status_code=404)

    restaurant = dish.restaurant
    # Enforce ALL safety checks in backend code BEFORE mutating the cart.
    ensure_restaurant_open(
        restaurant.name,
        restaurant.is_open,
        restaurant.open_hours,
        now=now,
        enforce_open_hours=enforce_open_hours,
    )
    ensure_diet_allowed(dish.name, user.diet, dish.veg_type, dish.jain_friendly)
    ensure_no_allergens(dish.name, dish.allergens, user.allergens)

    cart = _get_or_create_cart(session, user.id)
    existing_items = list(cart.items)

    swap_out_item = None
    remaining_items = existing_items
    if swap_out_id:
        swap_out_item = next((i for i in existing_items if i.dish_id == swap_out_id), None)
        if swap_out_item is None:
            raise CommerceError(
                "item_not_in_cart",
                f"Cannot swap: dish '{replace_dish_id}' is not in your cart.",
                status_code=404,
            )
        remaining_items = [i for i in existing_items if i.dish_id != swap_out_id]

    existing_rest_ids = {item.dish.restaurant_id for item in remaining_items}
    if existing_rest_ids and dish.restaurant_id not in existing_rest_ids:
        current_rest = remaining_items[0].dish.restaurant.name
        raise CommerceError(
            "mixed_restaurants",
            (
                f"Your cart currently has items from {current_rest}. "
                "Clear your cart before adding from a different restaurant."
            ),
            status_code=409,
        )

    existing_item = next((i for i in remaining_items if i.dish_id == dish.id), None)
    if existing_item is not None:
        new_qty = int(quantity) if replace_quantity else existing_item.quantity + int(quantity)
        projected_total = sum(
            int(i.dish.price) * (new_qty if i.dish_id == dish.id else int(i.quantity))
            for i in remaining_items
        )
    else:
        new_qty = int(quantity)
        projected_total = sum(int(i.dish.price) * int(i.quantity) for i in remaining_items) + (
            int(dish.price) * new_qty
        )

    # Check budget BEFORE mutating the cart so an over-budget add/swap leaves the cart unchanged.
    if not confirm_over_budget:
        ensure_within_budget(
            projected_total,
            request_budget=budget,
            profile_budget=user.default_budget,
        )

    if swap_out_item is not None and swap_out_item.dish_id != dish.id:
        session.delete(swap_out_item)

    if existing_item is not None:
        existing_item.quantity = new_qty
        updated_items = remaining_items
    elif swap_out_item is not None and swap_out_item.dish_id == dish.id:
        swap_out_item.quantity = new_qty
        updated_items = existing_items
    else:
        new_item = CartItem(cart_id=cart.id, dish_id=dish.id, quantity=new_qty)
        new_item.dish = dish
        session.add(new_item)
        updated_items = remaining_items + [new_item]

    current_time = _utc_now(now)
    cart.updated_at = current_time
    _invalidate_pending_confirmations(session, user.id, current_time)
    # Build response payload before commit so we reuse loaded ORM attributes (0 extra RTTs).
    payload = _build_cart_payload(
        session, updated_items, user, enforce_open_hours=enforce_open_hours, now=current_time
    )
    session.commit()
    return payload


def update_cart_item(
    session: Session,
    user: User,
    *,
    dish_id: str,
    quantity: int,
    budget: int | None = None,
    confirm_over_budget: bool = False,
    enforce_open_hours: bool | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    cart = _get_or_create_cart(session, user.id)
    target_id = dish_id.strip().upper()
    existing_items = list(cart.items)
    item = next((i for i in existing_items if i.dish_id == target_id), None)
    if item is None:
        raise CommerceError(
            "item_not_in_cart", f"Dish '{dish_id}' is not in your cart.", status_code=404
        )
    if quantity <= 0:
        session.delete(item)
        updated_items = [i for i in existing_items if i.dish_id != target_id]
    else:
        ensure_restaurant_open(
            item.dish.restaurant.name,
            item.dish.restaurant.is_open,
            item.dish.restaurant.open_hours,
            now=now,
            enforce_open_hours=enforce_open_hours,
        )
        ensure_diet_allowed(
            item.dish.name, user.diet, item.dish.veg_type, item.dish.jain_friendly
        )
        ensure_no_allergens(item.dish.name, item.dish.allergens, user.allergens)
        projected_total = sum(
            int(i.dish.price) * (int(quantity) if i.dish_id == target_id else int(i.quantity))
            for i in existing_items
        )
        if not confirm_over_budget:
            ensure_within_budget(
                projected_total,
                request_budget=budget,
                profile_budget=user.default_budget,
            )
        item.quantity = int(quantity)
        updated_items = existing_items

    current_time = _utc_now(now)
    cart.updated_at = current_time
    _invalidate_pending_confirmations(session, user.id, current_time)
    payload = _build_cart_payload(
        session, updated_items, user, enforce_open_hours=enforce_open_hours, now=current_time
    )
    session.commit()
    return payload


def remove_cart_item(session: Session, user: User, dish_id: str) -> dict[str, Any]:
    return update_cart_item(session, user, dish_id=dish_id, quantity=0)


def clear_cart(session: Session, user: User) -> dict[str, Any]:
    cart = _get_or_create_cart(session, user.id)
    if cart.items:
        session.execute(delete(CartItem).where(CartItem.cart_id == cart.id))
    current_time = _utc_now()
    cart.updated_at = current_time
    _invalidate_pending_confirmations(session, user.id, current_time)
    payload = _build_cart_payload(session, [], user)
    session.commit()
    return payload


def _snapshot_from_items(items: list[CartItem], user: User) -> tuple[str, str, int]:
    tuples = [(i.dish_id, int(i.quantity), int(i.dish.price)) for i in items]
    total = sum(qty * price for _, qty, price in tuples)
    cart_hash = compute_cart_hash(tuples)
    allergens_hash = compute_allergens_hash(user.allergens)
    return cart_hash, allergens_hash, total


def preview_order(
    session: Session,
    user: User,
    *,
    budget: int | None = None,
    confirm_over_budget: bool = False,
    refresh_user: bool = True,
    enforce_open_hours: bool | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Validate cart, generate single-use 5-min confirmation_id tied to user, cart, total, address & allergens."""
    current_time = _utc_now(now)
    if refresh_user:
        session.refresh(user)
    cart = _get_or_create_cart(session, user.id)
    items = list(cart.items)
    _validate_cart_items(items, user, enforce_open_hours=enforce_open_hours, now=current_time)

    cart_payload = _build_cart_payload(
        session, items, user, enforce_open_hours=enforce_open_hours, now=current_time
    )
    cart_hash, allergens_hash, total_amount = _snapshot_from_items(items, user)

    effective_budget = resolve_budget(budget, user.default_budget)
    if not confirm_over_budget:
        ensure_within_budget(total_amount, request_budget=budget, profile_budget=user.default_budget)

    needs_second = requires_second_confirmation(total_amount)
    confirmation_id = secrets.token_urlsafe(32)
    expires_at = current_time + timedelta(minutes=CONFIRMATION_TTL_MINUTES)

    confirmation = Confirmation(
        id=confirmation_id,
        user_id=user.id,
        cart_hash=cart_hash,
        allergens_hash=allergens_hash,
        total_amount=total_amount,
        delivery_address=user.address,
        requires_second_confirm=needs_second,
        created_at=current_time,
        expires_at=expires_at,
        used_at=None,
    )
    session.add(confirmation)
    session.commit()

    return {
        "confirmation_id": confirmation_id,
        "expires_at": expires_at.isoformat(),
        "valid_for_seconds": CONFIRMATION_TTL_MINUTES * 60,
        "restaurant": cart_payload["restaurant"],
        "items": cart_payload["items"],
        "total_amount": total_amount,
        "delivery_address": user.address,
        "eta_minutes": cart_payload["eta_minutes"],
        "effective_budget": effective_budget,
        "requires_second_confirm": needs_second,
        "message": (
            "Order total exceeds ₹2,000. Explicit second confirmation is required before placing."
            if needs_second
            else "Review the preview above and confirm to place your order."
        ),
    }


def place_order(
    session: Session,
    user: User,
    *,
    confirmation_id: str,
    second_confirmation: bool = False,
    budget: int | None = None,
    confirm_over_budget: bool = False,
    refresh_user: bool = True,
    enforce_open_hours: bool | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Atomically consume confirmation_id and place the order in one DB transaction."""
    cid = (confirmation_id or "").strip()
    if not cid:
        raise PolicyViolation(
            code="missing_confirmation",
            message="A valid confirmation_id from preview_order is required to place an order.",
        )

    current_time = _utc_now(now)
    # Re-read live user profile (allergens, diet, address, budget) inside the transaction
    # unless the caller just queried the user in this exact same transaction.
    if refresh_user:
        session.refresh(user)
    cart = _get_or_create_cart(session, user.id)
    items = list(cart.items)
    restaurant = _validate_cart_items(
        items, user, enforce_open_hours=enforce_open_hours, now=current_time
    )

    cart_hash, allergens_hash, total_amount = _snapshot_from_items(items, user)

    if not confirm_over_budget:
        ensure_within_budget(total_amount, request_budget=budget, profile_budget=user.default_budget)

    # Reject before consuming confirmation_id if > ₹2,000 without second_confirmation.
    if requires_second_confirmation(total_amount) and not second_confirmation:
        raise PolicyViolation(
            code="second_confirmation_required",
            message=(
                f"Order total ₹{total_amount} exceeds ₹2,000. "
                "A second explicit confirmation (second_confirmation=true) is required."
            ),
        )

    # Atomic single-use consume: on Postgres the row-level UPDATE lock guarantees
    # two simultaneous requests with the same confirmation_id can NEVER both succeed.
    consume_stmt = (
        update(Confirmation)
        .where(
            Confirmation.id == cid,
            Confirmation.user_id == user.id,
            Confirmation.used_at.is_(None),
            Confirmation.expires_at > current_time,
            Confirmation.cart_hash == cart_hash,
            Confirmation.allergens_hash == allergens_hash,
            Confirmation.total_amount == total_amount,
            Confirmation.delivery_address == user.address,
        )
        .values(used_at=current_time)
    )
    result = session.execute(consume_stmt)
    if result.rowcount != 1:
        session.rollback()
        existing = session.get(Confirmation, cid)
        if existing is None or existing.user_id != user.id:
            raise PolicyViolation(
                code="confirmation_invalid",
                message="Invalid confirmation_id. Call preview_order first.",
            )
        if existing.used_at is not None:
            raise PolicyViolation(
                code="confirmation_used",
                message="This confirmation_id has already been used.",
            )
        if existing.allergens_hash != allergens_hash:
            raise PolicyViolation(
                code="allergens_changed",
                message=(
                    "Your profile allergens changed after preview_order. "
                    "Call preview_order again to re-verify safety."
                ),
            )
        if existing.delivery_address != user.address:
            raise PolicyViolation(
                code="address_changed",
                message="Your delivery address changed after preview_order. Call preview_order again.",
            )
        if existing.cart_hash != cart_hash:
            raise PolicyViolation(
                code="cart_changed",
                message="Your cart changed after preview_order. Call preview_order again.",
            )
        exp = existing.expires_at
        if exp.tzinfo is None:
            exp = exp.replace(tzinfo=timezone.utc)
        if exp <= current_time:
            raise PolicyViolation(
                code="confirmation_expired",
                message="This confirmation_id has expired or was invalidated by a cart change. Call preview_order again.",
            )
        raise PolicyViolation(
            code="cart_changed",
            message="Your cart changed after preview_order. Call preview_order again.",
        )

    user_lat, user_lng = get_cached_city_centroid(session, restaurant.city)
    eta_minutes = estimate_eta_minutes(
        [i.dish.prep_minutes for i in items],
        restaurant.lat,
        restaurant.lng,
        user_lat,
        user_lng,
    )

    order = Order(
        user_id=user.id,
        restaurant_id=restaurant.id,
        delivery_address=user.address,
        total_amount=total_amount,
        eta_minutes=eta_minutes,
        status="PLACED",
        placed_at=current_time,
        cancelled_at=None,
    )
    session.add(order)
    session.flush()

    order_items_payload = []
    for item in sorted(items, key=lambda x: x.dish_id):
        oi = OrderItem(
            order_id=order.id,
            dish_id=item.dish.id,
            dish_name=item.dish.name,
            unit_price=int(item.dish.price),
            quantity=int(item.quantity),
        )
        session.add(oi)
        order_items_payload.append(
            {
                "dish_id": oi.dish_id,
                "name": oi.dish_name,
                "unit_price": oi.unit_price,
                "quantity": oi.quantity,
                "line_total": oi.unit_price * oi.quantity,
            }
        )

    session.execute(delete(CartItem).where(CartItem.cart_id == cart.id))
    cart.updated_at = current_time
    response = {
        "order_id": order.id,
        "restaurant_id": restaurant.id,
        "restaurant_name": restaurant.name,
        "status": derive_order_status(order.placed_at, order.cancelled_at, now=current_time),
        "total_amount": int(order.total_amount),
        "delivery_address": order.delivery_address,
        "eta_minutes": int(order.eta_minutes),
        "placed_at": order.placed_at.isoformat(),
        "items": order_items_payload,
    }
    session.commit()
    return response


def _serialize_order(order: Order, *, now: datetime | None = None) -> dict[str, Any]:
    live_status = derive_order_status(order.placed_at, order.cancelled_at, now=now)
    restaurant_name = order.restaurant.name if order.restaurant is not None else order.restaurant_id
    return {
        "order_id": order.id,
        "restaurant_id": order.restaurant_id,
        "restaurant_name": restaurant_name,
        "status": live_status,
        "total_amount": int(order.total_amount),
        "delivery_address": order.delivery_address,
        "eta_minutes": int(order.eta_minutes),
        "placed_at": order.placed_at.isoformat(),
        "cancelled_at": order.cancelled_at.isoformat() if order.cancelled_at else None,
        "items": [
            {
                "dish_id": oi.dish_id,
                "name": oi.dish_name,
                "unit_price": int(oi.unit_price),
                "quantity": int(oi.quantity),
                "line_total": int(oi.unit_price) * int(oi.quantity),
            }
            for oi in sorted(order.items, key=lambda x: x.dish_id)
        ],
    }


def list_orders(
    session: Session, user: User, *, now: datetime | None = None
) -> list[dict[str, Any]]:
    stmt = (
        select(Order)
        .where(Order.user_id == user.id)
        .options(joinedload(Order.items), joinedload(Order.restaurant))
        .order_by(Order.placed_at.desc())
    )
    orders = session.scalars(stmt).unique().all()
    return [_serialize_order(o, now=now) for o in orders]


def track_order(
    session: Session, user: User, order_id: str, *, now: datetime | None = None
) -> dict[str, Any]:
    stmt = (
        select(Order)
        .where(Order.id == order_id.strip(), Order.user_id == user.id)
        .options(joinedload(Order.items), joinedload(Order.restaurant))
    )
    order = session.scalars(stmt).unique().first()
    if order is None:
        raise CommerceError("order_not_found", "Order not found.", status_code=404)
    return _serialize_order(order, now=now)


def cancel_order(
    session: Session, user: User, order_id: str, *, now: datetime | None = None
) -> dict[str, Any]:
    current_time = _utc_now(now)
    stmt = (
        select(Order)
        .where(Order.id == order_id.strip(), Order.user_id == user.id)
        .options(joinedload(Order.items), joinedload(Order.restaurant))
    )
    order = session.scalars(stmt).unique().first()
    if order is None:
        raise CommerceError("order_not_found", "Order not found.", status_code=404)

    live_status = derive_order_status(order.placed_at, order.cancelled_at, now=current_time)
    if live_status == "CANCELLED":
        raise CommerceError("already_cancelled", "Order is already cancelled.", status_code=409)
    if live_status == "DELIVERED":
        raise CommerceError(
            "already_delivered", "Delivered orders cannot be cancelled.", status_code=409
        )

    order.cancelled_at = current_time
    order.status = "CANCELLED"
    payload = _serialize_order(order, now=current_time)
    session.commit()
    return payload
