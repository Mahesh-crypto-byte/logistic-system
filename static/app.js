"use strict";

const PAGE_META = {
    dashboard: { title: "Dashboard Overview", eyebrow: "Operations Deck" },
    connect: { title: "Service Provider Hub", eyebrow: "Partner Directory" },
    loadloop: { title: "Shared Logistics Capacity", eyebrow: "LOADLOOP Pool" },
    coordinate: { title: "Shipment Coordination", eyebrow: "Execution & Quotes" },
    routerescue: { title: "Disruption Management", eyebrow: "ROUTERESCUE Triage" },
    telemetry: { title: "Weather & Vehicle Telemetry", eyebrow: "Live IoT Sensors" },
    insights: { title: "Business Insights", eyebrow: "Freight Analytics" },
};

let currentUser = null;
let toastTimer = null;
let knownCorridors = [];
let lastCalculatedFreight = null;
let telemetryStreamTimer = null;
let telemetryItems = [];

function escapeHtml(value) {
    return String(value ?? "")
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;")
        .replace(/'/g, "&#39;");
}

function formatINR(amount) {
    return "₹" + Number(amount || 0).toLocaleString("en-IN");
}

function getInitials(name) {
    const parts = String(name || "U").trim().split(/\s+/).filter(Boolean);
    if (parts.length === 1) return parts[0].slice(0, 2).toUpperCase();
    return (parts[0][0] + parts[parts.length - 1][0]).toUpperCase();
}

function statusBadgeClass(status) {
    switch (status) {
        case "Delivered":
        case "Accepted":
        case "Resolved":
        case "Optimal":
        case "Active":
        case "Clear":
            return "badge-green";
        case "In Transit":
        case "Quoted":
        case "Light Rain":
            return "badge-teal";
        case "Processing":
        case "Pending":
        case "Medium":
        case "Attention Needed":
        case "Gusty Winds":
        case "Fog / Low Visibility":
            return "badge-amber";
        case "Disrupted":
        case "Cancelled":
        case "High":
        case "Critical":
        case "Heavy Monsoon":
        case "Heatwave":
        case "Alert":
            return "badge-danger";
        default:
            return "badge-neutral";
    }
}

function renderEmptyState(title, message) {
    return `
        <div class="empty-state">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
                <rect x="3" y="4" width="18" height="16" rx="2"/><path d="M3 10h18"/>
            </svg>
            <h4>${escapeHtml(title)}</h4>
            <p>${escapeHtml(message)}</p>
        </div>
    `;
}

function showToast(message, isError = false) {
    const toast = document.getElementById("toast");
    toast.textContent = message;
    toast.classList.remove("hidden", "error");
    if (isError) {
        toast.classList.add("error");
    }
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => {
        toast.classList.add("hidden");
    }, 3800);
}

async function apiRequest(path, options = {}) {
    const config = {
        method: options.method || "GET",
        credentials: "same-origin",
        headers: {
            "Content-Type": "application/json",
            ...(options.headers || {}),
        },
    };
    if (options.body !== undefined) {
        config.body = JSON.stringify(options.body);
    }

    const response = await fetch(path, config);
    const data = await response.json().catch(() => ({}));

    if (response.status === 401 && !options.skipAuthRedirect) {
        handleSessionExpired();
        throw new Error(data.error || "Session expired. Please sign in.");
    }

    if (!response.ok) {
        const err = new Error(data.error || "Request failed.");
        err.status = response.status;
        throw err;
    }

    return data;
}

/* ---------- Mobile Navigation Drawer ---------- */

function openMobileSidebar() {
    document.getElementById("sidebar").classList.add("is-open");
    document.getElementById("sidebarBackdrop").classList.add("is-open");
}

function closeMobileSidebar() {
    document.getElementById("sidebar").classList.remove("is-open");
    document.getElementById("sidebarBackdrop").classList.remove("is-open");
}

/* ---------- Authentication & Authorization ---------- */

function switchAuthTab(tab) {
    const isLogin = tab === "login";
    const tabLogin = document.getElementById("tabLogin");
    const tabRegister = document.getElementById("tabRegister");

    tabLogin.classList.toggle("active", isLogin);
    tabLogin.setAttribute("aria-selected", String(isLogin));

    tabRegister.classList.toggle("active", !isLogin);
    tabRegister.setAttribute("aria-selected", String(!isLogin));

    document.getElementById("loginForm").classList.toggle("hidden", !isLogin);
    document.getElementById("registerForm").classList.toggle("hidden", isLogin);
    hideAuthError();
}

function showAuthError(msg) {
    const box = document.getElementById("authError");
    box.textContent = msg;
    box.classList.remove("hidden");
}

function hideAuthError() {
    const box = document.getElementById("authError");
    box.textContent = "";
    box.classList.add("hidden");
}

function fillDemoCredentials(email, password) {
    switchAuthTab("login");
    document.getElementById("loginEmail").value = email;
    document.getElementById("loginPassword").value = password;
}

async function handleLogin(event) {
    event.preventDefault();
    hideAuthError();
    const email = document.getElementById("loginEmail").value.trim();
    const password = document.getElementById("loginPassword").value;

    try {
        const data = await apiRequest("/api/auth/login", {
            method: "POST",
            body: { email, password },
            skipAuthRedirect: true,
        });
        onAuthenticated(data.user);
        showToast("Signed in as " + data.user.name);
    } catch (err) {
        showAuthError(err.message);
    }
}

async function handleRegister(event) {
    event.preventDefault();
    hideAuthError();
    const name = document.getElementById("regName").value.trim();
    const business_name = document.getElementById("regBusiness").value.trim();
    const email = document.getElementById("regEmail").value.trim();
    const password = document.getElementById("regPassword").value;

    try {
        const data = await apiRequest("/api/auth/register", {
            method: "POST",
            body: { name, business_name, email, password },
            skipAuthRedirect: true,
        });
        onAuthenticated(data.user);
        showToast("Account created! Welcome, " + data.user.name);
    } catch (err) {
        showAuthError(err.message);
    }
}

async function handleLogout() {
    try {
        await apiRequest("/api/auth/logout", {
            method: "POST",
            skipAuthRedirect: true,
        });
    } catch (_) {
        // Ignore network errors on logout and reset UI state.
    }
    handleSessionExpired();
    showToast("Signed out.");
}

function handleSessionExpired() {
    currentUser = null;
    stopTelemetryStream();
    closeMobileSidebar();
    closeShareModal();
    document.getElementById("appShell").classList.add("hidden");
    document.getElementById("authShell").classList.remove("hidden");
}

function onAuthenticated(user) {
    currentUser = user;
    document.getElementById("authShell").classList.add("hidden");
    document.getElementById("appShell").classList.remove("hidden");

    document.getElementById("topbarAvatar").textContent = getInitials(user.name);
    document.getElementById("topbarUser").textContent = user.business_name;

    const roleEl = document.getElementById("topbarRole");
    roleEl.textContent = user.role;
    roleEl.classList.toggle("is-admin", user.role === "admin");

    document.getElementById("welcomeHeading").textContent =
        "Welcome back, " + user.name;

    document
        .getElementById("adminAddProviderCard")
        .classList.toggle("hidden", user.role !== "admin");

    const cargoBusinessInput = document.getElementById("cargoBusiness");
    if (cargoBusinessInput && !cargoBusinessInput.value) {
        cargoBusinessInput.value = user.business_name;
    }

    navigateToPage("dashboard");
}

async function initAuth() {
    try {
        const data = await apiRequest("/api/auth/me", { skipAuthRedirect: true });
        onAuthenticated(data.user);
    } catch (_) {
        handleSessionExpired();
    }
}

/* ---------- Navigation ---------- */

function navigateToPage(page) {
    const btn = document.querySelector(`.nav-btn[data-page="${page}"]`);
    showPage(page, btn);
}

function showPage(page, button) {
    const pages = [
        "dashboard",
        "connect",
        "loadloop",
        "coordinate",
        "routerescue",
        "telemetry",
        "insights",
    ];

    pages.forEach((name) => {
        document.getElementById(name).classList.add("hidden");
    });

    document.getElementById(page).classList.remove("hidden");

    document.querySelectorAll(".nav-btn").forEach((btn) => {
        btn.classList.remove("active");
        btn.removeAttribute("aria-current");
    });

    if (button) {
        button.classList.add("active");
        button.setAttribute("aria-current", "page");
    }

    const meta = PAGE_META[page] || { title: "RELAY360", eyebrow: "Workspace" };
    document.getElementById("page-title").textContent = meta.title;
    document.getElementById("page-eyebrow").textContent = meta.eyebrow;

    closeMobileSidebar();

    if (page !== "telemetry") {
        stopTelemetryStream();
    }

    if (page === "dashboard") loadDashboard();
    if (page === "connect") filterProviders();
    if (page === "loadloop") loadCargo();
    if (page === "coordinate") loadCoordinateData();
    if (page === "routerescue") loadDisruptions();
    if (page === "telemetry") loadTelemetry();
    if (page === "insights") loadInsights();
}

/* ---------- Overview Dashboard ---------- */

async function loadDashboard() {
    const listEl = document.getElementById("recentShipmentsList");
    listEl.innerHTML = '<div class="skeleton-line"></div><div class="skeleton-line"></div>';

    try {
        const data = await apiRequest("/api/dashboard");
        const { stats, recentShipments } = data;

        document.getElementById("statActiveShipments").textContent =
            String(stats.activeShipments).padStart(2, "0");
        document.getElementById("statLogisticsPartners").textContent =
            String(stats.logisticsPartners).padStart(2, "0");
        document.getElementById("statPendingRequests").textContent =
            String(stats.pendingRequests).padStart(2, "0");
        document.getElementById("statAvgRatePerKm").textContent =
            "₹" + Number(stats.avgRatePerKm || 0).toFixed(0) + "/km";

        if (!knownCorridors.length) {
            loadCorridorsAndInitCalc();
        }

        if (!recentShipments.length) {
            listEl.innerHTML = renderEmptyState(
                "No shipments yet",
                "Use the Freight Route Calculator above or dispatch a shipment in COORDINATE."
            );
            return;
        }

        listEl.innerHTML = recentShipments
            .map(
                (s) => `
                <div class="shipment-row">
                    <div>
                        <div class="shipment-route">${escapeHtml(s.route)}</div>
                        <div class="shipment-meta">
                            ${escapeHtml(s.goods_type || "General Goods")} · ${escapeHtml(s.medium || "Road")} · <span class="mono">${escapeHtml(s.distance_km || 0)} km</span> · <span class="mono">₹${escapeHtml(s.rate_per_km || 0)}/km</span> (${formatINR(s.total_charge || 0)})
                        </div>
                    </div>
                    <span class="badge ${statusBadgeClass(s.status)}">${escapeHtml(s.status)}</span>
                </div>
            `
            )
            .join("");
    } catch (err) {
        listEl.innerHTML = renderEmptyState("Unable to load dashboard", err.message);
        showToast(err.message, true);
    }
}

/* ---------- Freight Route & Charge/Km Calculator ---------- */

async function loadCorridorsAndInitCalc() {
    try {
        const data = await apiRequest("/api/freight/corridors");
        knownCorridors = data.corridors || [];
        previewCorridorDistance();
        await runFreightCalculation(false);
    } catch (_) {
        // Non-fatal; user can still submit manually.
    }
}

function previewCorridorDistance() {
    const origin = document.getElementById("calcOrigin").value.trim().toLowerCase();
    const dest = document.getElementById("calcDestination").value.trim().toLowerCase();
    const distInput = document.getElementById("calcDistance");

    const match = knownCorridors.find(
        (c) =>
            (c.origin.toLowerCase() === origin && c.destination.toLowerCase() === dest) ||
            (c.origin.toLowerCase() === dest && c.destination.toLowerCase() === origin)
    );
    if (match) {
        distInput.value = match.distance_km;
    }
}

function selectCalcMedium(medium, btn) {
    document.getElementById("calcMedium").value = medium;
    document.querySelectorAll(".medium-btn").forEach((el) => el.classList.remove("active"));
    if (btn) btn.classList.add("active");
    runFreightCalculation(false);
}

async function calculateFreightRate(event) {
    event.preventDefault();
    await runFreightCalculation(true);
}

async function runFreightCalculation(saveHistory) {
    const origin = document.getElementById("calcOrigin").value.trim();
    const destination = document.getElementById("calcDestination").value.trim();
    const goods_type = document.getElementById("calcGoodsType").value;
    const weight_tonnes = Number(document.getElementById("calcWeight").value || 1);
    const medium = document.getElementById("calcMedium").value;
    const rawDist = document.getElementById("calcDistance").value.trim();

    if (!origin || !destination || weight_tonnes <= 0) {
        return;
    }

    const payload = {
        goods_type,
        weight_tonnes,
        origin,
        destination,
        medium,
        distance_km: rawDist ? Number(rawDist) : null,
        save: saveHistory,
    };

    try {
        const data = await apiRequest("/api/freight/calculate", {
            method: "POST",
            body: payload,
        });
        const calc = data.calculation;
        lastCalculatedFreight = calc;

        document.getElementById("calcResultRoute").textContent = calc.routePath;
        document.getElementById("calcResultRateKm").textContent =
            "₹" + Number(calc.chargePerKm).toFixed(2) + " / km";
        document.getElementById("calcResultTotal").textContent = formatINR(calc.totalCharge);
        document.getElementById("calcResultMediumDist").textContent =
            calc.medium + " · " + calc.distanceKm + " km";
        document.getElementById("calcResultGoodsTransit").textContent =
            calc.goodsType + " · " + calc.estimatedTransit;
        document.getElementById("calcFormulaNote").textContent =
            `Base ₹${calc.baseRatePerKm}/km × ${calc.goodsMultiplier}x goods × ${calc.weightFactor}x weight (${calc.weightTonnes} t) = ₹${calc.chargePerKm}/km × ${calc.distanceKm} km`;

        if (!rawDist) {
            document.getElementById("calcDistance").value = calc.distanceKm;
        }
        document.getElementById("saveCalcShipmentBtn").classList.remove("hidden");
        if (saveHistory) {
            showToast("Route calculated: ₹" + calc.chargePerKm + "/km (" + formatINR(calc.totalCharge) + ")");
        }
    } catch (err) {
        const msg =
            err.status === 404
                ? "Server restart needed: stop and re-run `python3 server.py` to load the new freight route API."
                : err.message;
        document.getElementById("calcFormulaNote").textContent = msg;
        if (saveHistory) showToast(msg, true);
    }
}

async function dispatchCalculatedShipment() {
    if (!lastCalculatedFreight) return;
    const c = lastCalculatedFreight;
    try {
        await apiRequest("/api/shipments", {
            method: "POST",
            body: {
                route: c.origin + " → " + c.destination,
                partner_name: c.mediumLabel + " Dispatch",
                goods_type: c.goodsType,
                medium: c.medium,
                distance_km: c.distanceKm,
                rate_per_km: c.chargePerKm,
                total_charge: c.totalCharge,
                status: "Processing",
            },
        });
        showToast("Dispatched " + c.origin + " → " + c.destination + " (" + c.medium + ")");
        await loadDashboard();
    } catch (err) {
        showToast(err.message, true);
    }
}

/* ---------- CONNECT (Providers & Quotations) ---------- */

function selectProviderCategory(category, pillBtn) {
    document.getElementById("providerCategory").value = category;
    document.querySelectorAll(".filter-pill").forEach((btn) => {
        btn.classList.remove("active");
    });
    if (pillBtn) {
        pillBtn.classList.add("active");
    }
    filterProviders();
}

async function filterProviders() {
    const search = document.getElementById("providerSearch").value.trim();
    const category = document.getElementById("providerCategory").value;
    const params = new URLSearchParams({ search, category });

    const container = document.getElementById("providerList");
    container.innerHTML = '<div class="skeleton-line"></div><div class="skeleton-line"></div>';

    try {
        const data = await apiRequest("/api/providers?" + params.toString());
        displayProviders(data.providers);
    } catch (err) {
        container.innerHTML = renderEmptyState("Unable to load providers", err.message);
        showToast(err.message, true);
    }
}

function displayProviders(list) {
    const container = document.getElementById("providerList");
    const badge = document.getElementById("providerCountBadge");
    badge.textContent = list.length + (list.length === 1 ? " Provider" : " Providers");

    if (!list.length) {
        container.innerHTML = `<div style="grid-column:1 / -1;">${renderEmptyState(
            "No matching partners",
            "Try clearing your search filter or switching service categories."
        )}</div>`;
        return;
    }

    const isAdmin = currentUser && currentUser.role === "admin";
    container.innerHTML = list
        .map((provider) => {
            const deleteBtn = isAdmin
                ? `<button type="button" class="btn btn-danger btn-sm" onclick="deleteProvider(${provider.id})">Remove</button>`
                : "";
            return `
                <article class="provider-card">
                    <div>
                        <div class="provider-head">
                            <h4>${escapeHtml(provider.name)}</h4>
                            <span class="badge badge-teal">${escapeHtml(provider.category)}</span>
                        </div>
                        <p class="provider-meta">${escapeHtml(provider.location)} · ${escapeHtml(provider.service)}</p>
                    </div>
                    <div>
                        <div class="provider-price">${escapeHtml(provider.price)}</div>
                        <div class="item-actions">
                            <button type="button" class="btn btn-primary btn-sm" onclick="requestQuote(${provider.id})">
                                Request Quotation
                            </button>
                            ${deleteBtn}
                        </div>
                    </div>
                </article>
            `;
        })
        .join("");
}

async function requestQuote(providerId) {
    try {
        const data = await apiRequest("/api/quotations", {
            method: "POST",
            body: { provider_id: providerId },
        });
        const q = data.quotation;
        showToast("Quotation #" + q.id + " requested from " + q.provider_name);
    } catch (err) {
        showToast(err.message, true);
    }
}

async function addProvider(event) {
    event.preventDefault();
    const payload = {
        name: document.getElementById("newProviderName").value.trim(),
        category: document.getElementById("newProviderCategory").value,
        location: document.getElementById("newProviderLocation").value.trim(),
        service: document.getElementById("newProviderService").value.trim(),
        price: document.getElementById("newProviderPrice").value.trim() || "Request quote",
    };

    try {
        await apiRequest("/api/providers", { method: "POST", body: payload });
        document.getElementById("addProviderForm").reset();
        await filterProviders();
        showToast("Logistics partner added to directory.");
    } catch (err) {
        showToast(err.message, true);
    }
}

async function deleteProvider(providerId) {
    try {
        await apiRequest("/api/providers/" + providerId, { method: "DELETE" });
        await filterProviders();
        showToast("Provider removed.");
    } catch (err) {
        showToast(err.message, true);
    }
}

/* ---------- LOADLOOP (Cargo Posting & Shared Capacity Matching) ---------- */

async function loadCargo() {
    const container = document.getElementById("cargoList");
    container.innerHTML = '<div class="skeleton-line"></div>';

    try {
        const data = await apiRequest("/api/cargo");
        displayCargo(data.cargo);
    } catch (err) {
        container.innerHTML = renderEmptyState("Unable to load cargo", err.message);
        showToast(err.message, true);
    }
}

async function addCargo(event) {
    event.preventDefault();

    const payload = {
        business: document.getElementById("cargoBusiness").value.trim(),
        pickup: document.getElementById("cargoPickup").value.trim(),
        destination: document.getElementById("cargoDestination").value.trim(),
        weight: Number(document.getElementById("cargoWeight").value),
        date: document.getElementById("cargoDate").value,
        type: document.getElementById("cargoType").value,
        handling: document.getElementById("cargoHandling").value,
    };

    if (payload.weight <= 0) {
        showToast("Please enter a valid cargo weight.", true);
        return;
    }

    try {
        await apiRequest("/api/cargo", { method: "POST", body: payload });
        document.getElementById("cargoForm").reset();
        if (currentUser) {
            document.getElementById("cargoBusiness").value = currentUser.business_name;
        }
        await loadCargo();
        showToast("Cargo posted and saved to database!");
    } catch (err) {
        showToast(err.message, true);
    }
}

function displayCargo(list) {
    const container = document.getElementById("cargoList");
    if (!list.length) {
        container.innerHTML = renderEmptyState(
            "No cargo posted yet",
            "Use the form on the left to post your shipment details for capacity matching."
        );
        return;
    }

    container.innerHTML = list
        .map(
            (cargo) => `
            <div class="list-item">
                <div class="provider-head">
                    <h4>${escapeHtml(cargo.pickup)} → ${escapeHtml(cargo.destination)}</h4>
                    <span class="badge badge-teal">${escapeHtml(cargo.handling)}</span>
                </div>
                <p class="provider-meta">
                    ${escapeHtml(cargo.business)} · <span class="mono">${escapeHtml(cargo.weight)} t</span> · ${escapeHtml(cargo.type)} · Date: ${escapeHtml(cargo.date)}
                </p>
                <div class="item-actions">
                    <span class="badge badge-neutral">${escapeHtml(cargo.status)}</span>
                    <button type="button" class="btn btn-danger btn-sm" onclick="deleteCargo(${cargo.id})">Delete</button>
                </div>
            </div>
        `
        )
        .join("");
}

async function deleteCargo(cargoId) {
    try {
        await apiRequest("/api/cargo/" + cargoId, { method: "DELETE" });
        await loadCargo();
        showToast("Cargo posting deleted.");
    } catch (err) {
        showToast(err.message, true);
    }
}

async function findCargoMatches() {
    const resultsEl = document.getElementById("matchResults");
    resultsEl.innerHTML = '<div class="skeleton-line"></div>';

    try {
        const data = await apiRequest("/api/cargo/matches", { method: "POST", body: {} });
        const groups = data.results;

        if (!groups.length) {
            resultsEl.innerHTML = renderEmptyState(
                "Post a shipment first",
                "We need at least one cargo request before matching compatible transport vehicles."
            );
            return;
        }

        resultsEl.innerHTML = groups
            .map((group) => {
                const cargo = group.cargo;
                let inner = `<h4 style="font-family:var(--font-display); margin:14px 0 10px;">Matches for ${escapeHtml(cargo.pickup)} → ${escapeHtml(cargo.destination)} (${escapeHtml(cargo.weight)} t)</h4>`;
                if (!group.matches.length) {
                    inner += renderEmptyState(
                        "No compatible vehicles found",
                        "No transporters currently match this route, weight, and handling type."
                    );
                } else {
                    inner += group.matches
                        .map((vehicle) => {
                            const utilPct = Math.min(
                                100,
                                Math.round((Number(cargo.weight) / Number(vehicle.capacity)) * 100)
                            );
                            return `
                                <div class="match-card ${vehicle.sharedEligible ? "is-shared" : ""}">
                                    <div class="provider-head">
                                        <h4>${escapeHtml(vehicle.name)}</h4>
                                        ${
                                            vehicle.sharedEligible
                                                ? `<span class="badge badge-teal">Shared Pool · ${vehicle.coShipperCount} Co-shipper</span>`
                                                : `<span class="badge badge-neutral">Solo Capacity</span>`
                                        }
                                    </div>
                                    <p class="provider-meta">
                                        ${escapeHtml(vehicle.pickup)} → ${escapeHtml(vehicle.destination)} · ${escapeHtml(vehicle.handling)} · Full Quote <span class="mono">${formatINR(vehicle.quote)}</span>
                                    </p>
                                    <div class="capacity-meter">
                                        <div class="capacity-meter-labels">
                                            <span>Your load: ${escapeHtml(cargo.weight)} / ${escapeHtml(vehicle.capacity)} t</span>
                                            <span>${utilPct}% base utilization</span>
                                        </div>
                                        <div class="capacity-track">
                                            <div class="capacity-fill" style="width:${utilPct}%;"></div>
                                        </div>
                                    </div>
                                    ${
                                        vehicle.sharedEligible
                                            ? `<p style="font-size:13px; font-weight:600; color:var(--accent-teal); margin-top:8px;">Estimated shared cost: <span class="mono">${formatINR(vehicle.estimatedSharedCost)}</span></p>`
                                            : ""
                                    }
                                    <div class="item-actions">
                                        <button type="button" class="btn btn-primary btn-sm" onclick="calculateCargoShare(${cargo.id}, ${vehicle.id})">
                                            Calculate Shared Cost
                                        </button>
                                    </div>
                                </div>
                            `;
                        })
                        .join("");
                }
                return inner;
            })
            .join("");
    } catch (err) {
        resultsEl.innerHTML = renderEmptyState("Match lookup failed", err.message);
        showToast(err.message, true);
    }
}

async function calculateCargoShare(cargoId, vehicleId) {
    try {
        const data = await apiRequest("/api/cargo/share", {
            method: "POST",
            body: { cargo_id: cargoId, vehicle_id: vehicleId },
        });
        openShareModal(data.estimate);
    } catch (err) {
        showToast(err.message, true);
    }
}

function openShareModal(est) {
    document.getElementById("shareModalSubtitle").textContent =
        est.business + " paired with " + est.transporter;
    document.getElementById("modalIndividualQuote").textContent = formatINR(est.individualQuote);
    document.getElementById("modalSharedCost").textContent = formatINR(est.sharedCost);
    document.getElementById("modalSavings").textContent = formatINR(est.estimatedSavings);
    document.getElementById("modalUtilization").textContent =
        est.totalUtilizedTonnes + " / " + est.vehicleCapacityTonnes + " t";

    const pct = est.vehicleCapacityTonnes
        ? Math.min(100, Math.round((est.totalUtilizedTonnes / est.vehicleCapacityTonnes) * 100))
        : 0;
    document.getElementById("modalCoShippers").textContent =
        est.coShippersMatched + " co-shipper(s) matched";
    document.getElementById("modalUtilPct").textContent = pct + "% truck utilized";
    document.getElementById("modalUtilBar").style.width = pct + "%";

    document.getElementById("shareModal").classList.remove("hidden");
}

function closeShareModal() {
    document.getElementById("shareModal").classList.add("hidden");
}

function handleModalBackdropClick(event) {
    if (event.target.id === "shareModal") {
        closeShareModal();
    }
}

/* ---------- COORDINATE (Shipments & Quotations) ---------- */

async function loadCoordinateData() {
    const shipList = document.getElementById("coordinateShipmentsList");
    const quoteList = document.getElementById("coordinateQuotationsList");
    shipList.innerHTML = '<div class="skeleton-line"></div>';
    quoteList.innerHTML = '<div class="skeleton-line"></div>';

    try {
        const [shipData, quoteData] = await Promise.all([
            apiRequest("/api/shipments"),
            apiRequest("/api/quotations"),
        ]);
        renderCoordinateShipments(shipData.shipments);
        renderCoordinateQuotations(quoteData.quotations);
    } catch (err) {
        showToast(err.message, true);
    }
}

function renderCoordinateShipments(list) {
    const container = document.getElementById("coordinateShipmentsList");
    if (!list.length) {
        container.innerHTML = renderEmptyState(
            "No shipments created",
            "Use the form above to dispatch your first corridor shipment."
        );
        return;
    }

    const statuses = ["Pending", "Processing", "In Transit", "Delivered", "Disrupted"];
    container.innerHTML = list
        .map((s) => {
            const optionsHtml = statuses
                .map(
                    (st) =>
                        `<option value="${st}" ${s.status === st ? "selected" : ""}>${st}</option>`
                )
                .join("");
            return `
                <div class="list-item">
                    <div class="provider-head" style="align-items:center;">
                        <div>
                            <h4>${escapeHtml(s.route)}</h4>
                            <p class="provider-meta">
                                ${escapeHtml(s.goods_type || "General Goods")} · ${escapeHtml(s.medium || "Road")} · <span class="mono">${escapeHtml(s.distance_km || 0)} km</span> · <span class="mono">₹${escapeHtml(s.rate_per_km || 0)}/km</span> · Total <span class="mono">${formatINR(s.total_charge || 0)}</span>
                            </p>
                        </div>
                        <span class="badge ${statusBadgeClass(s.status)}">${escapeHtml(s.status)}</span>
                    </div>
                    <div class="item-actions">
                        <label class="sr-only" for="ship-status-${s.id}">Update shipment status</label>
                        <select id="ship-status-${s.id}" class="control-select" style="width:auto;" onchange="updateShipmentStatus(${s.id}, this.value)">
                            ${optionsHtml}
                        </select>
                    </div>
                </div>
            `;
        })
        .join("");
}

function renderCoordinateQuotations(list) {
    const container = document.getElementById("coordinateQuotationsList");
    if (!list.length) {
        container.innerHTML = renderEmptyState(
            "No quotation requests",
            "Browse partners in CONNECT and request a quotation to track it here."
        );
        return;
    }

    const isAdmin = currentUser && currentUser.role === "admin";
    container.innerHTML = list
        .map((q) => {
            const adminBtn =
                isAdmin && q.status === "Pending"
                    ? `<button type="button" class="btn btn-secondary btn-sm" onclick="updateQuotationStatus(${q.id}, 'Quoted')">Mark Quoted</button>`
                    : "";
            const acceptBtn =
                q.status === "Pending" || q.status === "Quoted"
                    ? `<button type="button" class="btn btn-primary btn-sm" onclick="updateQuotationStatus(${q.id}, 'Accepted')">Accept</button>`
                    : "";
            const cancelBtn =
                q.status !== "Cancelled" && q.status !== "Accepted"
                    ? `<button type="button" class="btn btn-danger btn-sm" onclick="updateQuotationStatus(${q.id}, 'Cancelled')">Cancel</button>`
                    : "";
            return `
                <div class="list-item">
                    <div class="provider-head">
                        <h4>${escapeHtml(q.provider_name)}</h4>
                        <span class="badge ${statusBadgeClass(q.status)}">${escapeHtml(q.status)}</span>
                    </div>
                    <p class="provider-meta">
                        ${escapeHtml(q.service)} · Requested by ${escapeHtml(q.business_name)}
                    </p>
                    <div class="item-actions">
                        ${adminBtn}
                        ${acceptBtn}
                        ${cancelBtn}
                    </div>
                </div>
            `;
        })
        .join("");
}

async function createShipment(event) {
    event.preventDefault();
    const payload = {
        route: document.getElementById("newShipmentRoute").value.trim(),
        partner_name: document.getElementById("newShipmentPartner").value.trim(),
        goods_type: document.getElementById("newShipmentGoods").value,
        medium: document.getElementById("newShipmentMedium").value,
        distance_km: Number(document.getElementById("newShipmentDistance").value || 0),
        status: document.getElementById("newShipmentStatus").value,
    };

    try {
        await apiRequest("/api/shipments", { method: "POST", body: payload });
        document.getElementById("createShipmentForm").reset();
        await loadCoordinateData();
        showToast("Shipment created with automatic ₹/km calculation.");
    } catch (err) {
        showToast(err.message, true);
    }
}

async function updateShipmentStatus(id, status) {
    try {
        await apiRequest("/api/shipments/" + id, {
            method: "PATCH",
            body: { status },
        });
        showToast("Shipment status updated to " + status);
        await loadCoordinateData();
    } catch (err) {
        showToast(err.message, true);
    }
}

async function updateQuotationStatus(id, status) {
    try {
        await apiRequest("/api/quotations/" + id, {
            method: "PATCH",
            body: { status },
        });
        showToast("Quotation marked " + status);
        await loadCoordinateData();
    } catch (err) {
        showToast(err.message, true);
    }
}

/* ---------- ROUTERESCUE (Disruptions) ---------- */

async function loadDisruptions() {
    const container = document.getElementById("disruptionList");
    container.innerHTML = '<div class="skeleton-line"></div>';

    try {
        const [disruptionData, shipData] = await Promise.all([
            apiRequest("/api/disruptions"),
            apiRequest("/api/shipments"),
        ]);

        const select = document.getElementById("disruptionShipmentId");
        select.innerHTML =
            '<option value="">Optional: Link an existing shipment</option>' +
            shipData.shipments
                .map(
                    (s) =>
                        `<option value="${s.id}">${escapeHtml(s.route)} (${escapeHtml(s.status)})</option>`
                )
                .join("");

        if (!disruptionData.disruptions.length) {
            container.innerHTML = renderEmptyState(
                "All corridors clear",
                "No shipment disruptions have been logged. Report one on the left if a delay occurs."
            );
            return;
        }

        container.innerHTML = disruptionData.disruptions
            .map(
                (d) => `
                <div class="list-item">
                    <div class="provider-head">
                        <h4>${escapeHtml(d.route)}</h4>
                        <div style="display:flex; gap:6px; flex-wrap:wrap;">
                            <span class="badge ${statusBadgeClass(d.severity)}">${escapeHtml(d.severity)}</span>
                            <span class="badge ${statusBadgeClass(d.status)}">${escapeHtml(d.status)}</span>
                        </div>
                    </div>
                    <p style="margin:8px 0; font-size:14px;">${escapeHtml(d.issue)}</p>
                    <p class="provider-meta">
                        Suggested Rescue Carrier: <strong>${escapeHtml(d.rescue_partner)}</strong>
                    </p>
                    <div class="item-actions">
                        ${
                            d.status !== "Resolved"
                                ? `<button type="button" class="btn btn-primary btn-sm" onclick="resolveDisruption(${d.id})">Mark Resolved</button>`
                                : ""
                        }
                    </div>
                </div>
            `
            )
            .join("");
    } catch (err) {
        container.innerHTML = renderEmptyState("Unable to load disruptions", err.message);
        showToast(err.message, true);
    }
}

async function reportDisruption(event) {
    event.preventDefault();
    const payload = {
        shipment_id: document.getElementById("disruptionShipmentId").value || null,
        route: document.getElementById("disruptionRoute").value.trim(),
        severity: document.getElementById("disruptionSeverity").value,
        issue: document.getElementById("disruptionIssue").value.trim(),
    };

    try {
        await apiRequest("/api/disruptions", { method: "POST", body: payload });
        document.getElementById("disruptionForm").reset();
        await loadDisruptions();
        showToast("Disruption logged and alternative partner suggested.");
    } catch (err) {
        showToast(err.message, true);
    }
}

async function resolveDisruption(id) {
    try {
        await apiRequest("/api/disruptions/" + id, {
            method: "PATCH",
            body: { status: "Resolved" },
        });
        await loadDisruptions();
        showToast("Disruption resolved.");
    } catch (err) {
        showToast(err.message, true);
    }
}

/* ---------- TELEMETRY (Weather, Vehicle & Equipment Sensors) ---------- */

function formatEta(minutes) {
    const m = Math.max(0, Number(minutes || 0));
    const h = Math.floor(m / 60);
    const rem = m % 60;
    return h > 0 ? `${h}h ${rem}m` : `${rem}m`;
}

function weatherGlyph(condition) {
    if (condition === "Heavy Monsoon" || condition === "Light Rain") {
        return '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M16 13v8M8 13v8M12 15v8M20 16.58A5 5 0 0 0 18 7h-1.26A8 8 0 1 0 4 15.25"/></svg>';
    }
    if (condition === "Gusty Winds") {
        return '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M9.59 4.59A2 2 0 1 1 11 8H2m10.59 11.41A2 2 0 1 0 14 16H2m15.73-8.27A2.5 2.5 0 1 1 19.5 12H2"/></svg>';
    }
    if (condition === "Fog / Low Visibility") {
        return '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M3 10h18M5 14h14M4 18h16M7 6h10"/></svg>';
    }
    return '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="12" r="5"/><line x1="12" y1="1" x2="12" y2="3"/><line x1="12" y1="21" x2="12" y2="23"/><line x1="4.22" y1="4.22" x2="5.64" y2="5.64"/><line x1="18.36" y1="18.36" x2="19.78" y2="19.78"/><line x1="1" y1="12" x2="3" y2="12"/><line x1="21" y1="12" x2="23" y2="12"/><line x1="4.22" y1="19.78" x2="5.64" y2="18.36"/><line x1="18.36" y1="5.64" x2="19.78" y2="4.22"/></svg>';
}

async function loadTelemetry() {
    const grid = document.getElementById("telemetryGrid");
    grid.innerHTML = '<div class="skeleton-line"></div><div class="skeleton-line"></div>';

    try {
        const data = await apiRequest("/api/telemetry");
        renderTelemetryData(data);
    } catch (err) {
        const msg =
            err.status === 404
                ? "Server restart needed: your running `python3 server.py` process is outdated. Stop it (Ctrl+C) and run `python3 server.py`, then refresh."
                : err.message;
        grid.innerHTML = renderEmptyState("Unable to load telemetry", msg);
        showToast(msg, true);
    }
}

function renderTelemetryData(data) {
    const summary = data.summary || {};
    const items = data.telemetry || [];
    telemetryItems = items;

    document.getElementById("telTrackedCount").textContent = summary.trackedVehicles ?? 0;
    document.getElementById("telAvgCargoTemp").textContent =
        Number(summary.avgCargoTempC ?? 0).toFixed(1) + " °C";
    document.getElementById("telWeatherAlerts").textContent = summary.weatherAlerts ?? 0;
    document.getElementById("telAvgHealth").textContent =
        (summary.avgEquipmentHealthPct ?? 0) + "%";
    document.getElementById("telAvgSpeedSub").textContent =
        "AVG SPEED " + (summary.avgSpeedKmh ?? 0) + " KM/H";

    const select = document.getElementById("telSelectId");
    const prevVal = select.value;
    select.innerHTML = items.length
        ? items
              .map(
                  (t) =>
                      `<option value="${t.id}">${escapeHtml(t.route)} (${escapeHtml(t.vehicle_code)})</option>`
              )
              .join("")
        : '<option value="">No tracked shipments available</option>';
    if (prevVal && items.some((t) => String(t.id) === prevVal)) {
        select.value = prevVal;
    }

    const grid = document.getElementById("telemetryGrid");
    if (!items.length) {
        grid.innerHTML = renderEmptyState(
            "No vehicles tracked yet",
            "Create a shipment in COORDINATE or the Freight Calculator to activate live weather and vehicle telemetry."
        );
        return;
    }

    grid.innerHTML = items
        .map((t) => {
            const isAlert = t.vehicle_condition !== "Optimal";
            const enginePct = Math.min(100, Math.round((Number(t.engine_temp_c) / 115) * 100));
            const fuelPct = Math.min(100, Math.max(0, Number(t.fuel_level_pct)));
            const healthPct = Math.min(100, Math.max(0, Number(t.equipment_health_pct)));
            const engineDanger = Number(t.engine_temp_c) >= 92 ? "is-danger" : "";
            const healthDanger = healthPct <= 80 ? "is-danger" : "";

            return `
                <article class="telemetry-card ${isAlert ? "is-alert" : ""}">
                    <div class="telemetry-head">
                        <div>
                            <div class="telemetry-title">
                                <span>${escapeHtml(t.route)}</span>
                                <span class="telemetry-code">${escapeHtml(t.vehicle_code)}</span>
                                <span class="badge ${statusBadgeClass(t.vehicle_condition)}">${escapeHtml(t.vehicle_condition)}</span>
                            </div>
                            <div class="telemetry-sub">
                                ${escapeHtml(t.goods_type)} · ${escapeHtml(t.medium)} · Checkpoint: <strong>${escapeHtml(t.current_location)}</strong>
                            </div>
                        </div>
                        <div style="text-align:right;">
                            <div class="mono" style="font-size:15px; font-weight:600; color:#39d6c0;">
                                ${escapeHtml(t.speed_kmh)} km/h · ETA ${formatEta(t.eta_minutes)}
                            </div>
                            <div class="mono" style="font-size:11px; color:#8ea3b8; margin-top:3px;">
                                Updated ${escapeHtml(t.updated_at)}
                            </div>
                        </div>
                    </div>

                    <div class="telemetry-body">
                        <div class="sensor-panel">
                            <div class="sensor-panel-head">
                                <h4>Weather &amp; Cargo Bay</h4>
                                <span class="badge ${statusBadgeClass(t.weather_condition)}" style="gap:6px;">
                                    ${weatherGlyph(t.weather_condition)}
                                    ${escapeHtml(t.weather_condition)}
                                </span>
                            </div>
                            <div class="sensor-metrics-grid">
                                <div class="sensor-cell">
                                    <span>Ambient Temp</span>
                                    <strong>${escapeHtml(t.ambient_temp_c)} °C</strong>
                                </div>
                                <div class="sensor-cell">
                                    <span>Cargo Temp</span>
                                    <strong>${escapeHtml(t.cargo_temp_c)} °C</strong>
                                </div>
                                <div class="sensor-cell">
                                    <span>Humidity</span>
                                    <strong>${escapeHtml(t.humidity_pct)}%</strong>
                                </div>
                                <div class="sensor-cell">
                                    <span>Wind Speed</span>
                                    <strong>${escapeHtml(t.wind_kmh)} km/h</strong>
                                </div>
                                <div class="sensor-cell">
                                    <span>Visibility</span>
                                    <strong>${escapeHtml(t.visibility_km)} km</strong>
                                </div>
                                <div class="sensor-cell">
                                    <span>Rainfall</span>
                                    <strong>${escapeHtml(t.rain_mm_hr)} mm/h</strong>
                                </div>
                            </div>
                        </div>

                        <div class="sensor-panel">
                            <div class="sensor-panel-head">
                                <h4>Vehicle &amp; Equipment Health</h4>
                                <span class="badge ${statusBadgeClass(t.refrigeration_status)}">
                                    Unit: ${escapeHtml(t.refrigeration_status)}
                                </span>
                            </div>
                            <div class="sensor-metrics-grid">
                                <div class="sensor-cell">
                                    <span>Engine Temp</span>
                                    <strong>${escapeHtml(t.engine_temp_c)} °C</strong>
                                </div>
                                <div class="sensor-cell">
                                    <span>Tire Pressure</span>
                                    <strong>${escapeHtml(t.tire_pressure_psi)} PSI</strong>
                                </div>
                                <div class="sensor-cell">
                                    <span>Battery</span>
                                    <strong>${escapeHtml(t.battery_voltage)} V</strong>
                                </div>
                            </div>
                            <div class="sensor-bars">
                                <div class="sensor-bar-row">
                                    <div class="sensor-bar-label">
                                        <span>Equipment Performance</span>
                                        <span class="mono">${healthPct}%</span>
                                    </div>
                                    <div class="bar-track">
                                        <div class="bar-fill ${healthDanger}" style="width:${healthPct}%;"></div>
                                    </div>
                                </div>
                                <div class="sensor-bar-row">
                                    <div class="sensor-bar-label">
                                        <span>Fuel / Energy Reserve</span>
                                        <span class="mono">${fuelPct}%</span>
                                    </div>
                                    <div class="bar-track">
                                        <div class="bar-fill" style="width:${fuelPct}%;"></div>
                                    </div>
                                </div>
                                <div class="sensor-bar-row">
                                    <div class="sensor-bar-label">
                                        <span>Thermal Load (Engine)</span>
                                        <span class="mono">${escapeHtml(t.engine_temp_c)} °C</span>
                                    </div>
                                    <div class="bar-track">
                                        <div class="bar-fill ${engineDanger}" style="width:${enginePct}%;"></div>
                                    </div>
                                </div>
                            </div>
                        </div>
                    </div>

                    <div class="telemetry-foot">
                        <span class="provider-meta" style="margin:0;">
                            Shipment Status: <strong>${escapeHtml(t.shipment_status)}</strong> · Carrier: ${escapeHtml(t.partner_name || "Assigned")}
                        </span>
                        <div class="item-actions" style="margin:0;">
                            <button type="button" class="btn btn-secondary btn-sm" onclick="simulateTelemetry('monsoon', ${t.shipment_id})">
                                Simulate Monsoon
                            </button>
                            <button type="button" class="btn btn-signal btn-sm" onclick="simulateTelemetry('heatwave', ${t.shipment_id})">
                                Simulate Heat Spike
                            </button>
                            <button type="button" class="btn btn-primary btn-sm" onclick="simulateTelemetry('diagnostic', ${t.shipment_id})">
                                Calibrate &amp; Reset
                            </button>
                        </div>
                    </div>
                </article>
            `;
        })
        .join("");
}

async function simulateTelemetry(preset = "tick", shipmentId = null) {
    try {
        const body = { preset };
        if (shipmentId !== null) {
            body.shipment_id = shipmentId;
        }
        const data = await apiRequest("/api/telemetry/simulate", {
            method: "POST",
            body,
        });
        renderTelemetryData(data);
        if (preset === "monsoon") {
            showToast("Simulated heavy monsoon & low visibility along route.");
        } else if (preset === "heatwave") {
            showToast("Simulated heatwave & thermal stress alert.", true);
        } else if (preset === "diagnostic") {
            showToast("Vehicle & equipment sensors calibrated to optimal.");
        }
    } catch (err) {
        showToast(err.message, true);
    }
}

function toggleTelemetryStream() {
    const btn = document.getElementById("liveTelemetryBtn");
    if (telemetryStreamTimer) {
        stopTelemetryStream();
        showToast("Live sensor stream paused.");
        return;
    }
    btn.textContent = "Live Stream: ON";
    btn.classList.add("is-streaming");
    simulateTelemetry("tick");
    telemetryStreamTimer = setInterval(() => {
        simulateTelemetry("tick");
    }, 4500);
    showToast("Live sensor stream active (polling every 4.5s).");
}

function stopTelemetryStream() {
    if (telemetryStreamTimer) {
        clearInterval(telemetryStreamTimer);
        telemetryStreamTimer = null;
    }
    const btn = document.getElementById("liveTelemetryBtn");
    if (btn) {
        btn.textContent = "Live Stream: OFF";
        btn.classList.remove("is-streaming");
    }
}

async function submitTelemetryUpdate(event) {
    event.preventDefault();
    const id = document.getElementById("telSelectId").value;
    if (!id) {
        showToast("Select a tracked shipment first.", true);
        return;
    }

    const payload = {
        current_location: document.getElementById("telCheckpoint").value.trim(),
        weather_condition: document.getElementById("telWeather").value,
        ambient_temp_c: Number(document.getElementById("telAmbientTemp").value),
        cargo_temp_c: Number(document.getElementById("telCargoTemp").value),
        engine_temp_c: Number(document.getElementById("telEngineTemp").value),
        tire_pressure_psi: Number(document.getElementById("telTirePsi").value),
        equipment_health_pct: Number(document.getElementById("telEquipHealth").value),
    };

    try {
        await apiRequest("/api/telemetry/" + id, {
            method: "PATCH",
            body: payload,
        });
        await loadTelemetry();
        showToast("Telemetry checkpoint updated.");
    } catch (err) {
        showToast(err.message, true);
    }
}

/* ---------- INSIGHTS ---------- */

async function loadInsights() {
    const breakdownEl = document.getElementById("insightsBreakdown");
    breakdownEl.innerHTML = '<div class="skeleton-line"></div>';

    try {
        const data = await apiRequest("/api/insights");
        const i = data.insights;

        document.getElementById("insightTotalShipments").textContent = i.totalShipments;
        document.getElementById("insightCargoWeight").textContent = i.totalCargoWeight + " t";
        document.getElementById("insightQuotations").textContent = i.totalQuotations;
        document.getElementById("insightTotalFreight").textContent = formatINR(i.totalFreightCharge);
        document.getElementById("insightAvgRateSub").textContent =
            "AVG ₹" + Number(i.avgRatePerKm || 0).toFixed(1) + " / KM · " + i.totalDistanceKm + " KM";

        if (!i.shipmentsByStatus.length) {
            breakdownEl.innerHTML = renderEmptyState(
                "No telemetry yet",
                "Shipment distribution charts will populate once shipments are logged."
            );
            return;
        }

        const total = Math.max(1, i.totalShipments);
        breakdownEl.innerHTML = `<div class="bar-chart">${i.shipmentsByStatus
            .map((row) => {
                const pct = Math.round((row.count / total) * 100);
                const dangerClass = row.status === "Disrupted" ? "is-danger" : "";
                return `
                    <div>
                        <div class="bar-row-head">
                            <span>${escapeHtml(row.status)}</span>
                            <span class="mono">${escapeHtml(row.count)} (${pct}%)</span>
                        </div>
                        <div class="bar-track">
                            <div class="bar-fill ${dangerClass}" style="width:${pct}%;"></div>
                        </div>
                    </div>
                `;
            })
            .join("")}</div>`;
    } catch (err) {
        breakdownEl.innerHTML = renderEmptyState("Unable to load insights", err.message);
        showToast(err.message, true);
    }
}

/* ---------- Keyboard & Init ---------- */

document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") {
        closeShareModal();
        closeMobileSidebar();
    }
});

window.addEventListener("DOMContentLoaded", initAuth);
