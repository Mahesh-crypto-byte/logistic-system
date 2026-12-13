"use strict";

const PAGE_META = {
    dashboard: { title: "Dashboard Overview", eyebrow: "Operations Deck" },
    routeplanner: { title: "Smart Route Planner", eyebrow: "Route Optimization & Live Map" },
    ratecompare: { title: "Smart Freight Rates Comparison", eyebrow: "Published & Uploaded USD Tariffs" },
    coco: { title: "CO&CO Collaboration Hub", eyebrow: "Connect & Coordinate" },
    loadloop: { title: "LOOP LOAD Chaining", eyebrow: "Return-Load Loops" },
    routerescue: { title: "Disruption Management", eyebrow: "ROUTERESCUE Triage" },
    telemetry: { title: "Weather & Vehicle Telemetry", eyebrow: "Live IoT Sensors" },
    insights: { title: "Business Insights", eyebrow: "Freight Analytics" },
    complaints: { title: "Complaints & Dispute Management", eyebrow: "LoadLoop Resolution Desk" },
};

let currentUser = null;
let toastTimer = null;
let knownCorridors = [];
let lastCalculatedFreight = null;
let telemetryStreamTimer = null;
let telemetryItems = [];
let currentRoutePlan = null;
let selectedRouteId = null;
let pendingOptimizedRouteDraft = null;
let llSpacePollTimer = null;
let llSpaceCache = { transporters: [], myVehicles: [], requests: [], confirmedConnections: [], unseenNotifications: [], pendingNotifications: [] };
let llActivePopupRequest = null;
let llLinkPopupRequest = null;
let llLastPendingCount = -1;
let routeHistoryItems = [];
let rpLeafletMap = null;
let rpLayerGroup = null;
let rpPolylineIndex = {};
let connectActiveTab = "directory";
let connectAllProviders = [];
let connectVisibleLimit = 24;
let connectActiveProfileId = null;
let connectActiveChatConnId = null;
let connectProjectsCache = [];
let connectErpOrdersCache = [];
let activeLegModalId = null;
let currentAnchorShipmentId = null;
let currentLoopId = null;
let currentCancelledLegId = null;
let tlLang = "en";
let tlRouteMode = "intracity";
let tlStops = [];
let tlLeafletMap = null;
let tlLayerGroup = null;
let tlLastNearbyData = null;
let tlErpData = null;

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
        case "Live":
        case "Handed Over":
        case "Completed":
        case "Approved":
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
        case "In Progress":
        case "Rescue Assigned":
        case "Scheduled":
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
        case "Estimated":
        case "Pending":
        case "Pending Review":
        case "Submitted":
        case "Awaiting Response":
        case "Handover Pending":
        case "Reported":
        case "Under Review":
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
        case "Blocked":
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
    const role = document.getElementById("regRole").value;
    const email = document.getElementById("regEmail").value.trim();
    const password = document.getElementById("regPassword").value;

    try {
        const data = await apiRequest("/api/auth/register", {
            method: "POST",
            body: { name, business_name, role, email, password },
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
    stopLoadloopSpacePolling();
    closeMobileSidebar();
    closeShareModal();
    closeProviderProfile();
    closeLegModal();
    closeLoadloopRequestModal();
    hideTransporterPopupUi();
    hidePopupLinkBar();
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

    document.getElementById("welcomeHeading").textContent = formatWelcomeHeading(user.name, siteLang);

    document
        .getElementById("adminAddProviderCard")
        .classList.toggle("hidden", user.role !== "admin");

    const cargoBusinessInput = document.getElementById("cargoBusiness");
    if (cargoBusinessInput && !cargoBusinessInput.value) {
        cargoBusinessInput.value = user.business_name;
    }

    navigateToPage("dashboard");
    startLoadloopSpacePolling();
}

async function initAuth() {
    initSiteLocalization();
    try {
        const data = await apiRequest("/api/auth/me", { skipAuthRedirect: true });
        onAuthenticated(data.user);
    } catch (_) {
        handleSessionExpired();
    }
    applySiteLanguage(siteLang);
}

/* ---------- Navigation ---------- */

function navigateToPage(page) {
    let target = page;
    let initialTab = null;
    if (page === "connect") target = "coco";
    if (page === "coordinate") {
        target = "coco";
        initialTab = "coordination";
        connectActiveTab = "coordination";
    }
    const btn = document.querySelector(`.nav-btn[data-page="${target}"]`);
    showPage(target, btn);
    if (initialTab) {
        const tabBtn = document.querySelector(`.connect-tab[data-connect-tab="${initialTab}"]`);
        switchConnectTab(initialTab, tabBtn);
    }
}

function openCocoCoordination() {
    navigateToPage("coordinate");
}

function showPage(page, button) {
    const pages = [
        "dashboard",
        "routeplanner",
        "ratecompare",
        "coco",
        "loadloop",
        "routerescue",
        "telemetry",
        "insights",
        "complaints",
    ];

    pages.forEach((name) => {
        const el = document.getElementById(name);
        if (el) el.classList.add("hidden");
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
    applySiteLanguage(siteLang);

    closeMobileSidebar();

    if (page !== "telemetry") {
        stopTelemetryStream();
    }

    if (page === "dashboard") loadDashboard();
    if (page === "routeplanner") initRoutePlanner();
    if (page === "ratecompare") loadFreightComparison();
    if (page === "coco") initConnectHub();
    if (page === "loadloop") loadLoopWorkspace();
    if (page === "routerescue") loadDisruptions();
    if (page === "telemetry") loadTelemetry();
    if (page === "insights") loadInsights();
    if (page === "complaints") loadComplaints();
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
    if (connectActiveTab === "coordination") {
        loadCocoCoordination();
        loadCoordinateData();
        loadCargo();
    }
    if (connectActiveTab === "quotes") loadConnectQuotesTab();
    if (connectActiveTab === "projects") loadConnectProjects();
    if (connectActiveTab === "tracking") loadConnectTrackingTab();
    if (connectActiveTab === "documents") loadConnectDocumentsTab();
    if (connectActiveTab === "analytics") {
        loadCocoActivity();
        loadConnectAnalytics();
    }
}

function switchConnectTab(tab, btn) {
    connectActiveTab = tab;
    document.querySelectorAll("#coco .connect-tab").forEach((el) => el.classList.remove("active"));
    if (btn) btn.classList.add("active");

    ["directory", "connections", "quotes", "projects", "tracking", "documents", "analytics"].forEach((name) => {
        const panel = document.getElementById("connectTab-" + name);
        if (panel) panel.classList.toggle("hidden", name !== tab);
    });
    const coordPanel = document.getElementById("cocoTab-coordination");
    if (coordPanel) coordPanel.classList.toggle("hidden", tab !== "coordination");

    if (tab === "directory") filterProviders();
    if (tab === "connections") loadConnectConnections();
    if (tab === "coordination") {
        loadCocoCoordination();
        loadCoordinateData();
        loadCargo();
    }
    if (tab === "quotes") loadConnectQuotesTab();
    if (tab === "projects") loadConnectProjects();
    if (tab === "tracking") loadConnectTrackingTab();
    if (tab === "documents") loadConnectDocumentsTab();
    if (tab === "analytics") {
        loadCocoActivity();
        loadConnectAnalytics();
    }
}

async function loadConnectTabCounts() {
    try {
        const [connData, quoteData, docData, projData, rfqData, analyticsData, cocoAct] = await Promise.all([
            apiRequest("/api/connect/connections"),
            apiRequest("/api/quotations"),
            apiRequest("/api/connect/documents"),
            apiRequest("/api/connect/projects"),
            apiRequest("/api/connect/rfqs"),
            apiRequest("/api/connect/analytics"),
            apiRequest("/api/coco/activity"),
        ]);
        document.getElementById("connectTabCountConn").textContent = (connData.connections || []).length;
        document.getElementById("connectTabCountQuotes").textContent =
            (quoteData.quotations || []).length + (rfqData.rfqs || []).length;
        document.getElementById("connectTabCountDocs").textContent = (docData.documents || []).length;
        const projEl = document.getElementById("connectTabCountProjects");
        if (projEl) projEl.textContent = (projData.projects || []).length;
        const alertEl = document.getElementById("connectTabCountAlerts");
        if (alertEl) alertEl.textContent = cocoAct.unread_notifications ?? (analyticsData.unread_notifications || 0);

        const cStats = cocoAct.stats || {};
        const coordEl = document.getElementById("cocoTabCountCoord");
        if (coordEl) coordEl.textContent = cStats.ongoing_tasks ?? 0;
        const mConns = document.getElementById("cocoMastConns");
        if (mConns) mConns.textContent = cStats.active_partnerships ?? 0;
        const mTasks = document.getElementById("cocoMastTasks");
        if (mTasks) mTasks.textContent = cStats.ongoing_tasks ?? 0;
        const mConf = document.getElementById("cocoMastConflicts");
        if (mConf) mConf.textContent = cStats.conflicts_count ?? 0;

        connectProjectsCache = projData.projects || [];
        connectErpOrdersCache = analyticsData.erp_orders || [];
        populateMultiRfqSelectors();
    } catch (_) {
        // Non-fatal
    }
}

function selectProviderCategory(category, pillBtn) {
    document.getElementById("providerCategory").value = category;
    document.querySelectorAll("#coco .filter-pill").forEach((btn) => {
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
    if (document.getElementById("providerFilterBadge")) document.getElementById("providerFilterBadge").value = "all";
    if (document.getElementById("providerFilterPort")) document.getElementById("providerFilterPort").value = "";
    if (document.getElementById("providerLogisticsOnly")) document.getElementById("providerLogisticsOnly").checked = false;
    document.getElementById("providerFilterSource").value = "";
    document.getElementById("providerSort").value = "id_asc";
    const allPill = document.querySelector('#coco .filter-pill[data-category="all"]');
    selectProviderCategory("all", allPill);
}

async function filterProviders() {
    const search = document.getElementById("providerSearch").value.trim();
    const category = document.getElementById("providerCategory").value;
    const location = (document.getElementById("providerFilterLocation")?.value || "").trim();
    const has_rate = document.getElementById("providerFilterRate")?.value || "all";
    const ratingVal = document.getElementById("providerFilterRating")?.value || "all";
    const verification = document.getElementById("providerFilterVerification")?.value || "all";
    const badge = document.getElementById("providerFilterBadge")?.value || "all";
    const port = (document.getElementById("providerFilterPort")?.value || "").trim();
    const logistics_only = document.getElementById("providerLogisticsOnly")?.checked ? "1" : "0";
    const source = document.getElementById("providerFilterSource")?.value || "";
    const sort = document.getElementById("providerSort")?.value || "id_asc";

    const params = new URLSearchParams({
        search,
        category,
        location,
        has_rate,
        verification,
        badge,
        port,
        logistics_only,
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
                            ${provider.ports ? `<br><span style="font-size:11.5px; color:var(--text-muted);">Ports: ${escapeHtml(provider.ports)}</span>` : ""}
                            ${provider.capacity_note ? `<br><span style="font-size:11.5px; color:var(--accent-teal);">Capacity: ${escapeHtml(provider.capacity_note)}</span>` : ""}
                            ${provider.contact_phone || provider.contact_email ? `<br><span style="font-size:11px; color:var(--text-muted);">Contact: ${escapeHtml(provider.contact_phone || "")} ${provider.contact_email ? "· " + escapeHtml(provider.contact_email) : ""}</span>` : ""}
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
    const rateCards = data.rateCards || [];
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

    const rateCardsHtml = rateCards.length
        ? `<div class="rp-table-wrap"><table class="rp-table"><thead><tr><th>Lane</th><th>Rate</th><th>Transit</th><th>Valid Till</th></tr></thead><tbody>${rateCards
              .map(
                  (rc) =>
                      `<tr><td><strong>${escapeHtml(rc.lane_from)} → ${escapeHtml(rc.lane_to)}</strong></td><td class="mono">${formatINR(rc.amount)} ${escapeHtml(rc.unit)}</td><td class="mono">${escapeHtml(rc.transit_days)}d</td><td>${escapeHtml(rc.valid_till)}</td></tr>`
              )
              .join("")}</tbody></table></div>`
        : `<p class="provider-meta">No lane rate cards published yet.</p>`;

    const canAddRateCard = currentUser && (currentUser.role === "admin" || currentUser.role === "operator" || p.created_by === currentUser.id);
    const addRateCardHtml = canAddRateCard
        ? `<form class="grid-form" style="margin-top:10px;" onsubmit="submitProviderRateCard(event, ${p.id})">
                <div class="field-group"><label for="rcFrom">From Hub</label><input type="text" id="rcFrom" placeholder="Pune" required></div>
                <div class="field-group"><label for="rcTo">To Hub</label><input type="text" id="rcTo" placeholder="JNPT" required></div>
                <div class="field-group"><label for="rcAmt">Amount (₹)</label><input type="number" id="rcAmt" min="100" value="14500" required></div>
                <div class="field-group"><label for="rcUnit">Unit</label><input type="text" id="rcUnit" value="per trip" required></div>
                <div class="field-group"><label for="rcDays">Transit Days</label><input type="number" id="rcDays" min="1" value="1" required></div>
                <div class="field-group" style="justify-content:flex-end;"><button type="submit" class="btn btn-secondary btn-sm">+ Publish Rate Card</button></div>
            </form>`
        : "";

    document.getElementById("profileModalBody").innerHTML = `
        <div class="profile-section-box">
            <h4>Directory Record, Compliance &amp; Capabilities</h4>
            <div class="profile-kv-grid">
                <div><span>Base / Area</span><strong>${escapeHtml(p.location)}</strong></div>
                <div><span>Listed Rate / Price</span><strong>${escapeHtml(p.price)}</strong></div>
                <div><span>Products / Services</span><strong>${escapeHtml(p.service)}</strong></div>
                <div><span>Source</span><strong>${escapeHtml(p.source_name || "Internal Directory")}</strong></div>
                <div><span>GSTIN / Badge</span><strong>${escapeHtml(p.gst_number || "Not filed")} (${escapeHtml(p.badge_level || p.verification_status || "Unverified")})</strong></div>
                <div><span>IEC / CHA / Licence</span><strong>${escapeHtml(p.iec_licence || "—")}</strong></div>
                <div><span>Ports / Lanes</span><strong>${escapeHtml(p.ports || "—")} · ${escapeHtml(p.lanes || "")}</strong></div>
                <div><span>Capacity / Availability</span><strong>${escapeHtml(p.availability_status || "Available")}${p.capacity_note ? " · " + escapeHtml(p.capacity_note) : ""}</strong></div>
            </div>
            ${p.source_notes ? `<p class="provider-source-line" style="margin-top:10px;"><strong>Source Note:</strong> ${escapeHtml(p.source_notes)}</p>` : ""}
            ${p.verification_notes ? `<p class="provider-source-line"><strong>Verification Note:</strong> ${escapeHtml(p.verification_notes)}</p>` : ""}
        </div>

        <div class="profile-section-box">
            <h4>Structured Lane Rate Cards</h4>
            ${rateCardsHtml}
            ${addRateCardHtml}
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
                        ? `<button type="button" class="btn btn-primary btn-sm" onclick="updateConnectionStatus(${c.id}, 'Accepted')">Accept</button>
                           <button type="button" class="btn btn-danger btn-sm" onclick="updateConnectionStatus(${c.id}, 'Rejected')">Reject</button>`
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
                            ${c.contact_phone || c.contact_email ? `<br>Contact: ${escapeHtml(c.contact_phone || "")} ${c.contact_email ? "· " + escapeHtml(c.contact_email) : ""}` : ""}
                            ${c.requester_business ? ` · Requester: ${escapeHtml(c.requester_business)}` : ""}
                        </p>
                        ${c.message ? `<p style="font-size:13px; margin-bottom:8px;">${escapeHtml(c.message)}</p>` : ""}
                        <div class="item-actions">
                            <button type="button" class="btn btn-primary btn-sm" onclick="openConnectionChat(${c.id}, '${escapeHtml(c.provider_name).replace(/'/g, "\\'")}')">Open Chat</button>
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
    await Promise.all([populateConnectProviderSelects(), populateMultiRfqSelectors(), loadMultiRfqs(), loadConnectQuotes()]);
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

/* ---------- TRUCKLINK MSME (Live Map, Ethical Pricing, OTP/e-POD, ERP & Multi-Language) ---------- */

const TL_I18N = {
    en: {
        heroTitle: "LOOP LOAD — Live Truck Map, Shared Loads & MSME ERP",
        heroSub: "Book nearby trucks or share tonnage on the same route, chain return loads (Pune → JNPT → Bhiwandi → Pune), and manage GST billing & orders.",
        ben1T: "Lower Cost via Load Sharing",
        ben1S: "Share partial truck space & cut empty return legs.",
        ben2T: "Pay Only for Your Tons",
        ben2S: "Tonnage & material-based pricing, overload blocked.",
        ben3T: "Ethical & Fair Guardrails",
        ben3S: "No surge exploitation, route price cap & driver guarantee.",
        ben4T: "Transport + Billing + ERP",
        ben4S: "GST invoice, E-Way bill, LR/Bilty, UPI & orders in one place.",
        bookTitle: "Cargo Details & Booking Mode",
        trucksTitle: "Nearby Verified Trucks",
    },
    hi: {
        heroTitle: "लूप लोड — लाइव ट्रक मैप, शेयर्ड लोड और MSME ERP",
        heroSub: "नज़दीकी ट्रक बुक करें या एक ही रूट पर टन भार साझा करें, रिटर्न लोड जोड़ें और GST बिलिंग व ऑर्डर प्रबंधित करें।",
        ben1T: "लोड शेयरिंग से कम लागत",
        ben1S: "आंशिक ट्रक स्थान साझा करें और खाली वापसी कम करें।",
        ben2T: "केवल अपने टन का भुगतान करें",
        ben2S: "टन भार व सामग्री आधारित मूल्य, ओवरलोड ब्लॉक।",
        ben3T: "पारदर्शी और नैतिक मूल्य",
        ben3S: "कोई सर्ज वसूली नहीं, रूट प्राइस कैप और ड्राइवर गारंटी।",
        ben4T: "परिवहन + बिलिंग + ERP",
        ben4S: "GST चालान, ई-वे बिल, LR/बिल्टी, UPI और ऑर्डर एक स्थान पर।",
        bookTitle: "माल विवरण और बुकिंग मोड",
        trucksTitle: "नज़दीकी सत्यापित ट्रक",
    },
    mr: {
        heroTitle: "लूप लोड — लाइव्ह ट्रक मॅप, शेअर्ड लोड आणि MSME ERP",
        heroSub: "जवळचे ट्रक बुक करा किंवा एकाच मार्गावर टनभार शेअर करा, परतीचे लोड जोडा आणि GST बिलिंग व्यवस्थापित करा.",
        ben1T: "लोड शेअरिंगमुळे कमी खर्च",
        ben1S: "अर्धवट ट्रक जागा शेअर करा आणि रिकामे परतीचे फेरे टाळा.",
        ben2T: "फक्त तुमच्या टनाचे पैसे द्या",
        ben2S: "टनभार व मालाच्या प्रकारानुसार दर, ओव्हरलोडला मनाई.",
        ben3T: "पारदर्शक व न्याय्य दर",
        ben3S: "कोणताही सर्ज दर नाही, मार्ग दर मर्यादा आणि चालक हमी.",
        ben4T: "वाहतूक + बिलिंग + ERP",
        ben4S: "GST पावती, ई-वे बिल, LR/बिल्टी, UPI आणि ऑर्डर एकाच ठिकाणी.",
        bookTitle: "मालाचा तपशील आणि बुकिंग प्रकार",
        trucksTitle: "जवळचे सत्यापित ट्रक",
    },
};

function setTruckLinkLang(lang, btn) {
    tlLang = TL_I18N[lang] ? lang : "en";
    document.querySelectorAll(".tl-lang-btn").forEach((b) => b.classList.remove("active"));
    if (btn) btn.classList.add("active");
    const t = TL_I18N[tlLang];
    const setIf = (id, val) => {
        const el = document.getElementById(id);
        if (el) el.textContent = val;
    };
    setIf("tlHeroTitle", t.heroTitle);
    setIf("tlHeroSubtitle", t.heroSub);
    setIf("tlBen1Title", t.ben1T);
    setIf("tlBen1Sub", t.ben1S);
    setIf("tlBen2Title", t.ben2T);
    setIf("tlBen2Sub", t.ben2S);
    setIf("tlBen3Title", t.ben3T);
    setIf("tlBen3Sub", t.ben3S);
    setIf("tlBen4Title", t.ben4T);
    setIf("tlBen4Sub", t.ben4S);
    setIf("tlBookFormTitle", t.bookTitle);
    setIf("tlTrucksTitle", t.trucksTitle);
}

function switchLoopTab(tab, btn) {
    document.querySelectorAll(".loop-tab-panel").forEach((p) => p.classList.add("hidden"));
    document.getElementById("loopTab-" + tab).classList.remove("hidden");
    document.querySelectorAll("[data-loop-tab]").forEach((b) => b.classList.remove("active"));
    if (btn) btn.classList.add("active");

    if (tab === "map") {
        refreshTruckLinkMap();
        loadTruckLinkBookings();
        loadTruckLinkDisputes();
        if (tlLeafletMap) {
            setTimeout(() => tlLeafletMap.invalidateSize(), 60);
        }
    } else if (tab === "space") {
        loadLoadloopSpace();
    } else if (tab === "collab") {
        loadCollabWorkspace();
    } else if (tab === "chain") {
        loadLoopChainOnly();
    } else if (tab === "erp") {
        loadErpWorkspace();
    }
}

async function refreshAllLoopAndTruckLink() {
    await Promise.all([
        refreshTruckLinkMap(),
        loadTruckLinkBookings(),
        loadTruckLinkDisputes(),
        loadLoadloopSpace(),
        loadCollabWorkspace(),
        loadLoopChainOnly(),
        loadErpWorkspace(),
    ]);
    showToast("Live TruckLink & Loop Load feed refreshed.");
}

function setTruckLinkRouteMode(mode) {
    tlRouteMode = mode;
    document.getElementById("tlModeIntraBtn").className =
        mode === "intracity" ? "btn btn-primary btn-sm" : "btn btn-secondary btn-sm";
    document.getElementById("tlModeInterBtn").className =
        mode === "intercity" ? "btn btn-primary btn-sm" : "btn btn-secondary btn-sm";
    if (mode === "intercity") {
        document.getElementById("tlPickupAddress").value = "Wing-E1, E/1, Malad West, Mumbai";
        document.getElementById("tlDropAddress").value = "MIDC Chakan Phase II, Pune";
    } else {
        document.getElementById("tlPickupAddress").value = "Wing-E1, E/1, Malad West, Mumbai";
        document.getElementById("tlDropAddress").value = "Bhiwandi Logistics Park, Thane";
    }
    refreshTruckLinkMap();
}

function resetTruckLinkMap() {
    tlStops = [];
    renderTruckLinkStops();
    setTruckLinkRouteMode("intracity");
}

function locateUserOnTruckLinkMap() {
    const pickupEl = document.getElementById("tlPickupAddress");
    if (navigator.geolocation) {
        navigator.geolocation.getCurrentPosition(
            (pos) => {
                showToast(`Located near ${pos.coords.latitude.toFixed(4)}, ${pos.coords.longitude.toFixed(4)}`);
                refreshTruckLinkMap();
            },
            () => {
                pickupEl.value = "Wing-E1, E/1, Malad West, Mumbai";
                showToast("Snapped to Malad West, Mumbai hub.");
                refreshTruckLinkMap();
            },
            { timeout: 3000 }
        );
    } else {
        pickupEl.value = "Wing-E1, E/1, Malad West, Mumbai";
        refreshTruckLinkMap();
    }
}

function addTruckLinkStop() {
    const input = document.getElementById("tlNewStopInput");
    const val = input.value.trim();
    if (!val) return;
    tlStops.push(val);
    input.value = "";
    renderTruckLinkStops();
    refreshTruckLinkMap();
}

function removeTruckLinkStop(idx) {
    tlStops.splice(idx, 1);
    renderTruckLinkStops();
    refreshTruckLinkMap();
}

function renderTruckLinkStops() {
    const container = document.getElementById("tlStopsPills");
    container.innerHTML = tlStops
        .map(
            (s, i) => `
            <span class="badge badge-amber" style="gap:6px;">
                Stop ${i + 1}: ${escapeHtml(s)}
                <button type="button" onclick="removeTruckLinkStop(${i})" style="border:0;background:transparent;cursor:pointer;font-weight:700;">×</button>
            </span>
        `
        )
        .join("");
}

function getTruckLinkWeightTonnes() {
    const val = Number(document.getElementById("tlWeightValue").value || 0);
    const unit = document.getElementById("tlWeightUnit").value;
    return unit === "kg" ? val / 1000.0 : val;
}

function onTruckLinkMaterialChange() {
    const mat = document.getElementById("tlMaterialType").value;
    document.getElementById("tlHazmatNotice").classList.toggle("hidden", mat !== "Chemicals");
    refreshTruckLinkMap();
}

async function refreshTruckLinkMap() {
    const weightTonnes = Math.max(0.1, getTruckLinkWeightTonnes() || 1.5);
    const params = new URLSearchParams({
        route_mode: tlRouteMode,
        booking_mode: document.getElementById("tlBookingMode").value,
        material_type: document.getElementById("tlMaterialType").value,
        pickup: document.getElementById("tlPickupAddress").value.trim(),
        drop: document.getElementById("tlDropAddress").value.trim(),
        weight_tonnes: String(weightTonnes),
        stops_count: String(tlStops.length),
    });

    try {
        const data = await apiRequest("/api/trucklink/nearby?" + params.toString());
        tlLastNearbyData = data;
        document.getElementById("tlMapSummaryLabel").textContent =
            `Route: ${data.distanceKm} km · ${data.trucks.length} Verified Trucks (${tlRouteMode === "intercity" ? "Mumbai → Pune" : "Malad West Cluster"})`;
        renderTruckLinkMapCanvas(data);
        renderTruckLinkTrucks(data);
    } catch (err) {
        showToast(err.message, true);
    }
}

function _truckMarkerSvg(headingDeg, vehicleType) {
    return `
        <div style="transform:rotate(${Number(headingDeg || 0)}deg); width:32px; height:32px; display:grid; place-items:center;" title="${escapeHtml(vehicleType)}">
            <svg width="26" height="26" viewBox="0 0 24 24" fill="#f59e0b" stroke="#111827" stroke-width="1.6">
                <rect x="2" y="6" width="13" height="10" rx="2"></rect>
                <path d="M15 9h4l3 3v4h-7V9z" fill="#fb923c"></path>
                <circle cx="6.5" cy="17.5" r="2" fill="#111827"></circle>
                <circle cx="17.5" cy="17.5" r="2" fill="#111827"></circle>
            </svg>
        </div>
    `;
}

function renderTruckLinkMapCanvas(data) {
    const leafletEl = document.getElementById("tlLeafletMap");
    const svgEl = document.getElementById("tlSvgMapFallback");

    if (typeof L !== "undefined") {
        svgEl.classList.add("hidden");
        leafletEl.classList.remove("hidden");
        if (!tlLeafletMap) {
            tlLeafletMap = L.map("tlLeafletMap", { zoomControl: true });
            L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
                maxZoom: 18,
                attribution: "&copy; OpenStreetMap",
            }).addTo(tlLeafletMap);
            tlLayerGroup = L.layerGroup().addTo(tlLeafletMap);
        }
        tlLayerGroup.clearLayers();

        // Blue route line
        const poly = L.polyline(data.routePoints, {
            color: "#2563eb",
            weight: 5,
            opacity: 0.85,
        }).addTo(tlLayerGroup);

        // Green pickup pin & Red drop pin
        const pickupIcon = L.divIcon({
            className: "",
            html: '<div style="width:16px;height:16px;border-radius:50%;background:#16a34a;border:3px solid #fff;box-shadow:0 2px 6px rgba(0,0,0,0.4);"></div>',
            iconSize: [16, 16],
            iconAnchor: [8, 8],
        });
        const dropIcon = L.divIcon({
            className: "",
            html: '<div style="width:16px;height:16px;border-radius:50%;background:#dc2626;border:3px solid #fff;box-shadow:0 2px 6px rgba(0,0,0,0.4);"></div>',
            iconSize: [16, 16],
            iconAnchor: [8, 8],
        });

        L.marker(data.pickup.coords, { icon: pickupIcon })
            .bindPopup(`<strong>Pickup (पिकअप):</strong><br>${escapeHtml(data.pickup.address)}`)
            .addTo(tlLayerGroup);
        L.marker(data.drop.coords, { icon: dropIcon })
            .bindPopup(`<strong>Drop (ड्रॉप):</strong><br>${escapeHtml(data.drop.address)}`)
            .addTo(tlLayerGroup);

        // Rotated yellow/orange truck icons clustered around pickup
        (data.trucks || []).forEach((t) => {
            const tIcon = L.divIcon({
                className: "",
                html: _truckMarkerSvg(t.headingDeg, t.vehicleType),
                iconSize: [32, 32],
                iconAnchor: [16, 16],
            });
            L.marker([t.lat, t.lon], { icon: tIcon })
                .bindPopup(`<strong>${escapeHtml(t.vehicleType)} (${escapeHtml(t.truckCode)})</strong><br>Driver: ${escapeHtml(t.driverName)} (${t.driverRating}★)<br>ETA: ${t.etaMinutes}m · ${formatINR(t.totalAmount)}`)
                .addTo(tlLayerGroup);
        });

        tlLeafletMap.fitBounds(poly.getBounds(), { padding: [46, 46] });
    } else {
        // Crisp light-mode SVG map fallback
        leafletEl.classList.add("hidden");
        svgEl.classList.remove("hidden");
        svgEl.innerHTML = `
            <svg viewBox="0 0 800 360" style="width:100%;height:100%;background:#f8fafc;">
                <defs>
                    <pattern id="tlGrid" width="40" height="40" patternUnits="userSpaceOnUse">
                        <path d="M 40 0 L 0 0 0 40" fill="none" stroke="#e2e8f0" stroke-width="1"/>
                    </pattern>
                </defs>
                <rect width="800" height="360" fill="url(#tlGrid)"/>
                <path d="M 150 185 Q 400 120 650 175" fill="none" stroke="#2563eb" stroke-width="5" stroke-linecap="round"/>
                <circle cx="150" cy="185" r="10" fill="#16a34a" stroke="#fff" stroke-width="3"/>
                <text x="90" y="218" fill="#111827" font-size="12" font-weight="700">${escapeHtml(data.pickup.address.slice(0, 28))} (पिकअप)</text>
                <circle cx="650" cy="175" r="10" fill="#dc2626" stroke="#fff" stroke-width="3"/>
                <text x="540" y="208" fill="#111827" font-size="12" font-weight="700">${escapeHtml(data.drop.address.slice(0, 28))} (ड्रॉप)</text>
                ${(data.trucks || [])
                    .map((t, idx) => {
                        const x = 115 + (idx % 3) * 42;
                        const y = 135 + Math.floor(idx / 3) * 85;
                        return `<g transform="translate(${x},${y}) rotate(${t.headingDeg})"><rect x="-10" y="-7" width="20" height="14" rx="3" fill="#f59e0b" stroke="#111827" stroke-width="1.5"/></g>`;
                    })
                    .join("")}
            </svg>
        `;
    }
}

function renderTruckLinkTrucks(data) {
    const container = document.getElementById("tlTrucksList");
    const trucks = data.trucks || [];
    if (!trucks.length) {
        container.innerHTML = renderEmptyState("No trucks nearby", "Try changing your pickup location.");
        return;
    }

    container.innerHTML = trucks
        .map((t) => {
            const blocked = t.overloaded || !t.hazmatCompliant;
            const reasonBadge = t.overloaded
                ? `<span class="badge badge-danger">Overload Blocked (Max ${t.capacityTonnes}t)</span>`
                : !t.hazmatCompliant
                ? `<span class="badge badge-amber">Lacks HAZMAT Permit</span>`
                : `<span class="badge badge-green">KYC · RC · Insurance Verified</span>`;

            return `
                <div class="tl-truck-card ${t.overloaded ? "is-overloaded" : ""}">
                    <div class="provider-head">
                        <div>
                            <div style="display:flex; align-items:center; gap:8px; flex-wrap:wrap;">
                                <span class="tl-truck-icon-pill">${escapeHtml(t.vehicleType)}</span>
                                <strong>${escapeHtml(t.truckCode)}</strong>
                                <span class="badge badge-neutral">${t.capacityTonnes}t / ${t.volumeCbm}cbm</span>
                            </div>
                            <p class="provider-meta" style="margin-top:6px;">
                                Driver: <strong>${escapeHtml(t.driverName)}</strong> (${t.driverRating}★) · ETA <span class="mono">${t.etaMinutes} min</span> · ${escapeHtml(t.hubArea)}
                            </p>
                        </div>
                        <div style="text-align:right;">
                            <div class="mono" style="font-size:18px; font-weight:700; color:#111827;">${formatINR(t.totalAmount)}</div>
                            <div class="mono" style="font-size:11px; color:var(--accent-teal);">
                                ₹${t.ratePerTon}/ton · ₹${t.ratePerKm}/km
                            </div>
                        </div>
                    </div>

                    <div class="tl-fare-breakdown">
                        <div><span>Base Fare</span><strong>${formatINR(t.baseFare)}</strong></div>
                        <div><span>Tolls</span><strong>${formatINR(t.tollCharges)}</strong></div>
                        <div><span>Loading/Unload</span><strong>${formatINR(t.loadingCharges)}</strong></div>
                        <div><span>GST (5%)</span><strong>${formatINR(t.gstAmount)}</strong></div>
                    </div>

                    <div style="display:flex; justify-content:space-between; align-items:center; gap:8px; flex-wrap:wrap;">
                        <div style="display:flex; gap:6px; flex-wrap:wrap;">
                            ${reasonBadge}
                            <span class="badge badge-teal">Driver Guarantee: ${formatINR(t.driverPayoutGuarantee)}</span>
                        </div>
                        <button type="button" class="btn btn-primary btn-sm" ${blocked ? "disabled style='opacity:0.5;cursor:not-allowed;'" : ""} onclick="bookTruckLinkTruck(${t.truckId})">
                            ${t.overloaded ? "Overload Blocked" : !t.hazmatCompliant ? "Permit Required" : "Confirm Booking"}
                        </button>
                    </div>
                </div>
            `;
        })
        .join("");
}

async function bookTruckLinkTruck(truckId) {
    const material_type = document.getElementById("tlMaterialType").value;
    const hazardous_declared = document.getElementById("tlHazmatDeclared").checked;
    const weight_tonnes = getTruckLinkWeightTonnes();

    try {
        const res = await apiRequest("/api/trucklink/bookings", {
            method: "POST",
            body: {
                truck_id: truckId,
                pickup_address: document.getElementById("tlPickupAddress").value.trim(),
                drop_address: document.getElementById("tlDropAddress").value.trim(),
                stops: tlStops,
                route_mode: tlRouteMode,
                material_type,
                hazardous_declared,
                weight_tonnes,
                dimensions_note: document.getElementById("tlDimensions").value.trim(),
                booking_mode: document.getElementById("tlBookingMode").value,
                payment_method: document.getElementById("tlPaymentMethod").value,
            },
        });
        const bk = res.booking;
        showToast(`Booked ${bk.truck_code}! Pickup OTP: ${bk.pickup_otp} · GST Invoice ${res.invoice.invoice_no} generated.`);
        await Promise.all([loadTruckLinkBookings(), loadErpWorkspace()]);
    } catch (err) {
        showToast(err.message, true);
    }
}

async function loadTruckLinkBookings() {
    const container = document.getElementById("tlBookingsList");
    if (!container) return;
    try {
        const data = await apiRequest("/api/trucklink/bookings");
        const list = data.bookings || [];
        if (!list.length) {
            container.innerHTML = renderEmptyState("No TruckLink bookings yet", "Select a verified truck above to book and receive Pickup/Drop OTPs.");
            return;
        }
        container.innerHTML = list
            .map((b) => {
                const otpActions = !b.pickup_verified
                    ? `<div class="item-actions">
                           <input type="text" id="tlOtpIn-${b.id}" class="control-input" placeholder="Pickup OTP (${b.pickup_otp})" style="width:165px;padding:6px 9px;">
                           <button type="button" class="btn btn-primary btn-sm" onclick="verifyTruckLinkOtp(${b.id}, 'pickup')">Verify Pickup OTP</button>
                       </div>`
                    : !b.drop_verified
                    ? `<div class="item-actions">
                           <input type="text" id="tlOtpIn-${b.id}" class="control-input" placeholder="Drop OTP (${b.drop_otp})" style="width:150px;padding:6px 9px;">
                           <input type="text" id="tlEpodRec-${b.id}" class="control-input" placeholder="e-POD Receiver Name" style="width:165px;padding:6px 9px;">
                           <button type="button" class="btn btn-primary btn-sm" onclick="verifyTruckLinkOtp(${b.id}, 'drop')">Verify Drop OTP &amp; e-POD</button>
                       </div>`
                    : `<p style="font-size:12.5px; color:var(--accent-green); font-weight:600; margin-top:8px;">
                           ✓ e-POD Captured · Receiver: ${escapeHtml(b.epod_receiver)}
                       </p>`;

                return `
                    <div class="list-item">
                        <div class="provider-head">
                            <div>
                                <h4>#${b.id} · ${escapeHtml(b.vehicle_type)} (${escapeHtml(b.truck_code)})</h4>
                                <p class="provider-meta">
                                    ${escapeHtml(b.pickup_address)} → ${escapeHtml(b.drop_address)} · ${escapeHtml(b.material_type)} (${b.weight_tonnes}t, ${b.booking_mode})
                                </p>
                            </div>
                            <span class="badge ${statusBadgeClass(b.status)}">${escapeHtml(b.status)}</span>
                        </div>
                        <div style="display:flex; gap:8px; flex-wrap:wrap; margin:6px 0;">
                            <span class="tl-otp-box">Pickup OTP: ${escapeHtml(b.pickup_otp)}</span>
                            <span class="tl-otp-box">Drop OTP: ${escapeHtml(b.drop_otp)}</span>
                            <span class="badge badge-teal">${formatINR(b.total_amount)}</span>
                        </div>
                        ${otpActions}
                    </div>
                `;
            })
            .join("");
    } catch (err) {
        container.innerHTML = renderEmptyState("Unable to load bookings", err.message);
    }
}

async function verifyTruckLinkOtp(bookingId, stage) {
    const otp = document.getElementById(`tlOtpIn-${bookingId}`).value.trim();
    const recEl = document.getElementById(`tlEpodRec-${bookingId}`);
    const epod_receiver = recEl ? recEl.value.trim() : "";

    try {
        await apiRequest(`/api/trucklink/bookings/${bookingId}/verify-otp`, {
            method: "POST",
            body: { stage, otp, epod_receiver },
        });
        showToast(stage === "pickup" ? "Pickup OTP verified — In Transit!" : "Drop OTP & e-POD verified — Delivered!");
        await Promise.all([loadTruckLinkBookings(), loadErpWorkspace()]);
    } catch (err) {
        showToast(err.message, true);
    }
}

async function loadTruckLinkDisputes() {
    const container = document.getElementById("tlDisputesList");
    if (!container) return;
    try {
        const data = await apiRequest("/api/trucklink/disputes");
        const list = data.disputes || [];
        if (!list.length) {
            container.innerHTML = "<p class=\"provider-meta\">No open disputes or grievances.</p>";
            return;
        }
        container.innerHTML = list
            .map(
                (d) => `
                <div class="list-item">
                    <div class="provider-head">
                        <strong>${escapeHtml(d.category)}</strong>
                        <span class="badge badge-amber">${escapeHtml(d.status)}</span>
                    </div>
                    <p class="provider-meta" style="margin-top:4px;">${escapeHtml(d.description)}</p>
                </div>
            `
            )
            .join("");
    } catch (_) {
        // Ignore
    }
}

async function submitTruckLinkDispute(event) {
    event.preventDefault();
    const booking_id = document.getElementById("tlDisputeBookingId").value || null;
    const category = document.getElementById("tlDisputeCategory").value;
    const description = document.getElementById("tlDisputeDesc").value.trim();
    try {
        await apiRequest("/api/trucklink/disputes", {
            method: "POST",
            body: { booking_id, category, description },
        });
        document.getElementById("tlDisputeForm").reset();
        showToast("Grievance ticket submitted.");
        await loadTruckLinkDisputes();
    } catch (err) {
        showToast(err.message, true);
    }
}

/* ---------- MSME ERP SUITE (Orders, Directory, GST Invoices, Payments, Reports) ---------- */

async function loadErpWorkspace() {
    try {
        const data = await apiRequest("/api/erp/overview");
        tlErpData = data;
        const r = data.reports || {};
        document.getElementById("erpMonthlyExpense").textContent = formatINR(r.monthlyLogisticsExpense);
        document.getElementById("erpCostPerTon").textContent = formatINR(r.costPerTon);
        document.getElementById("erpCostPerKm").textContent = formatINR(r.costPerKm);
        document.getElementById("erpOnTimePct").textContent = (r.onTimeDeliveryPct ?? 100) + "%";
        document.getElementById("erpTonnesSub").textContent = (r.totalTonnesShipped ?? 0) + " T SHIPPED";

        renderErpOrders(data.orders || []);
        renderErpContacts(data.contacts || []);
        renderErpInvoices(data.invoices || []);
        renderErpPayments(data.payments || []);
    } catch (err) {
        showToast(err.message, true);
    }
}

function renderErpOrders(orders) {
    const el = document.getElementById("erpOrdersList");
    if (!orders.length) {
        el.innerHTML = "<p class=\"provider-meta\">No sales orders yet.</p>";
        return;
    }
    el.innerHTML = orders
        .map(
            (o) => `
            <div class="list-item">
                <div class="provider-head">
                    <strong>${escapeHtml(o.order_no)} · ${escapeHtml(o.customer_name)}</strong>
                    <span class="badge ${statusBadgeClass(o.order_status)}">${escapeHtml(o.order_status)}</span>
                </div>
                <p class="provider-meta">
                    SKU: <span class="mono">${escapeHtml(o.sku)}</span> · ${escapeHtml(o.material_type)} · <span class="mono">${o.weight_tonnes}t</span>
                </p>
                <p class="provider-meta">${escapeHtml(o.pickup_address)} → ${escapeHtml(o.drop_address)}</p>
                ${
                    o.order_status === "Inventory Ready"
                        ? `<div class="item-actions">
                               <button type="button" class="btn btn-primary btn-sm" onclick="dispatchErpOrder(${o.id})">Create Shipment from Order</button>
                           </div>`
                        : ""
                }
            </div>
        `
        )
        .join("");
}

function renderErpContacts(contacts) {
    const el = document.getElementById("erpContactsList");
    if (!contacts.length) {
        el.innerHTML = "<p class=\"provider-meta\">No saved contacts.</p>";
        return;
    }
    el.innerHTML = contacts
        .map(
            (c) => `
            <div class="list-item">
                <div class="provider-head">
                    <strong>${escapeHtml(c.name)}</strong>
                    <span class="badge badge-neutral">${escapeHtml(c.contact_type)}</span>
                </div>
                <p class="provider-meta">GSTIN: <span class="mono">${escapeHtml(c.gstin || "N/A")}</span> · ${escapeHtml(c.city)}</p>
                <p class="provider-meta">${escapeHtml(c.address)}</p>
                <div class="item-actions">
                    <button type="button" class="btn btn-secondary btn-sm" onclick='applyErpAddress(${JSON.stringify(c.address)}, "pickup")'>Use as Pickup</button>
                    <button type="button" class="btn btn-secondary btn-sm" onclick='applyErpAddress(${JSON.stringify(c.address)}, "drop")'>Use as Drop</button>
                </div>
            </div>
        `
        )
        .join("");
}

function applyErpAddress(addr, target) {
    if (target === "pickup") {
        document.getElementById("tlPickupAddress").value = addr;
    } else {
        document.getElementById("tlDropAddress").value = addr;
    }
    const mapTabBtn = document.querySelector('[data-loop-tab="map"]');
    switchLoopTab("map", mapTabBtn);
    showToast(`Applied ${target} address to TruckLink map.`);
}

function renderErpInvoices(invoices) {
    const el = document.getElementById("erpInvoicesList");
    if (!invoices.length) {
        el.innerHTML = renderEmptyState("No GST invoices yet", "Confirm a TruckLink booking to auto-generate GST Invoice, LR/Bilty, Challan & E-Way Bill.");
        return;
    }
    el.innerHTML = invoices
        .map(
            (inv) => `
            <div class="list-item">
                <div class="provider-head">
                    <strong>${escapeHtml(inv.invoice_no)}</strong>
                    <span class="badge ${inv.payment_status === "Paid" ? "badge-green" : "badge-amber"}">${escapeHtml(inv.payment_status)}</span>
                </div>
                <p class="provider-meta">
                    LR/Bilty: <span class="mono">${escapeHtml(inv.lr_bilty_no)}</span> · Challan: <span class="mono">${escapeHtml(inv.challan_no)}</span> · EWB: <span class="mono">${escapeHtml(inv.eway_bill_no)}</span>
                </p>
                <p class="provider-meta">
                    Taxable: ${formatINR(inv.taxable_amount)} + GST: ${formatINR(inv.gst_amount)} = <strong class="mono">${formatINR(inv.total_amount)}</strong>
                </p>
                ${
                    inv.payment_status !== "Paid"
                        ? `<div class="item-actions">
                               <button type="button" class="btn btn-primary btn-sm" onclick="payErpInvoice(${inv.id})">Pay &amp; Reconcile via UPI</button>
                           </div>`
                        : ""
                }
            </div>
        `
        )
        .join("");
}

function renderErpPayments(payments) {
    const el = document.getElementById("erpPaymentsList");
    if (!payments.length) {
        el.innerHTML = renderEmptyState("No payments yet", "UPI, Wallet, and MSME Credit transactions will appear here.");
        return;
    }
    el.innerHTML = payments
        .map(
            (p) => `
            <div class="list-item">
                <div class="provider-head">
                    <strong>${escapeHtml(p.reference_id)} (${escapeHtml(p.method)})</strong>
                    <span class="badge badge-green">${escapeHtml(p.status)}</span>
                </div>
                <p class="provider-meta">
                    Amount: <strong class="mono">${formatINR(p.amount)}</strong> · ${p.reconciled ? "Auto-Reconciled ✓" : "Pending"}
                </p>
            </div>
        `
        )
        .join("");
}

async function submitErpOrder(event) {
    event.preventDefault();
    try {
        await apiRequest("/api/erp/orders", {
            method: "POST",
            body: {
                customer_name: document.getElementById("erpOrdCustomer").value.trim(),
                sku: document.getElementById("erpOrdSku").value.trim(),
                material_type: document.getElementById("erpOrdMaterial").value,
                weight_tonnes: Number(document.getElementById("erpOrdWeight").value),
                pickup_address: document.getElementById("erpOrdPickup").value.trim(),
                drop_address: document.getElementById("erpOrdDrop").value.trim(),
            },
        });
        document.getElementById("erpOrderForm").reset();
        showToast("Sales order saved to MSME ERP.");
        await loadErpWorkspace();
    } catch (err) {
        showToast(err.message, true);
    }
}

async function dispatchErpOrder(orderId) {
    try {
        const res = await apiRequest(`/api/erp/orders/${orderId}/dispatch`, {
            method: "POST",
            body: {},
        });
        showToast(`Dispatched! Linked Shipment #${res.shipmentId} created.`);
        await loadErpWorkspace();
    } catch (err) {
        showToast(err.message, true);
    }
}

async function submitErpContact(event) {
    event.preventDefault();
    try {
        await apiRequest("/api/erp/contacts", {
            method: "POST",
            body: {
                name: document.getElementById("erpContName").value.trim(),
                contact_type: document.getElementById("erpContType").value,
                gstin: document.getElementById("erpContGstin").value.trim(),
                city: document.getElementById("erpContCity").value.trim(),
                address: document.getElementById("erpContAddress").value.trim(),
            },
        });
        document.getElementById("erpContactForm").reset();
        showToast("Contact address saved to MSME directory.");
        await loadErpWorkspace();
    } catch (err) {
        showToast(err.message, true);
    }
}

async function payErpInvoice(invoiceId) {
    try {
        await apiRequest("/api/erp/payments", {
            method: "POST",
            body: { invoice_id: invoiceId, method: "UPI" },
        });
        showToast("Invoice paid & auto-reconciled via UPI.");
        await loadErpWorkspace();
    } catch (err) {
        showToast(err.message, true);
    }
}

function exportErpCsv() {
    if (!tlErpData) {
        showToast("Load ERP workspace first.", true);
        return;
    }
    const rows = [
        ["InvoiceNo", "LR_Bilty", "Challan", "EWayBill", "Party", "Taxable", "GST", "Total", "Status"],
        ...(tlErpData.invoices || []).map((i) => [
            i.invoice_no, i.lr_bilty_no, i.challan_no, i.eway_bill_no, i.party_name,
            i.taxable_amount, i.gst_amount, i.total_amount, i.payment_status,
        ]),
    ];
    const csv = rows.map((r) => r.map((v) => `"${String(v ?? "").replace(/"/g, '""')}"`).join(",")).join("\n");
    const blob = new Blob([csv], { type: "text/csv;charset=utf-8;" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = "trucklink_msme_erp_report.csv";
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
    showToast("Exported Excel-compatible CSV report.");
}

/* ---------- MODE A & MODE B: SMART CARGO & MULTI-TRANSPORT COLLABORATION ---------- */

let lastCollabQuery = null;

async function loadCollabWorkspace() {
    if (currentUser) {
        const compA = document.getElementById("collabCompanyName");
        const compB = document.getElementById("collabBName");
        if (compA && !compA.value) compA.value = currentUser.business_name;
        if (compB && !compB.value) compB.value = currentUser.business_name;
    }

    try {
        const data = await apiRequest("/api/loop/collab/overview");
        renderCollabTrucks(data.companyTrucks || []);
        renderCollabBookings(data.sharedBookings || []);
    } catch (err) {
        showToast(err.message, true);
    }
}

function renderCollabTrucks(trucks) {
    const el = document.getElementById("collabTrucksList");
    if (!trucks.length) {
        el.innerHTML = renderEmptyState("No Mode A trucks published", "Transport Company A can publish truck details & extra space above.");
        return;
    }
    el.innerHTML = trucks
        .map((t) => {
            const utilPct = Math.min(100, Math.round((Number(t.occupied_tonnes) / Math.max(0.1, Number(t.total_capacity_tonnes))) * 100));
            return `
                <div class="list-item">
                    <div class="provider-head">
                        <div>
                            <h4>${escapeHtml(t.company_name)} · <span class="mono">${escapeHtml(t.truck_code)}</span></h4>
                            <p class="provider-meta">${escapeHtml(t.vehicle_type)} · ${escapeHtml(t.route)} · Departs ${escapeHtml(t.departure_time)}</p>
                        </div>
                        <span class="badge ${t.available_capacity_tonnes > 0 ? "badge-teal" : "badge-green"}">${escapeHtml(t.status)}</span>
                    </div>
                    <div class="capacity-meter">
                        <div class="capacity-meter-labels">
                            <span>Loaded: ${t.occupied_tonnes}t / ${t.total_capacity_tonnes}t</span>
                            <strong>${t.available_capacity_tonnes}t extra space · ${formatINR(t.rate_per_ton)}/t</strong>
                        </div>
                        <div class="capacity-track"><div class="capacity-fill" style="width:${utilPct}%;"></div></div>
                    </div>
                </div>
            `;
        })
        .join("");
}

function renderCollabBookings(bookings) {
    const el = document.getElementById("collabBookingsList");
    if (!bookings.length) {
        el.innerHTML = renderEmptyState("No combined cargo bookings yet", "Use Mode B to match and combine cargo into a Company A truck.");
        return;
    }
    el.innerHTML = bookings
        .map((b) => {
            const nextBtn =
                b.tracking_stage === "Booking Confirmed"
                    ? `<button type="button" class="btn btn-secondary btn-sm" onclick="updateCollabBookingStatus(${b.id}, 'In Transit')">Mark In Transit</button>`
                    : b.tracking_stage === "In Transit"
                    ? `<button type="button" class="btn btn-primary btn-sm" onclick="updateCollabBookingStatus(${b.id}, 'Combined Cargo Delivered')">Confirm Combined Delivery</button>`
                    : "";
            return `
                <div class="list-item">
                    <div class="provider-head">
                        <div>
                            <h4>${escapeHtml(b.confirmation_code)} · ${escapeHtml(b.pickup_location)} → ${escapeHtml(b.delivery_destination)}</h4>
                            <p class="provider-meta">
                                Company A: <strong>${escapeHtml(b.company_a_name)}</strong> (${escapeHtml(b.truck_code)}) + Company B: <strong>${escapeHtml(b.company_b_name)}</strong>
                            </p>
                        </div>
                        <span class="badge ${statusBadgeClass(b.tracking_stage === "Combined Cargo Delivered" ? "Delivered" : b.tracking_stage)}">${escapeHtml(b.tracking_stage)}</span>
                    </div>
                    <p class="provider-meta">
                        ${escapeHtml(b.material_type)} · <span class="mono">${b.quantity_tonnes}t</span> · Charge: <strong class="mono">${formatINR(b.combined_charge)}</strong> · Saved <strong class="mono" style="color:var(--accent-green);">${formatINR(b.savings_amount)}</strong>
                    </p>
                    <div class="item-actions">${nextBtn}</div>
                </div>
            `;
        })
        .join("");
}

async function submitCollabTruck(event) {
    event.preventDefault();
    try {
        await apiRequest("/api/loop/collab/trucks", {
            method: "POST",
            body: {
                company_name: document.getElementById("collabCompanyName").value.trim(),
                truck_code: document.getElementById("collabTruckCode").value.trim(),
                vehicle_type: document.getElementById("collabVehicleType").value,
                rate_per_ton: Number(document.getElementById("collabRatePerTon").value),
                total_capacity_tonnes: Number(document.getElementById("collabTotalCap").value),
                occupied_tonnes: Number(document.getElementById("collabOccupied").value),
                current_location: document.getElementById("collabCurLoc").value.trim(),
                destination: document.getElementById("collabDest").value.trim(),
                route: document.getElementById("collabRoute").value.trim(),
            },
        });
        document.getElementById("collabTruckForm").reset();
        showToast("Mode A truck & available extra space published!");
        await loadCollabWorkspace();
    } catch (err) {
        showToast(err.message, true);
    }
}

async function findCollabMatches(event) {
    event.preventDefault();
    const query = {
        company_b_name: document.getElementById("collabBName").value.trim(),
        material_type: document.getElementById("collabMatType").value,
        quantity_tonnes: Number(document.getElementById("collabQty").value),
        pickup_location: document.getElementById("collabPickup").value.trim(),
        delivery_destination: document.getElementById("collabDropDest").value.trim(),
    };
    lastCollabQuery = query;

    const listEl = document.getElementById("collabMatchesList");
    listEl.innerHTML = '<div class="skeleton-line"></div>';
    try {
        const res = await apiRequest("/api/loop/collab/match", {
            method: "POST",
            body: query,
        });
        const matches = res.matches || [];
        if (!matches.length) {
            listEl.innerHTML = renderEmptyState("No matching Company A trucks", "Publish a Mode A truck on the left or adjust pickup/destination & tonnage.");
            return;
        }
        listEl.innerHTML = matches
            .map(
                (m) => `
                <div class="match-card is-shared">
                    <div class="provider-head">
                        <h4>${escapeHtml(m.companyAName)} · ${escapeHtml(m.truckCode)} (${escapeHtml(m.vehicleType)})</h4>
                        <span class="badge badge-teal">${m.newUtilizationPct}% Combined Util</span>
                    </div>
                    <p class="provider-meta">
                        Route: ${escapeHtml(m.route)} · Free Space: <strong class="mono">${m.availableCapacityTonnes}t</strong> · Rate: <span class="mono">${formatINR(m.ratePerTon)}/t</span>
                    </p>
                    <p style="font-size:13px; font-weight:600; color:var(--accent-teal);">
                        Shared Cargo Cost: <span class="mono">${formatINR(m.combinedCharge)}</span> (Save ~${formatINR(m.estimatedSavings)} vs separate truck)
                    </p>
                    <div class="item-actions">
                        <button type="button" class="btn btn-primary btn-sm" onclick="combineCollabCargo(${m.truckId})">
                            Coordinate &amp; Combine Cargo (Mode B)
                        </button>
                    </div>
                </div>
            `
            )
            .join("");
    } catch (err) {
        listEl.innerHTML = renderEmptyState("Match failed", err.message);
        showToast(err.message, true);
    }
}

async function combineCollabCargo(truckId) {
    const q = lastCollabQuery || {
        company_b_name: document.getElementById("collabBName").value.trim(),
        material_type: document.getElementById("collabMatType").value,
        quantity_tonnes: Number(document.getElementById("collabQty").value),
        pickup_location: document.getElementById("collabPickup").value.trim(),
        delivery_destination: document.getElementById("collabDropDest").value.trim(),
    };
    try {
        const res = await apiRequest("/api/loop/collab/combine", {
            method: "POST",
            body: { company_truck_id: truckId, ...q, booking_mode: "Mode B" },
        });
        showToast(`Confirmed ${res.booking.confirmation_code}! Cargo combined into ${res.truck.truck_code}.`);
        document.getElementById("collabMatchesList").innerHTML = "";
        await loadCollabWorkspace();
    } catch (err) {
        showToast(err.message, true);
    }
}

async function updateCollabBookingStatus(bookingId, tracking_stage) {
    try {
        await apiRequest(`/api/loop/collab/bookings/${bookingId}/status`, {
            method: "POST",
            body: { tracking_stage },
        });
        showToast("Combined delivery updated: " + tracking_stage);
        await loadCollabWorkspace();
    } catch (err) {
        showToast(err.message, true);
    }
}

/* ---------- LOOP LOAD (Return-Load Chaining, Escrow, Docs, Chat, Alerts) ---------- */

function _defaultWindowInputs() {
    const startEl = document.getElementById("loopWinStart");
    const endEl = document.getElementById("loopWinEnd");
    if (!startEl.value || !endEl.value) {
        const tomorrow = new Date(Date.now() + 24 * 3600 * 1000);
        const yyyy = tomorrow.getUTCFullYear();
        const mm = String(tomorrow.getUTCMonth() + 1).padStart(2, "0");
        const dd = String(tomorrow.getUTCDate()).padStart(2, "0");
        startEl.value = `${yyyy}-${mm}-${dd}T07:00`;
        endEl.value = `${yyyy}-${mm}-${dd}T10:00`;
    }
}

async function previewLoopDiscount() {
    const base_rate = Number(document.getElementById("loopBaseRate").value || 0);
    const is_flexible_window = document.getElementById("loopFlexible").checked;
    if (base_rate <= 0) return;

    try {
        const res = await apiRequest("/api/loop/preview-discount", {
            method: "POST",
            body: { base_rate, is_flexible_window },
        });
        document.getElementById("loopDiscountPreviewText").textContent =
            is_flexible_window
                ? `Discounted Rate: ${formatINR(res.discountedRate)} (Save ${formatINR(res.savingsAmount)} from ${formatINR(res.baseRate)})`
                : `Standard Rate: ${formatINR(res.baseRate)} (Mark flexible for 12% loop discount)`;
        document.getElementById("loopDiscountBadge").textContent =
            is_flexible_window ? `${res.discountPct}% Loop Discount` : "Fixed Window";
    } catch (_) {
        // Ignore preview error while typing.
    }
}

async function loadLoopWorkspace() {
    const activeTabBtn = document.querySelector("[data-loop-tab].active");
    const activeTab = activeTabBtn ? activeTabBtn.dataset.loopTab : "map";
    if (activeTab === "map") {
        await Promise.all([refreshTruckLinkMap(), loadTruckLinkBookings(), loadTruckLinkDisputes()]);
        if (tlLeafletMap) {
            setTimeout(() => tlLeafletMap.invalidateSize(), 60);
        }
    } else if (activeTab === "space") {
        await loadLoadloopSpace();
    } else if (activeTab === "collab") {
        await loadCollabWorkspace();
    } else if (activeTab === "erp") {
        await loadErpWorkspace();
    } else {
        await loadLoopChainOnly();
    }
}

async function loadLoopChainOnly() {
    const chainsEl = document.getElementById("loopChainsList");
    chainsEl.innerHTML = '<div class="skeleton-line"></div><div class="skeleton-line"></div>';
    _defaultWindowInputs();

    try {
        const data = await apiRequest("/api/loop/overview");
        const role = currentUser ? currentUser.role : "business";
        const isOperator = role === "operator" || role === "admin";
        const isExporter = role === "business" || role === "admin";

        document.getElementById("exporterLoopPanel").classList.toggle("hidden", !isExporter);
        document.getElementById("operatorLoopPanel").classList.toggle("hidden", !isOperator);
        document.getElementById("loopRolePill").textContent =
            role === "operator" ? "Truck Operator View" : role === "admin" ? "Admin Operations" : "Exporter View";
        document.getElementById("loopConfigBanner").textContent =
            `Max ${data.config.maxDeadheadKm} km deadhead · Max ${data.config.maxLegs} legs per loop · ${data.config.loadingMinutes}m loading buffer · Ranked by least empty km, highest payout, least waiting`;

        renderLoopAlerts(data.alerts || []);
        if (isExporter) {
            renderExporterOffers(data.loadOffers || []);
            previewLoopDiscount();
        }
        if (isOperator) {
            renderOperatorControls(data.vehicles || [], data.loadOffers || []);
        }
        renderLoopChains(data.loops || [], data.standaloneBookings || [], isOperator);
    } catch (err) {
        chainsEl.innerHTML = renderEmptyState("Unable to load Loop Load", err.message);
        showToast(err.message, true);
    }
}

function renderLoopAlerts(alerts) {
    const card = document.getElementById("loopAlertsCard");
    const list = document.getElementById("loopAlertsList");
    if (!alerts.length) {
        card.classList.add("hidden");
        return;
    }
    card.classList.remove("hidden");
    list.innerHTML = alerts
        .map(
            (a) => `
            <div class="alert-row ${a.is_read ? "is-read" : ""}">
                <div>
                    <span class="badge ${statusBadgeClass(a.severity)}" style="margin-right:8px;">${escapeHtml(a.alert_type)}</span>
                    <span style="font-size:13px; font-weight:500;">${escapeHtml(a.message)}</span>
                </div>
                ${
                    !a.is_read
                        ? `<button type="button" class="btn btn-secondary btn-sm" onclick="markLoopAlertRead(${a.id})">Mark Read</button>`
                        : `<span class="mono" style="font-size:11px; color:var(--text-muted);">Read</span>`
                }
            </div>
        `
        )
        .join("");
}

async function markLoopAlertRead(alertId) {
    try {
        await apiRequest(`/api/loop/alerts/${alertId}/read`, { method: "POST", body: {} });
        await loadLoopWorkspace();
    } catch (err) {
        showToast(err.message, true);
    }
}

function renderExporterOffers(offers) {
    const el = document.getElementById("exporterOffersList");
    const mine = offers.filter((o) => o.status === "Open");
    if (!mine.length) {
        el.innerHTML = renderEmptyState(
            "No open load offers",
            "Post a load on the left with a flexible window to attract return-loop trucks."
        );
        return;
    }
    el.innerHTML = mine
        .map(
            (o) => `
            <div class="list-item">
                <div class="provider-head">
                    <h4>${escapeHtml(o.pickup_location)} → ${escapeHtml(o.drop_location)}</h4>
                    <span class="badge ${o.is_flexible_window ? "badge-teal" : "badge-neutral"}">
                        ${o.is_flexible_window ? "Flexible · 12% Off" : "Fixed Window"}
                    </span>
                </div>
                <p class="provider-meta">
                    <span class="mono">${escapeHtml(o.weight_tonnes)} t</span> · <span class="mono">${escapeHtml(o.volume_cbm)} cbm</span> · ${escapeHtml(o.required_vehicle_type)} · ${escapeHtml(o.cargo_type)}
                </p>
                <p class="provider-meta">
                    Rate: <strong class="mono">${formatINR(o.discounted_rate)}</strong> (Base ${formatINR(o.base_rate)}) · Window: ${escapeHtml(o.pickup_window_start.slice(0, 16))}
                </p>
                <div class="item-actions">
                    <button type="button" class="btn btn-secondary btn-sm" onclick="bookLoadNormal(${o.id})">
                        No Loop Match? Book Normal Shipment
                    </button>
                </div>
            </div>
        `
        )
        .join("");
}

function renderOperatorControls(vehicles, offers) {
    const sel = document.getElementById("operatorVehicleSelect");
    const prev = sel.value;
    sel.innerHTML = vehicles.length
        ? vehicles
              .map(
                  (v) =>
                      `<option value="${v.id}">${escapeHtml(v.vehicle_code)} · ${escapeHtml(v.vehicle_type)} (${escapeHtml(v.max_weight_tonnes)}t / ${escapeHtml(v.max_volume_cbm)}cbm · Hub: ${escapeHtml(v.current_hub)})</option>`
              )
              .join("")
        : '<option value="">No trucks registered</option>';
    if (prev && vehicles.some((v) => String(v.id) === prev)) {
        sel.value = prev;
    }

    const listEl = document.getElementById("operatorOpenLoadsList");
    const open = offers.filter((o) => o.status === "Open");
    if (!open.length) {
        listEl.innerHTML = renderEmptyState("No open loads right now", "Check back soon or test by posting a load as an exporter.");
        return;
    }
    listEl.innerHTML = open
        .map(
            (o) => `
            <div class="list-item">
                <div class="provider-head">
                    <h4>${escapeHtml(o.pickup_location)} → ${escapeHtml(o.drop_location)}</h4>
                    <span class="mono" style="font-weight:700; color:var(--accent-teal);">${formatINR(o.discounted_rate)}</span>
                </div>
                <p class="provider-meta">
                    ${escapeHtml(o.business_name)} · <span class="mono">${escapeHtml(o.weight_tonnes)} t</span> · <span class="mono">${escapeHtml(o.volume_cbm)} cbm</span> · ${escapeHtml(o.required_vehicle_type)} · ${escapeHtml(o.cargo_type)}
                </p>
                <p class="provider-meta">
                    Window: ${escapeHtml(o.pickup_window_start.slice(0, 16))} → ${escapeHtml(o.pickup_window_end.slice(11, 16))} · Permits: ${escapeHtml(o.required_permits || "None")}
                </p>
                <div class="item-actions">
                    <button type="button" class="btn btn-primary btn-sm" onclick="acceptInitialLoad(${o.id})">
                        Accept Trip &amp; Suggest Return Loop
                    </button>
                </div>
            </div>
        `
        )
        .join("");
}

async function submitLoopLoad(event) {
    event.preventDefault();
    const toIso = (val) => (val.length === 16 ? val + ":00+00:00" : val);
    const payload = {
        pickup_location: document.getElementById("loopPickup").value.trim(),
        drop_location: document.getElementById("loopDrop").value.trim(),
        pickup_window_start: toIso(document.getElementById("loopWinStart").value),
        pickup_window_end: toIso(document.getElementById("loopWinEnd").value),
        weight_tonnes: Number(document.getElementById("loopWeight").value),
        volume_cbm: Number(document.getElementById("loopVolume").value),
        required_vehicle_type: document.getElementById("loopVehicleType").value,
        cargo_type: document.getElementById("loopCargoType").value,
        required_permits: document.getElementById("loopPermits").value.trim(),
        base_rate: Number(document.getElementById("loopBaseRate").value),
        is_flexible_window: document.getElementById("loopFlexible").checked,
    };

    try {
        const res = await apiRequest("/api/loop/loads", { method: "POST", body: payload });
        showToast("Load posted (" + formatINR(res.loadOffer.discounted_rate) + ")!");
        await loadLoopWorkspace();
    } catch (err) {
        showToast(err.message, true);
    }
}

async function bookLoadNormal(offerId) {
    try {
        const res = await apiRequest(`/api/loop/loads/${offerId}/book-normal`, {
            method: "POST",
            body: {},
        });
        showToast("Booked as normal standalone shipment #" + res.shipment.id);
        await loadLoopWorkspace();
    } catch (err) {
        showToast(err.message, true);
    }
}

async function acceptInitialLoad(offerId) {
    const vehicle_id = Number(document.getElementById("operatorVehicleSelect").value || 0) || null;
    try {
        const res = await apiRequest("/api/loop/accept", {
            method: "POST",
            body: { load_offer_id: offerId, vehicle_id },
        });
        const leg1 = res.shipments[0];
        currentLoopId = res.loop.id;
        currentAnchorShipmentId = leg1.id;
        showToast("Trip accepted! Finding compatible return legs...");
        await loadLoopWorkspace();
        await loadLoopSuggestions(leg1.id);
    } catch (err) {
        showToast(err.message, true);
    }
}

async function loadLoopSuggestions(anchorShipmentId, loopId = null) {
    if (loopId !== null) currentLoopId = loopId;
    currentAnchorShipmentId = anchorShipmentId;
    const panel = document.getElementById("operatorSuggestionsPanel");
    panel.innerHTML = '<div class="skeleton-line"></div><div class="skeleton-line"></div>';

    const vehicleId = document.getElementById("operatorVehicleSelect").value || "";
    try {
        const data = await apiRequest(
            `/api/loop/suggestions?anchor_shipment_id=${anchorShipmentId}&vehicle_id=${encodeURIComponent(vehicleId)}`
        );
        const anchor = data.anchorShipment;
        const nextLegs = data.nextLegs || [];
        const fullLoops = data.fullLoops || [];

        if (!nextLegs.length && !fullLoops.length) {
            panel.innerHTML = renderEmptyState(
                "No compatible next loads within 50 km",
                `Checked open loads from ${anchor.drop_location} within ${data.config.maxDeadheadKm} km and max ${data.config.maxLegs} legs.`
            );
            return;
        }

        let html = `<p class="provider-meta" style="margin-bottom:12px;">Chaining from <strong>${escapeHtml(anchor.route)}</strong> (Drop: ${escapeHtml(anchor.drop_location)})</p>`;

        if (fullLoops.length) {
            html += `<h4 style="font-family:var(--font-display); margin-bottom:8px;">Recommended Loop Chains</h4>`;
            html += fullLoops
                .slice(0, 3)
                .map((lp) => {
                    const offerIds = JSON.stringify(lp.legs.map((l) => l.loadOfferId));
                    return `
                        <div class="match-card is-shared">
                            <div class="provider-head">
                                <h4>${escapeHtml(lp.routeSummary)}</h4>
                                <span class="badge ${lp.returnsToOrigin ? "badge-green" : "badge-teal"}">
                                    ${lp.returnsToOrigin ? "Returns to Origin" : `${lp.totalLoopLegs} Legs`}
                                </span>
                            </div>
                            <p class="provider-meta">
                                Added Payout: <strong class="mono">${formatINR(lp.totalPayout)}</strong> · Empty Km: <strong class="mono">${lp.totalEmptyKm} km</strong> · Wait: <span class="mono">${lp.totalWaitingMinutes}m</span>
                            </p>
                            <div class="item-actions">
                                <button type="button" class="btn btn-primary btn-sm" onclick='acceptLoopChain(${anchor.loop_id}, ${offerIds})'>
                                    Accept Full Loop (${lp.addedLegCount} leg${lp.addedLegCount > 1 ? "s" : ""})
                                </button>
                            </div>
                        </div>
                    `;
                })
                .join("");
        }

        if (nextLegs.length) {
            html += `<h4 style="font-family:var(--font-display); margin:14px 0 8px;">Individual Next-Leg Suggestions</h4>`;
            html += nextLegs
                .map(
                    (leg, idx) => `
                    <div class="list-item">
                        <div class="provider-head">
                            <h4>#${idx + 1} · ${escapeHtml(leg.pickupLocation)} → ${escapeHtml(leg.dropLocation)}</h4>
                            <span class="mono" style="font-weight:700; color:var(--accent-teal);">${formatINR(leg.payout)}</span>
                        </div>
                        <p class="provider-meta">
                            ${escapeHtml(leg.businessName)} · Empty: <strong class="mono">${leg.emptyKm} km</strong> · Weight: <span class="mono">${leg.weightTonnes} t</span> · Wait: <span class="mono">${leg.waitingMinutes}m</span>
                        </p>
                        <p class="provider-meta">
                            Window: ${escapeHtml(leg.pickupWindowStart.slice(0, 16))} → ${escapeHtml(leg.pickupWindowEnd.slice(11, 16))}
                        </p>
                        <div class="item-actions">
                            <button type="button" class="btn btn-primary btn-sm" onclick="acceptLoopChain(${anchor.loop_id}, [${leg.loadOfferId}])">
                                Accept Next Leg
                            </button>
                            <button type="button" class="btn btn-ghost btn-sm" onclick="declineLoopOffer(${leg.loadOfferId}, ${anchor.id})">
                                Decline
                            </button>
                        </div>
                    </div>
                `
                )
                .join("");
        }

        panel.innerHTML = html;
    } catch (err) {
        panel.innerHTML = renderEmptyState("Unable to fetch suggestions", err.message);
        showToast(err.message, true);
    }
}

async function acceptLoopChain(loopId, offerIds) {
    try {
        const res = await apiRequest("/api/loop/accept", {
            method: "POST",
            body: { loop_id: loopId, load_offer_ids: offerIds },
        });
        showToast(`Added ${res.shipments.length} leg(s) to Loop #${res.loop.id}!`);
        await loadLoopWorkspace();
        const lastLeg = res.shipments[res.shipments.length - 1];
        if (lastLeg && res.loop.total_legs < 3) {
            await loadLoopSuggestions(lastLeg.id, res.loop.id);
        } else {
            document.getElementById("operatorSuggestionsPanel").innerHTML = renderEmptyState(
                "Loop at maximum legs",
                "This loop has reached its 3-leg capacity. Manage each leg below."
            );
        }
    } catch (err) {
        showToast(err.message, true);
    }
}

async function declineLoopOffer(offerId, anchorId) {
    try {
        await apiRequest("/api/loop/decline", {
            method: "POST",
            body: { load_offer_id: offerId, anchor_shipment_id: anchorId },
        });
        showToast("Suggestion declined.");
        await loadLoopSuggestions(anchorId);
    } catch (err) {
        showToast(err.message, true);
    }
}

function renderLoopChains(loops, standaloneBookings, isOperator) {
    const container = document.getElementById("loopChainsList");
    if (!loops.length && !standaloneBookings.length) {
        container.innerHTML = renderEmptyState(
            "No active loops yet",
            isOperator
                ? "Accept an open load above to start chaining return trips."
                : "Your confirmed loop legs and standalone bookings will appear here."
        );
        return;
    }

    let html = "";
    if (loops.length) {
        html += loops
            .map((lp) => {
                const legs = lp.legs || [];
                const activeLegs = legs.filter((l) => l.status !== "Cancelled");
                const lastActive = activeLegs[activeLegs.length - 1];
                const findNextBtn =
                    isOperator && lastActive && activeLegs.length < 3
                        ? `<button type="button" class="btn btn-primary btn-sm" onclick="loadLoopSuggestions(${lastActive.id}, ${lp.id})">Find Next Legs</button>`
                        : "";

                const legsHtml = legs
                    .map((leg) => {
                        const cls =
                            leg.status === "Cancelled"
                                ? "is-cancelled"
                                : leg.status === "Disrupted"
                                ? "is-disrupted"
                                : "";
                        return `
                            <div class="loop-leg-card ${cls}">
                                <div class="provider-head">
                                    <div>
                                        <strong>Leg ${escapeHtml(leg.leg_order)}: ${escapeHtml(leg.route)}</strong>
                                        <p class="provider-meta" style="margin:4px 0 0;">
                                            ${escapeHtml(leg.goods_type)} · <span class="mono">${escapeHtml(leg.weight_tonnes)} t</span> · Empty: <span class="mono">${escapeHtml(leg.empty_km)} km</span> · Payout: <strong class="mono">${formatINR(leg.discounted_rate || leg.total_charge)}</strong>
                                        </p>
                                        <p class="provider-meta" style="margin:2px 0 0;">
                                            E-Way Bill: <span class="mono">${escapeHtml(leg.eway_bill_no)}</span> · Escrow: <strong>${escapeHtml(leg.escrow_status || "Held")}</strong>
                                        </p>
                                    </div>
                                    <span class="badge ${statusBadgeClass(leg.status)}">${escapeHtml(leg.status)}</span>
                                </div>
                                <div class="item-actions">
                                    <button type="button" class="btn btn-secondary btn-sm" onclick="openLegModal(${leg.id})">
                                        Docs, Chat &amp; Escrow
                                    </button>
                                    ${
                                        leg.status !== "Cancelled" && leg.status !== "Delivered"
                                            ? `<button type="button" class="btn btn-signal btn-sm" onclick="reportLegDelay(${leg.id})">Report +90m Delay</button>
                                               <button type="button" class="btn btn-danger btn-sm" onclick="cancelLoopLeg(${leg.id})">Cancel Leg</button>`
                                            : ""
                                    }
                                </div>
                            </div>
                        `;
                    })
                    .join("");

                return `
                    <div class="list-item" style="background:var(--bg-surface);">
                        <div class="card-header" style="margin-bottom:12px;">
                            <div>
                                <h4>Loop #${lp.id} · ${isOperator ? `${lp.total_legs} leg(s) · ${lp.total_empty_km} km empty · ${formatINR(lp.total_payout)}` : "Your Assigned Leg(s)"}</h4>
                                <p class="card-subtitle">Status: ${escapeHtml(lp.status)}</p>
                            </div>
                            <div class="item-actions" style="margin:0;">
                                ${findNextBtn}
                            </div>
                        </div>
                        <div class="loop-chain-track">${legsHtml}</div>
                    </div>
                `;
            })
            .join("");
    }

    if (standaloneBookings.length) {
        html += `<h4 style="font-family:var(--font-display); margin:16px 0 10px;">Normal Standalone Bookings</h4>`;
        html += standaloneBookings
            .map(
                (b) => `
                <div class="loop-leg-card">
                    <div class="provider-head">
                        <div>
                            <strong>${escapeHtml(b.route)}</strong>
                            <p class="provider-meta">
                                ${escapeHtml(b.goods_type)} · <span class="mono">${formatINR(b.total_charge)}</span> · E-Way: <span class="mono">${escapeHtml(b.eway_bill_no)}</span> · Escrow: <strong>${escapeHtml(b.escrow_status || "Held")}</strong>
                            </p>
                        </div>
                        <span class="badge ${statusBadgeClass(b.status)}">${escapeHtml(b.status)}</span>
                    </div>
                    <div class="item-actions">
                        <button type="button" class="btn btn-secondary btn-sm" onclick="openLegModal(${b.id})">Docs, Chat &amp; Escrow</button>
                    </div>
                </div>
            `
            )
            .join("");
    }

    container.innerHTML = html;
}

async function reportLegDelay(shipmentId) {
    try {
        const res = await apiRequest(`/api/loop/legs/${shipmentId}/delay`, {
            method: "POST",
            body: { delay_minutes: 90, reason: "Highway congestion" },
        });
        showToast(
            `Delay reported. Rechecked ${res.impacts.length} downstream leg(s); sent ${res.alerts.length} alert(s).`,
            true
        );
        await loadLoopWorkspace();
    } catch (err) {
        showToast(err.message, true);
    }
}

async function cancelLoopLeg(shipmentId) {
    try {
        const res = await apiRequest(`/api/loop/legs/${shipmentId}/cancel`, {
            method: "POST",
            body: {},
        });
        showToast("Leg cancelled & escrow refunded. Other legs stay active.");
        await loadLoopWorkspace();

        const panel = document.getElementById("loopReplacementPanel");
        const list = document.getElementById("loopReplacementList");
        const reps = res.replacements || [];
        if (currentUser && (currentUser.role === "operator" || currentUser.role === "admin")) {
            currentCancelledLegId = shipmentId;
            panel.classList.remove("hidden");
            if (!reps.length) {
                list.innerHTML = renderEmptyState(
                    "No compatible replacement loads found",
                    "Remaining legs stay active; no open load currently bridges this gap within 50 km."
                );
            } else {
                list.innerHTML = reps
                    .map(
                        (r) => `
                        <div class="list-item">
                            <div class="provider-head">
                                <h4>${escapeHtml(r.pickupLocation)} → ${escapeHtml(r.dropLocation)}</h4>
                                <span class="mono" style="font-weight:700; color:var(--accent-teal);">${formatINR(r.payout)}</span>
                            </div>
                            <p class="provider-meta">
                                Empty: <span class="mono">${r.emptyKm} km</span> · Weight: <span class="mono">${r.weightTonnes} t</span>
                            </p>
                            <div class="item-actions">
                                <button type="button" class="btn btn-primary btn-sm" onclick="slotReplacementLeg(${shipmentId}, ${r.loadOfferId})">
                                    Slot Replacement Load
                                </button>
                            </div>
                        </div>
                    `
                    )
                    .join("");
            }
        }
    } catch (err) {
        showToast(err.message, true);
    }
}

async function slotReplacementLeg(cancelledShipmentId, loadOfferId) {
    try {
        await apiRequest(`/api/loop/legs/${cancelledShipmentId}/replace`, {
            method: "POST",
            body: { load_offer_id: loadOfferId },
        });
        document.getElementById("loopReplacementPanel").classList.add("hidden");
        showToast("Replacement load slotted into loop!");
        await loadLoopWorkspace();
    } catch (err) {
        showToast(err.message, true);
    }
}

/* ---------- Per-Leg Workspace Modal (Docs, E-Way Bill, Chat, Escrow) ---------- */

async function openLegModal(shipmentId) {
    activeLegModalId = shipmentId;
    try {
        const data = await apiRequest(`/api/loop/legs/${shipmentId}`);
        const leg = data.leg;
        const escrow = data.escrow;

        document.getElementById("legModalTitle").textContent =
            `Leg ${leg.leg_order}: ${leg.route}`;
        document.getElementById("legModalSubtitle").textContent =
            `Status: ${leg.status} · Goods: ${leg.goods_type} · ${leg.weight_tonnes} t`;
        document.getElementById("legModalEscrow").textContent = escrow
            ? `${escrow.status} (${formatINR(escrow.amount)})`
            : "N/A";
        document.getElementById("legModalEway").textContent =
            leg.eway_bill_no || "Pending";

        const actionsEl = document.getElementById("legEscrowActions");
        const canRelease =
            escrow &&
            escrow.status === "Held" &&
            currentUser &&
            (currentUser.role === "business" || currentUser.role === "admin");
        actionsEl.innerHTML = canRelease
            ? `<button type="button" class="btn btn-primary btn-sm" onclick="releaseLegEscrow(${leg.id})">Confirm Delivery &amp; Release Escrow</button>`
            : `<span class="provider-meta" style="margin:0;">${escapeHtml(escrow ? escrow.milestone_note : "")}</span>`;

        const docsEl = document.getElementById("legModalDocs");
        docsEl.innerHTML = (data.documents || []).length
            ? data.documents
                  .map(
                      (d) => `
                    <div class="shipment-row" style="padding:10px 12px;">
                        <div>
                            <strong>${escapeHtml(d.doc_type)}</strong> · <span class="mono">${escapeHtml(d.doc_number)}</span>
                            <div class="shipment-meta">${escapeHtml(d.ai_check_notes)}</div>
                        </div>
                        <span class="badge badge-green">${escapeHtml(d.status)}</span>
                    </div>
                `
                  )
                  .join("")
            : "<p class=\"provider-meta\">No documents uploaded yet.</p>";

        const chatEl = document.getElementById("legModalChat");
        chatEl.innerHTML = (data.chat || [])
            .map(
                (m) => `
                <div class="chat-msg">
                    <div class="chat-msg-meta">${escapeHtml(m.sender_name)} (${escapeHtml(m.sender_role)}) · ${escapeHtml(m.created_at)}</div>
                    <div>${escapeHtml(m.message)}</div>
                </div>
            `
            )
            .join("");
        chatEl.scrollTop = chatEl.scrollHeight;

        document.getElementById("legDetailModal").classList.remove("hidden");
    } catch (err) {
        showToast(err.message, true);
    }
}

function closeLegModal() {
    activeLegModalId = null;
    document.getElementById("legDetailModal").classList.add("hidden");
}

async function releaseLegEscrow(shipmentId) {
    try {
        await apiRequest(`/api/loop/legs/${shipmentId}/escrow`, {
            method: "POST",
            body: { action: "release" },
        });
        showToast("Escrow funds released to operator!");
        await openLegModal(shipmentId);
        await loadLoopWorkspace();
    } catch (err) {
        showToast(err.message, true);
    }
}

async function uploadLegDocument(event) {
    event.preventDefault();
    if (!activeLegModalId) return;
    const doc_type = document.getElementById("legDocType").value;
    const doc_number = document.getElementById("legDocNumber").value.trim();
    try {
        await apiRequest(`/api/loop/legs/${activeLegModalId}/documents`, {
            method: "POST",
            body: { doc_type, doc_number },
        });
        document.getElementById("legDocForm").reset();
        showToast("Document verified & attached to leg.");
        await openLegModal(activeLegModalId);
    } catch (err) {
        showToast(err.message, true);
    }
}

async function sendLegChat(event) {
    event.preventDefault();
    if (!activeLegModalId) return;
    const input = document.getElementById("legChatInput");
    const message = input.value.trim();
    if (!message) return;
    try {
        await apiRequest(`/api/loop/legs/${activeLegModalId}/chat`, {
            method: "POST",
            body: { message },
        });
        input.value = "";
        await openLegModal(activeLegModalId);
    } catch (err) {
        showToast(err.message, true);
    }
}

/* ---------- Container Space Sharing (Preserved inside COORDINATE) ---------- */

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
    if (event.target.id === "legDetailModal") {
        closeLegModal();
    }
    if (event.target.id === "llRequestSpaceModal") {
        closeLoadloopRequestModal();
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

    if (
        pendingOptimizedRouteDraft &&
        payload.route === pendingOptimizedRouteDraft.route &&
        payload.distance_km === pendingOptimizedRouteDraft.distance_km &&
        payload.medium === "Road"
    ) {
        payload.rate_per_km = pendingOptimizedRouteDraft.rate_per_km;
        payload.total_charge = pendingOptimizedRouteDraft.total_charge;
        payload.estimated_savings = pendingOptimizedRouteDraft.estimated_savings;
    }

    try {
        await apiRequest("/api/shipments", { method: "POST", body: payload });
        pendingOptimizedRouteDraft = null;
        const draftNotice = document.getElementById("shipmentDraftNotice");
        if (draftNotice) draftNotice.classList.add("hidden");
        document.getElementById("createShipmentForm").reset();
        await loadCoordinateData();
        loadConnectTabCounts();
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

/* ---------- ROUTERESCUE (Operations Control & Disruptions) ---------- */

let rrDisruptionsCache = [];
let rrShipmentsCache = [];
let rrNotificationsCache = [];
let rrHubCoords = {};
let rrLeafletMap = null;
let rrLayerGroup = null;
let rrSearchTimer = null;
let rrFocusedDisruptionId = null;

const RR_WORKFLOW_STAGES = ["Reported", "Under Review", "Rescue Assigned", "In Transit", "Resolved"];

function debouncedLoadDisruptions() {
    clearTimeout(rrSearchTimer);
    rrSearchTimer = setTimeout(() => loadDisruptions(), 220);
}

function resetDisruptionFilters() {
    const searchEl = document.getElementById("rrSearch");
    const sevEl = document.getElementById("rrFilterSeverity");
    const statEl = document.getElementById("rrFilterStatus");
    if (searchEl) searchEl.value = "";
    if (sevEl) sevEl.value = "all";
    if (statEl) statEl.value = "all";
    loadDisruptions();
}

function prefillDisruptionFromShipment() {
    const sel = document.getElementById("disruptionShipmentId");
    const preview = document.getElementById("rrSelectedShipmentInfo");
    const routeEl = document.getElementById("disruptionRoute");
    const locEl = document.getElementById("disruptionLocation");
    if (!sel || !preview) return;

    const chosen = rrShipmentsCache.find((s) => String(s.id) === String(sel.value));
    if (!chosen) {
        preview.classList.add("hidden");
        preview.innerHTML = "";
        return;
    }

    if (routeEl && !routeEl.dataset.manualEdit) {
        routeEl.value = chosen.route || "";
    } else if (routeEl && chosen.route) {
        routeEl.value = chosen.route;
    }
    if (locEl && !locEl.value.trim()) {
        const originPart = (chosen.route || "").split("→")[0].trim();
        if (originPart) locEl.value = originPart;
    }

    preview.classList.remove("hidden");
    preview.innerHTML = `
        <div class="rr-shipment-preview">
            <strong>Linked Shipment #${chosen.id}:</strong> ${escapeHtml(chosen.route)} ·
            <span>Goods: <strong>${escapeHtml(chosen.goods_type)}</strong> (${escapeHtml(chosen.weight_tonnes || "Std")}t)</span> ·
            <span>Carrier: <strong>${escapeHtml(chosen.partner_name || "Unassigned")}</strong></span> ·
            <span class="badge ${statusBadgeClass(chosen.status)}">${escapeHtml(chosen.status)}</span>
        </div>
    `;
}

async function loadDisruptions() {
    const container = document.getElementById("disruptionList");
    if (!container) return;
    container.innerHTML = '<div class="skeleton-line"></div>';

    const params = new URLSearchParams();
    const searchVal = (document.getElementById("rrSearch")?.value || "").trim();
    const sevVal = document.getElementById("rrFilterSeverity")?.value || "all";
    const statusVal = document.getElementById("rrFilterStatus")?.value || "all";
    if (searchVal) params.set("search", searchVal);
    if (sevVal !== "all") params.set("severity", sevVal);
    if (statusVal !== "all") params.set("status", statusVal);

    try {
        const [disruptionData, shipData] = await Promise.all([
            apiRequest("/api/disruptions" + (params.toString() ? "?" + params.toString() : "")),
            apiRequest("/api/shipments"),
        ]);

        rrDisruptionsCache = disruptionData.disruptions || [];
        rrShipmentsCache = shipData.shipments || [];
        rrNotificationsCache = disruptionData.notifications || [];
        rrHubCoords = disruptionData.hub_coordinates || {};

        const select = document.getElementById("disruptionShipmentId");
        const prevSelected = select.value;
        select.innerHTML =
            '<option value="">Optional: Link an existing shipment</option>' +
            rrShipmentsCache
                .map(
                    (s) =>
                        `<option value="${s.id}">#${s.id} · ${escapeHtml(s.route)} (${escapeHtml(s.goods_type)} · ${escapeHtml(s.status)})</option>`
                )
                .join("");
        if (prevSelected) select.value = prevSelected;

        renderDisruptionAnalytics(disruptionData.analytics || {}, disruptionData.critical_unread || 0);
        renderDisruptionNotifications(rrNotificationsCache, disruptionData.unread_notifications || 0);
        renderDisruptionMap();
        renderDisruptionLog(rrDisruptionsCache);
    } catch (err) {
        container.innerHTML = renderEmptyState("Unable to load disruptions", err.message);
        showToast(err.message, true);
    }
}

function renderDisruptionAnalytics(analytics, criticalUnread = 0) {
    const setTxt = (id, val) => {
        const el = document.getElementById(id);
        if (el) el.textContent = val;
    };
    setTxt("rrStatActive", analytics.active_disruptions ?? 0);
    setTxt(
        "rrStatCriticalNote",
        `${analytics.critical_active ?? 0} Critical · ${analytics.high_active ?? 0} High severity`
    );
    setTxt("rrStatAffected", analytics.affected_shipments ?? 0);
    setTxt("rrStatResolved", analytics.resolved_incidents ?? 0);
    setTxt("rrStatAssignedNote", `${analytics.rescue_assigned_count ?? 0} rescues assigned total`);
    setTxt("rrStatAvgRes", analytics.avg_resolution_display || "—");

    const critPill = document.getElementById("rrCriticalPill");
    if (critPill) {
        const critCount = analytics.critical_active ?? 0;
        critPill.textContent = `${critCount} Critical Active`;
        critPill.classList.toggle("hidden", critCount === 0);
    }

    const banner = document.getElementById("rrCriticalBanner");
    if (banner) {
        const critIncident = rrDisruptionsCache.find((d) => d.severity === "Critical" && d.status !== "Resolved");
        if (critIncident) {
            banner.classList.remove("hidden");
            banner.innerHTML = `
                <div>
                    <strong>CRITICAL DISRUPTION ACTIVE (${escapeHtml(critIncident.incident_code || "#" + critIncident.id)}):</strong>
                    ${escapeHtml(critIncident.route)} at <strong>${escapeHtml(critIncident.location_point || "Corridor")}</strong> — ${escapeHtml(critIncident.issue)}
                    ${criticalUnread > 0 ? `<span class="badge badge-danger" style="margin-left:8px;">${criticalUnread} Unread Alert(s)</span>` : ""}
                </div>
                <button type="button" class="btn btn-signal btn-sm" onclick="focusDisruptionOnMap(${critIncident.id})">Focus Corridor &amp; Assign Rescue</button>
            `;
        } else {
            banner.classList.add("hidden");
            banner.innerHTML = "";
        }
    }
}

function renderDisruptionNotifications(list, unreadCount) {
    const wrap = document.getElementById("rrNotificationsList");
    const badge = document.getElementById("rrNotifCountBadge");
    if (badge) {
        badge.textContent = `${unreadCount} Unread`;
        badge.className = `badge ${unreadCount > 0 ? "badge-danger" : "badge-neutral"}`;
    }
    if (!wrap) return;

    if (!list.length) {
        wrap.innerHTML = `<p class="provider-meta">No operator disruption alerts recorded yet.</p>`;
        return;
    }
    wrap.innerHTML = list
        .slice(0, 6)
        .map((n) => {
            const cls = n.level === "Critical" && !n.is_read ? "is-critical" : !n.is_read ? "is-unread" : "";
            return `
                <div class="rr-notif-item ${cls}" style="${n.is_read ? "opacity:0.74;" : ""}">
                    <div class="provider-head">
                        <strong>${escapeHtml(n.title)}</strong>
                        <span class="badge ${n.level === "Critical" ? "badge-danger" : n.level === "Warning" ? "badge-amber" : "badge-teal"}">${escapeHtml(n.level)}</span>
                    </div>
                    <p style="margin:5px 0;">${escapeHtml(n.message)}</p>
                    <div style="display:flex; justify-content:space-between; align-items:center; gap:8px;">
                        <span class="provider-source-line">${escapeHtml(n.created_at)}</span>
                        ${
                            !n.is_read
                                ? `<button type="button" class="btn btn-secondary btn-sm" onclick="markDisruptionNotificationRead(${n.id})">Mark Read</button>`
                                : `<span class="badge badge-neutral">Read</span>`
                        }
                    </div>
                </div>
            `;
        })
        .join("");
}

function renderDisruptionLog(list) {
    const container = document.getElementById("disruptionList");
    if (!list.length) {
        container.innerHTML = renderEmptyState(
            "All corridors clear",
            "No matching disruptions found. Adjust filters or report an incident above."
        );
        return;
    }

    container.innerHTML = list
        .map((d) => {
            const normalizedStatus = d.status === "Open" ? "Reported" : d.status === "Rerouted" ? "Rescue Assigned" : d.status;
            const currentIdx = Math.max(0, RR_WORKFLOW_STAGES.indexOf(normalizedStatus));
            const pipelineHtml = RR_WORKFLOW_STAGES.map((stage, idx) => {
                const cls = idx < currentIdx ? "is-done" : idx === currentIdx ? "is-current" : "";
                return `<span class="rr-stage-pill ${cls}">${escapeHtml(stage)}</span>`;
            }).join("");

            const impacted = d.impacted_shipments || [];
            const impactedHtml = impacted.length
                ? `<div class="rr-impact-box">
                        <strong>Automatic Shipment Impact (${impacted.length} ${impacted.length === 1 ? "delivery" : "deliveries"} affected):</strong>
                        <div style="margin-top:4px;">${impacted
                            .map(
                                (s) =>
                                    `<span class="badge ${s.is_primary ? "badge-danger" : "badge-amber"}" style="margin:2px 4px 2px 0;">#${s.id} ${escapeHtml(s.route)} (${escapeHtml(s.status)}${s.is_primary ? " · Primary" : ""})</span>`
                            )
                            .join("")}</div>
                    </div>`
                : `<div class="rr-impact-box"><strong>Corridor Impact:</strong> ${escapeHtml(d.impacted_summary || "No overlapping active deliveries detected.")}</div>`;

            const recs = d.recommendations || [];
            const recsHtml =
                d.status !== "Resolved" && recs.length
                    ? `<div style="margin-top:12px;">
                            <strong style="font-size:13px;">Smart Carrier Recommendations (Route · Availability · Capacity):</strong>
                            <div class="rr-rec-grid">
                                ${recs
                                    .map((r, idx) => {
                                        const isConfirmed =
                                            d.assigned_carrier_name &&
                                            d.assigned_carrier_name === r.carrier_name &&
                                            (!d.assigned_vehicle_code || d.assigned_vehicle_code === r.vehicle_code);
                                        return `
                                            <div class="rr-rec-card ${isConfirmed ? "is-confirmed" : ""}">
                                                <div class="provider-head">
                                                    <strong>${escapeHtml(r.carrier_name)}</strong>
                                                    <span class="badge badge-teal">${escapeHtml(r.route_score)}% Match</span>
                                                </div>
                                                <div style="margin:4px 0; color:#475569;">
                                                    ${escapeHtml(r.vehicle_type)} (${escapeHtml(r.capacity_tonnes)}t · ${escapeHtml(r.vehicle_code)})<br>
                                                    ETA: <strong>${escapeHtml(r.eta_minutes)}m</strong> · Est: <strong>${formatINR(r.estimated_cost)}</strong> · ${escapeHtml(r.capacity_fit)}
                                                </div>
                                                <div class="provider-source-line">${escapeHtml(r.match_reason)}</div>
                                                <div style="margin-top:8px;">
                                                    ${
                                                        isConfirmed
                                                            ? `<span class="badge badge-green">Confirmed Rescue</span>`
                                                            : `<button type="button" class="btn btn-primary btn-sm" onclick="confirmRescueAssignment(${d.id}, ${idx})">Confirm Rescue Assignment</button>`
                                                    }
                                                </div>
                                            </div>
                                        `;
                                    })
                                    .join("")}
                            </div>
                        </div>`
                    : "";

            const eventsHtml = (d.events || []).length
                ? `<div class="rr-events-list">
                        <strong>Audit Timeline:</strong>
                        ${d.events
                            .slice(-4)
                            .map((ev) => `<div>• <strong>${escapeHtml(ev.status)}</strong> (${escapeHtml(ev.actor_name)}): ${escapeHtml(ev.notes)} <span style="color:#94a3b8;">[${escapeHtml(ev.created_at)}]</span></div>`)
                            .join("")}
                    </div>`
                : "";

            const stageButtons =
                d.status !== "Resolved"
                    ? `
                        <select id="rrStatusSel-${d.id}" aria-label="Incident workflow stage" class="rr-compact-select" onchange="updateDisruptionStatus(${d.id}, this.value)">
                            ${RR_WORKFLOW_STAGES.map(
                                (st) => `<option value="${st}" ${normalizedStatus === st ? "selected" : ""}>Stage: ${st}</option>`
                            ).join("")}
                        </select>
                        <input type="text" id="rrResNote-${d.id}" class="rr-compact-select" style="min-width:190px;" placeholder="Optional handoff / resolution note">
                        <button type="button" class="btn btn-primary btn-sm" onclick="resolveDisruption(${d.id})">Mark Resolved</button>
                    `
                    : `<span class="badge badge-green">Resolved${d.resolved_at ? " · " + escapeHtml(d.resolved_at) : ""}</span>`;

            return `
                <article class="rr-incident-card ${d.severity === "Critical" && d.status !== "Resolved" ? "is-critical" : ""}" id="rrCard-${d.id}">
                    <div class="provider-head">
                        <div>
                            <h4>${escapeHtml(d.incident_code || "INC-" + d.id)} · ${escapeHtml(d.route)}</h4>
                            <p class="provider-meta">
                                Disruption Point: <strong>${escapeHtml(d.location_point || "Corridor")}</strong> ·
                                ${d.shipment_id ? `Shipment <strong>#${d.shipment_id}</strong> · ` : ""}
                                Logged: ${escapeHtml(d.created_at)}
                            </p>
                        </div>
                        <div style="display:flex; gap:6px; flex-wrap:wrap;">
                            <span class="badge ${statusBadgeClass(d.severity)}">${escapeHtml(d.severity)}</span>
                            <span class="badge ${statusBadgeClass(normalizedStatus)}">${escapeHtml(normalizedStatus)}</span>
                        </div>
                    </div>

                    <p style="margin:8px 0; font-size:14px;">${escapeHtml(d.issue)}</p>
                    <div class="rr-pipeline">${pipelineHtml}</div>
                    ${impactedHtml}

                    <p class="provider-meta">
                        ${
                            d.assigned_carrier_name
                                ? `Confirmed Rescue Carrier: <strong>${escapeHtml(d.assigned_carrier_name)}</strong> (${escapeHtml(d.assigned_vehicle_code || "Rescue Unit")})`
                                : `Top Suggested Carrier: <strong>${escapeHtml(d.rescue_partner || "Evaluating...")}</strong>`
                        }
                        ${d.resolution_notes ? ` · Note: <em>${escapeHtml(d.resolution_notes)}</em>` : ""}
                    </p>

                    ${recsHtml}

                    <div class="item-actions" style="margin-top:12px;">
                        <button type="button" class="btn btn-secondary btn-sm" onclick="focusDisruptionOnMap(${d.id})">Focus on Map</button>
                        ${stageButtons}
                    </div>

                    ${eventsHtml}
                </article>
            `;
        })
        .join("");
}

function renderDisruptionMap() {
    const leafletEl = document.getElementById("rrLeafletMap");
    const svgEl = document.getElementById("rrSvgFallbackMap");
    const filterMode = document.getElementById("rrMapFilter")?.value || "active";
    if (!leafletEl || !svgEl) return;

    const items = rrDisruptionsCache.filter((d) => filterMode === "all" || d.status !== "Resolved");
    const sevColor = (d) => {
        if (d.status === "Resolved") return "#0d9488";
        if (d.severity === "Critical") return "#dc2626";
        if (d.severity === "High") return "#ea580c";
        if (d.severity === "Medium") return "#d97706";
        return "#0d9488";
    };

    const statusSub = document.getElementById("rrMapStatusSub");
    if (statusSub) {
        statusSub.textContent = `${items.length} corridor(s) plotted across India hubs`;
    }

    if (typeof L !== "undefined") {
        svgEl.classList.add("hidden");
        leafletEl.classList.remove("hidden");
        if (!rrLeafletMap) {
            rrLeafletMap = L.map("rrLeafletMap", { zoomControl: true });
            L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
                attribution: "&copy; OpenStreetMap contributors",
                maxZoom: 18,
            }).addTo(rrLeafletMap);
            rrLayerGroup = L.layerGroup().addTo(rrLeafletMap);
        }
        rrLayerGroup.clearLayers();

        const boundsPts = [];
        items.forEach((d) => {
            const mp = d.map_points || {};
            const o = mp.origin || { name: "Mumbai", lat: 19.076, lng: 72.8777 };
            const pt = mp.disruption || o;
            const dest = mp.destination || { name: "Pune", lat: 18.5204, lng: 73.8567 };
            const col = sevColor(d);

            const line = L.polyline([[o.lat, o.lng], [pt.lat, pt.lng], [dest.lat, dest.lng]], {
                color: col,
                weight: d.id === rrFocusedDisruptionId ? 5 : 3,
                opacity: 0.85,
                dashArray: d.status === "Resolved" ? "6,6" : null,
            }).addTo(rrLayerGroup);

            const marker = L.circleMarker([pt.lat, pt.lng], {
                radius: d.severity === "Critical" ? 10 : 8,
                color: "#ffffff",
                weight: 2,
                fillColor: col,
                fillOpacity: 0.95,
            }).addTo(rrLayerGroup);

            marker.bindPopup(`
                <div style="font-family:'Plus Jakarta Sans',sans-serif; min-width:200px;">
                    <strong>${escapeHtml(d.incident_code || "#" + d.id)} · ${escapeHtml(d.severity)}</strong>
                    <div style="font-size:12px; margin-top:4px;">
                        <div><strong>Route:</strong> ${escapeHtml(d.route)}</div>
                        <div><strong>Point:</strong> ${escapeHtml(pt.name)}</div>
                        <div><strong>Issue:</strong> ${escapeHtml(d.issue)}</div>
                        <div><strong>Rescue:</strong> ${escapeHtml(d.assigned_carrier_name || d.rescue_partner || "Pending")}</div>
                    </div>
                </div>
            `);
            if (d.id === rrFocusedDisruptionId) marker.openPopup();
            boundsPts.push([o.lat, o.lng], [pt.lat, pt.lng], [dest.lat, dest.lng]);
        });

        if (boundsPts.length) {
            rrLeafletMap.fitBounds(boundsPts, { padding: [32, 32], maxZoom: 8 });
        } else {
            rrLeafletMap.setView([19.5, 75.5], 5);
        }
        setTimeout(() => rrLeafletMap && rrLeafletMap.invalidateSize(), 120);
        return;
    }

    // Offline SVG corridor fallback map
    leafletEl.classList.add("hidden");
    svgEl.classList.remove("hidden");
    const minLat = 12.0;
    const maxLat = 29.5;
    const minLng = 71.5;
    const maxLng = 81.5;
    const project = (lat, lng) => {
        const x = 40 + ((lng - minLng) / (maxLng - minLng)) * 520;
        const y = 270 - ((lat - minLat) / (maxLat - minLat)) * 230;
        return [Math.round(x), Math.round(y)];
    };

    const linesSvg = items
        .map((d) => {
            const mp = d.map_points || {};
            const o = mp.origin || { lat: 19.07, lng: 72.87, name: "Origin" };
            const pt = mp.disruption || o;
            const dest = mp.destination || { lat: 18.52, lng: 73.85, name: "Dest" };
            const [x1, y1] = project(o.lat, o.lng);
            const [xm, ym] = project(pt.lat, pt.lng);
            const [x2, y2] = project(dest.lat, dest.lng);
            const col = sevColor(d);
            return `
                <polyline points="${x1},${y1} ${xm},${ym} ${x2},${y2}" fill="none" stroke="${col}" stroke-width="${d.id === rrFocusedDisruptionId ? 4 : 2.5}" stroke-opacity="0.85" />
                <circle cx="${xm}" cy="${ym}" r="${d.severity === "Critical" ? 8 : 6}" fill="${col}" stroke="#fff" stroke-width="2" />
                <text x="${xm + 10}" y="${ym + 4}" font-size="11" font-weight="600" fill="#0f172a">${escapeHtml(pt.name)} (${escapeHtml(d.severity)})</text>
            `;
        })
        .join("");

    svgEl.innerHTML = `
        <svg viewBox="0 0 600 300" style="width:100%; height:100%; background:#f1f5f9;">
            <text x="16" y="24" font-size="12" font-weight="700" fill="#334155">ROUTERESCUE India Corridor Map (${items.length} plotted)</text>
            ${linesSvg || '<text x="200" y="150" font-size="13" fill="#64748b">All corridors clear</text>'}
        </svg>
    `;
}

function focusDisruptionOnMap(disruptionId) {
    rrFocusedDisruptionId = disruptionId;
    renderDisruptionMap();
    const mapWrap = document.getElementById("rrMapWrapper");
    if (mapWrap) mapWrap.scrollIntoView({ behavior: "smooth", block: "center" });
}

async function reportDisruption(event) {
    event.preventDefault();
    const payload = {
        shipment_id: document.getElementById("disruptionShipmentId").value || null,
        route: document.getElementById("disruptionRoute").value.trim(),
        location_point: (document.getElementById("disruptionLocation")?.value || "").trim(),
        severity: document.getElementById("disruptionSeverity").value,
        issue: document.getElementById("disruptionIssue").value.trim(),
    };

    try {
        const res = await apiRequest("/api/disruptions", { method: "POST", body: payload });
        document.getElementById("disruptionForm").reset();
        const preview = document.getElementById("rrSelectedShipmentInfo");
        if (preview) {
            preview.classList.add("hidden");
            preview.innerHTML = "";
        }
        rrFocusedDisruptionId = res.disruption?.id || null;
        await loadDisruptions();
        showToast(
            `Logged ${res.disruption.incident_code || "incident"} — suggested rescue: ${res.disruption.rescue_partner}`
        );
    } catch (err) {
        showToast(err.message, true);
    }
}

async function confirmRescueAssignment(disruptionId, recIndex) {
    const incident = rrDisruptionsCache.find((d) => d.id === disruptionId);
    const rec = incident?.recommendations?.[recIndex];
    if (!rec) {
        showToast("Carrier recommendation no longer available.", true);
        return;
    }

    try {
        const res = await apiRequest(`/api/disruptions/${disruptionId}/assign`, {
            method: "POST",
            body: {
                carrier_id: rec.carrier_id,
                carrier_name: rec.carrier_name,
                vehicle_code: rec.vehicle_code,
                notes: `${rec.vehicle_type} (${rec.capacity_tonnes}t), ETA ${rec.eta_minutes}m`,
            },
        });
        await loadDisruptions();
        showToast(`Rescue confirmed: ${res.disruption.assigned_carrier_name} (${res.disruption.assigned_vehicle_code})`);
    } catch (err) {
        showToast(err.message, true);
    }
}

async function updateDisruptionStatus(id, status, notes = "") {
    try {
        const res = await apiRequest("/api/disruptions/" + id, {
            method: "PATCH",
            body: { status, resolution_notes: notes },
        });
        await loadDisruptions();
        showToast(`Incident ${res.disruption.incident_code || "#" + id} updated to ${status}.`);
    } catch (err) {
        showToast(err.message, true);
    }
}

async function resolveDisruption(id) {
    const noteEl = document.getElementById(`rrResNote-${id}`);
    const notes = noteEl ? noteEl.value.trim() : "";
    await updateDisruptionStatus(id, "Resolved", notes || "Cleared and confirmed by operations.");
}

async function markDisruptionNotificationRead(notifId) {
    try {
        await apiRequest(`/api/disruptions/notifications/${notifId}/read`, { method: "POST", body: {} });
        await loadDisruptions();
    } catch (err) {
        showToast(err.message, true);
    }
}

async function markAllDisruptionNotificationsRead() {
    try {
        await apiRequest("/api/disruptions/notifications/read-all", { method: "POST", body: {} });
        await loadDisruptions();
        showToast("All ROUTERESCUE alerts marked as read.");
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

function dispatchOptimizedShipment() {
    if (!currentRoutePlan || !Array.isArray(currentRoutePlan.routes) || !currentRoutePlan.routes.length) {
        showToast("Optimize a route first to dispatch as a shipment.", true);
        return;
    }
    const chosen =
        currentRoutePlan.routes.find((r) => r.id === selectedRouteId) ||
        currentRoutePlan.routes.find((r) => r.isRecommended) ||
        currentRoutePlan.routes[0];

    const routeLabel = `${currentRoutePlan.origin.name} → ${currentRoutePlan.destination.name}`;
    const partnerName = `${chosen.name} (${chosen.code})`;
    const goodsType = currentRoutePlan.goodsType || "General Goods";
    const distanceKm = Math.max(1, Math.round(Number(chosen.distanceKm || 1)));
    const ratePerKm = Number((Number(chosen.totalCost || 0) / Math.max(1, Number(chosen.distanceKm || distanceKm))).toFixed(2));
    const totalCharge = Number(chosen.totalCost || 0);
    const estimatedSavings = Number((currentRoutePlan.savings && currentRoutePlan.savings.costSavings) || 0);

    pendingOptimizedRouteDraft = {
        route: routeLabel,
        distance_km: distanceKm,
        rate_per_km: ratePerKm,
        total_charge: totalCharge,
        estimated_savings: estimatedSavings,
    };

    navigateToPage("coordinate");

    const routeEl = document.getElementById("newShipmentRoute");
    const partnerEl = document.getElementById("newShipmentPartner");
    const goodsEl = document.getElementById("newShipmentGoods");
    const mediumEl = document.getElementById("newShipmentMedium");
    const distEl = document.getElementById("newShipmentDistance");
    const statusEl = document.getElementById("newShipmentStatus");

    if (routeEl) routeEl.value = routeLabel;
    if (partnerEl) partnerEl.value = partnerName;
    if (goodsEl && Array.from(goodsEl.options).some((opt) => opt.value === goodsType)) {
        goodsEl.value = goodsType;
    }
    if (mediumEl) mediumEl.value = "Road";
    if (distEl) distEl.value = String(distanceKm);
    if (statusEl) statusEl.value = "Processing";

    const draftNotice = document.getElementById("shipmentDraftNotice");
    if (draftNotice) {
        draftNotice.classList.remove("hidden");
        draftNotice.innerHTML = `
            <strong>Optimal Route Loaded (${escapeHtml(chosen.code)}):</strong>
            ${escapeHtml(routeLabel)} · ${escapeHtml(distanceKm)} km · Est. Rate ₹${escapeHtml(ratePerKm)}/km ·
            Est. Savings ${formatINR(estimatedSavings)}. Review fields below and click <strong>Create Shipment</strong>.
        `;
    }

    const formEl = document.getElementById("createShipmentForm");
    if (formEl && typeof formEl.scrollIntoView === "function") {
        formEl.scrollIntoView({ behavior: "smooth", block: "center" });
    }
    if (routeEl && typeof routeEl.focus === "function") {
        routeEl.focus();
    }

    showToast(`Optimal route ${routeLabel} loaded in CO&CO → Coordination. Review and click Create Shipment.`);
}

function openDisruptionFromRoute() {
    if (!currentRoutePlan) return;
    const chosen =
        currentRoutePlan.routes.find((r) => r.id === selectedRouteId) ||
        currentRoutePlan.routes[0];
    document.getElementById("disruptionRoute").value =
        `${currentRoutePlan.origin.name} → ${currentRoutePlan.destination.name}`;
    const locEl = document.getElementById("disruptionLocation");
    if (locEl) {
        locEl.value = (chosen.waypoints && chosen.waypoints[0]) || currentRoutePlan.origin.name;
    }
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
        closeLegModal();
        closeRaiseComplaintModal();
        closeMobileSidebar();
    }
});

window.addEventListener("DOMContentLoaded", initAuth);

/* ---------- CONNECT Ecosystem: Partner Onboarding, Direct Chat, Multi-RFQ, Projects & Analytics ---------- */

function togglePartnerRegisterCard() {
    const card = document.getElementById("partnerRegisterCard");
    if (card) card.classList.toggle("hidden");
}

async function registerConnectPartner(event) {
    event.preventDefault();
    try {
        const res = await apiRequest("/api/connect/register-partner", {
            method: "POST",
            body: {
                name: document.getElementById("regPartnerName").value.trim(),
                category: document.getElementById("regPartnerCategory").value,
                location: document.getElementById("regPartnerLocation").value.trim(),
                service: document.getElementById("regPartnerService").value.trim(),
                gst_number: document.getElementById("regPartnerGst").value.trim(),
                iec_licence: document.getElementById("regPartnerIec").value.trim(),
                ports: document.getElementById("regPartnerPorts").value.trim(),
                lanes: document.getElementById("regPartnerLanes").value.trim(),
                price: document.getElementById("regPartnerPrice").value.trim() || "Request quote",
                capacity_note: document.getElementById("regPartnerCapacity").value.trim(),
            },
        });
        showToast(`Onboarded ${res.provider.name} (${res.provider.badge_level})`);
        document.getElementById("partnerRegisterForm").reset();
        togglePartnerRegisterCard();
        await Promise.all([filterProviders(), loadConnectTabCounts()]);
    } catch (err) {
        showToast(err.message, true);
    }
}

async function submitProviderRateCard(event, providerId) {
    event.preventDefault();
    try {
        await apiRequest("/api/connect/rate-cards", {
            method: "POST",
            body: {
                partner_id: providerId,
                lane_from: document.getElementById("rcFrom").value.trim(),
                lane_to: document.getElementById("rcTo").value.trim(),
                amount: Number(document.getElementById("rcAmt").value),
                unit: document.getElementById("rcUnit").value.trim(),
                transit_days: Number(document.getElementById("rcDays").value),
            },
        });
        showToast("Lane rate card published!");
        await openProviderProfile(providerId);
    } catch (err) {
        showToast(err.message, true);
    }
}

async function openConnectionChat(connId, partnerName) {
    connectActiveChatConnId = connId;
    document.getElementById("connectChatTitle").textContent = "Chat: " + partnerName;
    document.getElementById("connectChatSub").textContent = "Connection #" + connId + " · Persistent direct messaging";
    document.getElementById("connectChatSendBtn").disabled = false;
    const thread = document.getElementById("connectChatThread");
    thread.innerHTML = '<div class="skeleton-line"></div>';
    try {
        const data = await apiRequest(`/api/connect/connections/${connId}/messages`);
        const msgs = data.messages || [];
        if (!msgs.length) {
            thread.innerHTML = `<p class="provider-meta">No messages yet with ${escapeHtml(partnerName)}. Start coordinating below.</p>`;
            return;
        }
        thread.innerHTML = msgs
            .map((m) => {
                const isMine = currentUser && m.sender_id === currentUser.id;
                return `
                    <div class="connect-chat-bubble ${isMine ? "is-mine" : ""}">
                        <div class="provider-head">
                            <strong>${escapeHtml(m.sender_name)}</strong>
                            <span class="badge badge-neutral">${escapeHtml(m.sender_role)}</span>
                        </div>
                        <p style="margin:4px 0;">${escapeHtml(m.body)}</p>
                        <span class="provider-source-line">${escapeHtml(m.created_at)}</span>
                    </div>
                `;
            })
            .join("");
        thread.scrollTop = thread.scrollHeight;
    } catch (err) {
        thread.innerHTML = renderEmptyState("Unable to load messages", err.message);
    }
}

async function sendConnectionMessage(event) {
    event.preventDefault();
    if (!connectActiveChatConnId) {
        showToast("Select a connection first.", true);
        return;
    }
    const input = document.getElementById("connectChatInput");
    const role = document.getElementById("connectChatRole").value;
    const bodyText = input.value.trim();
    if (!bodyText) return;
    try {
        await apiRequest(`/api/connect/connections/${connectActiveChatConnId}/messages`, {
            method: "POST",
            body: { body: bodyText, sender_role: role },
        });
        input.value = "";
        const title = document.getElementById("connectChatTitle").textContent.replace(/^Chat:\s*/, "");
        await openConnectionChat(connectActiveChatConnId, title);
    } catch (err) {
        showToast(err.message, true);
    }
}

function populateMultiRfqSelectors() {
    const erpSel = document.getElementById("multiRfqErpOrder");
    const projSel = document.getElementById("multiRfqProject");
    if (erpSel) {
        erpSel.innerHTML =
            '<option value="">Standalone RFQ (no ERP link)</option>' +
            connectErpOrdersCache
                .map(
                    (o) =>
                        `<option value="${o.id}">${escapeHtml(o.order_no)} · ${escapeHtml(o.material_type)} (${escapeHtml(o.weight_tonnes)}t · ${escapeHtml(o.pickup_address)} → ${escapeHtml(o.drop_address)})</option>`
                )
                .join("");
    }
    if (projSel) {
        projSel.innerHTML =
            '<option value="">None</option>' +
            connectProjectsCache
                .map((p) => `<option value="${p.id}">${escapeHtml(p.project_code)} · ${escapeHtml(p.title)}</option>`)
                .join("");
    }
}

function prefillRfqFromErp() {
    const rawId = document.getElementById("multiRfqErpOrder")?.value;
    if (!rawId) return;
    const found = connectErpOrdersCache.find((o) => String(o.id) === String(rawId));
    if (!found) return;
    document.getElementById("multiRfqTitle").value = `ERP ${found.order_no}: ${found.material_type} Dispatch`;
    document.getElementById("multiRfqOrigin").value = found.pickup_address;
    document.getElementById("multiRfqDest").value = found.drop_address;
    document.getElementById("multiRfqCargo").value = found.material_type;
    document.getElementById("multiRfqWeight").value = found.weight_tonnes;
}

async function submitMultiRfq(event) {
    event.preventDefault();
    try {
        const erpOrderVal = document.getElementById("multiRfqErpOrder").value;
        const projVal = document.getElementById("multiRfqProject").value;
        await apiRequest("/api/connect/rfqs", {
            method: "POST",
            body: {
                erp_order_id: erpOrderVal ? Number(erpOrderVal) : null,
                project_id: projVal ? Number(projVal) : null,
                title: document.getElementById("multiRfqTitle").value.trim(),
                origin: document.getElementById("multiRfqOrigin").value.trim(),
                destination: document.getElementById("multiRfqDest").value.trim(),
                cargo_type: document.getElementById("multiRfqCargo").value.trim(),
                weight_tonnes: Number(document.getElementById("multiRfqWeight").value),
                target_date: document.getElementById("multiRfqDate").value,
                notes: document.getElementById("multiRfqNotes").value.trim(),
                auto_invite: true,
            },
        });
        showToast("Multi-Provider RFQ broadcast to matching partners!");
        document.getElementById("connectMultiRfqForm").reset();
        await Promise.all([loadMultiRfqs(), loadConnectTabCounts()]);
    } catch (err) {
        showToast(err.message, true);
    }
}

async function loadMultiRfqs() {
    const wrap = document.getElementById("connectMultiRfqList");
    if (!wrap) return;
    wrap.innerHTML = '<div class="skeleton-line"></div>';
    try {
        const data = await apiRequest("/api/connect/rfqs");
        const rfqs = data.rfqs || [];
        if (!rfqs.length) {
            wrap.innerHTML = renderEmptyState("No Multi-RFQs yet", "Broadcast a Multi-Provider RFQ above to compare competing quotes side-by-side.");
            return;
        }
        wrap.innerHTML = rfqs
            .map((rfq) => {
                const quotes = rfq.quotes || [];
                const rowsHtml = quotes
                    .map((q) => {
                        const isLowest = q.id === rfq.lowest_quote_id;
                        const isFastest = q.id === rfq.fastest_quote_id;
                        const badges = [];
                        if (isLowest) badges.push('<span class="badge badge-teal">Lowest Cost</span>');
                        if (isFastest) badges.push('<span class="badge badge-amber">Fastest</span>');
                        const acceptBtn =
                            rfq.status === "Open"
                                ? `<button type="button" class="btn btn-primary btn-sm" onclick="acceptRfqQuote(${q.id})">Accept &amp; Book</button>`
                                : `<span class="badge ${statusBadgeClass(q.status)}">${escapeHtml(q.status)}</span>`;
                        return `
                            <tr class="${isLowest || q.status === "Accepted" ? "rfq-quote-highlight" : ""}">
                                <td>
                                    <strong>${escapeHtml(q.provider_name)}</strong><br>
                                    <span style="font-size:11px; color:var(--text-muted);">${escapeHtml(q.provider_category)}</span>
                                </td>
                                <td class="mono"><strong>${formatINR(q.quoted_amount)}</strong><br><span style="font-size:11px; color:var(--text-muted);">${escapeHtml(q.rate_breakdown)}</span></td>
                                <td class="mono">${escapeHtml(q.transit_days)} Day(s)</td>
                                <td>${badges.join(" ") || '<span class="badge badge-neutral">Standard</span>'}</td>
                                <td>${acceptBtn}</td>
                            </tr>
                        `;
                    })
                    .join("");
                return `
                    <div class="connect-project-card">
                        <div class="provider-head">
                            <div>
                                <h4>${escapeHtml(rfq.title)}</h4>
                                <p class="provider-meta">${escapeHtml(rfq.origin)} → ${escapeHtml(rfq.destination)} · ${escapeHtml(rfq.cargo_type)} (${escapeHtml(rfq.weight_tonnes)}t) · Dispatch ${escapeHtml(rfq.target_date)}${rfq.erp_order_no ? ` · ERP: <strong>${escapeHtml(rfq.erp_order_no)}</strong>` : ""}</p>
                            </div>
                            <span class="badge ${statusBadgeClass(rfq.status)}">${escapeHtml(rfq.status)}${rfq.shipment_id ? ` · Shipment #${rfq.shipment_id}` : ""}</span>
                        </div>
                        <div class="rp-table-wrap" style="margin-top:10px;">
                            <table class="rp-table">
                                <thead><tr><th>Provider</th><th>Quoted Freight</th><th>Transit</th><th>Highlight</th><th>Decision</th></tr></thead>
                                <tbody>${rowsHtml || '<tr><td colspan="5">Awaiting quotes...</td></tr>'}</tbody>
                            </table>
                        </div>
                    </div>
                `;
            })
            .join("");
    } catch (err) {
        wrap.innerHTML = renderEmptyState("Unable to load Multi-RFQs", err.message);
    }
}

async function acceptRfqQuote(quoteId) {
    try {
        const res = await apiRequest(`/api/connect/rfqs/quotes/${quoteId}/accept`, { method: "POST", body: {} });
        const msg = res.erpOrder
            ? `Booked Shipment #${res.shipment.id}! ERP ${res.erpOrder.order_no} landed cost updated to ${formatINR(res.erpOrder.landed_cost)}.`
            : `Booked Shipment #${res.shipment.id} and initialized tracking!`;
        showToast(msg);
        await Promise.all([loadMultiRfqs(), loadConnectTabCounts(), loadConnectTrackingTab()]);
    } catch (err) {
        showToast(err.message, true);
    }
}

async function loadConnectProjects() {
    const wrap = document.getElementById("connectProjectsList");
    if (!wrap) return;
    wrap.innerHTML = '<div class="skeleton-line"></div>';
    try {
        const data = await apiRequest("/api/connect/projects");
        const list = data.projects || [];
        connectProjectsCache = list;
        const countEl = document.getElementById("connectTabCountProjects");
        if (countEl) countEl.textContent = list.length;
        if (!list.length) {
            wrap.innerHTML = renderEmptyState("No logistics projects yet", "Launch a multi-partner project on the left to coordinate milestones and budgets.");
            return;
        }
        wrap.innerHTML = list
            .map((p) => {
                const msHtml = (p.milestones || [])
                    .map(
                        (m) => `
                        <div class="connect-milestone-row">
                            <div>
                                <strong>${escapeHtml(m.title)}</strong>
                                <div class="provider-source-line">${escapeHtml(m.assigned_role)} · ${escapeHtml(m.partner_name || "Unassigned")} · Due ${escapeHtml(m.due_date)}</div>
                            </div>
                            <select aria-label="Milestone status" onchange="updateMilestoneStatus(${m.id}, this.value)">
                                <option value="Pending" ${m.status === "Pending" ? "selected" : ""}>Pending</option>
                                <option value="In Progress" ${m.status === "In Progress" ? "selected" : ""}>In Progress</option>
                                <option value="Completed" ${m.status === "Completed" ? "selected" : ""}>Completed</option>
                                <option value="Delayed" ${m.status === "Delayed" ? "selected" : ""}>Delayed</option>
                            </select>
                        </div>
                    `
                    )
                    .join("");
                const expHtml = (p.expenses || []).length
                    ? `<div class="provider-source-line" style="margin-top:8px;">Recorded Expenses: <strong>${formatINR(p.total_expenses)}</strong> / Budget ${formatINR(p.budget_inr)} (${p.expenses.length} entries)</div>`
                    : `<div class="provider-source-line" style="margin-top:8px;">Expenses: <strong>₹0</strong> / Budget ${formatINR(p.budget_inr)}</div>`;
                return `
                    <div class="connect-project-card">
                        <div class="provider-head">
                            <div>
                                <h4>${escapeHtml(p.project_code)} · ${escapeHtml(p.title)}</h4>
                                <p class="provider-meta">${escapeHtml(p.origin)} → ${escapeHtml(p.destination)} · ${escapeHtml(p.cargo_type)} · Deadline ${escapeHtml(p.deadline)}</p>
                            </div>
                            <span class="badge ${statusBadgeClass(p.status)}">${escapeHtml(p.status)} (${p.completed_milestones}/${(p.milestones || []).length})</span>
                        </div>
                        ${msHtml}
                        ${expHtml}
                        <form class="grid-form" style="margin-top:10px;" onsubmit="submitExpenseForProject(event, ${p.id})">
                            <div class="field-group"><input type="text" id="expDesc-${p.id}" placeholder="Expense item (e.g. CHA Port Fee)" required></div>
                            <div class="field-group"><input type="number" id="expAmt-${p.id}" placeholder="Amount ₹" min="100" required></div>
                            <div class="field-group"><button type="submit" class="btn btn-secondary btn-sm">+ Log Expense</button></div>
                        </form>
                    </div>
                `;
            })
            .join("");
    } catch (err) {
        wrap.innerHTML = renderEmptyState("Unable to load projects", err.message);
    }
}

async function submitConnectProject(event) {
    event.preventDefault();
    try {
        const res = await apiRequest("/api/connect/projects", {
            method: "POST",
            body: {
                title: document.getElementById("projTitle").value.trim(),
                origin: document.getElementById("projOrigin").value.trim(),
                destination: document.getElementById("projDest").value.trim(),
                cargo_type: document.getElementById("projCargo").value.trim(),
                budget_inr: Number(document.getElementById("projBudget").value || 0),
                deadline: document.getElementById("projDeadline").value,
                description: document.getElementById("projDesc").value.trim(),
            },
        });
        showToast(`Project ${res.project.project_code} launched!`);
        document.getElementById("connectProjectForm").reset();
        await Promise.all([loadConnectProjects(), loadConnectTabCounts()]);
    } catch (err) {
        showToast(err.message, true);
    }
}

async function updateMilestoneStatus(milestoneId, status) {
    try {
        await apiRequest(`/api/connect/milestones/${milestoneId}`, {
            method: "PATCH",
            body: { status },
        });
        showToast("Milestone updated to " + status);
        await Promise.all([loadConnectProjects(), loadConnectTabCounts()]);
    } catch (err) {
        showToast(err.message, true);
    }
}

async function submitExpenseForProject(event, projectId) {
    event.preventDefault();
    const descEl = document.getElementById(`expDesc-${projectId}`);
    const amtEl = document.getElementById(`expAmt-${projectId}`);
    try {
        await apiRequest(`/api/connect/projects/${projectId}/expenses`, {
            method: "POST",
            body: {
                category: "Project Logistics",
                description: descEl.value.trim(),
                amount_inr: Number(amtEl.value),
            },
        });
        showToast("Project expense logged!");
        await Promise.all([loadConnectProjects(), loadConnectTabCounts()]);
    } catch (err) {
        showToast(err.message, true);
    }
}

async function loadConnectAnalytics() {
    const kpiWrap = document.getElementById("connectAnalyticsKpis");
    const perfWrap = document.getElementById("connectPerfReports");
    const notifWrap = document.getElementById("connectNotificationsList");
    const roleWrap = document.getElementById("connectRoleMatrix");
    if (!kpiWrap) return;

    try {
        const data = await apiRequest("/api/connect/analytics");
        const k = data.kpis || {};
        const p = data.performance || {};
        const notifs = data.notifications || [];
        const roles = data.role_matrix || [];

        const alertBadge = document.getElementById("connectTabCountAlerts");
        if (alertBadge) alertBadge.textContent = data.unread_notifications ?? notifs.length;

        kpiWrap.innerHTML = `
            <div class="connect-mini-stat"><span>Active Connections</span><strong>${k.active_connections ?? 0}</strong></div>
            <div class="connect-mini-stat"><span>Ongoing Projects</span><strong>${k.ongoing_projects ?? 0} / ${k.total_projects ?? 0}</strong></div>
            <div class="connect-mini-stat"><span>Active Shipments</span><strong>${k.ongoing_shipments ?? 0}</strong></div>
            <div class="connect-mini-stat"><span>Pending Customs</span><strong>${k.pending_customs ?? 0}</strong></div>
            <div class="connect-mini-stat"><span>Total Logistics Spend</span><strong>${formatINR(k.total_logistics_expenses ?? 0)}</strong></div>
        `;

        perfWrap.innerHTML = `
            <div class="profile-kv-grid" style="margin-bottom:14px;">
                <div><span>On-Time Delivery Rate</span><strong>${escapeHtml(p.on_time_delivery_pct)}%</strong></div>
                <div><span>Cost vs Quote Variance</span><strong>${escapeHtml(p.cost_vs_quote_variance_pct)}%</strong></div>
                <div><span>Avg Partner Response</span><strong>${escapeHtml(p.avg_partner_response_hrs)} hrs</strong></div>
                <div><span>Available Capacity</span><strong>${k.available_transporters ?? 0} Fleets · ${k.available_warehouses ?? 0} Warehouses · ${k.shipping_lines ?? 0} Lines</strong></div>
            </div>
            <div class="rp-table-wrap">
                <table class="rp-table">
                    <thead><tr><th>Top Verified Partner</th><th>Category</th><th>Badge</th><th>Rating</th></tr></thead>
                    <tbody>
                        ${(p.top_partners || [])
                            .map(
                                (tp) =>
                                    `<tr><td><strong>${escapeHtml(tp.name)}</strong><br><span style="font-size:11px; color:var(--text-muted);">${escapeHtml(tp.location)}</span></td><td>${escapeHtml(tp.category)}</td><td><span class="badge badge-teal">${escapeHtml(tp.badge_level || "Verified")}</span></td><td class="mono">★ ${escapeHtml(tp.external_rating || "4.5")}</td></tr>`
                            )
                            .join("")}
                    </tbody>
                </table>
            </div>
        `;

        notifWrap.innerHTML = notifs.length
            ? notifs
                  .map(
                      (n) => `
                    <div class="list-item" style="${n.is_read ? "opacity:0.72;" : "border-left:3px solid var(--accent-teal);"}">
                        <div class="provider-head">
                            <strong>${escapeHtml(n.title)}</strong>
                            <span class="badge ${n.is_read ? "badge-neutral" : "badge-teal"}">${escapeHtml(n.category)}</span>
                        </div>
                        <p class="provider-meta">${escapeHtml(n.message)}</p>
                        ${!n.is_read ? `<button type="button" class="btn btn-secondary btn-sm" onclick="markConnectNotificationRead(${n.id})">Mark Read</button>` : ""}
                    </div>
                `
                  )
                  .join("")
            : renderEmptyState("No notifications", "Alerts for RFQs, milestones, and partner KYC appear here.");

        roleWrap.innerHTML = roles
            .map(
                (r) => `
                <article class="provider-card">
                    <div>
                        <div class="provider-head"><h4>${escapeHtml(r.role)}</h4><span class="badge badge-teal">RBAC Scope</span></div>
                        <p class="provider-meta">${escapeHtml(r.scope)}</p>
                    </div>
                </article>
            `
            )
            .join("");
    } catch (err) {
        kpiWrap.innerHTML = renderEmptyState("Unable to load analytics", err.message);
    }
}

async function markConnectNotificationRead(notifId) {
    try {
        await apiRequest(`/api/connect/notifications/${notifId}/read`, { method: "POST", body: {} });
        await loadConnectAnalytics();
    } catch (err) {
        showToast(err.message, true);
    }
}

/* ---------- COMPLAINTS & DISPUTE MANAGEMENT ---------- */

let cmpListCache = [];
let cmpShipmentsCache = [];
let cmpActiveComplaintId = null;
let cmpSearchTimer = null;

function debouncedLoadComplaints() {
    clearTimeout(cmpSearchTimer);
    cmpSearchTimer = setTimeout(() => loadComplaints(), 220);
}

function resetComplaintFilters() {
    const ids = {
        cmpSearch: "",
        cmpFilterCategory: "all",
        cmpFilterStatus: "all",
        cmpFilterPriority: "all",
        cmpFilterDate: "",
    };
    Object.entries(ids).forEach(([id, val]) => {
        const el = document.getElementById(id);
        if (el) el.value = val;
    });
    loadComplaints();
}

async function loadComplaints() {
    const wrap = document.getElementById("complaintsTableWrap");
    if (!wrap) return;
    wrap.innerHTML = '<div class="skeleton-line"></div>';

    const params = new URLSearchParams();
    const search = (document.getElementById("cmpSearch")?.value || "").trim();
    const category = document.getElementById("cmpFilterCategory")?.value || "all";
    const status = document.getElementById("cmpFilterStatus")?.value || "all";
    const priority = document.getElementById("cmpFilterPriority")?.value || "all";
    const dateVal = document.getElementById("cmpFilterDate")?.value || "";
    if (search) params.set("search", search);
    if (category !== "all") params.set("category", category);
    if (status !== "all") params.set("status", status);
    if (priority !== "all") params.set("priority", priority);
    if (dateVal) params.set("date", dateVal);

    try {
        const data = await apiRequest("/api/complaints" + (params.toString() ? "?" + params.toString() : ""));
        cmpListCache = data.complaints || [];
        cmpShipmentsCache = data.shipments || [];
        const stats = data.stats || {};

        document.getElementById("cmpStatTotal").textContent = stats.total ?? 0;
        document.getElementById("cmpStatPending").textContent = stats.pending ?? 0;
        document.getElementById("cmpStatInProgress").textContent = stats.in_progress ?? 0;
        document.getElementById("cmpStatResolved").textContent = stats.resolved ?? 0;

        const navBadge = document.getElementById("navComplaintsBadge");
        if (navBadge) {
            const openCnt = (stats.pending ?? 0) + (stats.in_progress ?? 0);
            navBadge.textContent = openCnt;
            navBadge.classList.toggle("hidden", openCnt === 0);
        }

        const tableBadge = document.getElementById("cmpTableCountBadge");
        if (tableBadge) {
            tableBadge.textContent = `${cmpListCache.length} ${cmpListCache.length === 1 ? "Record" : "Records"}`;
        }

        const shipSel = document.getElementById("newCmpShipmentId");
        if (shipSel) {
            shipSel.innerHTML =
                '<option value="">Select linked shipment (optional)</option>' +
                cmpShipmentsCache
                    .map((s) => `<option value="${s.id}">#${s.id} · ${escapeHtml(s.route)} (${escapeHtml(s.status)})</option>`)
                    .join("");
        }

        if (!cmpListCache.length) {
            wrap.innerHTML = renderEmptyState(
                "No complaints found",
                "Adjust filters or click Raise a Complaint to register a new shipment or partner dispute."
            );
            return;
        }

        wrap.innerHTML = `
            <div class="rp-table-wrap">
                <table class="rp-table">
                    <thead>
                        <tr>
                            <th>Complaint ID</th>
                            <th>Category</th>
                            <th>Raised By</th>
                            <th>Against</th>
                            <th>Related Shipment ID</th>
                            <th>Date Filed</th>
                            <th>Priority</th>
                            <th>Current Status</th>
                            <th>Action</th>
                        </tr>
                    </thead>
                    <tbody>
                        ${cmpListCache
                            .map((c) => {
                                const filedDate = String(c.created_at || "").slice(0, 10);
                                const escTag = c.is_escalated ? ` <span class="badge badge-danger">Escalated</span>` : "";
                                return `
                                    <tr class="cmp-row-clickable" onclick="openComplaintDetail(${c.id})">
                                        <td class="mono"><strong>${escapeHtml(c.complaint_code)}</strong>${escTag}<br><span style="font-size:11px; color:var(--text-muted);">${escapeHtml(c.title)}</span></td>
                                        <td>${escapeHtml(c.category)}</td>
                                        <td>${escapeHtml(c.raised_by_name)}<br><span style="font-size:11px; color:var(--text-muted);">${escapeHtml(c.raised_by_role)}</span></td>
                                        <td><strong>${escapeHtml(c.against_party)}</strong>${c.against_name ? `<br><span style="font-size:11px; color:var(--text-muted);">${escapeHtml(c.against_name)}</span>` : ""}</td>
                                        <td class="mono">${escapeHtml(c.shipment_ref || (c.shipment_id ? "SHP-" + c.shipment_id : "—"))}</td>
                                        <td class="mono">${escapeHtml(filedDate)}</td>
                                        <td><span class="badge ${statusBadgeClass(c.priority)}">${escapeHtml(c.priority)}</span></td>
                                        <td><span class="badge ${statusBadgeClass(c.status)}">${escapeHtml(c.status)}</span></td>
                                        <td><button type="button" class="btn btn-primary btn-sm" onclick="event.stopPropagation(); openComplaintDetail(${c.id})">View Details</button></td>
                                    </tr>
                                `;
                            })
                            .join("")}
                    </tbody>
                </table>
            </div>
        `;
    } catch (err) {
        wrap.innerHTML = renderEmptyState("Unable to load complaints", err.message);
        showToast(err.message, true);
    }
}

function openRaiseComplaintModal() {
    const modal = document.getElementById("raiseComplaintModal");
    if (modal) modal.classList.remove("hidden");
}

function closeRaiseComplaintModal() {
    const modal = document.getElementById("raiseComplaintModal");
    if (modal) modal.classList.add("hidden");
}

function handleRaiseComplaintBackdrop(event) {
    if (event.target.id === "raiseComplaintModal") {
        closeRaiseComplaintModal();
    }
}

function syncComplaintShipmentRef() {
    const sel = document.getElementById("newCmpShipmentId");
    const refEl = document.getElementById("newCmpShipmentRef");
    if (!sel || !refEl) return;
    const found = cmpShipmentsCache.find((s) => String(s.id) === String(sel.value));
    if (found) {
        refEl.value = `SHP-${found.id} (${found.route})`;
    }
}

async function submitNewComplaint(event) {
    event.preventDefault();
    const fileInput = document.getElementById("newCmpFile");
    let file_name = "";
    let mime_type = "";
    let content_base64 = "";

    if (fileInput && fileInput.files && fileInput.files[0]) {
        const file = fileInput.files[0];
        if (file.size > 1_500_000) {
            showToast("Attachment exceeds 1.5 MB limit.", true);
            return;
        }
        file_name = file.name;
        mime_type = file.type || "application/octet-stream";
        content_base64 = await readFileAsBase64(file);
    }

    const payload = {
        category: document.getElementById("newCmpCategory").value,
        priority: document.getElementById("newCmpPriority").value,
        shipment_id: document.getElementById("newCmpShipmentId").value || null,
        shipment_ref: document.getElementById("newCmpShipmentRef").value.trim(),
        against_party: document.getElementById("newCmpAgainstParty").value,
        against_name: document.getElementById("newCmpAgainstName").value.trim(),
        title: document.getElementById("newCmpTitle").value.trim(),
        description: document.getElementById("newCmpDescription").value.trim(),
        file_name,
        mime_type,
        content_base64,
    };

    try {
        const res = await apiRequest("/api/complaints", { method: "POST", body: payload });
        document.getElementById("raiseComplaintForm").reset();
        closeRaiseComplaintModal();
        await loadComplaints();
        showToast(`Complaint ${res.complaint.complaint_code} created!`);
    } catch (err) {
        showToast(err.message, true);
    }
}

async function openComplaintDetail(complaintId) {
    cmpActiveComplaintId = complaintId;
    document.getElementById("complaintsListView").classList.add("hidden");
    document.getElementById("complaintDetailView").classList.remove("hidden");
    try {
        const data = await apiRequest(`/api/complaints/${complaintId}`);
        renderComplaintDetail(data);
    } catch (err) {
        showToast(err.message, true);
        closeComplaintDetail();
    }
}

function closeComplaintDetail() {
    cmpActiveComplaintId = null;
    document.getElementById("complaintDetailView").classList.add("hidden");
    document.getElementById("complaintsListView").classList.remove("hidden");
    loadComplaints();
}

function renderComplaintDetail(data) {
    const c = data.complaint;
    const evidence = data.evidence || [];
    const timeline = data.timeline || [];
    const isAdmin = currentUser && currentUser.role === "admin";

    const badges = [
        `<span class="badge badge-neutral mono">${escapeHtml(c.complaint_code)}</span>`,
        `<span class="badge badge-teal">${escapeHtml(c.category)}</span>`,
        `<span class="badge ${statusBadgeClass(c.priority)}">${escapeHtml(c.priority)} Priority</span>`,
        `<span class="badge ${statusBadgeClass(c.status)}">${escapeHtml(c.status)}</span>`,
    ];
    if (c.is_escalated) {
        badges.push('<span class="badge badge-danger">ESCALATED</span>');
    }
    document.getElementById("cmpDetailBadges").innerHTML = badges.join("");
    document.getElementById("cmpDetailTitle").textContent = c.title;
    document.getElementById("cmpDetailSubtitle").textContent =
        `Filed on ${String(c.created_at || "").slice(0, 19).replace("T", " ")} · Last updated ${String(c.updated_at || "").slice(0, 19).replace("T", " ")}`;

    document.getElementById("cmpDetailInfoGrid").innerHTML = `
        <div><span>Complaint ID</span><strong class="mono">${escapeHtml(c.complaint_code)}</strong></div>
        <div><span>Current Status</span><strong>${escapeHtml(c.status)}</strong></div>
        <div><span>Raised By</span><strong>${escapeHtml(c.raised_by_name)} (${escapeHtml(c.raised_by_role)})</strong></div>
        <div><span>Against</span><strong>${escapeHtml(c.against_party)}${c.against_name ? " · " + escapeHtml(c.against_name) : ""}</strong></div>
        <div><span>Related Shipment</span><strong class="mono">${escapeHtml(c.shipment_ref || "Unlinked")}</strong></div>
        <div><span>Assigned Party / Person</span><strong>${escapeHtml(c.assigned_to)}</strong></div>
        <div><span>Date of Submission</span><strong class="mono">${escapeHtml(String(c.created_at || "").slice(0, 10))}</strong></div>
        <div><span>Escalation Status</span><strong>${c.is_escalated ? "Escalated (" + escapeHtml(c.escalation_reason) + ")" : "Standard SLA"}</strong></div>
    `;

    document.getElementById("cmpDetailDesc").textContent = c.description;

    const resBox = document.getElementById("cmpDetailResolutionBox");
    if (c.resolution_summary) {
        resBox.classList.remove("hidden");
        resBox.innerHTML = `<strong>Resolution / Admin Summary:</strong> ${escapeHtml(c.resolution_summary)}${c.resolved_at ? ` <span class="mono" style="font-size:11px;">(${escapeHtml(c.resolved_at)})</span>` : ""}`;
    } else {
        resBox.classList.add("hidden");
        resBox.innerHTML = "";
    }

    const evWrap = document.getElementById("cmpEvidenceList");
    evWrap.innerHTML = evidence.length
        ? evidence
              .map(
                  (e) => `
                <div class="cmp-evidence-item">
                    <div>
                        <strong>${escapeHtml(e.doc_label)}</strong> — ${escapeHtml(e.file_name)}
                        <div class="provider-source-line">Uploaded by ${escapeHtml(e.uploaded_by_name)} · ${(e.file_size / 1024).toFixed(1)} KB · ${escapeHtml(e.created_at)}</div>
                    </div>
                    <a href="/api/complaints/${c.id}/evidence/${e.id}/download" target="_blank" rel="noopener" class="btn btn-secondary btn-sm">Download</a>
                </div>
            `
              )
              .join("")
        : `<p class="provider-meta">No supporting files uploaded yet.</p>`;

    const tlWrap = document.getElementById("cmpTimelineList");
    tlWrap.innerHTML = timeline.length
        ? timeline
              .map(
                  (t) => `
                <div class="connect-chat-bubble ${t.entry_type === "Escalation" ? "" : t.entry_type === "Resolution" || t.entry_type === "Status Update" ? "is-mine" : ""}">
                    <div class="provider-head">
                        <strong>${escapeHtml(t.sender_name)} (${escapeHtml(t.sender_role)})</strong>
                        <span class="badge ${t.entry_type === "Escalation" ? "badge-danger" : t.entry_type === "Resolution" ? "badge-green" : t.entry_type === "Evidence" ? "badge-amber" : "badge-teal"}">${escapeHtml(t.entry_type)}</span>
                    </div>
                    <p style="margin:4px 0;">${escapeHtml(t.body)}</p>
                    <span class="provider-source-line">${escapeHtml(t.created_at)}</span>
                </div>
            `
              )
              .join("")
        : `<p class="provider-meta">No activity logged yet.</p>`;
    tlWrap.scrollTop = tlWrap.scrollHeight;

    const adminPanel = document.getElementById("cmpAdminPanel");
    if (adminPanel) {
        adminPanel.classList.toggle("hidden", !isAdmin);
        if (isAdmin) {
            document.getElementById("cmpAdminStatus").value = c.status;
            document.getElementById("cmpAdminAssigned").value = c.assigned_to || "";
            document.getElementById("cmpAdminResolution").value = c.resolution_summary || "";
        }
    }

    const escBox = document.getElementById("cmpEscalateBox");
    const escBtn = document.getElementById("cmpEscalateBtn");
    if (escBox && escBtn) {
        const closed = c.status === "Resolved" || c.status === "Rejected";
        escBox.classList.toggle("hidden", closed);
        escBtn.disabled = Boolean(c.is_escalated);
        escBtn.textContent = c.is_escalated ? "Already Escalated" : "Escalate Case";
    }
}

async function sendComplaintMessage(event) {
    event.preventDefault();
    if (!cmpActiveComplaintId) return;
    const msgEl = document.getElementById("cmpMsgBody");
    const roleEl = document.getElementById("cmpMsgRole");
    try {
        const data = await apiRequest(`/api/complaints/${cmpActiveComplaintId}/messages`, {
            method: "POST",
            body: { body: msgEl.value.trim(), sender_role: roleEl.value },
        });
        msgEl.value = "";
        renderComplaintDetail(data);
        showToast("Message posted to complaint record.");
    } catch (err) {
        showToast(err.message, true);
    }
}

async function uploadAdditionalEvidence(event) {
    event.preventDefault();
    if (!cmpActiveComplaintId) return;
    const label = document.getElementById("cmpExtraEvLabel").value.trim();
    const fileInput = document.getElementById("cmpExtraEvFile");
    if (!fileInput.files || !fileInput.files[0]) {
        showToast("Please select a file.", true);
        return;
    }
    const file = fileInput.files[0];
    if (file.size > 1_500_000) {
        showToast("File exceeds 1.5 MB limit.", true);
        return;
    }
    try {
        const content_base64 = await readFileAsBase64(file);
        const data = await apiRequest(`/api/complaints/${cmpActiveComplaintId}/evidence`, {
            method: "POST",
            body: {
                doc_label: label,
                file_name: file.name,
                mime_type: file.type || "application/octet-stream",
                content_base64,
            },
        });
        document.getElementById("cmpAddEvidenceForm").reset();
        renderComplaintDetail(data);
        showToast("Supporting evidence uploaded.");
    } catch (err) {
        showToast(err.message, true);
    }
}

async function escalateActiveComplaint(event) {
    event.preventDefault();
    if (!cmpActiveComplaintId) return;
    const reason = document.getElementById("cmpEscalateReason").value.trim();
    try {
        const data = await apiRequest(`/api/complaints/${cmpActiveComplaintId}/escalate`, {
            method: "POST",
            body: { reason },
        });
        document.getElementById("cmpEscalateForm").reset();
        renderComplaintDetail(data);
        showToast("Complaint escalated to Senior Escalation Panel!");
    } catch (err) {
        showToast(err.message, true);
    }
}

async function adminUpdateComplaint(event) {
    event.preventDefault();
    if (!cmpActiveComplaintId) return;
    try {
        const data = await apiRequest(`/api/complaints/${cmpActiveComplaintId}`, {
            method: "PATCH",
            body: {
                status: document.getElementById("cmpAdminStatus").value,
                assigned_to: document.getElementById("cmpAdminAssigned").value.trim(),
                resolution_summary: document.getElementById("cmpAdminResolution").value.trim(),
            },
        });
        renderComplaintDetail(data);
        showToast("Complaint status updated to " + data.complaint.status);
    } catch (err) {
        showToast(err.message, true);
    }
}

/* ---------- CO&CO (Operational Coordination & Shared Activity Dashboard) ---------- */

let cocoTasksCache = [];

async function loadCocoCoordination() {
    const listWrap = document.getElementById("cocoTasksList");
    const banner = document.getElementById("cocoConflictBanner");
    if (!listWrap) return;
    listWrap.innerHTML = '<div class="skeleton-line"></div>';

    const params = new URLSearchParams();
    const st = document.getElementById("cocoFilterStatus")?.value || "all";
    const conf = document.getElementById("cocoConflictsOnly")?.checked ? "1" : "0";
    if (st !== "all") params.set("status", st);
    if (conf === "1") params.set("conflicts_only", "1");

    try {
        await populateConnectProviderSelects();
        const [coordData, shipData] = await Promise.all([
            apiRequest("/api/coco/coordination" + (params.toString() ? "?" + params.toString() : "")),
            apiRequest("/api/shipments"),
        ]);
        cocoTasksCache = coordData.tasks || [];

        const pSel = document.getElementById("cocoPartnerSel");
        if (pSel) {
            pSel.innerHTML =
                '<option value="">Select partner</option>' +
                connectAllProviders
                    .filter((p) => p.category !== "Electrical Business")
                    .slice(0, 40)
                    .map((p) => `<option value="${p.id}">${escapeHtml(p.name)} (${escapeHtml(p.category)})</option>`)
                    .join("");
        }
        const sSel = document.getElementById("cocoShipmentSel");
        if (sSel) {
            sSel.innerHTML =
                '<option value="">None</option>' +
                (shipData.shipments || [])
                    .map((s) => `<option value="${s.id}">#${s.id} · ${escapeHtml(s.route)} (${escapeHtml(s.status)})</option>`)
                    .join("");
        }

        const conflicts = coordData.conflicts_count ?? 0;
        const pendingApp = coordData.pending_approvals_count ?? 0;
        if (banner) {
            if (conflicts > 0 || pendingApp > 0) {
                banner.classList.remove("hidden");
                banner.innerHTML = `
                    <div>
                        <strong>COORDINATION ATTENTION NEEDED:</strong>
                        <strong>${conflicts}</strong> scheduling conflict(s) detected and <strong>${pendingApp}</strong> pending approval(s).
                    </div>
                    <button type="button" class="btn btn-secondary btn-sm" onclick="document.getElementById('cocoConflictsOnly').checked = true; loadCocoCoordination();">Inspect Conflicts</button>
                `;
            } else {
                banner.classList.add("hidden");
                banner.innerHTML = "";
            }
        }

        if (!cocoTasksCache.length) {
            listWrap.innerHTML = renderEmptyState("No coordination tasks", "Schedule a pickup/delivery or warehouse bay task on the left.");
            return;
        }

        const statuses = ["Scheduled", "In Progress", "Handover Pending", "Handed Over", "Completed", "Blocked"];
        const approvals = ["Pending", "Approved", "Rejected"];

        listWrap.innerHTML = cocoTasksCache
            .map(
                (t) => `
                <article class="coco-task-card ${t.conflict_flag ? "has-conflict" : ""}">
                    <div class="provider-head">
                        <div>
                            <h4>${escapeHtml(t.task_code)} · ${escapeHtml(t.title)}</h4>
                            <p class="provider-meta">
                                ${escapeHtml(t.task_type)} · Partner: <strong>${escapeHtml(t.partner_name)}</strong> · Coordinator: <strong>${escapeHtml(t.assigned_to)}</strong>
                            </p>
                        </div>
                        <div style="display:flex; gap:6px; flex-wrap:wrap;">
                            ${t.conflict_flag ? '<span class="badge badge-danger">Schedule Conflict</span>' : ""}
                            <span class="badge ${statusBadgeClass(t.approval_status)}">${escapeHtml(t.approval_status)}</span>
                            <span class="badge ${statusBadgeClass(t.status)}">${escapeHtml(t.status)}</span>
                        </div>
                    </div>
                    <p class="provider-meta" style="margin:6px 0;">
                        Facility: <strong>${escapeHtml(t.warehouse_name || t.location)}</strong> ${t.warehouse_slot ? `(${escapeHtml(t.warehouse_slot)})` : ""} ·
                        Window: <span class="mono">${escapeHtml(t.pickup_time)} → ${escapeHtml(t.delivery_time)}</span>
                        ${t.transporter_schedule ? `<br>Fleet Run: ${escapeHtml(t.transporter_schedule)}` : ""}
                    </p>
                    ${t.conflict_reason ? `<p style="font-size:12px; color:#c2410c; margin-bottom:6px;"><strong>Conflict:</strong> ${escapeHtml(t.conflict_reason)}</p>` : ""}
                    ${t.handover_notes ? `<p style="font-size:12.5px; margin-bottom:8px;"><em>Handover Note:</em> ${escapeHtml(t.handover_notes)}</p>` : ""}
                    <div class="item-actions">
                        <select class="rr-compact-select" aria-label="Task status" onchange="updateCocoTask(${t.id}, { status: this.value })">
                            ${statuses.map((s) => `<option value="${s}" ${t.status === s ? "selected" : ""}>Status: ${s}</option>`).join("")}
                        </select>
                        <select class="rr-compact-select" aria-label="Approval status" onchange="updateCocoTask(${t.id}, { approval_status: this.value })">
                            ${approvals.map((a) => `<option value="${a}" ${t.approval_status === a ? "selected" : ""}>Approval: ${a}</option>`).join("")}
                        </select>
                        <input type="text" id="cocoNote-${t.id}" class="rr-compact-select" style="flex:1; min-width:150px;" placeholder="Add handover update..." value="${escapeHtml(t.handover_notes || "")}">
                        <button type="button" class="btn btn-secondary btn-sm" onclick="updateCocoTask(${t.id}, { handover_notes: document.getElementById('cocoNote-${t.id}').value.trim() })">Save Handover</button>
                    </div>
                </article>
            `
            )
            .join("");
    } catch (err) {
        listWrap.innerHTML = renderEmptyState("Unable to load coordination tasks", err.message);
    }
}

async function submitCocoTask(event) {
    event.preventDefault();
    const pVal = document.getElementById("cocoPartnerSel").value;
    const sVal = document.getElementById("cocoShipmentSel").value;
    try {
        const res = await apiRequest("/api/coco/coordination", {
            method: "POST",
            body: {
                title: document.getElementById("cocoTaskTitle").value.trim(),
                task_type: document.getElementById("cocoTaskType").value,
                partner_id: pVal ? Number(pVal) : null,
                shipment_id: sVal ? Number(sVal) : null,
                assigned_to: document.getElementById("cocoAssignedTo").value.trim(),
                location: document.getElementById("cocoLocation").value.trim(),
                warehouse_name: document.getElementById("cocoWarehouseName").value.trim(),
                warehouse_slot: document.getElementById("cocoWarehouseSlot").value.trim(),
                transporter_schedule: document.getElementById("cocoTransporterSched").value.trim(),
                pickup_time: document.getElementById("cocoPickupTime").value,
                delivery_time: document.getElementById("cocoDeliveryTime").value,
                handover_notes: document.getElementById("cocoNotes").value.trim(),
            },
        });
        document.getElementById("cocoScheduleForm").reset();
        await Promise.all([loadCocoCoordination(), loadConnectTabCounts()]);
        showToast(
            res.task.conflict_flag
                ? `${res.task.task_code} scheduled with CONFLICT warning!`
                : `${res.task.task_code} scheduled cleanly.`
        );
    } catch (err) {
        showToast(err.message, true);
    }
}

async function updateCocoTask(taskId, overrides) {
    try {
        const res = await apiRequest(`/api/coco/coordination/${taskId}`, {
            method: "PATCH",
            body: overrides,
        });
        await Promise.all([loadCocoCoordination(), loadConnectTabCounts()]);
        showToast(`Updated ${res.task.task_code} (${res.task.status})`);
    } catch (err) {
        showToast(err.message, true);
    }
}

async function loadCocoActivity() {
    const kpiWrap = document.getElementById("cocoSharedKpis");
    const upWrap = document.getElementById("cocoUpcomingList");
    const notifWrap = document.getElementById("cocoNotificationsFeed");
    const recWrap = document.getElementById("cocoRecentFeed");
    if (!kpiWrap) return;

    try {
        const data = await apiRequest("/api/coco/activity");
        const st = data.stats || {};
        kpiWrap.innerHTML = `
            <div class="connect-mini-stat"><span>Connection Requests</span><strong>${st.pending_connections ?? 0}</strong></div>
            <div class="connect-mini-stat"><span>Active Partnerships</span><strong>${st.active_partnerships ?? 0}</strong></div>
            <div class="connect-mini-stat"><span>Ongoing Tasks</span><strong>${st.ongoing_tasks ?? 0}</strong></div>
            <div class="connect-mini-stat"><span>Pending Approvals</span><strong>${st.pending_approvals ?? 0}</strong></div>
            <div class="connect-mini-stat"><span>Schedule Conflicts</span><strong style="color:${(st.conflicts_count ?? 0) > 0 ? "#dc2626" : "inherit"};">${st.conflicts_count ?? 0}</strong></div>
        `;

        const upcoming = data.upcoming_schedules || [];
        upWrap.innerHTML = upcoming.length
            ? upcoming
                  .map(
                      (u) => `
                    <div class="list-item">
                        <div class="provider-head">
                            <strong>${escapeHtml(u.task_code)} · ${escapeHtml(u.title)}</strong>
                            <span class="badge ${u.conflict_flag ? "badge-danger" : statusBadgeClass(u.approval_status)}">${u.conflict_flag ? "Conflict" : escapeHtml(u.approval_status)}</span>
                        </div>
                        <p class="provider-meta">${escapeHtml(u.partner_name)} · ${escapeHtml(u.warehouse_slot || u.location)} · <span class="mono">${escapeHtml(u.pickup_time)}</span></p>
                    </div>
                `
                  )
                  .join("")
            : renderEmptyState("No upcoming schedules", "Create tasks in Operational Coordination to track schedules here.");

        const notifs = data.notifications || [];
        notifWrap.innerHTML = notifs.length
            ? notifs
                  .slice(0, 5)
                  .map(
                      (n) => `
                    <div class="rr-notif-item ${!n.is_read ? "is-unread" : ""}" style="margin-bottom:8px; ${n.is_read ? "opacity:0.72;" : ""}">
                        <div class="provider-head">
                            <strong>${escapeHtml(n.title)}</strong>
                            <span class="badge ${n.category === "Conflict Alert" ? "badge-danger" : "badge-teal"}">${escapeHtml(n.category)}</span>
                        </div>
                        <p style="margin:4px 0;">${escapeHtml(n.message)}</p>
                        ${!n.is_read ? `<button type="button" class="btn btn-secondary btn-sm" onclick="markCocoNotificationRead(${n.id})">Mark Read</button>` : ""}
                    </div>
                `
                  )
                  .join("")
            : `<p class="provider-meta">No CO&amp;CO notifications yet.</p>`;

        const recent = data.recent_activities || [];
        recWrap.innerHTML = recent.length
            ? recent
                  .map(
                      (a) => `
                    <div style="font-size:12.5px; padding:6px 0; border-bottom:1px dashed #e2e8f0;">
                        <strong>[${escapeHtml(a.type)}]</strong> ${escapeHtml(a.title)} — <span style="color:var(--text-muted);">${escapeHtml(a.detail)}</span>
                    </div>
                `
                  )
                  .join("")
            : `<p class="provider-meta">No recent partnership activity.</p>`;
    } catch (err) {
        kpiWrap.innerHTML = renderEmptyState("Unable to load CO&CO activity", err.message);
    }
}

async function markCocoNotificationRead(notifId) {
    try {
        await apiRequest(`/api/coco/notifications/${notifId}/read`, { method: "POST", body: {} });
        await Promise.all([loadCocoActivity(), loadConnectTabCounts()]);
    } catch (err) {
        showToast(err.message, true);
    }
}

async function markAllCocoNotificationsRead() {
    try {
        await apiRequest("/api/coco/notifications/read-all", { method: "POST", body: {} });
        await Promise.all([loadCocoActivity(), loadConnectTabCounts()]);
        showToast("All CO&CO alerts marked read.");
    } catch (err) {
        showToast(err.message, true);
    }
}

/* ---------- Whole-Website Localization (English / हिंदी / मराठी) ---------- */

let siteLang = (typeof localStorage !== "undefined" && localStorage.getItem("relay360_lang")) || "en";
let isTranslatingDom = false;
let siteTranslationQueued = false;
let siteDomObserver = null;

const SITE_I18N = {
    hi: {
        // Auth Gate
        "FREIGHT COMMAND SYSTEM": "फ्रेट कमांड सिस्टम",
        "Move cargo smarter across every corridor.": "हर कॉरिडोर पर माल को अधिक स्मार्ट तरीके से भेजें।",
        "Discover verified transporters, pool partial loads on shared vehicles, coordinate milestones, and resolve route disruptions from one unified command deck.": "सत्यापित ट्रांसपोर्टर खोजें, साझा वाहनों पर लोड मिलाएं, मील के पत्थर समन्वित करें और एक ही कमांड डेस्क से मार्ग बाधाओं का समाधान करें।",
        "Access your workspace": "अपने कार्यक्षेत्र में प्रवेश करें",
        "Sign in with your business account or create one in seconds.": "अपने व्यावसायिक खाते से साइन इन करें या कुछ सेकंड में नया खाता बनाएं।",
        "Sign In": "साइन इन",
        "Create Account": "खाता बनाएं",
        "Work Email": "कार्य ईमेल",
        "Password": "पासवर्ड",
        "Sign In to Dashboard": "डैशबोर्ड में साइन इन करें",
        "Full Name": "पूरा नाम",
        "Business / Company Name": "व्यवसाय / कंपनी का नाम",
        "Account Role": "खाता भूमिका",
        "Business Exporter": "व्यावसायिक निर्यातक",
        "Truck Operator": "ट्रक ऑपरेटर",

        // Sidebar & Topbar
        "Command": "कमांड",
        "Overview": "अवलोकन",
        "1 · Plan & Dispatch": "1 · योजना और प्रेषण",
        "ROUTE PLANNER": "रूट प्लानर",
        "RATE COMPARE": "दर तुलना",
        "Smart Freight Rates Comparison (USD)": "स्मार्ट माल भाड़ा दर तुलना (USD)",
        "Published & Uploaded USD Tariffs": "प्रकाशित और अपलोड किए गए USD टैरिफ",
        "Compare Freight Rates": "माल भाड़ा दरों की तुलना करें",
        "Download PDF": "PDF डाउनलोड करें",
        "+ Upload Rate Sheet": "+ दर पत्रक अपलोड करें",
        "Get Quote": "कोट प्राप्त करें",
        "Request Quote": "कोट अनुरोध",
        "Estimated": "अनुमानित",
        "Live": "लाइव",
        "Cheapest": "सबसे सस्ता",
        "Fastest": "सबसे तेज़",
        "CO&CO": "CO&CO हब",
        "LOOP LOAD": "लूप लोड",
        "2 · Monitor & Rescue": "2 · निगरानी और बचाव",
        "TELEMETRY": "टेलीमेट्री",
        "ROUTERESCUE": "रूटरेस्क्यू",
        "3 · Resolution & Insights": "3 · समाधान और अंतर्दृष्टि",
        "COMPLAINTS": "शिकायतें",
        "INSIGHTS": "इनसाइट्स",
        "API & SQLITE SYNCED": "API और SQLITE सिंक",
        "Authenticated session active. All cargo, quotes, and shipments persist in real time.": "प्रमाणित सत्र सक्रिय है। सभी कार्गो, कोटेशन और शिपमेंट रीयल टाइम में सहेजे जाते हैं।",
        "Logout": "लॉग आउट",
        "Dashboard Overview": "डैशबोर्ड अवलोकन",
        "Operations Deck": "संचालन डेक",
        "Smart Route Planner": "स्मार्ट रूट प्लानर",
        "Route Optimization & Live Map": "मार्ग अनुकूलन और लाइव मैप",
        "CO&CO Collaboration Hub": "CO&CO सहयोग हब",
        "Connect & Coordinate": "कनेक्ट और कोऑर्डिनेट",
        "LOOP LOAD Chaining": "लूप लोड चेनिंग",
        "Return-Load Loops": "रिटर्न-लोड लूप",
        "Weather & Vehicle Telemetry": "मौसम और वाहन टेलीमेट्री",
        "Live IoT Sensors": "लाइव IoT सेंसर",
        "Disruption Management": "बाधा प्रबंधन",
        "ROUTERESCUE Triage": "रूटरेस्क्यू ट्राइएज",
        "Complaints & Dispute Management": "शिकायत और विवाद प्रबंधन",
        "LoadLoop Resolution Desk": "लोडलूप समाधान डेस्क",
        "Business Insights": "व्यावसायिक अंतर्दृष्टि",
        "Freight Analytics": "फ्रेट एनालिटिक्स",

        // Overview Dashboard
        "Welcome to RELAY360": "RELAY360 में आपका स्वागत है",
        "+ Post Cargo": "+ कार्गो पोस्ट करें",
        "Report Disruption": "बाधा रिपोर्ट करें",
        "Active Shipments": "सक्रिय शिपमेंट",
        "Logistics Partners": "लॉजिस्टिक्स पार्टनर",
        "Pending Requests": "लंबित अनुरोध",
        "Average Rate": "औसत दर",
        "Freight Route & Rate / km Calculator": "माल मार्ग और प्रति किमी दर कैलकुलेटर",
        "Calculate Freight & Route": "माल भाड़ा और मार्ग गणना करें",
        "Recent Shipments": "हाल के शिपमेंट",
        "Manage All": "सभी प्रबंधित करें",
        "Platform Modules": "प्लेटफ़ॉर्म मॉड्यूल",
        "Jump directly to an operational workflow": "सीधे किसी संचालन कार्यप्रवाह पर जाएं",
        "1. SMART ROUTE PLANNER": "1. स्मार्ट रूट प्लानर",
        "2. CO&CO (Connect & Coordinate)": "2. CO&CO (कनेक्ट और कोऑर्डिनेट)",
        "3. LOOP LOAD": "3. लूप लोड",
        "4. TELEMETRY": "4. टेलीमेट्री",
        "5. ROUTERESCUE": "5. रूटरेस्क्यू",
        "6. COMPLAINTS & DISPUTES": "6. शिकायतें और विवाद",

        // Route Planner
        "Smart Route Planning & Optimization": "स्मार्ट मार्ग योजना और अनुकूलन",
        "Compare Routes": "मार्गों की तुलना करें",

        // CO&CO
        "CO&CO — Connect & Coordinate": "CO&CO — कनेक्ट और कोऑर्डिनेट",
        "Discover & Connect": "खोजें और जुड़ें",
        "Collaboration Hub": "सहयोग हब",
        "Operational Coordination": "परिचालन समन्वय",
        "Multi-RFQ & Quotes": "मल्टी-RFQ और कोटेशन",
        "Projects": "प्रोजेक्ट्स",
        "Tracking": "ट्रैकिंग",
        "Documents": "दस्तावेज़",
        "Shared Activity": "साझा गतिविधि",
        "Total Directory": "कुल निर्देशिका",
        "Transporters": "ट्रांसपोर्टर",
        "Electrical Businesses": "इलेक्ट्रिकल व्यवसाय",
        "With Listed Rates": "सूचीबद्ध दरें",
        "Verified Partners": "सत्यापित पार्टनर",
        "All Partners": "सभी पार्टनर",
        "Warehouses": "गोदाम",
        "Freight Forwarders": "फ्रेट फॉरवर्डर",
        "Customs Brokers": "कस्टम्स ब्रोकर",
        "Shipping Lines": "शिपिंग लाइन",
        "Reset Filters": "फ़िल्टर रीसेट करें",
        "Partner & Supplier Directory": "पार्टनर और सप्लायर निर्देशिका",
        "View Profile": "प्रोफ़ाइल देखें",
        "Connect": "कनेक्ट करें",
        "Request Quote": "कोट मांगें",
        "Open Chat": "चैट खोलें",
        "Refresh": "रीफ़्रेश करें",
        "Schedule Coordination & Task Assignment": "शेड्यूल समन्वय और कार्य आवंटन",
        "Coordination Board & Handovers": "समन्वय बोर्ड और हैंडओवर",
        "Schedule Task & Check Conflicts": "कार्य शेड्यूल करें और टकराव जांचें",
        "Dispatch New Shipment": "नया शिपमेंट भेजें",
        "Create Shipment": "शिपमेंट बनाएं",
        "Active & Past Shipments": "सक्रिय और पिछले शिपमेंट",
        "Quotation Requests": "कोटेशन अनुरोध",
        "Container Space Sharing (Co-Shipper Pooling)": "कंटेनर स्पेस शेयरिंग",

        // Loop Load
        "Live Map & Truck Booking": "लाइव मैप और ट्रक बुकिंग",
        "Mode A & B: Smart Cargo Collab": "मोड A और B: स्मार्ट कार्गो सहयोग",
        "Return-Load Chaining (Loop)": "रिटर्न-लोड चेनिंग (लूप)",
        "MSME ERP, Billing & Reports": "MSME ERP, बिलिंग और रिपोर्ट",
        "Refresh Live Feed": "लाइव फ़ीड रीफ़्रेश करें",
        "+ Add Stop": "+ स्टॉप जोड़ें",
        "◎ Locate Me": "◎ मेरी लोकेशन",

        // Telemetry
        "Live Weather, Vehicle & Equipment Telemetry": "लाइव मौसम, वाहन और उपकरण टेलीमेट्री",
        "Poll Sensors Now": "सेंसर अभी जांचें",
        "Live Stream: OFF": "लाइव स्ट्रीम: बंद",
        "Live Stream: ON": "लाइव स्ट्रीम: चालू",
        "Tracked Vehicles": "ट्रैक किए गए वाहन",
        "Optimal Vehicles": "उत्तम वाहन",
        "Alerts / Attention": "चेतावनी / ध्यान दें",
        "Avg Equipment Health": "औसत उपकरण स्वास्थ्य",

        // Routerescue
        "ROUTERESCUE — Operations Control": "रूटरेस्क्यू — संचालन नियंत्रण",
        "Refresh Deck": "डेक रीफ़्रेश करें",
        "Mark Alerts Read": "अलर्ट पठित चिह्नित करें",
        "Active Disruptions": "सक्रिय बाधाएं",
        "Affected Shipments": "प्रभावित शिपमेंट",
        "Resolved Incidents": "सुलझाई गई घटनाएं",
        "Avg Resolution Time": "औसत समाधान समय",
        "Report Disruption & Impact": "बाधा और प्रभाव रिपोर्ट करें",
        "Escalate Disruption & Match Carriers": "बाधा रिपोर्ट करें और वाहक खोजें",
        "Disruption Corridor Map": "बाधा कॉरिडोर मानचित्र",
        "Operator Alerts & Rescue Notifications": "ऑपरेटर अलर्ट और रेस्क्यू सूचनाएं",
        "Incident Log & Rescue Dispatch": "घटना लॉग और रेस्क्यू डिस्पैच",
        "Focus on Map": "मैप पर दिखाएं",
        "Mark Resolved": "सुलझा हुआ चिह्नित करें",
        "Confirm Rescue Assignment": "रेस्क्यू असाइनमेंट पक्का करें",

        // Complaints
        "+ Raise a Complaint": "+ शिकायत दर्ज करें",
        "Total Complaints": "कुल शिकायतें",
        "Pending Complaints": "लंबित शिकायतें",
        "In Progress": "प्रगति पर",
        "Resolved Complaints": "सुलझाई गई शिकायतें",
        "Registered Complaints & Disputes": "पंजीकृत शिकायतें और विवाद",
        "Complaint ID": "शिकायत आईडी",
        "Category": "श्रेणी",
        "Raised By": "शिकायतकर्ता",
        "Against": "विरुद्ध",
        "Related Shipment ID": "संबंधित शिपमेंट आईडी",
        "Date Filed": "दर्ज तिथि",
        "Priority": "प्राथमिकता",
        "Current Status": "वर्तमान स्थिति",
        "Action": "कार्रवाई",
        "View Details": "विवरण देखें",
        "← Back to All Complaints": "← सभी शिकायतों पर वापस जाएं",
        "Raise a Complaint": "शिकायत दर्ज करें",
        "Submit Complaint & Generate ID": "शिकायत सबमिट करें और आईडी बनाएं",
        "Complaint Information": "शिकायत जानकारी",
        "Detailed Description": "विस्तृत विवरण",
        "Submitted Evidence & Attachments": "जमा साक्ष्य और संलग्नक",
        "Upload Additional Evidence": "अतिरिक्त साक्ष्य अपलोड करें",
        "Administrator Resolution Controls": "प्रशासक समाधान नियंत्रण",
        "Update Complaint Status": "शिकायत स्थिति अपडेट करें",
        "Escalate Unresolved Complaint": "अनसुलझी शिकायत आगे बढ़ाएं",
        "Escalate Case": "केस एस्केलेट करें",
        "Party Communication & Timeline": "पक्ष संवाद और समयरेखा",
        "Send Communication": "संदेश भेजें",

        // Insights
        "Total Shipments": "कुल शिपमेंट",
        "Posted Cargo Weight": "पोस्ट किया गया कार्गो भार",
        "Quotation Requests": "कोटेशन अनुरोध",
        "Total Freight Spend": "कुल माल भाड़ा खर्च",
        "Shipments by Status": "स्थिति के अनुसार शिपमेंट",

        // Common Badges / Statuses
        "Low": "कम",
        "Medium": "मध्यम",
        "High": "उच्च",
        "Critical": "अति गंभीर",
        "Pending": "लंबित",
        "Submitted": "प्रस्तुत",
        "Under Review": "समीक्षाधीन",
        "Awaiting Response": "प्रतिक्रिया की प्रतीक्षा",
        "Resolved": "सुलझा हुआ",
        "Rejected": "अस्वीकृत",
        "Delivered": "वितरित",
        "In Transit": "रास्ते में",
        "Disrupted": "बाधित",
        "Scheduled": "निर्धारित",
        "Approved": "स्वीकृत",
        "Completed": "पूर्ण",
        "Cancel": "रद्द करें",
        "Download": "डाउनलोड करें",
    },
    mr: {
        // Auth Gate
        "FREIGHT COMMAND SYSTEM": "फ्रेट कमांड सिस्टम",
        "Move cargo smarter across every corridor.": "प्रत्येक मार्गावर माल अधिक स्मार्टपणे पाठवा.",
        "Discover verified transporters, pool partial loads on shared vehicles, coordinate milestones, and resolve route disruptions from one unified command deck.": "सत्यापित वाहतूकदार शोधा, सामायिक वाहनांवर लोड एकत्र करा, टप्पे समन्वित करा आणि एकाच कमांड डेस्कवरून मार्गातील अडथळे सोडवा.",
        "Access your workspace": "तुमच्या कार्यक्षेत्रात प्रवेश करा",
        "Sign in with your business account or create one in seconds.": "तुमच्या व्यावसायिक खात्याने साइन इन करा किंवा काही सेकंदात नवीन खाते तयार करा.",
        "Sign In": "साइन इन",
        "Create Account": "खाते तयार करा",
        "Work Email": "कामाचा ईमेल",
        "Password": "पासवर्ड",
        "Sign In to Dashboard": "डॅशबोर्डमध्ये साइन इन करा",
        "Full Name": "पूर्ण नाव",
        "Business / Company Name": "व्यवसाय / कंपनीचे नाव",
        "Account Role": "खाते भूमिका",
        "Business Exporter": "व्यावसायिक निर्यातदार",
        "Truck Operator": "ट्रक ऑपरेटर",

        // Sidebar & Topbar
        "Command": "कमांड",
        "Overview": "आढावा",
        "1 · Plan & Dispatch": "1 · नियोजन आणि रवानगी",
        "ROUTE PLANNER": "मार्ग नियोजक",
        "RATE COMPARE": "दर तुलना",
        "Smart Freight Rates Comparison (USD)": "स्मार्ट वाहतूक दर तुलना (USD)",
        "Published & Uploaded USD Tariffs": "प्रकाशित व अपलोड केलेले USD दर",
        "Compare Freight Rates": "वाहतूक दरांची तुलना करा",
        "Download PDF": "PDF डाउनलोड करा",
        "+ Upload Rate Sheet": "+ दर पत्रक अपलोड करा",
        "Get Quote": "दरपत्रक मिळवा",
        "Request Quote": "दरपत्रक मागा",
        "Estimated": "अंदाजित",
        "Live": "लाइव्ह",
        "Cheapest": "सर्वात स्वस्त",
        "Fastest": "सर्वात जलद",
        "CO&CO": "CO&CO हब",
        "LOOP LOAD": "लूप लोड",
        "2 · Monitor & Rescue": "2 · देखरेख आणि मदत",
        "TELEMETRY": "टेलीमेट्री",
        "ROUTERESCUE": "रूटरेस्क्यू",
        "3 · Resolution & Insights": "3 · निवारण आणि विश्लेषण",
        "COMPLAINTS": "तक्रारी",
        "INSIGHTS": "अहवाल",
        "API & SQLITE SYNCED": "API आणि SQLITE सिंक",
        "Authenticated session active. All cargo, quotes, and shipments persist in real time.": "प्रमाणीकृत सत्र सक्रिय आहे. सर्व माल, दरपत्रके आणि शिपमेंट रिअल टाइममध्ये जतन होतात.",
        "Logout": "लॉग आउट",
        "Dashboard Overview": "डॅशबोर्ड आढावा",
        "Operations Deck": "संचालन डेक",
        "Smart Route Planner": "स्मार्ट मार्ग नियोजक",
        "Route Optimization & Live Map": "मार्ग अनुकूलन आणि लाइव्ह मॅप",
        "CO&CO Collaboration Hub": "CO&CO सहयोग हब",
        "Connect & Coordinate": "कनेक्ट आणि कोऑर्डिनेट",
        "LOOP LOAD Chaining": "लूप लोड चेनिंग",
        "Return-Load Loops": "परतीचा लोड लूप",
        "Weather & Vehicle Telemetry": "हवामान आणि वाहन टेलीमेट्री",
        "Live IoT Sensors": "लाइव्ह IoT सेन्सर्स",
        "Disruption Management": "अडथळा व्यवस्थापन",
        "ROUTERESCUE Triage": "रूटरेस्क्यू ट्रायएज",
        "Complaints & Dispute Management": "तक्रारी आणि वाद व्यवस्थापन",
        "LoadLoop Resolution Desk": "लोडलूप निवारण डेस्क",
        "Business Insights": "व्यवसाय विश्लेषण",
        "Freight Analytics": "वाहतूक विश्लेषण",

        // Overview Dashboard
        "Welcome to RELAY360": "RELAY360 मध्ये आपले स्वागत आहे",
        "+ Post Cargo": "+ माल पोस्ट करा",
        "Report Disruption": "अडथळा नोंदवा",
        "Active Shipments": "सक्रिय शिपमेंट्स",
        "Logistics Partners": "लॉजिस्टिक्स भागीदार",
        "Pending Requests": "प्रलंबित विनंत्या",
        "Average Rate": "सरासरी दर",
        "Freight Route & Rate / km Calculator": "माल मार्ग आणि प्रति किमी दर कॅल्क्युलेटर",
        "Calculate Freight & Route": "वाहतूक खर्च आणि मार्ग मोजा",
        "Recent Shipments": "अलीकडील शिपमेंट्स",
        "Manage All": "सर्व व्यवस्थापित करा",
        "Platform Modules": "प्लॅटफॉर्म विभाग",
        "Jump directly to an operational workflow": "थेट संचालन विभागात जा",
        "1. SMART ROUTE PLANNER": "1. स्मार्ट मार्ग नियोजक",
        "2. CO&CO (Connect & Coordinate)": "2. CO&CO (कनेक्ट आणि कोऑर्डिनेट)",
        "3. LOOP LOAD": "3. लूप लोड",
        "4. TELEMETRY": "4. टेलीमेट्री",
        "5. ROUTERESCUE": "5. रूटरेस्क्यू",
        "6. COMPLAINTS & DISPUTES": "6. तक्रारी आणि वाद",

        // Route Planner
        "Smart Route Planning & Optimization": "स्मार्ट मार्ग नियोजन आणि अनुकूलन",
        "Compare Routes": "मार्गांची तुलना करा",

        // CO&CO
        "CO&CO — Connect & Coordinate": "CO&CO — कनेक्ट आणि कोऑर्डिनेट",
        "Discover & Connect": "शोधा आणि जोडा",
        "Collaboration Hub": "सहयोग हब",
        "Operational Coordination": "परिचालन समन्वय",
        "Multi-RFQ & Quotes": "मल्टी-RFQ आणि दरपत्रके",
        "Projects": "प्रकल्प",
        "Tracking": "ट्रॅकिंग",
        "Documents": "कागदपत्रे",
        "Shared Activity": "सामायिक उपक्रम",
        "Total Directory": "एकूण निर्देशिका",
        "Transporters": "वाहतूकदार",
        "Electrical Businesses": "इलेक्ट्रिकल व्यवसाय",
        "With Listed Rates": "नोंदवलेले दर",
        "Verified Partners": "सत्यापित भागीदार",
        "All Partners": "सर्व भागीदार",
        "Warehouses": "गोदामे",
        "Freight Forwarders": "फ्रेट फॉरवर्डर्स",
        "Customs Brokers": "कस्टम्स ब्रोकर्स",
        "Shipping Lines": "शिपिंग लाईन्स",
        "Reset Filters": "फिल्टर रीसेट करा",
        "Partner & Supplier Directory": "भागीदार आणि पुरवठादार निर्देशिका",
        "View Profile": "प्रोफाइल पहा",
        "Connect": "जोडा",
        "Request Quote": "दरपत्रक मागा",
        "Open Chat": "चॅट उघडा",
        "Refresh": "रीफ्रेश करा",
        "Schedule Coordination & Task Assignment": "वेळापत्रक समन्वय आणि कार्य वाटप",
        "Coordination Board & Handovers": "समन्वय बोर्ड आणि हस्तांतरण",
        "Schedule Task & Check Conflicts": "कार्य वेळापत्रक ठरवा आणि संघर्ष तपासा",
        "Dispatch New Shipment": "नवीन शिपमेंट पाठवा",
        "Create Shipment": "शिपमेंट तयार करा",
        "Active & Past Shipments": "सक्रिय आणि मागील शिपमेंट्स",
        "Quotation Requests": "दरपत्रक विनंत्या",
        "Container Space Sharing (Co-Shipper Pooling)": "कंटेनर जागा शेअरिंग",

        // Loop Load
        "Live Map & Truck Booking": "लाइव्ह मॅप आणि ट्रक बुकिंग",
        "Mode A & B: Smart Cargo Collab": "मोड A आणि B: स्मार्ट माल सहकार्य",
        "Return-Load Chaining (Loop)": "परतीचा लोड चेनिंग (लूप)",
        "MSME ERP, Billing & Reports": "MSME ERP, बिलिंग आणि अहवाल",
        "Refresh Live Feed": "लाइव्ह फीड रीफ्रेश करा",
        "+ Add Stop": "+ थांबा जोडा",
        "◎ Locate Me": "◎ माझे स्थान",

        // Telemetry
        "Live Weather, Vehicle & Equipment Telemetry": "लाइव्ह हवामान, वाहन आणि उपकरण टेलीमेट्री",
        "Poll Sensors Now": "सेन्सर्स आता तपासा",
        "Live Stream: OFF": "लाइव्ह स्ट्रीम: बंद",
        "Live Stream: ON": "लाइव्ह स्ट्रीम: सुरू",
        "Tracked Vehicles": "ट्रॅक केलेली वाहने",
        "Optimal Vehicles": "उत्तम स्थितीतील वाहने",
        "Alerts / Attention": "इशारे / लक्ष द्या",
        "Avg Equipment Health": "सरासरी उपकरण आरोग्य",

        // Routerescue
        "ROUTERESCUE — Operations Control": "रूटरेस्क्यू — संचालन नियंत्रण",
        "Refresh Deck": "डेक रीफ्रेश करा",
        "Mark Alerts Read": "सर्व सूचना वाचल्या म्हणा",
        "Active Disruptions": "सक्रिय अडथळे",
        "Affected Shipments": "प्रभावित शिपमेंट्स",
        "Resolved Incidents": "सोडवलेल्या घटना",
        "Avg Resolution Time": "सरासरी निवारण वेळ",
        "Report Disruption & Impact": "अडथळा आणि परिणाम नोंदवा",
        "Escalate Disruption & Match Carriers": "अडथळा नोंदवा आणि पर्यायी वाहतूकदार शोधा",
        "Disruption Corridor Map": "अडथळा कॉरिडॉर नकाशा",
        "Operator Alerts & Rescue Notifications": "ऑपरेटर सूचना आणि मदत संदेश",
        "Incident Log & Rescue Dispatch": "घटना नोंद आणि मदत रवानगी",
        "Focus on Map": "नकाशावर पहा",
        "Mark Resolved": "सोडवले म्हणून नोंदवा",
        "Confirm Rescue Assignment": "मदत वाहतूकदार निश्चित करा",

        // Complaints
        "+ Raise a Complaint": "+ तक्रार नोंदवा",
        "Total Complaints": "एकूण तक्रारी",
        "Pending Complaints": "प्रलंबित तक्रारी",
        "In Progress": "प्रगतीपथावर",
        "Resolved Complaints": "सोडवलेल्या तक्रारी",
        "Registered Complaints & Disputes": "नोंदवलेल्या तक्रारी आणि वाद",
        "Complaint ID": "तक्रार आयडी",
        "Category": "प्रकार",
        "Raised By": "तक्रारदार",
        "Against": "विरुद्ध",
        "Related Shipment ID": "संबंधित शिपमेंट आयडी",
        "Date Filed": "नोंदवण्याची तारीख",
        "Priority": "प्राधान्य",
        "Current Status": "सध्याची स्थिती",
        "Action": "कृती",
        "View Details": "तपशील पहा",
        "← Back to All Complaints": "← सर्व तक्रारींकडे परत जा",
        "Raise a Complaint": "तक्रार नोंदवा",
        "Submit Complaint & Generate ID": "तक्रार सबमिट करा आणि आयडी मिळवा",
        "Complaint Information": "तक्रारीची माहिती",
        "Detailed Description": "सविस्तर वर्णन",
        "Submitted Evidence & Attachments": "सादर केलेले पुरावे आणि कागदपत्रे",
        "Upload Additional Evidence": "अतिरिक्त पुरावा अपलोड करा",
        "Administrator Resolution Controls": "प्रशासक निवारण नियंत्रण",
        "Update Complaint Status": "तक्रार स्थिती अद्ययावत करा",
        "Escalate Unresolved Complaint": "न सुटलेली तक्रार पुढे पाठवा",
        "Escalate Case": "प्रकरण एस्केलेट करा",
        "Party Communication & Timeline": "पक्ष संवाद आणि कालक्रम",
        "Send Communication": "संदेश पाठवा",

        // Insights
        "Total Shipments": "एकूण शिपमेंट्स",
        "Posted Cargo Weight": "पोस्ट केलेले माल वजन",
        "Quotation Requests": "दरपत्रक विनंत्या",
        "Total Freight Spend": "एकूण वाहतूक खर्च",
        "Shipments by Status": "स्थितीनुसार शिपमेंट्स",

        // Common Badges / Statuses
        "Low": "कमी",
        "Medium": "मध्यम",
        "High": "उच्च",
        "Critical": "अति गंभीर",
        "Pending": "प्रलंबित",
        "Submitted": "सादर",
        "Under Review": "तपासणी सुरू",
        "Awaiting Response": "प्रतिसादाची प्रतीक्षा",
        "Resolved": "सोडवले",
        "Rejected": "नाकारले",
        "Delivered": "पोहोचले",
        "In Transit": "प्रवासात",
        "Disrupted": "बाधित",
        "Scheduled": "नियोजित",
        "Approved": "मंजूर",
        "Completed": "पूर्ण",
        "Cancel": "रद्द करा",
        "Download": "डाउनलोड करा",
    },
};

function formatWelcomeHeading(name, lang) {
    if (lang === "hi") return `वापसी पर स्वागत है, ${name}`;
    if (lang === "mr") return `पुन्हा स्वागत आहे, ${name}`;
    return `Welcome back, ${name}`;
}

function setSiteLanguage(lang) {
    siteLang = lang === "hi" || lang === "mr" ? lang : "en";
    try {
        localStorage.setItem("relay360_lang", siteLang);
    } catch (_) {
        // Ignore storage restrictions
    }
    applySiteLanguage(siteLang);
}

function applySiteLanguage(lang = siteLang) {
    siteLang = lang === "hi" || lang === "mr" ? lang : "en";
    document.documentElement.lang = siteLang;

    document.querySelectorAll("[data-site-lang]").forEach((btn) => {
        btn.classList.toggle("active", btn.getAttribute("data-site-lang") === siteLang);
    });

    setTruckLinkLang(siteLang);

    if (currentUser && document.getElementById("welcomeHeading")) {
        document.getElementById("welcomeHeading").textContent = formatWelcomeHeading(currentUser.name, siteLang);
    }

    const dict = SITE_I18N[siteLang] || {};
    isTranslatingDom = true;
    try {
        const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
        let node;
        while ((node = walker.nextNode())) {
            const parent = node.parentElement;
            if (!parent) continue;
            const tag = parent.tagName;
            if (tag === "SCRIPT" || tag === "STYLE" || tag === "CODE" || tag === "TEXTAREA") continue;
            if (parent.closest && parent.closest(".site-lang-bar, .tl-lang-bar")) continue;

            if (node.__orig === undefined) {
                node.__orig = node.nodeValue;
            }
            const origVal = node.__orig;
            const trimmed = origVal.trim();
            if (!trimmed) continue;

            if (siteLang === "en") {
                if (node.nodeValue !== origVal) node.nodeValue = origVal;
            } else if (Object.prototype.hasOwnProperty.call(dict, trimmed)) {
                const leading = origVal.match(/^\s*/)[0];
                const trailing = origVal.match(/\s*$/)[0];
                const targetVal = leading + dict[trimmed] + trailing;
                if (node.nodeValue !== targetVal) node.nodeValue = targetVal;
            }
        }
    } finally {
        isTranslatingDom = false;
    }
}

function scheduleSiteTranslation() {
    if (siteLang === "en" || siteTranslationQueued) return;
    siteTranslationQueued = true;
    requestAnimationFrame(() => {
        siteTranslationQueued = false;
        applySiteLanguage(siteLang);
    });
}

function initSiteLocalization() {
    if (!siteDomObserver && typeof MutationObserver !== "undefined" && document.body) {
        siteDomObserver = new MutationObserver(() => {
            if (!isTranslatingDom && siteLang !== "en") {
                scheduleSiteTranslation();
            }
        });
        siteDomObserver.observe(document.body, { childList: true, subtree: true });
    }
    applySiteLanguage(siteLang);
}

/* ---------- Smart Freight Rates Comparison (USD) ---------- */

let fcRatesCache = [];
let fcLastQuery = {};

function toggleRateSheetUploadCard() {
    const card = document.getElementById("fcUploadCard");
    if (card) card.classList.toggle("hidden");
}

function fillSampleRateSheet() {
    const csvArea = document.getElementById("fcUploadCsv");
    if (!csvArea) return;
    csvArea.value = [
        "provider_name,mode,origin_country,origin_city,dest_country,dest_city,container_size,unit,rate_min_usd,rate_max_usd,rate_type,fuel_charge_usd,port_charge_usd,handling_charge_usd,customs_charge_usd,insurance_usd,tax_usd,transit_days,validity_note",
        "Maersk Spot Direct API,Sea,India,Mumbai,USA,New York,20ft,20ft,2450,2450,Live,180,220,95,110,45,60,26,2026-12-31",
        "Emirates SkyCargo Partner,Air,India,Mumbai,UAE,Dubai,per kg,per kg,1.35,1.55,Live,40,35,55,65,25,30,2,2026-12-31",
    ].join("\n");
}

function loadRateSheetFile(input) {
    if (!input.files || !input.files[0]) return;
    const reader = new FileReader();
    reader.onload = () => {
        const csvArea = document.getElementById("fcUploadCsv");
        if (csvArea) csvArea.value = String(reader.result || "");
    };
    reader.readAsText(input.files[0]);
}

async function uploadFreightRateSheet(event) {
    event.preventDefault();
    const csv_text = (document.getElementById("fcUploadCsv")?.value || "").trim();
    if (!csv_text) {
        showToast("Please paste or select a CSV rate sheet first.", true);
        return;
    }
    try {
        const res = await apiRequest("/api/freight-compare/rate-sheets", {
            method: "POST",
            body: { csv_text },
        });
        showToast(`Imported ${res.inserted_count} rate sheet entry/entries!`);
        toggleRateSheetUploadCard();
        await loadFreightComparison();
    } catch (err) {
        showToast(err.message, true);
    }
}

function applyComparePreset(oc, oci, op, dc, dci, dp, mode) {
    document.getElementById("fcOrigCountry").value = oc;
    document.getElementById("fcOrigCity").value = oci;
    document.getElementById("fcOrigPort").value = op;
    document.getElementById("fcDestCountry").value = dc;
    document.getElementById("fcDestCity").value = dci;
    document.getElementById("fcDestPort").value = dp;
    document.getElementById("fcMode").value = mode || "all";
    loadFreightComparison();
}

function buildFreightCompareParams() {
    return new URLSearchParams({
        origin_country: (document.getElementById("fcOrigCountry")?.value || "").trim(),
        origin_city: (document.getElementById("fcOrigCity")?.value || "").trim(),
        origin_port: (document.getElementById("fcOrigPort")?.value || "").trim(),
        dest_country: (document.getElementById("fcDestCountry")?.value || "").trim(),
        dest_city: (document.getElementById("fcDestCity")?.value || "").trim(),
        dest_port: (document.getElementById("fcDestPort")?.value || "").trim(),
        mode: document.getElementById("fcMode")?.value || "all",
        cargo_type: document.getElementById("fcCargoType")?.value || "General Cargo",
        container_size: document.getElementById("fcContainerSize")?.value || "all",
        weight_kg: document.getElementById("fcWeightKg")?.value || "500",
        volume_cbm: document.getElementById("fcVolumeCbm")?.value || "5",
        shipping_date: document.getElementById("fcShippingDate")?.value || "2026-12-20",
        sort: document.getElementById("fcSort")?.value || "price_asc",
        rate_filter: document.getElementById("fcRateFilter")?.value || "all",
        include_carriers: document.getElementById("fcIncludeCarriers")?.checked ? "1" : "0",
    });
}

async function loadFreightComparison(event) {
    if (event) event.preventDefault();
    const wrap = document.getElementById("fcComparisonTableWrap");
    const warnBox = document.getElementById("fcWarningsBox");
    const hiRow = document.getElementById("fcHighlightsRow");
    if (!wrap) return;
    wrap.innerHTML = '<div class="skeleton-line"></div>';

    try {
        const params = buildFreightCompareParams();
        const data = await apiRequest("/api/freight-compare/rates?" + params.toString());
        fcRatesCache = data.rates || [];
        fcLastQuery = data.query || {};

        const warnings = data.warnings || [];
        warnBox.innerHTML = warnings
            .map((w) => {
                const isCrit = w.startsWith("DUBAI WARNING") || w.startsWith("INTERNATIONAL");
                return `<div class="${isCrit ? "fc-warning-banner" : "fc-info-banner"}">${escapeHtml(w)}</div>`;
            })
            .join("");

        const cheapest = fcRatesCache.find((r) => r.is_cheapest);
        const fastest = fcRatesCache.find((r) => r.is_fastest);
        const cards = [];
        if (cheapest) {
            cards.push(`
                <div class="fc-highlight-card is-cheapest">
                    <div class="provider-head">
                        <span class="badge badge-green">Cheapest Option</span>
                        <span class="badge ${statusBadgeClass(cheapest.rate_type)}">${escapeHtml(cheapest.rate_type)}</span>
                    </div>
                    <h4 style="margin:8px 0 4px;">${escapeHtml(cheapest.provider_name)}</h4>
                    <div style="font-size:20px; font-weight:700;" class="mono">${escapeHtml(cheapest.total_display)}</div>
                    <p class="provider-meta">${escapeHtml(cheapest.mode)} · ${escapeHtml(cheapest.unit)} · ${cheapest.transit_days ? escapeHtml(cheapest.transit_days) + " day(s)" : "Verify transit"} · Valid: ${escapeHtml(cheapest.validity_note)}</p>
                </div>
            `);
        }
        if (fastest) {
            cards.push(`
                <div class="fc-highlight-card is-fastest">
                    <div class="provider-head">
                        <span class="badge badge-teal">Fastest Option</span>
                        <span class="badge ${statusBadgeClass(fastest.rate_type)}">${escapeHtml(fastest.rate_type)}</span>
                    </div>
                    <h4 style="margin:8px 0 4px;">${escapeHtml(fastest.provider_name)}</h4>
                    <div style="font-size:20px; font-weight:700;" class="mono">${fastest.transit_days ? escapeHtml(fastest.transit_days) + " Day(s)" : "Verify"} <span style="font-size:13px; color:var(--text-muted);">(${escapeHtml(fastest.total_display)})</span></div>
                    <p class="provider-meta">${escapeHtml(fastest.mode)} · ${escapeHtml(fastest.unit)} · Valid: ${escapeHtml(fastest.validity_note)}</p>
                </div>
            `);
        }
        hiRow.innerHTML = cards.join("");

        const pricedCnt = fcRatesCache.filter((r) => r.total_min_usd !== null).length;
        document.getElementById("fcSummaryLine").textContent =
            `${fcRatesCache.length} entries (${pricedCnt} with published/uploaded rates, ${fcRatesCache.length - pricedCnt} Request Quote) · USD 1 = ₹${data.usd_inr_rate}`;

        if (!fcRatesCache.length) {
            wrap.innerHTML = renderEmptyState(
                "No matching rates found",
                "Try broadening Origin/Destination, switching Mode to All, or uploading a provider rate sheet."
            );
            return;
        }

        wrap.innerHTML = `
            <div class="rp-table-wrap">
                <table class="rp-table">
                    <thead>
                        <tr>
                            <th>Provider &amp; Lane</th>
                            <th>Rate Status</th>
                            <th>Freight Rate (USD)</th>
                            <th>Fuel / Port / Handling / Customs</th>
                            <th>Insurance &amp; Taxes</th>
                            <th>Total Cost (USD)</th>
                            <th>Transit</th>
                            <th>Validity</th>
                            <th>Action</th>
                        </tr>
                    </thead>
                    <tbody>
                        ${fcRatesCache
                            .map((r, idx) => {
                                const tags = [];
                                if (r.is_cheapest) tags.push('<span class="badge badge-green">Cheapest</span>');
                                if (r.is_fastest) tags.push('<span class="badge badge-teal">Fastest</span>');
                                const rowCls = r.is_cheapest || r.is_fastest ? "is-best-row" : "";
                                return `
                                    <tr class="${rowCls}">
                                        <td>
                                            <strong>${escapeHtml(r.provider_name)}</strong> ${tags.join(" ")}<br>
                                            <span style="font-size:11px; color:var(--text-muted);">${escapeHtml(r.mode)} · ${escapeHtml(r.lane_label)} · ${escapeHtml(r.container_size || r.unit)}</span>
                                            ${r.confidence_note ? `<br><span style="font-size:11px; color:#b45309;">${escapeHtml(r.confidence_note)}</span>` : ""}
                                        </td>
                                        <td>
                                            <span class="badge ${statusBadgeClass(r.rate_type)}">${escapeHtml(r.rate_type === "Quote Needed" ? "Request Quote" : r.rate_type)}</span><br>
                                            <span style="font-size:10.5px; color:var(--text-muted);">${escapeHtml(r.source_type)}</span>
                                        </td>
                                        <td class="mono">
                                            <strong>${escapeHtml(r.freight_display)}</strong>
                                            ${r.scale_note ? `<br><span style="font-size:10.5px; color:var(--text-muted);">${escapeHtml(r.scale_note)}</span>` : ""}
                                        </td>
                                        <td style="font-size:11.5px;">${escapeHtml(r.fuel_port_handling_customs)}</td>
                                        <td style="font-size:11.5px;">${escapeHtml(r.insurance_and_taxes)}</td>
                                        <td class="mono"><strong>${escapeHtml(r.total_display)}</strong></td>
                                        <td class="mono">${r.transit_days ? escapeHtml(r.transit_days) + "d" : "Confirm"}</td>
                                        <td style="font-size:11.5px;">${escapeHtml(r.validity_note)}</td>
                                        <td>
                                            <button type="button" class="btn btn-primary btn-sm" onclick="requestCompareQuote(${idx})">Get Quote</button>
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
        wrap.innerHTML = renderEmptyState("Unable to load rate comparison", err.message);
        showToast(err.message, true);
    }
}

async function requestCompareQuote(idx) {
    const r = fcRatesCache[idx];
    if (!r) return;
    try {
        const res = await apiRequest("/api/freight-compare/quote", {
            method: "POST",
            body: {
                provider_name: r.provider_name,
                origin: fcLastQuery.origin || r.lane_label,
                destination: fcLastQuery.destination || r.lane_label,
                mode: r.mode,
                cargo_type: fcLastQuery.cargo_type || "General Cargo",
                container_size: r.container_size || r.unit,
                shipping_date: fcLastQuery.shipping_date || "2026-12-20",
                notes: `Requested via Rate Compare (${r.rate_label}; ${r.source_name})`,
            },
        });
        showToast(`Quote #${res.quotation.id} requested from ${r.provider_name} — view in CO&CO Quotes!`);
    } catch (err) {
        showToast(err.message, true);
    }
}

function downloadFreightComparisonPdf() {
    const params = buildFreightCompareParams();
    window.open("/api/freight-compare/export-pdf?" + params.toString(), "_blank", "noopener");
}

/* ---------- LOADLOOP Two-Way Business <-> Transporter Space Requests ---------- */

function startLoadloopSpacePolling() {
    stopLoadloopSpacePolling();
    llLastPendingCount = -1;
    pollLoadloopSpaceLive();
    llSpacePollTimer = setInterval(pollLoadloopSpaceLive, 5000);
}

function stopLoadloopSpacePolling() {
    if (llSpacePollTimer) {
        clearInterval(llSpacePollTimer);
        llSpacePollTimer = null;
    }
    llActivePopupRequest = null;
    llLastPendingCount = -1;
}

function _updateLoadloopSpaceBadges(pendingCount) {
    const count = Number(pendingCount || 0);
    const navBadge = document.getElementById("navLoopSpaceBadge");
    if (navBadge) {
        navBadge.textContent = String(count);
        navBadge.classList.toggle("hidden", count <= 0);
    }
    const tabBadge = document.getElementById("loopTabSpaceBadge");
    if (tabBadge) {
        tabBadge.textContent = String(count);
        tabBadge.classList.toggle("hidden", count <= 0);
    }
    const transPill = document.getElementById("llTransporterPendingPill");
    if (transPill) {
        transPill.textContent = `${count} Pending`;
        transPill.className = `badge ${count > 0 ? "badge-amber" : "badge-neutral"}`;
    }
}

async function pollLoadloopSpaceLive() {
    if (!currentUser) return;
    try {
        if (currentUser.role === "operator" || currentUser.role === "admin") {
            const data = await apiRequest("/api/loadloop/space/notifications", { skipAuthRedirect: true });
            const count = Number(data.pendingCount || 0);
            _updateLoadloopSpaceBadges(count);
            const unseen = data.unseenNotifications || [];
            const pendingAll = data.pendingNotifications || unseen;
            updateTransporterPopupLinkBar(pendingAll[0] || null);
            if (unseen.length > 0 && currentUser.role === "operator") {
                const nextReq = unseen[0];
                if (!llActivePopupRequest || llActivePopupRequest.id !== nextReq.id) {
                    showTransporterSpacePopup(nextReq);
                }
            }
            const spacePanel = document.getElementById("loopTab-space");
            const loopSection = document.getElementById("loadloop");
            if (
                llLastPendingCount !== -1 &&
                llLastPendingCount !== count &&
                loopSection &&
                !loopSection.classList.contains("hidden") &&
                spacePanel &&
                !spacePanel.classList.contains("hidden")
            ) {
                await loadLoadloopSpace({ skipPopupCheck: true });
            }
            llLastPendingCount = count;
        } else if (currentUser.role === "business") {
            const spacePanel = document.getElementById("loopTab-space");
            const loopSection = document.getElementById("loadloop");
            const reqModal = document.getElementById("llRequestSpaceModal");
            if (
                loopSection &&
                !loopSection.classList.contains("hidden") &&
                spacePanel &&
                !spacePanel.classList.contains("hidden") &&
                (!reqModal || reqModal.classList.contains("hidden"))
            ) {
                await loadLoadloopSpace({ quiet: true, skipPopupCheck: true });
            }
        }
    } catch (_) {
        // Ignore transient polling hiccups.
    }
}

async function loadLoadloopSpace(options = {}) {
    const role = currentUser ? currentUser.role : "business";
    const showBusiness = role === "business" || role === "admin";
    const showTransporter = role === "operator" || role === "admin";

    const bizPanel = document.getElementById("llSpaceBusinessPanel");
    const transPanel = document.getElementById("llSpaceTransporterPanel");
    const roleBadge = document.getElementById("llSpaceRoleBadge");
    if (bizPanel) bizPanel.classList.toggle("hidden", !showBusiness);
    if (transPanel) transPanel.classList.toggle("hidden", !showTransporter);
    if (roleBadge) {
        roleBadge.textContent =
            role === "operator" ? "Transporter Login" : role === "admin" ? "Admin Oversight" : "Business Login";
    }

    const transList = document.getElementById("llSpaceTransportersList");
    if (!options.quiet && transList && showBusiness && !llSpaceCache.transporters.length) {
        transList.innerHTML = '<div class="skeleton-line"></div><div class="skeleton-line"></div>';
    }

    try {
        const data = await apiRequest("/api/loadloop/space/overview");
        llSpaceCache = {
            transporters: data.transporters || [],
            myVehicles: data.myVehicles || [],
            requests: data.requests || [],
            confirmedConnections: data.confirmedConnections || [],
            unseenNotifications: data.unseenNotifications || [],
            pendingNotifications: data.pendingNotifications || [],
        };
        _updateLoadloopSpaceBadges(data.pendingCount || 0);

        if (showBusiness) {
            renderLoadloopTransporters();
            renderBusinessSpaceRequests();
            renderConfirmedConnections(
                llSpaceCache.confirmedConnections,
                "llBusinessConfirmedList",
                "business"
            );
        }
        if (showTransporter) {
            renderTransporterSpaceRequests();
            renderConfirmedConnections(
                llSpaceCache.confirmedConnections,
                "llTransporterConfirmedList",
                "operator"
            );
            renderTransporterFleetVehicles();
            updateTransporterPopupLinkBar(llSpaceCache.pendingNotifications[0] || null);
            if (!options.skipPopupCheck && role === "operator" && llSpaceCache.unseenNotifications.length > 0) {
                const firstUnseen = llSpaceCache.unseenNotifications[0];
                if (!llActivePopupRequest || llActivePopupRequest.id !== firstUnseen.id) {
                    showTransporterSpacePopup(firstUnseen);
                }
            }
        }
    } catch (err) {
        if (!options.quiet) {
            showToast(err.message, true);
        }
    }
}

function renderLoadloopTransporters() {
    const container = document.getElementById("llSpaceTransportersList");
    if (!container) return;

    const q = (document.getElementById("llSpaceSearch")?.value || "").trim().toLowerCase();
    const list = llSpaceCache.transporters.filter((t) => {
        if (!q) return true;
        const hay = `${t.company_name} ${t.truck_code} ${t.vehicle_type} ${t.route} ${t.current_location} ${t.destination}`.toLowerCase();
        return hay.includes(q);
    });

    if (!list.length) {
        container.innerHTML = renderEmptyState(
            "No matching transporter vehicles found",
            "Try clearing your search filter or ask a transporter to publish vehicle capacity."
        );
        return;
    }

    const pendingTruckIds = new Set(
        llSpaceCache.requests.filter((r) => r.status === "Pending").map((r) => Number(r.truck_id))
    );

    container.innerHTML = list
        .map((t) => {
            const avail = Number(t.available_capacity_tonnes || 0);
            const total = Math.max(0.1, Number(t.total_capacity_tonnes || 1));
            const utilPct = Math.min(100, Math.round((Number(t.occupied_tonnes || 0) / total) * 100));
            const hasPending = pendingTruckIds.has(Number(t.id));
            const isFull = avail <= 0.05;

            const actionBtn = isFull
                ? `<button type="button" class="btn btn-secondary btn-sm" disabled>Vehicle Full</button>`
                : hasPending
                ? `<button type="button" class="btn btn-secondary btn-sm" disabled>Request Pending</button>`
                : `<button type="button" class="btn btn-primary btn-sm" onclick="openLoadloopRequestModal(${t.id})">Request Available Space</button>`;

            return `
                <article class="provider-card">
                    <div>
                        <div class="provider-head">
                            <div>
                                <h4>${escapeHtml(t.company_name)}</h4>
                                <span class="mono" style="font-size:12px; color:var(--text-muted);">${escapeHtml(t.truck_code)} · ${escapeHtml(t.vehicle_type)}</span>
                            </div>
                            <span class="badge ${isFull ? "badge-neutral" : "badge-teal"}">${isFull ? "Full" : `${avail}t Available`}</span>
                        </div>
                        <p class="provider-meta" style="margin-top:8px;">
                            <strong>Route:</strong> ${escapeHtml(t.route)} (${escapeHtml(t.current_location)} → ${escapeHtml(t.destination)})<br>
                            <strong>Departure:</strong> ${escapeHtml(t.departure_time || "Scheduled")} · <strong>Rate:</strong> <span class="mono">${formatINR(t.rate_per_ton)}/t</span>
                        </p>
                        <div class="capacity-meter" style="margin-top:10px;">
                            <div class="capacity-meter-labels">
                                <span>Loaded: ${escapeHtml(t.occupied_tonnes)}t / ${escapeHtml(t.total_capacity_tonnes)}t</span>
                                <strong class="mono">${avail}t free space</strong>
                            </div>
                            <div class="capacity-track"><div class="capacity-fill" style="width:${utilPct}%;"></div></div>
                        </div>
                    </div>
                    <div class="item-actions" style="margin-top:4px;">
                        ${actionBtn}
                    </div>
                </article>
            `;
        })
        .join("");
}

function renderSpaceConditionsGrid(conditions) {
    if (!conditions) return "";
    return `
        <div class="ll-cond-grid">
            <div class="ll-cond-chip ${conditions.placeMatch ? "is-pass" : "is-warn"}">
                <strong>${conditions.placeMatch ? "✓ Place Match" : "⚠ Check Place"}</strong><br>
                ${escapeHtml(conditions.placeDetail || "")}
            </div>
            <div class="ll-cond-chip ${conditions.timingMatch ? "is-pass" : "is-warn"}">
                <strong>${conditions.timingMatch ? "✓ Timing Match" : "⚠ Check Timing"}</strong><br>
                ${escapeHtml(conditions.timingDetail || "")}
            </div>
            <div class="ll-cond-chip ${conditions.spaceMatch ? "is-pass" : "is-warn"}">
                <strong>${conditions.spaceMatch ? "✓ Space Available" : "⚠ Low Space"}</strong><br>
                ${escapeHtml(conditions.spaceDetail || "")}
            </div>
        </div>
    `;
}

function openLoadloopRequestModal(truckId) {
    const truck = llSpaceCache.transporters.find((t) => Number(t.id) === Number(truckId));
    if (!truck) return;

    document.getElementById("llReqTruckId").value = String(truck.id);
    const pickupEl = document.getElementById("llReqPickupPlace");
    const dropEl = document.getElementById("llReqDropPlace");
    const timingEl = document.getElementById("llReqTiming");
    const routeEl = document.getElementById("llReqRoute");
    if (pickupEl) pickupEl.value = truck.current_location || "";
    if (dropEl) dropEl.value = truck.destination || "";
    if (timingEl) timingEl.value = truck.departure_time || "Today 18:00";
    if (routeEl) routeEl.value = truck.route || `${truck.current_location} → ${truck.destination}`;

    const weightEl = document.getElementById("llReqWeight");
    const avail = Number(truck.available_capacity_tonnes || 0);
    weightEl.max = String(avail);
    weightEl.value = String(Math.min(1.5, avail));
    document.getElementById("llReqNotes").value = "";

    document.getElementById("llReqVehicleSummary").innerHTML = `
        <strong>${escapeHtml(truck.company_name)}</strong> · <span class="mono">${escapeHtml(truck.truck_code)}</span> (${escapeHtml(truck.vehicle_type)})<br>
        Corridor: ${escapeHtml(truck.route)} · Departs: <strong>${escapeHtml(truck.departure_time || "Scheduled")}</strong> · Free Space: <strong class="mono">${avail}t</strong> · Rate: <span class="mono">${formatINR(truck.rate_per_ton)}/t</span>
    `;
    syncReqSpacePreview();
    document.getElementById("llRequestSpaceModal").classList.remove("hidden");
}

function syncReqSpacePreview() {
    const previewEl = document.getElementById("llReqConditionPreview");
    const truckId = Number(document.getElementById("llReqTruckId")?.value || 0);
    const truck = llSpaceCache.transporters.find((t) => Number(t.id) === truckId);
    const pickup = (document.getElementById("llReqPickupPlace")?.value || "").trim();
    const drop = (document.getElementById("llReqDropPlace")?.value || "").trim();
    const timing = (document.getElementById("llReqTiming")?.value || "").trim();
    const routeEl = document.getElementById("llReqRoute");
    if (routeEl && (pickup || drop)) {
        routeEl.value = `${pickup} → ${drop}`.trim();
    }
    if (!previewEl || !truck) return;

    const reqW = Number(document.getElementById("llReqWeight")?.value || 0);
    const avail = Number(truck.available_capacity_tonnes || 0);
    const hay = `${truck.route} ${truck.current_location} ${truck.destination}`.toLowerCase();
    const placeOk = Boolean(pickup && drop) && hay.includes(pickup.toLowerCase()) && hay.includes(drop.toLowerCase());
    const depLow = (truck.departure_time || "").toLowerCase();
    const timLow = timing.toLowerCase();
    const timingOk = !timLow || timLow.includes("flex") || !depLow || (depLow.includes("today") === timLow.includes("today")) || (!timLow.includes("today") && !timLow.includes("tomorrow"));
    const spaceOk = reqW > 0 && reqW <= avail;

    previewEl.innerHTML = `
        <strong>Match Preview Sent to Operator:</strong>
        <span>${placeOk ? "✓ Place aligned" : "⚠ Place to verify"}</span> ·
        <span>${timingOk ? "✓ Timing aligned" : "⚠ Timing to verify"}</span> ·
        <span>${spaceOk ? `✓ Space fits (${reqW}t ≤ ${avail}t)` : `⚠ Exceeds ${avail}t`}</span>
    `;
}

function closeLoadloopRequestModal() {
    const modal = document.getElementById("llRequestSpaceModal");
    if (modal) modal.classList.add("hidden");
}

async function submitLoadloopSpaceRequest(event) {
    event.preventDefault();
    const pickup_place = (document.getElementById("llReqPickupPlace")?.value || "").trim();
    const drop_place = (document.getElementById("llReqDropPlace")?.value || "").trim();
    const requested_timing = (document.getElementById("llReqTiming")?.value || "").trim();
    const payload = {
        truck_id: Number(document.getElementById("llReqTruckId").value),
        pickup_place,
        drop_place,
        requested_timing,
        requested_route: document.getElementById("llReqRoute").value.trim() || `${pickup_place} → ${drop_place}`,
        cargo_type: document.getElementById("llReqCargoType").value,
        cargo_weight_tonnes: Number(document.getElementById("llReqWeight").value),
        cargo_notes: document.getElementById("llReqNotes").value.trim(),
    };

    try {
        const res = await apiRequest("/api/loadloop/space/requests", {
            method: "POST",
            body: payload,
        });
        closeLoadloopRequestModal();
        showToast(`Space request #${res.request.id} sent to ${res.request.transporter_company} (${res.request.conditions?.matchLabel || "Pending"}).`);
        await loadLoadloopSpace({ skipPopupCheck: true });
    } catch (err) {
        showToast(err.message, true);
    }
}

function renderBusinessSpaceRequests() {
    const container = document.getElementById("llBusinessRequestsList");
    if (!container) return;

    const list = llSpaceCache.requests;
    if (!list.length) {
        container.innerHTML = renderEmptyState(
            "No cargo space requests sent yet",
            "Select an available transporter vehicle above and click Request Available Space."
        );
        return;
    }

    container.innerHTML = list
        .map((r) => {
            const badgeCls =
                r.status === "Accepted"
                    ? "badge-green"
                    : r.status === "Rejected"
                    ? "badge-danger"
                    : "badge-amber";
            const condHtml = renderSpaceConditionsGrid(r.conditions);
            const contactBlock =
                r.status === "Accepted"
                    ? `<div style="margin-top:8px; padding:9px 11px; border-radius:8px; background:#f0fdfa; border:1px solid #99f6e4; font-size:12.5px;">
                           <strong>Connection Confirmed — Shared Transporter Details:</strong><br>
                           Contact: <strong>${escapeHtml(r.transporter_contact_name)}</strong> (${escapeHtml(r.transporter_contact_email)})<br>
                           Verified Available Space: <strong class="mono">${escapeHtml(r.confirmed_available_tonnes ?? r.live_available_capacity_tonnes)}t</strong> · Est. Charge: <strong class="mono">${formatINR(r.agreed_estimated_charge)}</strong>
                           ${r.transporter_response_note ? `<br>Note: ${escapeHtml(r.transporter_response_note)}` : ""}
                       </div>`
                    : r.status === "Rejected" && r.transporter_response_note
                    ? `<p class="provider-meta" style="color:var(--accent-danger);">Transporter Note: ${escapeHtml(r.transporter_response_note)}</p>`
                    : `<p class="provider-meta">Awaiting transporter condition &amp; capacity verification...</p>`;

            return `
                <div class="list-item">
                    <div class="provider-head">
                        <div>
                            <h4>${escapeHtml(r.transporter_company)} · <span class="mono">${escapeHtml(r.vehicle_code)}</span></h4>
                            <p class="provider-meta">${escapeHtml(r.vehicle_type)} · Route: <strong>${escapeHtml(r.requested_route)}</strong> · Timing: <strong>${escapeHtml(r.requested_timing || "Scheduled")}</strong></p>
                        </div>
                        <span class="badge ${badgeCls}">${escapeHtml(r.status)}</span>
                    </div>
                    <p class="provider-meta">
                        Cargo: <strong>${escapeHtml(r.cargo_type)}</strong> (<span class="mono">${escapeHtml(r.cargo_weight_tonnes)}t</span>)
                        ${r.cargo_notes ? `· ${escapeHtml(r.cargo_notes)}` : ""}
                    </p>
                    ${condHtml}
                    ${contactBlock}
                </div>
            `;
        })
        .join("");
}

function renderTransporterSpaceRequests() {
    const container = document.getElementById("llTransporterRequestsList");
    if (!container) return;

    const list = llSpaceCache.requests;
    if (!list.length) {
        container.innerHTML = renderEmptyState(
            "No incoming space requests",
            "When a business clicks Request Available Space on one of your vehicles, you will receive an instant notification here."
        );
        return;
    }

    container.innerHTML = list
        .map((r) => {
            const badgeCls =
                r.status === "Accepted"
                    ? "badge-green"
                    : r.status === "Rejected"
                    ? "badge-danger"
                    : "badge-amber";
            const liveAvail = Number(r.live_available_capacity_tonnes || 0);
            const hasEnough = liveAvail >= Number(r.cargo_weight_tonnes || 0);
            const cond = r.conditions || {};
            const matchBadge = cond.allMatched
                ? `<span class="badge badge-teal">All Conditions Matched</span>`
                : `<span class="badge badge-amber">Review Conditions</span>`;

            const decisionControls =
                r.status === "Pending"
                    ? `<div style="margin-top:10px; padding:10px 12px; border:1px solid var(--border-hairline); border-radius:9px; background:var(--bg-surface-subtle);">
                           <label style="display:flex; align-items:flex-start; gap:8px; font-size:12.5px; font-weight:600; cursor:pointer; margin-bottom:8px;">
                               <input type="checkbox" id="llRespCapConfirm-${r.id}" style="width:auto; margin-top:2px;" ${hasEnough ? "" : "disabled"}>
                               <span>Confirm vehicle <span class="mono">${escapeHtml(r.vehicle_code)}</span> has sufficient capacity (${liveAvail}t free for ${escapeHtml(r.cargo_weight_tonnes)}t) and place/timing conditions match</span>
                           </label>
                           <div class="grid-form" style="gap:8px;">
                               <div class="field-group">
                                   <label for="llRespVerifiedCap-${r.id}">Verified Free Space (t)</label>
                                   <input type="number" id="llRespVerifiedCap-${r.id}" step="0.1" min="0" value="${liveAvail}">
                               </div>
                               <div class="field-group">
                                   <label for="llRespNote-${r.id}">Dispatch / Dock Note</label>
                                   <input type="text" id="llRespNote-${r.id}" placeholder="Loading window or bay confirmation">
                               </div>
                           </div>
                           <div class="item-actions" style="margin-top:10px;">
                               <button type="button" class="btn btn-primary btn-sm" onclick="respondSpaceRequest(${r.id}, 'Accepted')" ${hasEnough ? "" : "disabled"}>Accept</button>
                               <button type="button" class="btn btn-danger btn-sm" onclick="respondSpaceRequest(${r.id}, 'Rejected')">Reject</button>
                           </div>
                       </div>`
                    : `<p class="provider-meta" style="margin-top:6px;">
                           Capacity &amp; Conditions Confirmed: <strong>${r.capacity_confirmed ? "Yes" : "No"}</strong>
                           ${r.transporter_response_note ? `· Note: ${escapeHtml(r.transporter_response_note)}` : ""}
                       </p>`;

            return `
                <div class="list-item">
                    <div class="provider-head">
                        <div>
                            <h4>${escapeHtml(r.business_name)} <span style="font-weight:500; font-size:12.5px; color:var(--text-secondary);">(${escapeHtml(r.business_contact_name)})</span></h4>
                            <p class="provider-meta">
                                Route: <strong>${escapeHtml(r.requested_route)}</strong> · Timing: <strong>${escapeHtml(r.requested_timing || "Scheduled")}</strong> · Vehicle: <span class="mono">${escapeHtml(r.vehicle_code)}</span>
                            </p>
                        </div>
                        <div style="display:flex; gap:6px; flex-wrap:wrap; align-items:center;">
                            ${matchBadge}
                            <span class="badge ${badgeCls}">${escapeHtml(r.status)}</span>
                        </div>
                    </div>
                    <p class="provider-meta">
                        Cargo: <strong>${escapeHtml(r.cargo_type)}</strong> · Weight: <strong class="mono">${escapeHtml(r.cargo_weight_tonnes)}t</strong> · Live Free Capacity: <strong class="mono">${liveAvail}t</strong>
                        ${r.cargo_notes ? `<br>Details: ${escapeHtml(r.cargo_notes)}` : ""}
                    </p>
                    ${renderSpaceConditionsGrid(cond)}
                    ${decisionControls}
                </div>
            `;
        })
        .join("");
}

function renderConfirmedConnections(list, containerId, viewerRole) {
    const container = document.getElementById(containerId);
    if (!container) return;

    if (!list.length) {
        container.innerHTML = renderEmptyState(
            "No confirmed space connections yet",
            viewerRole === "operator"
                ? "Accept a business request after confirming capacity to establish a shared connection."
                : "Confirmed connections will appear here once a transporter accepts your request."
        );
        return;
    }

    container.innerHTML = list
        .map((c) => {
            const counterparty =
                viewerRole === "operator"
                    ? `<strong>Business Partner:</strong> ${escapeHtml(c.business_name)} (${escapeHtml(c.business_contact_name)} · ${escapeHtml(c.business_contact_email)})`
                    : `<strong>Transporter Partner:</strong> ${escapeHtml(c.transporter_company)} (${escapeHtml(c.transporter_contact_name)} · ${escapeHtml(c.transporter_contact_email)})`;

            return `
                <div class="match-card is-shared">
                    <div class="provider-head">
                        <div>
                            <h4>Connection #${c.id} · ${escapeHtml(c.requested_route)}</h4>
                            <span class="mono" style="font-size:11.5px; color:var(--text-muted);">Confirmed ${escapeHtml((c.responded_at || c.created_at).slice(0, 16))}</span>
                        </div>
                        <span class="badge badge-green">Confirmed Connection</span>
                    </div>
                    <p class="provider-meta" style="margin-top:6px;">${counterparty}</p>
                    <p class="provider-meta">
                        <strong>Vehicle:</strong> <span class="mono">${escapeHtml(c.vehicle_code)}</span> (${escapeHtml(c.vehicle_type)}) · Remaining Free: <span class="mono">${escapeHtml(c.live_available_capacity_tonnes)}t</span><br>
                        <strong>Agreed Cargo:</strong> ${escapeHtml(c.cargo_type)} (<span class="mono">${escapeHtml(c.cargo_weight_tonnes)}t</span>) · Est. Agreed Charge: <strong class="mono">${formatINR(c.agreed_estimated_charge)}</strong>
                        ${c.cargo_notes ? `<br><strong>Cargo Notes:</strong> ${escapeHtml(c.cargo_notes)}` : ""}
                        ${c.transporter_response_note ? `<br><strong>Transporter Note:</strong> ${escapeHtml(c.transporter_response_note)}` : ""}
                    </p>
                </div>
            `;
        })
        .join("");
}

function renderTransporterFleetVehicles() {
    const container = document.getElementById("llTransporterVehiclesList");
    if (!container) return;
    const list = llSpaceCache.myVehicles;
    if (!list.length) {
        container.innerHTML = renderEmptyState(
            "No vehicles published on this transporter account",
            "Use the form on the left to publish your truck and start receiving cargo space requests."
        );
        return;
    }
    container.innerHTML = list
        .map((v) => {
            const total = Math.max(0.1, Number(v.total_capacity_tonnes || 1));
            const avail = Number(v.available_capacity_tonnes || 0);
            const utilPct = Math.min(100, Math.round((Number(v.occupied_tonnes || 0) / total) * 100));
            return `
                <div class="list-item">
                    <div class="provider-head">
                        <div>
                            <h4>${escapeHtml(v.truck_code)} · ${escapeHtml(v.vehicle_type)}</h4>
                            <p class="provider-meta">${escapeHtml(v.route)} · Rate: <span class="mono">${formatINR(v.rate_per_ton)}/t</span></p>
                        </div>
                        <span class="badge ${avail > 0 ? "badge-teal" : "badge-neutral"}">${avail > 0 ? `${avail}t Free` : "Full"}</span>
                    </div>
                    <div class="capacity-meter">
                        <div class="capacity-meter-labels">
                            <span>Loaded: ${escapeHtml(v.occupied_tonnes)}t / ${escapeHtml(v.total_capacity_tonnes)}t</span>
                            <strong>${avail}t available</strong>
                        </div>
                        <div class="capacity-track"><div class="capacity-fill" style="width:${utilPct}%;"></div></div>
                    </div>
                </div>
            `;
        })
        .join("");
}

async function respondSpaceRequest(reqId, decision) {
    const confirmEl = document.getElementById(`llRespCapConfirm-${reqId}`);
    const capEl = document.getElementById(`llRespVerifiedCap-${reqId}`);
    const noteEl = document.getElementById(`llRespNote-${reqId}`);

    const capacity_confirmed = Boolean(confirmEl && confirmEl.checked);
    if (decision === "Accepted" && !capacity_confirmed) {
        showToast("Please check the capacity confirmation box before accepting.", true);
        if (confirmEl) confirmEl.focus();
        return;
    }

    try {
        await apiRequest(`/api/loadloop/space/requests/${reqId}/respond`, {
            method: "POST",
            body: {
                decision,
                capacity_confirmed,
                confirmed_available_tonnes: capEl && capEl.value !== "" ? Number(capEl.value) : null,
                transporter_response_note: noteEl ? noteEl.value.trim() : "",
            },
        });
        showToast(
            decision === "Accepted"
                ? "Request accepted! Connection confirmed and business details shared."
                : "Request rejected and business dashboard updated."
        );
        await loadLoadloopSpace({ skipPopupCheck: true });
    } catch (err) {
        showToast(err.message, true);
    }
}

async function submitTransporterSpaceVehicle(event) {
    event.preventDefault();
    try {
        const origin = document.getElementById("llVehOrigin").value.trim();
        const dest = document.getElementById("llVehDest").value.trim();
        const routeVal = document.getElementById("llVehRoute").value.trim() || `${origin} → ${dest}`;
        await apiRequest("/api/loadloop/space/vehicles", {
            method: "POST",
            body: {
                company_name: currentUser ? currentUser.business_name : "Transporter Fleet",
                truck_code: document.getElementById("llVehCode").value.trim(),
                vehicle_type: document.getElementById("llVehType").value,
                total_capacity_tonnes: Number(document.getElementById("llVehTotalCap").value),
                occupied_tonnes: Number(document.getElementById("llVehOccupied").value),
                current_location: origin,
                destination: dest,
                route: routeVal,
                rate_per_ton: Number(document.getElementById("llVehRate").value),
            },
        });
        document.getElementById("llAddVehicleForm").reset();
        showToast("Vehicle capacity published! Small businesses can now request space on it.");
        await loadLoadloopSpace({ skipPopupCheck: true });
    } catch (err) {
        showToast(err.message, true);
    }
}

function updateTransporterPopupLinkBar(req) {
    const bar = document.getElementById("llSpacePopupLinkBar");
    if (!bar) return;
    if (!req || !currentUser || currentUser.role !== "operator") {
        llLinkPopupRequest = null;
        bar.classList.add("hidden");
        return;
    }
    llLinkPopupRequest = req;
    const badge = document.getElementById("llPopupLinkMatchBadge");
    const meta = document.getElementById("llPopupLinkMeta");
    const title = document.getElementById("llPopupLinkTitle");
    const sub = document.getElementById("llPopupLinkSub");
    const cond = req.conditions || {};
    if (badge) {
        badge.textContent = cond.matchLabel || "Pending Review";
        badge.className = `badge ${cond.allMatched ? "badge-teal" : "badge-amber"}`;
    }
    if (meta) {
        meta.textContent = `${req.vehicle_code} · ${req.cargo_weight_tonnes}t`;
    }
    if (title) {
        title.textContent = `Space Request from ${req.business_name}`;
    }
    if (sub) {
        sub.textContent = `${req.requested_route} · Timing: ${req.requested_timing || req.departure_time || "Scheduled"} · Click to verify & accept`;
    }
    bar.classList.remove("hidden");
}

function hidePopupLinkBar() {
    const bar = document.getElementById("llSpacePopupLinkBar");
    if (bar) bar.classList.add("hidden");
}

function openPopupFromNotificationLink() {
    if (llLinkPopupRequest) {
        showTransporterSpacePopup(llLinkPopupRequest);
    } else {
        openTransporterSpaceInbox();
    }
}

function showTransporterSpacePopup(req) {
    llActivePopupRequest = req;
    llLinkPopupRequest = req;
    updateTransporterPopupLinkBar(req);
    const modal = document.getElementById("llSpacePopupModal");
    const body = document.getElementById("llPopupBody");
    const confirmBox = document.getElementById("llPopupCapacityConfirm");
    const confirmLabel = document.getElementById("llPopupCapacityLabel");
    const noteEl = document.getElementById("llPopupRespNote");
    if (!modal || !body) return;

    const liveAvail = Number(req.live_available_capacity_tonnes || 0);
    const cond = req.conditions || {};
    body.innerHTML = `
        <div class="rr-impact-box" style="margin:0 0 10px;">
            <div><strong>Business Name:</strong> ${escapeHtml(req.business_name)} (${escapeHtml(req.business_contact_name)})</div>
            <div><strong>Requested Route &amp; Place:</strong> ${escapeHtml(req.requested_route)}</div>
            <div><strong>Requested Timing:</strong> ${escapeHtml(req.requested_timing || "Scheduled")} (Truck departs: ${escapeHtml(req.departure_time || "Scheduled")})</div>
            <div><strong>Cargo Details:</strong> ${escapeHtml(req.cargo_type)} · <strong class="mono">${escapeHtml(req.cargo_weight_tonnes)}t</strong>${req.cargo_notes ? ` — ${escapeHtml(req.cargo_notes)}` : ""}</div>
            <div><strong>Vehicle Info:</strong> <span class="mono">${escapeHtml(req.vehicle_code)}</span> (${escapeHtml(req.vehicle_type)}) · Truck Route: ${escapeHtml(req.vehicle_route)} · Live Free Space: <strong class="mono">${liveAvail}t</strong></div>
        </div>
        <div style="display:flex; justify-content:space-between; align-items:center; gap:8px; margin-bottom:4px;">
            <strong style="font-size:12.5px;">Place, Timing &amp; Capacity Condition Match</strong>
            <span class="badge ${cond.allMatched ? "badge-green" : "badge-amber"}">${escapeHtml(cond.matchLabel || "Check Conditions")}</span>
        </div>
        ${renderSpaceConditionsGrid(cond)}
    `;
    if (confirmBox) confirmBox.checked = false;
    if (confirmLabel) {
        confirmLabel.textContent = `I confirm vehicle ${req.vehicle_code} has sufficient available cargo capacity (${liveAvail}t free for ${req.cargo_weight_tonnes}t) and place/timing conditions match.`;
    }
    if (noteEl) noteEl.value = "";
    modal.classList.remove("hidden");
}

function hideTransporterPopupUi() {
    const modal = document.getElementById("llSpacePopupModal");
    if (modal) modal.classList.add("hidden");
    llActivePopupRequest = null;
}

async function dismissTransporterPopup() {
    const req = llActivePopupRequest;
    hideTransporterPopupUi();
    if (req) {
        try {
            await apiRequest(`/api/loadloop/space/notifications/${req.id}/seen`, { method: "POST", body: {} });
        } catch (_) {
            // Ignore dismiss errors.
        }
    }
}

async function openTransporterSpaceInbox() {
    await dismissTransporterPopup();
    navigateToPage("loadloop");
    const spaceBtn = document.querySelector('[data-loop-tab="space"]');
    switchLoopTab("space", spaceBtn);
}

async function respondPopupSpaceRequest(decision) {
    const req = llActivePopupRequest;
    if (!req) return;
    const confirmBox = document.getElementById("llPopupCapacityConfirm");
    const noteEl = document.getElementById("llPopupRespNote");
    const capacity_confirmed = Boolean(confirmBox && confirmBox.checked);

    if (decision === "Accepted" && !capacity_confirmed) {
        showToast("Please confirm sufficient vehicle capacity before accepting.", true);
        if (confirmBox) confirmBox.focus();
        return;
    }

    try {
        await apiRequest(`/api/loadloop/space/requests/${req.id}/respond`, {
            method: "POST",
            body: {
                decision,
                capacity_confirmed,
                confirmed_available_tonnes: req.live_available_capacity_tonnes,
                transporter_response_note: noteEl ? noteEl.value.trim() : "",
            },
        });
        hideTransporterPopupUi();
        showToast(
            decision === "Accepted"
                ? `Accepted ${req.business_name}'s cargo request! Connection details shared.`
                : `Rejected ${req.business_name}'s request.`
        );
        await loadLoadloopSpace({ skipPopupCheck: false });
    } catch (err) {
        showToast(err.message, true);
    }
}
