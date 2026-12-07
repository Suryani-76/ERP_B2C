const PERSONA = "b2c";
let cachedCart = null;
let cachedAddress = null;
let activeEventSource = null;

function updateBadge() {
  const u = MilkAPI.getUser(PERSONA);
  document.getElementById("userBadge").textContent = u ? `${u.full_name} (${u.mobile})` : "Not signed in";
}

async function requestOtp() {
  const mobile = document.getElementById("mobile").value;
  const res = await MilkAPI.request("/api/b2c/auth/request-otp", { method: "POST", body: { mobile } });
  document.getElementById("authMsg").textContent = `OTP sent (Demo OTP: ${res.demo_otp})`;
}

async function verifyOtp() {
  try {
    const mobile = document.getElementById("mobile").value;
    const otp = document.getElementById("otp").value;
    const res = await MilkAPI.request("/api/b2c/auth/verify-otp", { method: "POST", body: { mobile, otp } });
    MilkAPI.setToken(PERSONA, res.access_token, res.user);
    updateBadge();
    document.getElementById("authMsg").textContent = "Logged in!";
    await Promise.all([loadWallet(), loadAddress(), loadCart(), loadOrders(), loadSubs()]);
  } catch (e) {
    document.getElementById("authMsg").textContent = e.message;
  }
}

async function checkPin() {
  const pin = document.getElementById("pinInput").value;
  try {
    const res = await MilkAPI.request(`/edge/public/serviceability/${pin}`);
    document.getElementById("pinResult").innerHTML = `
      <div class="text-emerald-700 font-medium">${res.zone_name} (${res.hub_name})</div>
      <div>Fee: ₹${res.delivery_fee} (Free ≥ ₹${res.free_delivery_threshold}) • Earliest: <b>${res.earliest_delivery_date}</b></div>
      <div class="text-[11px] text-slate-500">Slots: ${res.available_slots.join(", ")}</div>
    `;
  } catch (e) {
    document.getElementById("pinResult").innerHTML = `<span class="text-rose-600">${e.message}</span>`;
  }
}

async function loadWallet() {
  if (!MilkAPI.getToken(PERSONA)) return;
  const w = await MilkAPI.request("/api/b2c/wallet", { persona: PERSONA });
  document.getElementById("walletBadge").textContent = `Wallet: ₹${w.wallet_balance.toFixed(2)}`;
  document.getElementById("walletTotal").textContent = `₹${w.wallet_balance.toFixed(2)}`;
  document.getElementById("walletLedger").innerHTML = w.transactions.length
    ? w.transactions
        .slice(0, 6)
        .map(
          (t) => `<div class="flex justify-between border-t pt-1">
            <span>${t.tx_type.toUpperCase()} • ${t.reference}</span>
            <b class="${t.tx_type === "debit" ? "text-rose-600" : "text-emerald-700"}">${t.tx_type === "debit" ? "-" : "+"}₹${t.amount}</b>
          </div>`
        )
        .join("")
    : "No wallet transactions yet.";
}

async function topupWallet() {
  try {
    const amount = Number(document.getElementById("topupAmount").value);
    await MilkAPI.request("/api/b2c/wallet/topup", {
      method: "POST",
      persona: PERSONA,
      idempotencyKey: MilkAPI.newIdempotencyKey("topup"),
      body: { amount, payment_method: "upi" },
    });
    await loadWallet();
  } catch (e) {
    alert(e.message);
  }
}

async function loadAddress() {
  if (!MilkAPI.getToken(PERSONA)) return;
  const addrs = await MilkAPI.request("/api/b2c/addresses", { persona: PERSONA });
  cachedAddress = addrs[0] || null;
}

async function loadCatalog() {
  const q = encodeURIComponent(document.getElementById("catalogSearch")?.value || "");
  const cat = encodeURIComponent(document.getElementById("catalogCategory")?.value || "");
  const products = await MilkAPI.request(`/edge/public/catalog?q=${q}&category=${cat}`);
  document.getElementById("catalogList").innerHTML = products
    .map(
      (p) => `
      <div class="border rounded-lg p-3">
        <div class="font-semibold text-slate-800">${p.name}</div>
        <div class="text-xs text-slate-500 mb-2">${p.category} • ${p.temp_requirement} • Shelf ${p.shelf_life_days}d</div>
        ${p.variants
          .map(
            (v) => `
          <div class="flex justify-between items-center py-1.5 border-t text-xs">
            <div>
              <span>${v.pack_size} (${v.pack_type}) — <b>₹${v.b2c_price}</b></span>
              <span class="ml-1 text-[10px] text-emerald-700">[Stock: ${v.available_stock}]</span>
            </div>
            <button onclick="addToCart(${v.id})" class="bg-sky-600 text-white px-2 py-0.5 rounded hover:bg-sky-700">+ Add</button>
          </div>`
          )
          .join("")}
      </div>`
    )
    .join("");
}

async function addToCart(variantId) {
  try {
    const cart = await MilkAPI.request("/api/b2c/cart", { persona: PERSONA });
    const existing = cart.items.find((i) => i.variant_id === variantId);
    const qty = existing ? existing.quantity + 1 : 1;
    await MilkAPI.request("/api/b2c/cart/items", {
      method: "POST",
      body: { variant_id: variantId, quantity: qty },
      persona: PERSONA,
    });
    await loadCart();
  } catch (e) {
    alert(e.message);
  }
}

async function updateQty(variantId, qty) {
  await MilkAPI.request("/api/b2c/cart/items", {
    method: "POST",
    body: { variant_id: variantId, quantity: Math.max(0, qty) },
    persona: PERSONA,
  });
  await loadCart();
}

async function loadCart() {
  if (!MilkAPI.getToken(PERSONA)) return;
  const cart = await MilkAPI.request("/api/b2c/cart", { persona: PERSONA });
  cachedCart = cart;
  document.getElementById("cartSubtotal").textContent = `₹${cart.subtotal}`;
  document.getElementById("cartItems").innerHTML = cart.items.length
    ? cart.items
        .map(
          (i) => `<div class="flex justify-between items-center text-xs py-1">
            <span>${i.product_name} × ${i.quantity}</span>
            <div class="flex items-center gap-1.5">
              <b>₹${i.line_subtotal}</b>
              <button onclick="updateQty(${i.variant_id}, ${i.quantity - 1})" class="px-1.5 bg-slate-200 rounded">-</button>
              <button onclick="updateQty(${i.variant_id}, ${i.quantity + 1})" class="px-1.5 bg-slate-200 rounded">+</button>
            </div>
          </div>`
        )
        .join("")
    : "Cart is empty.";
}

async function validateCart() {
  const box = document.getElementById("validationBox");
  box.classList.remove("hidden");
  try {
    if (!cachedAddress) await loadAddress();
    if (!cachedCart || !cachedCart.items.length) throw new Error("Cart is empty");
    const res = await MilkAPI.request("/edge/checkout/validate", {
      method: "POST",
      persona: PERSONA,
      body: {
        channel: "b2c",
        pin_code: cachedAddress.pin_code,
        delivery_slot: document.getElementById("slotSelect").value,
        payment_method: document.getElementById("payMethod").value,
        coupon_code: document.getElementById("couponInput").value || null,
        items: cachedCart.items.map((i) => ({ variant_id: i.variant_id, quantity: i.quantity })),
      },
    });
    box.innerHTML = `
      <div class="text-emerald-700 font-semibold">Edge Validation Passed (${res.hub_name})</div>
      <div>Subtotal ₹${res.subtotal} − Disc ₹${res.discount_amount} + Fee ₹${res.delivery_fee} + Tax ₹${res.tax_amount} = <b>₹${res.total_amount}</b></div>
      <div class="text-[11px] text-slate-500">Payment: ${res.payment_check} • Earliest: ${res.earliest_delivery_date}</div>
    `;
  } catch (e) {
    box.innerHTML = `<span class="text-rose-600 font-medium">${e.message}</span>`;
  }
}

async function checkout() {
  try {
    if (!cachedAddress) await loadAddress();
    if (!cachedAddress) throw new Error("No saved address found");
    const res = await MilkAPI.request("/api/b2c/checkout", {
      method: "POST",
      persona: PERSONA,
      idempotencyKey: MilkAPI.newIdempotencyKey("b2c-checkout"),
      body: {
        address_id: cachedAddress.id,
        delivery_slot: document.getElementById("slotSelect").value,
        payment_method: document.getElementById("payMethod").value,
        coupon_code: document.getElementById("couponInput").value || null,
      },
    });
    document.getElementById("checkoutMsg").textContent =
      `Order ${res.order_number} confirmed! Total ₹${res.total_amount} • Delivery OTP: ${res.delivery_otp}`;
    await Promise.all([loadCart(), loadOrders(), loadWallet(), loadCatalog()]);
  } catch (e) {
    document.getElementById("checkoutMsg").textContent = e.message;
  }
}

async function loadOrders() {
  if (!MilkAPI.getToken(PERSONA)) return;
  const orders = await MilkAPI.request("/api/b2c/orders", { persona: PERSONA });
  document.getElementById("ordersList").innerHTML = orders.length
    ? orders
        .map(
          (o) => `<div class="border rounded p-2.5 flex justify-between items-center">
            <div>
              <div class="font-semibold">${o.order_number} <span class="text-sky-700">[${o.status}]</span></div>
              <div class="text-slate-500">Slot: ${o.delivery_slot} • Date: ${o.requested_delivery_date} • OTP: <b>${o.delivery_otp}</b></div>
            </div>
            <div class="text-right">
              <div class="font-bold">₹${o.total_amount}</div>
              <button onclick="trackOrderSSE(${o.id})" class="text-[11px] text-emerald-700 hover:underline">Live Track (SSE)</button>
            </div>
          </div>`
        )
        .join("")
    : "No orders yet.";
}

function trackOrderSSE(orderId) {
  if (activeEventSource) activeEventSource.close();
  const box = document.getElementById("sseBox");
  box.classList.remove("hidden");
  box.textContent = "Connecting to /edge/orders SSE stream...";
  const token = encodeURIComponent(MilkAPI.getToken(PERSONA));
  activeEventSource = new EventSource(`/edge/orders/${orderId}/stream?token=${token}`);
  activeEventSource.addEventListener("order_status", (ev) => {
    const d = JSON.parse(ev.data);
    box.innerHTML = `
      <div class="font-semibold text-emerald-800 mb-1">Live Stream: ${d.order_number} — Status: ${d.status.toUpperCase()}</div>
      <div class="space-y-1">${d.timeline
        .map((t) => `<div>• <b>${t.status}</b> — ${t.notes || ""}</div>`)
        .join("")}</div>
    `;
    activeEventSource.close();
  });
}

async function previewSub() {
  const box = document.getElementById("subPreviewBox");
  box.classList.remove("hidden");
  try {
    const freq = document.getElementById("subFreq").value;
    const qty = Number(document.getElementById("subQty").value || 1);
    const today = new Date().toISOString().slice(0, 10);
    const res = await MilkAPI.request("/api/b2c/subscriptions/preview", {
      method: "POST",
      persona: PERSONA,
      body: {
        frequency: freq,
        selected_days: freq === "selected_days" ? "Mon,Wed,Fri" : null,
        start_date: today,
        horizon_days: 30,
        items: [{ variant_id: 1, quantity: qty }],
      },
    });
    box.innerHTML = `
      <div class="font-semibold text-sky-900">30-Day Preview (${res.delivery_count} deliveries)</div>
      <div>Est. Monthly Cost: <b>₹${res.estimated_period_cost}</b> (₹${res.per_delivery_total}/delivery)</div>
      <div class="text-[11px] text-slate-600 mt-1">Effective Start (IST Cut-off): <b>${res.effective_start_date}</b></div>
      <div class="text-[11px] text-slate-500 truncate">Next dates: ${res.delivery_dates.slice(0, 6).join(", ")}...</div>
    `;
  } catch (e) {
    box.innerHTML = `<span class="text-rose-600">${e.message}</span>`;
  }
}

async function createSub() {
  try {
    if (!cachedAddress) await loadAddress();
    const freq = document.getElementById("subFreq").value;
    const qty = Number(document.getElementById("subQty").value || 1);
    const today = new Date().toISOString().slice(0, 10);
    await MilkAPI.request("/api/b2c/subscriptions", {
      method: "POST",
      persona: PERSONA,
      body: {
        address_id: cachedAddress.id,
        frequency: freq,
        selected_days: freq === "selected_days" ? "Mon,Wed,Fri" : null,
        delivery_slot: "06:00-08:00",
        start_date: today,
        billing_method: "wallet",
        items: [{ variant_id: 1, quantity: qty }],
      },
    });
    await loadSubs();
  } catch (e) {
    alert(e.message);
  }
}

async function generateDueSubs() {
  try {
    const res = await MilkAPI.request("/api/b2c/subscriptions/generate-due", {
      method: "POST",
      persona: PERSONA,
    });
    alert(`Generated ${res.generated_count} subscription order(s): ${res.orders.join(", ") || "none"}`);
    await loadOrders();
  } catch (e) {
    alert(e.message);
  }
}

async function loadSubs() {
  if (!MilkAPI.getToken(PERSONA)) return;
  const subs = await MilkAPI.request("/api/b2c/subscriptions", { persona: PERSONA });
  document.getElementById("subsList").innerHTML = subs.length
    ? subs
        .map(
          (s) => `<div class="border rounded p-2 flex justify-between items-center">
            <span>Sub #${s.id} • <b>${s.frequency}</b> (${s.delivery_slot}) • Start ${s.start_date}</span>
            <span class="px-2 py-0.5 rounded bg-emerald-100 text-emerald-700">${s.status}</span>
          </div>`
        )
        .join("")
    : "No active subscriptions.";
}

updateBadge();
loadCatalog();
if (MilkAPI.getToken(PERSONA)) {
  Promise.all([loadWallet(), loadAddress(), loadCart(), loadOrders(), loadSubs()]);
}
