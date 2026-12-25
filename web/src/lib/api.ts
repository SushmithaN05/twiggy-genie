export const API_URL = (
  process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000"
).replace(/\/+$/, "");

export interface UserProfile {
  id: string;
  email: string;
  full_name: string;
  address: string;
  city: string;
  diet: "veg" | "jain" | "eggetarian" | "nonveg";
  allergens: string[];
  default_budget: number;
}

export interface CartItem {
  dish_id: string;
  name: string;
  variant: string | null;
  veg_type: string;
  jain_friendly: boolean;
  spice_level: number;
  allergens: string[];
  unit_price: number;
  quantity: number;
  line_total: number;
  prep_minutes: number;
}

export interface Cart {
  restaurant: {
    id: string;
    name: string;
    city: string;
    cuisine: string;
    rating: number;
    eta_minutes?: number | null;
    is_open: boolean;
  } | null;
  items: CartItem[];
  item_count: number;
  total_amount: number;
  eta_minutes: number | null;
  delivery_address: string;
  effective_budget: number;
  requires_second_confirm: boolean;
}

export interface ToolCallLog {
  name: string;
  arguments: Record<string, unknown>;
  result?: Record<string, unknown>;
  is_error?: boolean;
  blocked_by_gate?: boolean;
  latency_ms?: number;
}

export interface ConfirmState {
  pending_confirmation_id: string | null;
  pending_total: number | null;
  pending_requires_second: boolean;
  yes_count: number;
}

export interface ChatMessage {
  role: "user" | "assistant";
  content: string;
  tool_calls?: ToolCallLog[];
}

export type StreamEvent =
  | { type: "tool_call"; name: string; arguments: Record<string, unknown> }
  | ({ type: "tool_result" } & ToolCallLog)
  | { type: "token"; text: string }
  | { type: "cart"; cart: Cart }
  | ({ type: "confirm_state" } & ConfirmState)
  | { type: "error"; message: string }
  | {
      type: "done";
      reply: string;
      tool_calls: ToolCallLog[];
      confirm_state: ConfirmState;
      usage?: { input_tokens: number; output_tokens: number; cost_usd: number };
      latency_ms?: number;
    };

async function apiFetch<T>(
  path: string,
  options: RequestInit = {},
  token?: string | null
): Promise<T> {
  const headers: Record<string, string> = {
    "Content-Type": "application/json",
    ...(options.headers as Record<string, string>),
  };
  if (token) {
    headers["Authorization"] = `Bearer ${token}`;
  }
  const resp = await fetch(`${API_URL}${path}`, { ...options, headers });
  if (!resp.ok) {
    let msg = `HTTP ${resp.status}`;
    try {
      const data = await resp.json();
      msg = data.detail || data.error || msg;
    } catch {
      // ignore parse failure
    }
    throw new Error(msg);
  }
  return resp.json();
}

export function signup(payload: {
  email: string;
  password: string;
  full_name: string;
  address: string;
  city: string;
  diet: string;
  allergens: string[];
  default_budget: number;
}) {
  return apiFetch<{ token: string; user: UserProfile }>("/api/auth/signup", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function login(email: string, password: string) {
  return apiFetch<{ token: string; user: UserProfile }>("/api/auth/login", {
    method: "POST",
    body: JSON.stringify({ email, password }),
  });
}

export function createDemoToken(payload: {
  diet: string;
  allergens: string[];
  city: string;
  budget: number;
}) {
  return apiFetch<{ token: string }>("/api/eval/token", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function getProfile(token: string) {
  return apiFetch<UserProfile>("/api/profile", {}, token);
}

export function updateProfile(
  token: string,
  payload: Partial<Pick<UserProfile, "full_name" | "address" | "city" | "diet" | "allergens" | "default_budget">>
) {
  return apiFetch<UserProfile>(
    "/api/profile",
    { method: "PATCH", body: JSON.stringify(payload) },
    token
  );
}

export function getCart(token: string) {
  return apiFetch<Cart>("/api/cart", {}, token);
}

export function removeCartItem(token: string, dishId: string) {
  return apiFetch<Cart>(`/api/cart/items/${dishId}`, { method: "DELETE" }, token);
}

export function clearCart(token: string) {
  return apiFetch<Cart>("/api/cart", { method: "DELETE" }, token);
}

export function getChatHistory(token: string) {
  return apiFetch<{ messages: ChatMessage[]; confirm_state: ConfirmState }>(
    "/api/chat/history",
    {},
    token
  );
}

export function resetChat(token: string) {
  return apiFetch<{ reset: boolean }>("/api/chat/reset", { method: "POST" }, token);
}

export async function streamChat(
  token: string,
  message: string,
  onEvent: (event: StreamEvent) => void
): Promise<void> {
  const resp = await fetch(`${API_URL}/api/chat/stream`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      Authorization: `Bearer ${token}`,
    },
    body: JSON.stringify({ message }),
  });
  if (!resp.ok || !resp.body) {
    let msg = `Chat error (HTTP ${resp.status})`;
    try {
      const data = await resp.json();
      msg = data.detail || msg;
    } catch {
      // ignore
    }
    throw new Error(msg);
  }

  const reader = resp.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";

  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    const parts = buffer.split("\n\n");
    buffer = parts.pop() || "";
    for (const part of parts) {
      const line = part
        .split("\n")
        .find((l) => l.startsWith("data: "));
      if (!line) continue;
      try {
        const evt = JSON.parse(line.slice(6)) as StreamEvent;
        onEvent(evt);
      } catch {
        // skip malformed chunk
      }
    }
  }
}
