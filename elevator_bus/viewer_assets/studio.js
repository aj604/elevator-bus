(() => {
  "use strict";

  const SAMPLE_CSV = [
    "time,id,source,dest",
    "0,p1,1,9",
    "1,p2,1,6",
    "2,p3,8,1",
    "4,p4,1,11",
    "5,p5,4,10",
    "8,p6,10,1",
    "10,p7,1,7",
    "12,p8,6,2",
  ].join("\n");

  const state = {
    meta: null,
    mode: "compare", // "single" | "compare" | "live"
    workloadSource: "regime", // "regime" | "csv"
    activePresetId: null,
    busy: false,
    liveSessionId: null,
    liveTimer: null,
    liveInFlight: false,
    liveRateDebounce: null,
    paretoPoints: [],
    paretoHitTargets: [],
    paretoHoverIdx: -1,
    cliCommand: "python -m elevator_bus studio",
  };

  const $ = (id) => document.getElementById(id);

  function setStatus(text, kind = "") {
    const el = $("studio-status");
    if (!el) return;
    el.textContent = text;
    el.className = kind ? `studio-status ${kind}` : "studio-status";
  }

  function showError(message) {
    const banner = $("studio-error-banner");
    const text = $("studio-error-text");
    if (!banner || !text) return;
    text.textContent = message;
    banner.classList.remove("collapsed");
  }

  function clearError() {
    const banner = $("studio-error-banner");
    if (banner) banner.classList.add("collapsed");
  }

  function showRejectedBanner(rejectedCount, sampleReason, customText) {
    const banner = $("studio-rejected-banner");
    const text = $("studio-rejected-text");
    if (!banner || !text) return;
    if (!rejectedCount && !customText) {
      banner.classList.add("collapsed");
      return;
    }
    const detail = sampleReason ? ` (${sampleReason})` : "";
    if (customText) {
      text.textContent = `${customText}${detail}`;
    } else {
      text.textContent = `${rejectedCount} row${rejectedCount === 1 ? "" : "s"} rejected${detail}`;
    }
    banner.classList.remove("collapsed");
  }

  function showCompareRejectedBanner(resp) {
    const counts = Object.values(resp.rejected_counts || {}).map((n) => Number(n) || 0);
    const maxRej = counts.length ? Math.max(...counts) : 0;
    if (maxRej <= 0) {
      showRejectedBanner(0);
      return;
    }
    const runs = Array.isArray(resp.runs) ? resp.runs : [];
    const firstRej = runs.flatMap((r) => r.summary?.rejected || [])[0];
    const allCountsEqual = counts.every((n) => n === counts[0]);
    const sigs = runs.map((r) => {
      const list = Array.isArray(r?.summary?.rejected) ? r.summary.rejected : [];
      return JSON.stringify(
        list.map((item) => [
          item?.row_index ?? null,
          item?.raw ?? null,
          item?.reason ?? "",
        ])
      );
    });
    const allIdentical =
      allCountsEqual &&
      runs.length === counts.length &&
      sigs.length > 0 &&
      sigs.every((s) => s === sigs[0]);
    if (allIdentical) {
      showRejectedBanner(counts[0], firstRej?.reason);
      return;
    }
    const labels = ["A", "B"];
    if (allCountsEqual) {
      const parts = counts.map((n, idx) => {
        const lbl = labels[idx] || `Run ${idx + 1}`;
        const sample = runs[idx]?.summary?.rejected?.[0];
        const reason = sample?.reason || "";
        const rowTag = sample?.row_index != null ? `row ${sample.row_index + 1}` : "";
        const detail = reason
          ? rowTag
            ? `${rowTag}: ${reason}`
            : reason
          : rowTag;
        return detail ? `${lbl}: ${n} (${detail})` : `${lbl}: ${n}`;
      });
      showRejectedBanner(maxRej, null, `Rejected rows (${parts.join("; ")})`);
      return;
    }
    const parts = counts.map((n, idx) => `${labels[idx] || `Run ${idx + 1}`}: ${n}`);
    showRejectedBanner(maxRej, firstRej?.reason, `Rejected rows (${parts.join(", ")})`);
  }

  function setCliCommand(cmd) {
    state.cliCommand = cmd || "python -m elevator_bus studio";
    const el = $("studio-cli-cmd");
    if (el) el.textContent = state.cliCommand;
  }

  async function apiJson(path, body) {
    const opts =
      body === undefined
        ? { method: "GET", headers: { Accept: "application/json" } }
        : {
            method: "POST",
            headers: {
              "Content-Type": "application/json",
              Accept: "application/json",
            },
            body: JSON.stringify(body),
          };
    const resp = await fetch(path, opts);
    let data = null;
    try {
      data = await resp.json();
    } catch (_) {
      data = null;
    }
    if (!resp.ok) {
      const msg = (data && data.error) || `Request failed (HTTP ${resp.status})`;
      throw new Error(msg);
    }
    return data;
  }

  function populateSelect(selectEl, values, selected) {
    if (!selectEl) return;
    selectEl.textContent = "";
    for (const val of values) {
      const opt = document.createElement("option");
      opt.value = val;
      opt.textContent = val;
      if (val === selected) opt.selected = true;
      selectEl.appendChild(opt);
    }
  }

  function parseIntField(id, fallback) {
    const el = $(id);
    if (!el || el.value === "") return fallback;
    const n = Number.parseInt(el.value, 10);
    return Number.isFinite(n) ? n : fallback;
  }

  function parseFloatField(id, fallback) {
    const el = $(id);
    if (!el || el.value === "") return fallback;
    const n = Number.parseFloat(el.value);
    return Number.isFinite(n) ? n : fallback;
  }

  function readBuildingParams() {
    const numBanksRaw = $("studio-num-banks")?.value?.trim() || "";
    const numBanks = numBanksRaw === "" ? null : Number.parseInt(numBanksRaw, 10);
    return {
      num_floors: parseIntField("studio-floors", 12),
      num_elevators: parseIntField("studio-elevators", 4),
      capacity: parseIntField("studio-capacity", 8),
      door_open_ticks: parseIntField("studio-door-open", 1),
      transfer_ticks_per_passenger: parseIntField("studio-transfer", 1),
      door_close_ticks: parseIntField("studio-door-close", 1),
      num_banks: Number.isFinite(numBanks) ? numBanks : null,
    };
  }

  function readRunSpec(side) {
    const suffix = side === "b" ? "b" : "a";
    const dispatcher = $(`studio-disp-${suffix}`)?.value || "cost_based";
    const idlePolicy = $(`studio-idle-${suffix}`)?.value || "stay";
    const bankingMode = $(`studio-bank-${suffix}`)?.value || "unbanded";
    const spec = {
      dispatcher,
      idle_policy: idlePolicy,
      banking_mode: bankingMode,
    };
    if (dispatcher === "fair_cost") {
      spec.fairness_weight = parseFloatField(`studio-fw-${suffix}`, 0.5);
      spec.fairness_exponent = parseFloatField(`studio-fe-${suffix}`, 2.0);
    }
    return spec;
  }

  function readWorkloadParams() {
    if (state.workloadSource === "csv") {
      return { csv_text: $("studio-csv-text")?.value || "" };
    }
    return {
      workload: $("studio-workload")?.value || "up_peak",
      seed: parseIntField("studio-seed", 0),
      num_requests: parseIntField("studio-num-requests", 100),
      duration: parseIntField("studio-duration", 300),
    };
  }

  function syncFairnessVisibility() {
    for (const side of ["a", "b"]) {
      const isFair = $(`studio-disp-${side}`)?.value === "fair_cost";
      document.querySelectorAll(`.studio-fair-${side}`).forEach((el) => {
        el.classList.toggle("collapsed", !isFair);
      });
    }
  }

  function syncDwellChips() {
    const o = parseIntField("studio-door-open", 1);
    const t = parseIntField("studio-transfer", 1);
    const c = parseIntField("studio-door-close", 1);
    $("btn-dwell-0t")?.classList.toggle("active", o === 0 && t === 0 && c === 0);
    $("btn-dwell-realistic")?.classList.toggle("active", o === 1 && t === 1 && c === 1);
  }

  function syncModeUi() {
    document.querySelectorAll(".studio-mode-tab").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.studioMode === state.mode);
    });
    const isLive = state.mode === "live";
    const isCompare =
      state.mode === "compare" || (isLive && Boolean($("studio-live-compare")?.checked));

    $("studio-live-dual-row")?.classList.toggle("collapsed", !isLive);
    $("studio-batch-workload-sec")?.classList.toggle("collapsed", isLive);
    $("studio-live-feed-sec")?.classList.toggle("collapsed", !isLive);
    $("studio-run-card-b")?.classList.toggle("collapsed", !isCompare);
    $("studio-banking-quick")?.classList.toggle("collapsed", !isCompare);
    const runATitle = $("studio-run-a-title");
    if (runATitle) runATitle.textContent = isCompare ? "Run A" : "Algorithm";
    const runBtn = $("btn-studio-run");
    if (runBtn) {
      runBtn.textContent = state.mode === "compare" ? "Run Comparison" : "Run Simulation";
    }
  }

  function syncWorkloadSourceUi() {
    const isCsv = state.workloadSource === "csv";
    $("btn-src-regime")?.classList.toggle("active", !isCsv);
    $("btn-src-csv")?.classList.toggle("active", isCsv);
    $("studio-regime-pane")?.classList.toggle("collapsed", isCsv);
    $("studio-csv-pane")?.classList.toggle("collapsed", !isCsv);
    if (isCsv) validateCsvPreview();
  }

  function validateCsvPreview() {
    const statusEl = $("studio-csv-status");
    const raw = ($("studio-csv-text")?.value || "").trim();
    if (!statusEl) return;
    if (!raw) {
      statusEl.textContent = "Paste CSV: time,id,source,dest";
      return;
    }
    const lines = raw.split(/\r?\n/).filter((l) => l.trim().length > 0);
    const headers = lines[0].split(",").map((h) => h.trim());
    const missing = ["time", "id", "source", "dest"].filter((h) => !headers.includes(h));
    if (missing.length > 0) {
      statusEl.textContent = `Missing header: ${missing.join(", ")}`;
    } else {
      statusEl.textContent = `${Math.max(0, lines.length - 1)} data rows ready`;
    }
  }

  function syncDrawerBounds() {
    const drawer = $("studio-drawer");
    if (!drawer) return;
    const topbar = $("topbar");
    const footer = $("hud-playback");
    if (topbar) {
      const topPx = Math.max(48, Math.ceil(topbar.getBoundingClientRect().bottom) + 6);
      drawer.style.setProperty("--studio-drawer-top", `${topPx}px`);
    }
    if (footer) {
      const footerTop = footer.getBoundingClientRect().top;
      const bottomPx = Math.max(48, Math.ceil(window.innerHeight - footerTop) + 6);
      drawer.style.setProperty("--studio-drawer-bottom", `${bottomPx}px`);
    }
  }

  function setDrawerOpen(open) {
    const drawer = $("studio-drawer");
    const btn = $("btn-studio-toggle");
    if (!drawer || !btn) return;
    if (open) syncDrawerBounds();
    drawer.classList.toggle("studio-collapsed", !open);
    btn.classList.toggle("active", open);
    btn.setAttribute("aria-expanded", String(open));
  }

  function toggleDrawer() {
    const drawer = $("studio-drawer");
    if (!drawer) return;
    setDrawerOpen(drawer.classList.contains("studio-collapsed"));
  }

  // ---- Live Session Management ----
  function clearLiveTimer() {
    if (state.liveTimer !== null) {
      window.clearTimeout(state.liveTimer);
      state.liveTimer = null;
    }
  }

  function updateLiveCountersUi(counters, isCompare) {
    if (!counters) return;
    const tickEl = $("live-c-tick");
    const delEl = $("live-c-delivered");
    const waitEl = $("live-c-waiting");
    const rideEl = $("live-c-riding");
    if (tickEl) tickEl.textContent = String(counters.tick ?? 0);
    if (isCompare && counters.a && counters.b) {
      if (delEl) delEl.textContent = `${counters.a.total_delivered}|${counters.b.total_delivered}`;
      if (waitEl) waitEl.textContent = `${counters.a.active_waiting}|${counters.b.active_waiting}`;
      if (rideEl) rideEl.textContent = `${counters.a.active_riding}|${counters.b.active_riding}`;
    } else {
      if (delEl) delEl.textContent = String(counters.total_delivered ?? 0);
      if (waitEl) waitEl.textContent = String(counters.active_waiting ?? 0);
      if (rideEl) rideEl.textContent = String(counters.active_riding ?? 0);
    }
  }

  function setLiveBadge(streaming) {
    const pill = $("studio-live-pill");
    if (!pill) return;
    pill.textContent = streaming ? "STREAMING" : "IDLE";
    pill.classList.toggle("streaming", streaming);
  }

  async function stopLiveSession(silent = false) {
    clearLiveTimer();
    const sid = state.liveSessionId;
    state.liveSessionId = null;
    setLiveBadge(false);
    if (!sid) return;
    try {
      await apiJson("/api/live/stop", { session_id: sid });
    } catch (err) {
      if (!silent) showError(err.message);
    }
  }

  function computeLivePollPlan() {
    const viewer = window.ElevatorBusViewer;
    const vs = viewer && typeof viewer.getState === "function" ? viewer.getState() : null;
    const playing = vs ? Boolean(vs.playing) : true;
    const speed = vs && Number.isFinite(vs.speed) ? vs.speed : 2;
    if (!playing) {
      return { playing: false, steps: 0, delayMs: 220 };
    }
    if (speed <= 4) {
      return { playing: true, steps: 1, delayMs: Math.max(140, Math.round(1000 / Math.max(0.5, speed))) };
    }
    const targetHz = 5;
    const steps = Math.max(1, Math.min(12, Math.round(speed / targetHz)));
    return { playing: true, steps, delayMs: Math.round((steps / speed) * 1000) };
  }

  function scheduleNextLivePoll(delayMs) {
    clearLiveTimer();
    if (!state.liveSessionId) return;
    state.liveTimer = window.setTimeout(pollLiveStep, delayMs);
  }

  async function pollLiveStep(forceSteps) {
    const sid = state.liveSessionId;
    if (!sid) return;
    if (state.liveInFlight) {
      scheduleNextLivePoll(120);
      return;
    }
    const plan = computeLivePollPlan();
    const steps = forceSteps != null ? forceSteps : plan.steps;
    if (!plan.playing && forceSteps == null) {
      scheduleNextLivePoll(plan.delayMs);
      return;
    }
    state.liveInFlight = true;
    try {
      const resp = await apiJson("/api/live/step", { session_id: sid, steps });
      if (state.liveSessionId !== sid) return;
      const viewer = window.ElevatorBusViewer;
      if (viewer && Array.isArray(resp.frames)) {
        for (const frame of resp.frames) {
          viewer.appendLiveTick(frame);
        }
      }
      updateLiveCountersUi(resp.counters, resp.mode === "comparison");
      setStatus(`LIVE t=${resp.tick}`, "live");
    } catch (err) {
      if (state.liveSessionId === sid) {
        showError(err.message);
        setLiveBadge(false);
        state.liveSessionId = null;
        clearLiveTimer();
      }
      return;
    } finally {
      state.liveInFlight = false;
    }
    if (state.liveSessionId === sid) {
      scheduleNextLivePoll(computeLivePollPlan().delayMs);
    }
  }

  async function startLiveSession() {
    clearError();
    showRejectedBanner(0);
    await stopLiveSession(true);
    const compare = Boolean($("studio-live-compare")?.checked);
    const body = {
      ...readBuildingParams(),
      compare,
      run_a: readRunSpec("a"),
      mode: $("studio-live-mode")?.value || "random",
      arrival_rate: parseFloatField("studio-live-rate", 0.7),
      seed: parseIntField("studio-live-seed", 42),
      window_ticks: 300,
    };
    if (compare) {
      body.run_b = readRunSpec("b");
    }

    setStatus("Starting live...", "busy");
    try {
      const resp = await apiJson("/api/live/start", body);
      state.liveSessionId = resp.session_id;
      setCliCommand(resp.cli_command);
      if (window.ElevatorBusViewer) {
        window.ElevatorBusViewer.resetLive(resp.payload, { autoplay: true });
      }
      syncDrawerBounds();
      updateLiveCountersUi({ tick: 0, total_delivered: 0, active_waiting: 0, active_riding: 0 }, compare);
      setLiveBadge(true);
      setStatus("LIVE t=0", "live");
      await pollLiveStep(1);
    } catch (err) {
      setStatus("Error");
      showError(err.message);
    }
  }

  async function pushLiveUpdate(patch) {
    if (!state.liveSessionId) return;
    try {
      await apiJson("/api/live/update", { session_id: state.liveSessionId, ...patch });
    } catch (err) {
      showError(err.message);
    }
  }

  async function injectLive(payload) {
    if (!state.liveSessionId) {
      showError("Start a Perpetual Live session first");
      return;
    }
    clearError();
    try {
      await apiJson("/api/live/inject", { session_id: state.liveSessionId, ...payload });
      const vs = window.ElevatorBusViewer?.getState?.();
      if (vs && !vs.playing) {
        await pollLiveStep(1);
      }
    } catch (err) {
      showError(err.message);
    }
  }

  // ---- Batch Simulate & Compare ----
  async function runBatchMode() {
    if (state.busy) return;
    clearError();
    await stopLiveSession(true);
    state.busy = true;
    setStatus("Running...", "busy");
    try {
      const building = readBuildingParams();
      const workload = readWorkloadParams();
      if (state.mode === "compare") {
        const resp = await apiJson("/api/compare", {
          ...building,
          ...workload,
          run_a: readRunSpec("a"),
          run_b: readRunSpec("b"),
        });
        if (window.ElevatorBusViewer) {
          window.ElevatorBusViewer.loadPayload(resp.payload, { autoplay: true });
        }
        setCliCommand(resp.cli_command);
        showCompareRejectedBanner(resp);
        syncDrawerBounds();
        setStatus("Compared");
      } else {
        const resp = await apiJson("/api/simulate", {
          ...building,
          ...workload,
          run: readRunSpec("a"),
        });
        if (window.ElevatorBusViewer) {
          window.ElevatorBusViewer.loadPayload(resp.payload, { autoplay: true });
        }
        setCliCommand(resp.cli_command);
        const rej = resp.rejected || [];
        showRejectedBanner(rej.length, rej[0]?.reason);
        syncDrawerBounds();
        setStatus("Simulated");
      }
    } catch (err) {
      setStatus("Error");
      showError(err.message);
    } finally {
      state.busy = false;
    }
  }

  // ---- Pareto Explorer ----
  async function runParetoSweep() {
    clearError();
    setStatus("Sweeping Pareto...", "busy");
    try {
      const building = readBuildingParams();
      const workload = readWorkloadParams();
      const runA = readRunSpec("a");
      const resp = await apiJson("/api/pareto", {
        ...building,
        ...workload,
        idle_policy: runA.idle_policy,
        banking_mode: runA.banking_mode,
        fairness_exponent: parseFloatField("studio-fe-b", 2.0),
      });
      state.paretoPoints = resp.points || [];
      $("studio-pareto-wrap")?.classList.remove("collapsed");
      drawParetoChart();
      setCliCommand(resp.cli_command);
      setStatus("Pareto ready");
    } catch (err) {
      setStatus("Error");
      showError(err.message);
    }
  }

  function drawParetoChart() {
    const canvas = $("studio-pareto-canvas");
    if (!canvas) return;
    const ctx = canvas.getContext("2d");
    const dpr = window.devicePixelRatio || 1;
    const cssW = canvas.clientWidth || 310;
    const cssH = canvas.clientHeight || 145;
    canvas.width = Math.round(cssW * dpr);
    canvas.height = Math.round(cssH * dpr);
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, cssW, cssH);

    const pts = state.paretoPoints.filter((p) => p.mean_total != null && p.p95_wait != null);
    state.paretoHitTargets = [];
    if (!pts.length) {
      ctx.fillStyle = "#94a3b8";
      ctx.font = "11px sans-serif";
      ctx.fillText("No delivered trips for Pareto plot", 16, cssH / 2);
      return;
    }

    const pad = { l: 38, r: 16, t: 18, b: 26 };
    const plotW = Math.max(10, cssW - pad.l - pad.r);
    const plotH = Math.max(10, cssH - pad.t - pad.b);

    const xs = pts.map((p) => p.mean_total);
    const ysP95 = pts.map((p) => p.p95_wait);
    const ysMax = pts.map((p) => p.max_wait ?? p.p95_wait);
    const minX = Math.min(...xs);
    const maxX = Math.max(...xs);
    const minY = Math.min(...ysP95, ...ysMax);
    const maxY = Math.max(...ysP95, ...ysMax);
    const spanX = Math.max(0.5, maxX - minX);
    const spanY = Math.max(1.0, maxY - minY);

    const toX = (v) => pad.l + ((v - minX) / spanX) * plotW;
    const toY = (v) => pad.t + plotH - ((v - minY) / spanY) * plotH;

    // Grid & axes
    ctx.strokeStyle = "rgba(148,163,184,0.2)";
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(pad.l, pad.t);
    ctx.lineTo(pad.l, pad.t + plotH);
    ctx.lineTo(pad.l + plotW, pad.t + plotH);
    ctx.stroke();

    // Max Wait dashed curve
    ctx.strokeStyle = "rgba(245,158,11,0.55)";
    ctx.setLineDash([3, 3]);
    ctx.beginPath();
    pts.forEach((p, idx) => {
      const x = toX(p.mean_total);
      const y = toY(p.max_wait ?? p.p95_wait);
      if (idx === 0) ctx.moveTo(x, y);
      else ctx.lineTo(x, y);
    });
    ctx.stroke();
    ctx.setLineDash([]);

    // P95 Wait solid curve
    ctx.strokeStyle = "#38bdf8";
    ctx.lineWidth = 1.6;
    ctx.beginPath();
    pts.forEach((p, idx) => {
      const x = toX(p.mean_total);
      const y = toY(p.p95_wait);
      if (idx === 0) ctx.moveTo(x, y);
      else ctx.lineTo(x, y);
    });
    ctx.stroke();

    // Points & labels
    pts.forEach((p, idx) => {
      const x = toX(p.mean_total);
      const y = toY(p.p95_wait);
      const isHover = idx === state.paretoHoverIdx;
      state.paretoHitTargets.push({ x, y, point: p, idx });

      ctx.fillStyle = isHover ? "#f8fafc" : "#38bdf8";
      ctx.beginPath();
      ctx.arc(x, y, isHover ? 5.5 : 4, 0, Math.PI * 2);
      ctx.fill();

      ctx.fillStyle = isHover ? "#f8fafc" : "#cbd5e1";
      ctx.font = "9.5px monospace";
      ctx.fillText(`λ=${p.weight}`, Math.min(cssW - 36, x + 5), Math.max(12, y - 5));
    });

    // Axis labels & legend
    ctx.fillStyle = "#94a3b8";
    ctx.font = "9.5px sans-serif";
    ctx.fillText("Mean Total (t) →", pad.l + plotW * 0.3, cssH - 6);
    ctx.fillText("P95", 5, pad.t + 10);
    ctx.fillStyle = "#38bdf8";
    ctx.fillText("● P95", cssW - 92, 11);
    ctx.fillStyle = "#f59e0b";
    ctx.fillText("-- Max", cssW - 48, 11);
  }

  function findNearestParetoTarget(canvas, evt) {
    const rect = canvas.getBoundingClientRect();
    const mx = evt.clientX - rect.left;
    const my = evt.clientY - rect.top;
    let best = null;
    let bestDist = 18;
    for (const target of state.paretoHitTargets) {
      const d = Math.hypot(target.x - mx, target.y - my);
      if (d < bestDist) {
        bestDist = d;
        best = target;
      }
    }
    return best;
  }

  async function loadParetoPointIntoComparison(point) {
    state.mode = "compare";
    syncModeUi();
    if ($("studio-disp-a")) $("studio-disp-a").value = "cost_based";
    if ($("studio-disp-b")) $("studio-disp-b").value = "fair_cost";
    if ($("studio-fw-b")) {
      const fwEl = $("studio-fw-b");
      if (Number(point.weight) > Number(fwEl.max)) fwEl.max = String(point.weight);
      fwEl.value = String(point.weight);
    }
    if ($("studio-fw-b-val")) $("studio-fw-b-val").textContent = String(point.weight);
    if (point.fairness_exponent != null && $("studio-fe-b")) {
      $("studio-fe-b").value = String(point.fairness_exponent);
    }
    syncFairnessVisibility();
    await runBatchMode();
  }

  // ---- Export Offline HTML ----
  async function exportOfflineHtml() {
    clearError();
    setStatus("Exporting HTML...", "busy");
    try {
      let endpoint = "/api/export-html";
      let body;
      if (state.mode === "live" && state.liveSessionId) {
        endpoint = "/api/live/export-html";
        body = { session_id: state.liveSessionId };
      } else if (state.mode === "compare") {
        body = {
          mode: "compare",
          ...readBuildingParams(),
          ...readWorkloadParams(),
          run_a: readRunSpec("a"),
          run_b: readRunSpec("b"),
        };
      } else {
        body = {
          mode: "single",
          ...readBuildingParams(),
          ...readWorkloadParams(),
          run: readRunSpec("a"),
        };
      }

      const resp = await fetch(endpoint, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      if (!resp.ok) {
        let msg = `Export failed (HTTP ${resp.status})`;
        try {
          const errJson = await resp.json();
          if (errJson && errJson.error) msg = errJson.error;
        } catch (_) {}
        throw new Error(msg);
      }

      const disp = resp.headers.get("Content-Disposition") || "";
      const match = /filename="([^"]+)"/.exec(disp);
      const filename = match ? match[1] : "elevator-bus-export.html";
      const htmlText = await resp.text();
      const blob = new Blob([htmlText], { type: "text/html;charset=utf-8" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = filename;
      document.body.appendChild(a);
      a.click();
      a.remove();
      window.setTimeout(() => URL.revokeObjectURL(url), 1000);
      setStatus(state.liveSessionId ? "LIVE" : "Exported", state.liveSessionId ? "live" : "");
    } catch (err) {
      setStatus("Error");
      showError(err.message);
    }
  }

  // ---- Curated Presets ----
  function applyRunFields(side, runCfg) {
    if (!runCfg) return;
    const s = side === "b" ? "b" : "a";
    if (runCfg.dispatcher && $(`studio-disp-${s}`)) $(`studio-disp-${s}`).value = runCfg.dispatcher;
    if (runCfg.idle_policy && $(`studio-idle-${s}`)) $(`studio-idle-${s}`).value = runCfg.idle_policy;
    if (runCfg.banking_mode && $(`studio-bank-${s}`)) $(`studio-bank-${s}`).value = runCfg.banking_mode;
    if (runCfg.fairness_weight != null) {
      if ($(`studio-fw-${s}`)) $(`studio-fw-${s}`).value = String(runCfg.fairness_weight);
      if ($(`studio-fw-${s}-val`)) $(`studio-fw-${s}-val`).textContent = String(runCfg.fairness_weight);
    }
    if (runCfg.fairness_exponent != null && $(`studio-fe-${s}`)) {
      $(`studio-fe-${s}`).value = String(runCfg.fairness_exponent);
    }
  }

  async function applyPreset(preset) {
    state.activePresetId = preset.id;
    document.querySelectorAll(".studio-preset-btn").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.presetId === preset.id);
    });

    if ($("studio-floors")) $("studio-floors").value = String(preset.num_floors);
    if ($("studio-elevators")) $("studio-elevators").value = String(preset.num_elevators);
    if ($("studio-capacity")) $("studio-capacity").value = String(preset.capacity);
    if ($("studio-num-banks")) $("studio-num-banks").value = preset.num_banks == null ? "" : String(preset.num_banks);
    if ($("studio-door-open")) $("studio-door-open").value = String(preset.door_open_ticks ?? 1);
    if ($("studio-transfer")) $("studio-transfer").value = String(preset.transfer_ticks_per_passenger ?? 1);
    if ($("studio-door-close")) $("studio-door-close").value = String(preset.door_close_ticks ?? 1);
    if ($("studio-inj-dst")) $("studio-inj-dst").value = String(Math.min(preset.num_floors, 10));

    applyRunFields("a", preset.run_a);
    applyRunFields("b", preset.run_b);
    syncFairnessVisibility();
    syncDwellChips();

    state.workloadSource = "regime";
    syncWorkloadSourceUi();

    if (preset.mode === "live") {
      state.mode = "live";
      if ($("studio-live-compare")) $("studio-live-compare").checked = Boolean(preset.compare);
      if ($("studio-live-mode")) $("studio-live-mode").value = preset.live_mode || "random";
      if ($("studio-live-rate")) $("studio-live-rate").value = String(preset.arrival_rate ?? 0.7);
      if ($("studio-live-rate-val")) {
        $("studio-live-rate-val").textContent = Number(preset.arrival_rate ?? 0.7).toFixed(2);
      }
      if ($("studio-live-seed")) $("studio-live-seed").value = String(preset.seed ?? 42);
      syncModeUi();
      await startLiveSession();
    } else {
      state.mode = preset.mode || "compare";
      if (preset.workload && $("studio-workload")) $("studio-workload").value = preset.workload;
      if (preset.seed != null && $("studio-seed")) $("studio-seed").value = String(preset.seed);
      if (preset.num_requests != null && $("studio-num-requests")) {
        $("studio-num-requests").value = String(preset.num_requests);
      }
      if (preset.duration != null && $("studio-duration")) {
        $("studio-duration").value = String(preset.duration);
      }
      syncModeUi();
      await runBatchMode();
    }
  }

  function renderPresets(presets) {
    const container = $("studio-presets");
    if (!container) return;
    container.textContent = "";
    for (const preset of presets) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "studio-preset-btn";
      btn.dataset.presetId = preset.id;

      const t = document.createElement("span");
      t.className = "studio-preset-title";
      t.textContent = preset.title;
      const s = document.createElement("span");
      s.className = "studio-preset-sub";
      s.textContent = preset.subtitle;
      btn.append(t, s);

      btn.addEventListener("click", () => {
        applyPreset(preset);
      });
      container.appendChild(btn);
    }
  }

  function bindEvents() {
    $("btn-studio-toggle")?.addEventListener("click", toggleDrawer);
    $("btn-studio-close")?.addEventListener("click", () => setDrawerOpen(false));
    $("btn-studio-error-dismiss")?.addEventListener("click", clearError);

    window.addEventListener("resize", syncDrawerBounds);
    if (typeof ResizeObserver === "function") {
      const boundsObserver = new ResizeObserver(() => syncDrawerBounds());
      const topbar = $("topbar");
      const footer = $("hud-playback");
      if (topbar) boundsObserver.observe(topbar);
      if (footer) boundsObserver.observe(footer);
    }
    syncDrawerBounds();

    document.querySelectorAll(".studio-mode-tab").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const nextMode = btn.dataset.studioMode;
        if (!nextMode || nextMode === state.mode) return;
        if (state.mode === "live" && nextMode !== "live") {
          await stopLiveSession(true);
        }
        state.mode = nextMode;
        syncModeUi();
      });
    });

    $("studio-live-compare")?.addEventListener("change", () => {
      syncModeUi();
    });

    for (const side of ["a", "b"]) {
      $(`studio-disp-${side}`)?.addEventListener("change", syncFairnessVisibility);
      $(`studio-fw-${side}`)?.addEventListener("input", (e) => {
        const valEl = $(`studio-fw-${side}-val`);
        if (valEl) valEl.textContent = e.target.value;
      });
    }

    document.querySelectorAll("[data-quick-banking]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const kind = btn.dataset.quickBanking;
        if (kind === "unbanded") {
          if ($("studio-bank-a")) $("studio-bank-a").value = "unbanded";
          if ($("studio-bank-b")) $("studio-bank-b").value = "unbanded";
        } else if (kind === "equal_vs_balanced") {
          if ($("studio-bank-a")) $("studio-bank-a").value = "equal_bands";
          if ($("studio-bank-b")) $("studio-bank-b").value = "balanced_bands";
        }
        if (state.mode !== "live") runBatchMode();
      });
    });

    const applyDwell = (o, t, c) => {
      if ($("studio-door-open")) $("studio-door-open").value = String(o);
      if ($("studio-transfer")) $("studio-transfer").value = String(t);
      if ($("studio-door-close")) $("studio-door-close").value = String(c);
      syncDwellChips();
      if (state.mode !== "live") runBatchMode();
    };
    $("btn-dwell-0t")?.addEventListener("click", () => applyDwell(0, 0, 0));
    $("btn-dwell-realistic")?.addEventListener("click", () => applyDwell(1, 1, 1));
    for (const id of ["studio-door-open", "studio-transfer", "studio-door-close"]) {
      $(id)?.addEventListener("input", syncDwellChips);
    }

    $("studio-workload")?.addEventListener("change", (e) => {
      const wd = state.meta?.workload_defaults?.[e.target.value];
      if (!wd) return;
      if ($("studio-floors")) $("studio-floors").value = String(wd.num_floors);
      if ($("studio-num-requests")) $("studio-num-requests").value = String(wd.num_requests);
      if ($("studio-duration")) $("studio-duration").value = String(wd.duration);
    });

    $("btn-src-regime")?.addEventListener("click", () => {
      state.workloadSource = "regime";
      syncWorkloadSourceUi();
    });
    $("btn-src-csv")?.addEventListener("click", () => {
      state.workloadSource = "csv";
      syncWorkloadSourceUi();
    });
    $("btn-csv-sample")?.addEventListener("click", () => {
      if ($("studio-csv-text")) $("studio-csv-text").value = SAMPLE_CSV;
      validateCsvPreview();
    });
    $("studio-csv-text")?.addEventListener("input", validateCsvPreview);
    $("studio-csv-file")?.addEventListener("change", (e) => {
      const file = e.target.files && e.target.files[0];
      if (!file) return;
      const reader = new FileReader();
      reader.onload = () => {
        if ($("studio-csv-text")) $("studio-csv-text").value = String(reader.result || "");
        validateCsvPreview();
      };
      reader.readAsText(file);
    });

    $("btn-studio-run")?.addEventListener("click", runBatchMode);
    $("btn-live-start-reset")?.addEventListener("click", startLiveSession);
    $("btn-live-stop")?.addEventListener("click", () => stopLiveSession(false));

    $("studio-live-rate")?.addEventListener("input", (e) => {
      const rate = Number.parseFloat(e.target.value);
      if ($("studio-live-rate-val")) $("studio-live-rate-val").textContent = rate.toFixed(2);
      if (!state.liveSessionId) return;
      if (state.liveRateDebounce) window.clearTimeout(state.liveRateDebounce);
      state.liveRateDebounce = window.setTimeout(() => {
        pushLiveUpdate({ arrival_rate: rate });
      }, 120);
    });

    $("studio-live-mode")?.addEventListener("change", (e) => {
      if (state.liveSessionId) {
        pushLiveUpdate({ mode: e.target.value });
      }
    });

    $("btn-live-burst")?.addEventListener("click", () => injectLive({ burst: 10 }));
    $("btn-live-inject")?.addEventListener("click", () => {
      const source = parseIntField("studio-inj-src", 1);
      const dest = parseIntField("studio-inj-dst", 10);
      injectLive({ source, dest });
    });

    $("btn-run-pareto")?.addEventListener("click", runParetoSweep);

    const paretoCanvas = $("studio-pareto-canvas");
    if (paretoCanvas) {
      paretoCanvas.addEventListener("mousemove", (evt) => {
        const hit = findNearestParetoTarget(paretoCanvas, evt);
        const nextIdx = hit ? hit.idx : -1;
        const hint = $("studio-pareto-hint");
        if (hit && hint) {
          const p = hit.point;
          hint.textContent = `λ=${p.weight}: Total ${p.mean_total.toFixed(1)}t · P95 ${p.p95_wait.toFixed(1)}t · Max ${(p.max_wait ?? 0).toFixed(0)}t · Miss ${p.missed_pickups}`;
        } else if (hint) {
          hint.textContent = "Click any λ point to compare against cost_based";
        }
        if (nextIdx !== state.paretoHoverIdx) {
          state.paretoHoverIdx = nextIdx;
          drawParetoChart();
        }
      });
      paretoCanvas.addEventListener("mouseleave", () => {
        if (state.paretoHoverIdx !== -1) {
          state.paretoHoverIdx = -1;
          drawParetoChart();
        }
      });
      paretoCanvas.addEventListener("click", (evt) => {
        const hit = findNearestParetoTarget(paretoCanvas, evt);
        if (hit) loadParetoPointIntoComparison(hit.point);
      });
    }

    $("btn-export-html")?.addEventListener("click", exportOfflineHtml);
    $("btn-copy-cli")?.addEventListener("click", async () => {
      const btn = $("btn-copy-cli");
      try {
        if (navigator.clipboard && navigator.clipboard.writeText) {
          await navigator.clipboard.writeText(state.cliCommand);
        }
        if (btn) {
          btn.textContent = "Copied!";
          window.setTimeout(() => {
            btn.textContent = "Copy";
          }, 1200);
        }
      } catch (_) {}
    });

    window.addEventListener("keydown", (evt) => {
      const tag = evt.target && evt.target.tagName;
      if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return;
      if (evt.key === "l" || evt.key === "L") {
        evt.preventDefault();
        toggleDrawer();
      }
    });

    window.addEventListener("beforeunload", () => {
      if (!state.liveSessionId) return;
      const body = JSON.stringify({ session_id: state.liveSessionId });
      try {
        if (navigator.sendBeacon) {
          navigator.sendBeacon("/api/live/stop", new Blob([body], { type: "application/json" }));
        } else {
          fetch("/api/live/stop", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body,
            keepalive: true,
          });
        }
      } catch (_) {}
    });
  }

  async function initStudio() {
    bindEvents();
    try {
      const meta = await apiJson("/api/meta");
      state.meta = meta;
      populateSelect($("studio-disp-a"), meta.dispatchers, "round_robin");
      populateSelect($("studio-disp-b"), meta.dispatchers, "cost_based");
      populateSelect($("studio-idle-a"), meta.idle_policies, "stay");
      populateSelect($("studio-idle-b"), meta.idle_policies, "stay");
      populateSelect($("studio-bank-a"), meta.banking_modes, "unbanded");
      populateSelect($("studio-bank-b"), meta.banking_modes, "unbanded");
      populateSelect($("studio-workload"), meta.workload_regimes, "up_peak");
      populateSelect($("studio-live-mode"), meta.live_feed_modes, "random");
      renderPresets(meta.presets || []);
      syncFairnessVisibility();
      syncDwellChips();
      syncModeUi();
      syncWorkloadSourceUi();

      // Auto-launch Morning Rush comparison so Studio opens into an instant side-by-side demo.
      const initialPreset =
        (meta.presets || []).find((p) => p.id === "morning_rush") || (meta.presets || [])[0];
      if (initialPreset) {
        await applyPreset(initialPreset);
      }
    } catch (err) {
      showError(`Failed to initialize Studio: ${err.message}`);
    }
  }

  if (typeof document !== "undefined") {
    if (document.readyState === "loading") {
      document.addEventListener("DOMContentLoaded", initStudio, { once: true });
    } else {
      initStudio();
    }
  }
})();
