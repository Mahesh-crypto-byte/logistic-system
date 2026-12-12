"use strict";

const PAGE_META = {
    dashboard: { title: "Dashboard Overview", eyebrow: "Operations Deck" },
    routeplanner: { title: "Smart Route Planner", eyebrow: "Route Optimization & Live Map" },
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
let currentRoutePlan = null;
let selectedRouteId = null;
let routeHistoryItems = [];
let rpLeafletMap = null;
let rpLayerGroup = null;
let rpPolylineIndex = {};
let connectActiveTab = "directory";
let connectAllProviders = [];
let connectVisibleLimit = 24;
let connectActiveProfileId = null;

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
        case "Low":
        case "Compliant":
        case "Connected":
        case "Verified":
            return "badge-green";
        case "In Transit":
        case "Quoted":
        case "Light Rain":
        case "Partly Cloudy":
        case "Moderate":
        case "Uploaded":
        case "Picked Up":
        case "Hub Arrival":
        case "Out for Delivery":
            return "badge-teal";
        case "Processing":
        case "Pending":
        case "Pending Review":
        case "Medium":
        case "Attention Needed":
        case "Gusty Winds":
        case "Fog / Low Visibility":
        case "Light Mist":
        case "Heavy":
        case "Time Window Caution":
            return "badge-amber";
        case "Disrupted":
        case "Cancelled":
        case "Declined":
        case "Rejected":
        case "Flagged":
        case "High":
        case "Critical":
        case "Severe":
        case "Heavy Monsoon":
        case "Heavy Rain":
        case "Heatwave":
        case "Alert":
        case "Axle Limit Exceeded":
        case "Exception / Hold":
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
    currentRoutePlan = null;
    selectedRouteId = null;
    routeHistoryItems = [];
    connectAllProviders = [];
    connectActiveProfileId = null;
    stopTelemetryStream();
    closeMobileSidebar();
    closeShareModal();
    closeProviderProfile();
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
        "routeplanner",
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
    if (page === "routeplanner") initRoutePlanner();
    if (page === "connect") initConnectHub();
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

/* ---------- CONNECT (Directory, Profiles, Connections, Quotes, Tracking, Docs) ---------- */

async function initConnectHub() {
    await Promise.all([
        filterProviders(),
        loadConnectTabCounts(),
    ]);
    if (connectActiveTab === "connections") loadConnectConnections();
    if (connectActiveTab === "quotes") loadConnectQuotesTab();
    if (connectActiveTab === "tracking") loadConnectTrackingTab();
    if (connectActiveTab === "documents") loadConnectDocumentsTab();
}

function switchConnectTab(tab, btn) {
    connectActiveTab = tab;
    document.querySelectorAll(".connect-tab").forEach((el) => el.classList.remove("active"));
    if (btn) btn.classList.add("active");

    ["directory", "connections", "quotes", "tracking", "documents"].forEach((name) => {
        const panel = document.getElementById("connectTab-" + name);
        if (panel) panel.classList.toggle("hidden", name !== tab);
    });

    if (tab === "directory") filterProviders();
    if (tab === "connections") loadConnectConnections();
    if (tab === "quotes") loadConnectQuotesTab();
    if (tab === "tracking") loadConnectTrackingTab();
    if (tab === "documents") loadConnectDocumentsTab();
}

async function loadConnectTabCounts() {
    try {
        const [connData, quoteData, docData] = await Promise.all([
            apiRequest("/api/connect/connections"),
            apiRequest("/api/quotations"),
            apiRequest("/api/connect/documents"),
        ]);
        document.getElementById("connectTabCountConn").textContent = (connData.connections || []).length;
        document.getElementById("connectTabCountQuotes").textContent = (quoteData.quotations || []).length;
        document.getElementById("connectTabCountDocs").textContent = (docData.documents || []).length;
    } catch (_) {
        // Non-fatal
    }
}

function selectProviderCategory(category, pillBtn) {
    document.getElementById("providerCategory").value = category;
    document.querySelectorAll("#connect .filter-pill").forEach((btn) => {
        btn.classList.remove("active");
    });
    if (pillBtn) {
        pillBtn.classList.add("active");
    }
    connectVisibleLimit = 24;
    filterProviders();
}

function resetConnectFilters() {
    document.getElementById("providerSearch").value = "";
    document.getElementById("providerFilterLocation").value = "";
    document.getElementById("providerFilterRate").value = "all";
    document.getElementById("providerFilterRating").value = "all";
    document.getElementById("providerFilterVerification").value = "all";
    document.getElementById("providerFilterSource").value = "";
    document.getElementById("providerSort").value = "id_asc";
    const allPill = document.querySelector('#connect .filter-pill[data-category="all"]');
    selectProviderCategory("all", allPill);
}

async function filterProviders() {
    const search = document.getElementById("providerSearch").value.trim();
    const category = document.getElementById("providerCategory").value;
    const location = (document.getElementById("providerFilterLocation")?.value || "").trim();
    const has_rate = document.getElementById("providerFilterRate")?.value || "all";
    const ratingVal = document.getElementById("providerFilterRating")?.value || "all";
    const verification = document.getElementById("providerFilterVerification")?.value || "all";
    const source = document.getElementById("providerFilterSource")?.value || "";
    const sort = document.getElementById("providerSort")?.value || "id_asc";

    const params = new URLSearchParams({
        search,
        category,
        location,
        has_rate,
        verification,
        source,
        sort,
    });
    if (ratingVal === "rated" || ratingVal === "unrated") {
        params.set("has_rating", ratingVal);
    } else if (ratingVal === "4plus") {
        params.set("min_rating", "4.0");
    }

    const container = document.getElementById("providerList");
    container.innerHTML = '<div class="skeleton-line"></div><div class="skeleton-line"></div>';

    try {
        const data = await apiRequest("/api/providers?" + params.toString());
        const counts = data.counts || {};
        if (counts.total !== undefined) {
            document.getElementById("connStatTotal").textContent = counts.total;
            document.getElementById("connStatTransporters").textContent = counts.transporters ?? 0;
            document.getElementById("connStatElectrical").textContent = counts.electrical ?? 0;
            document.getElementById("connStatRates").textContent = counts.with_rate ?? 0;
            document.getElementById("connStatVerified").textContent = counts.verified ?? 0;
            document.getElementById("connectTabCountDir").textContent = counts.total;
        }
        connectAllProviders = data.providers || [];
        displayProviders(connectAllProviders);
    } catch (err) {
        container.innerHTML = renderEmptyState("Unable to load providers", err.message);
        showToast(err.message, true);
    }
}

function showMoreProviders() {
    connectVisibleLimit += 24;
    displayProviders(connectAllProviders);
}

function showAllProviders() {
    connectVisibleLimit = connectAllProviders.length || 9999;
    displayProviders(connectAllProviders);
}

function displayProviders(list) {
    const container = document.getElementById("providerList");
    const badge = document.getElementById("providerCountBadge");
    const pagBar = document.getElementById("providerPaginationBar");
    badge.textContent = list.length + (list.length === 1 ? " Partner" : " Partners");

    if (!list.length) {
        pagBar.classList.add("hidden");
        container.innerHTML = `<div style="grid-column:1 / -1;">${renderEmptyState(
            "No matching partners",
            "Try clearing your search filter or adjusting advanced filters."
        )}</div>`;
        return;
    }

    const slice = list.slice(0, connectVisibleLimit);
    const hasMore = list.length > slice.length;
    if (hasMore) {
        pagBar.classList.remove("hidden");
        document.getElementById("providerShowingLabel").textContent =
            `Showing ${slice.length} of ${list.length} matching partners`;
    } else {
        pagBar.classList.add("hidden");
    }

    const isAdmin = currentUser && currentUser.role === "admin";
    container.innerHTML = slice
        .map((provider) => {
            const deleteBtn = isAdmin
                ? `<button type="button" class="btn btn-danger btn-sm" onclick="deleteProvider(${provider.id})">Remove</button>`
                : "";
            const verifStatus = provider.verification_status || "Unverified";
            const extRatingHtml =
                provider.external_rating !== null && provider.external_rating !== undefined
                    ? `<span class="badge badge-amber" title="${escapeHtml(provider.rating_source || 'Directory rating')}">★ ${escapeHtml(Number(provider.external_rating).toFixed(1))} (Dir)</span>`
                    : `<span class="badge badge-neutral">Rating: N/A</span>`;
            const userRatingHtml =
                provider.user_review_count > 0
                    ? `<span class="badge badge-teal">★ ${escapeHtml(provider.user_rating_avg)} (${escapeHtml(provider.user_review_count)} user)</span>`
                    : "";
            const trustHtml = provider.trust_indicator
                ? `<span class="badge badge-teal">${escapeHtml(provider.trust_indicator)}</span>`
                : "";
            const connBadge = provider.connection_status
                ? `<span class="badge ${statusBadgeClass(provider.connection_status)}">${escapeHtml(provider.connection_status)}</span>`
                : "";
            const connectBtn =
                provider.connection_status === "Pending" || provider.connection_status === "Connected"
                    ? `<button type="button" class="btn btn-secondary btn-sm" disabled>${escapeHtml(provider.connection_status)}</button>`
                    : `<button type="button" class="btn btn-secondary btn-sm" onclick="sendConnectionRequest(${provider.id})">Connect</button>`;

            return `
                <article class="provider-card">
                    <div>
                        <div class="provider-head">
                            <h4>${escapeHtml(provider.name)}</h4>
                            <span class="badge badge-teal">${escapeHtml(provider.category)}</span>
                        </div>
                        <div class="provider-tags-row">
                            <span class="badge ${statusBadgeClass(verifStatus)}">${escapeHtml(verifStatus)}</span>
                            ${extRatingHtml}
                            ${userRatingHtml}
                            ${trustHtml}
                            ${connBadge}
                        </div>
                        <p class="provider-meta">
                            <strong>${escapeHtml(provider.location)}</strong>
                            ${provider.business_subtype ? ` · ${escapeHtml(provider.business_subtype)}` : ""}
                            <br>${escapeHtml(provider.service)}
                        </p>
                        ${provider.source_name ? `<div class="provider-source-line">Source: ${escapeHtml(provider.source_name)}</div>` : ""}
                    </div>
                    <div>
                        <div class="provider-price">${escapeHtml(provider.price)}</div>
                        <div class="item-actions">
                            <button type="button" class="btn btn-primary btn-sm" onclick="openProviderProfile(${provider.id})">
                                View Profile
                            </button>
                            ${connectBtn}
                            <button type="button" class="btn btn-secondary btn-sm" onclick="requestQuote(${provider.id})">
                                Request Quote
                            </button>
                            ${deleteBtn}
                        </div>
                    </div>
                </article>
            `;
        })
        .join("");
}

async function openProviderProfile(providerId) {
    connectActiveProfileId = providerId;
    const modal = document.getElementById("providerProfileModal");
    const body = document.getElementById("profileModalBody");
    document.getElementById("profileModalName").textContent = "Loading profile...";
    document.getElementById("profileModalSub").textContent = "";
    document.getElementById("profileModalBadges").innerHTML = "";
    body.innerHTML = '<div class="skeleton-line"></div><div class="skeleton-line"></div>';
    modal.classList.remove("hidden");

    try {
        const data = await apiRequest("/api/providers/" + providerId);
        renderProviderProfileModal(data);
    } catch (err) {
        body.innerHTML = renderEmptyState("Unable to load profile", err.message);
    }
}

function renderProviderProfileModal(data) {
    const p = data.provider;
    const reviews = data.reviews || [];
    const connection = data.connection;
    const quotes = data.quotations || [];
    const docs = data.documents || [];
    const isAdmin = currentUser && currentUser.role === "admin";

    document.getElementById("profileModalName").textContent = p.name;
    document.getElementById("profileModalSub").textContent =
        `${p.category}${p.business_subtype ? " · " + p.business_subtype : ""} · ${p.location}`;

    const badges = [
        `<span class="badge badge-teal">${escapeHtml(p.category)}</span>`,
        `<span class="badge ${statusBadgeClass(p.verification_status || "Unverified")}">${escapeHtml(p.verification_status || "Unverified")}</span>`,
    ];
    if (p.external_rating !== null && p.external_rating !== undefined) {
        badges.push(`<span class="badge badge-amber">★ ${escapeHtml(Number(p.external_rating).toFixed(1))} (${escapeHtml(p.rating_source || "Directory")})</span>`);
    }
    if (p.user_review_count > 0) {
        badges.push(`<span class="badge badge-teal">★ ${escapeHtml(p.user_rating_avg)} User Avg (${escapeHtml(p.user_review_count)})</span>`);
    }
    if (p.trust_indicator) {
        badges.push(`<span class="badge badge-teal">${escapeHtml(p.trust_indicator)}</span>`);
    }
    document.getElementById("profileModalBadges").innerHTML = badges.join("");

    const reviewsHtml = reviews.length
        ? reviews
              .map(
                  (r) => `
                <div class="list-item" style="padding:12px;">
                    <div class="provider-head">
                        <strong>${escapeHtml(r.reviewer_name)} (${escapeHtml(r.reviewer_business)})</strong>
                        <span class="badge badge-amber">★ ${escapeHtml(r.rating)} / 5</span>
                    </div>
                    <p style="font-size:13px; margin-top:4px;">${escapeHtml(r.comment)}</p>
                    <div class="provider-source-line">${escapeHtml(r.created_at)}</div>
                </div>
            `
              )
              .join("")
        : `<p class="provider-meta">No platform user reviews yet.</p>`;

    const adminVerifHtml = isAdmin
        ? `
            <div class="profile-section-box">
                <h4>Admin Verification Controls</h4>
                <form class="grid-form" onsubmit="submitProviderVerification(event, ${p.id})">
                    <div class="field-group">
                        <label for="profVerifStatus">Verification Status</label>
                        <select id="profVerifStatus">
                            <option value="Unverified" ${p.verification_status === "Unverified" ? "selected" : ""}>Unverified</option>
                            <option value="Pending Review" ${p.verification_status === "Pending Review" ? "selected" : ""}>Pending Review</option>
                            <option value="Verified" ${p.verification_status === "Verified" ? "selected" : ""}>Verified</option>
                            <option value="Flagged" ${p.verification_status === "Flagged" ? "selected" : ""}>Flagged</option>
                        </select>
                    </div>
                    <div class="field-group">
                        <label for="profVerifNotes">Verification / GST Notes</label>
                        <input type="text" id="profVerifNotes" value="${escapeHtml(p.verification_notes || "")}" placeholder="GSTIN checked, RC verified">
                    </div>
                    <div class="full-span">
                        <button type="submit" class="btn btn-primary btn-sm">Update Verification Status</button>
                    </div>
                </form>
            </div>
        `
        : "";

    document.getElementById("profileModalBody").innerHTML = `
        <div class="profile-section-box">
            <h4>Directory Record &amp; Listed Terms</h4>
            <div class="profile-kv-grid">
                <div><span>Base / Area</span><strong>${escapeHtml(p.location)}</strong></div>
                <div><span>Listed Rate / Price</span><strong>${escapeHtml(p.price)}</strong></div>
                <div><span>Products / Services</span><strong>${escapeHtml(p.service)}</strong></div>
                <div><span>Source</span><strong>${escapeHtml(p.source_name || "Internal Directory")}</strong></div>
                <div><span>Directory Rating</span><strong>${p.external_rating !== null && p.external_rating !== undefined ? "★ " + escapeHtml(Number(p.external_rating).toFixed(1)) + " (" + escapeHtml(p.rating_source) + ")" : "Not listed"}</strong></div>
                <div><span>Verification</span><strong>${escapeHtml(p.verification_status || "Unverified")}</strong></div>
            </div>
            ${p.source_notes ? `<p class="provider-source-line" style="margin-top:10px;"><strong>Source Note:</strong> ${escapeHtml(p.source_notes)}</p>` : ""}
            ${p.verification_notes ? `<p class="provider-source-line"><strong>Verification Note:</strong> ${escapeHtml(p.verification_notes)}</p>` : ""}
        </div>

        ${adminVerifHtml}

        <div class="profile-section-box">
            <h4>Connect &amp; Request Quotation</h4>
            <div class="item-actions" style="margin-top:0; margin-bottom:10px;">
                ${
                    connection && (connection.status === "Pending" || connection.status === "Connected")
                        ? `<span class="badge ${statusBadgeClass(connection.status)}">Connection: ${escapeHtml(connection.status)}</span>`
                        : `<button type="button" class="btn btn-secondary btn-sm" onclick="sendConnectionRequest(${p.id}, true)">Send Connection Request</button>`
                }
                <button type="button" class="btn btn-primary btn-sm" onclick="requestQuote(${p.id})">Request Quick Quote</button>
            </div>
            <p class="provider-meta">Linked quotes: <strong>${quotes.length}</strong> · Linked documents: <strong>${docs.length}</strong></p>
        </div>

        <div class="profile-section-box">
            <h4>Platform User Ratings &amp; Reviews</h4>
            ${reviewsHtml}
            <form class="grid-form" style="margin-top:12px;" onsubmit="submitProviderReview(event, ${p.id})">
                <div class="field-group">
                    <label for="profReviewRating">Your Rating</label>
                    <select id="profReviewRating" required>
                        <option value="5">5 — Excellent</option>
                        <option value="4">4 — Good</option>
                        <option value="3">3 — Average</option>
                        <option value="2">2 — Below Average</option>
                        <option value="1">1 — Poor</option>
                    </select>
                </div>
                <div class="field-group">
                    <label for="profReviewComment">Review Comment</label>
                    <input type="text" id="profReviewComment" placeholder="Share transit experience or responsiveness..." required>
                </div>
                <div class="full-span">
                    <button type="submit" class="btn btn-primary btn-sm">Submit Review</button>
                </div>
            </form>
        </div>
    `;
}

function closeProviderProfile() {
    document.getElementById("providerProfileModal").classList.add("hidden");
    connectActiveProfileId = null;
}

function handleProfileModalBackdrop(event) {
    if (event.target.id === "providerProfileModal") {
        closeProviderProfile();
    }
}

async function submitProviderVerification(event, providerId) {
    event.preventDefault();
    const verification_status = document.getElementById("profVerifStatus").value;
    const verification_notes = document.getElementById("profVerifNotes").value.trim();
    try {
        await apiRequest(`/api/providers/${providerId}/verification`, {
            method: "PATCH",
            body: { verification_status, verification_notes },
        });
        showToast("Partner verification updated to " + verification_status);
        await openProviderProfile(providerId);
        await filterProviders();
    } catch (err) {
        showToast(err.message, true);
    }
}

async function submitProviderReview(event, providerId) {
    event.preventDefault();
    const rating = Number(document.getElementById("profReviewRating").value);
    const comment = document.getElementById("profReviewComment").value.trim();
    try {
        await apiRequest(`/api/providers/${providerId}/reviews`, {
            method: "POST",
            body: { rating, comment },
        });
        showToast("Review submitted!");
        await openProviderProfile(providerId);
        await filterProviders();
    } catch (err) {
        showToast(err.message, true);
    }
}

async function sendConnectionRequest(providerId, refreshProfile = false) {
    try {
        const res = await apiRequest("/api/connect/connections", {
            method: "POST",
            body: {
                provider_id: providerId,
                connection_type: "Partner Inquiry",
                message: "Interested in freight/supply collaboration via RELAY360 CONNECT.",
            },
        });
        showToast("Connection request sent to " + res.connection.provider_name);
        await Promise.all([filterProviders(), loadConnectTabCounts()]);
        if (refreshProfile) await openProviderProfile(providerId);
    } catch (err) {
        showToast(err.message, true);
    }
}

async function loadConnectConnections() {
    const container = document.getElementById("connectConnectionsList");
    container.innerHTML = '<div class="skeleton-line"></div>';
    try {
        const data = await apiRequest("/api/connect/connections");
        const list = data.connections || [];
        document.getElementById("connectTabCountConn").textContent = list.length;

        if (!list.length) {
            container.innerHTML = renderEmptyState(
                "No connection requests yet",
                "Browse the Directory & Filters tab and click Connect on any transporter or electrical supplier."
            );
            return;
        }

        const isAdmin = currentUser && currentUser.role === "admin";
        container.innerHTML = list
            .map((c) => {
                const adminBtns =
                    isAdmin && c.status === "Pending"
                        ? `<button type="button" class="btn btn-primary btn-sm" onclick="updateConnectionStatus(${c.id}, 'Connected')">Approve (Connected)</button>
                           <button type="button" class="btn btn-danger btn-sm" onclick="updateConnectionStatus(${c.id}, 'Declined')">Decline</button>`
                        : "";
                const withdrawBtn =
                    c.status === "Pending"
                        ? `<button type="button" class="btn btn-secondary btn-sm" onclick="updateConnectionStatus(${c.id}, 'Withdrawn')">Withdraw</button>`
                        : "";
                return `
                    <div class="list-item">
                        <div class="provider-head">
                            <h4>${escapeHtml(c.provider_name)}</h4>
                            <span class="badge ${statusBadgeClass(c.status)}">${escapeHtml(c.status)}</span>
                        </div>
                        <p class="provider-meta">
                            ${escapeHtml(c.category)} · ${escapeHtml(c.location)} · Rate: <strong>${escapeHtml(c.price)}</strong> · Type: ${escapeHtml(c.connection_type)}
                            ${c.requester_business ? ` · Requester: ${escapeHtml(c.requester_business)}` : ""}
                        </p>
                        ${c.message ? `<p style="font-size:13px; margin-bottom:8px;">${escapeHtml(c.message)}</p>` : ""}
                        <div class="item-actions">
                            <button type="button" class="btn btn-secondary btn-sm" onclick="openProviderProfile(${c.provider_id})">View Profile</button>
                            ${adminBtns}
                            ${withdrawBtn}
                        </div>
                    </div>
                `;
            })
            .join("");
    } catch (err) {
        container.innerHTML = renderEmptyState("Unable to load connections", err.message);
    }
}

async function updateConnectionStatus(connId, status) {
    try {
        await apiRequest("/api/connect/connections/" + connId, {
            method: "PATCH",
            body: { status },
        });
        showToast("Connection marked " + status);
        await Promise.all([loadConnectConnections(), filterProviders()]);
    } catch (err) {
        showToast(err.message, true);
    }
}

async function populateConnectProviderSelects() {
    if (!connectAllProviders.length) {
        try {
            const data = await apiRequest("/api/providers");
            connectAllProviders = data.providers || [];
        } catch (_) {
            return;
        }
    }
    const quoteSel = document.getElementById("connQuoteProvider");
    const shipSel = document.getElementById("connShipPartner");
    const docSel = document.getElementById("docProviderId");

    const optionsHtml = connectAllProviders
        .map((p) => `<option value="${p.id}">${escapeHtml(p.name)} (${escapeHtml(p.category)} · ${escapeHtml(p.location)})</option>`)
        .join("");
    const nameOptionsHtml = connectAllProviders
        .map((p) => `<option value="${escapeHtml(p.name)}">${escapeHtml(p.name)} (${escapeHtml(p.category)})</option>`)
        .join("");

    if (quoteSel) quoteSel.innerHTML = optionsHtml;
    if (shipSel) shipSel.innerHTML = '<option value="">Any / To be assigned</option>' + nameOptionsHtml;
    if (docSel) docSel.innerHTML = '<option value="">None</option>' + optionsHtml;
}

async function loadConnectQuotesTab() {
    await Promise.all([populateConnectProviderSelects(), loadConnectQuotes()]);
}

async function loadConnectQuotes() {
    const wrap = document.getElementById("connectQuotesCompareWrap");
    wrap.innerHTML = '<div class="skeleton-line"></div>';
    try {
        const data = await apiRequest("/api/quotations");
        const list = data.quotations || [];
        document.getElementById("connectTabCountQuotes").textContent = list.length;

        if (!list.length) {
            wrap.innerHTML = renderEmptyState(
                "No quotations yet",
                "Use Request Quotation on any partner card or the form above to compare quotes side-by-side."
            );
            return;
        }

        const isAdmin = currentUser && currentUser.role === "admin";
        wrap.innerHTML = `
            <div class="rp-table-wrap">
                <table class="rp-table">
                    <thead>
                        <tr>
                            <th>Partner</th>
                            <th>Corridor &amp; Specs</th>
                            <th>Listed Directory Rate</th>
                            <th>Quoted Amount</th>
                            <th>Transit</th>
                            <th>Rating / Verification</th>
                            <th>Status</th>
                            <th>Actions</th>
                        </tr>
                    </thead>
                    <tbody>
                        ${list
                            .map((q) => {
                                const routeStr =
                                    q.pickup || q.destination
                                        ? `${escapeHtml(q.pickup || "—")} → ${escapeHtml(q.destination || "—")}`
                                        : "General Inquiry";
                                const quotedHtml =
                                    q.quoted_amount !== null && q.quoted_amount !== undefined
                                        ? `<strong>${formatINR(q.quoted_amount)}</strong>${q.rate_details ? `<br><span style="font-size:11px; color:var(--text-muted);">${escapeHtml(q.rate_details)}</span>` : ""}`
                                        : `<span style="color:var(--text-muted);">Awaiting quote</span>`;
                                const transitHtml =
                                    q.estimated_transit_days !== null && q.estimated_transit_days !== undefined
                                        ? `${escapeHtml(q.estimated_transit_days)} day(s)`
                                        : "—";
                                const adminQuoteBtn =
                                    isAdmin && q.status === "Pending"
                                        ? `<button type="button" class="btn btn-secondary btn-sm" onclick="adminSubmitQuote(${q.id})">Enter Quote</button>`
                                        : "";
                                const acceptBtn =
                                    q.status === "Pending" || q.status === "Quoted"
                                        ? `<button type="button" class="btn btn-primary btn-sm" onclick="updateConnectQuoteStatus(${q.id}, 'Accepted')">Accept</button>`
                                        : "";
                                const cancelBtn =
                                    q.status !== "Cancelled" && q.status !== "Accepted"
                                        ? `<button type="button" class="btn btn-danger btn-sm" onclick="updateConnectQuoteStatus(${q.id}, 'Cancelled')">Cancel</button>`
                                        : "";
                                return `
                                    <tr class="${q.status === "Accepted" ? "is-best-row" : ""}">
                                        <td>
                                            <strong>${escapeHtml(q.provider_name)}</strong><br>
                                            <span style="font-size:11px; color:var(--text-muted);">${escapeHtml(q.provider_category || "")} · ${escapeHtml(q.provider_location || "")}</span>
                                        </td>
                                        <td>
                                            <strong>${routeStr}</strong><br>
                                            <span style="font-size:11px; color:var(--text-muted);">${escapeHtml(q.notes || q.service)}</span>
                                        </td>
                                        <td class="mono">${escapeHtml(q.provider_listed_price || "Not listed")}</td>
                                        <td class="mono">${quotedHtml}</td>
                                        <td class="mono">${transitHtml}</td>
                                        <td>
                                            <span class="badge ${statusBadgeClass(q.provider_verification || "Unverified")}">${escapeHtml(q.provider_verification || "Unverified")}</span>
                                            ${q.provider_external_rating ? `<br><span style="font-size:11px;">★ ${escapeHtml(q.provider_external_rating)} (Dir)</span>` : ""}
                                        </td>
                                        <td><span class="badge ${statusBadgeClass(q.status)}">${escapeHtml(q.status)}</span></td>
                                        <td>
                                            <div class="item-actions" style="margin:0;">
                                                ${adminQuoteBtn}
                                                ${acceptBtn}
                                                ${cancelBtn}
                                            </div>
                                        </td>
                                    </tr>
                                `;
                            })
                            .join("")}
                    </tbody>
                </table>
            </div>
        `;
    } catch (err) {
        wrap.innerHTML = renderEmptyState("Unable to load quotations", err.message);
    }
}

async function submitConnectShipment(event) {
    event.preventDefault();
    const origin = document.getElementById("connShipOrigin").value.trim();
    const destination = document.getElementById("connShipDest").value.trim();
    const goods_type = document.getElementById("connShipGoods").value;
    const weight = Number(document.getElementById("connShipWeight").value || 1);
    const distance_km = Number(document.getElementById("connShipDistance").value || 50);
    const partner_name = document.getElementById("connShipPartner").value;
    const alsoLoadloop = document.getElementById("connAlsoLoadloop").checked;

    try {
        await apiRequest("/api/shipments", {
            method: "POST",
            body: {
                route: `${origin} → ${destination}`,
                partner_name,
                goods_type,
                medium: "Road",
                distance_km,
                status: "Processing",
            },
        });
        if (alsoLoadloop) {
            const today = new Date().toISOString().slice(0, 10);
            await apiRequest("/api/cargo", {
                method: "POST",
                body: {
                    business: currentUser?.business_name || "RELAY360 Business",
                    pickup: origin,
                    destination,
                    weight,
                    date: today,
                    type: goods_type === "Refrigerated Goods" ? "Refrigerated" : "General",
                    handling: goods_type === "Refrigerated Goods" ? "Refrigerated" : "Standard",
                },
            });
        }
        document.getElementById("connectShipmentForm").reset();
        showToast(
            alsoLoadloop
                ? "Shipment posted & added to LOADLOOP capacity pool!"
                : "Shipment posted successfully!"
        );
    } catch (err) {
        showToast(err.message, true);
    }
}

async function submitConnectQuote(event) {
    event.preventDefault();
    const provider_id = Number(document.getElementById("connQuoteProvider").value);
    const pickup = document.getElementById("connQuotePickup").value.trim();
    const destination = document.getElementById("connQuoteDest").value.trim();
    const notes = document.getElementById("connQuoteNotes").value.trim();

    try {
        const data = await apiRequest("/api/quotations", {
            method: "POST",
            body: { provider_id, pickup, destination, notes },
        });
        document.getElementById("connectQuoteForm").reset();
        await Promise.all([loadConnectQuotes(), loadConnectTabCounts()]);
        showToast("Quotation #" + data.quotation.id + " added to comparison table.");
    } catch (err) {
        showToast(err.message, true);
    }
}

async function adminSubmitQuote(quotationId) {
    const rawAmt = window.prompt("Enter binding quote amount (INR):", "14500");
    if (rawAmt === null) return;
    const rawDays = window.prompt("Estimated transit days:", "2");
    if (rawDays === null) return;
    const rateDetails = window.prompt("Rate details / terms (optional):", "Inclusive of FTL & loading");
    try {
        await apiRequest("/api/quotations/" + quotationId, {
            method: "PATCH",
            body: {
                status: "Quoted",
                quoted_amount: Number(rawAmt),
                estimated_transit_days: Number(rawDays),
                rate_details: rateDetails || "",
            },
        });
        showToast("Quote submitted!");
        await loadConnectQuotes();
    } catch (err) {
        showToast(err.message, true);
    }
}

async function updateConnectQuoteStatus(id, status) {
    try {
        await apiRequest("/api/quotations/" + id, {
            method: "PATCH",
            body: { status },
        });
        showToast("Quotation marked " + status);
        await loadConnectQuotes();
    } catch (err) {
        showToast(err.message, true);
    }
}

async function loadConnectTrackingTab() {
    const select = document.getElementById("trackShipmentSelect");
    try {
        const data = await apiRequest("/api/shipments");
        const ships = data.shipments || [];
        if (!ships.length) {
            select.innerHTML = '<option value="">No shipments available</option>';
            document.getElementById("connectTrackingTimeline").innerHTML = renderEmptyState(
                "No shipments to track",
                "Post a shipment in CONNECT or COORDINATE first."
            );
            return;
        }
        const prev = select.value;
        select.innerHTML = ships
            .map((s) => `<option value="${s.id}">#${s.id} · ${escapeHtml(s.route)} (${escapeHtml(s.status)})</option>`)
            .join("");
        if (prev && ships.some((s) => String(s.id) === prev)) {
            select.value = prev;
        }
        await loadSelectedShipmentTracking();
    } catch (err) {
        showToast(err.message, true);
    }
}

async function loadSelectedShipmentTracking() {
    const id = document.getElementById("trackShipmentSelect").value;
    const wrap = document.getElementById("connectTrackingTimeline");
    if (!id) return;
    wrap.innerHTML = '<div class="skeleton-line"></div>';
    try {
        const data = await apiRequest(`/api/shipments/${id}/tracking`);
        const ship = data.shipment;
        const events = data.events || [];
        document.getElementById("trackShipmentSummary").textContent =
            `${ship.route} · Current Status: ${ship.status} · Partner: ${ship.partner_name || "Unassigned"}`;

        if (!events.length) {
            wrap.innerHTML = renderEmptyState("No checkpoints logged", "Record the first checkpoint on the left.");
            return;
        }

        wrap.innerHTML = `<div class="tracking-timeline">${events
            .map(
                (ev) => `
                <div class="tracking-step">
                    <div class="provider-head">
                        <strong>${escapeHtml(ev.milestone)} — ${escapeHtml(ev.location)}</strong>
                        <span class="badge badge-neutral">${escapeHtml(ev.tracking_mode)}</span>
                    </div>
                    ${ev.notes ? `<p style="font-size:13px; margin-top:4px;">${escapeHtml(ev.notes)}</p>` : ""}
                    <div class="provider-source-line">${escapeHtml(ev.created_at)}</div>
                </div>
            `
            )
            .join("")}</div>`;
    } catch (err) {
        wrap.innerHTML = renderEmptyState("Unable to load tracking", err.message);
    }
}

async function submitTrackingCheckpoint(event) {
    event.preventDefault();
    const shipmentId = document.getElementById("trackShipmentSelect").value;
    if (!shipmentId) {
        showToast("Select a shipment first.", true);
        return;
    }
    const milestone = document.getElementById("trackMilestone").value;
    const location = document.getElementById("trackLocation").value.trim();
    const notes = document.getElementById("trackNotes").value.trim();

    try {
        await apiRequest(`/api/shipments/${shipmentId}/tracking`, {
            method: "POST",
            body: { milestone, location, notes },
        });
        document.getElementById("trackLocation").value = "";
        document.getElementById("trackNotes").value = "";
        showToast("Checkpoint recorded (" + milestone + ")");
        await loadConnectTrackingTab();
    } catch (err) {
        showToast(err.message, true);
    }
}

async function loadConnectDocumentsTab() {
    await populateConnectProviderSelects();
    try {
        const shipData = await apiRequest("/api/shipments");
        const docShipSel = document.getElementById("docShipmentId");
        if (docShipSel) {
            docShipSel.innerHTML =
                '<option value="">None</option>' +
                (shipData.shipments || [])
                    .map((s) => `<option value="${s.id}">#${s.id} · ${escapeHtml(s.route)}</option>`)
                    .join("");
        }
    } catch (_) {
        // Non-fatal
    }
    await loadConnectDocuments();
}

function readFileAsBase64(file) {
    return new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(String(reader.result || ""));
        reader.onerror = () => reject(new Error("Failed to read selected file."));
        reader.readAsDataURL(file);
    });
}

async function submitConnectDocument(event) {
    event.preventDefault();
    const doc_type = document.getElementById("docType").value;
    const title = document.getElementById("docTitle").value.trim();
    const reference_no = document.getElementById("docRefNo").value.trim();
    const provider_id = document.getElementById("docProviderId").value || null;
    const shipment_id = document.getElementById("docShipmentId").value || null;
    const notes = document.getElementById("docNotes").value.trim();
    const fileInput = document.getElementById("docFileInput");

    let file_name = "";
    let mime_type = "";
    let content_base64 = "";

    if (fileInput.files && fileInput.files[0]) {
        const file = fileInput.files[0];
        if (file.size > 1_500_000) {
            showToast("File exceeds 1.5 MB limit.", true);
            return;
        }
        file_name = file.name;
        mime_type = file.type || "application/octet-stream";
        content_base64 = await readFileAsBase64(file);
    }

    try {
        await apiRequest("/api/connect/documents", {
            method: "POST",
            body: {
                doc_type,
                title,
                reference_no,
                provider_id,
                shipment_id,
                file_name,
                mime_type,
                content_base64,
                notes,
            },
        });
        document.getElementById("connectDocumentForm").reset();
        await Promise.all([loadConnectDocuments(), loadConnectTabCounts()]);
        showToast("Document saved to SQLite.");
    } catch (err) {
        showToast(err.message, true);
    }
}

async function loadConnectDocuments() {
    const container = document.getElementById("connectDocumentsList");
    container.innerHTML = '<div class="skeleton-line"></div>';
    try {
        const data = await apiRequest("/api/connect/documents");
        const docs = data.documents || [];
        document.getElementById("connectTabCountDocs").textContent = docs.length;

        if (!docs.length) {
            container.innerHTML = renderEmptyState(
                "No documents uploaded yet",
                "Store LR notes, E-Way Bills, GST invoices, KYC files, or PODs here."
            );
            return;
        }

        const isAdmin = currentUser && currentUser.role === "admin";
        container.innerHTML = docs
            .map((d) => {
                const dlBtn = d.has_file
                    ? `<a class="btn btn-secondary btn-sm" href="/api/connect/documents/${d.id}/download">Download (${escapeHtml(d.file_name || "file")})</a>`
                    : "";
                const verifyBtn =
                    isAdmin && d.status !== "Verified"
                        ? `<button type="button" class="btn btn-primary btn-sm" onclick="verifyConnectDocument(${d.id}, 'Verified')">Mark Verified</button>`
                        : "";
                return `
                    <div class="list-item">
                        <div class="provider-head">
                            <h4>${escapeHtml(d.title)}</h4>
                            <div style="display:flex; gap:6px; flex-wrap:wrap;">
                                <span class="badge badge-teal">${escapeHtml(d.doc_type)}</span>
                                <span class="badge ${statusBadgeClass(d.status)}">${escapeHtml(d.status)}</span>
                            </div>
                        </div>
                        <p class="provider-meta">
                            ${d.reference_no ? `Ref: <span class="mono">${escapeHtml(d.reference_no)}</span> · ` : ""}
                            ${d.provider_name ? `Partner: ${escapeHtml(d.provider_name)} · ` : ""}
                            ${d.shipment_route ? `Shipment: ${escapeHtml(d.shipment_route)}` : ""}
                        </p>
                        ${d.notes ? `<p style="font-size:13px; margin-bottom:8px;">${escapeHtml(d.notes)}</p>` : ""}
                        <div class="item-actions">
                            ${dlBtn}
                            ${verifyBtn}
                            <button type="button" class="btn btn-danger btn-sm" onclick="deleteConnectDocument(${d.id})">Delete</button>
                        </div>
                    </div>
                `;
            })
            .join("");
    } catch (err) {
        container.innerHTML = renderEmptyState("Unable to load documents", err.message);
    }
}

async function verifyConnectDocument(docId, status) {
    try {
        await apiRequest("/api/connect/documents/" + docId, {
            method: "PATCH",
            body: { status },
        });
        showToast("Document marked " + status);
        await loadConnectDocuments();
    } catch (err) {
        showToast(err.message, true);
    }
}

async function deleteConnectDocument(docId) {
    try {
        await apiRequest("/api/connect/documents/" + docId, { method: "DELETE" });
        await Promise.all([loadConnectDocuments(), loadConnectTabCounts()]);
        showToast("Document deleted.");
    } catch (err) {
        showToast(err.message, true);
    }
}

async function requestQuote(providerId) {
    try {
        const data = await apiRequest("/api/quotations", {
            method: "POST",
            body: { provider_id: providerId },
        });
        const q = data.quotation;
        await loadConnectTabCounts();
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
        showToast("Partner added to directory.");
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

/* ---------- SMART ROUTE PLANNER & OPTIMIZER ---------- */

function openRoutePlannerFromCalc() {
    const origin = document.getElementById("calcOrigin").value.trim();
    const dest = document.getElementById("calcDestination").value.trim();
    const weight = document.getElementById("calcWeight").value;
    const goods = document.getElementById("calcGoodsType").value;

    if (origin) document.getElementById("rpOrigin").value = origin;
    if (dest) document.getElementById("rpDestination").value = dest;
    if (weight) document.getElementById("rpWeight").value = weight;
    if (goods) document.getElementById("rpGoodsType").value = goods;

    navigateToPage("routeplanner");
    if (origin && dest && origin.toLowerCase() !== dest.toLowerCase()) {
        runRouteOptimization(null, true);
    }
}

async function initRoutePlanner() {
    await loadRouteHistory();
    if (!currentRoutePlan) {
        await runRouteOptimization(null, false);
    } else if (rpLeafletMap) {
        setTimeout(() => {
            rpLeafletMap.invalidateSize();
            fitAllRoutesOnMap();
        }, 120);
    }
}

function swapRouteLocations() {
    const origEl = document.getElementById("rpOrigin");
    const destEl = document.getElementById("rpDestination");
    const tmp = origEl.value;
    origEl.value = destEl.value;
    destEl.value = tmp;
}

function applyRoutePreset(origin, destination) {
    document.getElementById("rpOrigin").value = origin;
    document.getElementById("rpDestination").value = destination;
    runRouteOptimization(null, true);
}

async function runRouteOptimization(event, savePlan = true) {
    if (event) event.preventDefault();

    const origin = document.getElementById("rpOrigin").value.trim();
    const destination = document.getElementById("rpDestination").value.trim();
    const vehicle_type = document.getElementById("rpVehicleType").value;
    const cargo_weight_tonnes = Number(document.getElementById("rpWeight").value || 8);
    const goods_type = document.getElementById("rpGoodsType").value;
    const fuel_price_per_l = Number(document.getElementById("rpFuelPrice").value || 94.5);
    const priority_mode = document.getElementById("rpPriority").value;
    const scenario = document.getElementById("rpScenario").value;

    if (!origin || !destination) {
        showToast("Please enter both source and destination locations.", true);
        return;
    }
    if (origin.toLowerCase() === destination.toLowerCase()) {
        showToast("Source and destination must be different locations.", true);
        return;
    }

    const btn = document.getElementById("rpSubmitBtn");
    const origBtnText = btn.textContent;
    btn.disabled = true;
    btn.textContent = "Analyzing Routes, Traffic & Weather...";

    try {
        const data = await apiRequest("/api/routes/optimize", {
            method: "POST",
            body: {
                origin,
                destination,
                vehicle_type,
                cargo_weight_tonnes,
                goods_type,
                fuel_price_per_l,
                priority_mode,
                scenario,
                use_live_apis: scenario === "auto",
                save: savePlan,
            },
        });

        renderRouteOptimizationResult(data.optimization);
        if (savePlan) {
            await loadRouteHistory();
            const best = data.optimization.routes.find((r) => r.isRecommended);
            if (best) {
                showToast(
                    `Optimal route: ${best.name} (${formatINR(best.totalCost)} · saves ${formatINR(data.optimization.savings.costSavings)})`
                );
            }
        }
    } catch (err) {
        showToast(err.message, true);
    } finally {
        btn.disabled = false;
        btn.textContent = origBtnText;
    }
}

function renderRouteOptimizationResult(plan) {
    if (!plan || !Array.isArray(plan.routes) || !plan.routes.length) return;
    currentRoutePlan = plan;
    selectedRouteId = plan.recommendedRouteId || plan.routes[0].id;

    const best = plan.routes.find((r) => r.isRecommended) || plan.routes[0];
    const sav = plan.savings || {};
    const src = plan.dataSources || {};

    // Data source badges
    const sourceBadges = document.getElementById("rpDataSourceBadges");
    sourceBadges.innerHTML = `
        <span class="badge badge-teal">Maps: ${escapeHtml(src.maps || "Simulated")}</span>
        <span class="badge badge-neutral">Weather: ${escapeHtml(src.weather || "Simulated")}</span>
        <span class="badge badge-neutral">Traffic: ${escapeHtml(src.traffic || "Simulated")}</span>
    `;

    // Recommendation & Savings Banner
    document.getElementById("rpRecommendationBanner").classList.remove("hidden");
    document.getElementById("rpRecScoreBadge").textContent = `Efficiency ${best.efficiencyScore}/100`;
    document.getElementById("rpRecTitle").textContent = `${best.name} (${best.code})`;
    document.getElementById("rpRecPath").textContent = `${best.routePath} · ${best.distanceKm} km · Total ${formatINR(best.totalCost)}`;
    document.getElementById("rpRecReason").textContent = best.recommendationReason || "";

    document.getElementById("rpSaveCost").textContent = formatINR(sav.costSavings || 0);
    document.getElementById("rpSaveCostPct").textContent =
        `${sav.costSavingsPct || 0}% lower than ${formatINR(sav.baselineWorstCost || best.totalCost)}`;
    document.getElementById("rpSaveTime").textContent = `${sav.timeSavingsMin || 0} min`;
    document.getElementById("rpRecEtaSub").textContent = `Recommended ETA: ${best.estimatedTimeFormatted}`;
    document.getElementById("rpSaveFuel").textContent = `${sav.fuelSavingsLiters || 0} L`;
    document.getElementById("rpSaveCo2").textContent = `${sav.co2SavingsKg || 0} kg CO₂ reduced`;
    document.getElementById("rpSaveRisk").textContent = `${sav.riskReductionPct || 0}%`;
    document.getElementById("rpRecRiskSub").textContent = `Risk ${best.riskScore}/100 (${best.riskLevel})`;

    document.getElementById("rpWorkspace").classList.remove("hidden");
    document.getElementById("rpMatrixCard").classList.remove("hidden");

    document.getElementById("rpMapSubtitle").textContent =
        `${plan.origin.name} → ${plan.destination.name} · ${plan.routes.length} routes evaluated for ${plan.vehicleType} (${plan.cargoWeightTonnes} t)`;
    document.getElementById("rpMapFeedNote").textContent =
        `Feeds: ${src.maps || "Graph"} · ${src.weather || "Weather"}`;

    renderRouteCards();
    renderRouteMatrix();
    redrawRouteMap();
}

function selectRouteOption(routeId) {
    selectedRouteId = routeId;
    renderRouteCards();
    redrawRouteMap();
}

function renderRouteCards() {
    if (!currentRoutePlan) return;
    const container = document.getElementById("rpRouteCards");

    container.innerHTML = currentRoutePlan.routes
        .map((r, idx) => {
            const isRec = r.isRecommended;
            const isSel = r.id === selectedRouteId;
            const labelBadge = isRec
                ? `<span class="badge badge-green">★ Best Optimized</span>`
                : `<span class="badge badge-neutral">Alternative ${idx}</span>`;
            const restrictionsText = (r.roadRestrictions || []).join(" · ");

            return `
                <article class="rp-route-card ${isRec ? "is-recommended" : ""} ${isSel ? "is-selected" : ""}" onclick="selectRouteOption('${escapeHtml(r.id)}')">
                    <div class="rp-route-card-head">
                        <div>
                            <h4>${escapeHtml(r.name)}</h4>
                            <span class="mono" style="font-size:11px; color:var(--text-muted);">${escapeHtml(r.code)} · Efficiency ${escapeHtml(r.efficiencyScore)}/100</span>
                        </div>
                        ${labelBadge}
                    </div>

                    <div class="rp-route-via">${escapeHtml(r.routePath)}</div>

                    <div class="rp-metrics-grid">
                        <div class="rp-metric-cell">
                            <span>Distance</span>
                            <strong>${escapeHtml(r.distanceKm)} km</strong>
                        </div>
                        <div class="rp-metric-cell">
                            <span>Est. Time</span>
                            <strong>${escapeHtml(r.estimatedTimeFormatted)}</strong>
                        </div>
                        <div class="rp-metric-cell is-total">
                            <span>Total Cost</span>
                            <strong>${formatINR(r.totalCost)}</strong>
                        </div>
                        <div class="rp-metric-cell">
                            <span>Fuel (${escapeHtml(r.fuel.consumptionLiters)} L)</span>
                            <strong>${formatINR(r.fuel.fuelCost)}</strong>
                        </div>
                        <div class="rp-metric-cell">
                            <span>Toll Charges</span>
                            <strong>${formatINR(r.tollCharges)}</strong>
                        </div>
                        <div class="rp-metric-cell">
                            <span>Ops &amp; Driver</span>
                            <strong>${formatINR(r.operationalCost)}</strong>
                        </div>
                    </div>

                    <div class="rp-tags-row">
                        <span class="badge ${statusBadgeClass(r.traffic.level)}">Traffic: ${escapeHtml(r.traffic.level)} (+${escapeHtml(r.traffic.delayMinutes)}m)</span>
                        <span class="badge ${statusBadgeClass(r.weather.condition)}">${escapeHtml(r.weather.condition)} · ${escapeHtml(r.weather.tempC)}°C</span>
                        <span class="badge ${statusBadgeClass(r.complianceStatus)}">${escapeHtml(r.complianceStatus)}</span>
                        <span class="badge ${statusBadgeClass(r.riskLevel)}">Risk ${escapeHtml(r.riskScore)}/100</span>
                    </div>

                    <div class="rp-restriction-list">
                        <strong>Road:</strong> ${escapeHtml(r.roadCondition.surface)} (Quality ${escapeHtml(r.roadCondition.qualityScore)}/100 · ${escapeHtml(r.roadCondition.status)})<br>
                        <strong>Restrictions:</strong> ${escapeHtml(restrictionsText || "None")}
                    </div>
                </article>
            `;
        })
        .join("");
}

function renderRouteMatrix() {
    if (!currentRoutePlan) return;
    const tbody = document.getElementById("rpComparisonBody");
    tbody.innerHTML = currentRoutePlan.routes
        .map((r) => {
            return `
                <tr class="${r.isRecommended ? "is-best-row" : ""}" onclick="selectRouteOption('${escapeHtml(r.id)}')" style="cursor:pointer;">
                    <td>
                        <strong>${escapeHtml(r.name)}</strong><br>
                        <span class="mono" style="font-size:11px; color:var(--text-muted);">${escapeHtml(r.code)}${r.isRecommended ? " · RECOMMENDED" : ""}</span>
                    </td>
                    <td class="mono">${escapeHtml(r.distanceKm)} km</td>
                    <td class="mono">${escapeHtml(r.estimatedTimeFormatted)}</td>
                    <td>
                        <span class="badge ${statusBadgeClass(r.traffic.level)}">${escapeHtml(r.traffic.level)}</span><br>
                        <span style="font-size:11px; color:var(--text-muted);">${escapeHtml(r.traffic.congestionPct)}% load · +${escapeHtml(r.traffic.delayMinutes)}m</span>
                    </td>
                    <td class="mono">${escapeHtml(r.fuel.consumptionLiters)} L<br><span style="font-size:11px; color:var(--text-muted);">${formatINR(r.fuel.fuelCost)} (${escapeHtml(r.fuel.efficiencyKmPerL)} km/L)</span></td>
                    <td class="mono">${formatINR(r.tollCharges)}</td>
                    <td class="mono">${formatINR(r.operationalCost)}</td>
                    <td class="mono"><strong>${formatINR(r.totalCost)}</strong></td>
                    <td>
                        <span class="badge ${statusBadgeClass(r.weather.condition)}">${escapeHtml(r.weather.condition)}</span><br>
                        <span style="font-size:11px; color:var(--text-muted);">${escapeHtml(r.weather.tempC)}°C · Vis ${escapeHtml(r.weather.visibilityKm)} km</span>
                    </td>
                    <td>
                        <strong>${escapeHtml(r.roadCondition.surface)}</strong><br>
                        <span style="font-size:11px; color:var(--text-muted);">${escapeHtml((r.roadRestrictions || []).join(", "))}</span>
                    </td>
                    <td>
                        <span class="badge ${statusBadgeClass(r.riskLevel)}">${escapeHtml(r.riskScore)}/100 (${escapeHtml(r.riskLevel)})</span>
                    </td>
                </tr>
            `;
        })
        .join("");
}

function routeLineStyle(route, idx, isSelected) {
    if (route.isRecommended) {
        return {
            color: "#0a8f87",
            weight: isSelected ? 7 : 5,
            opacity: isSelected ? 0.96 : 0.85,
            dashArray: null,
        };
    }
    const altColor = idx % 2 === 1 ? "#d97706" : "#64748b";
    return {
        color: altColor,
        weight: isSelected ? 6 : 3.5,
        opacity: isSelected ? 0.92 : 0.65,
        dashArray: isSelected ? null : "8 7",
    };
}

function redrawRouteMap() {
    if (!currentRoutePlan) return;
    const leafletEl = document.getElementById("rpLeafletMap");
    const svgEl = document.getElementById("rpSvgMapFallback");

    if (typeof L !== "undefined") {
        leafletEl.classList.remove("hidden");
        svgEl.classList.add("hidden");
        renderLeafletRouteMap(currentRoutePlan);
    } else {
        leafletEl.classList.add("hidden");
        svgEl.classList.remove("hidden");
        renderSvgRouteMapFallback(currentRoutePlan);
    }
}

function renderLeafletRouteMap(plan) {
    if (!rpLeafletMap) {
        rpLeafletMap = L.map("rpLeafletMap", { zoomControl: true });
        L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
            attribution: "&copy; OpenStreetMap contributors",
            maxZoom: 18,
        }).addTo(rpLeafletMap);
        rpLayerGroup = L.layerGroup().addTo(rpLeafletMap);
    }

    rpLayerGroup.clearLayers();
    rpPolylineIndex = {};

    const showWeather = document.getElementById("rpLayerWeather").checked;
    const showTraffic = document.getElementById("rpLayerTraffic").checked;
    const showRestrictions = document.getElementById("rpLayerRestrictions").checked;

    // Draw non-selected routes first, then selected/recommended on top
    const ordered = [...plan.routes].sort((a, b) => {
        if (a.id === selectedRouteId) return 1;
        if (b.id === selectedRouteId) return -1;
        return a.isRecommended ? 1 : -1;
    });

    ordered.forEach((r) => {
        const origIdx = plan.routes.findIndex((item) => item.id === r.id);
        const isSel = r.id === selectedRouteId;
        const style = routeLineStyle(r, origIdx, isSel);
        const latlngs = r.geometry && r.geometry.length ? r.geometry : [[plan.origin.lat, plan.origin.lng], [plan.destination.lat, plan.destination.lng]];

        const line = L.polyline(latlngs, style).addTo(rpLayerGroup);
        line.bindPopup(`
            <div style="min-width:210px; font-family:'Plus Jakarta Sans',sans-serif;">
                <strong style="font-size:14px;">${escapeHtml(r.name)}</strong>
                ${r.isRecommended ? '<div style="color:#0a8f87;font-weight:700;font-size:11px;margin:2px 0;">★ RECOMMENDED OPTIMAL ROUTE</div>' : ""}
                <div style="font-size:12px; margin-top:6px;">
                    <div><strong>Distance:</strong> ${escapeHtml(r.distanceKm)} km · <strong>ETA:</strong> ${escapeHtml(r.estimatedTimeFormatted)}</div>
                    <div><strong>Total Cost:</strong> ${formatINR(r.totalCost)} (Fuel ${formatINR(r.fuel.fuelCost)} + Tolls ${formatINR(r.tollCharges)})</div>
                    <div><strong>Traffic:</strong> ${escapeHtml(r.traffic.level)} (+${escapeHtml(r.traffic.delayMinutes)}m)</div>
                    <div><strong>Weather:</strong> ${escapeHtml(r.weather.condition)} (${escapeHtml(r.weather.tempC)}°C)</div>
                </div>
            </div>
        `);
        line.on("click", () => {
            selectedRouteId = r.id;
            renderRouteCards();
        });
        rpPolylineIndex[r.id] = line;

        // Midpoint condition badges on map
        const mid = latlngs[Math.floor(latlngs.length / 2)];
        if (mid && (isSel || r.isRecommended)) {
            const tags = [];
            if (showWeather) tags.push(`${r.weather.condition} ${r.weather.tempC}°C`);
            if (showTraffic) tags.push(`Traffic: ${r.traffic.level}`);
            if (showRestrictions && r.complianceStatus !== "Compliant") {
                tags.push(r.complianceStatus);
            }
            if (tags.length) {
                const isWarn = r.complianceStatus !== "Compliant" || r.riskLevel === "High";
                const badgeIcon = L.divIcon({
                    className: "",
                    html: `<div class="rp-pin-badge ${isWarn ? "is-warn" : ""}">${escapeHtml(tags.join(" · "))}</div>`,
                    iconSize: [200, 24],
                    iconAnchor: [100, 12],
                });
                L.marker(mid, { icon: badgeIcon, interactive: false }).addTo(rpLayerGroup);
            }
        }
    });

    // Origin & Destination markers
    const origMarker = L.circleMarker([plan.origin.lat, plan.origin.lng], {
        radius: 9,
        color: "#ffffff",
        weight: 3,
        fillColor: "#0a8f87",
        fillOpacity: 1,
    }).addTo(rpLayerGroup);
    origMarker.bindPopup(`<strong>Source:</strong> ${escapeHtml(plan.origin.name)}`);

    const destMarker = L.circleMarker([plan.destination.lat, plan.destination.lng], {
        radius: 9,
        color: "#ffffff",
        weight: 3,
        fillColor: "#ff5c28",
        fillOpacity: 1,
    }).addTo(rpLayerGroup);
    destMarker.bindPopup(`<strong>Destination:</strong> ${escapeHtml(plan.destination.name)}`);

    // Waypoint pins for selected route
    const selRoute = plan.routes.find((r) => r.id === selectedRouteId) || plan.routes[0];
    if (selRoute && Array.isArray(selRoute.waypoints)) {
        selRoute.waypoints.forEach((wp) => {
            const wpMarker = L.circleMarker([wp.lat, wp.lng], {
                radius: 5,
                color: "#0b1622",
                weight: 2,
                fillColor: "#39d6c0",
                fillOpacity: 0.95,
            }).addTo(rpLayerGroup);
            wpMarker.bindTooltip(wp.name, { direction: "top" });
        });
    }

    setTimeout(() => {
        rpLeafletMap.invalidateSize();
        fitAllRoutesOnMap();
    }, 60);
}

function fitAllRoutesOnMap() {
    if (!currentRoutePlan || !rpLeafletMap || typeof L === "undefined") return;
    const allPts = [];
    currentRoutePlan.routes.forEach((r) => {
        (r.geometry || []).forEach((pt) => allPts.push(pt));
    });
    if (allPts.length >= 2) {
        rpLeafletMap.fitBounds(L.latLngBounds(allPts), { padding: [36, 36] });
    }
}

function renderSvgRouteMapFallback(plan) {
    const svgEl = document.getElementById("rpSvgMapFallback");
    const allPts = [
        [plan.origin.lat, plan.origin.lng],
        [plan.destination.lat, plan.destination.lng],
    ];
    plan.routes.forEach((r) => (r.geometry || []).forEach((pt) => allPts.push(pt)));

    const lats = allPts.map((p) => p[0]);
    const lngs = allPts.map((p) => p[1]);
    const minLat = Math.min(...lats);
    const maxLat = Math.max(...lats);
    const minLng = Math.min(...lngs);
    const maxLng = Math.max(...lngs);
    const latSpan = Math.max(0.25, maxLat - minLat);
    const lngSpan = Math.max(0.25, maxLng - minLng);

    const W = 720;
    const H = 420;
    const pad = 54;
    const toXY = (lat, lng) => {
        const x = pad + ((lng - minLng) / lngSpan) * (W - pad * 2);
        const y = H - pad - ((lat - minLat) / latSpan) * (H - pad * 2);
        return [x.toFixed(1), y.toFixed(1)];
    };

    const paths = plan.routes
        .map((r, idx) => {
            const isSel = r.id === selectedRouteId;
            const style = routeLineStyle(r, idx, isSel);
            const pts = (r.geometry || []).map((p) => toXY(p[0], p[1]).join(",")).join(" ");
            const dash = style.dashArray ? `stroke-dasharray="${style.dashArray}"` : "";
            return `<polyline points="${pts}" fill="none" stroke="${style.color}" stroke-width="${style.weight}" stroke-opacity="${style.opacity}" stroke-linecap="round" stroke-linejoin="round" ${dash} style="cursor:pointer;" onclick="selectRouteOption('${escapeHtml(r.id)}')"/>`;
        })
        .join("");

    const [ox, oy] = toXY(plan.origin.lat, plan.origin.lng);
    const [dx, dy] = toXY(plan.destination.lat, plan.destination.lng);

    svgEl.innerHTML = `
        <svg viewBox="0 0 ${W} ${H}" width="100%" height="100%" aria-label="Interactive Corridor Route Map">
            <defs>
                <pattern id="rpGrid" width="36" height="36" patternUnits="userSpaceOnUse">
                    <path d="M 36 0 L 0 0 0 36" fill="none" stroke="rgba(255,255,255,0.06)" stroke-width="1"/>
                </pattern>
            </defs>
            <rect width="${W}" height="${H}" fill="url(#rpGrid)"/>
            ${paths}
            <circle cx="${ox}" cy="${oy}" r="9" fill="#0a8f87" stroke="#ffffff" stroke-width="3"/>
            <text x="${ox}" y="${Number(oy) - 14}" fill="#ffffff" font-size="13" font-weight="700" text-anchor="middle">${escapeHtml(plan.origin.name)}</text>
            <circle cx="${dx}" cy="${dy}" r="9" fill="#ff5c28" stroke="#ffffff" stroke-width="3"/>
            <text x="${dx}" y="${Number(dy) - 14}" fill="#ffffff" font-size="13" font-weight="700" text-anchor="middle">${escapeHtml(plan.destination.name)}</text>
        </svg>
    `;
}

async function dispatchOptimizedShipment() {
    if (!currentRoutePlan) return;
    const chosen =
        currentRoutePlan.routes.find((r) => r.id === selectedRouteId) ||
        currentRoutePlan.routes.find((r) => r.isRecommended) ||
        currentRoutePlan.routes[0];

    const routeLabel = `${currentRoutePlan.origin.name} → ${currentRoutePlan.destination.name}`;
    const ratePerKm = Number((chosen.totalCost / Math.max(1, chosen.distanceKm)).toFixed(2));

    try {
        await apiRequest("/api/shipments", {
            method: "POST",
            body: {
                route: routeLabel,
                partner_name: `${chosen.name} (${chosen.code})`,
                goods_type: currentRoutePlan.goodsType,
                medium: "Road",
                distance_km: chosen.distanceKm,
                rate_per_km: ratePerKm,
                total_charge: chosen.totalCost,
                estimated_savings: currentRoutePlan.savings.costSavings || 0,
                status: "Processing",
            },
        });
        showToast(
            `Dispatched ${routeLabel} via ${chosen.code} (saves ${formatINR(currentRoutePlan.savings.costSavings || 0)})`
        );
    } catch (err) {
        showToast(err.message, true);
    }
}

function openDisruptionFromRoute() {
    if (!currentRoutePlan) return;
    const chosen =
        currentRoutePlan.routes.find((r) => r.id === selectedRouteId) ||
        currentRoutePlan.routes[0];
    document.getElementById("disruptionRoute").value =
        `${currentRoutePlan.origin.name} → ${currentRoutePlan.destination.name}`;
    document.getElementById("disruptionIssue").value =
        `${chosen.traffic.bottleneckNote} (${chosen.weather.condition})`;
    navigateToPage("routerescue");
}

async function loadRouteHistory() {
    const container = document.getElementById("rpHistoryList");
    container.innerHTML = '<div class="skeleton-line"></div>';

    try {
        const data = await apiRequest("/api/routes/history");
        routeHistoryItems = data.plans || [];
        if (!routeHistoryItems.length) {
            container.innerHTML = renderEmptyState(
                "No saved route optimizations yet",
                "Run an optimization above to persist comparisons and savings in SQLite."
            );
            return;
        }

        container.innerHTML = routeHistoryItems
            .map((p) => {
                return `
                    <div class="list-item">
                        <div class="provider-head">
                            <h4>${escapeHtml(p.origin)} → ${escapeHtml(p.destination)} · ${escapeHtml(p.recommended_route_name)}</h4>
                            <span class="badge badge-green">Saved ${formatINR(p.estimated_savings)}</span>
                        </div>
                        <p class="provider-meta">
                            ${escapeHtml(p.vehicle_type)} (${escapeHtml(p.cargo_weight_tonnes)} t) · <span class="mono">${escapeHtml(p.distance_km)} km</span> · Total <span class="mono">${formatINR(p.total_cost)}</span> · ${escapeHtml(p.weather_summary)} · Traffic: ${escapeHtml(p.traffic_summary)}
                        </p>
                        <div class="item-actions">
                            <button type="button" class="btn btn-primary btn-sm" onclick="loadSavedRoutePlan(${p.id})">Load on Map</button>
                            <button type="button" class="btn btn-danger btn-sm" onclick="deleteRoutePlan(${p.id})">Delete</button>
                        </div>
                    </div>
                `;
            })
            .join("");
    } catch (err) {
        container.innerHTML = renderEmptyState("Unable to load saved route plans", err.message);
    }
}

function loadSavedRoutePlan(planId) {
    const found = routeHistoryItems.find((p) => p.id === planId);
    if (!found || !found.plan) {
        showToast("Saved route geometry unavailable.", true);
        return;
    }
    document.getElementById("rpOrigin").value = found.origin;
    document.getElementById("rpDestination").value = found.destination;
    document.getElementById("rpVehicleType").value = found.vehicle_type;
    document.getElementById("rpWeight").value = found.cargo_weight_tonnes;
    document.getElementById("rpGoodsType").value = found.goods_type;
    document.getElementById("rpPriority").value = found.priority_mode;
    document.getElementById("rpScenario").value = found.scenario || "auto";
    if (found.plan.fuelPricePerL) {
        document.getElementById("rpFuelPrice").value = found.plan.fuelPricePerL;
    }

    renderRouteOptimizationResult(found.plan);
    window.scrollTo({ top: 0, behavior: "smooth" });
    showToast(`Loaded ${found.origin} → ${found.destination} onto map.`);
}

async function deleteRoutePlan(planId) {
    try {
        await apiRequest("/api/routes/history/" + planId, { method: "DELETE" });
        await loadRouteHistory();
        showToast("Saved route plan deleted.");
    } catch (err) {
        showToast(err.message, true);
    }
}

/* ---------- Keyboard & Init ---------- */

document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") {
        closeShareModal();
        closeProviderProfile();
        closeMobileSidebar();
    }
});

window.addEventListener("DOMContentLoaded", initAuth);
