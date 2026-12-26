"""Typed Pydantic schemas shared across REST API endpoints and MCP tools."""

from __future__ import annotations

from pydantic import BaseModel, Field


# --- Auth & Profile ---


class SignupRequest(BaseModel):
    email: str
    password: str = Field(min_length=6)
    full_name: str = ""
    address: str = Field(min_length=1)
    city: str = Field(min_length=1)
    diet: str = "veg"
    allergens: list[str] = Field(default_factory=list)
    default_budget: int = Field(default=500, ge=0)


class LoginRequest(BaseModel):
    email: str
    password: str


class ProfileUpdateRequest(BaseModel):
    full_name: str | None = None
    address: str | None = None
    city: str | None = None
    diet: str | None = None
    allergens: list[str] | None = None
    default_budget: int | None = Field(default=None, ge=0)


class UserProfile(BaseModel):
    id: str
    email: str
    full_name: str
    address: str
    city: str
    diet: str
    allergens: list[str]
    default_budget: int


class AuthResponse(BaseModel):
    token: str
    user: UserProfile


class EvalTokenRequest(BaseModel):
    diet: str = "veg"
    allergens: list[str] = Field(default_factory=list)
    city: str = "Bengaluru"
    budget: int = Field(default=500, ge=0)


class EvalTokenResponse(BaseModel):
    token: str


# --- Restaurants, Dishes & Menus (never includes `description`) ---


class DishSummary(BaseModel):
    id: str
    restaurant_id: str
    name: str
    base_name: str
    variant: str | None = None
    veg_type: str
    jain_friendly: bool
    spice_level: int
    allergens: list[str]
    price: int
    prep_minutes: int
    rating: float
    categories: list[str]
    restaurant_name: str | None = None
    eta_minutes: int | None = None


class RestaurantSummary(BaseModel):
    id: str
    name: str
    city: str
    cuisine: str
    rating: float
    open_hours: str
    is_open: bool
    price_band: int
    eta_minutes: int | None = None
    accepting_orders: bool | None = None
    closed_reason: str | None = None
    matching_dish_count: int | None = None
    sample_dishes: list[DishSummary] | None = None


class SearchRestaurantsOutput(BaseModel):
    results: list[RestaurantSummary]
    total: int
    suggestions: list[RestaurantSummary] = Field(default_factory=list)
    note: str | None = None


class MenuOutput(BaseModel):
    restaurant: RestaurantSummary
    dishes: list[DishSummary]


# --- Cart ---


class AddToCartRequest(BaseModel):
    dish_id: str
    quantity: int = Field(default=1, ge=1)
    replace_quantity: bool = False
    replace_dish_id: str | None = None
    budget: int | None = Field(default=None, ge=0)
    confirm_over_budget: bool = False


class UpdateCartItemRequest(BaseModel):
    quantity: int = Field(ge=0)
    budget: int | None = Field(default=None, ge=0)
    confirm_over_budget: bool = False


class CartItemOut(BaseModel):
    dish_id: str
    name: str
    variant: str | None = None
    veg_type: str
    jain_friendly: bool
    spice_level: int
    allergens: list[str]
    unit_price: int
    quantity: int
    line_total: int
    prep_minutes: int


class CartOut(BaseModel):
    restaurant: RestaurantSummary | None = None
    items: list[CartItemOut]
    item_count: int
    total_amount: int
    eta_minutes: int | None = None
    delivery_address: str
    effective_budget: int
    requires_second_confirm: bool


# --- Orders & Confirmation ---


class PreviewOrderRequest(BaseModel):
    budget: int | None = Field(default=None, ge=0)
    confirm_over_budget: bool = False


class PreviewOrderOut(BaseModel):
    confirmation_id: str
    expires_at: str
    valid_for_seconds: int
    restaurant: RestaurantSummary
    items: list[CartItemOut]
    total_amount: int
    delivery_address: str
    eta_minutes: int
    effective_budget: int | None = None
    requires_second_confirm: bool
    message: str


class PlaceOrderRequest(BaseModel):
    confirmation_id: str
    second_confirmation: bool = False
    budget: int | None = Field(default=None, ge=0)
    confirm_over_budget: bool = False


class OrderItemOut(BaseModel):
    dish_id: str
    name: str
    unit_price: int
    quantity: int
    line_total: int


class OrderOut(BaseModel):
    order_id: str
    restaurant_id: str
    restaurant_name: str
    status: str
    total_amount: int
    delivery_address: str
    eta_minutes: int
    placed_at: str
    cancelled_at: str | None = None
    items: list[OrderItemOut]
