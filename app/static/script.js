/* AutoApply · client-side logic (vanilla JS, no build step) */
"use strict";

const state = {
    userId: null,
    config: null,
    users: [],
    jobs: [],
    jobsTotal: 0,
    apps: [],
    appsLoaded: false,
    resumes: [],
    stats: null,
    view: "overview",
    excluded: [],
    sheetAppId: null,
    sheetOpener: null,
};

const VIEWS = {
    overview: "Overview",
    profile: "Profile",
    search: "Search preferences",
    jobs: "Jobs",
    queue: "Approval queue",
    pipeline: "Pipeline",
};

/* Application statuses (+ search-run statuses) → label + tone */
const STATUS = {
    discovered: ["Discovered", "neutral"],
    preparing: ["Preparing", "info"],
    answers_generated: ["Answers ready", "info"],
    ready_for_review: ["Ready for review", "warning"],
    submitted: ["Submitted", "accent"],
    interviewing: ["Interviewing", "teal"],
    offer: ["Offer", "success"],
    rejected: ["Rejected", "danger"],
    running: ["Running", "info"],
    completed: ["Completed", "success"],
    failed: ["Failed", "danger"],
    queued_for_approval: ["Awaiting approval", "warning"],
    approved: ["Approved", "info"],
    submitting: ["Submitting", "info"],
    skipped: ["Skipped", "neutral"],
    needs_answer: ["Needs your answer", "warning"],
};
const STATUS_OPTIONS = ["discovered", "answers_generated", "ready_for_review", "submitted", "interviewing", "offer", "rejected"];

const COLUMNS = [
    { id: "prepare", title: "To prepare", tone: "neutral", statuses: ["discovered", "preparing", "answers_generated"], empty: "Score a job to start" },
    { id: "queued", title: "Awaiting approval", tone: "warning", statuses: ["queued_for_approval", "approved", "submitting"], empty: "Find jobs fills the approval queue" },
    { id: "review", title: "Ready for review", tone: "warning", statuses: ["ready_for_review"], empty: "Dry-run forms land here" },
    { id: "submitted", title: "Submitted", tone: "accent", statuses: ["submitted"], empty: "Nothing submitted yet" },
    { id: "interviewing", title: "Interviewing", tone: "teal", statuses: ["interviewing"], empty: "No interviews yet" },
    { id: "closed", title: "Closed", tone: "success", statuses: ["offer", "rejected", "failed", "skipped", "needs_answer"], empty: "Offers, rejections and failures" },
];

/* Job sources come from /api/config (free public job-board APIs). Jobs added
   by link carry the ATS name or "link" as their source. */
const LINK_SOURCES = { link: "Your link", greenhouse: "Greenhouse", lever: "Lever", ashby: "Ashby", workable: "Workable" };
const sourceList = () => (state.config && state.config.sources) || [];
const sourceName = (id) => (sourceList().find((s) => s.id === id) || {}).name || LINK_SOURCES[id] || cap(id) || "—";
const prepareInfo = () => (state.config && state.config.engine) || { available: true, reason: "" };

/* ====================================================================
   Helpers
   ==================================================================== */
const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

async function api(path, options = {}) {
    const opts = { method: options.method || "GET", headers: {} };
    if (options.body !== undefined) {
        if (options.formData) {
            opts.body = options.body;
        } else {
            opts.headers["Content-Type"] = "application/json";
            opts.body = JSON.stringify(options.body);
        }
    }
    if (options.headers) Object.assign(opts.headers, options.headers);
    let res;
    try {
        res = await fetch(path, opts);
    } catch (_) {
        throw new Error("Can't reach the server. Is the app still running?");
    }
    let data = null;
    try { data = await res.json(); } catch (_) { /* non-JSON */ }
    if (!res.ok) {
        const detail = (data && data.detail) || ("HTTP " + res.status);
        throw new Error(typeof detail === "string" ? detail : JSON.stringify(detail));
    }
    return data;
}

function escapeHtml(str) {
    return String(str ?? "").replace(/[&<>"']/g, (c) => ({
        "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
    }[c]));
}

const icon = (name, cls = "") => `<svg class="icon ${cls}" aria-hidden="true"><use href="#i-${name}"/></svg>`;

const store = {
    get(key) { try { return localStorage.getItem(key); } catch (_) { return null; } },
    set(key, val) { try { if (val == null) localStorage.removeItem(key); else localStorage.setItem(key, val); } catch (_) { /* ignore */ } },
    sget(key) { try { return sessionStorage.getItem(key); } catch (_) { return null; } },
    sset(key, val) { try { sessionStorage.setItem(key, val); } catch (_) { /* ignore */ } },
};

/* Toasts (replace alert / inline notices) */
const TOAST_ICONS = { success: "check-circle", error: "alert-circle", warning: "alert", info: "info" };
function toast(msg, type = "info", ms = 6000) {
    const region = $("#noticeBox");
    const el = document.createElement("div");
    el.className = `toast ${type}`;
    el.setAttribute("role", type === "error" ? "alert" : "status");
    el.innerHTML = `${icon(TOAST_ICONS[type] || "info")}<div class="toast-msg">${escapeHtml(msg)}</div>
        <button class="btn ghost icon-btn" type="button" aria-label="Dismiss notification">${icon("x")}</button>`;
    const close = () => {
        if (el.classList.contains("leaving")) return;
        el.classList.add("leaving");
        setTimeout(() => el.remove(), 200);
    };
    el.querySelector("button").addEventListener("click", close);
    let timer = ms ? setTimeout(close, ms) : null;
    el.addEventListener("mouseenter", () => clearTimeout(timer));
    el.addEventListener("mouseleave", () => { if (ms) timer = setTimeout(close, 2500); });
    region.appendChild(el);
    while (region.children.length > 4) region.firstElementChild.remove();
}
const notice = toast; // backwards-compatible name

/* Run an async action with a busy/disabled button */
async function withBusy(btn, fn) {
    if (btn) { btn.setAttribute("aria-busy", "true"); btn.disabled = true; }
    try { return await fn(); }
    finally { if (btn && btn.isConnected) { btn.removeAttribute("aria-busy"); btn.disabled = false; } }
}

function fmtSalary(min, max, currency) {
    if (min == null && max == null) return "—";
    const cur = currency || "PHP";
    const sym = cur === "PHP" ? "₱" : (cur === "USD" ? "$" : cur + " ");
    const p = (v) => v == null ? "" : sym + Number(v).toLocaleString("en-US");
    if (min != null && max != null) return `${p(min)}–${p(max)}`;
    return p(min ?? max) + (min != null ? "+" : "");
}

/* Server timestamps are naive UTC; treat them as UTC. */
function parseDate(v) {
    if (!v) return null;
    let s = String(v);
    if (/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}/.test(s) && !/(Z|[+-]\d{2}:?\d{2})$/.test(s)) s += "Z";
    const d = new Date(s);
    return isNaN(d) ? null : d;
}
function fmtDate(v) {
    const d = parseDate(v);
    if (!d) return v ? String(v).slice(0, 10) : "—";
    return d.toLocaleDateString(undefined, { year: "numeric", month: "short", day: "numeric" });
}
function fmtDateTime(v) {
    const d = parseDate(v);
    if (!d) return "—";
    return d.toLocaleString(undefined, { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
}
function fmtRelative(v) {
    const d = parseDate(v);
    if (!d) return "";
    const s = Math.round((Date.now() - d.getTime()) / 1000);
    if (s < 45) return "just now";
    if (s < 3600) return `${Math.round(s / 60)}m ago`;
    if (s < 86400) return `${Math.round(s / 3600)}h ago`;
    if (s < 7 * 86400) return `${Math.round(s / 86400)}d ago`;
    return fmtDate(v);
}

function initials(name) {
    const parts = String(name || "").trim().split(/\s+/).filter(Boolean);
    if (!parts.length) return "?";
    return ((parts[0][0] || "") + (parts.length > 1 ? parts[parts.length - 1][0] : "")).toUpperCase();
}
function hueFor(str) {
    let h = 0;
    for (const ch of String(str || "")) h = (h * 31 + ch.charCodeAt(0)) % 360;
    return h;
}
function logoTile(company) {
    return `<span class="logo-tile" style="--h:${hueFor(company)}" aria-hidden="true">${escapeHtml(initials(company))}</span>`;
}
const cap = (s) => String(s || "").replace(/_/g, " ").replace(/^\w/, (c) => c.toUpperCase());

function parseList(v) {
    if (Array.isArray(v)) return v;
    if (!v) return [];
    try { const x = JSON.parse(v); return Array.isArray(x) ? x : []; } catch (_) { return []; }
}

function statusBadge(status) {
    const [label, tone] = STATUS[status] || [cap(status) || "—", "neutral"];
    return `<span class="badge dot tone-${tone}">${escapeHtml(label)}</span>`;
}

function scoreMeta(score) {
    if (score == null) return null;
    if (score >= 75) return { label: "Strong match", tone: "success" };
    if (score >= 60) return { label: "Good match", tone: "info" };
    if (score >= 40) return { label: "Partial match", tone: "warning" };
    return { label: "Weak match", tone: "danger" };
}
function scoreBar(score, withLabel = false) {
    const m = scoreMeta(score);
    if (!m) return '<span class="not-scored">Not scored</span>';
    const v = Math.max(0, Math.min(100, Math.round(score)));
    const bar = `<div class="score tone-${m.tone}" role="img" aria-label="Match score ${v}%, ${m.label}">
        <div class="score-bar"><span style="width:${v}%"></span></div><span class="score-val">${v}%</span></div>`;
    return withLabel ? `<div class="score-stack">${bar}<span class="score-label">${m.label}</span></div>` : bar;
}
function scoreBadge(score) {
    const m = scoreMeta(score);
    if (!m) return '<span class="badge tone-neutral">Unscored</span>';
    return `<span class="badge tone-${m.tone}">${Math.round(score)}%</span>`;
}
function scoreRing(score) {
    const m = scoreMeta(score) || { tone: "neutral", label: "Not scored" };
    const v = score == null ? 0 : Math.max(0, Math.min(100, Math.round(score)));
    const r = 30, c = 2 * Math.PI * r;
    return `<div class="ring tone-${m.tone}" role="img" aria-label="Match score ${score == null ? "not available" : v + "%"}">
        <svg viewBox="0 0 72 72" aria-hidden="true">
            <circle class="track" cx="36" cy="36" r="${r}" fill="none" stroke-width="7"/>
            <circle class="value" cx="36" cy="36" r="${r}" fill="none" stroke-width="7"
                stroke-dasharray="${c.toFixed(2)}" stroke-dashoffset="${(c * (1 - v / 100)).toFixed(2)}"/>
        </svg>
        <div class="ring-text">${score == null ? "—" : `<span>${v}<small>%</small></span>`}</div>
    </div>`;
}

function emptyState({ iconName = "inbox", title, text = "", action = "", compact = false }) {
    return `<div class="empty${compact ? " compact" : ""}">
        <div class="empty-icon">${icon(iconName)}</div>
        <p class="empty-title">${escapeHtml(title)}</p>
        ${text ? `<p class="empty-text">${text}</p>` : ""}
        ${action}
    </div>`;
}
function errorState(message, retryKey) {
    return `<div class="empty error compact" role="alert">
        <div class="empty-icon">${icon("alert-circle")}</div>
        <p class="empty-title">Something went wrong</p>
        <p class="empty-text">${escapeHtml(message)}</p>
        ${retryKey ? `<button class="btn secondary sm" type="button" data-retry="${retryKey}">${icon("refresh")}Try again</button>` : ""}
    </div>`;
}
const skeletonRows = (n = 3) => Array.from({ length: n }, () =>
    '<div class="skeleton-row"><span class="skeleton"></span><span class="skeleton"></span><span class="skeleton"></span></div>').join("");

async function requireUser() {
    if (state.userId) return state.userId;
    const users = await api("/api/users/");
    if (users.total > 0) {
        state.userId = users.items[0].id;
        state.users = users.items;
        return state.userId;
    }
    throw new Error("Create a profile first (Profile tab).");
}
async function requireUserOrToast() {
    try { return await requireUser(); }
    catch (_) {
        toast("Create a profile first. It takes a few seconds.", "warning");
        location.hash = "profile";
        return null;
    }
}

/* ====================================================================
   Theme (system → light → dark)
   ==================================================================== */
function themePref() {
    const t = store.get("aa-theme");
    return t === "light" || t === "dark" ? t : "system";
}
function applyTheme(pref) {
    const root = document.documentElement;
    if (pref === "light" || pref === "dark") root.setAttribute("data-theme", pref);
    else root.removeAttribute("data-theme");
    store.set("aa-theme", pref === "system" ? null : pref);
    const iconName = { system: "monitor", light: "sun", dark: "moon" }[pref];
    const next = { system: "light", light: "dark", dark: "system" }[pref];
    $$("[data-theme-toggle]").forEach((b) => {
        b.innerHTML = icon(iconName);
        b.setAttribute("aria-label", `Theme: ${pref}. Switch to ${next}`);
        b.title = `Theme: ${pref} (click for ${next})`;
    });
}
function cycleTheme() {
    applyTheme({ system: "light", light: "dark", dark: "system" }[themePref()]);
}

/* ====================================================================
   Routing
   ==================================================================== */
function showView(view, { focus = false } = {}) {
    if (!VIEWS[view]) view = "overview";
    state.view = view;
    $$(".view").forEach((s) => { s.hidden = s.dataset.view !== view; });
    $$("[data-nav]").forEach((a) => {
        if (a.dataset.nav === view) a.setAttribute("aria-current", "page");
        else a.removeAttribute("aria-current");
    });
    document.title = `${VIEWS[view]} · AutoApply`;
    window.scrollTo(0, 0);
    if (focus) { const h = $("#h-" + view); if (h) h.focus({ preventScroll: true }); }
    loadView(view);
}
function loadView(view) {
    if (view === "overview") loadStats();
    if (view === "profile") { refreshProfileDetails(); loadResumes(); }
    if (view === "search") loadSettings();
    if (view === "jobs") loadJobs();
    if (view === "queue") loadQueue();
    if (view === "pipeline") loadApps();
}
/* Kept for compatibility with the old tab API */
function showTab(tab) { location.hash = tab === "dashboard" ? "overview" : tab; }

/* ====================================================================
   Config / AI status
   ==================================================================== */
async function loadConfig() {
    state.config = await api("/api/config");
    const ai = state.config.ai || {};
    const banner = $("#aiBanner");
    if (!ai.enabled && store.sget("aa-ai-banner") !== "hidden") {
        banner.hidden = false;
        banner.innerHTML = `${icon("alert")}
            <div class="callout-body"><strong>AI is running in local fallback mode.</strong>
            No <code>OPENROUTER_API_KEY</code> is configured, so answers use truthful offline templates.
            Add a free key (see <code>API_KEYS.md</code>) and restart to enable AI answers and resume parsing.
            <a href="https://openrouter.ai/keys" target="_blank" rel="noopener">Get a free key</a></div>
            <button class="btn ghost icon-btn" type="button" data-dismiss-banner aria-label="Dismiss for this session">${icon("x")}</button>`;
    } else {
        banner.hidden = true;
    }
    const pill = $("#aiPill");
    pill.classList.toggle("on", !!ai.enabled);
    pill.classList.toggle("off", !ai.enabled);
    $("#aiFooterBadge").textContent = ai.enabled ? `AI · ${ai.model}` : "AI · local fallback";
    pill.title = ai.enabled ? `AI enabled (${ai.model})` : "No OpenRouter key: using offline fallback answers";

    // Search sources (chips; enabled ones selected) + credit line
    const all = sourceList().map((x) => x.id);
    const enabled = sourceList().filter((x) => x.enabled).map((x) => x.id);
    renderSourceChips($("#searchSources"), all, new Set(enabled.length ? enabled : all), "searchSource");
    $("#sourceCredits").innerHTML = sourceList().length
        ? `Listings come from the free public APIs of ${sourceList().map((x) => `<a href="${escapeHtml(x.homepage)}" target="_blank" rel="noopener">${escapeHtml(x.name)}</a>`).join(", ")}. Each listing links to the original post, where you apply.`
        : "";

    // Seed the settings form from global config
    const s = state.config;
    $("#sCountry").value = s.country || "Philippines";
    $("#sMinSalary").value = s.minimum_salary || 25000;
    $("#sDailyTarget").value = s.daily_target || 50;
    setSourcesSetting((s.enabled_sources || []).join(","));
    $("#sRemote").checked = !!s.allow_remote;
    $("#sFresh").checked = !!s.allow_fresh_graduate;
    setExcluded((s.excluded_categories || []).join(","));
}

function renderSourceChips(container, sources, selected, name) {
    container.innerHTML = sources.map((s) => `
        <label class="chip-toggle"><input type="checkbox" name="${name}" value="${escapeHtml(s)}" ${selected.has(s) ? "checked" : ""}>
        <span>${escapeHtml(sourceName(s))}</span></label>`).join("");
}

/* ====================================================================
   Overview
   ==================================================================== */
/* One definition of "submitted", used by every number on the page:
   the user pressed "Mark submitted" (backend sets submitted_at) or the
   application's current status is "submitted". Moving it on to
   interviewing/offer/rejected later keeps submitted_at, so it still counts. */
const isSubmitted = (a) => !!a.submitted_at || a.status === "submitted";
const plural = (n, word, many = word + "s") => `${n} ${n === 1 ? word : many}`;

/* Pipeline figures for the active profile, all derived from state.apps */
function pipelineSummary() {
    const apps = state.apps || [];
    const by = {};
    apps.forEach((a) => { by[a.status] = (by[a.status] || 0) + 1; });
    return {
        total: apps.length,
        by,
        submitted: apps.filter(isSubmitted).length,
        strong: apps.filter((a) => (a.compatibility_score ?? -1) >= 75).length,
        interviewsOffers: (by.interviewing || 0) + (by.offer || 0),
        offers: by.offer || 0,
    };
}

async function loadStats() {
    try {
        const [st] = await Promise.all([
            api("/api/stats"),
            // pipeline numbers come from the active profile's applications
            state.userId && !state.appsLoaded ? loadApps({ render: state.view === "pipeline" }) : Promise.resolve(),
        ]);
        state.stats = st;
        setNavCount("#navJobCount", st.jobs.active);
        renderOverviewPipeline();

        // Recent searches
        const rs = $("#recentSearches");
        if (!(st.recent_searches || []).length) {
            rs.innerHTML = emptyState({ iconName: "search", title: "No searches yet", text: "Run your first discovery from the Jobs page.", compact: true,
                action: `<a class="btn secondary sm" href="#jobs">${icon("search")}Search jobs</a>` });
        } else {
            rs.innerHTML = "<ul class='list'>" + st.recent_searches.slice(0, 5).map((r) => `
                <li class="list-item">
                    <span class="logo-tile" style="--h:250" aria-hidden="true">${icon("search")}</span>
                    <div class="list-main">
                        <div class="list-title">${escapeHtml(r.query || "—")}</div>
                        <div class="list-sub">${escapeHtml((r.sources || []).join(", "))} · ${r.found ?? 0} found${r.started_at ? " · " + fmtRelative(r.started_at) : ""}</div>
                    </div>
                    <div class="list-side">${statusBadge(r.status)}</div>
                </li>`).join("") + "</ul>";
        }

        // Recent jobs
        const rj = $("#recentJobs");
        if (!(st.recent_jobs || []).length) {
            rj.innerHTML = emptyState({ iconName: "briefcase", title: "No jobs yet", text: "Discovered listings will show up here.", compact: true });
        } else {
            rj.innerHTML = "<ul class='list'>" + st.recent_jobs.slice(0, 5).map((j) => `
                <li class="list-item">
                    ${logoTile(j.company)}
                    <div class="list-main">
                        <div class="list-title">${escapeHtml(j.title)}</div>
                        <div class="list-sub">${escapeHtml(j.company)} · ${escapeHtml(j.location || "Remote")}</div>
                    </div>
                    <div class="list-side">${j.is_filtered_out
                        ? `<span class="badge tone-danger" title="${escapeHtml(j.filter_reason || "")}">Filtered</span>`
                        : `<span class="text-sm num">${fmtSalary(j.salary_min, j.salary_max)}</span>`}</div>
                </li>`).join("") + "</ul>";
        }
    } catch (e) {
        $("#statsGrid").innerHTML = `<div class="card" style="grid-column:1/-1">${errorState("Could not load stats: " + e.message, "overview")}</div>`;
        toast("Could not load stats: " + e.message, "error");
    }
}

/* KPI tiles + funnel + checklist. Re-run whenever stats or applications change
   so the three can never disagree. */
function renderOverviewPipeline() {
    const st = state.stats;
    if (!st) return;
    const p = pipelineSummary();
    const kpis = [
        { label: "Active jobs", value: st.jobs.active, meta: `${st.jobs.filtered} filtered out of ${st.jobs.total}`, icon: "briefcase", tone: "accent" },
        { label: "Strong matches", value: p.strong, meta: "Applications scored 75% or higher", icon: "target", tone: "success" },
        { label: "Applications", value: p.total, meta: `${p.submitted} submitted`, icon: "send", tone: "info" },
        { label: "Interviews & offers", value: p.interviewsOffers, meta: plural(p.offers, "offer"), icon: "sparkles", tone: "teal" },
    ];
    $("#statsGrid").innerHTML = kpis.map((k) => `
        <div class="kpi">
            <div class="kpi-label"><span class="kpi-icon tone-${k.tone}">${icon(k.icon)}</span>${k.label}</div>
            <div class="kpi-value">${Number(k.value || 0).toLocaleString()}</div>
            <div class="kpi-meta">${escapeHtml(k.meta)}</div>
        </div>`).join("");
    renderFunnel(p);
    renderChecklist(st, p);
}

function renderFunnel(p) {
    const box = $("#funnel");
    const by = p.by;
    const total = p.total;
    if (!total) {
        box.innerHTML = emptyState({ iconName: "kanban", title: "No applications yet",
            text: "Score a job to add it to your pipeline. Each stage will be counted here.", compact: true,
            action: `<a class="btn secondary sm" href="#jobs">${icon("briefcase")}Browse jobs</a>` });
        return;
    }
    const stages = STATUS_OPTIONS.slice();
    Object.keys(by).forEach((k) => { if (!stages.includes(k)) stages.push(k); });
    const max = Math.max(1, ...stages.map((s) => by[s] || 0));
    box.innerHTML = `<div class="funnel">${stages.map((s) => {
        const [label, tone] = STATUS[s] || [cap(s), "neutral"];
        const n = by[s] || 0;
        return `<div class="funnel-row tone-${tone}" title="${escapeHtml(label)}: ${n}">
            <span class="funnel-name">${escapeHtml(label)}</span>
            <div class="funnel-track"><div class="funnel-fill" style="width:${n ? Math.max(3, (n / max) * 100) : 0}%"></div></div>
            <span class="funnel-val">${n}</span></div>`;
    }).join("")}</div>
    <div class="funnel-foot"><span>By current stage · ${plural(total, "application")}</span><span>${p.submitted} submitted so far · ${plural(p.strong, "strong match", "strong matches")}</span></div>`;
}

function renderChecklist(st, p) {
    const steps = [
        { title: "Create your profile", sub: "Name, email and location", done: (st.users || 0) > 0, href: "#profile" },
        { title: "Upload your resume", sub: "PDF or DOCX, then extract and verify", done: (st.resumes || 0) > 0, href: "#profile" },
        { title: "Review search preferences", sub: "Salary, sources and exclusions", done: store.get("aa-settings-saved") === "1", href: "#search" },
        { title: "Run a job search", sub: "Discover listings across boards", done: (st.recent_searches || []).length > 0, href: "#jobs" },
        { title: "Score a job into your pipeline", sub: "See how well you match", done: p.total > 0, href: "#jobs" },
        { title: "Submit your first application", sub: "Review it, submit it, then mark it submitted", done: p.submitted > 0, href: "#pipeline" },
    ];
    const done = steps.filter((s) => s.done).length;
    $("#checklistProgress").textContent = `${done} of ${steps.length} done`;
    $("#checklist").innerHTML = `<div class="progress" role="progressbar" aria-label="Setup progress" aria-valuemin="0" aria-valuemax="${steps.length}" aria-valuenow="${done}"><span style="width:${(done / steps.length) * 100}%"></span></div>
        <ol class="checklist">${steps.map((s) => `
            <li class="${s.done ? "done" : ""}"><a class="check-item" href="${s.href}">
                <span class="check-mark">${icon("check")}</span>
                <span class="check-title">${s.title}<span class="check-sub">${s.done ? "Done" : s.sub}</span></span>
                <span class="sr-only">${s.done ? "(completed)" : "(to do)"}</span>
                ${icon("chevron")}
            </a></li>`).join("")}</ol>`;
}

function setNavCount(sel, n) {
    const el = $(sel);
    if (!el) return;
    el.textContent = n;
    el.hidden = !n;
}

/* ====================================================================
   Profile
   ==================================================================== */
async function loadUsers() {
    const data = await api("/api/users/");
    state.users = data.items || [];
    const saved = store.get("aa-user");
    if (!state.userId && saved && state.users.some((u) => u.id === saved)) state.userId = saved;
    if (state.userId && !state.users.some((u) => u.id === state.userId)) state.userId = null;
    if (!state.userId && state.users.length > 0) state.userId = state.users[0].id;
    const sel = $("#userSelect");
    sel.innerHTML = state.users.length
        ? state.users.map((u) => `<option value="${escapeHtml(u.id)}" ${u.id === state.userId ? "selected" : ""}>${escapeHtml(u.name)} (${escapeHtml(u.email)})</option>`).join("")
        : '<option value="">No profiles yet</option>';
    sel.disabled = !state.users.length;
    $("#btnUseUser").disabled = !state.users.length;
    updateProfileChip();
    refreshProfileDetails();
}

function activeUser() { return state.users.find((u) => u.id === state.userId) || null; }

function updateProfileChip() {
    const u = activeUser();
    $("#profileChipAvatar").textContent = u ? initials(u.name) : "?";
    $("#profileChipName").textContent = u ? u.name : "No profile";
    $("#profileChipSub").textContent = u ? u.email : "Create one to start";
    const top = $("#topbarAvatar");
    top.textContent = u ? initials(u.name) : "?";
    top.setAttribute("aria-label", u ? `Profile: ${u.name}` : "Create a profile");
}

async function refreshProfileDetails() {
    const box = $("#profileDetails");
    if (!state.userId) {
        box.innerHTML = emptyState({ iconName: "user", title: "No profile yet",
            text: "Create a profile below. It's used to fill application forms and personalise answers.", compact: true });
        return;
    }
    try {
        state.userObj = await api(`/api/users/${state.userId}`);
        renderProfileHero();
    } catch (e) {
        box.innerHTML = errorState("Could not load the profile: " + e.message, "profile");
    }
}

function renderProfileHero() {
    const box = $("#profileDetails");
    const u = state.userObj;
    if (!u || u.id !== state.userId) return;
    {
        const appsN = state.appsLoaded ? state.apps.length : "—";
        const submitted = state.appsLoaded ? state.apps.filter(isSubmitted).length : "—";
        box.innerHTML = `<div class="profile-hero">
            <span class="avatar lg" aria-hidden="true">${escapeHtml(initials(u.name))}</span>
            <div class="profile-hero-main">
                <p class="overline">Active profile</p>
                <h2>${escapeHtml(u.name)} ${u.is_fresh_graduate ? '<span class="badge tone-info">Fresh graduate</span>' : '<span class="badge tone-success">Experienced</span>'}</h2>
                <div class="meta-row">
                    <span>${icon("send")}${escapeHtml(u.email)}</span>
                    ${u.phone ? `<span>${icon("info")}${escapeHtml(u.phone)}</span>` : ""}
                    ${u.location ? `<span>${icon("pin")}${escapeHtml(u.location)}</span>` : ""}
                    <span>${icon("clock")}Joined ${fmtDate(u.created_at)}</span>
                </div>
            </div>
            <div class="profile-stats">
                <div><strong>${state.resumes.length}</strong><span>Resumes</span></div>
                <div><strong>${appsN}</strong><span>Applications</span></div>
                <div><strong>${submitted}</strong><span>Submitted</span></div>
            </div>
        </div>`;
    }
}

async function createProfile(e) {
    e.preventDefault();
    const body = {
        name: $("#pName").value.trim(),
        email: $("#pEmail").value.trim(),
        phone: $("#pPhone").value.trim() || null,
        location: $("#pLocation").value.trim() || null,
        is_fresh_graduate: $("#pFresh").checked,
    };
    await withBusy(e.submitter || $("#profileForm [type=submit]"), async () => {
        try {
            const user = await api("/api/users/", { method: "POST", body });
            $("#profileForm").reset();
            toast("Profile created. Next, upload your resume.", "success");
            await setActiveUser(user.id, { quiet: true });
        } catch (err) {
            toast(err.message, "error");
        }
    });
}

async function setActiveUser(id, { quiet = false } = {}) {
    state.userId = id;
    store.set("aa-user", id);
    state.appsLoaded = false;
    state.resumes = [];
    $("#resumeDetail").hidden = true;
    await loadUsers().catch(() => {});
    if (!quiet) toast("Active profile changed.", "info", 3500);
    loadSettings({ force: true }); loadResumes(); loadApps(); loadStats();
    if (state.view === "jobs") loadJobs();
}

/* ---------- Resume ---------- */
async function loadResumes() {
    const list = $("#resumeList");
    if (!state.userId) {
        state.resumes = [];
        list.innerHTML = emptyState({ iconName: "file", title: "No profile selected", text: "Create a profile to upload a resume.", compact: true });
        return;
    }
    if (!list.children.length) list.innerHTML = skeletonRows(2);
    try {
        const data = await api(`/api/resumes/user/${state.userId}`);
        state.resumes = data.items || [];
        renderProfileHero();
        if (data.total === 0) {
            list.innerHTML = emptyState({ iconName: "file", title: "No resumes yet", text: "Upload a PDF or DOCX above to get started.", compact: true });
            return;
        }
        list.innerHTML = data.items.map((r) => {
            const ver = r.is_verified === "verified" ? '<span class="badge dot tone-success">Verified</span>'
                : r.is_verified === "rejected" ? '<span class="badge dot tone-danger">Rejected</span>'
                : '<span class="badge dot tone-warning">Pending review</span>';
            const type = String(r.file_type || "").toLowerCase();
            return `<div class="resume-row">
                <span class="file-icon ${type === "docx" ? "docx" : ""}" aria-hidden="true">${escapeHtml(type.toUpperCase() || "FILE")}</span>
                <div class="list-main">
                    <div class="list-title">${escapeHtml(r.filename)}</div>
                    <div class="list-sub">Uploaded ${fmtDate(r.created_at)}</div>
                </div>
                ${ver}
                <div class="resume-actions">
                    <button class="btn ghost sm" type="button" data-resume-extract="${r.id}">${icon("scan")}Extract</button>
                    <button class="btn ghost sm" type="button" data-resume-view="${r.id}">${icon("eye")}View</button>
                    <button class="btn success-ghost sm" type="button" data-resume-verify="${r.id}:verified">${icon("check")}Verify</button>
                    <button class="btn danger-ghost sm" type="button" data-resume-verify="${r.id}:rejected">${icon("ban")}Reject</button>
                </div>
            </div>`;
        }).join("");
    } catch (e) {
        list.innerHTML = errorState(e.message, "resumes");
    }
}

async function uploadResume(e) {
    e.preventDefault();
    const uid = await requireUserOrToast();
    if (!uid) return;
    const fileInput = $("#resumeFile");
    if (!fileInput.files.length) { toast("Choose a file first.", "warning"); return; }
    const fd = new FormData();
    fd.append("file", fileInput.files[0]);
    await withBusy(e.submitter || $("#resumeForm [type=submit]"), async () => {
        try {
            await api(`/api/resumes/upload/${uid}`, { method: "POST", body: fd, formData: true });
            toast("Resume uploaded. Click Extract to pull out your details.", "success");
            fileInput.value = "";
            updateDropzoneLabel();
            await loadResumes();
            refreshProfileDetails();
            loadStats();
        } catch (err) { toast("Upload failed: " + err.message, "error"); }
    });
}

function updateDropzoneLabel() {
    const f = $("#resumeFile").files[0];
    $("#dropzoneLabel").textContent = f ? `${f.name} · ${(f.size / 1024).toFixed(0)} KB` : "Choose a file or drag it here";
}

async function extractResume(id, btn) {
    await withBusy(btn, async () => {
        try {
            const res = await api(`/api/resumes/${id}/extract`, { method: "POST" });
            const box = $("#resumeDetail");
            box.hidden = false;
            const skills = Array.isArray(res.skills) ? res.skills : [];
            const blocks = [
                sectionList("Education", res.education), sectionList("Experience", res.experience),
                sectionList("Certifications", res.certifications), sectionList("Projects", res.projects),
                sectionList("Languages", res.languages),
            ].filter(Boolean).join("");
            box.innerHTML = `<div class="card-head"><div><h2 class="card-title">Extracted information</h2>
                <p class="card-sub">Check these details, then press Verify on the resume.</p></div>
                <button class="btn ghost icon-btn" type="button" data-close-detail aria-label="Close">${icon("x")}</button></div>
                <div class="card-body"><div class="detail-grid">
                ${skills.length ? `<div class="detail-block full"><h3>Skills</h3><div class="skill-list">${skills.slice(0, 40).map((s) => `<span class="skill">${escapeHtml(s)}</span>`).join("")}</div></div>` : ""}
                ${blocks}
                ${!skills.length && !blocks ? `<div class="detail-block full">${emptyState({ iconName: "scan", title: "Nothing recognised", text: "No sections were found in this file. Try View to see the raw text.", compact: true })}</div>` : ""}
                </div></div>`;
            box.scrollIntoView({ behavior: "smooth", block: "nearest" });
            toast("Resume extracted. Review it, then verify.", "success");
            await loadResumes();
        } catch (e) { toast("Extract failed: " + e.message, "error"); }
    });
}

function sectionList(title, list) {
    const items = Array.isArray(list) ? list : [];
    if (items.length === 0) return "";
    return `<div class="detail-block"><h3>${escapeHtml(title)}</h3><ul>${items.slice(0, 12).map((s) => `<li>${escapeHtml(s)}</li>`).join("")}</ul></div>`;
}

async function viewResume(id, btn) {
    await withBusy(btn, async () => {
        try {
            const r = await api(`/api/resumes/${id}`);
            const box = $("#resumeDetail");
            box.hidden = false;
            box.innerHTML = `<div class="card-head"><div><h2 class="card-title">${icon("file")}${escapeHtml(r.filename)}</h2>
                <p class="card-sub">Raw text extracted from the file</p></div>
                <button class="btn ghost icon-btn" type="button" data-close-detail aria-label="Close">${icon("x")}</button></div>
                <div class="card-body">${r.raw_text
                    ? `<pre class="code-block">${escapeHtml(r.raw_text.slice(0, 4000))}</pre>`
                    : emptyState({ iconName: "scan", title: "No extracted text yet", text: "Run Extract on this resume first.", compact: true })}</div>`;
            box.scrollIntoView({ behavior: "smooth", block: "nearest" });
        } catch (e) { toast(e.message, "error"); }
    });
}

async function verifyResume(id, verdict, btn) {
    await withBusy(btn, async () => {
        try {
            await api(`/api/resumes/${id}/verify`, {
                method: "POST",
                body: { is_verified: verdict, verification_notes: "Verified via dashboard" },
            });
            toast(`Resume marked ${verdict}.`, verdict === "verified" ? "success" : "info");
            await loadResumes();
        } catch (e) { toast(e.message, "error"); }
    });
}

/* ====================================================================
   Search preferences
   ==================================================================== */
function setSourcesSetting(csv) {
    const all = sourceList().map((x) => x.id);
    // Older profiles may still have "indeed,jobstreet,kalibrr" saved: ignore unknown ids
    let selected = String(csv || "").split(",").map((x) => x.trim()).filter((x) => all.includes(x));
    if (!selected.length) selected = sourceList().filter((x) => x.enabled).map((x) => x.id);
    $("#sSources").value = selected.join(",");
    renderSourceChips($("#sSourcesChips"), all, new Set(selected), "settingSource");
    // The search bar starts from the same selection
    renderSourceChips($("#searchSources"), all, new Set(selected), "searchSource");
}
function syncSourcesSetting() {
    $("#sSources").value = $$('#sSourcesChips input:checked').map((i) => i.value).join(",");
}

function setExcluded(csv) {
    state.excluded = String(csv || "").split(",").map((s) => s.trim()).filter(Boolean);
    renderTags();
}
function renderTags() {
    $("#sExcluded").value = state.excluded.join(",");
    const wrap = $("#sExcludedTags");
    $$(".tag", wrap).forEach((t) => t.remove());
    const input = $("#sExcludedInput");
    state.excluded.forEach((tag, i) => {
        const el = document.createElement("span");
        el.className = "tag";
        el.innerHTML = `${escapeHtml(tag)}<button type="button" data-remove-tag="${i}" aria-label="Remove ${escapeHtml(tag)}">${icon("x")}</button>`;
        wrap.insertBefore(el, input);
    });
}
function addTagsFromInput() {
    const input = $("#sExcludedInput");
    const parts = input.value.split(",").map((s) => s.trim()).filter(Boolean);
    let changed = false;
    parts.forEach((p) => {
        if (!state.excluded.some((x) => x.toLowerCase() === p.toLowerCase())) { state.excluded.push(p); changed = true; }
    });
    input.value = "";
    if (changed) { renderTags(); markSettingsDirty(); }
}
function markSettingsDirty() {
    const el = $("#settingsState");
    el.textContent = "Unsaved changes";
    el.classList.add("dirty");
}

async function loadSettings({ force = false } = {}) {
    if (!state.userId) return;
    const isDirty = () => $("#settingsState").classList.contains("dirty");
    if (!force && isDirty()) return; // never clobber unsaved edits
    try {
        const s = await api(`/api/settings/${state.userId}`);
        if (!force && isDirty()) return; // user started editing while we were loading
        $("#sCountry").value = s.target_countries || "Philippines";
        $("#sMinSalary").value = s.minimum_salary ?? 25000;
        $("#sDailyTarget").value = s.daily_application_target ?? 50;
        setSourcesSetting(s.enabled_sources || "");
        $("#sRemote").checked = !!s.allow_remote;
        $("#sFresh").checked = !!s.allow_fresh_graduate;
        setExcluded(s.excluded_job_categories || "");
        setModeFields(s);
        const el = $("#settingsState");
        el.textContent = "Changes apply to the active profile.";
        el.classList.remove("dirty");
    } catch (_) { /* server creates defaults; form already seeded from config */ }
}

function setModeFields(s) {
    const mode = s.apply_mode === "auto" ? "auto" : "approve";
    $$('input[name="applyMode"]').forEach((r) => { r.checked = r.value === mode; });
    $("#sMaxRun").value = s.max_per_run ?? 5;
    $("#sMaxDay").value = s.max_per_day ?? 15;
    $("#sInterval").value = s.auto_interval_hours ?? 6;
    $("#sKeywords").value = s.search_keywords || "";
    $("#sNotice").value = s.notice_period || "";
    $("#sJobSites").checked = !!s.allow_job_sites;
    $("#autoWarning").hidden = mode !== "auto";
}

async function saveSettings(e) {
    e.preventDefault();
    addTagsFromInput();
    syncSourcesSetting();
    const uid = await requireUserOrToast();
    if (!uid) return;
    const body = {
        target_countries: $("#sCountry").value.trim(),
        minimum_salary: parseInt($("#sMinSalary").value, 10),
        daily_application_target: parseInt($("#sDailyTarget").value, 10),
        enabled_sources: $("#sSources").value.trim(),
        allow_remote: $("#sRemote").checked,
        allow_fresh_graduate: $("#sFresh").checked,
        excluded_job_categories: $("#sExcluded").value.trim(),
        apply_mode: ($('input[name="applyMode"]:checked') || {}).value || "approve",
        max_per_run: parseInt($("#sMaxRun").value, 10),
        max_per_day: parseInt($("#sMaxDay").value, 10),
        auto_interval_hours: parseInt($("#sInterval").value, 10),
        search_keywords: $("#sKeywords").value.trim(),
        notice_period: $("#sNotice").value.trim(),
        allow_job_sites: $("#sJobSites").checked,
    };
    if (Number.isNaN(body.minimum_salary) || Number.isNaN(body.daily_application_target)) {
        toast("Minimum salary and daily target must be numbers.", "warning");
        return;
    }
    if ([body.max_per_run, body.max_per_day, body.auto_interval_hours].some((n) => Number.isNaN(n) || n < 1)) {
        toast("The limits and the interval must be numbers of 1 or more.", "warning");
        return;
    }
    if (body.apply_mode === "auto" && !window.confirm("Fully automatic mode submits real applications in your name, up to " + body.max_per_run + " per run and " + body.max_per_day + " per day, with no review. Turn it on?")) return;
    await withBusy(e.submitter || $("#settingsForm [type=submit]"), async () => {
        try {
            await api(`/api/settings/${uid}`, { method: "PUT", body });
            store.set("aa-settings-saved", "1");
            const el = $("#settingsState");
            el.textContent = `Saved ${new Date().toLocaleTimeString(undefined, { hour: "numeric", minute: "2-digit" })}`;
            el.classList.remove("dirty");
            toast("Settings saved.", "success");
            refreshQueueBanner();
        } catch (err) { toast("Could not save settings: " + err.message, "error"); }
    });
}

/* ====================================================================
   Approval queue
   ==================================================================== */
state.queue = { items: [], autopilot: null };

function fmtWhen(iso) { return iso ? fmtRelative(iso) : "not yet"; }

async function loadQueue() {
    const body = $("#queueBody");
    if (!state.userId) {
        body.innerHTML = `<div class="card">${emptyState({ iconName: "user", title: "Create a profile first", text: "The queue is filled from your profile and résumé.",
            action: `<a class="btn primary sm" href="#profile">${icon("user")}Open profile</a>` })}</div>`;
        return;
    }
    try {
        const data = await api(`/api/queue?user_id=${encodeURIComponent(state.userId)}`);
        state.queue = data;
        setNavCount("#navQueueCount", data.total);
        $("#queueCount").textContent = data.total;
        renderQueueMode();
        renderQueue();
    } catch (e) {
        body.innerHTML = `<div class="card">${errorState(e.message, "queue")}</div>`;
    }
}

function renderQueueMode() {
    const ap = state.queue.autopilot || {};
    const box = $("#queueMode");
    const pause = $("#btnPause");
    pause.textContent = ap.paused ? "Resume" : "Pause";
    pause.setAttribute("aria-pressed", ap.paused ? "true" : "false");
    pause.classList.toggle("danger-ghost", !ap.paused);
    box.hidden = false;
    const auto = ap.mode === "auto";
    box.className = "callout" + (auto || ap.paused ? " warning" : "");
    const next = ap.paused ? "Paused: nothing runs." : `Next scheduled run: ${ap.next_run_at ? fmtWhen(ap.next_run_at) : "soon"}.`;
    box.innerHTML = `${icon(auto ? "alert" : "info")}<div class="callout-body"><strong>${auto ? "Auto mode" : "Approve mode"}.</strong>
        ${auto ? "The scheduler applies by itself; jobs it sent are in the Pipeline." : "Nothing is submitted until you approve a job here."}
        Today ${ap.submitted_today || 0} of ${ap.max_per_day || "?"} sent. ${next}
        ${ap.running ? "<strong>A run is in progress.</strong>" : ""}</div>`;
    $("#queueSub").textContent = auto
        ? "Auto mode is on, so jobs are applied to without review. Jobs you see here are ones waiting for a manual go-ahead."
        : "Jobs that fit your profile wait here. Nothing is sent until you approve it.";
}

async function refreshQueueBanner() {
    if (!state.userId) return;
    try { const data = await api(`/api/queue?user_id=${encodeURIComponent(state.userId)}`); state.queue = data; setNavCount("#navQueueCount", data.total); if (state.view === "queue") { renderQueueMode(); } } catch (_) { /* ignore */ }
}

function queueCard(it) {
    const reasons = (it.reasons || []).slice(0, 6).map((r) => `<li>${escapeHtml(r)}</li>`).join("");
    const missing = (it.missing || []).slice(0, 6).map((m) => `<span class="skill">${escapeHtml(m)}</span>`).join("");
    const answers = Object.entries(it.answers || {}).map(([q, a]) => `<div class="qa"><dt>${escapeHtml(q)}</dt><dd>${escapeHtml(a)}</dd></div>`).join("");
    return `<article class="card queue-card" data-queue-card="${it.id}">
        <div class="card-body">
            <div class="queue-head">
                <div>
                    <h2 class="queue-title">${escapeHtml(it.title)}</h2>
                    <div class="app-card-company"><span>${escapeHtml(it.company)}</span>${it.location ? `<span class="muted"> · ${escapeHtml(it.location)}</span>` : ""}
                        <span class="muted"> · ${escapeHtml(sourceName(it.source))}</span></div>
                </div>
                ${scoreRing(it.score)}
            </div>
            ${reasons ? `<h4>Why it fits</h4><ul class="queue-reasons">${reasons}</ul>` : ""}
            ${missing ? `<h4>Missing</h4><div class="skill-list">${missing}</div>` : ""}
            <details class="queue-drafts">
                <summary>Draft cover letter and answers</summary>
                <p class="muted text-sm">Drafts built only from your profile. The engine writes its own fact-checked cover letter when it applies; answers it can't give it will skip rather than guess.</p>
                ${it.cover_letter ? `<h4>Cover letter</h4><pre class="queue-letter">${escapeHtml(it.cover_letter)}</pre>` : ""}
                ${answers ? `<h4>Answers</h4><dl class="qa-list">${answers}</dl>` : ""}
            </details>
            <div class="queue-preview" id="preview-${it.id}">${it.has_preview ? `<img alt="Dry-run preview of the form" loading="lazy" src="/api/queue/${it.id}/preview.png?t=${Date.now()}">` : ""}</div>
        </div>
        <div class="card-foot queue-actions">
            <button class="btn primary" type="button" data-q-act="approve" data-id="${it.id}">${icon("send")}Approve &amp; apply</button>
            <button class="btn secondary" type="button" data-q-act="preview" data-id="${it.id}" ${prepareInfo().available ? "" : "disabled"}>${icon("play")}Preview (dry run)</button>
            <button class="btn ghost" type="button" data-q-act="skip" data-id="${it.id}">${icon("x")}Skip</button>
            ${it.url ? `<a class="btn ghost" href="${escapeHtml(it.url)}" target="_blank" rel="noopener">${icon("external")}Open posting</a>` : ""}
        </div>
    </article>`;
}

function renderQueue() {
    const body = $("#queueBody");
    const items = state.queue.items || [];
    if (!items.length) {
        body.innerHTML = `<div class="card">${emptyState({ iconName: "check-circle", title: "The queue is empty",
            text: "Press Find jobs to look for jobs that fit you. They will wait here for your go-ahead; nothing is sent on its own in approve mode.",
            action: `<button class="btn primary sm" type="button" data-q-act="find">${icon("search")}Find jobs</button>` })}</div>`;
        return;
    }
    body.innerHTML = items.map(queueCard).join("");
}

async function findJobs(btn) {
    const uid = await requireUserOrToast();
    if (!uid) return;
    await withBusy(btn, async () => {
        try {
            toast("Looking for jobs. The engine only lists them; nothing is sent.", "info", 6000);
            const r = await api(`/api/queue/scan?user_id=${encodeURIComponent(uid)}`, { method: "POST" });
            toast(r.queued ? `${plural(r.queued, "job")} added to the queue.` : "No new jobs that fit right now.", r.queued ? "success" : "info");
            await loadQueue();
        } catch (e) { toast(e.message, "error"); }
    });
}

async function queueAct(act, id, btn) {
    if (act === "approve" && !window.confirm("Approve this job? The engine will apply to it now.")) return;
    await withBusy(btn, async () => {
        try {
            if (act === "preview") toast("Running a dry run. It fills the form and stops before Submit. This can take a minute.", "info", 8000);
            const res = await api(`/api/queue/${id}/${act}`, { method: "POST" });
            if (act === "preview") {
                const tone = res.status === "dry-run" ? "success" : res.status === "unavailable" ? "warning" : "warning";
                toast(res.message || `Preview: ${res.status}`, tone, 12000);
                const holder = $(`#preview-${id}`);
                if (holder && res.screenshot) holder.innerHTML = `<img alt="Dry-run preview of the form" src="/api/queue/${id}/preview.png?t=${Date.now()}">`;
                return;
            }
            toast(res.message || (act === "skip" ? "Skipped." : "Done."), "success", 8000);
            await loadQueue();
            loadApps({ render: state.view === "pipeline" });
            loadStats();
        } catch (e) { toast(e.message, "error"); }
    });
}

async function togglePause(btn) {
    const uid = await requireUserOrToast();
    if (!uid) return;
    const paused = !(state.queue.autopilot && state.queue.autopilot.paused);
    await withBusy(btn, async () => {
        try {
            await api(`/api/autopilot/pause?user_id=${encodeURIComponent(uid)}`, { method: "POST", body: { paused } });
            toast(paused ? "Paused. Any run in progress was stopped and nothing will start." : "Resumed.", paused ? "warning" : "success");
            await loadQueue();
        } catch (e) { toast(e.message, "error"); }
    });
}

/* ====================================================================
   Jobs & search
   ==================================================================== */
async function loadJobs() {
    const body = $("#jobsBody");
    if (!state.jobs.length) body.innerHTML = skeletonRows(4);
    try {
        const [data] = await Promise.all([
            api("/api/search/jobs?limit=100"),
            state.userId ? loadApps({ render: state.view === "pipeline" }) : Promise.resolve(),
        ]);
        state.jobs = data.items || [];
        state.jobsTotal = data.total;
        setNavCount("#navJobCount", data.total);
        renderJobs();
    } catch (e) {
        body.innerHTML = errorState("Could not load jobs: " + e.message, "jobs");
        toast("Could not load jobs: " + e.message, "error");
    }
}

function renderJobs() {
    const body = $("#jobsBody");
    $("#jobCount").textContent = state.jobsTotal;
    if (!state.jobs.length) {
        body.innerHTML = emptyState({ iconName: "briefcase", title: "No jobs yet",
            text: "Run a search above. Listings that pass your filters will appear here." });
        return;
    }
    const q = $("#jobFilter").value.trim().toLowerCase();
    const remoteOnly = $("#remoteOnly").checked;
    const byJob = new Map(state.apps.map((a) => [a.job_id, a]));
    const rows = state.jobs.filter((j) => {
        if (remoteOnly && !j.is_remote) return false;
        if (!q) return true;
        return [j.title, j.company, j.location, j.source].some((v) => String(v || "").toLowerCase().includes(q));
    });
    if (!rows.length) {
        body.innerHTML = emptyState({ iconName: "search", title: "No matching listings", text: "Try a different filter.", compact: true });
        return;
    }
    body.innerHTML = rows.map((j) => {
        const app = byJob.get(j.id);
        const desc = (j.description || "").trim();
        return `<div class="job-row" role="listitem">
            <div class="job-main">
                ${logoTile(j.company)}
                <div class="job-text">
                    <h3 class="job-title">${escapeHtml(j.title)}</h3>
                    <div class="job-meta">
                        <span>${escapeHtml(j.company)}</span>
                        <span>${icon("pin")}${escapeHtml(j.location || "Remote")}</span>
                        ${j.is_remote ? '<span class="badge tone-teal">Remote</span>' : ""}
                        ${j.experience_level ? `<span class="badge tone-neutral">${escapeHtml(j.experience_level)}</span>` : ""}
                    </div>
                    ${desc ? `<p class="job-desc">${escapeHtml(desc.slice(0, 160))}</p>` : ""}
                </div>
            </div>
            <div class="job-salary">${fmtSalary(j.salary_min, j.salary_max, j.salary_currency)}${j.salary_min != null || j.salary_max != null ? `<small>per month${j.salary_currency && j.salary_currency !== "PHP" ? " (approx.)" : ""}</small>` : ""}</div>
            <div class="job-source">${j.source_url
                ? `<a class="badge square tone-neutral source-link" href="${escapeHtml(j.source_url)}" target="_blank" rel="noopener" title="Original listing on ${escapeHtml(sourceName(j.source))}">via ${escapeHtml(sourceName(j.source))}</a>`
                : `<span class="badge square tone-neutral">${escapeHtml(sourceName(j.source))}</span>`}</div>
            <div class="job-match">${app ? scoreBar(app.compatibility_score, true) : '<span class="not-scored">Not scored yet</span>'}</div>
            <div class="job-actions">
                ${app
                    ? `<button class="btn secondary sm" type="button" data-open-app="${app.id}">${icon("kanban")}View</button>
                       <button class="btn ghost sm icon-btn" type="button" data-score="${j.id}" aria-label="Re-score ${escapeHtml(j.title)}" title="Re-score">${icon("refresh")}</button>`
                    : `<button class="btn primary sm" type="button" data-score="${j.id}">${icon("target")}Score &amp; add</button>`}
                ${j.source_url ? `<a class="btn ghost sm icon-btn" href="${escapeHtml(j.source_url)}" target="_blank" rel="noopener" aria-label="Open the original listing on ${escapeHtml(sourceName(j.source))} (new tab)" title="Open listing">${icon("external")}</a>` : ""}
            </div>
        </div>`;
    }).join("");
}

async function runSearch(e) {
    e.preventDefault();
    const uid = await requireUserOrToast();
    if (!uid) return;
    const query = $("#searchQuery").value.trim();
    const sources = $$('#searchSources input:checked').map((i) => i.value);
    if (!sources.length) { toast("Select at least one source to search.", "warning"); return; }
    const statusEl = $("#searchStatus");
    statusEl.innerHTML = `<div class="search-progress"><span>Searching ${sources.length} source${sources.length === 1 ? "" : "s"} for “${escapeHtml(query)}”…</span><div class="bar"></div></div>`;
    await withBusy($("#searchBtn"), async () => {
        try {
            const params = new URLSearchParams({ user_id: uid, query, location: "Philippines" });
            sources.forEach((s) => params.append("sources", s));
            const res = await api("/api/search/jobs?" + params.toString(), { method: "POST" });
            const kept = res.jobs_kept ?? (res.total - res.jobs_filtered);
            toast(`Search complete: ${res.total} found, ${kept} match your filters (${res.jobs_created} new).`, res.errors && res.errors.length ? "warning" : "success", 8000);
            const perSource = Object.entries(res.per_source || {}).map(([id, v]) => v.error
                ? `<span class="badge tone-danger" title="${escapeHtml(v.error)}">${escapeHtml(sourceName(id))}: failed</span>`
                : `<span class="badge tone-neutral" title="${v.cached ? "Served from cache (no new request)" : "Fresh results"}">${escapeHtml(sourceName(id))}: ${v.found}${v.cached ? " · cached" : ""}</span>`).join("");
            const reasons = Object.entries(res.filter_reasons || {}).sort((a, b) => b[1] - a[1])
                .map(([r, n]) => `${n} × ${escapeHtml(r)}`).join("; ");
            statusEl.innerHTML = `<div class="search-summary">${icon("check-circle")}<span><strong>${res.total}</strong> found · <strong>${kept}</strong> match your filters</span>
                <span class="badge tone-success">${res.jobs_created} new</span>
                <span class="badge tone-neutral">${res.jobs_duplicates} already seen</span>
                <span class="badge tone-danger" ${reasons ? `title="${reasons}"` : ""}>${res.jobs_filtered} filtered out</span>
                ${perSource}</div>
                ${reasons ? `<p class="text-xs muted">Filtered: ${reasons}</p>` : ""}
                ${(res.errors || []).map((er) => `<div class="callout warning">${icon("alert")}<div class="callout-body">${escapeHtml(er.message)}</div></div>`).join("")}`;
            loadStats();
            await loadJobs();
        } catch (err) {
            statusEl.innerHTML = `<div class="callout error">${icon("alert-circle")}<div class="callout-body"><strong>Search failed.</strong> ${escapeHtml(err.message)}</div></div>`;
        }
    });
}

async function addJobByLink(e) {
    e.preventDefault();
    const body = {
        url: $("#linkUrl").value.trim(),
        title: $("#linkTitle").value.trim() || null,
        company: $("#linkCompany").value.trim() || null,
        location: $("#linkLocation").value.trim() || null,
    };
    await withBusy($("#addLinkBtn"), async () => {
        try {
            const res = await api("/api/jobs/from-link", { method: "POST", body });
            toast(res.created
                ? `Added “${res.title}” at ${res.company}.${res.ats ? ` It's a ${res.ats} form, so Prepare can fill it in for you.` : ""}`
                : `“${res.title}” is already in your list.`, "success", 9000);
            $("#addLinkForm").reset();
            await loadJobs();
        } catch (err) {
            toast(err.message, "warning", 10000);
            if (!body.title) $("#linkTitle").focus();
        }
    });
}

async function scoreJob(jobId, btn) {
    const uid = await requireUserOrToast();
    if (!uid) return;
    await withBusy(btn, async () => {
        try {
            const res = await api(`/api/matching/score/${uid}/${jobId}`, { method: "POST" });
            const m = scoreMeta(res.score);
            toast(`Scored ${Math.round(res.score)}% (${m ? m.label.toLowerCase() : res.decision}). ${res.explanation} Added to your pipeline.`, "success", 9000);
            await loadApps({ render: false });
            renderJobs();
            loadStats();
        } catch (e) { toast("Scoring failed: " + e.message, "error"); }
    });
}

/* ====================================================================
   Pipeline
   ==================================================================== */
async function loadApps({ render = true } = {}) {
    const board = $("#appsBody");
    if (!state.userId) {
        state.apps = [];
        if (render) board.innerHTML = `<div class="card" style="grid-column:1/-1">${emptyState({ iconName: "user", title: "No profile yet",
            text: "Create a profile, then score jobs to build your pipeline.",
            action: `<a class="btn primary sm" href="#profile">${icon("plus")}Create profile</a>` })}</div>`;
        return;
    }
    if (render && !state.appsLoaded) board.innerHTML = COLUMNS.map((c) => `<div class="column"><div class="column-head"><h2>${c.title}</h2></div><div class="column-body"><div class="skeleton skeleton-card"></div></div></div>`).join("");
    try {
        const data = await api(`/api/applications/user/${state.userId}?limit=100`);
        state.apps = data.items || [];
        state.appsLoaded = true;
        $("#appCount").textContent = data.total;
        setNavCount("#navAppCount", data.total);
        renderProfileHero();
        renderOverviewPipeline();
        if (render) renderBoard();
        if (state.sheetAppId) openSheet(state.sheetAppId); // refetch answers + activity for the open sheet
    } catch (e) {
        if (render) board.innerHTML = `<div class="card" style="grid-column:1/-1">${errorState(e.message, "pipeline")}</div>`;
        toast(e.message, "error");
    }
}

function nextAction(a) {
    if (a.status === "discovered" || a.status === "preparing") return { act: "generate", label: "Generate answers", icon: "sparkles" };
    if (a.status === "answers_generated") return { act: "prepare", label: "Check form (dry run)", icon: "play" };
    if (a.status === "ready_for_review") return { act: "submit", label: "Apply now", icon: "send" };
    if (a.status === "queued_for_approval") return { act: "queue", label: "Review", icon: "check-circle" };
    return null;
}

function renderBoard() {
    const board = $("#appsBody");
    if (!state.apps.length) {
        board.innerHTML = `<div class="card" style="grid-column:1/-1">${emptyState({ iconName: "kanban", title: "Your pipeline is empty",
            text: "Score a job on the Jobs page and it will appear here, ready for answers and review.",
            action: `<a class="btn primary sm" href="#jobs">${icon("briefcase")}Browse jobs</a>` })}</div>`;
        return;
    }
    const known = new Set(COLUMNS.flatMap((c) => c.statuses));
    board.innerHTML = COLUMNS.map((col) => {
        const items = state.apps
            .filter((a) => col.statuses.includes(a.status) || (col.id === "prepare" && !known.has(a.status)))
            .sort((x, y) => (y.compatibility_score ?? -1) - (x.compatibility_score ?? -1));
        return `<section class="column" aria-label="${col.title}">
            <div class="column-head tone-${col.tone}"><span class="column-dot" aria-hidden="true"></span><h2>${col.title}</h2><span class="count">${items.length}</span></div>
            <div class="column-body">${items.length ? items.map(appCard).join("") : `<div class="column-empty">${col.empty}</div>`}</div>
        </section>`;
    }).join("");
}

function appCard(a) {
    const next = nextAction(a);
    return `<article class="app-card" data-app-card="${a.id}">
        <button class="app-card-title" type="button" data-open-app="${a.id}">${escapeHtml(a.job_title)}</button>
        <div class="app-card-company"><span>${escapeHtml(a.company)}</span>${a.is_remote ? '<span class="badge tone-teal">Remote</span>' : ""}</div>
        ${scoreBar(a.compatibility_score)}
        <div class="app-card-foot">
            ${statusBadge(a.status)}
            ${next ? (() => {
                const blocked = next.act === "prepare" && !prepareInfo().available;
                return `<button class="btn secondary sm" type="button" data-act="${next.act}" data-id="${a.id}" ${blocked ? `disabled title="${escapeHtml(prepareInfo().reason)}"` : ""}>${icon(next.icon)}${next.label}</button>`;
            })() : ""}
        </div>
    </article>`;
}

async function generateAnswers(appId, btn) {
    await withBusy(btn, async () => {
        try {
            const res = await api(`/api/applications/${appId}/generate-answers`, { method: "POST" });
            toast(res.ai_enabled ? "AI answers generated. Review them before you submit." : res.hint + " These are offline fallback answers.", res.ai_enabled ? "success" : "warning", 10000);
            await loadApps({ render: state.view === "pipeline" });
            if (state.view === "jobs") renderJobs();
            renderAnswers(res.answers, appId);
        } catch (e) { toast("Generation failed: " + e.message, "error"); }
    });
}

async function prepareApp(appId, btn) {
    await withBusy(btn, async () => {
        try {
            toast("Checking the form with a dry run. Nothing will be sent. This can take a minute.", "info", 8000);
            const res = await api(`/api/applications/${appId}/prepare`, { method: "POST" });
            const tone = { ready_for_review: "success", unavailable: "warning", error: "error" }[res.status] || "warning";
            toast(res.message || `Dry run result: ${res.status}`, tone, 16000);
            await loadApps({ render: state.view === "pipeline" });
        } catch (e) { toast("Prepare failed: " + e.message, "error"); }
    });
}

async function submitApp(appId, btn, { manual = false } = {}) {
    if (!manual && !window.confirm("Apply to this job now? The engine will submit a real application.")) return;
    await withBusy(btn, async () => {
        try {
            const res = await api(`/api/applications/${appId}/submit${manual ? "?manual=true" : ""}`, { method: "POST" });
            const ok = res.status === "submitted";
            toast(manual ? "Recorded as submitted. Good luck!" : (res.message || (ok ? "Submitted." : "Not submitted.")), ok ? "success" : "warning", ok ? 6000 : 14000);
            await loadApps({ render: state.view === "pipeline" });
            loadStats();
        } catch (e) { toast(e.message, "error"); }
    });
}

async function updateStatus(appId, status, control) {
    if (!status) return;
    if (control) control.disabled = true;
    try {
        await api(`/api/applications/${appId}`, { method: "PATCH", body: { status } });
        toast(`Status set to “${(STATUS[status] || [cap(status)])[0]}”.`, "success", 4000);
        await loadApps({ render: state.view === "pipeline" });
        loadStats();
    } catch (e) { toast(e.message, "error"); }
    finally { if (control && control.isConnected) control.disabled = false; }
}

async function showAnswers(appId) {
    await openSheet(appId);
    const sec = $("#sheetAnswers");
    if (sec) sec.scrollIntoView({ block: "start" });
}

/* Called after generation: open/refresh the sheet with the fresh answers */
function renderAnswers(answers, appId) {
    if (appId) {
        state.sheetAnswers = { appId, answers };
        openSheet(appId).then(() => { const s = $("#sheetAnswers"); if (s) s.scrollIntoView({ block: "start", behavior: "smooth" }); });
    }
}

/* ---------- Detail sheet ---------- */
async function openSheet(appId, opener) {
    const sheet = $("#appSheet");
    const wasOpen = !sheet.hidden;
    state.sheetAppId = appId;
    if (!wasOpen) {
        state.sheetOpener = opener || document.activeElement;
        $("#sheetBackdrop").hidden = false;
        sheet.hidden = false;
        document.body.style.overflow = "hidden";
        $("#answersContent").innerHTML = `<div class="sheet-section"><div class="skeleton-lines"><span></span><span></span><span></span></div></div>`;
        $("#sheetClose").focus();
    }
    const a = state.apps.find((x) => x.id === appId);
    $("#sheetTitle").textContent = a ? a.job_title : "Application";
    $("#sheetCompany").textContent = a ? a.company : "";
    try {
        const [detail, history] = await Promise.all([
            api(`/api/applications/${appId}`),
            api(`/api/applications/${appId}/status`).catch(() => ({ events: [] })),
        ]);
        state.sheetDetail = { appId, detail, history };
        renderSheetFromState();
    } catch (e) {
        $("#answersContent").innerHTML = `<div class="sheet-section">${errorState(e.message)}</div>`;
    }
}

function renderSheetFromState() {
    const id = state.sheetAppId;
    if (!id || $("#appSheet").hidden) return;
    const a = state.apps.find((x) => x.id === id);
    const d = state.sheetDetail && state.sheetDetail.appId === id ? state.sheetDetail : { detail: {}, history: { events: [] } };
    if (!a) return;
    $("#sheetTitle").textContent = a.job_title;
    $("#sheetCompany").textContent = a.company;

    let answers = null;
    if (state.sheetAnswers && state.sheetAnswers.appId === id) answers = state.sheetAnswers.answers;
    else if (d.detail.generated_answers) { try { answers = JSON.parse(d.detail.generated_answers); } catch (_) { answers = null; } }

    const m = scoreMeta(a.compatibility_score);
    const matching = parseList(a.matching_skills);
    const missing = parseList(a.missing_skills);
    const events = (d.history && d.history.events) || [];
    const evTone = { answers_generated: "info", prepared: "warning", queued: "warning", approved: "info", submitting: "info", previewed: "info",
                     preview_failed: "danger", apply_failed: "danger", submit_unconfirmed: "danger", needs_answer: "warning", skipped: "neutral",
                     blocked: "danger", submitted: "accent" };
    const focused = document.activeElement;
    const refocus = focused && $("#appSheet").contains(focused)
        ? (focused.dataset.act ? `[data-act="${focused.dataset.act}"]` : focused.id ? "#" + focused.id : null)
        : null;

    $("#answersContent").innerHTML = `
        <div class="sheet-section">
            <div class="match-summary">
                ${scoreRing(a.compatibility_score)}
                <div>${m ? `<span class="badge tone-${m.tone}">${m.label}</span>` : ""} ${statusBadge(a.status)}
                    <p>${escapeHtml(a.matching_explanation || "No explanation available.")}</p></div>
            </div>
            ${matching.length || missing.length ? `<div class="skills-grid">
                <div><h4>Matching skills (${matching.length})</h4><div class="skill-list">${matching.map((s) => `<span class="skill tone-success">${icon("check")}${escapeHtml(s)}</span>`).join("") || '<span class="muted text-sm">None found</span>'}</div></div>
                <div><h4>Missing skills (${missing.length})</h4><div class="skill-list">${missing.map((s) => `<span class="skill">${escapeHtml(s)}</span>`).join("") || '<span class="muted text-sm">None</span>'}</div></div>
            </div>` : ""}
        </div>
        <div class="sheet-section">
            <h3>Actions</h3>
            <div class="action-grid">
                <button class="btn ${a.status === "discovered" ? "primary" : "secondary"}" type="button" data-act="generate" data-id="${a.id}">${icon("sparkles")}<span>${a.has_answers ? "Regenerate" : "Generate"} answers</span></button>
                <button class="btn ${a.status === "answers_generated" ? "primary" : "secondary"}" type="button" data-act="prepare" data-id="${a.id}" ${prepareInfo().available ? "" : "disabled"}>${icon("play")}<span>Check form (dry run)</span></button>
                <button class="btn ${a.status === "ready_for_review" ? "primary" : "secondary"}" type="button" data-act="submit" data-id="${a.id}" ${a.status === "submitted" || !a.job_url ? "disabled" : ""}>${icon("send")}<span>Apply now</span></button>
                <button class="btn ghost" type="button" data-act="manual" data-id="${a.id}" ${a.status === "submitted" ? "disabled" : ""}>${icon("check")}<span>I applied myself</span></button>
            </div>
            ${prepareInfo().available
                ? `<p class="action-note">${icon("info")}<span><strong>Check form</strong> runs the engine in a hidden browser: it fills the form and stops before Submit, so nothing is sent. <strong>Apply now</strong> asks the engine to submit it for real; it counts as submitted only when the site confirms it on screen.</span></p>`
                : `<div class="callout warning">${icon("alert")}<div class="callout-body"><strong>The apply engine can't run here.</strong> ${escapeHtml(prepareInfo().reason)}</div></div>`}
            <div class="status-row">
                <label for="sheetStatus">Status</label>
                <select id="sheetStatus" data-status="${a.id}">
                    ${STATUS_OPTIONS.concat(STATUS_OPTIONS.includes(a.status) ? [] : [a.status]).map((s) => `<option value="${s}" ${s === a.status ? "selected" : ""}>${escapeHtml((STATUS[s] || [cap(s)])[0])}</option>`).join("")}
                </select>
                ${a.job_url ? `<a class="btn ghost sm" href="${escapeHtml(a.job_url)}" target="_blank" rel="noopener">${icon("external")}Open posting</a>` : ""}
            </div>
        </div>
        <div class="sheet-section">
            <h3>Details</h3>
            <dl class="facts">
                <div><dt>Location</dt><dd>${escapeHtml(a.location || "Not stated")}</dd></div>
                <div><dt>Salary</dt><dd class="num">${fmtSalary(a.salary_min, a.salary_max, a.salary_currency)}${a.salary_min || a.salary_max ? " / month" : ""}</dd></div>
                <div><dt>Source</dt><dd>${a.job_url ? `<a href="${escapeHtml(a.job_url)}" target="_blank" rel="noopener">${escapeHtml(sourceName(a.source))}</a>` : escapeHtml(sourceName(a.source))}</dd></div>
                <div><dt>Application form</dt><dd>${a.ats ? escapeHtml(a.ats) + " (auto-fill)" : "Job-board listing"}</dd></div>
                <div><dt>Added</dt><dd>${fmtDateTime(a.created_at)}</dd></div>
                <div><dt>Submitted</dt><dd>${a.submitted_at ? fmtDateTime(a.submitted_at) : "Not yet"}</dd></div>
            </dl>
        </div>
        <div class="sheet-section" id="sheetAnswers">
            <h3>Generated answers ${answers && Object.keys(answers).length ? `<span class="count">${Object.keys(answers).length}</span>` : ""}</h3>
            ${answers && Object.keys(answers).length
                ? Object.entries(answers).map(([q, ans], i) => `
                    <div class="answer-item">
                        <p class="q"><span>${escapeHtml(q)}</span><button class="btn ghost icon-btn" type="button" data-copy="${i}" aria-label="Copy answer">${icon("copy")}</button></p>
                        <p class="a">${escapeHtml(ans)}</p>
                    </div>`).join("")
                : emptyState({ iconName: "sparkles", title: "No answers yet", text: "Generate answers above. They're drafted from your real profile and resume only.", compact: true })}
        </div>
        <div class="sheet-section">
            <h3>Activity</h3>
            <ol class="timeline">
                <li class="tone-neutral">Added to pipeline (scored ${a.compatibility_score != null ? Math.round(a.compatibility_score) + "%" : "—"})<time>${fmtDateTime(a.created_at)}</time></li>
                ${events.map((ev) => `<li class="tone-${evTone[ev.event_type] || "neutral"}">${escapeHtml(ev.description || cap(ev.event_type))}<time>${fmtDateTime(ev.created_at)}</time></li>`).join("")}
            </ol>
        </div>`;
    state.sheetAnswerList = answers ? Object.values(answers) : [];
    if (refocus) { const el = $(refocus, $("#appSheet")); if (el && !el.disabled) el.focus({ preventScroll: true }); else $("#sheetClose").focus({ preventScroll: true }); }
}

function closeSheet() {
    const sheet = $("#appSheet");
    if (sheet.hidden) return;
    sheet.hidden = true;
    $("#sheetBackdrop").hidden = true;
    document.body.style.overflow = "";
    state.sheetAppId = null;
    state.sheetAnswers = null;
    const back = state.sheetOpener;
    state.sheetOpener = null;
    if (back && back.isConnected && typeof back.focus === "function") back.focus();
}

function trapFocus(e) {
    const sheet = $("#appSheet");
    if (sheet.hidden || e.key !== "Tab") return;
    const f = $$('button:not([disabled]), a[href], select:not([disabled]), input:not([disabled]), [tabindex]:not([tabindex="-1"])', sheet)
        .filter((el) => el.offsetParent !== null);
    if (!f.length) return;
    const first = f[0], last = f[f.length - 1];
    if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
    else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
    else if (!sheet.contains(document.activeElement)) { e.preventDefault(); first.focus(); }
}

/* ====================================================================
   Boot & event wiring
   ==================================================================== */
document.addEventListener("DOMContentLoaded", async () => {
    applyTheme(themePref());
    $$("[data-theme-toggle]").forEach((b) => b.addEventListener("click", cycleTheme));

    // Routing
    window.addEventListener("hashchange", () => showView(location.hash.slice(1), { focus: true }));

    // Forms
    $("#profileForm").addEventListener("submit", createProfile);
    $("#btnUseUser").addEventListener("click", () => {
        const sel = $("#userSelect");
        if (sel.value) setActiveUser(sel.value);
    });
    $("#resumeForm").addEventListener("submit", uploadResume);
    $("#settingsForm").addEventListener("submit", saveSettings);
    $("#searchForm").addEventListener("submit", runSearch);
    $("#addLinkForm").addEventListener("submit", addJobByLink);

    // Settings: dirty state, source chips, tag input
    $("#settingsForm").addEventListener("input", markSettingsDirty);
    $("#settingsForm").addEventListener("change", (e) => { if (e.target.name === "settingSource") syncSourcesSetting(); markSettingsDirty(); });
    const tagInput = $("#sExcludedInput");
    tagInput.addEventListener("keydown", (e) => {
        if (e.key === "Enter" || e.key === ",") { e.preventDefault(); addTagsFromInput(); }
        else if (e.key === "Backspace" && !tagInput.value && state.excluded.length) { state.excluded.pop(); renderTags(); markSettingsDirty(); }
    });
    tagInput.addEventListener("blur", addTagsFromInput);
    $("#sExcludedTags").addEventListener("click", (e) => { if (e.target === e.currentTarget) tagInput.focus(); });

    // Approval queue and mode
    $("#btnFindJobs").addEventListener("click", (e) => findJobs(e.currentTarget));
    $("#btnPause").addEventListener("click", (e) => togglePause(e.currentTarget));
    $$('input[name="applyMode"]').forEach((r) => r.addEventListener("change", () => { $("#autoWarning").hidden = ($('input[name="applyMode"]:checked') || {}).value !== "auto"; }));

    // Jobs filter
    $("#jobFilter").addEventListener("input", renderJobs);
    $("#remoteOnly").addEventListener("change", renderJobs);

    // Dropzone
    const dz = $("#dropzone");
    $("#resumeFile").addEventListener("change", updateDropzoneLabel);
    ["dragenter", "dragover"].forEach((ev) => dz.addEventListener(ev, (e) => { e.preventDefault(); dz.classList.add("drag"); }));
    ["dragleave", "drop"].forEach((ev) => dz.addEventListener(ev, () => dz.classList.remove("drag")));
    dz.addEventListener("drop", (e) => {
        e.preventDefault();
        if (e.dataTransfer && e.dataTransfer.files.length) { $("#resumeFile").files = e.dataTransfer.files; updateDropzoneLabel(); }
    });

    // Sheet
    $("#sheetClose").addEventListener("click", closeSheet);
    $("#sheetBackdrop").addEventListener("click", closeSheet);
    document.addEventListener("keydown", (e) => {
        if (e.key === "Escape" && !$("#appSheet").hidden) { e.preventDefault(); closeSheet(); }
        trapFocus(e);
    });

    // Delegated clicks for dynamically rendered content
    document.addEventListener("click", (e) => {
        const t = e.target.closest("button, a, [data-app-card]");
        if (!t) return;
        if (t.dataset.qAct) return t.dataset.qAct === "find" ? findJobs(t) : queueAct(t.dataset.qAct, t.dataset.id, t);
        if (t.dataset.score) return scoreJob(t.dataset.score, t);
        if (t.dataset.openApp) return openSheet(t.dataset.openApp, t);
        if (t.dataset.act) {
            const id = t.dataset.id;
            if (t.dataset.act === "generate") return generateAnswers(id, t);
            if (t.dataset.act === "prepare") return prepareApp(id, t);
            if (t.dataset.act === "submit") return submitApp(id, t);
            if (t.dataset.act === "manual") return submitApp(id, t, { manual: true });
            if (t.dataset.act === "queue") { location.hash = "queue"; return; }
        }
        if (t.dataset.resumeExtract) return extractResume(t.dataset.resumeExtract, t);
        if (t.dataset.resumeView) return viewResume(t.dataset.resumeView, t);
        if (t.dataset.resumeVerify) { const [id, v] = t.dataset.resumeVerify.split(":"); return verifyResume(id, v, t); }
        if (t.dataset.removeTag !== undefined) { state.excluded.splice(Number(t.dataset.removeTag), 1); renderTags(); markSettingsDirty(); return; }
        if (t.dataset.copy !== undefined) {
            const text = (state.sheetAnswerList || [])[Number(t.dataset.copy)] || "";
            if (navigator.clipboard) navigator.clipboard.writeText(text).then(() => toast("Answer copied.", "success", 2500), () => toast("Couldn't copy. Select the text instead.", "warning"));
            return;
        }
        if (t.dataset.retry) return loadView(t.dataset.retry === "resumes" ? "profile" : t.dataset.retry);
        if (t.hasAttribute("data-close-detail")) { $("#resumeDetail").hidden = true; return; }
        if (t.hasAttribute("data-dismiss-banner")) { $("#aiBanner").hidden = true; store.sset("aa-ai-banner", "hidden"); return; }
        // Clicking anywhere on a pipeline card opens it
        if (t.dataset.appCard) openSheet(t.dataset.appCard, t.querySelector("[data-open-app]"));
    });
    document.addEventListener("change", (e) => {
        const s = e.target.closest("[data-status]");
        if (s) updateStatus(s.dataset.status, s.value, s);
    });

    // Boot
    try {
        await loadConfig();
    } catch (e) { toast("Could not load config: " + e.message, "error"); }
    await loadUsers().catch((e) => toast("Could not load profiles: " + e.message, "error"));
    showView(location.hash.slice(1) || "overview");
    if (state.userId) {
        if (state.view !== "search") loadSettings();
        if (state.view !== "pipeline" && state.view !== "jobs") loadApps({ render: true });
        if (state.view !== "profile") loadResumes();
    } else {
        loadApps();
    }
});
