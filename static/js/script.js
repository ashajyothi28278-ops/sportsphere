/* SportSphere Frontend Application Logic */
(() => {
  "use strict";

  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

  function esc(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function fmtMoney(num) {
    return "$" + Number(num || 0).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  }

  function fmtDate(iso) {
    if (!iso) return "";
    const d = new Date(iso + (iso.length === 10 ? "T00:00:00" : ""));
    if (Number.isNaN(d.getTime())) return iso;
    return d.toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric" });
  }

  function toast(message, type = "success") {
    const container = $("#toastContainer");
    if (!container) return;
    const el = document.createElement("div");
    el.className = `toast ${type}`;
    el.textContent = message;
    container.appendChild(el);
    setTimeout(() => {
      el.style.opacity = "0";
      setTimeout(() => el.remove(), 250);
    }, 3600);
  }

  function setLoading(active) {
    const overlay = $("#loadingOverlay");
    if (overlay) overlay.classList.toggle("hidden", !active);
  }

  async function api(url, options = {}) {
    const cfg = {
      headers: { "Content-Type": "application/json", ...(options.headers || {}) },
      ...options,
    };
    const res = await fetch(url, cfg);
    let data = {};
    try {
      data = await res.json();
    } catch {
      data = {};
    }
    if (!res.ok) {
      throw new Error(data.error || `Request failed (${res.status})`);
    }
    return data;
  }

  function statusBadgeClass(status) {
    return `badge-${String(status || "").toLowerCase()}`;
  }

  function buildEventCard(ev) {
    const pct = Number(ev.occupancy_pct || 0);
    const statusLabel = String(ev.status || "ON_SALE").replace(/_/g, " ");
    return `
      <article class="event-card">
        <a href="/events/${encodeURIComponent(ev.event_id)}" class="event-card-media">
          <img src="${esc(ev.banner_image || "/static/images/hero-stadium.jpg")}" alt="${esc(ev.title)}" loading="lazy" />
          <div class="card-badge-row">
            <span class="badge badge-sport">${esc(ev.sport)}</span>
            <span class="badge ${statusBadgeClass(ev.status)}">${esc(statusLabel)}</span>
          </div>
        </a>
        <div class="event-card-body">
          <div class="event-card-league">${esc(ev.league || ev.sport)}</div>
          <h3 class="event-card-title">
            <a href="/events/${encodeURIComponent(ev.event_id)}">${esc(ev.title)}</a>
          </h3>
          <div class="event-card-meta">
            <span>&#128197; ${esc(fmtDate(ev.event_date))} &bull; ${esc(ev.event_time)}</span>
            <span>&#128205; ${esc(ev.venue)}, ${esc(ev.city)}</span>
            <span>&#127915; ${ev.total_remaining} of ${ev.total_capacity} seats left</span>
          </div>
          <div class="progress-bar" title="${pct}% sold">
            <div class="progress-fill" style="width: ${Math.min(100, pct)}%"></div>
          </div>
          <div class="event-card-foot">
            <div class="price-tag">
              <small>Starting from</small>
              <strong>${fmtMoney(ev.min_price)}</strong>
            </div>
            <a href="/events/${encodeURIComponent(ev.event_id)}" class="btn btn-sm btn-primary">
              ${ev.status === "SOLD_OUT" ? "View Details" : "Book Tickets"}
            </a>
          </div>
        </div>
      </article>
    `;
  }

  // Deterministic pseudo-QR SVG visual for e-tickets
  function buildQrSvg(code) {
    const size = 9;
    let seed = 0;
    for (let i = 0; i < code.length; i++) {
      seed = (seed * 31 + code.charCodeAt(i)) >>> 0;
    }
    let rects = "";
    for (let r = 0; r < size; r++) {
      for (let c = 0; c < size; c++) {
        const corner =
          (r < 2 && c < 2) ||
          (r < 2 && c >= size - 2) ||
          (r >= size - 2 && c < 2);
        seed = (seed * 1664525 + 1013904223) >>> 0;
        const on = corner || (seed & 1) === 1;
        if (on) {
          rects += `<rect x="${c * 8}" y="${r * 8}" width="7" height="7" rx="1" fill="#0a1124"/>`;
        }
      }
    }
    return `<svg viewBox="0 0 ${size * 8} ${size * 8}" width="76" height="76" aria-label="Ticket pass code">${rects}</svg>`;
  }

  // Global navigation & logout
  function initGlobal() {
    const toggle = $("#mobileNavToggle");
    const nav = $("#mainNav");
    if (toggle && nav) {
      toggle.addEventListener("click", () => {
        const open = nav.classList.toggle("open");
        toggle.setAttribute("aria-expanded", String(open));
      });
    }

    const logoutBtn = $("#logoutBtn");
    if (logoutBtn) {
      logoutBtn.addEventListener("click", async () => {
        try {
          await api("/api/auth/logout", { method: "POST" });
          toast("Signed out.");
          setTimeout(() => (window.location.href = "/"), 350);
        } catch (err) {
          toast(err.message, "error");
        }
      });
    }

    // Modal close handlers
    $$("[data-close-modal]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const id = btn.getAttribute("data-close-modal");
        const modal = document.getElementById(id);
        if (modal) modal.classList.add("hidden");
      });
    });
  }

  // ---------------------------------------------------------------------------
  // Page: Home
  // ---------------------------------------------------------------------------
  async function initHome() {
    try {
      const stats = await api("/api/stats");
      $("#statEvents").textContent = stats.total_events;
      $("#statAvailable").textContent = stats.tickets_available.toLocaleString();
      $("#statSold").textContent = stats.tickets_sold.toLocaleString();
      $("#statTeams").textContent = stats.teams_registered;
    } catch {
      /* non-fatal */
    }

    const grid = $("#homeEventsGrid");
    async function loadHomeEvents(sport = "all") {
      try {
        const data = await api(`/api/events?sport=${encodeURIComponent(sport)}`);
        if (!data.events.length) {
          grid.innerHTML = `<div class="empty-state">No events found for ${esc(sport)}.</div>`;
          return;
        }
        grid.innerHTML = data.events.slice(0, 6).map(buildEventCard).join("");
      } catch (err) {
        grid.innerHTML = `<div class="empty-state">${esc(err.message)}</div>`;
      }
    }

    await loadHomeEvents("all");

    $$("#homeSportPills .pill").forEach((pill) => {
      pill.addEventListener("click", () => {
        $$("#homeSportPills .pill").forEach((p) => p.classList.remove("active"));
        pill.classList.add("active");
        loadHomeEvents(pill.dataset.sport);
      });
    });

    const subForm = $("#snsSubscribeForm");
    if (subForm) {
      subForm.addEventListener("submit", async (e) => {
        e.preventDefault();
        const email = $("#subEmail").value.trim();
        const sport_interest = $("#subSport").value;
        try {
          setLoading(true);
          const resp = await api("/api/notifications/subscribe", {
            method: "POST",
            body: JSON.stringify({ email, sport_interest }),
          });
          toast(`${resp.message} (${resp.notification?.channel || "SNS"})`);
          subForm.reset();
        } catch (err) {
          toast(err.message, "error");
        } finally {
          setLoading(false);
        }
      });
    }
  }

  // ---------------------------------------------------------------------------
  // Page: Events Directory
  // ---------------------------------------------------------------------------
  async function initEvents() {
    const params = new URLSearchParams(window.location.search);
    const searchEl = $("#eventsSearch");
    const sportEl = $("#eventsSport");
    const cityEl = $("#eventsCity");
    const statusEl = $("#eventsStatus");
    const sortEl = $("#eventsSort");
    const grid = $("#eventsDirectoryGrid");
    const countLabel = $("#eventsCountLabel");

    if (params.get("q")) searchEl.value = params.get("q");
    if (params.get("sport")) sportEl.value = params.get("sport");
    if (params.get("status")) statusEl.value = params.get("status").toUpperCase();

    try {
      const stats = await api("/api/stats");
      (stats.cities || []).forEach((city) => {
        const opt = document.createElement("option");
        opt.value = city;
        opt.textContent = city;
        cityEl.appendChild(opt);
      });
    } catch {
      /* ignore */
    }

    async function fetchDirectory() {
      const qs = new URLSearchParams({
        q: searchEl.value.trim(),
        sport: sportEl.value,
        city: cityEl.value,
        status: statusEl.value,
        sort: sortEl.value,
      });
      try {
        const data = await api(`/api/events?${qs.toString()}`);
        countLabel.textContent = `Showing ${data.count} event${data.count === 1 ? "" : "s"}`;
        if (!data.events.length) {
          grid.innerHTML = `<div class="empty-state">No sports events match your filters. Try resetting filters.</div>`;
          return;
        }
        grid.innerHTML = data.events.map(buildEventCard).join("");
      } catch (err) {
        countLabel.textContent = "Unable to load events.";
        grid.innerHTML = `<div class="empty-state">${esc(err.message)}</div>`;
      }
    }

    let timer;
    searchEl.addEventListener("input", () => {
      clearTimeout(timer);
      timer = setTimeout(fetchDirectory, 250);
    });
    [sportEl, cityEl, statusEl, sortEl].forEach((el) => el.addEventListener("change", fetchDirectory));
    $("#resetFiltersBtn").addEventListener("click", () => {
      searchEl.value = "";
      sportEl.value = "all";
      cityEl.value = "all";
      statusEl.value = "ALL";
      sortEl.value = "date_asc";
      fetchDirectory();
    });

    await fetchDirectory();
  }

  // ---------------------------------------------------------------------------
  // Page: Event Detail & Booking
  // ---------------------------------------------------------------------------
  async function initEventDetail() {
    const hero = $(".event-hero");
    const eventId = hero?.dataset.eventId;
    if (!eventId) return;

    let currentEvent = null;
    let selectedTier = null;

    function recalcTotals() {
      const qty = Math.max(1, Math.min(10, parseInt($("#bookQuantity").value, 10) || 1));
      $("#bookQuantity").value = qty;
      if (!selectedTier) {
        $("#priceSubtotal").textContent = "$0.00";
        $("#priceFee").textContent = "$0.00";
        $("#priceTotal").textContent = "$0.00";
        return;
      }
      const sub = selectedTier.price * qty;
      const fee = sub * 0.05;
      $("#priceSubtotal").textContent = fmtMoney(sub);
      $("#priceFee").textContent = fmtMoney(fee);
      $("#priceTotal").textContent = fmtMoney(sub + fee);
    }

    function selectTier(tier) {
      if (!tier || tier.remaining <= 0) return;
      selectedTier = tier;
      $("#bookTierId").value = tier.tier_id;
      $$(".tier-card").forEach((c) => c.classList.toggle("selected", c.dataset.tierId === tier.tier_id));
      $$(".zone-btn").forEach((b) => b.classList.toggle("active", b.dataset.tierId === tier.tier_id));
      $("#selectedTierSummary").innerHTML = `
        <strong>${esc(tier.name)}</strong> (${esc(tier.zone)})<br/>
        <span class="muted">${fmtMoney(tier.price)} per ticket &bull; ${tier.remaining} remaining</span>
      `;
      $("#bookQuantity").max = Math.min(10, tier.remaining);
      if (Number($("#bookQuantity").value) > tier.remaining) {
        $("#bookQuantity").value = tier.remaining;
      }
      recalcTotals();
    }

    function renderEvent(ev) {
      currentEvent = ev;
      const badge = $("#detailStatusBadge");
      badge.className = `badge ${statusBadgeClass(ev.status)}`;
      badge.textContent = ev.status.replace(/_/g, " ");
      $("#detailRemainingChip").textContent = `${ev.total_remaining} seats left`;

      const teamsBox = $("#detailTeamsBox");
      teamsBox.innerHTML = (ev.teams || [])
        .map((t) => `<span class="team-pill">${esc(t)}</span>`)
        .join("");

      const mapEl = $("#stadiumZonesMap");
      const listEl = $("#detailTierList");
      mapEl.innerHTML = ev.ticket_tiers
        .map(
          (t) => `
          <button type="button" class="zone-btn ${t.remaining <= 0 ? "soldout" : ""}" data-tier-id="${esc(t.tier_id)}" ${t.remaining <= 0 ? "disabled" : ""}>
            ${esc(t.zone)} &bull; ${esc(t.name)} (${t.remaining})
          </button>
        `
        )
        .join("");

      listEl.innerHTML = ev.ticket_tiers
        .map(
          (t) => `
          <div class="tier-card ${t.remaining <= 0 ? "disabled" : ""}" data-tier-id="${esc(t.tier_id)}">
            <div>
              <strong>${esc(t.name)}</strong> <span class="badge badge-reg">${esc(t.zone)}</span>
              <div class="muted">${esc(t.perks || "")}</div>
              <small class="muted">${t.remaining} / ${t.capacity} available</small>
            </div>
            <div class="tier-price">${fmtMoney(t.price)}</div>
          </div>
        `
        )
        .join("");

      $$(".zone-btn, .tier-card").forEach((el) => {
        el.addEventListener("click", () => {
          const t = ev.ticket_tiers.find((x) => x.tier_id === el.dataset.tierId);
          selectTier(t);
        });
      });

      const firstAvail =
        (selectedTier && ev.ticket_tiers.find((t) => t.tier_id === selectedTier.tier_id && t.remaining > 0)) ||
        ev.ticket_tiers.find((t) => t.remaining > 0);
      if (firstAvail) {
        selectTier(firstAvail);
        $("#bookSubmitBtn").disabled = !["ON_SALE", "LIVE"].includes(ev.status);
      } else {
        $("#bookSubmitBtn").disabled = true;
        $("#selectedTierSummary").innerHTML = `<span class="muted">Sold out — no seats remaining.</span>`;
      }

      const updList = $("#detailUpdatesList");
      if (ev.updates && ev.updates.length) {
        updList.innerHTML = ev.updates
          .map(
            (u) => `
            <div class="update-item">
              <strong>${esc(u.title)}</strong>
              <p class="muted" style="margin:0.25rem 0;">${esc(u.message)}</p>
              <small class="muted">${new Date(u.created_at).toLocaleString()}</small>
            </div>
          `
          )
          .join("");
      } else {
        updList.innerHTML = `<p class="muted">No match-day alerts yet. Live announcements posted by organizers appear here.</p>`;
      }

      if (ev.registration_open) {
        $("#detailTeamRegPanel").classList.remove("hidden");
        const approved = ev.approved_teams || [];
        $("#detailApprovedTeams").innerHTML = approved.length
          ? approved.map((a) => `<span class="team-pill">${esc(a.team_name)} &bull; ${esc(a.category)}</span>`).join("")
          : `<p class="muted">Be the first squad to register for this tournament!</p>`;
      }
    }

    async function loadEvent() {
      try {
        const data = await api(`/api/events/${encodeURIComponent(eventId)}`);
        renderEvent(data.event);
      } catch (err) {
        toast(err.message, "error");
      }
    }

    await loadEvent();

    $("#qtyMinus").addEventListener("click", () => {
      $("#bookQuantity").value = Math.max(1, (parseInt($("#bookQuantity").value, 10) || 1) - 1);
      recalcTotals();
    });
    $("#qtyPlus").addEventListener("click", () => {
      const max = selectedTier ? Math.min(10, selectedTier.remaining) : 10;
      $("#bookQuantity").value = Math.min(max, (parseInt($("#bookQuantity").value, 10) || 1) + 1);
      recalcTotals();
    });
    $("#bookQuantity").addEventListener("input", recalcTotals);

    $("#bookingForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      if (!selectedTier || !currentEvent) {
        toast("Please select a ticket tier first.", "error");
        return;
      }
      const payload = {
        event_id: currentEvent.event_id,
        tier_id: selectedTier.tier_id,
        quantity: parseInt($("#bookQuantity").value, 10) || 1,
        user_name: $("#bookName").value.trim(),
        user_email: $("#bookEmail").value.trim(),
        user_phone: $("#bookPhone").value.trim(),
        payment_method: $("#bookPayment").value,
      };
      try {
        setLoading(true);
        const resp = await api("/api/bookings", {
          method: "POST",
          body: JSON.stringify(payload),
        });
        const b = resp.booking;
        $("#bookingModalBody").innerHTML = `
          <div style="text-align:center; margin-bottom:1rem;">
            <div class="qr-box" style="display:inline-block; border:1px solid #e2e8f0;">${buildQrSvg(b.ticket_code)}</div>
            <div style="margin-top:0.5rem; font-family:monospace; font-weight:700; font-size:1.15rem;">${esc(b.ticket_code)}</div>
          </div>
          <p><strong>${esc(b.event_title)}</strong></p>
          <p class="muted">${esc(b.venue)} &bull; ${esc(fmtDate(b.event_date))} at ${esc(b.event_time)}</p>
          <p><strong>Tier:</strong> ${esc(b.tier_name)} &times; ${b.quantity}</p>
          <p><strong>Assigned Seats:</strong> ${esc((b.seats || []).join(", "))}</p>
          <p><strong>Total Paid:</strong> ${fmtMoney(b.total_amount)}</p>
          <div class="info-banner" style="margin-top:0.85rem; margin-bottom:0;">
            <span><strong>SNS Alert:</strong> ${esc(resp.notification?.status || "DELIVERED")} (${esc(resp.notification?.channel || "SNS")})</span>
          </div>
        `;
        $("#bookingSuccessModal").classList.remove("hidden");
        toast(`Booking confirmed! Code: ${b.ticket_code}`);
        await loadEvent();
      } catch (err) {
        toast(err.message, "error");
      } finally {
        setLoading(false);
      }
    });
  }

  // ---------------------------------------------------------------------------
  // Page: My Tickets
  // ---------------------------------------------------------------------------
  async function initTickets() {
    let allBookings = [];
    let currentFilter = "ALL";
    const container = $("#ticketsContainer");

    function renderBookings() {
      const rows =
        currentFilter === "ALL"
          ? allBookings
          : allBookings.filter((b) => b.status === currentFilter);

      if (!rows.length) {
        container.innerHTML = `<div class="empty-state">No ticket passes to display. <a href="/events" style="color:var(--primary); font-weight:600;">Browse live events &rarr;</a></div>`;
        return;
      }

      container.innerHTML = rows
        .map(
          (b) => `
          <article class="ticket-pass ${b.status === "CANCELLED" ? "cancelled" : ""}">
            <div class="ticket-pass-main">
              <div style="display:flex; justify-content:space-between; align-items:center; gap:0.5rem; margin-bottom:0.4rem;">
                <span class="badge badge-sport">${esc(b.sport)}</span>
                <span class="badge ${statusBadgeClass(b.status)}">${esc(b.status)}</span>
              </div>
              <h3>${esc(b.event_title)}</h3>
              <p class="muted">${esc(b.venue)} &bull; ${esc(fmtDate(b.event_date))} at ${esc(b.event_time)}</p>
              <div class="ticket-meta">
                <div><span>Holder</span>${esc(b.user_name)}</div>
                <div><span>Tier</span>${esc(b.tier_name)} (&times;${b.quantity})</div>
                <div><span>Seats</span>${esc((b.seats || []).join(", "))}</div>
                <div><span>Total</span>${fmtMoney(b.total_amount)}</div>
              </div>
              <div class="btn-row no-print">
                <button type="button" class="btn btn-sm btn-outline" onclick="window.print()">Print Pass</button>
                ${
                  b.status === "CONFIRMED"
                    ? `<button type="button" class="btn btn-sm btn-danger" data-cancel-id="${esc(b.booking_id)}" data-cancel-code="${esc(b.ticket_code)}">Cancel Booking</button>`
                    : ""
                }
              </div>
            </div>
            <div class="ticket-pass-stub">
              <div class="qr-box">${buildQrSvg(b.ticket_code)}</div>
              <div class="ticket-code">${esc(b.ticket_code)}</div>
              <small style="opacity:0.75;">${esc(b.zone || "GA")} GATE</small>
            </div>
          </article>
        `
        )
        .join("");

      $$("[data-cancel-id]", container).forEach((btn) => {
        btn.addEventListener("click", async () => {
          const id = btn.dataset.cancelId;
          const code = btn.dataset.cancelCode;
          if (!confirm(`Cancel ticket ${code} and release seats back to inventory?`)) return;
          try {
            setLoading(true);
            await api(`/api/bookings/${encodeURIComponent(id)}/cancel`, {
              method: "POST",
              body: JSON.stringify({ ticket_code: code }),
            });
            toast(`Booking ${code} cancelled and seats restored.`);
            const target = allBookings.find((x) => x.booking_id === id);
            if (target) target.status = "CANCELLED";
            renderBookings();
          } catch (err) {
            toast(err.message, "error");
          } finally {
            setLoading(false);
          }
        });
      });
    }

    async function loadMine() {
      try {
        const data = await api("/api/bookings");
        allBookings = data.bookings || [];
        renderBookings();
      } catch (err) {
        toast(err.message, "error");
      }
    }

    $("#ticketLookupForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      const code = $("#ticketCodeInput").value.trim().toUpperCase();
      if (!code) return;
      try {
        setLoading(true);
        const data = await api(`/api/bookings?ticket_code=${encodeURIComponent(code)}`);
        allBookings = data.bookings || [];
        if (!allBookings.length) {
          toast(`No booking found with code ${code}`, "info");
        } else {
          toast(`Verified pass ${code}!`);
        }
        renderBookings();
      } catch (err) {
        toast(err.message, "error");
      } finally {
        setLoading(false);
      }
    });

    const showMyBtn = $("#showMyBookingsBtn");
    if (showMyBtn) showMyBtn.addEventListener("click", loadMine);

    $$("#ticketStatusFilters .pill").forEach((pill) => {
      pill.addEventListener("click", () => {
        $$("#ticketStatusFilters .pill").forEach((p) => p.classList.remove("active"));
        pill.classList.add("active");
        currentFilter = pill.dataset.filter;
        renderBookings();
      });
    });

    await loadMine();
  }

  // ---------------------------------------------------------------------------
  // Page: Team / Athlete Registration
  // ---------------------------------------------------------------------------
  async function initRegisterTeam() {
    const selectEl = $("#regEventId");
    const listEl = $("#registrationsList");
    const params = new URLSearchParams(window.location.search);
    const preselect = params.get("event_id") || "";

    try {
      const data = await api("/api/events?registration_open=true");
      if (!data.events.length) {
        selectEl.innerHTML = `<option value="">No tournaments currently open</option>`;
      } else {
        selectEl.innerHTML = data.events
          .map(
            (ev) =>
              `<option value="${esc(ev.event_id)}" ${ev.event_id === preselect ? "selected" : ""}>${esc(ev.title)} (${esc(ev.sport)} &bull; ${esc(fmtDate(ev.event_date))})</option>`
          )
          .join("");
      }
    } catch (err) {
      toast(err.message, "error");
    }

    async function loadRegistrations() {
      try {
        const data = await api("/api/registrations");
        const regs = data.registrations || [];
        $("#regListSubtitle").textContent = data.public_view
          ? "Showing approved squads (sign in to view your pending entries)"
          : `${regs.length} registration record(s)`;
        if (!regs.length) {
          listEl.innerHTML = `<p class="muted">No team entries found yet.</p>`;
          return;
        }
        listEl.innerHTML = regs
          .map(
            (r) => `
            <div class="reg-item">
              <div class="reg-item-head">
                <strong>${esc(r.team_name)}</strong>
                <span class="badge ${statusBadgeClass(r.status)}">${esc(r.status)}</span>
              </div>
              <div class="muted">${esc(r.event_title)}</div>
              <div class="muted" style="font-size:0.82rem; margin-top:0.25rem;">
                ${esc(r.sport)} &bull; ${esc(r.category)} &bull; Roster: ${r.roster_size}
              </div>
            </div>
          `
          )
          .join("");
      } catch (err) {
        listEl.innerHTML = `<p class="muted">${esc(err.message)}</p>`;
      }
    }

    $("#teamRegistrationForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      const payload = {
        event_id: selectEl.value,
        team_name: $("#regTeamName").value.trim(),
        category: $("#regCategory").value.trim(),
        captain_name: $("#regCaptain").value.trim(),
        roster_size: parseInt($("#regRosterSize").value, 10) || 1,
        contact_email: $("#regEmail").value.trim(),
        contact_phone: $("#regPhone").value.trim(),
        roster_names: $("#regRosterNames").value.trim(),
        seed_note: $("#regSeedNote").value.trim(),
      };
      try {
        setLoading(true);
        const resp = await api("/api/registrations", {
          method: "POST",
          body: JSON.stringify(payload),
        });
        toast(resp.message);
        $("#regTeamName").value = "";
        $("#regRosterNames").value = "";
        $("#regSeedNote").value = "";
        await loadRegistrations();
      } catch (err) {
        toast(err.message, "error");
      } finally {
        setLoading(false);
      }
    });

    await loadRegistrations();
  }

  // ---------------------------------------------------------------------------
  // Page: Login / Register
  // ---------------------------------------------------------------------------
  function initLogin() {
    const loginForm = $("#loginForm");
    const regForm = $("#registerForm");
    const nextUrl = new URLSearchParams(window.location.search).get("next") || "";

    $$(".auth-tab").forEach((tab) => {
      tab.addEventListener("click", () => {
        $$(".auth-tab").forEach((t) => t.classList.remove("active"));
        tab.classList.add("active");
        const mode = tab.dataset.authMode;
        loginForm.classList.toggle("hidden", mode !== "login");
        regForm.classList.toggle("hidden", mode !== "register");
      });
    });

    $$("[data-fill-email]").forEach((btn) => {
      btn.addEventListener("click", () => {
        $("#loginEmail").value = btn.dataset.fillEmail;
        $("#loginPassword").value = btn.dataset.fillPass;
      });
    });

    loginForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        setLoading(true);
        const resp = await api("/api/auth/login", {
          method: "POST",
          body: JSON.stringify({
            email: $("#loginEmail").value.trim(),
            password: $("#loginPassword").value,
          }),
        });
        toast(resp.message);
        const dest = nextUrl || (resp.user.role === "organizer" ? "/admin" : "/tickets");
        setTimeout(() => (window.location.href = dest), 350);
      } catch (err) {
        toast(err.message, "error");
      } finally {
        setLoading(false);
      }
    });

    regForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        setLoading(true);
        const resp = await api("/api/auth/register", {
          method: "POST",
          body: JSON.stringify({
            name: $("#regName").value.trim(),
            email: $("#regUserEmail").value.trim(),
            phone: $("#regUserPhone").value.trim(),
            favorite_sport: $("#regFavSport").value,
            password: $("#regUserPassword").value,
          }),
        });
        toast(resp.message);
        setTimeout(() => (window.location.href = nextUrl || "/tickets"), 350);
      } catch (err) {
        toast(err.message, "error");
      } finally {
        setLoading(false);
      }
    });
  }

  // ---------------------------------------------------------------------------
  // Page: Organizer Admin Console
  // ---------------------------------------------------------------------------
  async function initAdmin() {
    const quickBtn = $("#quickOrganizerLoginBtn");
    if (quickBtn) {
      quickBtn.addEventListener("click", async () => {
        try {
          setLoading(true);
          await api("/api/auth/login", {
            method: "POST",
            body: JSON.stringify({
              email: "organizer@sportsphere.cloud",
              password: "Organizer@2026",
            }),
          });
          window.location.reload();
        } catch (err) {
          toast(err.message, "error");
          setLoading(false);
        }
      });
      return;
    }

    if (!window.SPORTSPHERE_USER || window.SPORTSPHERE_USER.role !== "organizer") return;

    let cachedEvents = [];

    // Tabs
    $$(".tab-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        $$(".tab-btn").forEach((b) => b.classList.remove("active"));
        $$(".tab-pane").forEach((p) => p.classList.remove("active"));
        btn.classList.add("active");
        document.getElementById(`tab-${btn.dataset.tab}`).classList.add("active");
      });
    });

    function addTierRow(tier = {}) {
      const wrap = $("#tierRowsContainer");
      const row = document.createElement("div");
      row.className = "tier-editor-row";
      row.innerHTML = `
        <input type="text" class="t-name" placeholder="Tier name" value="${esc(tier.name || "")}" required />
        <input type="text" class="t-zone" placeholder="Zone" maxlength="3" value="${esc(tier.zone || "GA")}" required />
        <input type="number" class="t-price" placeholder="Price" min="0" step="0.01" value="${tier.price ?? 50}" required />
        <input type="number" class="t-cap" placeholder="Cap" min="1" value="${tier.capacity ?? 100}" required />
        <input type="text" class="t-perks" placeholder="Perks" value="${esc(tier.perks || "")}" />
        <button type="button" class="btn btn-sm btn-danger remove-tier-btn">&times;</button>
      `;
      row.dataset.tierId = tier.tier_id || "";
      row.dataset.remaining = tier.remaining ?? "";
      row.querySelector(".remove-tier-btn").addEventListener("click", () => {
        if ($$("#tierRowsContainer .tier-editor-row").length > 1) row.remove();
      });
      wrap.appendChild(row);
    }

    function openEventModal(ev = null) {
      $("#eventModalTitle").textContent = ev ? "Edit Sports Event" : "Create Sports Event";
      $("#evId").value = ev ? ev.event_id : "";
      $("#evTitle").value = ev ? ev.title : "";
      $("#evSport").value = ev ? ev.sport : "Football";
      $("#evLeague").value = ev ? ev.league : "";
      $("#evStatus").value = ev ? ev.status : "ON_SALE";
      $("#evVenue").value = ev ? ev.venue : "";
      $("#evCity").value = ev ? ev.city : "";
      $("#evDate").value = ev ? ev.event_date : new Date(Date.now() + 86400000 * 14).toISOString().slice(0, 10);
      $("#evTime").value = ev ? ev.event_time : "19:00";
      $("#evTeams").value = ev ? (ev.teams || []).join(", ") : "";
      $("#evDesc").value = ev ? ev.description : "";
      $("#evFeatured").checked = ev ? Boolean(ev.featured) : false;
      $("#evRegOpen").checked = ev ? Boolean(ev.registration_open) : false;
      $("#tierRowsContainer").innerHTML = "";
      if (ev && ev.ticket_tiers?.length) {
        ev.ticket_tiers.forEach((t) => addTierRow(t));
      } else {
        addTierRow({ name: "VIP Hospitality", zone: "VIP", price: 200, capacity: 40, perks: "Lounge & priority gate" });
        addTierRow({ name: "General Admission", zone: "GA", price: 45, capacity: 200, perks: "Standard seating" });
      }
      $("#eventFormModal").classList.remove("hidden");
    }

    $("#openCreateEventBtn")?.addEventListener("click", () => openEventModal(null));
    $("#openCreateEventBtn2")?.addEventListener("click", () => openEventModal(null));
    $("#addTierRowBtn").addEventListener("click", () => addTierRow());

    async function refreshAll() {
      try {
        const [ov, evData, bkData, regData, ntfData] = await Promise.all([
          api("/api/admin/overview"),
          api("/api/events"),
          api("/api/bookings?scope=all"),
          api("/api/registrations?scope=all"),
          api("/api/notifications"),
        ]);

        // KPIs
        $("#kpiRevenue").textContent = fmtMoney(ov.kpis.total_revenue);
        $("#kpiTickets").textContent = ov.kpis.tickets_sold;
        $("#kpiEvents").textContent = ov.kpis.active_events;
        $("#kpiPendingRegs").textContent = ov.kpis.pending_registrations;
        $("#kpiNotifs").textContent = ov.kpis.notifications_sent;

        // Revenue chart
        const revEntries = Object.entries(ov.revenue_by_sport || {});
        const maxRev = Math.max(1, ...revEntries.map(([, v]) => v));
        $("#revenueChart").innerHTML = revEntries
          .map(
            ([sport, val]) => `
            <div class="bar-row">
              <strong>${esc(sport)}</strong>
              <div class="bar-track"><div class="bar-fill" style="width:${(val / maxRev) * 100}%"></div></div>
              <span style="text-align:right;">${fmtMoney(val)}</span>
            </div>
          `
          )
          .join("");

        // Occupancy chart
        $("#occupancyChart").innerHTML = (ov.capacity_by_event || [])
          .map(
            (c) => `
            <div>
              <div class="occ-item-head">
                <strong>${esc(c.title)}</strong>
                <span>${c.sold}/${c.capacity} (${c.occupancy_pct}%)</span>
              </div>
              <div class="progress-bar"><div class="progress-fill" style="width:${Math.min(100, c.occupancy_pct)}%"></div></div>
            </div>
          `
          )
          .join("");

        // Diagnostics
        const d = ov.diagnostics || {};
        $("#cloudDiagnosticsGrid").innerHTML = `
          <div class="diag-item"><span>Active Mode</span><strong>${esc(String(d.active_mode).toUpperCase())}</strong></div>
          <div class="diag-item"><span>AWS Region</span><strong>${esc(d.region)}</strong></div>
          <div class="diag-item"><span>Auth Source</span><strong>${esc(d.credential_source)}</strong></div>
          <div class="diag-item"><span>SNS Topic</span><strong>${esc(d.sns_topic_arn)}</strong></div>
          <div class="diag-item" style="grid-column:1 / -1;"><span>Status Details</span><strong>${esc(d.reason)}</strong></div>
          <div class="diag-item" style="grid-column:1 / -1;"><span>Configured DynamoDB Tables</span>
            <strong>${esc(Object.values(d.tables || {}).join(" • "))}</strong>
          </div>
        `;

        // Events table
        cachedEvents = evData.events || [];
        const bcSelect = $("#bcEventId");
        bcSelect.innerHTML =
          `<option value="">All SportSphere Subscribers</option>` +
          cachedEvents.map((e) => `<option value="${esc(e.event_id)}">${esc(e.title)}</option>`).join("");

        $("#adminEventsTbody").innerHTML = cachedEvents
          .map(
            (ev) => `
            <tr>
              <td><strong>${esc(ev.title)}</strong><div class="muted">${esc(ev.event_id)}</div></td>
              <td>${esc(ev.sport)}</td>
              <td>${esc(fmtDate(ev.event_date))} ${esc(ev.event_time)}<div class="muted">${esc(ev.venue)}, ${esc(ev.city)}</div></td>
              <td>${ev.tickets_sold} / ${ev.total_capacity}</td>
              <td><span class="badge ${statusBadgeClass(ev.status)}">${esc(ev.status)}</span></td>
              <td>
                <div class="action-group">
                  <button type="button" class="btn btn-sm btn-outline" data-edit-ev="${esc(ev.event_id)}">Edit</button>
                  <button type="button" class="btn btn-sm btn-outline" data-upd-ev="${esc(ev.event_id)}">Alert</button>
                  <button type="button" class="btn btn-sm btn-danger" data-del-ev="${esc(ev.event_id)}">Delete</button>
                </div>
              </td>
            </tr>
          `
          )
          .join("");

        $$("[data-edit-ev]").forEach((btn) =>
          btn.addEventListener("click", () => {
            const ev = cachedEvents.find((x) => x.event_id === btn.dataset.editEv);
            if (ev) openEventModal(ev);
          })
        );
        $$("[data-upd-ev]").forEach((btn) =>
          btn.addEventListener("click", () => {
            $("#updEventId").value = btn.dataset.updEv;
            $("#updTitle").value = "";
            $("#updMessage").value = "";
            $("#updateEventModal").classList.remove("hidden");
          })
        );
        $$("[data-del-ev]").forEach((btn) =>
          btn.addEventListener("click", async () => {
            const id = btn.dataset.delEv;
            if (!confirm(`Delete event ${id}?`)) return;
            try {
              setLoading(true);
              await api(`/api/events/${encodeURIComponent(id)}`, { method: "DELETE" });
              toast("Event deleted.");
              await refreshAll();
            } catch (err) {
              toast(err.message, "error");
            } finally {
              setLoading(false);
            }
          })
        );

        // Bookings table
        $("#adminBookingsTbody").innerHTML = (bkData.bookings || [])
          .map(
            (b) => `
            <tr>
              <td><code>${esc(b.ticket_code)}</code></td>
              <td><strong>${esc(b.user_name)}</strong><div class="muted">${esc(b.user_email)}</div></td>
              <td>${esc(b.event_title)}<div class="muted">${esc(b.tier_name)} (&times;${b.quantity})</div></td>
              <td>${esc((b.seats || []).join(", "))}</td>
              <td>${fmtMoney(b.total_amount)}</td>
              <td><span class="badge ${statusBadgeClass(b.status)}">${esc(b.status)}</span></td>
              <td>
                ${
                  b.status === "CONFIRMED"
                    ? `<button type="button" class="btn btn-sm btn-danger" data-admin-cancel="${esc(b.booking_id)}">Cancel</button>`
                    : "—"
                }
              </td>
            </tr>
          `
          )
          .join("");

        $$("[data-admin-cancel]").forEach((btn) =>
          btn.addEventListener("click", async () => {
            if (!confirm("Cancel this booking and restore seats?")) return;
            try {
              setLoading(true);
              await api(`/api/bookings/${encodeURIComponent(btn.dataset.adminCancel)}/cancel`, {
                method: "POST",
                body: JSON.stringify({}),
              });
              toast("Booking cancelled.");
              await refreshAll();
            } catch (err) {
              toast(err.message, "error");
            } finally {
              setLoading(false);
            }
          })
        );

        // Registrations table
        $("#adminRegsTbody").innerHTML = (regData.registrations || [])
          .map(
            (r) => `
            <tr>
              <td><strong>${esc(r.team_name)}</strong><div class="muted">${esc(r.sport)}</div></td>
              <td>${esc(r.event_title)}</td>
              <td>${esc(r.category)}</td>
              <td>${esc(r.captain_name)}<div class="muted">${esc(r.contact_email)}</div></td>
              <td>${r.roster_size}</td>
              <td><span class="badge ${statusBadgeClass(r.status)}">${esc(r.status)}</span></td>
              <td>
                <div class="action-group">
                  <button type="button" class="btn btn-sm btn-success" data-reg-status="APPROVED" data-reg-id="${esc(r.registration_id)}">Approve</button>
                  <button type="button" class="btn btn-sm btn-danger" data-reg-status="REJECTED" data-reg-id="${esc(r.registration_id)}">Reject</button>
                </div>
              </td>
            </tr>
          `
          )
          .join("");

        $$("[data-reg-status]").forEach((btn) =>
          btn.addEventListener("click", async () => {
            try {
              setLoading(true);
              await api(`/api/registrations/${encodeURIComponent(btn.dataset.regId)}/status`, {
                method: "PUT",
                body: JSON.stringify({ status: btn.dataset.regStatus }),
              });
              toast(`Team marked ${btn.dataset.regStatus} & SNS alert sent.`);
              await refreshAll();
            } catch (err) {
              toast(err.message, "error");
            } finally {
              setLoading(false);
            }
          })
        );

        // Notifications log
        $("#adminNotifsList").innerHTML = (ntfData.notifications || [])
          .map(
            (n) => `
            <div class="notif-card">
              <div style="display:flex; justify-content:space-between; gap:0.5rem; margin-bottom:0.2rem;">
                <strong>${esc(n.subject)}</strong>
                <span class="badge badge-reg">${esc(n.event_type)}</span>
              </div>
              <p style="margin:0.2rem 0;">${esc(n.message)}</p>
              <small class="muted">${esc(n.channel)} &bull; ${esc(n.status)} &bull; To: ${esc(n.recipient)} &bull; ${new Date(n.created_at).toLocaleString()}</small>
            </div>
          `
          )
          .join("");
      } catch (err) {
        toast(err.message, "error");
      }
    }

    // Event save form
    $("#adminEventForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      const tiers = $$("#tierRowsContainer .tier-editor-row").map((row) => {
        const cap = parseInt(row.querySelector(".t-cap").value, 10) || 1;
        const oldRem = row.dataset.remaining;
        return {
          tier_id: row.dataset.tierId || undefined,
          name: row.querySelector(".t-name").value.trim(),
          zone: row.querySelector(".t-zone").value.trim().toUpperCase(),
          price: parseFloat(row.querySelector(".t-price").value) || 0,
          capacity: cap,
          remaining: oldRem !== "" ? Math.min(cap, parseInt(oldRem, 10)) : cap,
          perks: row.querySelector(".t-perks").value.trim(),
        };
      });

      const payload = {
        title: $("#evTitle").value.trim(),
        sport: $("#evSport").value,
        league: $("#evLeague").value.trim(),
        status: $("#evStatus").value,
        venue: $("#evVenue").value.trim(),
        city: $("#evCity").value.trim(),
        event_date: $("#evDate").value,
        event_time: $("#evTime").value,
        teams: $("#evTeams").value,
        description: $("#evDesc").value.trim(),
        featured: $("#evFeatured").checked,
        registration_open: $("#evRegOpen").checked,
        ticket_tiers: tiers,
      };
      const id = $("#evId").value;
      try {
        setLoading(true);
        if (id) {
          await api(`/api/events/${encodeURIComponent(id)}`, { method: "PUT", body: JSON.stringify(payload) });
          toast("Event updated.");
        } else {
          await api("/api/events", { method: "POST", body: JSON.stringify(payload) });
          toast("Event created & published!");
        }
        $("#eventFormModal").classList.add("hidden");
        await refreshAll();
      } catch (err) {
        toast(err.message, "error");
      } finally {
        setLoading(false);
      }
    });

    // Live match update form
    $("#postUpdateForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      const id = $("#updEventId").value;
      try {
        setLoading(true);
        await api(`/api/events/${encodeURIComponent(id)}/updates`, {
          method: "POST",
          body: JSON.stringify({
            title: $("#updTitle").value.trim(),
            message: $("#updMessage").value.trim(),
          }),
        });
        toast("Live update posted and SNS alert dispatched.");
        $("#updateEventModal").classList.add("hidden");
        await refreshAll();
      } catch (err) {
        toast(err.message, "error");
      } finally {
        setLoading(false);
      }
    });

    // Broadcast SNS form
    $("#snsBroadcastForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        setLoading(true);
        await api("/api/notifications/broadcast", {
          method: "POST",
          body: JSON.stringify({
            event_id: $("#bcEventId").value,
            subject: $("#bcSubject").value.trim(),
            message: $("#bcMessage").value.trim(),
            recipient: $("#bcEventId").value ? `event:${$("#bcEventId").value}` : "all-subscribers",
          }),
        });
        toast("SNS notification broadcast dispatched!");
        $("#bcSubject").value = "";
        $("#bcMessage").value = "";
        await refreshAll();
      } catch (err) {
        toast(err.message, "error");
      } finally {
        setLoading(false);
      }
    });

    await refreshAll();
  }

  // Bootstrap
  document.addEventListener("DOMContentLoaded", () => {
    initGlobal();
    const page = document.body.dataset.page;
    if (page === "home") initHome();
    else if (page === "events") initEvents();
    else if (page === "event_detail") initEventDetail();
    else if (page === "tickets") initTickets();
    else if (page === "register_team") initRegisterTeam();
    else if (page === "login") initLogin();
    else if (page === "admin") initAdmin();
  });
})();
