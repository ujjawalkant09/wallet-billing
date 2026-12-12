/* Astro Consult demo UI (astrologer consultations, billed per minute): plain JavaScript, no framework, no build step.
 *
 * How it talks to the backend:
 *   - REST (/api/...) with a JWT in the Authorization header.
 *   - A WebSocket (/ws/sessions/<id>/) for live billing pushes during a call.
 *
 * Tokens live in sessionStorage, so each browser tab can be logged in as a
 * different person (for example the user in one tab and the astrologer in another).
 */

const MIN_BALANCE_MINUTES = 5; // shown in hints only; the server enforces the real rule
const POLL_MS = 5000;      // normal refresh
const FAST_POLL_MS = 1500; // while a request waits for the astrologer or for the call to start

const state = {
  me: null,
  providers: [],
  live: null,          // {id, ws, startedAt, timer, closing}
  endedShown: new Set(),
  pollTimer: null,
  waiting: false,      // a session is assigned / accepted: poll faster
  autoStarted: new Set(), // sessions this tab already tried to start automatically
};

// ---------------------------------------------------------------- helpers
const $ = (sel) => document.querySelector(sel);
const money = (v) => "₹" + Number(v || 0).toFixed(2);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => (
  { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const when = (iso) => (iso ? new Date(iso).toLocaleString() : "");
const label = (s) => String(s || "").replaceAll("_", " ");
// Friendly names for API status values (the API keeps the assignment's "provider" wording).
const STATUS_LABELS = {
  unassigned: "requested", assigned: "sent to astrologer", accepted_by_provider: "accepted by astrologer",
  in_progress: "in progress", completed: "completed", cancelled: "cancelled",
};
const statusLabel = (s) => STATUS_LABELS[s] || label(s);

function toast(message, kind = "") {
  const el = $("#toast");
  el.textContent = message;
  el.className = "toast " + kind;
  clearTimeout(toast.t);
  toast.t = setTimeout(() => el.classList.add("hidden"), 4000);
}

/** Turn any DRF error body into one readable line. */
function errorText(body, status) {
  if (!body) return `Request failed (HTTP ${status})`;
  if (status === 429) return "Too many requests. Please wait a moment and try again.";
  if (body.detail && typeof body.detail === "string") return body.detail;
  return Object.entries(body)
    .map(([field, msgs]) => `${field}: ${[].concat(msgs).join(" ")}`)
    .join(" · ");
}

// ---------------------------------------------------------------- API
const tokens = {
  get access() { return sessionStorage.getItem("access"); },
  get refresh() { return sessionStorage.getItem("refresh"); },
  set(access, refresh) {
    sessionStorage.setItem("access", access);
    if (refresh) sessionStorage.setItem("refresh", refresh);
  },
  clear() { sessionStorage.removeItem("access"); sessionStorage.removeItem("refresh"); },
};

async function api(path, { method = "GET", body, auth = true, retry = true } = {}) {
  const headers = { "Content-Type": "application/json" };
  if (auth && tokens.access) headers.Authorization = "Bearer " + tokens.access;
  const res = await fetch(path, { method, headers, body: body ? JSON.stringify(body) : undefined });

  // Access token expired: refresh it once, then repeat the request.
  if (res.status === 401 && auth && retry && tokens.refresh) {
    const r = await fetch("/api/auth/token/refresh/", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ refresh: tokens.refresh }),
    });
    if (r.ok) {
      tokens.set((await r.json()).access);
      return api(path, { method, body, auth, retry: false });
    }
    logout();
    throw new Error("Your login expired. Please log in again.");
  }

  if (res.status === 401 && auth) { // no usable refresh token: the login is over
    logout();
    throw new Error("Please log in again.");
  }

  const data = res.status === 204 ? null : await res.json().catch(() => null);
  if (!res.ok) throw new Error(errorText(data, res.status));
  return data;
}

// ---------------------------------------------------------------- auth
function showTab(name) {
  document.querySelectorAll(".tab").forEach((t) => t.classList.toggle("active", t.dataset.tab === name));
  $("#login-form").classList.toggle("hidden", name !== "login");
  $("#register-form").classList.toggle("hidden", name !== "register");
}

async function login(username, password) {
  const t = await api("/api/auth/token/", { method: "POST", body: { username, password }, auth: false });
  tokens.set(t.access, t.refresh);
  await enterApp();
}

function logout() {
  tokens.clear();
  closeLive();
  clearTimeout(state.pollTimer);
  state.me = null;
  document.documentElement.classList.remove("booting");
  $("#app-view").classList.add("hidden");
  $("#whoami").classList.add("hidden");
  $("#auth-view").classList.remove("hidden");
}

async function enterApp() {
  state.me = await api("/api/auth/me/");
  state.me.role = state.me.role.toLowerCase(); // API sends "USER" / "PROVIDER"
  const isUser = state.me.role === "user";

  $("#who-name").textContent = state.me.username;
  $("#who-role").textContent = state.me.role;
  $("#col-other").textContent = isUser ? "Astrologer" : "User";
  document.querySelectorAll(".user-only").forEach((el) => el.classList.toggle("hidden", !isUser));
  document.querySelectorAll(".provider-only").forEach((el) => el.classList.toggle("hidden", isUser));
  if (!isUser) $("#my-rate").textContent = money(state.me.rate_per_minute);

  $("#auth-view").classList.add("hidden");
  document.documentElement.classList.remove("booting");
  $("#whoami").classList.remove("hidden");
  $("#app-view").classList.remove("hidden");

  if (isUser) await loadProviders();
  await refreshAll();
  schedulePoll();
}

/** Refresh again soon: quickly while waiting on the other person, slower otherwise. */
function schedulePoll() {
  clearTimeout(state.pollTimer);
  state.pollTimer = setTimeout(async () => {
    await refreshAll().catch(() => {});
    if (state.me) schedulePoll();
  }, state.waiting ? FAST_POLL_MS : POLL_MS);
}

// ---------------------------------------------------------------- data loading
async function refreshAll() {
  if (!state.me) return;
  const jobs = [loadSessions()];
  if (state.me.role === "user") jobs.push(loadWallet(), loadRecharges(), loadTransactions());
  await Promise.all(jobs);
}

async function loadWallet() {
  const w = await api("/api/wallet/");
  $("#balance").textContent = money(w.balance);
}

async function loadProviders() {
  const page = await api("/api/auth/providers/");
  state.providers = page.results || page;
  const sel = $("#provider-select");
  sel.innerHTML = state.providers.length
    ? state.providers.map((p) =>
        `<option value="${p.id}">${esc(p.username)} · ${money(p.rate_per_minute)}/min</option>`).join("")
    : `<option value="">No astrologers registered yet</option>`;
  updateBookHint();
}

function updateBookHint() {
  const p = state.providers.find((x) => String(x.id) === $("#provider-select").value);
  $("#book-hint").textContent = p
    ? `${p.username}'s fee is ${money(p.rate_per_minute)}/min. To start the call you need at least ${money(p.rate_per_minute * MIN_BALANCE_MINUTES)} ` +
      `(${MIN_BALANCE_MINUTES} min × ${money(p.rate_per_minute)}). Each started minute is charged up front.`
    : "";
}

async function loadRecharges() {
  const page = await api("/api/wallet/recharges/");
  const items = (page.results || page).slice(0, 5);
  $("#recharges").innerHTML = items.map((r) => `
    <li>
      <span>${money(r.amount)} <span class="pill st-${r.status}">${r.status}</span>
        <span class="muted small">${when(r.created_at)}</span></span>
      <span>${r.status === "pending" ? `
        <button class="btn ok small" data-pay="${r.reference}" data-status="success">Pay ✓</button>
        <button class="btn ghost small" data-pay="${r.reference}" data-status="failed">Fail ✗</button>` : ""}
      </span>
    </li>`).join("");
}

async function loadTransactions() {
  const page = await api("/api/wallet/transactions/");
  const items = page.results || page;
  $("#no-txns").classList.toggle("hidden", items.length > 0);
  $("#txns").innerHTML = items.map((t) => `
    <tr>
      <td class="muted small">${when(t.created_at)}</td>
      <td><span class="${t.kind}">${t.kind}</span></td>
      <td>${esc(t.description)}</td>
      <td class="num ${t.kind}">${t.kind === "debit" ? "−" : "+"}${money(t.amount)}</td>
      <td class="num">${money(t.balance_after)}</td>
    </tr>`).join("");
}

async function loadSessions() {
  const page = await api("/api/sessions/");
  const sessions = page.results || page;
  const isUser = state.me.role === "user";

  $("#no-sessions").classList.toggle("hidden", sessions.length > 0);
  $("#sessions").innerHTML = sessions.map((s) => `
    <tr>
      <td>${s.id}</td>
      <td>${esc(isUser ? s.provider || "—" : s.user)}</td>
      <td>${esc(s.topic) || '<span class="muted">—</span>'}</td>
      <td><span class="pill st-${s.status}">${statusLabel(s.status)}</span>
        ${s.end_reason ? `<div class="muted small">${label(s.end_reason)}</div>` : ""}</td>
      <td>${s.billed_minutes} min · ${money(s.amount_billed)}</td>
      <td class="actions">${actionButtons(s, isUser)}</td>
    </tr>`).join("");

  state.waiting = sessions.some((s) => s.status === "assigned" || s.status === "accepted_by_provider");

  // As soon as the astrologer accepts, the user's app starts the call by itself.
  // (The API still has the PDF's "user starts session" step; the app just takes it for the user.)
  if (isUser) {
    const accepted = sessions.find((s) => s.status === "accepted_by_provider" && !state.autoStarted.has(s.id));
    if (accepted && !sessions.some((s) => s.status === "in_progress")) {
      state.autoStarted.add(accepted.id); // try once; the Start button stays as a fallback
      autoStart(accepted);
    }
  }

  // Show the live panel for the call in progress, if any.
  const active = sessions.find((s) => s.status === "in_progress");
  if (active && (!state.live || state.live.id !== active.id)) openLive(active);
  if (active && state.live) renderLiveNumbers(active);
  if (!active && state.live && !state.live.closing) closeLive();
}

/** Which buttons each role gets in each status (mirrors the server's state machine). */
function actionButtons(s, isUser) {
  const b = (action, text, cls = "ghost") =>
    `<button class="btn ${cls} small" data-session="${s.id}" data-action="${action}">${text}</button>`;
  if (isUser) {
    switch (s.status) {
      case "unassigned": return b("assign", "Send to selected astrologer", "primary") + b("cancel", "Cancel");
      case "assigned": return '<span class="muted small">waiting for astrologer…</span>' + b("cancel", "Cancel");
      case "accepted_by_provider": return '<span class="muted small">accepted, starting…</span>' + b("start", "▶ Start call", "ok") + b("cancel", "Cancel");
      case "in_progress": return b("end", "End call", "danger");
    }
  } else {
    switch (s.status) {
      case "assigned": return b("accept", "Accept", "ok") + b("cancel", "Decline");
      case "accepted_by_provider": return '<span class="muted small">connecting the user…</span>' + b("cancel", "Cancel");
      case "in_progress": return b("end", "End call", "danger");
    }
  }
  return "";
}

async function autoStart(session) {
  try {
    const s = await api(`/api/sessions/${session.id}/start/`, { method: "POST" });
    toast(`${session.provider} accepted. Your call has started; minute 1 charged (${money(s.rate_per_minute)}).`, "success");
  } catch (err) {
    toast(`${session.provider} accepted, but the call could not start: ${err.message} ` +
          `Recharge, then press "Start call".`, "error");
  }
  await refreshAll().catch(() => {});
}

async function sessionAction(id, action) {
  const body = action === "assign" ? { provider_id: Number($("#provider-select").value) } : undefined;
  const s = await api(`/api/sessions/${id}/${action}/`, { method: "POST", body });
  if (action === "start") toast(`Call started. Minute 1 charged (${money(s.rate_per_minute)}).`, "success");
  if (action === "end") showEnded(s);
  if (action === "accept") toast("Accepted. The call starts as soon as the user's app connects.", "success");
  if (action === "cancel") toast(`Consultation #${id} cancelled.`);
  await refreshAll();
}

// ---------------------------------------------------------------- live call
function openLive(session) {
  closeLive();
  state.live = { id: session.id, startedAt: new Date(session.started_at), ws: null, timer: null, closing: false };
  $("#live").classList.remove("hidden");
  $("#live-title").textContent = `#${session.id} · ${money(session.rate_per_minute)}/min · ` +
    (state.me.role === "user" ? `with astrologer ${session.provider}` : `with ${session.user}`);
  $("#live-log").innerHTML = "";
  renderLiveNumbers(session);
  state.live.timer = setInterval(tickTimer, 1000);
  tickTimer();
  connectSocket(session.id);
}

function closeLive() {
  if (!state.live) return;
  state.live.closing = true;
  clearInterval(state.live.timer);
  if (state.live.ws) state.live.ws.close(1000);
  state.live = null;
  $("#live").classList.add("hidden");
  $("#live-warning").classList.add("hidden");
}

function tickTimer() {
  if (!state.live) return;
  const secs = Math.max(0, Math.floor((Date.now() - state.live.startedAt) / 1000));
  $("#live-timer").textContent =
    String(Math.floor(secs / 60)).padStart(2, "0") + ":" + String(secs % 60).padStart(2, "0");
}

function renderLiveNumbers(d) {
  $("#live-minutes").textContent = d.billed_minutes;
  $("#live-amount").textContent = money(d.amount_billed);
  if (d.prepaid_minutes_left !== undefined && d.prepaid_minutes_left !== null) {
    const left = d.prepaid_minutes_left;
    const maxMin = d.billed_minutes + left; // longest the call can run without a recharge
    $("#live-left").textContent = left;
    const whose = state.me.role === "user" ? "Your balance" : "The user's balance";
    $("#live-explain").textContent =
      `Minute ${d.billed_minutes} is paid. ${whose} covers ${left} more minute${left === 1 ? "" : "s"} ` +
      `after it, so the call can last up to ${maxMin}:00 without a recharge.`;
  }
  const warn = $("#live-warning");
  if (d.warning) {
    warn.textContent = d.warning + (state.me.role === "provider" ? " (shown to the user)" : "");
    warn.classList.remove("hidden");
  } else if (d.prepaid_minutes_left > 0) {
    warn.classList.add("hidden");
  }
}

function logLive(text) {
  const li = document.createElement("li");
  li.textContent = `${new Date().toLocaleTimeString()}  ${text}`;
  $("#live-log").prepend(li);
}

function setSocketBadge(text, on) {
  const el = $("#live-socket");
  el.textContent = text;
  el.className = "pill " + (on ? "sock-on" : "sock-off");
}

function connectSocket(id) {
  const proto = location.protocol === "https:" ? "wss" : "ws";
  const ws = new WebSocket(`${proto}://${location.host}/ws/sessions/${id}/?token=${encodeURIComponent(tokens.access)}`);
  state.live.ws = ws;

  ws.onopen = () => { setSocketBadge("● live", true); logLive("connected to billing push"); };

  ws.onmessage = (msg) => {
    const ev = JSON.parse(msg.data);
    if (ev.event === "session.billed" || ev.event === "session.started") {
      renderLiveNumbers(ev);
      logLive(`${ev.event}: ${ev.billed_minutes} min paid, ${money(ev.amount_billed)} total, ` +
              `balance covers ${ev.prepaid_minutes_left} more`);
      if (state.me.role === "user") loadWallet().catch(() => {});
    } else if (ev.event === "session.ended") {
      logLive(`session.ended: by ${ev.ended_by} (${label(ev.end_reason)})`);
      showEnded(ev);
      closeLive();
      refreshAll().catch(() => {});
    }
  };

  ws.onclose = (e) => {
    if (!state.live || state.live.ws !== ws || state.live.closing) return;
    setSocketBadge("offline", false);
    if (e.code === 4401 || e.code === 4403) { logLive(`socket refused (code ${e.code})`); return; }
    logLive("socket closed, reconnecting in 2 s…");
    setTimeout(() => { if (state.live && state.live.id === id) connectSocket(id); }, 2000);
  };
}

function showEnded(d) {
  const id = d.session_id ?? d.id;
  if (state.endedShown.has(id)) return; // REST reply and push can both arrive
  state.endedShown.add(id);

  const isUser = state.me.role === "user";
  const mins = `${d.billed_minutes} paid minute${d.billed_minutes == 1 ? "" : "s"} (${money(d.amount_billed)})`;
  const talk = d.talk_seconds != null ? `, talk time ${Math.floor(d.talk_seconds / 60)}m ${d.talk_seconds % 60}s` : "";
  const reasons = {
    insufficient_balance: isUser
      ? `Your balance ran out, so the system ended the call. Recharge to talk again.`
      : `The user's balance ran out, so the system ended the call.`,
    user_ended: isUser ? "You ended the call." : "The user ended the call.",
    provider_ended: isUser ? "The astrologer ended the call." : "You ended the call.",
    cancelled: "The consultation was cancelled before it started.",
  };
  $("#ended-text").textContent = `${reasons[d.end_reason] || "The call has ended."} ${mins}${talk}.`;
  $("#ended").classList.remove("hidden");
}

// ---------------------------------------------------------------- events
document.querySelectorAll(".tab").forEach((t) => t.addEventListener("click", () => showTab(t.dataset.tab)));

$("#reg-role").addEventListener("change", (e) =>
  $("#rate-field").classList.toggle("hidden", e.target.value !== "PROVIDER"));

$("#login-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const f = new FormData(e.target);
  try { await login(f.get("username"), f.get("password")); e.target.reset(); }
  catch (err) { toast(err.message, "error"); }
});

$("#register-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const f = new FormData(e.target);
  const body = { username: f.get("username"), password: f.get("password"), role: f.get("role") };
  if (body.role === "PROVIDER") body.rate_per_minute = f.get("rate_per_minute");
  try {
    await api("/api/auth/register/", { method: "POST", body, auth: false });
    await login(body.username, body.password);
    toast("Account created. Welcome!", "success");
    e.target.reset();
  } catch (err) { toast(err.message, "error"); }
});

$("#logout").addEventListener("click", logout);
$("#refresh").addEventListener("click", () => refreshAll().catch((err) => toast(err.message, "error")));
$("#provider-select").addEventListener("change", updateBookHint);
$("#ended-ok").addEventListener("click", () => $("#ended").classList.add("hidden"));

async function startRecharge(amount) {
  try {
    await api("/api/wallet/recharges/", { method: "POST", body: { amount } });
    toast(`Recharge of ${money(amount)} is pending. Press "Pay" to confirm it as the gateway.`);
    await loadRecharges();
  } catch (err) { toast(err.message, "error"); }
}

$("#recharge-form").addEventListener("submit", (e) => {
  e.preventDefault();
  startRecharge(new FormData(e.target).get("amount"));
  e.target.reset();
});
document.querySelectorAll("[data-amount]").forEach((b) =>
  b.addEventListener("click", () => startRecharge(b.dataset.amount)));

$("#book-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const f = new FormData(e.target);
  if (!f.get("provider")) return toast("No astrologer to book.", "error");
  try {
    const s = await api("/api/sessions/", { method: "POST", body: { topic: f.get("topic") } });
    await api(`/api/sessions/${s.id}/assign/`, { method: "POST", body: { provider_id: Number(f.get("provider")) } });
    toast(`Consultation #${s.id} sent to the astrologer. The call starts automatically when they accept.`, "success");
    e.target.reset();
    updateBookHint();
    await loadSessions();
  } catch (err) { toast(err.message, "error"); await loadSessions().catch(() => {}); }
});

// One click handler for all buttons that are re-rendered on every refresh.
document.addEventListener("click", async (e) => {
  const btn = e.target.closest("button[data-session], button[data-pay]");
  if (!btn) return;
  btn.disabled = true;
  try {
    if (btn.dataset.pay) {
      const r = await api("/api/wallet/dev/gateway/pay/", {
        method: "POST", body: { reference: btn.dataset.pay, status: btn.dataset.status },
      });
      toast(r.recharge.status === "success" ? `Payment received: ${money(r.recharge.amount)} added.`
                                            : "Payment failed. Nothing was added.",
            r.recharge.status === "success" ? "success" : "");
      await refreshAll();
    } else {
      await sessionAction(btn.dataset.session, btn.dataset.action);
    }
  } catch (err) {
    toast(err.message, "error");
    btn.disabled = false;
  }
});

$("#live-end").addEventListener("click", async () => {
  if (state.live) {
    try { await sessionAction(state.live.id, "end"); } catch (err) { toast(err.message, "error"); }
  }
});

// Resume a login that survived a page reload (same tab).
// Only a rejected login logs you out (api() does that when the refresh token is no
// longer valid). A network error or a busy server just retries, keeping you logged in.
async function resumeLogin() {
  try {
    await enterApp();
  } catch (err) {
    if (!tokens.access) return logout();
    toast(`Can't reach the server (${err.message}). Retrying…`, "error");
    setTimeout(resumeLogin, 3000);
  }
}
if (tokens.access) resumeLogin();
