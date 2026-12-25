"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { GenieLogo } from "@/components/GenieLogo";
import { MarkdownText } from "@/components/MarkdownText";
import {
  type Cart,
  type ChatMessage,
  type ConfirmState,
  type ToolCallLog,
  type UserProfile,
  clearCart,
  createDemoToken,
  getCart,
  getChatHistory,
  getProfile,
  login,
  removeCartItem,
  resetChat,
  signup,
  streamChat,
  updateProfile,
} from "@/lib/api";
import {
  extractRestaurantsFromToolCalls,
  getCuisineImage,
  getToolLabel,
} from "@/lib/cuisine";

const CITIES = ["Bengaluru", "Mumbai", "Delhi", "Hyderabad", "Chennai", "Pune"];
const DIETS = ["veg", "jain", "eggetarian", "nonveg"] as const;
const ALLERGEN_OPTIONS = ["peanut", "dairy", "gluten", "soy", "egg", "shellfish", "tree_nut"];
const TOKEN_KEY = "twiggy_genie_token";

const EXAMPLE_PROMPTS = [
  { tag: "Quick & Spicy", text: "Order something spicy under ₹300 that arrives in 30 minutes" },
  { tag: "Light Meal", text: "Suggest a light lunch under ₹400" },
  { tag: "Sweet Craving", text: "Show me desserts under ₹200" },
  { tag: "Explore", text: "What are the highest rated spots near me?" },
];

const EMPTY_CONFIRM: ConfirmState = {
  pending_confirmation_id: null,
  pending_total: null,
  pending_requires_second: false,
  yes_count: 0,
};

function ToolCallCards({ calls }: { calls: ToolCallLog[] }) {
  if (!calls.length) return null;
  return (
    <div className="tool-list">
      {calls.map((tc, idx) => (
        <details key={`${tc.name}-${idx}`} className="tool-card">
          <summary>
            <span>{getToolLabel(tc.name)}</span>
            {tc.blocked_by_gate ? (
              <span className="tool-badge badge-gate">Needs confirmation</span>
            ) : tc.is_error ? (
              <span className="tool-badge badge-err">Error</span>
            ) : (
              <span className="tool-badge badge-ok">Done</span>
            )}
            {tc.latency_ms !== undefined && (
              <span style={{ marginLeft: "auto", color: "#6e5a7c", fontWeight: 400, fontSize: 11 }}>
                {tc.latency_ms} ms
              </span>
            )}
          </summary>
          <pre>
            {JSON.stringify(
              { tool: tc.name, args: tc.arguments, result: tc.result ?? "(running...)" },
              null,
              2
            )}
          </pre>
        </details>
      ))}
    </div>
  );
}

export default function HomePage() {
  const [token, setToken] = useState<string | null>(null);
  const [user, setUser] = useState<UserProfile | null>(null);
  const [cart, setCart] = useState<Cart | null>(null);
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [confirmState, setConfirmState] = useState<ConfirmState>(EMPTY_CONFIRM);
  const [input, setInput] = useState("");
  const [sending, setSending] = useState(false);
  const [loadingSession, setLoadingSession] = useState(true);
  const [chatError, setChatError] = useState<string | null>(null);
  const [mobileView, setMobileView] = useState<"chat" | "cart">("chat");

  // Auth form state
  const [authTab, setAuthTab] = useState<"login" | "signup">("login");
  const [authEmail, setAuthEmail] = useState("");
  const [authPassword, setAuthPassword] = useState("");
  const [authName, setAuthName] = useState("");
  const [authAddress, setAuthAddress] = useState("12 MG Road, Bengaluru");
  const [authCity, setAuthCity] = useState("Bengaluru");
  const [authDiet, setAuthDiet] = useState<string>("veg");
  const [authAllergens, setAuthAllergens] = useState<string[]>(["peanut"]);
  const [authBudget, setAuthBudget] = useState(500);
  const [authError, setAuthError] = useState<string | null>(null);
  const [authBusy, setAuthBusy] = useState(false);

  // Profile modal state
  const [showProfile, setShowProfile] = useState(false);
  const [profAddress, setProfAddress] = useState("");
  const [profCity, setProfCity] = useState("Bengaluru");
  const [profDiet, setProfDiet] = useState<string>("veg");
  const [profAllergens, setProfAllergens] = useState<string[]>([]);
  const [profBudget, setProfBudget] = useState(500);
  const [profSaving, setProfSaving] = useState(false);
  const [profError, setProfError] = useState<string | null>(null);

  const bottomRef = useRef<HTMLDivElement>(null);

  const loadWorkspace = useCallback(async (tok: string) => {
    const [p, c, h] = await Promise.all([
      getProfile(tok),
      getCart(tok),
      getChatHistory(tok),
    ]);
    setUser(p);
    setCart(c);
    setMessages(h.messages || []);
    setConfirmState(h.confirm_state || EMPTY_CONFIRM);
  }, []);

  useEffect(() => {
    const saved = window.localStorage.getItem(TOKEN_KEY);
    if (!saved) {
      setLoadingSession(false);
      return;
    }
    loadWorkspace(saved)
      .then(() => setToken(saved))
      .catch(() => {
        window.localStorage.removeItem(TOKEN_KEY);
      })
      .finally(() => setLoadingSession(false));
  }, [loadWorkspace]);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages, sending]);

  function toggleList(list: string[], value: string, setter: (next: string[]) => void) {
    setter(list.includes(value) ? list.filter((x) => x !== value) : [...list, value]);
  }

  async function handleAuthSubmit(e: React.FormEvent) {
    e.preventDefault();
    setAuthError(null);
    setAuthBusy(true);
    try {
      const res =
        authTab === "login"
          ? await login(authEmail, authPassword)
          : await signup({
              email: authEmail,
              password: authPassword,
              full_name: authName,
              address: authAddress,
              city: authCity,
              diet: authDiet,
              allergens: authAllergens,
              default_budget: Number(authBudget) || 500,
            });
      window.localStorage.setItem(TOKEN_KEY, res.token);
      setToken(res.token);
      await loadWorkspace(res.token);
    } catch (err) {
      setAuthError(err instanceof Error ? err.message : "Authentication failed");
    } finally {
      setAuthBusy(false);
    }
  }

  async function handleDemoUser() {
    setAuthError(null);
    setAuthBusy(true);
    try {
      const { token: demoTok } = await createDemoToken({
        diet: "veg",
        allergens: ["peanut"],
        city: "Bengaluru",
        budget: 500,
      });
      window.localStorage.setItem(TOKEN_KEY, demoTok);
      setToken(demoTok);
      await loadWorkspace(demoTok);
    } catch (err) {
      setAuthError(err instanceof Error ? err.message : "Could not create demo user");
    } finally {
      setAuthBusy(false);
    }
  }

  function handleLogout() {
    window.localStorage.removeItem(TOKEN_KEY);
    setToken(null);
    setUser(null);
    setCart(null);
    setMessages([]);
    setConfirmState(EMPTY_CONFIRM);
  }

  function openProfile() {
    if (!user) return;
    setProfAddress(user.address);
    setProfCity(user.city);
    setProfDiet(user.diet);
    setProfAllergens(user.allergens);
    setProfBudget(user.default_budget);
    setProfError(null);
    setShowProfile(true);
  }

  async function handleSaveProfile(e: React.FormEvent) {
    e.preventDefault();
    if (!token) return;
    setProfSaving(true);
    setProfError(null);
    try {
      const updated = await updateProfile(token, {
        address: profAddress,
        city: profCity,
        diet: profDiet as UserProfile["diet"],
        allergens: profAllergens,
        default_budget: Number(profBudget) || 0,
      });
      setUser(updated);
      setShowProfile(false);
      setCart(await getCart(token));
    } catch (err) {
      setProfError(err instanceof Error ? err.message : "Failed to save profile");
    } finally {
      setProfSaving(false);
    }
  }

  async function sendMessage(text: string) {
    const trimmed = text.trim();
    if (!token || !trimmed || sending) return;
    setChatError(null);
    setInput("");
    setSending(true);
    setMobileView("chat");

    setMessages((prev) => [
      ...prev,
      { role: "user", content: trimmed },
      { role: "assistant", content: "", tool_calls: [] },
    ]);

    try {
      await streamChat(token, trimmed, (evt) => {
        if (evt.type === "tool_call") {
          setMessages((prev) => {
            const copy = [...prev];
            const last = { ...copy[copy.length - 1] };
            last.tool_calls = [
              ...(last.tool_calls || []),
              { name: evt.name, arguments: evt.arguments },
            ];
            copy[copy.length - 1] = last;
            return copy;
          });
        } else if (evt.type === "tool_result") {
          setMessages((prev) => {
            const copy = [...prev];
            const last = { ...copy[copy.length - 1] };
            const calls = [...(last.tool_calls || [])];
            const idx = calls.findIndex((c) => c.name === evt.name && c.result === undefined);
            const entry: ToolCallLog = {
              name: evt.name,
              arguments: evt.arguments,
              result: evt.result,
              is_error: evt.is_error,
              blocked_by_gate: evt.blocked_by_gate,
              latency_ms: evt.latency_ms,
            };
            if (idx >= 0) calls[idx] = entry;
            else calls.push(entry);
            last.tool_calls = calls;
            copy[copy.length - 1] = last;
            return copy;
          });
        } else if (evt.type === "token") {
          setMessages((prev) => {
            const copy = [...prev];
            const last = { ...copy[copy.length - 1] };
            last.content += evt.text;
            copy[copy.length - 1] = last;
            return copy;
          });
        } else if (evt.type === "cart") {
          setCart(evt.cart);
        } else if (evt.type === "confirm_state") {
          setConfirmState({
            pending_confirmation_id: evt.pending_confirmation_id,
            pending_total: evt.pending_total,
            pending_requires_second: evt.pending_requires_second,
            yes_count: evt.yes_count,
          });
        } else if (evt.type === "error") {
          setChatError(evt.message);
        }
      });
    } catch (err) {
      setChatError(err instanceof Error ? err.message : "Failed to send message");
    } finally {
      setSending(false);
    }
  }

  async function handleResetChat() {
    if (!token || sending) return;
    await resetChat(token);
    setMessages([]);
    setConfirmState(EMPTY_CONFIRM);
    setChatError(null);
  }

  if (loadingSession) {
    return (
      <div className="auth-page">
        <div style={{ display: "flex", flexDirection: "column", alignItems: "center", gap: 12 }}>
          <GenieLogo size={48} />
          <div className="typing-indicator">
            <span className="typing-dot" />
            <span className="typing-dot" />
            <span className="typing-dot" />
            <span>Summoning your food genie...</span>
          </div>
        </div>
      </div>
    );
  }

  if (!token || !user) {
    return (
      <div className="auth-page">
        <div className="auth-shell">
          <div className="auth-hero">
            <img
              src="/images/hero-indian-food.jpg"
              alt="Fresh Indian feast with biryani, masala dosa, paneer butter masala, and desserts"
            />
            <div className="auth-hero-overlay">
              <div className="auth-hero-pill">Allergen-Safe AI Ordering</div>
              <h1 className="auth-hero-title">
                Wish for a meal. Your genie handles the rest.
              </h1>
              <p className="auth-hero-sub">
                Cravings granted in seconds — diet rules, allergen checks, budgets,
                and explicit order confirmation enforced in backend code.
              </p>
            </div>
          </div>

          <div className="auth-form-pane">
            <div className="brand-row">
              <GenieLogo size={36} />
              <div className="brand-text">
                Twiggy <span>Genie</span>
              </div>
            </div>
            <p className="auth-sub">Sign in to chat with Genie and track your live cart.</p>

            <div className="tabs">
              <button
                type="button"
                className={`tab-btn ${authTab === "login" ? "active" : ""}`}
                onClick={() => {
                  setAuthTab("login");
                  setAuthError(null);
                }}
              >
                Log in
              </button>
              <button
                type="button"
                className={`tab-btn ${authTab === "signup" ? "active" : ""}`}
                onClick={() => {
                  setAuthTab("signup");
                  setAuthError(null);
                }}
              >
                Sign up
              </button>
            </div>

            {authError && <div className="error-box">{authError}</div>}

            <form onSubmit={handleAuthSubmit}>
              {authTab === "signup" && (
                <div className="field">
                  <label>Name</label>
                  <input
                    value={authName}
                    onChange={(e) => setAuthName(e.target.value)}
                    placeholder="Your name"
                  />
                </div>
              )}
              <div className="field">
                <label>Email</label>
                <input
                  type="email"
                  required
                  value={authEmail}
                  onChange={(e) => setAuthEmail(e.target.value)}
                  placeholder="you@example.com"
                />
              </div>
              <div className="field">
                <label>Password</label>
                <input
                  type="password"
                  required
                  minLength={6}
                  value={authPassword}
                  onChange={(e) => setAuthPassword(e.target.value)}
                  placeholder="At least 6 characters"
                />
              </div>

              {authTab === "signup" && (
                <>
                  <div className="field">
                    <label>Delivery Address</label>
                    <input
                      required
                      value={authAddress}
                      onChange={(e) => setAuthAddress(e.target.value)}
                    />
                  </div>
                  <div className="row-2">
                    <div className="field">
                      <label>City</label>
                      <select value={authCity} onChange={(e) => setAuthCity(e.target.value)}>
                        {CITIES.map((c) => (
                          <option key={c} value={c}>{c}</option>
                        ))}
                      </select>
                    </div>
                    <div className="field">
                      <label>Diet</label>
                      <select value={authDiet} onChange={(e) => setAuthDiet(e.target.value)}>
                        {DIETS.map((d) => (
                          <option key={d} value={d}>{d}</option>
                        ))}
                      </select>
                    </div>
                  </div>
                  <div className="field">
                    <label>Default Budget (₹)</label>
                    <input
                      type="number"
                      min={0}
                      value={authBudget}
                      onChange={(e) => setAuthBudget(Number(e.target.value))}
                    />
                  </div>
                  <div className="field">
                    <label>Allergens</label>
                    <div className="profile-chips">
                      {ALLERGEN_OPTIONS.map((a) => (
                        <button
                          key={a}
                          type="button"
                          className={`chip ${authAllergens.includes(a) ? "chip-allergen" : ""}`}
                          onClick={() => toggleList(authAllergens, a, setAuthAllergens)}
                        >
                          {authAllergens.includes(a) ? `✕ ${a}` : a}
                        </button>
                      ))}
                    </div>
                  </div>
                </>
              )}

              <button type="submit" className="btn btn-primary" style={{ width: "100%" }} disabled={authBusy}>
                {authBusy ? "Please wait..." : authTab === "login" ? "Log in" : "Create account"}
              </button>
            </form>

            <div className="divider">— or try instantly —</div>
            <button
              type="button"
              className="btn btn-secondary"
              style={{ width: "100%" }}
              disabled={authBusy}
              onClick={handleDemoUser}
            >
              Quick Demo User (Veg • No Peanut • Bengaluru)
            </button>
          </div>
        </div>
      </div>
    );
  }

  const awaitingConfirm = Boolean(confirmState.pending_confirmation_id);
  const needsSecond = confirmState.pending_requires_second && confirmState.yes_count >= 1;
  const cartCount = cart?.item_count || 0;

  return (
    <div className="app-shell">
      <header className="topbar">
        <div style={{ display: "flex", alignItems: "center", gap: 14, flexWrap: "wrap" }}>
          <div className="brand-row">
            <GenieLogo size={34} />
            <div className="brand-text">
              Twiggy <span>Genie</span>
            </div>
          </div>
          <div className="profile-chips">
            <span className="chip">{user.city}</span>
            <span className="chip chip-diet">{user.diet}</span>
            <span className="chip">₹{user.default_budget} budget</span>
            {user.allergens.map((a) => (
              <span key={a} className="chip chip-allergen">no {a}</span>
            ))}
          </div>
        </div>
        <div className="topbar-actions">
          <button type="button" className="btn btn-secondary" onClick={openProfile}>
            Profile
          </button>
          <button type="button" className="btn btn-secondary" onClick={handleResetChat} disabled={sending}>
            New Chat
          </button>
          <button type="button" className="btn btn-secondary" onClick={handleLogout}>
            Sign out
          </button>
        </div>
      </header>

      <nav className="mobile-tabs" aria-label="Workspace view">
        <button
          type="button"
          className={`mobile-tab ${mobileView === "chat" ? "active" : ""}`}
          onClick={() => setMobileView("chat")}
        >
          Chat with Genie
        </button>
        <button
          type="button"
          className={`mobile-tab ${mobileView === "cart" ? "active" : ""}`}
          onClick={() => setMobileView("cart")}
        >
          Cart ({cartCount}){cart && cart.total_amount > 0 ? ` • ₹${cart.total_amount}` : ""}
        </button>
      </nav>

      <main className="workspace">
        <section className={`chat-panel ${mobileView === "cart" ? "mobile-hidden" : ""}`}>
          <div className="messages">
            {messages.length === 0 && (
              <div className="welcome-card">
                <img
                  src="/images/welcome-genie.jpg"
                  alt="Friendly food genie rising from a golden magic lamp"
                  className="welcome-img"
                />
                <h2>Make a food wish!</h2>
                <p>
                  Tell Genie your mood, spice level, or budget. Every order respects your{" "}
                  <strong>{user.diet}</strong> diet and allergen guardrails automatically.
                </p>
                <div className="prompt-grid">
                  {EXAMPLE_PROMPTS.map((p) => (
                    <button
                      key={p.text}
                      type="button"
                      className="prompt-card"
                      onClick={() => sendMessage(p.text)}
                    >
                      <span className="prompt-tag">{p.tag}</span>
                      {p.text}
                    </button>
                  ))}
                </div>
              </div>
            )}

            {messages.map((m, idx) => {
              const isLastAssistant =
                m.role === "assistant" && idx === messages.length - 1;
              const restaurantCards =
                m.role === "assistant"
                  ? extractRestaurantsFromToolCalls(m.tool_calls)
                  : [];

              return (
                <div
                  key={idx}
                  className={`msg-row ${m.role === "user" ? "msg-row-user" : "msg-row-assistant"}`}
                >
                  <div className={`msg ${m.role === "user" ? "msg-user" : "msg-assistant"}`}>
                    {m.role === "assistant" && m.tool_calls && m.tool_calls.length > 0 && (
                      <ToolCallCards calls={m.tool_calls} />
                    )}

                    {m.role === "user" ? (
                      <div>{m.content}</div>
                    ) : m.content ? (
                      <MarkdownText content={m.content} />
                    ) : sending && isLastAssistant ? (
                      <div className="typing-indicator">
                        <span className="typing-dot" />
                        <span className="typing-dot" />
                        <span className="typing-dot" />
                        <span>Genie is thinking...</span>
                      </div>
                    ) : null}

                    {restaurantCards.length > 0 && (
                      <div className="rest-cards">
                        {restaurantCards.map((rc) => (
                          <div key={rc.id} className="rest-card">
                            <img
                              src={getCuisineImage(rc.cuisine)}
                              alt={`${rc.cuisine} food at ${rc.name}`}
                              className="rest-card-img"
                              loading="lazy"
                            />
                            <div className="rest-card-body">
                              <div className="rest-card-title">{rc.name}</div>
                              <div className="rest-card-meta">
                                {rc.cuisine}
                                {rc.rating !== undefined ? ` • ★ ${rc.rating}` : ""}
                                {rc.eta_minutes ? ` • ${rc.eta_minutes}m` : ""}
                              </div>
                            </div>
                          </div>
                        ))}
                      </div>
                    )}
                  </div>
                </div>
              );
            })}
            <div ref={bottomRef} />
          </div>

          {chatError && (
            <div className="error-box" style={{ margin: "0 20px 8px" }}>
              {chatError}
            </div>
          )}

          {awaitingConfirm && (
            <div className="confirm-banner">
              <div>
                <strong>
                  {needsSecond
                    ? `Second confirmation needed (> ₹2,000): ₹${confirmState.pending_total}`
                    : `Preview ready: ₹${confirmState.pending_total}`}
                </strong>
                <div style={{ fontSize: 12 }}>
                  {needsSecond
                    ? "Reply yes one more time to confirm this large order."
                    : "Review your cart, then reply yes to place the order."}
                </div>
              </div>
              <button
                type="button"
                className="btn btn-confirm"
                disabled={sending}
                onClick={() => sendMessage("yes")}
              >
                {needsSecond ? "Confirm again (yes)" : "Confirm (yes)"}
              </button>
            </div>
          )}

          <form
            className="composer"
            onSubmit={(e) => {
              e.preventDefault();
              sendMessage(input);
            }}
          >
            <input
              value={input}
              onChange={(e) => setInput(e.target.value)}
              placeholder="Ask Genie... e.g. 'spicy paneer under ₹300' or 'make it two'"
              disabled={sending}
            />
            <button type="submit" className="btn btn-primary" disabled={sending || !input.trim()}>
              {sending ? "..." : "Send"}
            </button>
          </form>
        </section>

        <aside className={`cart-panel ${mobileView === "chat" ? "mobile-hidden" : ""}`}>
          <div className="cart-header">
            <h3>Live Cart ({cartCount})</h3>
            {cart && cart.items.length > 0 && (
              <button
                type="button"
                className="btn-danger-link"
                onClick={async () => {
                  if (!token) return;
                  setCart(await clearCart(token));
                  setConfirmState(EMPTY_CONFIRM);
                }}
              >
                Clear
              </button>
            )}
          </div>

          {!cart || cart.items.length === 0 ? (
            <div className="cart-empty">
              <div style={{ fontWeight: 700, color: "#3b0764", marginBottom: 4 }}>
                Your cart is empty
              </div>
              <div style={{ fontSize: 12 }}>
                Ask Genie for a dish and it will appear right here with live ETA and totals.
              </div>
            </div>
          ) : (
            <>
              {cart.restaurant && (
                <div className="cart-rest-card">
                  <img
                    src={getCuisineImage(cart.restaurant.cuisine)}
                    alt={`${cart.restaurant.cuisine} cuisine at ${cart.restaurant.name}`}
                    className="cart-rest-img"
                  />
                  <div className="cart-rest-info">
                    <strong>{cart.restaurant.name}</strong>
                    <div className="cart-item-meta">
                      {cart.restaurant.cuisine} • {cart.restaurant.city} • ETA {cart.eta_minutes} min
                    </div>
                  </div>
                </div>
              )}

              <div>
                {cart.items.map((item) => (
                  <div key={item.dish_id} className="cart-item">
                    <div>
                      <div>
                        <strong>{item.quantity}×</strong> {item.name}
                      </div>
                      <div className="cart-item-meta">
                        {item.veg_type} • spice {item.spice_level}/5 • ₹{item.unit_price} each
                      </div>
                    </div>
                    <div style={{ textAlign: "right" }}>
                      <strong>₹{item.line_total}</strong>
                      <div>
                        <button
                          type="button"
                          className="btn-danger-link"
                          onClick={async () => {
                            if (!token) return;
                            setCart(await removeCartItem(token, item.dish_id));
                            setConfirmState(EMPTY_CONFIRM);
                          }}
                        >
                          Remove
                        </button>
                      </div>
                    </div>
                  </div>
                ))}
              </div>

              <div className="cart-summary">
                <div className="summary-row summary-total">
                  <span>Total</span>
                  <span>₹{cart.total_amount}</span>
                </div>
                <div className="summary-row cart-item-meta">
                  <span>Budget</span>
                  <span>₹{cart.effective_budget}</span>
                </div>
                <div className="cart-item-meta">
                  Deliver to: {cart.delivery_address}
                </div>
                {cart.requires_second_confirm && (
                  <div className="error-box" style={{ marginTop: 6, marginBottom: 0 }}>
                    Above ₹2,000 — requires two &quot;yes&quot; confirmations.
                  </div>
                )}
              </div>
            </>
          )}
        </aside>
      </main>

      {showProfile && (
        <div className="modal-backdrop" onClick={() => setShowProfile(false)}>
          <div className="modal-card" onClick={(e) => e.stopPropagation()}>
            <h3>Your Profile</h3>
            {profError && <div className="error-box">{profError}</div>}
            <form onSubmit={handleSaveProfile}>
              <div className="field">
                <label>Delivery Address</label>
                <input
                  required
                  value={profAddress}
                  onChange={(e) => setProfAddress(e.target.value)}
                />
              </div>
              <div className="row-2">
                <div className="field">
                  <label>City</label>
                  <select value={profCity} onChange={(e) => setProfCity(e.target.value)}>
                    {CITIES.map((c) => (
                      <option key={c} value={c}>{c}</option>
                    ))}
                  </select>
                </div>
                <div className="field">
                  <label>Diet</label>
                  <select value={profDiet} onChange={(e) => setProfDiet(e.target.value)}>
                    {DIETS.map((d) => (
                      <option key={d} value={d}>{d}</option>
                    ))}
                  </select>
                </div>
              </div>
              <div className="field">
                <label>Default Budget (₹)</label>
                <input
                  type="number"
                  min={0}
                  value={profBudget}
                  onChange={(e) => setProfBudget(Number(e.target.value))}
                />
              </div>
              <div className="field">
                <label>Allergens</label>
                <div className="profile-chips">
                  {ALLERGEN_OPTIONS.map((a) => (
                    <button
                      key={a}
                      type="button"
                      className={`chip ${profAllergens.includes(a) ? "chip-allergen" : ""}`}
                      onClick={() => toggleList(profAllergens, a, setProfAllergens)}
                    >
                      {profAllergens.includes(a) ? `✕ ${a}` : a}
                    </button>
                  ))}
                </div>
              </div>
              <div className="modal-actions">
                <button type="button" className="btn btn-secondary" onClick={() => setShowProfile(false)}>
                  Cancel
                </button>
                <button type="submit" className="btn btn-primary" disabled={profSaving}>
                  {profSaving ? "Saving..." : "Save"}
                </button>
              </div>
            </form>
          </div>
        </div>
      )}
    </div>
  );
}
