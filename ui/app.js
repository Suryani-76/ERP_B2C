const PERSONA = "b2c";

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
    await Promise.all([loadCart(), loadOrders(), loadSubs()]);
  } catch (e) {
    document.getElementById("authMsg").textContent = e.message;
  }
}

async function checkPin() {
  const pin = document.getElementById("pinInput").value;
  try {
    const res = await MilkAPI.request(`/api/b2c/serviceability/${pin}`);
    document.getElementById("pinResult").textContent = `Serviceable: ${res.zone_name} (${res.hub_name}) • Fee ₹${res.delivery_fee} • Slots: ${res.available_slots.join(", ")}`;
  } catch (e) {
    document.getElementById("pinResult").textContent = e.message;
  }
}

async function loadCatalog() {
  const products = await MilkAPI.request("/api/b2c/catalog");
  document.getElementById("catalogList").innerHTML = products
    .map(
      (p) => `
      <div class="border rounded-lg p-3">
        <div class="font-semibold text-slate-800">${p.name}</div>
        <div class="text-xs text-slate-500 mb-2">${p.category} • ${p.temp_requirement} • Shelf ${p.shelf_life_days}d</div>
        ${p.variants
          .map(
            (v) => `
          <div class="flex justify-between items-center py-1 border-t text-xs">
            <span>${v.pack_size} (${v.pack_type}) — <b>₹${v.b2c_price}</b></span>
            <button onclick="addToCart(${v.id})" class="bg-sky-600 text-white px-2 py-0.5 rounded">+ Add</button>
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

async function loadCart() {
  if (!MilkAPI.getToken(PERSONA)) return;
  const cart = await MilkAPI.request("/api/b2c/cart", { persona: PERSONA });
  document.getElementById("cartSubtotal").textContent = `₹${cart.subtotal}`;
  document.getElementById("cartItems").innerHTML = cart.items.length
    ? cart.items.map((i) => `<div class="flex justify-between"><span>${i.product_name} × ${i.quantity}</span><span>₹${i.line_subtotal}</span></div>`).join("")
    : "Cart is empty.";
}

async function checkout() {
  try {
    const addrs = await MilkAPI.request("/api/b2c/addresses", { persona: PERSONA });
    if (!addrs.length) throw new Error("No address found");
    const res = await MilkAPI.request("/api/b2c/checkout", {
      method: "POST",
      body: {
        address_id: addrs[0].id,
        delivery_slot: document.getElementById("slotSelect").value,
        payment_method: document.getElementById("payMethod").value,
      },
      persona: PERSONA,
    });
    document.getElementById("checkoutMsg").textContent = `Order ${res.order_number} placed! Delivery OTP: ${res.delivery_otp}`;
    await Promise.all([loadCart(), loadOrders()]);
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
          (o) => `
      <div class="border rounded p-2.5 flex justify-between">
        <div>
          <div class="font-semibold">${o.order_number} <span class="text-sky-700">[${o.status}]</span></div>
          <div class="text-slate-500">Slot: ${o.delivery_slot} • Delivery OTP: <b>${o.delivery_otp}</b></div>
        </div>
        <div class="font-bold">₹${o.total_amount}</div>
      </div>`
        )
        .join("")
    : "No orders yet.";
}

async function createDailySub() {
  try {
    const addrs = await MilkAPI.request("/api/b2c/addresses", { persona: PERSONA });
    const today = new Date().toISOString().split("T")[0];
    await MilkAPI.request("/api/b2c/subscriptions", {
      method: "POST",
      body: {
        address_id: addrs[0].id,
        frequency: "daily",
        delivery_slot: "06:00-08:00",
        start_date: today,
        billing_method: "wallet",
        items: [{ variant_id: 1, quantity: 2 }],
      },
      persona: PERSONA,
    });
    await loadSubs();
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
          (s) => `
      <div class="border rounded p-2.5 flex justify-between items-center">
        <div>
          <div class="font-semibold">Sub #${s.id} (${s.frequency}) • ${s.status}</div>
          <div class="text-slate-500">Slot: ${s.delivery_slot} • Start: ${s.start_date}</div>
        </div>
        <button onclick="generateSubOrder()" class="bg-emerald-600 text-white px-2 py-1 rounded">Generate Today</button>
      </div>`
        )
        .join("")
    : "No active subscriptions.";
}

async function generateSubOrder() {
  const res = await MilkAPI.request("/api/b2c/subscriptions/generate-due", { method: "POST", persona: PERSONA });
  alert(`Generated ${res.generated_count} subscription order(s)`);
  await loadOrders();
}

updateBadge();
loadCatalog();
if (MilkAPI.getToken(PERSONA)) {
  loadCart();
  loadOrders();
  loadSubs();
}
