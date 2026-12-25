export const CUISINE_IMAGES: Record<string, string> = {
  biryani: "/images/cuisine-biryani.svg",
  chinese: "/images/cuisine-chinese.jpg",
  desserts: "/images/cuisine-desserts.svg",
  healthy: "/images/cuisine-healthy.svg",
  "north indian": "/images/cuisine-north-indian.jpg",
  seafood: "/images/cuisine-seafood.jpg",
  "south indian": "/images/cuisine-south-indian.jpg",
  "street food": "/images/cuisine-street-food.svg",
};

export function getCuisineImage(cuisine?: string | null): string {
  if (!cuisine) return "/images/hero-indian-food.jpg";
  const key = cuisine.trim().toLowerCase();
  if (CUISINE_IMAGES[key]) return CUISINE_IMAGES[key];
  if (key.includes("biryani")) return CUISINE_IMAGES.biryani;
  if (key.includes("south")) return CUISINE_IMAGES["south indian"];
  if (key.includes("north")) return CUISINE_IMAGES["north indian"];
  if (key.includes("chin") || key.includes("noodle")) return CUISINE_IMAGES.chinese;
  if (key.includes("dessert") || key.includes("sweet")) return CUISINE_IMAGES.desserts;
  if (key.includes("health") || key.includes("salad")) return CUISINE_IMAGES.healthy;
  if (key.includes("sea") || key.includes("fish") || key.includes("prawn")) return CUISINE_IMAGES.seafood;
  if (key.includes("street") || key.includes("chaat")) return CUISINE_IMAGES["street food"];
  return "/images/hero-indian-food.jpg";
}

export const TOOL_LABELS: Record<string, string> = {
  search_restaurants: "Searching restaurants",
  get_menu: "Reading menu",
  add_to_cart: "Updating cart",
  view_cart: "Checking cart",
  preview_order: "Preparing preview",
  place_order: "Placing order",
  track_order: "Tracking order",
  cancel_order: "Cancelling order",
};

export function getToolLabel(toolName: string): string {
  return TOOL_LABELS[toolName] || toolName.replace(/_/g, " ");
}

export interface RestaurantPreviewCard {
  id: string;
  name: string;
  cuisine: string;
  city?: string;
  rating?: number;
  eta_minutes?: number | null;
}

/** Extract restaurant cards from search_restaurants tool results for rich visual display. */
export function extractRestaurantsFromToolCalls(
  calls?: Array<{ name: string; result?: Record<string, unknown>; is_error?: boolean }>
): RestaurantPreviewCard[] {
  if (!calls) return [];
  const seen = new Set<string>();
  const cards: RestaurantPreviewCard[] = [];
  for (const tc of calls) {
    if (tc.name !== "search_restaurants" || tc.is_error || !tc.result) continue;
    const rows = tc.result.results;
    if (!Array.isArray(rows)) continue;
    for (const r of rows) {
      if (!r || typeof r !== "object") continue;
      const obj = r as Record<string, unknown>;
      const id = String(obj.id || "");
      const name = String(obj.name || "");
      if (!id || !name || seen.has(id)) continue;
      seen.add(id);
      cards.push({
        id,
        name,
        cuisine: String(obj.cuisine || ""),
        city: obj.city ? String(obj.city) : undefined,
        rating: typeof obj.rating === "number" ? obj.rating : undefined,
        eta_minutes: typeof obj.eta_minutes === "number" ? obj.eta_minutes : null,
      });
      if (cards.length >= 4) return cards;
    }
  }
  return cards;
}
