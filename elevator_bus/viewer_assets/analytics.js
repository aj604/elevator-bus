window.ElevatorAnalytics = (() => {
  "use strict";

  const ELEVATOR_PALETTE = [
    "#38bdf8", // sky
    "#a78bfa", // violet
    "#34d399", // emerald
    "#fbbf24", // amber
    "#f472b6", // pink
    "#2dd4bf", // teal
    "#818cf8", // indigo
    "#fb923c", // orange
    "#4ade80", // green
    "#e879f9", // fuchsia
    "#60a5fa", // blue
    "#facc15", // yellow
  ];

  const DOOR_CODES = {
    IDLE: 0,
    REPOSITIONING: 1,
    MOVING: 2,
    OPENING: 3,
    ALIGHTING: 4,
    BOARDING: 5,
    CLOSING: 6,
  };
  const DOOR_NAMES = ["IDLE", "REPOSITIONING", "MOVING", "OPENING", "ALIGHTING", "BOARDING", "CLOSING"];
  const DOOR_SHORT = ["IDLE", "REPOS", "MOVING", "OPENING", "ALIGHT", "BOARD", "CLOSING"];

  // R-7 linear interpolation percentile (matches elevator_bus/io.py:_percentile)
  function percentile(sorted, pct) {
    const n = sorted.length;
    if (n === 0) return null;
    if (n === 1) return sorted[0];
    const pos = (n - 1) * (pct / 100.0);
    const lo = Math.floor(pos);
    const hi = Math.ceil(pos);
    if (lo === hi) return sorted[lo];
    const frac = pos - lo;
    return sorted[lo] + frac * (sorted[hi] - sorted[lo]);
  }

  function urgencyHex(ratio) {
    const r = Math.max(0, Math.min(1, ratio));
    const lerp = (a, b, t) => Math.round(a + (b - a) * t);
    let R, G, B;
    if (r < 0.5) {
      const t = r * 2;
      R = lerp(56, 245, t);
      G = lerp(189, 158, t);
      B = lerp(248, 11, t);
    } else {
      const t = (r - 0.5) * 2;
      R = lerp(245, 239, t);
      G = lerp(158, 35, t);
      B = lerp(11, 60, t);
    }
    return `rgb(${R},${G},${B})`;
  }

  function loadHex(ratio, dCode) {
    if (ratio <= 0 && dCode === DOOR_CODES.IDLE) return "#475569";
    if (ratio <= 0 && dCode === DOOR_CODES.REPOSITIONING) return "#8b5cf6";
    if (ratio < 0.35) return "#38bdf8";
    if (ratio < 0.7) return "#22c55e";
    if (ratio < 0.99) return "#f59e0b";
    return "#ef4444";
  }

  function formatTicks(val, decimals = 1) {
    if (val === null || val === undefined || !Number.isFinite(val)) return "—";
    if (decimals === 0) return `${Math.round(val)}t`;
    return `${val.toFixed(decimals)}t`;
  }

  function synthesizeBuildingLayout(legacyLayout, config) {
    const shafts = legacyLayout.shafts.map((s, idx) => ({
      elevator_id: s.elevator_id,
      bank_id: 0,
      slot_in_bank: idx,
      width: s.width,
      depth: s.depth,
      flat: {
        x: (idx - (legacyLayout.num_elevators - 1) * 0.5) * (s.width + 0.6),
        z: 0,
        facing: 1,
      },
      core: { x: s.x, z: s.z, facing: s.facing },
    }));
    const allFloors = Array.from({ length: config.num_floors }, (_, i) => i + 1);
    const bank = {
      id: 0,
      short: "B1",
      name: "All Floors",
      band_label: `F1–${config.num_floors}`,
      color: "#38bdf8",
      served_floors: allFloors,
      min_zone_floor: Math.min(2, config.num_floors),
      max_zone_floor: config.num_floors,
      elevator_ids: shafts.map((s) => s.elevator_id),
      is_express: false,
      flat_bounds: legacyLayout.bounds,
      core_bounds: legacyLayout.bounds,
    };
    return {
      num_elevators: legacyLayout.num_elevators,
      num_floors: legacyLayout.num_floors,
      floor_height: legacyLayout.floor_height,
      shaft_width: legacyLayout.shaft_width,
      shaft_depth: legacyLayout.shaft_depth,
      corridor_depth: legacyLayout.corridor_depth,
      banks: [bank],
      shafts,
      flat_bounds: legacyLayout.bounds,
      core_bounds: legacyLayout.bounds,
    };
  }

  function buildDoorPhaseRuns(doorArr, numTicks, numElevators, events) {
    const phaseStart = [];
    const phaseLen = [];
    const zeroDwellFlash = [];

    for (let e = 0; e < numElevators; e++) {
      const starts = new Int32Array(numTicks);
      const lens = new Int32Array(numTicks);
      const flashes = new Uint8Array(numTicks);

      let t = 0;
      while (t < numTicks) {
        const st = doorArr[t * numElevators + e];
        if (st === DOOR_CODES.OPENING || st === DOOR_CODES.CLOSING) {
          let end = t + 1;
          while (end < numTicks && doorArr[end * numElevators + e] === st) {
            end++;
          }
          const runLen = end - t;
          for (let k = t; k < end; k++) {
            starts[k] = t;
            lens[k] = runLen;
          }
          t = end;
        } else {
          starts[t] = t;
          lens[t] = 1;
          t++;
        }
      }

      phaseStart.push(starts);
      phaseLen.push(lens);
      zeroDwellFlash.push(flashes);
    }

    for (let i = 0; i < events.length; i++) {
      const ev = events[i];
      if (
        (ev.event_type === "boarded" || ev.event_type === "alighted") &&
        ev.elevator_id != null &&
        ev.elevator_id >= 0 &&
        ev.elevator_id < numElevators &&
        ev.tick >= 0 &&
        ev.tick < numTicks
      ) {
        const dCode = doorArr[ev.tick * numElevators + ev.elevator_id];
        if (
          dCode === DOOR_CODES.MOVING ||
          dCode === DOOR_CODES.IDLE ||
          dCode === DOOR_CODES.REPOSITIONING
        ) {
          zeroDwellFlash[ev.elevator_id][ev.tick] = 1;
        }
      }
    }

    return { phaseStart, phaseLen, zeroDwellFlash };
  }

  function buildNextStopTable(floorArr, doorArr, dirArr, numTicks, numElevators, phaseRuns, events) {
    const nextStopFloor = new Int16Array(numTicks * numElevators);
    if (numTicks === 0 || numElevators === 0) return nextStopFloor;

    const eventStop = new Uint8Array(numTicks * numElevators);
    for (let i = 0; i < events.length; i++) {
      const ev = events[i];
      if (
        (ev.event_type === "boarded" || ev.event_type === "alighted") &&
        ev.elevator_id != null &&
        ev.elevator_id >= 0 &&
        ev.elevator_id < numElevators &&
        ev.tick >= 0 &&
        ev.tick < numTicks
      ) {
        eventStop[ev.tick * numElevators + ev.elevator_id] = 1;
      }
    }

    const isDoorState = (dc) =>
      dc === DOOR_CODES.OPENING ||
      dc === DOOR_CODES.ALIGHTING ||
      dc === DOOR_CODES.BOARDING ||
      dc === DOOR_CODES.CLOSING;

    const maxTick = numTicks - 1;
    for (let e = 0; e < numElevators; e++) {
      let upcomingStop = 0;
      for (let t = maxTick; t >= 0; t--) {
        const idx = t * numElevators + e;
        const dc = doorArr[idx];
        const fl = Math.round(floorArr[idx]);
        const dir = dirArr[idx];
        const hasEventOrFlash = eventStop[idx] === 1 || phaseRuns.zeroDwellFlash[e][t] === 1;

        if (dc === DOOR_CODES.IDLE) {
          nextStopFloor[idx] = 0;
          if (hasEventOrFlash) {
            upcomingStop = fl;
          } else if (t > 0) {
            const prevDc = doorArr[(t - 1) * numElevators + e];
            if (prevDc === DOOR_CODES.REPOSITIONING || prevDc === DOOR_CODES.MOVING) {
              upcomingStop = fl;
            } else {
              upcomingStop = 0;
            }
          } else {
            upcomingStop = 0;
          }
        } else if (dc === DOOR_CODES.REPOSITIONING) {
          if (
            upcomingStop === 0 ||
            (dir !== 0 && upcomingStop !== fl && Math.sign(upcomingStop - fl) !== dir)
          ) {
            upcomingStop = fl;
          }
          nextStopFloor[idx] = upcomingStop;
          if (hasEventOrFlash) {
            upcomingStop = fl;
          }
        } else if (dc === DOOR_CODES.MOVING) {
          if (hasEventOrFlash) {
            nextStopFloor[idx] = upcomingStop;
            upcomingStop = fl;
          } else {
            if (
              upcomingStop === 0 ||
              (dir !== 0 && upcomingStop !== fl && Math.sign(upcomingStop - fl) !== dir)
            ) {
              upcomingStop = fl;
            }
            nextStopFloor[idx] = upcomingStop;
          }
        } else if (isDoorState(dc)) {
          nextStopFloor[idx] = upcomingStop;
          if (t > 0) {
            const prevDc = doorArr[(t - 1) * numElevators + e];
            const prevFl = Math.round(floorArr[(t - 1) * numElevators + e]);
            if (!isDoorState(prevDc) || prevFl !== fl) {
              upcomingStop = fl;
            }
          }
        }
      }
    }
    return nextStopFloor;
  }

  function formatFloorList(floors, maxItems = 5) {
    if (!floors || floors.length === 0) return "";
    const slice = floors.slice(0, maxItems).map((f) => `F${f}`);
    return floors.length > maxItems ? `${slice.join(", ")} +${floors.length - maxItems}` : slice.join(", ");
  }

  function getCarDestinationsAtTick(run, elevatorId, u) {
    const empty = {
      nextStop: 0,
      onboardDests: [],
      pickupFloors: [],
      onboardCount: 0,
      waitingCount: 0,
    };
    if (!run || elevatorId < 0 || elevatorId >= run.numElevators) return empty;
    const tickOffset = run.tickOffset || 0;
    const clampedU = Math.max(tickOffset, Math.min(run.maxTick, Number.isFinite(u) ? u : tickOffset));
    const t0 = Math.min(run.maxTick, Math.floor(clampedU));
    const slot0 = Math.max(0, Math.min(Math.max(0, run.numTicks - 1), t0 - tickOffset));
    const nextStop = run.nextStopFloor
      ? run.nextStopFloor[slot0 * run.numElevators + elevatorId] || 0
      : 0;

    const list =
      run.passengersByCar && run.passengersByCar[elevatorId]
        ? run.passengersByCar[elevatorId]
        : run.passengers;
    const onboardSet = new Set();
    const pickupSet = new Set();
    let onboardCount = 0;
    let waitingCount = 0;

    for (let i = 0; i < list.length; i++) {
      const p = list[i];
      if (p.reqTick > clampedU) break;
      if (p.elevatorId !== elevatorId) continue;
      if (p.alightTick !== null && clampedU >= p.alightTick) continue;
      if (p.boardTick !== null && clampedU >= p.boardTick) {
        onboardCount++;
        onboardSet.add(p.dest);
      } else {
        waitingCount++;
        pickupSet.add(p.source);
      }
    }

    const onboardDests = Array.from(onboardSet).sort((a, b) => a - b);
    const pickupFloors = Array.from(pickupSet).sort((a, b) => a - b);
    return { nextStop, onboardDests, pickupFloors, onboardCount, waitingCount };
  }

  function getFloorQueueDestinations(run, floor, u, activeBank = -1) {
    if (!run || floor < 1 || floor > run.numFloors) {
      return { count: 0, destCounts: [], destSummary: "—" };
    }
    const clampedU = Math.max(0, Math.min(run.maxTick, Number.isFinite(u) ? u : 0));
    const list =
      run.passengersByFloor && run.passengersByFloor[floor - 1]
        ? run.passengersByFloor[floor - 1]
        : run.passengers;
    const counts = new Map();
    let count = 0;

    for (let i = 0; i < list.length; i++) {
      const p = list[i];
      if (p.reqTick > clampedU) break;
      if (p.source !== floor) continue;
      if (activeBank >= 0 && p.bankId !== activeBank) continue;
      if (p.boardTick !== null && clampedU >= p.boardTick) continue;
      count++;
      counts.set(p.dest, (counts.get(p.dest) || 0) + 1);
    }

    const destCounts = Array.from(counts.entries()).sort((a, b) => b[1] - a[1] || a[0] - b[0]);
    if (destCounts.length === 0) {
      return { count: 0, destCounts: [], destSummary: "—" };
    }
    const top = destCounts.slice(0, 4).map(([fl, n]) => (n > 1 ? `F${fl} (${n})` : `F${fl}`));
    const extra = destCounts.length > 4 ? ` +${destCounts.length - 4}` : "";
    return { count, destCounts, destSummary: `${top.join(", ")}${extra}` };
  }

  /**
   * Precompute a self-contained RunData structure purely from an EventLog + BuildingLayout.
   * Designed so Stage 2 (comparison mode) can instantiate two independent RunData objects.
   */
  function prepareRunData(eventLog, buildingLayout, legacyLayout) {
    const config = eventLog.config;
    const ticks = eventLog.ticks || [];
    const events = eventLog.events || [];
    const bLayout = buildingLayout || synthesizeBuildingLayout(legacyLayout, config);

    const numFloors = config.num_floors;
    const numElevators = config.num_elevators;
    const capacity = config.capacity;
    const numTicks = ticks.length;
    const maxTick = Math.max(0, numTicks - 1);
    const banks = bLayout.banks;
    const shafts = bLayout.shafts;
    const numBanks = banks.length;
    const isSmallBuilding = numBanks === 1 && numElevators <= 8;
    const waitUrgencyScale = Math.max(18, numFloors * 1.4);

    // Unpack ticks into flat TypedArrays for zero-GC scrubbing
    const floorArr = new Float32Array(numTicks * numElevators);
    const loadArr = new Uint16Array(numTicks * numElevators);
    const doorArr = new Uint8Array(numTicks * numElevators);
    const dirArr = new Int8Array(numTicks * numElevators);

    const activeCarsPerTick = new Uint16Array(numTicks);
    const activeCarsByBankPerTick = Array.from({ length: numBanks }, () => new Uint16Array(numTicks));
    const loadSumPerTick = new Uint32Array(numTicks);
    const idleCumByBank = Array.from({ length: numBanks }, () => new Uint32Array(numTicks));
    const peakLoadByCar = new Uint16Array(numElevators);

    for (let t = 0; t < numTicks; t++) {
      const elevs = ticks[t].elevators;
      const base = t * numElevators;
      let activeCount = 0;
      let lSum = 0;
      for (let b = 0; b < numBanks; b++) {
        idleCumByBank[b][t] = t > 0 ? idleCumByBank[b][t - 1] : 0;
      }
      for (let e = 0; e < numElevators; e++) {
        const es = elevs[e];
        const dc = DOOR_CODES[es.door_state] ?? 0;
        const bId = shafts[e] ? shafts[e].bank_id : 0;
        floorArr[base + e] = es.floor;
        loadArr[base + e] = es.load;
        doorArr[base + e] = dc;
        dirArr[base + e] = es.direction === "UP" ? 1 : es.direction === "DOWN" ? -1 : 0;
        lSum += es.load;
        if (es.load > peakLoadByCar[e]) peakLoadByCar[e] = es.load;
        if (dc === DOOR_CODES.IDLE || dc === DOOR_CODES.REPOSITIONING) {
          idleCumByBank[bId][t]++;
        } else {
          activeCount++;
          activeCarsByBankPerTick[bId][t]++;
        }
      }
      activeCarsPerTick[t] = activeCount;
      loadSumPerTick[t] = lSum;
    }

    // Build passenger timelines and missed-pickup list
    const byId = new Map();
    const passengers = [];
    const missedEvents = [];

    for (let i = 0; i < events.length; i++) {
      const ev = events[i];
      let p = byId.get(ev.passenger_id);
      if (!p) {
        p = {
          id: ev.passenger_id,
          reqTick: ev.tick,
          elevatorId: 0,
          bankId: 0,
          source: ev.source || 1,
          dest: ev.dest || 1,
          boardTick: null,
          alightTick: null,
          missedTicks: [],
        };
        byId.set(ev.passenger_id, p);
        passengers.push(p);
      }

      if (ev.event_type === "requested") {
        p.reqTick = ev.tick;
        if (ev.source != null) p.source = ev.source;
        if (ev.dest != null) p.dest = ev.dest;
      } else if (ev.event_type === "assigned") {
        if (ev.elevator_id != null) {
          p.elevatorId = ev.elevator_id;
          p.bankId = shafts[ev.elevator_id] ? shafts[ev.elevator_id].bank_id : 0;
        }
        if (ev.source != null) p.source = ev.source;
        if (ev.dest != null) p.dest = ev.dest;
      } else if (ev.event_type === "boarded") {
        p.boardTick = ev.tick;
        if (ev.elevator_id != null) {
          p.elevatorId = ev.elevator_id;
          p.bankId = shafts[ev.elevator_id] ? shafts[ev.elevator_id].bank_id : 0;
        }
      } else if (ev.event_type === "alighted") {
        p.alightTick = ev.tick;
        if (ev.elevator_id != null) {
          p.elevatorId = ev.elevator_id;
          p.bankId = shafts[ev.elevator_id] ? shafts[ev.elevator_id].bank_id : 0;
        }
      } else if (ev.event_type === "missed_pickup") {
        p.missedTicks.push(ev.tick);
        const eid = ev.elevator_id != null ? ev.elevator_id : p.elevatorId;
        const bId = shafts[eid] ? shafts[eid].bank_id : p.bankId;
        missedEvents.push({
          tick: ev.tick,
          bankId: bId,
          elevatorId: eid,
          passengerId: ev.passenger_id,
        });
      }
    }

    // Sort ascending by reqTick (JS Array.prototype.sort is stable so FIFO order is preserved)
    passengers.sort((a, b) => a.reqTick - b.reqTick);

    // Precompute O(passengers + numTicks) queue & riding depth curves via difference arrays
    const waitDiff = new Int32Array(numTicks + 1);
    const rideDiff = new Int32Array(numTicks + 1);
    const bankWaitDiff = Array.from({ length: numBanks }, () => new Int32Array(numTicks + 1));

    let maxFinalWait = 0;
    let maxFinalTotal = 0;

    for (let i = 0; i < passengers.length; i++) {
      const p = passengers[i];
      const wStart = Math.max(0, Math.min(numTicks, p.reqTick));
      const wEnd =
        p.boardTick !== null ? Math.max(wStart, Math.min(numTicks, p.boardTick)) : numTicks;
      if (wEnd > wStart) {
        waitDiff[wStart]++;
        waitDiff[wEnd]--;
        bankWaitDiff[p.bankId][wStart]++;
        bankWaitDiff[p.bankId][wEnd]--;
      }
      if (p.boardTick !== null) {
        const w = p.boardTick - p.reqTick;
        if (w > maxFinalWait) maxFinalWait = w;
        const rStart = Math.max(0, Math.min(numTicks, p.boardTick));
        const rEnd =
          p.alightTick !== null ? Math.max(rStart, Math.min(numTicks, p.alightTick)) : numTicks;
        if (rEnd > rStart) {
          rideDiff[rStart]++;
          rideDiff[rEnd]--;
        }
      }
      if (p.alightTick !== null) {
        const tot = p.alightTick - p.reqTick;
        if (tot > maxFinalTotal) maxFinalTotal = tot;
      }
    }

    const waitDepthPerTick = new Uint32Array(numTicks);
    const rideDepthPerTick = new Uint32Array(numTicks);
    const waitDepthByBankPerTick = Array.from({ length: numBanks }, () => new Uint32Array(numTicks));
    const maxQueueDepthByBank = new Uint32Array(numBanks);

    let runW = 0;
    let runR = 0;
    let maxQueueDepth = 1;
    const runBankW = new Int32Array(numBanks);

    for (let t = 0; t < numTicks; t++) {
      runW += waitDiff[t];
      runR += rideDiff[t];
      waitDepthPerTick[t] = Math.max(0, runW);
      rideDepthPerTick[t] = Math.max(0, runR);
      if (waitDepthPerTick[t] > maxQueueDepth) maxQueueDepth = waitDepthPerTick[t];
      for (let b = 0; b < numBanks; b++) {
        runBankW[b] += bankWaitDiff[b][t];
        const v = Math.max(0, runBankW[b]);
        waitDepthByBankPerTick[b][t] = v;
        if (v > maxQueueDepthByBank[b]) maxQueueDepthByBank[b] = v;
      }
    }
    for (let b = 0; b < numBanks; b++) {
      if (maxQueueDepthByBank[b] < 1) maxQueueDepthByBank[b] = 1;
    }

    const servedSets = (config.served_floors || []).map((arr) => new Set(arr));
    const isExpressCar = servedSets.map((s) => s.size < numFloors);
    const phaseRuns = buildDoorPhaseRuns(doorArr, numTicks, numElevators, events);
    const nextStopFloor = buildNextStopTable(
      floorArr,
      doorArr,
      dirArr,
      numTicks,
      numElevators,
      phaseRuns,
      events
    );

    const passengersByCar = Array.from({ length: numElevators }, () => []);
    const passengersByFloor = Array.from({ length: numFloors }, () => []);
    for (let i = 0; i < passengers.length; i++) {
      const p = passengers[i];
      if (p.elevatorId >= 0 && p.elevatorId < numElevators) {
        passengersByCar[p.elevatorId].push(p);
      }
      if (p.source >= 1 && p.source <= numFloors) {
        passengersByFloor[p.source - 1].push(p);
      }
    }

    const run = {
      eventLog,
      config,
      buildingLayout: bLayout,
      dispatcher: eventLog.dispatcher,
      idlePolicy: eventLog.idle_policy,
      rejected: Array.isArray(eventLog.rejected) ? eventLog.rejected.slice() : [],
      isLive: false,
      tickOffset: 0,
      numFloors,
      numElevators,
      capacity,
      numTicks,
      maxTick,
      banks,
      shafts,
      numBanks,
      isSmallBuilding,
      waitUrgencyScale,
      floorArr,
      loadArr,
      doorArr,
      dirArr,
      nextStopFloor,
      activeCarsPerTick,
      activeCarsByBankPerTick,
      loadSumPerTick,
      idleCumByBank,
      peakLoadByCar,
      waitDepthPerTick,
      waitDepthByBankPerTick,
      rideDepthPerTick,
      maxQueueDepth,
      maxQueueDepthByBank,
      maxHistWait: Math.max(10, maxFinalWait),
      maxHistTotal: Math.max(15, maxFinalTotal),
      passengers,
      passengersByCar,
      passengersByFloor,
      missedEvents,
      servedSets,
      isExpressCar,
      phaseRuns,
    };

    run.finalStats = computeSnapshot(run, maxTick, { activeBank: -1, maxWorst: 10 });
    return run;
  }

  /**
   * Create a bounded sliding-window RunData buffer for Perpetual Live Feed mode.
   */
  function createLiveRunData(eventLog, buildingLayout, legacyLayout, opts = {}) {
    const config = eventLog.config;
    const bLayout = buildingLayout || synthesizeBuildingLayout(legacyLayout, config);
    const numFloors = config.num_floors;
    const numElevators = config.num_elevators;
    const capacity = config.capacity;
    const banks = bLayout.banks;
    const shafts = bLayout.shafts;
    const numBanks = banks.length;
    const isSmallBuilding = numBanks === 1 && numElevators <= 8;
    const waitUrgencyScale = Math.max(18, numFloors * 1.4);

    const windowTicks = Math.max(10, Math.floor(opts.windowTicks || 300));
    const cap = windowTicks + 1;
    const rollingMetricsLimit = Math.max(200, Math.floor(opts.rollingMetricsLimit || 500));

    const floorArr = new Float32Array(cap * numElevators);
    const loadArr = new Uint16Array(cap * numElevators);
    const doorArr = new Uint8Array(cap * numElevators);
    const dirArr = new Int8Array(cap * numElevators);
    const nextStopFloor = new Int16Array(cap * numElevators);

    const activeCarsPerTick = new Uint16Array(cap);
    const activeCarsByBankPerTick = Array.from({ length: numBanks }, () => new Uint16Array(cap));
    const loadSumPerTick = new Uint32Array(cap);
    const idleCumByBank = Array.from({ length: numBanks }, () => new Uint32Array(cap));
    const peakLoadByCar = new Uint16Array(numElevators);

    const waitDepthPerTick = new Uint32Array(cap);
    const rideDepthPerTick = new Uint32Array(cap);
    const waitDepthByBankPerTick = Array.from({ length: numBanks }, () => new Uint32Array(cap));
    const maxQueueDepthByBank = new Uint32Array(numBanks);
    maxQueueDepthByBank.fill(1);

    const phaseRuns = {
      phaseStart: Array.from({ length: numElevators }, () => new Int32Array(cap)),
      phaseLen: Array.from({ length: numElevators }, () => new Int32Array(cap)),
      zeroDwellFlash: Array.from({ length: numElevators }, () => new Uint8Array(cap)),
    };

    const servedSets = (config.served_floors || []).map((arr) => new Set(arr));
    const isExpressCar = servedSets.map((s) => s.size < numFloors);

    const run = {
      eventLog,
      config,
      buildingLayout: bLayout,
      dispatcher: eventLog.dispatcher || "unknown",
      idlePolicy: eventLog.idle_policy || "stay",
      rejected: Array.isArray(eventLog.rejected) ? eventLog.rejected.slice() : [],
      isLive: true,
      hasLiveTicks: false,
      liveWindowTicks: windowTicks,
      liveBufferCap: cap,
      rollingMetricsLimit,
      tickOffset: 0,
      numFloors,
      numElevators,
      capacity,
      numTicks: 1,
      maxTick: 0,
      banks,
      shafts,
      numBanks,
      isSmallBuilding,
      waitUrgencyScale,
      floorArr,
      loadArr,
      doorArr,
      dirArr,
      nextStopFloor,
      activeCarsPerTick,
      activeCarsByBankPerTick,
      loadSumPerTick,
      idleCumByBank,
      peakLoadByCar,
      waitDepthPerTick,
      waitDepthByBankPerTick,
      rideDepthPerTick,
      maxQueueDepth: 1,
      maxQueueDepthByBank,
      maxHistWait: 10,
      maxHistTotal: 15,
      passengers: [],
      passengersByCar: Array.from({ length: numElevators }, () => []),
      passengersByFloor: Array.from({ length: numFloors }, () => []),
      missedEvents: [],
      servedSets,
      isExpressCar,
      phaseRuns,
      _paxById: new Map(),
      _missedCount: 0,
      _missedByBank: new Uint32Array(numBanks),
      _totalRequested: 0,
      _totalDelivered: 0,
      _totalIdleTicksByBank: new Uint32Array(numBanks),
      _ticksProcessed: 0,
      liveWaitSamples: [],
      liveTotalSamples: [],
      liveMetrics: null,
      liveMetricsByTick: new Array(cap).fill(null),
    };

    // Seed initial tick 0 from starting_floors or any initial ticks/events in eventLog
    const initialTicks = Array.isArray(eventLog.ticks) ? eventLog.ticks : [];
    const initialEvents = Array.isArray(eventLog.events) ? eventLog.events : [];
    if (initialTicks.length > 0) {
      const evByTick = new Map();
      for (let i = 0; i < initialEvents.length; i++) {
        const ev = initialEvents[i];
        let bucket = evByTick.get(ev.tick);
        if (!bucket) {
          bucket = [];
          evByTick.set(ev.tick, bucket);
        }
        bucket.push(ev);
      }
      for (let i = 0; i < initialTicks.length; i++) {
        const snap = initialTicks[i];
        appendLiveTick(run, {
          tick: snap.tick,
          snapshot: snap,
          events: evByTick.get(snap.tick) || [],
          rejected: [],
        });
      }
    } else {
      const starts = config.starting_floors || [];
      for (let e = 0; e < numElevators; e++) {
        floorArr[e] = starts[e] != null ? starts[e] : 1;
        loadArr[e] = 0;
        doorArr[e] = DOOR_CODES.IDLE;
        dirArr[e] = 0;
        phaseRuns.phaseLen[e][0] = 1;
      }
    }

    run.finalStats = computeSnapshot(run, run.maxTick, { activeBank: -1, maxWorst: 10 });
    return run;
  }

  function _shiftLiveBufferLeft(run) {
    const nE = run.numElevators;
    run.floorArr.copyWithin(0, nE);
    run.loadArr.copyWithin(0, nE);
    run.doorArr.copyWithin(0, nE);
    run.dirArr.copyWithin(0, nE);
    run.nextStopFloor.copyWithin(0, nE);
    run.activeCarsPerTick.copyWithin(0, 1);
    run.loadSumPerTick.copyWithin(0, 1);
    run.waitDepthPerTick.copyWithin(0, 1);
    run.rideDepthPerTick.copyWithin(0, 1);
    for (let b = 0; b < run.numBanks; b++) {
      run.activeCarsByBankPerTick[b].copyWithin(0, 1);
      run.idleCumByBank[b].copyWithin(0, 1);
      run.waitDepthByBankPerTick[b].copyWithin(0, 1);
    }
    for (let e = 0; e < nE; e++) {
      run.phaseRuns.phaseStart[e].copyWithin(0, 1);
      run.phaseRuns.phaseLen[e].copyWithin(0, 1);
      run.phaseRuns.zeroDwellFlash[e].copyWithin(0, 1);
    }
    if (Array.isArray(run.liveMetricsByTick)) {
      run.liveMetricsByTick.copyWithin(0, 1);
      run.liveMetricsByTick[run.liveMetricsByTick.length - 1] = null;
    }
    run.tickOffset += 1;
  }

  function _estimateLiveNextStop(run, e, floor, dir, doorCode) {
    if (doorCode === DOOR_CODES.IDLE) return 0;
    const list = run.passengersByCar[e];
    if (!list || list.length === 0) return 0;
    let bestInDir = 0;
    let bestInDirDist = Infinity;
    let bestAny = 0;
    let bestAnyDist = Infinity;
    for (let i = 0; i < list.length; i++) {
      const p = list[i];
      if (p.alightTick !== null) continue;
      const target = p.boardTick !== null ? p.dest : p.source;
      if (target === floor) continue;
      const diff = target - floor;
      const dist = Math.abs(diff);
      if (dist < bestAnyDist) {
        bestAnyDist = dist;
        bestAny = target;
      }
      if (dir !== 0 && Math.sign(diff) === dir && dist < bestInDirDist) {
        bestInDirDist = dist;
        bestInDir = target;
      }
    }
    return bestInDir || bestAny;
  }

  /**
   * Append a single TickStepResult-shaped frame to a live RunData buffer.
   */
  function appendLiveTick(run, frame) {
    if (!run || !run.isLive || !frame) return run;
    const snapshot = frame.snapshot || frame;
    const elevs = snapshot.elevators || [];
    const tick =
      frame.tick != null
        ? frame.tick
        : snapshot.tick != null
        ? snapshot.tick
        : run.hasLiveTicks
        ? run.maxTick + 1
        : 0;

    let slot;
    if (!run.hasLiveTicks) {
      run.tickOffset = tick;
      run.numTicks = 1;
      run.maxTick = tick;
      run.hasLiveTicks = true;
      slot = 0;
    } else if (tick <= run.maxTick && tick >= run.tickOffset) {
      slot = tick - run.tickOffset;
    } else {
      if (run.numTicks >= run.liveBufferCap) {
        _shiftLiveBufferLeft(run);
        slot = run.liveBufferCap - 1;
        run.numTicks = run.liveBufferCap;
      } else {
        slot = run.numTicks;
        run.numTicks += 1;
      }
      run.maxTick = tick;
    }

    run._ticksProcessed += 1;

    const nE = run.numElevators;
    const base = slot * nE;
    let activeCount = 0;
    let lSum = 0;
    for (let b = 0; b < run.numBanks; b++) {
      run.activeCarsByBankPerTick[b][slot] = 0;
    }

    for (let e = 0; e < nE; e++) {
      const es = elevs[e];
      if (!es) continue;
      const dc = DOOR_CODES[es.door_state] ?? 0;
      const bId = run.shafts[e] ? run.shafts[e].bank_id : 0;
      const dir = es.direction === "UP" ? 1 : es.direction === "DOWN" ? -1 : 0;
      run.floorArr[base + e] = es.floor;
      run.loadArr[base + e] = es.load;
      run.doorArr[base + e] = dc;
      run.dirArr[base + e] = dir;
      lSum += es.load;
      if (es.load > run.peakLoadByCar[e]) run.peakLoadByCar[e] = es.load;
      if (dc === DOOR_CODES.IDLE || dc === DOOR_CODES.REPOSITIONING) {
        run._totalIdleTicksByBank[bId] += 1;
      } else {
        activeCount++;
        run.activeCarsByBankPerTick[bId][slot] += 1;
      }

      // Incremental OPENING/CLOSING door phase tracking
      run.phaseRuns.zeroDwellFlash[e][slot] = 0;
      if ((dc === DOOR_CODES.OPENING || dc === DOOR_CODES.CLOSING) && slot > 0 && run.doorArr[(slot - 1) * nE + e] === dc) {
        const startTick = run.phaseRuns.phaseStart[e][slot - 1];
        const newLen = Math.max(1, tick - startTick + 1);
        run.phaseRuns.phaseStart[e][slot] = startTick;
        run.phaseRuns.phaseLen[e][slot] = newLen;
        for (let k = Math.max(0, startTick - run.tickOffset); k < slot; k++) {
          run.phaseRuns.phaseLen[e][k] = newLen;
        }
      } else {
        run.phaseRuns.phaseStart[e][slot] = tick;
        run.phaseRuns.phaseLen[e][slot] = 1;
      }
    }

    for (let b = 0; b < run.numBanks; b++) {
      run.idleCumByBank[b][slot] = run._totalIdleTicksByBank[b];
    }
    run.activeCarsPerTick[slot] = activeCount;
    run.loadSumPerTick[slot] = lSum;

    // Ingest passenger events for this tick
    const events = Array.isArray(frame.events) ? frame.events : [];
    for (let i = 0; i < events.length; i++) {
      const ev = events[i];
      let p = run._paxById.get(ev.passenger_id);
      if (!p) {
        p = {
          id: ev.passenger_id,
          reqTick: ev.tick != null ? ev.tick : tick,
          elevatorId: ev.elevator_id != null ? ev.elevator_id : 0,
          bankId:
            ev.elevator_id != null && run.shafts[ev.elevator_id]
              ? run.shafts[ev.elevator_id].bank_id
              : 0,
          source: ev.source || 1,
          dest: ev.dest || 1,
          boardTick: null,
          alightTick: null,
          missedTicks: [],
          _indexedCar: -1,
          _indexedFloor: -1,
        };
        run._paxById.set(ev.passenger_id, p);
        run.passengers.push(p);
      }

      if (ev.event_type === "requested") {
        p.reqTick = ev.tick != null ? ev.tick : tick;
        if (ev.source != null) p.source = ev.source;
        if (ev.dest != null) p.dest = ev.dest;
        run._totalRequested += 1;
      } else if (ev.event_type === "assigned") {
        if (ev.elevator_id != null) {
          p.elevatorId = ev.elevator_id;
          p.bankId = run.shafts[ev.elevator_id] ? run.shafts[ev.elevator_id].bank_id : 0;
        }
        if (ev.source != null) p.source = ev.source;
        if (ev.dest != null) p.dest = ev.dest;
      } else if (ev.event_type === "boarded") {
        const bt = ev.tick != null ? ev.tick : tick;
        p.boardTick = bt;
        if (ev.elevator_id != null) {
          p.elevatorId = ev.elevator_id;
          p.bankId = run.shafts[ev.elevator_id] ? run.shafts[ev.elevator_id].bank_id : 0;
        }
        const wait = Math.max(0, bt - p.reqTick);
        run.liveWaitSamples.push(wait);
        if (run.liveWaitSamples.length > run.rollingMetricsLimit) run.liveWaitSamples.shift();
        if (wait > run.maxHistWait) run.maxHistWait = wait;
        if (ev.elevator_id != null && ev.elevator_id >= 0 && ev.elevator_id < nE) {
          const dc = run.doorArr[base + ev.elevator_id];
          if (dc === DOOR_CODES.MOVING || dc === DOOR_CODES.IDLE || dc === DOOR_CODES.REPOSITIONING) {
            run.phaseRuns.zeroDwellFlash[ev.elevator_id][slot] = 1;
          }
        }
      } else if (ev.event_type === "alighted") {
        const at = ev.tick != null ? ev.tick : tick;
        p.alightTick = at;
        run._totalDelivered += 1;
        if (ev.elevator_id != null) {
          p.elevatorId = ev.elevator_id;
          p.bankId = run.shafts[ev.elevator_id] ? run.shafts[ev.elevator_id].bank_id : 0;
        }
        const tot = Math.max(0, at - p.reqTick);
        run.liveTotalSamples.push(tot);
        if (run.liveTotalSamples.length > run.rollingMetricsLimit) run.liveTotalSamples.shift();
        if (tot > run.maxHistTotal) run.maxHistTotal = tot;
        if (ev.elevator_id != null && ev.elevator_id >= 0 && ev.elevator_id < nE) {
          const dc = run.doorArr[base + ev.elevator_id];
          if (dc === DOOR_CODES.MOVING || dc === DOOR_CODES.IDLE || dc === DOOR_CODES.REPOSITIONING) {
            run.phaseRuns.zeroDwellFlash[ev.elevator_id][slot] = 1;
          }
        }
      } else if (ev.event_type === "missed_pickup") {
        const mt = ev.tick != null ? ev.tick : tick;
        p.missedTicks.push(mt);
        const eid = ev.elevator_id != null ? ev.elevator_id : p.elevatorId;
        const bId = run.shafts[eid] ? run.shafts[eid].bank_id : p.bankId;
        run._missedCount += 1;
        if (bId >= 0 && bId < run.numBanks) run._missedByBank[bId] += 1;
        run.missedEvents.push({ tick: mt, bankId: bId, elevatorId: eid, passengerId: ev.passenger_id });
        if (run.missedEvents.length > 500) run.missedEvents.shift();
      }

      if (p._indexedCar !== p.elevatorId && p.elevatorId >= 0 && p.elevatorId < nE) {
        if (p._indexedCar >= 0 && run.passengersByCar[p._indexedCar]) {
          const prevList = run.passengersByCar[p._indexedCar];
          const idx = prevList.indexOf(p);
          if (idx >= 0) prevList.splice(idx, 1);
        }
        run.passengersByCar[p.elevatorId].push(p);
        p._indexedCar = p.elevatorId;
      }
      if (p._indexedFloor !== p.source && p.source >= 1 && p.source <= run.numFloors) {
        if (p._indexedFloor >= 1 && run.passengersByFloor[p._indexedFloor - 1]) {
          const prevList = run.passengersByFloor[p._indexedFloor - 1];
          const idx = prevList.indexOf(p);
          if (idx >= 0) prevList.splice(idx, 1);
        }
        run.passengersByFloor[p.source - 1].push(p);
        p._indexedFloor = p.source;
      }
    }

    // Prune completed passengers older than 2 ticks to keep memory bounded in perpetual feeds
    if (run.passengers.length > 0) {
      let pruned = false;
      const kept = [];
      for (let i = 0; i < run.passengers.length; i++) {
        const p = run.passengers[i];
        if (p.alightTick !== null && tick - p.alightTick > 2) {
          run._paxById.delete(p.id);
          pruned = true;
        } else {
          kept.push(p);
        }
      }
      if (pruned) {
        run.passengers = kept;
        for (let e = 0; e < nE; e++) run.passengersByCar[e].length = 0;
        for (let f = 0; f < run.numFloors; f++) run.passengersByFloor[f].length = 0;
        for (let i = 0; i < kept.length; i++) {
          const p = kept[i];
          if (p.elevatorId >= 0 && p.elevatorId < nE) {
            run.passengersByCar[p.elevatorId].push(p);
            p._indexedCar = p.elevatorId;
          }
          if (p.source >= 1 && p.source <= run.numFloors) {
            run.passengersByFloor[p.source - 1].push(p);
            p._indexedFloor = p.source;
          }
        }
      }
    }

    // Append rejected rows if any
    if (Array.isArray(frame.rejected) && frame.rejected.length > 0) {
      for (let i = 0; i < frame.rejected.length; i++) {
        run.rejected.push(frame.rejected[i]);
      }
    }

    // Estimate live next-stop floor per car for destination beams
    for (let e = 0; e < nE; e++) {
      run.nextStopFloor[base + e] = _estimateLiveNextStop(
        run,
        e,
        Math.round(run.floorArr[base + e]),
        run.dirArr[base + e],
        run.doorArr[base + e]
      );
    }

    // Recompute live queue & riding depths for this tick
    let waitingNow = 0;
    let ridingNow = 0;
    const bankWaiting = new Uint32Array(run.numBanks);
    for (let i = 0; i < run.passengers.length; i++) {
      const p = run.passengers[i];
      if (p.alightTick !== null && tick >= p.alightTick) continue;
      if (p.boardTick !== null && tick >= p.boardTick) {
        ridingNow++;
      } else if (p.reqTick <= tick) {
        waitingNow++;
        if (p.bankId >= 0 && p.bankId < run.numBanks) bankWaiting[p.bankId]++;
      }
    }
    const m = frame.metrics || null;
    const waitVal = m && m.active_waiting != null ? m.active_waiting : waitingNow;
    const rideVal = m && m.active_riding != null ? m.active_riding : ridingNow;
    run.waitDepthPerTick[slot] = waitVal;
    run.rideDepthPerTick[slot] = rideVal;
    if (waitVal > run.maxQueueDepth) run.maxQueueDepth = waitVal;
    for (let b = 0; b < run.numBanks; b++) {
      run.waitDepthByBankPerTick[b][slot] = bankWaiting[b];
      if (bankWaiting[b] > run.maxQueueDepthByBank[b]) {
        run.maxQueueDepthByBank[b] = bankWaiting[b];
      }
    }

    if (m) {
      run.liveMetrics = {
        total_requested: m.total_requested != null ? m.total_requested : run._totalRequested,
        total_delivered: m.total_delivered != null ? m.total_delivered : run._totalDelivered,
        active_waiting: waitVal,
        active_riding: rideVal,
        missed_pickups: m.missed_pickups != null ? m.missed_pickups : run._missedCount,
        avg_wait: m.avg_wait != null ? m.avg_wait : null,
        p95_wait: m.p95_wait != null ? m.p95_wait : null,
        max_wait: m.max_wait != null ? m.max_wait : null,
        avg_total: m.avg_total != null ? m.avg_total : null,
        idle_share: m.idle_share != null ? m.idle_share : 0,
        throughput_per_100_ticks:
          m.throughput_per_100_ticks != null ? m.throughput_per_100_ticks : 0,
      };
      if (m.max_wait != null && m.max_wait > run.maxHistWait) run.maxHistWait = m.max_wait;
    } else {
      const sortedW = run.liveWaitSamples.slice().sort((a, b) => a - b);
      const sortedT = run.liveTotalSamples.slice().sort((a, b) => a - b);
      const avgW = sortedW.length ? sortedW.reduce((s, v) => s + v, 0) / sortedW.length : null;
      const avgT = sortedT.length ? sortedT.reduce((s, v) => s + v, 0) / sortedT.length : null;
      let totalIdle = 0;
      for (let b = 0; b < run.numBanks; b++) totalIdle += run._totalIdleTicksByBank[b];
      const totalCarTicks = Math.max(1, run.numElevators * run._ticksProcessed);
      const elapsed = Math.max(1, tick + 1);
      run.liveMetrics = {
        total_requested: run._totalRequested,
        total_delivered: run._totalDelivered,
        active_waiting: waitVal,
        active_riding: rideVal,
        missed_pickups: run._missedCount,
        avg_wait: avgW,
        p95_wait: percentile(sortedW, 95),
        max_wait: sortedW.length ? sortedW[sortedW.length - 1] : null,
        avg_total: avgT,
        idle_share: totalIdle / totalCarTicks,
        throughput_per_100_ticks: (run._totalDelivered * 100) / elapsed,
      };
    }
    if (Array.isArray(run.liveMetricsByTick)) {
      run.liveMetricsByTick[slot] = run.liveMetrics;
    }

    return run;
  }

  /**
   * Compute live KPI snapshot at continuous tick `u` purely from RunData (zero drift on backward scrub).
   */
  function computeSnapshot(run, u, opts = {}) {
    const activeBank = opts.activeBank != null ? opts.activeBank : -1;
    const maxWorst = opts.maxWorst != null ? opts.maxWorst : 10;
    const tickOffset = run.tickOffset || 0;
    const clampedU = Math.max(tickOffset, Math.min(run.maxTick, Number.isFinite(u) ? u : tickOffset));
    const t0 = Math.min(run.maxTick, Math.floor(clampedU));
    const slot0 = Math.max(0, Math.min(Math.max(0, run.numTicks - 1), t0 - tickOffset));

    const floorQueue = new Int32Array(run.numFloors);
    const floorMaxWait = new Float32Array(run.numFloors);

    const waits = [];
    const totals = [];
    const activeWaiters = [];

    const bankStats = run.banks.map((b) => ({
      bank: b,
      waiting: 0,
      riding: 0,
      delivered: 0,
      totalPax: 0,
      waits: [],
      avgWait: null,
      maxWait: 0,
      missed: 0,
      curLoad: 0,
      capSum: Math.max(1, b.elevator_ids.length * run.capacity),
      loadPct: 0,
      idlePct: 0,
    }));

    // Live elevator loads per bank at tick t0
    const base0 = slot0 * run.numElevators;
    for (let e = 0; e < run.numElevators; e++) {
      const bId = run.shafts[e] ? run.shafts[e].bank_id : 0;
      bankStats[bId].curLoad += run.loadArr[base0 + e];
    }

    // Missed pickups up to tick t0
    let missedTotal = 0;
    if (run.isLive && run._missedByBank) {
      for (let b = 0; b < run.numBanks; b++) {
        bankStats[b].missed = run._missedByBank[b];
        if (activeBank < 0 || b === activeBank) missedTotal += run._missedByBank[b];
      }
    } else {
      for (let i = 0; i < run.missedEvents.length; i++) {
        const me = run.missedEvents[i];
        if (me.tick > t0) continue;
        if (bankStats[me.bankId]) bankStats[me.bankId].missed++;
        if (activeBank < 0 || me.bankId === activeBank) missedTotal++;
      }
    }

    let waitingTotal = 0;
    let ridingTotal = 0;
    let doneTotal = 0;
    let scopedTotalPax = 0;
    let maxWaitLive = 0;
    let maxTotalLive = 0;
    let waitSum = 0;
    let totalSum = 0;
    const worstCandidates = [];

    for (let i = 0; i < run.passengers.length; i++) {
      const p = run.passengers[i];
      const bs = bankStats[p.bankId];
      if (bs) bs.totalPax++;
      const inScope = activeBank < 0 || p.bankId === activeBank;
      if (inScope) scopedTotalPax++;
      if (p.reqTick > clampedU) continue;

      if (p.alightTick !== null && clampedU >= p.alightTick) {
        const w = p.boardTick !== null ? p.boardTick - p.reqTick : 0;
        const tot = p.alightTick - p.reqTick;
        if (bs) {
          bs.delivered++;
          bs.waits.push(w);
          if (w > bs.maxWait) bs.maxWait = w;
        }
        if (inScope) {
          doneTotal++;
          waits.push(w);
          waitSum += w;
          totals.push(tot);
          totalSum += tot;
          if (w > maxWaitLive) maxWaitLive = w;
          if (tot > maxTotalLive) maxTotalLive = tot;
          worstCandidates.push({ p, wait: w, status: "DONE" });
        }
      } else if (p.boardTick !== null && clampedU >= p.boardTick) {
        const w = p.boardTick - p.reqTick;
        if (bs) {
          bs.riding++;
          bs.waits.push(w);
          if (w > bs.maxWait) bs.maxWait = w;
        }
        if (inScope) {
          ridingTotal++;
          waits.push(w);
          waitSum += w;
          if (w > maxWaitLive) maxWaitLive = w;
          worstCandidates.push({ p, wait: w, status: "RIDE" });
        }
      } else {
        const w = Math.max(0, clampedU - p.reqTick);
        if (bs) {
          bs.waiting++;
          if (w > bs.maxWait) bs.maxWait = w;
        }
        if (inScope) {
          waitingTotal++;
          activeWaiters.push(w);
          if (w > maxWaitLive) maxWaitLive = w;
          const fIdx = p.source - 1;
          if (fIdx >= 0 && fIdx < run.numFloors) {
            floorQueue[fIdx]++;
            if (w > floorMaxWait[fIdx]) floorMaxWait[fIdx] = w;
          }
          worstCandidates.push({ p, wait: w, status: "WAIT" });
        }
      }
    }

    const slotMetrics =
      run.isLive && Array.isArray(run.liveMetricsByTick)
        ? run.liveMetricsByTick[slot0] || run.liveMetrics
        : run.liveMetrics;

    if (run.isLive && activeBank < 0) {
      waits.length = 0;
      if (!slotMetrics || slotMetrics.avg_wait != null) {
        for (let i = 0; i < run.liveWaitSamples.length; i++) waits.push(run.liveWaitSamples[i]);
      }
      totals.length = 0;
      if (!slotMetrics || slotMetrics.avg_total != null) {
        for (let i = 0; i < run.liveTotalSamples.length; i++) totals.push(run.liveTotalSamples[i]);
      }
    }
    waits.sort((a, b) => a - b);
    totals.sort((a, b) => a - b);
    worstCandidates.sort((a, b) => b.wait - a.wait || a.p.reqTick - b.p.reqTick);

    let avgWait = waits.length ? waits.reduce((s, v) => s + v, 0) / waits.length : null;
    const medianWait = percentile(waits, 50);
    let p95Wait = percentile(waits, 95);
    let avgTotal = totals.length ? totals.reduce((s, v) => s + v, 0) / totals.length : null;
    const medianTotal = percentile(totals, 50);
    const p95Total = percentile(totals, 95);

    // Idle share up to tick t0 (counts both IDLE and REPOSITIONING, matching SPEC.md)
    let idleTicks = 0;
    let totalCarTicks = 0;
    let globalWaiting = 0;
    let globalRiding = 0;
    let globalDelivered = 0;
    const elapsedForIdle = run.isLive ? Math.max(1, run._ticksProcessed || 1) : t0 + 1;
    for (let b = 0; b < run.numBanks; b++) {
      const bs = bankStats[b];
      globalWaiting += bs.waiting;
      globalRiding += bs.riding;
      globalDelivered += bs.delivered;
      const bCarTicks = Math.max(1, bs.bank.elevator_ids.length * elapsedForIdle);
      const bIdle = run.idleCumByBank[b][slot0] || 0;
      bs.idlePct = (bIdle / bCarTicks) * 100;
      bs.loadPct = Math.round((bs.curLoad / bs.capSum) * 100);
      if (bs.waits.length > 0) {
        let s = 0;
        for (let k = 0; k < bs.waits.length; k++) s += bs.waits[k];
        bs.avgWait = s / bs.waits.length;
      }
      if (activeBank >= 0 && b !== activeBank) continue;
      idleTicks += bIdle;
      totalCarTicks += bs.bank.elevator_ids.length * elapsedForIdle;
    }
    let idlePct = totalCarTicks > 0 ? (idleTicks / totalCarTicks) * 100 : 0;
    let throughputPer100 = 0;
    let totalPaxOut = run.passengers.length;

    if (run.isLive && slotMetrics && activeBank < 0) {
      const lm = slotMetrics;
      doneTotal = lm.total_delivered;
      globalDelivered = lm.total_delivered;
      scopedTotalPax = lm.total_requested;
      totalPaxOut = lm.total_requested;
      waitingTotal = lm.active_waiting;
      globalWaiting = lm.active_waiting;
      ridingTotal = lm.active_riding;
      globalRiding = lm.active_riding;
      missedTotal = lm.missed_pickups;
      avgWait = lm.avg_wait != null ? lm.avg_wait : null;
      p95Wait = lm.p95_wait != null ? lm.p95_wait : null;
      if (lm.max_wait != null && lm.max_wait > maxWaitLive) maxWaitLive = lm.max_wait;
      avgTotal = lm.avg_total != null ? lm.avg_total : null;
      if (lm.idle_share != null) idlePct = lm.idle_share * 100;
      throughputPer100 = lm.throughput_per_100_ticks || 0;
    }

    return {
      u: clampedU,
      t0,
      activeBank,
      waits,
      totals,
      activeWaiters,
      floorQueue,
      floorMaxWait,
      bankStats,
      missedTotal,
      waitingTotal,
      ridingTotal,
      doneTotal,
      globalWaiting,
      globalRiding,
      globalDelivered,
      scopedTotalPax,
      totalPax: totalPaxOut,
      avgWait,
      medianWait,
      p95Wait,
      maxWaitLive,
      avgTotal,
      medianTotal,
      p95Total,
      maxTotalLive,
      idlePct,
      throughputPer100,
      worstTop: worstCandidates.slice(0, maxWorst),
    };
  }

  /**
   * Compute KPI deltas (B - A) for Stage 2 comparison mode.
   */
  function computeKpiDeltas(snapA, snapB) {
    const diff = (a, b) => (a != null && b != null ? b - a : null);
    return {
      avgWait: diff(snapA.avgWait, snapB.avgWait),
      p95Wait: diff(snapA.p95Wait, snapB.p95Wait),
      maxWaitLive: diff(snapA.maxWaitLive, snapB.maxWaitLive),
      avgTotal: diff(snapA.avgTotal, snapB.avgTotal),
      p95Total: diff(snapA.p95Total, snapB.p95Total),
      missedTotal: snapB.missedTotal - snapA.missedTotal,
      idlePct: snapB.idlePct - snapA.idlePct,
      doneTotal: snapB.doneTotal - snapA.doneTotal,
      waitingTotal: snapB.waitingTotal - snapA.waitingTotal,
    };
  }

  // ---- Pure 2D Canvas Primitives ----

  function prepCanvas(canvas) {
    if (!canvas || canvas.offsetParent === null) return null;
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const w = canvas.clientWidth;
    const h = canvas.clientHeight;
    if (w < 8 || h < 8) return null;
    const rw = Math.round(w * dpr);
    const rh = Math.round(h * dpr);
    if (canvas.width !== rw || canvas.height !== rh) {
      canvas.width = rw;
      canvas.height = rh;
    }
    const ctx = canvas.getContext("2d");
    ctx.save();
    ctx.scale(dpr, dpr);
    ctx.clearRect(0, 0, w, h);
    return { ctx, w, h };
  }

  function drawTimeSpace(canvas, run, u, opts = {}) {
    const p = prepCanvas(canvas);
    if (!p) return null;
    const { ctx, w, h } = p;
    const activeBank = opts.activeBank != null ? opts.activeBank : -1;
    const selectedCar = opts.selectedCar != null ? opts.selectedCar : -1;
    const tickOffset = run.tickOffset || 0;
    const minTickAxis = opts.minTickAxis != null ? opts.minTickAxis : tickOffset;
    const maxTickAxis = opts.maxTickAxis != null ? opts.maxTickAxis : run.maxTick;
    const spanTicks = Math.max(1, maxTickAxis - minTickAxis);
    const clampedU = Math.max(tickOffset, Math.min(run.maxTick, u));
    const sharedU = Math.max(minTickAxis, Math.min(maxTickAxis, u));

    const padL = 30;
    const padR = 10;
    const padT = 8;
    const padB = 18;
    const pw = Math.max(30, w - padL - padR);
    const ph = Math.max(24, h - padT - padB);
    const xDenom = spanTicks;
    const yDenom = Math.max(1, run.numFloors - 1);

    // Subtle horizontal floor reference lines
    ctx.strokeStyle = "rgba(148, 163, 184, 0.13)";
    ctx.lineWidth = 1;
    const rawMarks =
      run.numFloors <= 4
        ? Array.from({ length: run.numFloors }, (_, i) => i + 1)
        : [1, Math.round(run.numFloors * 0.33), Math.round(run.numFloors * 0.66), run.numFloors];
    const fMarks = Array.from(new Set(rawMarks));
    for (let i = 0; i < fMarks.length; i++) {
      const fl = fMarks[i];
      const y = padT + ph * (1 - (fl - 1) / yDenom);
      ctx.beginPath();
      ctx.moveTo(padL, y);
      ctx.lineTo(w - padR, y);
      ctx.stroke();
      ctx.fillStyle = fl === 1 ? "#fbbf24" : "#64748b";
      ctx.font = "600 9px ui-monospace, SFMono-Regular, Menlo, monospace";
      ctx.textAlign = "right";
      ctx.textBaseline = "middle";
      ctx.fillText(`F${fl}`, padL - 4, y);
    }

    // X-axis tick labels
    const tickMarks = maxTickAxis <= minTickAxis ? [0] : [0, 0.25, 0.5, 0.75, 1];
    for (let k = 0; k < tickMarks.length; k++) {
      const frac = tickMarks[k];
      const tk = Math.round(minTickAxis + frac * (maxTickAxis - minTickAxis));
      const x = padL + frac * pw;
      ctx.fillStyle = "#64748b";
      ctx.font = "600 9px ui-monospace, SFMono-Regular, Menlo, monospace";
      ctx.textAlign = k === 0 ? "left" : k === tickMarks.length - 1 ? "right" : "center";
      ctx.textBaseline = "alphabetic";
      ctx.fillText(`t${tk}`, x, h - 4);
    }

    // Active bank filter takes precedence over a selected car in a different bank
    const effectiveSelectedCar =
      selectedCar >= 0 &&
      selectedCar < run.numElevators &&
      (activeBank < 0 ||
        (run.shafts[selectedCar] && run.shafts[selectedCar].bank_id === activeBank))
        ? selectedCar
        : -1;

    // Select cars to draw: NEVER drop cars in unfiltered view; decimate time axis instead
    let cars;
    if (activeBank >= 0 && run.banks[activeBank]) {
      cars = run.banks[activeBank].elevator_ids.slice();
    } else if (effectiveSelectedCar >= 0 && run.shafts[effectiveSelectedCar]) {
      const bId = run.shafts[effectiveSelectedCar].bank_id;
      cars = run.banks[bId].elevator_ids.slice();
    } else {
      cars = Array.from({ length: run.numElevators }, (_, i) => i);
    }

    // Draw selected car last so it always sits cleanly on top
    if (effectiveSelectedCar >= 0) {
      cars.sort((a, b) => (a === effectiveSelectedCar ? 1 : b === effectiveSelectedCar ? -1 : a - b));
    }

    const usePerCarColors = run.numBanks === 1 && run.numElevators <= 12;
    const tStart = Math.max(tickOffset, minTickAxis);
    const t0 = Math.min(run.maxTick, Math.floor(clampedU));
    const t1 = Math.min(run.maxTick, t0 + 1);
    const slot0 = Math.max(0, Math.min(Math.max(0, run.numTicks - 1), t0 - tickOffset));
    const slot1 = Math.max(0, Math.min(Math.max(0, run.numTicks - 1), t1 - tickOffset));
    const alpha = clampedU - t0;
    const tStep = Math.max(1, Math.floor(Math.max(t0 - tStart, maxTickAxis - minTickAxis) / 280));
    const largeFleet = cars.length > 16;
    const veryLargeFleet = cars.length > 24;

    for (let i = 0; i < cars.length; i++) {
      const e = cars[i];
      const bId = run.shafts[e].bank_id;
      const isSel = e === effectiveSelectedCar;
      const baseColor = usePerCarColors
        ? ELEVATOR_PALETTE[e % ELEVATOR_PALETTE.length]
        : run.banks[bId].color;

      ctx.strokeStyle = isSel ? "#ffffff" : baseColor;
      ctx.lineWidth = isSel
        ? 2.4
        : activeBank >= 0 || usePerCarColors
        ? 1.45
        : veryLargeFleet
        ? 0.9
        : 1.15;
      ctx.globalAlpha =
        effectiveSelectedCar >= 0
          ? isSel
            ? 1.0
            : largeFleet
            ? 0.16
            : 0.22
          : activeBank >= 0 || usePerCarColors
          ? 0.85
          : largeFleet
          ? 0.42
          : 0.68;

      const fEnd =
        run.floorArr[slot0 * run.numElevators + e] +
        (run.floorArr[slot1 * run.numElevators + e] - run.floorArr[slot0 * run.numElevators + e]) *
          alpha;
      const xEnd =
        padL + (maxTickAxis <= minTickAxis ? 0 : ((clampedU - minTickAxis) / xDenom) * pw);
      const yEnd = padT + ph * (1 - (fEnd - 1) / yDenom);

      if (t0 <= tStart && alpha < 1e-4) {
        ctx.fillStyle = isSel ? "#ffffff" : baseColor;
        ctx.beginPath();
        ctx.arc(xEnd, yEnd, isSel ? 3.5 : 2.5, 0, Math.PI * 2);
        ctx.fill();
      } else {
        ctx.beginPath();
        let moved = false;
        for (let t = tStart; t <= t0; t += tStep) {
          const sl = Math.max(0, Math.min(run.numTicks - 1, t - tickOffset));
          const x = padL + ((t - minTickAxis) / xDenom) * pw;
          const fl = run.floorArr[sl * run.numElevators + e];
          const y = padT + ph * (1 - (fl - 1) / yDenom);
          if (!moved) {
            ctx.moveTo(x, y);
            moved = true;
          } else {
            ctx.lineTo(x, y);
          }
        }
        if ((t0 - tStart) % tStep !== 0) {
          const xLast = padL + ((t0 - minTickAxis) / xDenom) * pw;
          const flLast = run.floorArr[slot0 * run.numElevators + e];
          ctx.lineTo(xLast, padT + ph * (1 - (flLast - 1) / yDenom));
        }
        if (alpha > 1e-4) {
          ctx.lineTo(xEnd, yEnd);
        }
        ctx.stroke();

        if (isSel || cars.length <= 10) {
          ctx.fillStyle = isSel ? "#ffffff" : baseColor;
          ctx.beginPath();
          ctx.arc(xEnd, yEnd, isSel ? 3.3 : 2.1, 0, Math.PI * 2);
          ctx.fill();
        }
      }
    }
    ctx.globalAlpha = 1.0;

    // Subtle shaded region after run.maxTick when plotted on a longer shared comparison axis
    if (!run.isLive && maxTickAxis > run.maxTick && maxTickAxis > minTickAxis) {
      const endX = padL + ((run.maxTick - minTickAxis) / xDenom) * pw;
      ctx.fillStyle = "rgba(15, 23, 42, 0.42)";
      ctx.fillRect(endX, padT, Math.max(0, w - padR - endX), ph);
      ctx.save();
      ctx.setLineDash([3, 3]);
      ctx.strokeStyle = "rgba(148, 163, 184, 0.42)";
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(endX, padT);
      ctx.lineTo(endX, padT + ph);
      ctx.stroke();
      ctx.restore();
    }

    // Crisp vertical playhead line (aligned to shared axis in comparison mode)
    const px =
      padL + (maxTickAxis <= minTickAxis ? 0 : ((sharedU - minTickAxis) / xDenom) * pw);
    ctx.strokeStyle = "#f8fafc";
    ctx.lineWidth = 1.3;
    ctx.beginPath();
    ctx.moveTo(px, padT);
    ctx.lineTo(px, padT + ph);
    ctx.stroke();

    ctx.restore();
    return {
      carsDrawn: cars.length,
      totalCars: run.numElevators,
      plotLeft: padL,
      plotRight: w - padR,
      plotWidth: pw,
      minTickAxis,
      maxTickAxis,
    };
  }

  function drawHistogram(canvas, run, snapshot, opts = {}) {
    const p = prepCanvas(canvas);
    if (!p) return;
    const { ctx, w, h } = p;
    const isWait = (opts.metric || "wait") === "wait";
    const data = isWait ? snapshot.waits : snapshot.totals;
    const maxVal = Math.max(1, isWait ? run.maxHistWait : run.maxHistTotal);
    const avgVal = isWait ? snapshot.avgWait : snapshot.avgTotal;
    const p95Val = isWait ? snapshot.p95Wait : snapshot.p95Total;

    const padL = 8;
    const padR = 8;
    const padT = 20;
    const padB = 18;
    const pw = Math.max(24, w - padL - padR);
    const ph = Math.max(20, h - padT - padB);

    // Baseline
    ctx.strokeStyle = "rgba(148, 163, 184, 0.2)";
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(padL, padT + ph + 0.5);
    ctx.lineTo(w - padR, padT + ph + 0.5);
    ctx.stroke();

    if (!data || data.length === 0) {
      ctx.fillStyle = "#64748b";
      ctx.font = "600 10px -apple-system, BlinkMacSystemFont, Segoe UI, sans-serif";
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.fillText(
        isWait ? "No boardings yet at this tick" : "No completed trips yet",
        padL + pw * 0.5,
        padT + ph * 0.5
      );
      ctx.restore();
      return;
    }

    const bins = w < 180 ? 10 : 14;
    const counts = new Int32Array(bins);
    let peak = 1;
    for (let i = 0; i < data.length; i++) {
      const frac = Math.max(0, Math.min(0.999999, data[i] / maxVal));
      const b = Math.floor(frac * bins);
      counts[b]++;
      if (counts[b] > peak) peak = counts[b];
    }

    const bw = pw / bins;
    for (let b = 0; b < bins; b++) {
      if (counts[b] === 0) continue;
      const bh = Math.max(2, (counts[b] / peak) * ph);
      ctx.fillStyle = urgencyHex(b / Math.max(1, bins - 1));
      ctx.fillRect(padL + b * bw + 1, padT + ph - bh, Math.max(2, bw - 2), bh);
    }

    // Dashed vertical AVG & P95 markers with label collision avoidance
    const avgX = avgVal != null ? padL + Math.min(1, avgVal / maxVal) * pw : null;
    const p95X = p95Val != null ? padL + Math.min(1, p95Val / maxVal) * pw : null;
    const labelsClose = avgX != null && p95X != null && Math.abs(p95X - avgX) < 58;

    const drawMarker = (x, val, label, col, labelY) => {
      if (x == null || val == null) return;
      ctx.save();
      ctx.setLineDash([3, 3]);
      ctx.strokeStyle = col;
      ctx.lineWidth = 1.3;
      ctx.beginPath();
      ctx.moveTo(x, padT - 3);
      ctx.lineTo(x, padT + ph);
      ctx.stroke();
      ctx.restore();

      ctx.fillStyle = col;
      ctx.font = "700 8.5px ui-monospace, SFMono-Regular, Menlo, monospace";
      const alignRight = x > w * 0.72;
      ctx.textAlign = alignRight ? "right" : "left";
      ctx.textBaseline = "alphabetic";
      ctx.fillText(`${label} ${Math.round(val)}t`, alignRight ? x - 3 : x + 3, labelY);
    };

    drawMarker(avgX, avgVal, "AVG", "#38bdf8", 10);
    drawMarker(p95X, p95Val, "P95", "#f87171", labelsClose ? 19 : 10);

    // Axis bounds
    ctx.fillStyle = "#64748b";
    ctx.font = "600 8.5px ui-monospace, SFMono-Regular, Menlo, monospace";
    ctx.textAlign = "left";
    ctx.textBaseline = "alphabetic";
    ctx.fillText("0t", padL, h - 4);
    ctx.textAlign = "center";
    ctx.fillText(`n=${data.length}`, padL + pw * 0.5, h - 4);
    ctx.textAlign = "right";
    ctx.fillText(`${Math.round(maxVal)}t`, w - padR, h - 4);

    ctx.restore();
  }

  function drawQueueTrend(canvas, run, u, opts = {}) {
    const p = prepCanvas(canvas);
    if (!p) return null;
    const { ctx, w, h } = p;
    const activeBank = opts.activeBank != null ? opts.activeBank : -1;
    const tickOffset = run.tickOffset || 0;
    const minTickAxis = opts.minTickAxis != null ? opts.minTickAxis : tickOffset;
    const maxTickAxis = opts.maxTickAxis != null ? opts.maxTickAxis : run.maxTick;
    const spanTicks = Math.max(1, maxTickAxis - minTickAxis);
    const sharedU = Math.max(minTickAxis, Math.min(maxTickAxis, u));

    const padL = 24;
    const padR = 8;
    const padT = 15;
    const padB = 18;
    const pw = Math.max(24, w - padL - padR);
    const ph = Math.max(20, h - padT - padB);
    const xDenom = spanTicks;

    const queueArr =
      activeBank >= 0 && run.waitDepthByBankPerTick[activeBank]
        ? run.waitDepthByBankPerTick[activeBank]
        : run.waitDepthPerTick;
    const maxQ =
      activeBank >= 0 && run.maxQueueDepthByBank[activeBank]
        ? run.maxQueueDepthByBank[activeBank]
        : run.maxQueueDepth;
    const activeArr =
      activeBank >= 0 && run.activeCarsByBankPerTick[activeBank]
        ? run.activeCarsByBankPerTick[activeBank]
        : run.activeCarsPerTick;
    const carDenom = Math.max(
      1,
      activeBank >= 0 && run.banks[activeBank]
        ? run.banks[activeBank].elevator_ids.length
        : run.numElevators
    );

    const tStep = run.numTicks > 900 ? Math.max(2, Math.floor(run.numTicks / 450)) : 1;
    const lastSlot = Math.max(0, run.numTicks - 1);
    const singlePoint = run.numTicks <= 1 || maxTickAxis <= minTickAxis;

    // Waiting queue area
    ctx.fillStyle = "rgba(245, 158, 11, 0.22)";
    ctx.strokeStyle = "#f59e0b";
    ctx.lineWidth = 1.4;
    ctx.beginPath();
    ctx.moveTo(padL, padT + ph);
    if (singlePoint) {
      const y0 = padT + ph * (1 - (queueArr[0] || 0) / maxQ);
      ctx.lineTo(padL, y0);
      ctx.lineTo(padL + pw, y0);
    } else {
      for (let s = 0; s < run.numTicks; s += tStep) {
        const tAbs = tickOffset + s;
        const x = padL + ((tAbs - minTickAxis) / xDenom) * pw;
        const y = padT + ph * (1 - queueArr[s] / maxQ);
        ctx.lineTo(x, y);
      }
      const xEnd = padL + ((run.maxTick - minTickAxis) / xDenom) * pw;
      ctx.lineTo(xEnd, padT + ph * (1 - queueArr[lastSlot] / maxQ));
    }
    ctx.lineTo(
      padL + (singlePoint ? pw : ((run.maxTick - minTickAxis) / xDenom) * pw),
      padT + ph
    );
    ctx.closePath();
    ctx.fill();

    // Waiting queue stroke
    ctx.beginPath();
    if (singlePoint) {
      const y0 = padT + ph * (1 - (queueArr[0] || 0) / maxQ);
      ctx.moveTo(padL, y0);
      ctx.lineTo(padL + pw, y0);
    } else {
      for (let s = 0; s < run.numTicks; s += tStep) {
        const tAbs = tickOffset + s;
        const x = padL + ((tAbs - minTickAxis) / xDenom) * pw;
        const y = padT + ph * (1 - queueArr[s] / maxQ);
        if (s === 0) ctx.moveTo(x, y);
        else ctx.lineTo(x, y);
      }
      ctx.lineTo(
        padL + ((run.maxTick - minTickAxis) / xDenom) * pw,
        padT + ph * (1 - queueArr[lastSlot] / maxQ)
      );
    }
    ctx.stroke();

    // Active fleet % curve
    ctx.strokeStyle = "#38bdf8";
    ctx.lineWidth = 1.25;
    ctx.beginPath();
    if (singlePoint) {
      const util0 = (activeArr[0] || 0) / carDenom;
      const y0 = padT + ph * (1 - util0);
      ctx.moveTo(padL, y0);
      ctx.lineTo(padL + pw, y0);
    } else {
      for (let s = 0; s < run.numTicks; s += tStep) {
        const tAbs = tickOffset + s;
        const x = padL + ((tAbs - minTickAxis) / xDenom) * pw;
        const util = activeArr[s] / carDenom;
        const y = padT + ph * (1 - util);
        if (s === 0) ctx.moveTo(x, y);
        else ctx.lineTo(x, y);
      }
      ctx.lineTo(
        padL + ((run.maxTick - minTickAxis) / xDenom) * pw,
        padT + ph * (1 - activeArr[lastSlot] / carDenom)
      );
    }
    ctx.stroke();

    // Playhead
    const px =
      padL + (maxTickAxis <= minTickAxis ? 0 : ((sharedU - minTickAxis) / xDenom) * pw);
    ctx.strokeStyle = "#f8fafc";
    ctx.lineWidth = 1.2;
    ctx.beginPath();
    ctx.moveTo(px, padT);
    ctx.lineTo(px, padT + ph);
    ctx.stroke();

    // Axis labels + legend
    ctx.fillStyle = "#64748b";
    ctx.font = "600 8.5px ui-monospace, SFMono-Regular, Menlo, monospace";
    ctx.textAlign = "right";
    ctx.textBaseline = "middle";
    ctx.fillText(String(maxQ), padL - 3, padT + 2);
    ctx.fillText("0", padL - 3, padT + ph);

    ctx.textAlign = "left";
    ctx.textBaseline = "alphabetic";
    ctx.fillStyle = "#f59e0b";
    ctx.fillText("■ Queue", padL, 10);
    ctx.fillStyle = "#38bdf8";
    ctx.fillText("— Active%", padL + 48, 10);

    ctx.fillStyle = "#64748b";
    ctx.textAlign = "left";
    ctx.fillText(`t${minTickAxis}`, padL, h - 4);
    ctx.textAlign = "right";
    ctx.fillText(`t${maxTickAxis}`, w - padR, h - 4);

    ctx.restore();
    return {
      plotLeft: padL,
      plotRight: w - padR,
      plotWidth: pw,
      minTickAxis,
      maxTickAxis,
    };
  }

  function drawShaftMatrix(canvas, run, u, snapshot, opts = {}) {
    const p = prepCanvas(canvas);
    if (!p) return { carBoxes: [], bankHeaders: [], queueBars: [] };
    const { ctx, w, h } = p;
    const activeBank = opts.activeBank != null ? opts.activeBank : -1;
    const rawSelectedCar = opts.selectedCar != null ? opts.selectedCar : -1;
    const selectedCar =
      rawSelectedCar >= 0 &&
      rawSelectedCar < run.numElevators &&
      (activeBank < 0 ||
        (run.shafts[rawSelectedCar] && run.shafts[rawSelectedCar].bank_id === activeBank))
        ? rawSelectedCar
        : -1;
    const tickOffset = run.tickOffset || 0;
    const clampedU = Math.max(tickOffset, Math.min(run.maxTick, u));
    const t0 = Math.min(run.maxTick, Math.floor(clampedU));
    const t1 = Math.min(run.maxTick, t0 + 1);
    const slot0 = Math.max(0, Math.min(Math.max(0, run.numTicks - 1), t0 - tickOffset));
    const slot1 = Math.max(0, Math.min(Math.max(0, run.numTicks - 1), t1 - tickOffset));
    const alpha = clampedU - t0;

    const padL = 30;
    const padR = 54;
    const padT = 24;
    const padB = 10;
    const plotW = Math.max(40, w - padL - padR);
    const plotH = Math.max(40, h - padT - padB);
    const floorStep = plotH / run.numFloors;

    const visBanks = activeBank >= 0 && run.banks[activeBank] ? [run.banks[activeBank]] : run.banks;
    let totalVisCars = 0;
    for (let i = 0; i < visBanks.length; i++) totalVisCars += visBanks[i].elevator_ids.length;
    const bankGapPx = visBanks.length > 1 ? 8 : 0;
    const usableW = Math.max(10, plotW - bankGapPx * (visBanks.length - 1));
    const colW = usableW / Math.max(1, totalVisCars);

    // Floor grid, lobby highlight, and right-margin floor queue heatbars
    const queueBars = [];
    const labelStep = run.numFloors <= 15 ? 1 : run.numFloors <= 50 ? 5 : 10;
    for (let f = 1; f <= run.numFloors; f++) {
      const y = padT + plotH - f * floorStep;
      const isLobby = f === 1;
      if (isLobby || f % 5 === 0) {
        ctx.fillStyle = isLobby ? "rgba(245, 158, 11, 0.14)" : "rgba(148, 163, 184, 0.06)";
        ctx.fillRect(padL, y, plotW, Math.max(1, floorStep));
      }
      if (isLobby || f === run.numFloors || f % labelStep === 0) {
        ctx.fillStyle = isLobby ? "#fbbf24" : "#64748b";
        ctx.font = "600 9px ui-monospace, SFMono-Regular, Menlo, monospace";
        ctx.textAlign = "right";
        ctx.textBaseline = "middle";
        ctx.fillText(`F${f}`, padL - 4, y + floorStep * 0.5);
      }

      const q = snapshot.floorQueue[f - 1];
      if (q > 0) {
        const barW = Math.min(padR - 10, 3 + q * 2.6);
        const mw = snapshot.floorMaxWait[f - 1];
        ctx.fillStyle = urgencyHex(mw / run.waitUrgencyScale);
        ctx.fillRect(padL + plotW + 5, y + 0.5, barW, Math.max(2, floorStep - 1));
        queueBars.push({
          x: padL + plotW + 2,
          y: y - 1,
          w: padR - 4,
          h: Math.max(5, floorStep + 2),
          floor: f,
          count: q,
          maxWait: mw,
        });
      }
    }

    ctx.fillStyle = "#64748b";
    ctx.font = "700 8.5px -apple-system, BlinkMacSystemFont, Segoe UI, sans-serif";
    ctx.textAlign = "left";
    ctx.textBaseline = "middle";
    ctx.fillText("QUEUE", padL + plotW + 5, 11);

    const carBoxes = [];
    const bankHeaders = [];
    let curX = padL;

    for (let bi = 0; bi < visBanks.length; bi++) {
      const bk = visBanks[bi];
      const bw = bk.elevator_ids.length * colW;

      // Served-zone backdrop
      const yTop = padT + plotH - bk.max_zone_floor * floorStep;
      const yBot = padT + plotH - (bk.min_zone_floor - 1) * floorStep;
      ctx.fillStyle = bk.color + "18";
      ctx.fillRect(curX, yTop, bw, Math.max(2, yBot - yTop));
      ctx.strokeStyle = bk.color + "55";
      ctx.lineWidth = 1;
      ctx.strokeRect(curX + 0.5, yTop + 0.5, Math.max(1, bw - 1), Math.max(2, yBot - yTop) - 1);

      // Bank header bar (clickable)
      ctx.fillStyle = bk.color + "28";
      ctx.fillRect(curX, 3, bw, 16);
      ctx.fillStyle = bk.color;
      ctx.fillRect(curX, 3, bw, 2);
      ctx.fillStyle = "#f8fafc";
      ctx.font = "700 9.5px ui-monospace, SFMono-Regular, Menlo, monospace";
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      const headerTxt = bw > 95 ? `${bk.short} · ${bk.band_label}` : bk.short;
      ctx.fillText(headerTxt, curX + bw * 0.5, 12);
      bankHeaders.push({ x: curX, y: 3, w: bw, h: 16, bankId: bk.id });

      for (let s = 0; s < bk.elevator_ids.length; s++) {
        const e = bk.elevator_ids[s];
        const sx = curX + s * colW;
        const cx = sx + colW * 0.5;

        // Subtle shaft centerline
        ctx.strokeStyle = "rgba(148, 163, 184, 0.14)";
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.moveTo(cx, padT);
        ctx.lineTo(cx, padT + plotH);
        ctx.stroke();

        // Car interpolated position & status
        const f0 = run.floorArr[slot0 * run.numElevators + e];
        const f1 = run.floorArr[slot1 * run.numElevators + e];
        const fl = f0 + (f1 - f0) * alpha;
        const load = run.loadArr[slot0 * run.numElevators + e];
        const dc = run.doorArr[slot0 * run.numElevators + e];
        const dir = run.dirArr[slot0 * run.numElevators + e];
        const hasZeroDwell =
          run.phaseRuns.zeroDwellFlash[e][slot0] === 1 && (f0 === f1 || alpha < 0.25);

        const carH = Math.max(5, Math.min(26, floorStep * 0.9));
        const carW = Math.max(3, Math.min(44, colW - 2));
        const cy = padT + plotH - fl * floorStep + (floorStep - carH) * 0.5;

        ctx.fillStyle = loadHex(run.capacity > 0 ? load / run.capacity : 0, dc);
        ctx.fillRect(cx - carW * 0.5, cy, carW, carH);

        // Door-phase active border (including zero-dwell flash)
        if (
          dc === DOOR_CODES.OPENING ||
          dc === DOOR_CODES.ALIGHTING ||
          dc === DOOR_CODES.BOARDING ||
          dc === DOOR_CODES.CLOSING ||
          hasZeroDwell
        ) {
          ctx.strokeStyle =
            dc === DOOR_CODES.BOARDING || hasZeroDwell
              ? "#10b981"
              : dc === DOOR_CODES.ALIGHTING
              ? "#38bdf8"
              : "#f59e0b";
          ctx.lineWidth = 1.5;
          ctx.strokeRect(cx - carW * 0.5, cy, carW, carH);
        }

        // Selected car white highlight frame + target stop ticks along its shaft column
        if (e === selectedCar) {
          const destInfo = getCarDestinationsAtTick(run, e, clampedU);
          if (destInfo.nextStop > 0 && destInfo.nextStop !== Math.round(f0)) {
            const targetY = padT + plotH - (destInfo.nextStop - 0.5) * floorStep;
            ctx.save();
            ctx.setLineDash([3, 2]);
            ctx.strokeStyle = "rgba(56, 189, 248, 0.78)";
            ctx.lineWidth = 1.4;
            ctx.beginPath();
            ctx.moveTo(cx, cy + carH * 0.5);
            ctx.lineTo(cx, targetY);
            ctx.stroke();
            ctx.restore();
          }
          const tickW = Math.max(4, Math.min(carW + 2, colW - 1));
          for (let k = 0; k < destInfo.pickupFloors.length; k++) {
            const ty = padT + plotH - (destInfo.pickupFloors[k] - 0.5) * floorStep;
            ctx.fillStyle = "#f59e0b";
            ctx.fillRect(cx - tickW * 0.5, ty - 1.5, tickW, 3);
          }
          for (let k = 0; k < destInfo.onboardDests.length; k++) {
            const ty = padT + plotH - (destInfo.onboardDests[k] - 0.5) * floorStep;
            ctx.fillStyle = "#34d399";
            ctx.fillRect(cx - tickW * 0.5, ty - 1.5, tickW, 3);
          }
          ctx.strokeStyle = "#ffffff";
          ctx.lineWidth = 2;
          ctx.strokeRect(cx - carW * 0.5 - 1.5, cy - 1.5, carW + 3, carH + 3);
        }

        // Direction micro-dot
        if ((dc === DOOR_CODES.MOVING || dc === DOOR_CODES.REPOSITIONING) && dir !== 0 && carW >= 5) {
          ctx.fillStyle = "#ffffff";
          ctx.fillRect(cx - 1, dir > 0 ? cy - 2 : cy + carH, 2, 2);
        }

        // Car label when columns are wide enough (e.g. small buildings)
        if (carW >= 24 && carH >= 12) {
          ctx.fillStyle = "#0b1120";
          ctx.font = "700 8.5px ui-monospace, SFMono-Regular, Menlo, monospace";
          ctx.textAlign = "center";
          ctx.textBaseline = "middle";
          ctx.fillText(`E${e}`, cx, cy + carH * 0.5 + 0.5);
        }

        carBoxes.push({
          x: sx,
          y: cy - 4,
          w: colW,
          h: carH + 8,
          e,
          fl: Math.round(f0),
          load,
          dc,
          bank: bk,
        });
      }
      curX += bw + bankGapPx;
    }

    ctx.restore();
    return { carBoxes, bankHeaders, queueBars };
  }

  // ---- Single-Run UI Controller ----

  function createSingleRunController(run, options = {}) {
    const onScrub = options.onScrub || (() => {});
    const onSelectBank = options.onSelectBank || (() => {});
    const onSelectCar = options.onSelectCar || (() => {});

    const matrixCanvas = document.getElementById("matrix-canvas");
    const tsCanvas = document.getElementById("ts-canvas");
    const histCanvas = document.getElementById("hist-canvas");
    const trendCanvas = document.getElementById("trend-canvas");
    const tsSubEl = document.getElementById("ts-sub");
    const hoverTip = document.getElementById("analytics-hover-tip");
    const bankTableBody = document.getElementById("bank-table-body");
    const worstTableBody = document.getElementById("worst-table-body");

    const kpiAvgWait = document.getElementById("kpi-avg-wait");
    const kpiP95Wait = document.getElementById("kpi-p95-wait");
    const kpiMaxWait = document.getElementById("kpi-max-wait");
    const kpiAvgTotal = document.getElementById("kpi-avg-total");
    const kpiP95Total = document.getElementById("kpi-p95-total");
    const kpiDone = document.getElementById("kpi-done");
    const kpiDonePct = document.getElementById("kpi-done-pct");
    const kpiQueue = document.getElementById("kpi-queue");
    const kpiRiding = document.getElementById("kpi-riding");
    const kpiMissed = document.getElementById("kpi-missed");
    const kpiIdle = document.getElementById("kpi-idle");

    const tabWait = document.getElementById("tab-wait");
    const tabTotal = document.getElementById("tab-total");
    const splitTabBanks = document.getElementById("split-tab-banks");
    const splitTabWorst = document.getElementById("split-tab-worst");
    const analyticsRoot = document.getElementById("analytics-workspace");

    const cleanups = [];
    const on = (target, type, handler) => {
      if (!target || typeof target.addEventListener !== "function") return;
      target.addEventListener(type, handler);
      cleanups.push(() => {
        if (typeof target.removeEventListener === "function") {
          target.removeEventListener(type, handler);
        }
      });
    };

    const ui = {
      histMetric: "wait",
      splitTableTab: "banks",
      lastTick: 0,
      lastSnapT0: -1,
      lastActiveBank: -999,
      lastSelectedCar: -999,
      lastHistMetric: "",
      lastViewMode: "",
      latestSnapshot: null,
      matrixHit: { carBoxes: [], bankHeaders: [], queueBars: [] },
      tsPlot: { plotLeft: 30, plotWidth: 100, minTickAxis: 0, maxTickAxis: run.maxTick },
      trendPlot: { plotLeft: 24, plotWidth: 100, minTickAxis: 0, maxTickAxis: run.maxTick },
    };

    function setHistMetric(metric) {
      ui.histMetric = metric === "total" ? "total" : "wait";
      if (tabWait) tabWait.classList.toggle("active", ui.histMetric === "wait");
      if (tabTotal) tabTotal.classList.toggle("active", ui.histMetric === "total");
      ui.lastHistMetric = "";
      if (ui.latestSnapshot && histCanvas) {
        drawHistogram(histCanvas, run, ui.latestSnapshot, { metric: ui.histMetric });
      }
    }

    function setSplitTableTab(tab) {
      ui.splitTableTab = tab === "worst" ? "worst" : "banks";
      if (splitTabBanks) splitTabBanks.classList.toggle("active", ui.splitTableTab === "banks");
      if (splitTabWorst) splitTabWorst.classList.toggle("active", ui.splitTableTab === "worst");
      if (analyticsRoot) analyticsRoot.dataset.splitTable = ui.splitTableTab;
    }

    on(tabWait, "click", () => setHistMetric("wait"));
    on(tabTotal, "click", () => setHistMetric("total"));
    on(splitTabBanks, "click", () => setSplitTableTab("banks"));
    on(splitTabWorst, "click", () => setSplitTableTab("worst"));
    setSplitTableTab("banks");

    // Click & drag scrubbing on Time-Space and Queue Trend canvases
    function attachScrubbing(canvas, getPlot) {
      if (!canvas) return;
      let dragging = false;
      const scrubFromEvent = (ev) => {
        const plot = getPlot();
        const minT = plot.minTickAxis != null ? plot.minTickAxis : run.tickOffset || 0;
        const maxT = plot.maxTickAxis != null ? plot.maxTickAxis : run.maxTick;
        if (maxT <= minT) return;
        const rect = canvas.getBoundingClientRect();
        const x = ev.clientX - rect.left;
        const frac = Math.max(0, Math.min(1, (x - plot.plotLeft) / Math.max(1, plot.plotWidth)));
        onScrub(minT + frac * (maxT - minT));
      };
      on(canvas, "pointerdown", (ev) => {
        dragging = true;
        if (canvas.setPointerCapture) {
          try {
            canvas.setPointerCapture(ev.pointerId);
          } catch (_) {
            // ignore synthetic events
          }
        }
        scrubFromEvent(ev);
      });
      on(canvas, "pointermove", (ev) => {
        if (dragging) scrubFromEvent(ev);
      });
      const stopDrag = () => {
        dragging = false;
      };
      on(canvas, "pointerup", stopDrag);
      on(canvas, "pointercancel", stopDrag);
      on(window, "pointerup", stopDrag);
    }

    attachScrubbing(tsCanvas, () => ui.tsPlot);
    attachScrubbing(trendCanvas, () => ui.trendPlot);

    // 2D Shaft Matrix hover tooltip & click interaction
    if (matrixCanvas) {
      const placeTip = (ev, text) => {
        if (!hoverTip) return;
        hoverTip.style.display = "block";
        hoverTip.textContent = text;
        const tipW = hoverTip.offsetWidth || 180;
        const tipH = hoverTip.offsetHeight || 40;
        const left = Math.min(window.innerWidth - tipW - 10, ev.clientX + 12);
        const top = Math.max(8, Math.min(window.innerHeight - tipH - 10, ev.clientY - 10));
        hoverTip.style.left = `${left}px`;
        hoverTip.style.top = `${top}px`;
      };

      on(matrixCanvas, "mousemove", (ev) => {
        const rect = matrixCanvas.getBoundingClientRect();
        const mx = ev.clientX - rect.left;
        const my = ev.clientY - rect.top;
        const boxes = ui.matrixHit.carBoxes;
        for (let i = 0; i < boxes.length; i++) {
          const box = boxes[i];
          if (mx >= box.x && mx <= box.x + box.w && my >= box.y && my <= box.y + box.h) {
            const destInfo = getCarDestinationsAtTick(run, box.e, ui.lastTick);
            const nextStr =
              destInfo.nextStop > 0 && destInfo.nextStop !== box.fl
                ? ` → F${destInfo.nextStop}`
                : "";
            const parts = [];
            if (destInfo.onboardDests.length > 0) {
              parts.push(`Drops: ${formatFloorList(destInfo.onboardDests, 5)}`);
            }
            if (destInfo.pickupFloors.length > 0) {
              parts.push(`Pick: ${formatFloorList(destInfo.pickupFloors, 4)}`);
            }
            const extraLine = parts.length > 0 ? `\n${parts.join(" · ")}` : "";
            placeTip(
              ev,
              `E${box.e} (${box.bank.short} · ${box.bank.band_label})\n` +
                `Floor F${box.fl}${nextStr} · Load ${box.load}/${run.capacity} · ${DOOR_SHORT[box.dc]}${extraLine}`
            );
            return;
          }
        }
        const qBars = ui.matrixHit.queueBars || [];
        for (let i = 0; i < qBars.length; i++) {
          const qb = qBars[i];
          if (mx >= qb.x && mx <= qb.x + qb.w && my >= qb.y && my <= qb.y + qb.h) {
            const qInfo = getFloorQueueDestinations(
              run,
              qb.floor,
              ui.lastTick,
              ui.lastActiveBank >= 0 ? ui.lastActiveBank : -1
            );
            placeTip(
              ev,
              `F${qb.floor} · ${qInfo.count} waiting (max ${Math.round(qb.maxWait)}t)\n` +
                `Dest: ${qInfo.destSummary}`
            );
            return;
          }
        }
        if (hoverTip) hoverTip.style.display = "none";
      });

      on(matrixCanvas, "mouseleave", () => {
        if (hoverTip) hoverTip.style.display = "none";
      });

      on(matrixCanvas, "click", (ev) => {
        const rect = matrixCanvas.getBoundingClientRect();
        const mx = ev.clientX - rect.left;
        const my = ev.clientY - rect.top;
        const headers = ui.matrixHit.bankHeaders;
        for (let i = 0; i < headers.length; i++) {
          const hdr = headers[i];
          if (mx >= hdr.x && mx <= hdr.x + hdr.w && my >= hdr.y && my <= hdr.y + hdr.h) {
            onSelectBank(ui.lastActiveBank === hdr.bankId ? -1 : hdr.bankId);
            return;
          }
        }
        const boxes = ui.matrixHit.carBoxes;
        for (let i = 0; i < boxes.length; i++) {
          const box = boxes[i];
          if (mx >= box.x && mx <= box.x + box.w && my >= box.y && my <= box.y + box.h) {
            onSelectCar(ui.lastSelectedCar === box.e ? -1 : box.e);
            return;
          }
        }
      });
    }

    function renderKpisAndTables(snap, activeBank, selectedCar) {
      if (kpiAvgWait) kpiAvgWait.textContent = formatTicks(snap.avgWait, 1);
      if (kpiP95Wait) kpiP95Wait.textContent = formatTicks(snap.p95Wait, 0);
      if (kpiMaxWait) {
        kpiMaxWait.textContent = `${Math.round(snap.maxWaitLive)}t`;
        const warnThresh = Math.max(30, run.waitUrgencyScale * 0.75);
        const dangerThresh = Math.max(60, run.waitUrgencyScale * 1.45);
        kpiMaxWait.className =
          "kpi-val" +
          (snap.maxWaitLive >= dangerThresh
            ? " danger"
            : snap.maxWaitLive >= warnThresh
            ? " warn"
            : "");
      }

      if (kpiAvgTotal) kpiAvgTotal.textContent = formatTicks(snap.avgTotal, 1);
      if (kpiP95Total) {
        kpiP95Total.textContent =
          snap.p95Total != null ? `p95 ${Math.round(snap.p95Total)}t` : "p95 —";
      }

      if (kpiDone) {
        kpiDone.textContent = run.isLive
          ? String(snap.doneTotal)
          : `${snap.doneTotal}/${snap.scopedTotalPax}`;
      }
      if (kpiDonePct) {
        if (run.isLive) {
          kpiDonePct.textContent = `${(snap.throughputPer100 || 0).toFixed(1)}/100t`;
        } else {
          kpiDonePct.textContent =
            snap.scopedTotalPax > 0
              ? `${Math.round((snap.doneTotal / snap.scopedTotalPax) * 100)}%`
              : "—";
        }
      }

      if (kpiQueue) kpiQueue.textContent = String(snap.waitingTotal);
      if (kpiRiding) kpiRiding.textContent = `${snap.ridingTotal} riding`;

      if (kpiMissed) {
        kpiMissed.textContent = String(snap.missedTotal);
        kpiMissed.className = "kpi-val" + (snap.missedTotal > 0 ? " warn" : " ok");
      }
      if (kpiIdle) kpiIdle.textContent = `${Math.round(snap.idlePct)}% idle`;

      // Bank Performance Table (safe DOM creation — no innerHTML with untrusted data)
      if (bankTableBody) {
        bankTableBody.textContent = "";
        const frag = document.createDocumentFragment();
        for (let b = 0; b < snap.bankStats.length; b++) {
          const bs = snap.bankStats[b];
          const tr = document.createElement("tr");
          tr.className = "clickable" + (activeBank === b ? " selected" : "");

          const tdBank = document.createElement("td");
          const dot = document.createElement("span");
          dot.className = "tbl-dot";
          dot.style.background = bs.bank.color;
          const strong = document.createElement("strong");
          strong.textContent = bs.bank.short;
          const bandSpan = document.createElement("span");
          bandSpan.className = "tbl-muted";
          bandSpan.textContent = ` ${bs.bank.band_label}`;
          tdBank.append(dot, strong, bandSpan);

          const tdLoad = document.createElement("td");
          tdLoad.textContent = `${bs.loadPct}%`;

          const tdQ = document.createElement("td");
          tdQ.textContent = String(bs.waiting);
          tdQ.style.color = bs.waiting > 0 ? "#fbbf24" : "#94a3b8";

          const tdAvg = document.createElement("td");
          tdAvg.textContent = formatTicks(bs.avgWait, 1);

          const tdMax = document.createElement("td");
          tdMax.textContent = `${Math.round(bs.maxWait)}t`;
          if (bs.maxWait >= Math.max(60, run.waitUrgencyScale * 1.45)) {
            tdMax.style.color = "#f87171";
          }

          const tdMiss = document.createElement("td");
          tdMiss.textContent = String(bs.missed);
          if (bs.missed > 0) tdMiss.style.color = "#fbbf24";

          const tdIdle = document.createElement("td");
          tdIdle.textContent = `${Math.round(bs.idlePct)}%`;

          tr.append(tdBank, tdLoad, tdQ, tdAvg, tdMax, tdMiss, tdIdle);
          tr.addEventListener("click", () => onSelectBank(activeBank === b ? -1 : b));
          frag.appendChild(tr);
        }
        bankTableBody.appendChild(frag);
      }

      // Longest Waits (Live) Table (safe textContent for arbitrary passenger IDs)
      if (worstTableBody) {
        worstTableBody.textContent = "";
        const frag = document.createDocumentFragment();
        if (snap.worstTop.length === 0) {
          const tr = document.createElement("tr");
          const td = document.createElement("td");
          td.colSpan = 5;
          td.className = "tbl-empty";
          td.textContent =
            run.passengers.length === 0 ? "No passengers in run" : "No requests revealed yet";
          tr.appendChild(td);
          frag.appendChild(tr);
        } else {
          for (let i = 0; i < snap.worstTop.length; i++) {
            const item = snap.worstTop[i];
            const tr = document.createElement("tr");
            tr.className = "clickable" + (item.p.elevatorId === selectedCar ? " selected" : "");

            const tdId = document.createElement("td");
            tdId.className = "tbl-pax-id";
            tdId.textContent = item.p.id;
            tdId.title = item.p.id;

            const tdTrip = document.createElement("td");
            tdTrip.textContent = `F${item.p.source}→F${item.p.dest}`;

            const tdCar = document.createElement("td");
            tdCar.textContent = `E${item.p.elevatorId}`;

            const tdWait = document.createElement("td");
            tdWait.textContent = `${Math.round(item.wait)}t`;
            tdWait.style.fontWeight = "700";
            tdWait.style.color =
              item.wait >= Math.max(60, run.waitUrgencyScale * 1.45) ? "#f87171" : "#fbbf24";

            const tdSt = document.createElement("td");
            const chip = document.createElement("span");
            chip.className =
              "status-chip " +
              (item.status === "WAIT" ? "st-wait" : item.status === "RIDE" ? "st-ride" : "st-done");
            chip.textContent = item.status;
            tdSt.appendChild(chip);

            tr.append(tdId, tdTrip, tdCar, tdWait, tdSt);
            tr.addEventListener("click", () => {
              onSelectCar(selectedCar === item.p.elevatorId ? -1 : item.p.elevatorId);
            });
            frag.appendChild(tr);
          }
        }
        worstTableBody.appendChild(frag);
      }
    }

    function update(u, opts = {}) {
      const viewMode = opts.viewMode || "split";
      const activeBank = opts.activeBank != null ? opts.activeBank : -1;
      const selectedCar = opts.selectedCar != null ? opts.selectedCar : -1;
      const force = Boolean(opts.force);

      ui.lastTick = u;
      if (viewMode === "3d") {
        if (hoverTip) hoverTip.style.display = "none";
        return;
      }

      const tickOffset = run.tickOffset || 0;
      const t0 = Math.min(run.maxTick, Math.max(tickOffset, Math.floor(u)));
      const needsHeavyUpdate =
        force ||
        ui.lastSnapT0 !== t0 ||
        ui.lastActiveBank !== activeBank ||
        ui.lastSelectedCar !== selectedCar ||
        ui.lastHistMetric !== ui.histMetric ||
        ui.lastViewMode !== viewMode ||
        !ui.latestSnapshot;

      if (needsHeavyUpdate) {
        ui.latestSnapshot = computeSnapshot(run, t0, { activeBank, maxWorst: 10 });
        ui.lastSnapT0 = t0;
        ui.lastActiveBank = activeBank;
        ui.lastSelectedCar = selectedCar;
        ui.lastHistMetric = ui.histMetric;
        ui.lastViewMode = viewMode;

        drawHistogram(histCanvas, run, ui.latestSnapshot, { metric: ui.histMetric });
        renderKpisAndTables(ui.latestSnapshot, activeBank, selectedCar);
      }

      // Smooth per-frame 2D visuals (playheads & 2D matrix car interpolation)
      const effectiveSelectedCar =
        selectedCar >= 0 &&
        selectedCar < run.numElevators &&
        (activeBank < 0 ||
          (run.shafts[selectedCar] && run.shafts[selectedCar].bank_id === activeBank))
          ? selectedCar
          : -1;
      const tsMeta = drawTimeSpace(tsCanvas, run, u, {
        activeBank,
        selectedCar,
        minTickAxis: tickOffset,
        maxTickAxis: run.maxTick,
      });
      if (tsMeta) {
        ui.tsPlot = tsMeta;
        if (tsSubEl && needsHeavyUpdate) {
          const suffix = run.isLive
            ? `live ${run.liveWindowTicks}t window`
            : "drag to scrub";
          if (effectiveSelectedCar >= 0 && run.shafts[effectiveSelectedCar]) {
            const bShort = run.banks[run.shafts[effectiveSelectedCar].bank_id].short;
            tsSubEl.textContent = `E${effectiveSelectedCar} (${bShort}) · ${suffix}`;
          } else if (activeBank >= 0 && run.banks[activeBank]) {
            tsSubEl.textContent = `${run.banks[activeBank].short} (${tsMeta.carsDrawn} cars) · ${suffix}`;
          } else if (run.numBanks > 1) {
            tsSubEl.textContent = `All ${tsMeta.carsDrawn} cars (${run.numBanks} banks) · ${suffix}`;
          } else {
            tsSubEl.textContent = `All ${tsMeta.carsDrawn} cars · ${suffix}`;
          }
        }
      }

      const trendMeta = drawQueueTrend(trendCanvas, run, u, {
        activeBank,
        minTickAxis: tickOffset,
        maxTickAxis: run.maxTick,
      });
      if (trendMeta) ui.trendPlot = trendMeta;

      if (viewMode === "dashboard" && matrixCanvas && ui.latestSnapshot) {
        ui.matrixHit = drawShaftMatrix(matrixCanvas, run, u, ui.latestSnapshot, {
          activeBank,
          selectedCar,
        });
      }
    }

    function resize(viewMode, activeBank, selectedCar) {
      update(ui.lastTick, {
        viewMode: viewMode || ui.lastViewMode || "split",
        activeBank: activeBank != null ? activeBank : ui.lastActiveBank,
        selectedCar: selectedCar != null ? selectedCar : ui.lastSelectedCar,
        force: true,
      });
    }

    function dispose() {
      for (let i = 0; i < cleanups.length; i++) cleanups[i]();
      cleanups.length = 0;
      if (hoverTip) hoverTip.style.display = "none";
    }

    return {
      update,
      resize,
      setHistMetric,
      setSplitTableTab,
      getLatestSnapshot: () => ui.latestSnapshot,
      dispose,
    };
  }

  // ---- Comparison-Mode 2D Canvas Primitives ----

  const RUN_A_HEX = "#38bdf8";
  const RUN_B_HEX = "#f59e0b";

  function drawComparisonHistogram(canvas, runA, runB, snapA, snapB, opts = {}) {
    const p = prepCanvas(canvas);
    if (!p) return;
    const { ctx, w, h } = p;
    const isWait = (opts.metric || "wait") === "wait";
    const dataA = isWait ? snapA.waits : snapA.totals;
    const dataB = isWait ? snapB.waits : snapB.totals;
    const maxVal = Math.max(
      1,
      isWait
        ? Math.max(runA.maxHistWait, runB.maxHistWait)
        : Math.max(runA.maxHistTotal, runB.maxHistTotal)
    );
    const avgA = isWait ? snapA.avgWait : snapA.avgTotal;
    const avgB = isWait ? snapB.avgWait : snapB.avgTotal;
    const p95A = isWait ? snapA.p95Wait : snapA.p95Total;
    const p95B = isWait ? snapB.p95Wait : snapB.p95Total;

    const padL = 8;
    const padR = 8;
    const padT = 26;
    const padB = 18;
    const pw = Math.max(24, w - padL - padR);
    const ph = Math.max(20, h - padT - padB);

    // Baseline
    ctx.strokeStyle = "rgba(148, 163, 184, 0.2)";
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(padL, padT + ph + 0.5);
    ctx.lineTo(w - padR, padT + ph + 0.5);
    ctx.stroke();

    const lenA = dataA ? dataA.length : 0;
    const lenB = dataB ? dataB.length : 0;
    if (lenA === 0 && lenB === 0) {
      ctx.fillStyle = "#64748b";
      ctx.font = "600 10px -apple-system, BlinkMacSystemFont, Segoe UI, sans-serif";
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.fillText(
        isWait ? "No boardings yet in either run" : "No completed trips yet in either run",
        padL + pw * 0.5,
        padT + ph * 0.5
      );
      ctx.restore();
      return;
    }

    const bins = w < 190 ? 9 : 13;
    const countsA = new Int32Array(bins);
    const countsB = new Int32Array(bins);
    let peak = 1;
    for (let i = 0; i < lenA; i++) {
      const frac = Math.max(0, Math.min(0.999999, dataA[i] / maxVal));
      const b = Math.floor(frac * bins);
      countsA[b]++;
      if (countsA[b] > peak) peak = countsA[b];
    }
    for (let i = 0; i < lenB; i++) {
      const frac = Math.max(0, Math.min(0.999999, dataB[i] / maxVal));
      const b = Math.floor(frac * bins);
      countsB[b]++;
      if (countsB[b] > peak) peak = countsB[b];
    }

    const groupW = pw / bins;
    const barW = Math.max(1.5, groupW * 0.44 - 0.5);
    for (let b = 0; b < bins; b++) {
      const gx = padL + b * groupW;
      if (countsA[b] > 0) {
        const bh = Math.max(2, (countsA[b] / peak) * ph);
        ctx.fillStyle = "rgba(56, 189, 248, 0.78)";
        ctx.fillRect(gx + 1, padT + ph - bh, barW, bh);
      }
      if (countsB[b] > 0) {
        const bh = Math.max(2, (countsB[b] / peak) * ph);
        ctx.fillStyle = "rgba(245, 158, 11, 0.78)";
        ctx.fillRect(gx + 1 + barW + 0.5, padT + ph - bh, barW, bh);
      }
    }

    const drawPairMarker = (val, label, col, labelY, dashed) => {
      if (val == null || !Number.isFinite(val)) return;
      const x = padL + Math.max(0, Math.min(1, val / maxVal)) * pw;
      ctx.save();
      if (dashed) ctx.setLineDash([2.5, 2.5]);
      ctx.strokeStyle = col;
      ctx.lineWidth = dashed ? 1.15 : 1.4;
      ctx.beginPath();
      ctx.moveTo(x, padT - 3);
      ctx.lineTo(x, padT + ph);
      ctx.stroke();
      ctx.restore();

      ctx.fillStyle = col;
      ctx.font = "700 8px ui-monospace, SFMono-Regular, Menlo, monospace";
      const alignRight = x > w * 0.68;
      ctx.textAlign = alignRight ? "right" : "left";
      ctx.textBaseline = "alphabetic";
      ctx.fillText(`${label} ${Math.round(val)}t`, alignRight ? x - 2 : x + 2, labelY);
    };

    // Row 1 (y=10): Run A AVG / P95; Row 2 (y=20): Run B AVG / P95
    drawPairMarker(avgA, "A·AVG", RUN_A_HEX, 10, false);
    if (p95A != null && (avgA == null || Math.abs((p95A - avgA) / maxVal) * pw > 48)) {
      drawPairMarker(p95A, "A·P95", "#7dd3fc", 10, true);
    } else if (p95A != null) {
      // Draw dashed line even if label collides
      const x = padL + Math.max(0, Math.min(1, p95A / maxVal)) * pw;
      ctx.save();
      ctx.setLineDash([2.5, 2.5]);
      ctx.strokeStyle = "#7dd3fc";
      ctx.lineWidth = 1.1;
      ctx.beginPath();
      ctx.moveTo(x, padT - 2);
      ctx.lineTo(x, padT + ph);
      ctx.stroke();
      ctx.restore();
    }

    drawPairMarker(avgB, "B·AVG", RUN_B_HEX, 20, false);
    if (p95B != null && (avgB == null || Math.abs((p95B - avgB) / maxVal) * pw > 48)) {
      drawPairMarker(p95B, "B·P95", "#fcd34d", 20, true);
    } else if (p95B != null) {
      const x = padL + Math.max(0, Math.min(1, p95B / maxVal)) * pw;
      ctx.save();
      ctx.setLineDash([2.5, 2.5]);
      ctx.strokeStyle = "#fcd34d";
      ctx.lineWidth = 1.1;
      ctx.beginPath();
      ctx.moveTo(x, padT - 2);
      ctx.lineTo(x, padT + ph);
      ctx.stroke();
      ctx.restore();
    }

    // Bottom axis
    ctx.fillStyle = "#64748b";
    ctx.font = "600 8.5px ui-monospace, SFMono-Regular, Menlo, monospace";
    ctx.textAlign = "left";
    ctx.textBaseline = "alphabetic";
    ctx.fillText("0t", padL, h - 4);
    ctx.textAlign = "center";
    ctx.fillText(`A:${lenA} · B:${lenB}`, padL + pw * 0.5, h - 4);
    ctx.textAlign = "right";
    ctx.fillText(`${Math.round(maxVal)}t`, w - padR, h - 4);

    ctx.restore();
  }

  function drawComparisonQueueTrend(canvas, runA, runB, u, opts = {}) {
    const p = prepCanvas(canvas);
    if (!p) return null;
    const { ctx, w, h } = p;
    const minTickAxis =
      opts.minTickAxis != null
        ? opts.minTickAxis
        : Math.min(runA.tickOffset || 0, runB.tickOffset || 0);
    const maxTickAxis =
      opts.maxTickAxis != null ? opts.maxTickAxis : Math.max(runA.maxTick, runB.maxTick);
    const spanTicks = Math.max(1, maxTickAxis - minTickAxis);
    const sharedU = Math.max(minTickAxis, Math.min(maxTickAxis, u));

    const padL = 24;
    const padR = 8;
    const padT = 16;
    const padB = 18;
    const pw = Math.max(24, w - padL - padR);
    const ph = Math.max(20, h - padT - padB);
    const xDenom = spanTicks;
    const maxQ = Math.max(1, runA.maxQueueDepth, runB.maxQueueDepth);

    const drawSeries = (run, fillRgba, strokeHex) => {
      const qArr = run.waitDepthPerTick;
      const tickOff = run.tickOffset || 0;
      const lastSlot = Math.max(0, run.numTicks - 1);
      const tStep = run.numTicks > 900 ? Math.max(2, Math.floor(run.numTicks / 450)) : 1;
      const singlePoint = run.numTicks <= 1 || maxTickAxis <= minTickAxis;

      // Translucent area fill
      ctx.fillStyle = fillRgba;
      ctx.beginPath();
      ctx.moveTo(padL, padT + ph);
      if (singlePoint) {
        const y0 = padT + ph * (1 - (qArr[0] || 0) / maxQ);
        const xEnd = maxTickAxis <= minTickAxis ? padL + pw : padL;
        ctx.lineTo(padL, y0);
        ctx.lineTo(xEnd, y0);
        ctx.lineTo(xEnd, padT + ph);
      } else {
        for (let s = 0; s < run.numTicks; s += tStep) {
          const tAbs = tickOff + s;
          const x = padL + ((tAbs - minTickAxis) / xDenom) * pw;
          const y = padT + ph * (1 - qArr[s] / maxQ);
          ctx.lineTo(x, y);
        }
        const xEnd = padL + ((run.maxTick - minTickAxis) / xDenom) * pw;
        ctx.lineTo(xEnd, padT + ph * (1 - qArr[lastSlot] / maxQ));
        ctx.lineTo(xEnd, padT + ph);
      }
      ctx.closePath();
      ctx.fill();

      // Stroke curve
      ctx.strokeStyle = strokeHex;
      ctx.lineWidth = 1.5;
      ctx.beginPath();
      if (singlePoint) {
        const y0 = padT + ph * (1 - (qArr[0] || 0) / maxQ);
        ctx.moveTo(padL, y0);
        ctx.lineTo(maxTickAxis <= minTickAxis ? padL + pw : padL + 2, y0);
      } else {
        for (let s = 0; s < run.numTicks; s += tStep) {
          const tAbs = tickOff + s;
          const x = padL + ((tAbs - minTickAxis) / xDenom) * pw;
          const y = padT + ph * (1 - qArr[s] / maxQ);
          if (s === 0) ctx.moveTo(x, y);
          else ctx.lineTo(x, y);
        }
        ctx.lineTo(
          padL + ((run.maxTick - minTickAxis) / xDenom) * pw,
          padT + ph * (1 - qArr[lastSlot] / maxQ)
        );
      }
      ctx.stroke();

      // End-of-run marker when shorter than shared timeline
      if (!run.isLive && maxTickAxis > run.maxTick && maxTickAxis > minTickAxis) {
        const endX = padL + ((run.maxTick - minTickAxis) / xDenom) * pw;
        ctx.save();
        ctx.setLineDash([2, 2]);
        ctx.strokeStyle = strokeHex;
        ctx.globalAlpha = 0.55;
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.moveTo(endX, padT);
        ctx.lineTo(endX, padT + ph);
        ctx.stroke();
        ctx.restore();
      }
    };

    drawSeries(runA, "rgba(56, 189, 248, 0.16)", RUN_A_HEX);
    drawSeries(runB, "rgba(245, 158, 11, 0.16)", RUN_B_HEX);

    // Shared playhead
    const px =
      padL + (maxTickAxis <= minTickAxis ? 0 : ((sharedU - minTickAxis) / xDenom) * pw);
    ctx.strokeStyle = "#f8fafc";
    ctx.lineWidth = 1.2;
    ctx.beginPath();
    ctx.moveTo(px, padT);
    ctx.lineTo(px, padT + ph);
    ctx.stroke();

    // Live queue counts at current clamped ticks
    const tA = Math.min(runA.maxTick, Math.floor(sharedU));
    const tB = Math.min(runB.maxTick, Math.floor(sharedU));
    const slotA = Math.max(0, Math.min(runA.numTicks - 1, tA - (runA.tickOffset || 0)));
    const slotB = Math.max(0, Math.min(runB.numTicks - 1, tB - (runB.tickOffset || 0)));
    const qA = runA.waitDepthPerTick[slotA] || 0;
    const qB = runB.waitDepthPerTick[slotB] || 0;

    // Axis labels + legend
    ctx.fillStyle = "#64748b";
    ctx.font = "600 8.5px ui-monospace, SFMono-Regular, Menlo, monospace";
    ctx.textAlign = "right";
    ctx.textBaseline = "middle";
    ctx.fillText(String(maxQ), padL - 3, padT + 2);
    ctx.fillText("0", padL - 3, padT + ph);

    ctx.textAlign = "left";
    ctx.textBaseline = "alphabetic";
    ctx.fillStyle = RUN_A_HEX;
    ctx.fillText(`— A:${qA}`, padL, 11);
    ctx.fillStyle = RUN_B_HEX;
    ctx.fillText(`— B:${qB}`, padL + 46, 11);

    ctx.fillStyle = "#64748b";
    ctx.textAlign = "left";
    ctx.fillText(`t${minTickAxis}`, padL, h - 4);
    ctx.textAlign = "right";
    ctx.fillText(`t${maxTickAxis}`, w - padR, h - 4);

    ctx.restore();
    return {
      plotLeft: padL,
      plotRight: w - padR,
      plotWidth: pw,
      minTickAxis,
      maxTickAxis,
    };
  }

  // ---- Comparison-Mode UI Controller ----

  function formatDeltaVal(delta, unit, decimals) {
    if (delta === null || delta === undefined || !Number.isFinite(delta)) return "—";
    const eps = decimals > 0 ? 0.05 : 0.5;
    if (Math.abs(delta) < eps) {
      return decimals > 0 ? `0.${"0".repeat(decimals)}${unit}` : `0${unit}`;
    }
    const sign = delta > 0 ? "+" : "";
    const num = decimals > 0 ? delta.toFixed(decimals) : String(Math.round(delta));
    return `${sign}${num}${unit}`;
  }

  function formatPctChange(a, b) {
    if (a === null || a === undefined || b === null || b === undefined) return "—";
    if (!Number.isFinite(a) || !Number.isFinite(b)) return "—";
    if (Math.abs(a) < 1e-9) {
      return Math.abs(b) < 1e-9 ? "0%" : "—";
    }
    const pct = ((b - a) / Math.abs(a)) * 100;
    if (Math.abs(pct) < 0.05) return "0%";
    return `${pct > 0 ? "+" : ""}${pct.toFixed(1)}%`;
  }

  function deltaClass(delta, lowerBetter) {
    if (delta === null || delta === undefined || !Number.isFinite(delta) || lowerBetter === null) {
      return "delta-neutral";
    }
    if (Math.abs(delta) < 1e-6) return "delta-neutral";
    const isBetter = lowerBetter ? delta < 0 : delta > 0;
    return isBetter ? "delta-better" : "delta-worse";
  }

  function createComparisonController(runA, runB, options = {}) {
    const labelA = options.labelA || `${runA.dispatcher} / ${runA.idlePolicy}`;
    const labelB = options.labelB || `${runB.dispatcher} / ${runB.idlePolicy}`;
    const fixedMaxTick = options.maxTick != null && !runA.isLive && !runB.isLive ? options.maxTick : null;
    const getSharedMinTick = () => Math.min(runA.tickOffset || 0, runB.tickOffset || 0);
    const getSharedMaxTick = () =>
      fixedMaxTick != null ? fixedMaxTick : Math.max(runA.maxTick, runB.maxTick);
    const onScrub = options.onScrub || (() => {});
    const onSelectCar = options.onSelectCar || (() => {});

    const cleanups = [];
    const on = (target, type, handler) => {
      if (!target || typeof target.addEventListener !== "function") return;
      target.addEventListener(type, handler);
      cleanups.push(() => {
        if (typeof target.removeEventListener === "function") {
          target.removeEventListener(type, handler);
        }
      });
    };

    const matrixACanvas = document.getElementById("cmp-matrix-a-canvas");
    const matrixBCanvas = document.getElementById("cmp-matrix-b-canvas");
    const tsACanvas = document.getElementById("cmp-ts-a-canvas");
    const tsBCanvas = document.getElementById("cmp-ts-b-canvas");
    const histCanvas = document.getElementById("cmp-hist-canvas");
    const trendCanvas = document.getElementById("cmp-trend-canvas");
    const hoverTip = document.getElementById("analytics-hover-tip");
    const summaryTableBody = document.getElementById("cmp-summary-table-body");

    const tabWait = document.getElementById("tab-wait");
    const tabTotal = document.getElementById("tab-total");

    const setElText = (id, text) => {
      const el = document.getElementById(id);
      if (el) el.textContent = text;
    };

    // Populate labels safely via textContent
    setElText("cmp-matrix-a-title", `A · ${labelA}`);
    setElText("cmp-matrix-b-title", `B · ${labelB}`);
    setElText("cmp-ts-a-label", `A · ${labelA}`);
    setElText("cmp-ts-b-label", `B · ${labelB}`);
    setElText("cmp-tbl-head-a", "Run A");
    setElText("cmp-tbl-head-b", "Run B");
    const thA = document.getElementById("cmp-tbl-head-a");
    if (thA) thA.title = labelA;
    const thB = document.getElementById("cmp-tbl-head-b");
    if (thB) thB.title = labelB;

    const ui = {
      histMetric: "wait",
      lastTick: 0,
      lastSnapT0A: -1,
      lastSnapT0B: -1,
      lastDoneA: null,
      lastDoneB: null,
      lastSelectedRun: -1,
      lastSelectedCar: -1,
      lastHistMetric: "",
      lastViewMode: "",
      snapA: null,
      snapB: null,
      deltas: null,
      matrixHitA: { carBoxes: [], bankHeaders: [], queueBars: [] },
      matrixHitB: { carBoxes: [], bankHeaders: [], queueBars: [] },
      tsPlotA: { plotLeft: 30, plotWidth: 100 },
      tsPlotB: { plotLeft: 30, plotWidth: 100 },
      trendPlot: { plotLeft: 24, plotWidth: 100 },
    };

    function setHistMetric(metric) {
      ui.histMetric = metric === "total" ? "total" : "wait";
      if (tabWait) tabWait.classList.toggle("active", ui.histMetric === "wait");
      if (tabTotal) tabTotal.classList.toggle("active", ui.histMetric === "total");
      ui.lastHistMetric = "";
      if (ui.snapA && ui.snapB && histCanvas) {
        drawComparisonHistogram(histCanvas, runA, runB, ui.snapA, ui.snapB, {
          metric: ui.histMetric,
        });
      }
    }

    on(tabWait, "click", () => setHistMetric("wait"));
    on(tabTotal, "click", () => setHistMetric("total"));

    // Synchronized click & drag scrubbing on both Time-Space charts and Queue Trend chart
    function attachSharedScrubbing(canvas, getPlot) {
      if (!canvas) return;
      let dragging = false;
      const scrubFromEvent = (ev) => {
        const plot = getPlot();
        const minT = plot.minTickAxis != null ? plot.minTickAxis : getSharedMinTick();
        const maxT = plot.maxTickAxis != null ? plot.maxTickAxis : getSharedMaxTick();
        if (maxT <= minT) return;
        const rect = canvas.getBoundingClientRect();
        const x = ev.clientX - rect.left;
        const frac = Math.max(0, Math.min(1, (x - plot.plotLeft) / Math.max(1, plot.plotWidth)));
        onScrub(minT + frac * (maxT - minT));
      };
      on(canvas, "pointerdown", (ev) => {
        dragging = true;
        if (canvas.setPointerCapture) {
          try {
            canvas.setPointerCapture(ev.pointerId);
          } catch (_) {
            // ignore synthetic events
          }
        }
        scrubFromEvent(ev);
      });
      on(canvas, "pointermove", (ev) => {
        if (dragging) scrubFromEvent(ev);
      });
      const stopDrag = () => {
        dragging = false;
      };
      on(canvas, "pointerup", stopDrag);
      on(canvas, "pointercancel", stopDrag);
      on(window, "pointerup", stopDrag);
    }

    attachSharedScrubbing(tsACanvas, () => ui.tsPlotA);
    attachSharedScrubbing(tsBCanvas, () => ui.tsPlotB);
    attachSharedScrubbing(trendCanvas, () => ui.trendPlot);

    function attachMatrixInteractions(canvas, runIdx, run, getHit) {
      if (!canvas) return;
      const runTag = runIdx === 0 ? "A" : "B";
      const placeTip = (ev, text) => {
        if (!hoverTip) return;
        hoverTip.style.display = "block";
        hoverTip.textContent = text;
        const tipW = hoverTip.offsetWidth || 180;
        const tipH = hoverTip.offsetHeight || 40;
        const left = Math.min(window.innerWidth - tipW - 10, ev.clientX + 12);
        const top = Math.max(8, Math.min(window.innerHeight - tipH - 10, ev.clientY - 10));
        hoverTip.style.left = `${left}px`;
        hoverTip.style.top = `${top}px`;
      };
      on(canvas, "mousemove", (ev) => {
        const rect = canvas.getBoundingClientRect();
        const mx = ev.clientX - rect.left;
        const my = ev.clientY - rect.top;
        const hit = getHit();
        const boxes = hit.carBoxes;
        const runU = Math.max(run.tickOffset || 0, Math.min(run.maxTick, ui.lastTick));
        for (let i = 0; i < boxes.length; i++) {
          const box = boxes[i];
          if (mx >= box.x && mx <= box.x + box.w && my >= box.y && my <= box.y + box.h) {
            const destInfo = getCarDestinationsAtTick(run, box.e, runU);
            const nextStr =
              destInfo.nextStop > 0 && destInfo.nextStop !== box.fl
                ? ` → F${destInfo.nextStop}`
                : "";
            const parts = [];
            if (destInfo.onboardDests.length > 0) {
              parts.push(`Drops: ${formatFloorList(destInfo.onboardDests, 5)}`);
            }
            if (destInfo.pickupFloors.length > 0) {
              parts.push(`Pick: ${formatFloorList(destInfo.pickupFloors, 4)}`);
            }
            const extraLine = parts.length > 0 ? `\n${parts.join(" · ")}` : "";
            placeTip(
              ev,
              `Run ${runTag} · E${box.e} (${box.bank.short} · ${box.bank.band_label})\n` +
                `Floor F${box.fl}${nextStr} · Load ${box.load}/${run.capacity} · ${DOOR_SHORT[box.dc]}${extraLine}`
            );
            return;
          }
        }
        const qBars = hit.queueBars || [];
        for (let i = 0; i < qBars.length; i++) {
          const qb = qBars[i];
          if (mx >= qb.x && mx <= qb.x + qb.w && my >= qb.y && my <= qb.y + qb.h) {
            const qInfo = getFloorQueueDestinations(run, qb.floor, runU, -1);
            placeTip(
              ev,
              `Run ${runTag} · F${qb.floor} · ${qInfo.count} waiting (max ${Math.round(qb.maxWait)}t)\n` +
                `Dest: ${qInfo.destSummary}`
            );
            return;
          }
        }
        if (hoverTip) hoverTip.style.display = "none";
      });
      on(canvas, "mouseleave", () => {
        if (hoverTip) hoverTip.style.display = "none";
      });
      on(canvas, "click", (ev) => {
        const rect = canvas.getBoundingClientRect();
        const mx = ev.clientX - rect.left;
        const my = ev.clientY - rect.top;
        const boxes = getHit().carBoxes;
        for (let i = 0; i < boxes.length; i++) {
          const box = boxes[i];
          if (mx >= box.x && mx <= box.x + box.w && my >= box.y && my <= box.y + box.h) {
            const same = ui.lastSelectedRun === runIdx && ui.lastSelectedCar === box.e;
            onSelectCar(same ? -1 : runIdx, same ? -1 : box.e);
            return;
          }
        }
      });
    }

    attachMatrixInteractions(matrixACanvas, 0, runA, () => ui.matrixHitA);
    attachMatrixInteractions(matrixBCanvas, 1, runB, () => ui.matrixHitB);

    function setKpiCard(prefix, textA, textB, deltaVal, unit, decimals, lowerBetter) {
      setElText(`${prefix}-a`, textA);
      setElText(`${prefix}-b`, textB);
      const dEl = document.getElementById(`${prefix}-d`);
      if (dEl) {
        dEl.textContent = formatDeltaVal(deltaVal, unit, decimals);
        dEl.className = `cmp-delta ${deltaClass(deltaVal, lowerBetter)}`;
      }
    }

    function renderComparisonKpisAndTable(snapA, snapB, deltas, u) {
      setKpiCard(
        "cmp-kpi-avg-wait",
        formatTicks(snapA.avgWait, 1),
        formatTicks(snapB.avgWait, 1),
        deltas.avgWait,
        "t",
        1,
        true
      );
      setKpiCard(
        "cmp-kpi-p95-wait",
        formatTicks(snapA.p95Wait, 0),
        formatTicks(snapB.p95Wait, 0),
        deltas.p95Wait,
        "t",
        0,
        true
      );
      setKpiCard(
        "cmp-kpi-max-wait",
        `${Math.round(snapA.maxWaitLive)}t`,
        `${Math.round(snapB.maxWaitLive)}t`,
        deltas.maxWaitLive,
        "t",
        0,
        true
      );
      setKpiCard(
        "cmp-kpi-avg-total",
        formatTicks(snapA.avgTotal, 1),
        formatTicks(snapB.avgTotal, 1),
        deltas.avgTotal,
        "t",
        1,
        true
      );
      setKpiCard(
        "cmp-kpi-done",
        runA.isLive ? String(snapA.doneTotal) : `${snapA.doneTotal}/${snapA.totalPax}`,
        runB.isLive ? String(snapB.doneTotal) : `${snapB.doneTotal}/${snapB.totalPax}`,
        deltas.doneTotal,
        "",
        0,
        false
      );
      setKpiCard(
        "cmp-kpi-missed",
        String(snapA.missedTotal),
        String(snapB.missedTotal),
        deltas.missedTotal,
        "",
        0,
        true
      );
      setKpiCard(
        "cmp-kpi-idle",
        `${Math.round(snapA.idlePct)}%`,
        `${Math.round(snapB.idlePct)}%`,
        deltas.idlePct,
        "%",
        0,
        null
      );

      // Update mismatched-length done badges
      syncDoneBadges(u);

      // Head-to-Head Summary Table (XSS-safe textContent)
      if (summaryTableBody) {
        summaryTableBody.textContent = "";
        const frag = document.createDocumentFragment();
        const rows = [
          {
            name: "Avg Wait",
            aText: formatTicks(snapA.avgWait, 1),
            bText: formatTicks(snapB.avgWait, 1),
            aNum: snapA.avgWait,
            bNum: snapB.avgWait,
            delta: deltas.avgWait,
            unit: "t",
            decimals: 1,
            lowerBetter: true,
          },
          {
            name: "P95 Wait",
            aText: formatTicks(snapA.p95Wait, 0),
            bText: formatTicks(snapB.p95Wait, 0),
            aNum: snapA.p95Wait,
            bNum: snapB.p95Wait,
            delta: deltas.p95Wait,
            unit: "t",
            decimals: 0,
            lowerBetter: true,
          },
          {
            name: "Max Wait",
            aText: `${Math.round(snapA.maxWaitLive)}t`,
            bText: `${Math.round(snapB.maxWaitLive)}t`,
            aNum: snapA.maxWaitLive,
            bNum: snapB.maxWaitLive,
            delta: deltas.maxWaitLive,
            unit: "t",
            decimals: 0,
            lowerBetter: true,
          },
          {
            name: "Avg Total",
            aText: formatTicks(snapA.avgTotal, 1),
            bText: formatTicks(snapB.avgTotal, 1),
            aNum: snapA.avgTotal,
            bNum: snapB.avgTotal,
            delta: deltas.avgTotal,
            unit: "t",
            decimals: 1,
            lowerBetter: true,
          },
          {
            name: "P95 Total",
            aText: formatTicks(snapA.p95Total, 0),
            bText: formatTicks(snapB.p95Total, 0),
            aNum: snapA.p95Total,
            bNum: snapB.p95Total,
            delta: deltas.p95Total,
            unit: "t",
            decimals: 0,
            lowerBetter: true,
          },
          {
            name: "Delivered",
            aText: `${snapA.doneTotal}/${snapA.totalPax}`,
            bText: `${snapB.doneTotal}/${snapB.totalPax}`,
            aNum: snapA.doneTotal,
            bNum: snapB.doneTotal,
            delta: deltas.doneTotal,
            unit: "",
            decimals: 0,
            lowerBetter: false,
          },
          {
            name: "Missed Pickups",
            aText: String(snapA.missedTotal),
            bText: String(snapB.missedTotal),
            aNum: snapA.missedTotal,
            bNum: snapB.missedTotal,
            delta: deltas.missedTotal,
            unit: "",
            decimals: 0,
            lowerBetter: true,
          },
          {
            name: "Idle %",
            aText: `${snapA.idlePct.toFixed(1)}%`,
            bText: `${snapB.idlePct.toFixed(1)}%`,
            aNum: snapA.idlePct,
            bNum: snapB.idlePct,
            delta: deltas.idlePct,
            unit: "%",
            decimals: 1,
            lowerBetter: null,
          },
        ];

        for (let i = 0; i < rows.length; i++) {
          const r = rows[i];
          const tr = document.createElement("tr");

          const tdName = document.createElement("td");
          tdName.className = "cmp-metric-name";
          tdName.textContent = r.name;

          const tdA = document.createElement("td");
          tdA.className = "col-a";
          tdA.textContent = r.aText;

          const tdB = document.createElement("td");
          tdB.className = "col-b";
          tdB.textContent = r.bText;

          const cls = deltaClass(r.delta, r.lowerBetter);
          const tdD = document.createElement("td");
          tdD.className = cls;
          tdD.textContent = formatDeltaVal(r.delta, r.unit, r.decimals);

          const tdPct = document.createElement("td");
          tdPct.className = cls;
          tdPct.textContent = formatPctChange(r.aNum, r.bNum);

          tr.append(tdName, tdA, tdB, tdD, tdPct);
          frag.appendChild(tr);
        }
        summaryTableBody.appendChild(frag);
      }
    }

    function syncDoneBadges(u) {
      const doneA = !runA.isLive && u > runA.maxTick + 1e-4;
      const doneB = !runB.isLive && u > runB.maxTick + 1e-4;
      if (doneA === ui.lastDoneA && doneB === ui.lastDoneB) return;
      ui.lastDoneA = doneA;
      ui.lastDoneB = doneB;
      const doneAText = doneA ? `Done @ t${runA.maxTick}` : "";
      const doneBText = doneB ? `Done @ t${runB.maxTick}` : "";
      setElText("cmp-ts-a-status", doneAText);
      setElText("cmp-ts-b-status", doneBText);
      setElText("cmp-matrix-a-status", doneAText);
      setElText("cmp-matrix-b-status", doneBText);
    }

    function update(u, opts = {}) {
      const viewMode = opts.viewMode || "split";
      const selectedRun = opts.selectedRun != null ? opts.selectedRun : -1;
      const selectedCar = opts.selectedCar != null ? opts.selectedCar : -1;
      const force = Boolean(opts.force);

      ui.lastTick = u;
      if (viewMode === "3d") {
        if (hoverTip) hoverTip.style.display = "none";
        return;
      }

      const curMinTick = getSharedMinTick();
      const curMaxTick = getSharedMaxTick();
      const uA = Math.max(runA.tickOffset || 0, Math.min(runA.maxTick, u));
      const uB = Math.max(runB.tickOffset || 0, Math.min(runB.maxTick, u));
      const t0A = Math.min(runA.maxTick, Math.floor(uA));
      const t0B = Math.min(runB.maxTick, Math.floor(uB));

      const needsHeavy =
        force ||
        ui.lastSnapT0A !== t0A ||
        ui.lastSnapT0B !== t0B ||
        ui.lastSelectedRun !== selectedRun ||
        ui.lastSelectedCar !== selectedCar ||
        ui.lastHistMetric !== ui.histMetric ||
        ui.lastViewMode !== viewMode ||
        !ui.snapA ||
        !ui.snapB;

      if (needsHeavy) {
        ui.snapA = computeSnapshot(runA, t0A, { activeBank: -1, maxWorst: 5 });
        ui.snapB = computeSnapshot(runB, t0B, { activeBank: -1, maxWorst: 5 });
        ui.deltas = computeKpiDeltas(ui.snapA, ui.snapB);
        ui.lastSnapT0A = t0A;
        ui.lastSnapT0B = t0B;
        ui.lastSelectedRun = selectedRun;
        ui.lastSelectedCar = selectedCar;
        ui.lastHistMetric = ui.histMetric;
        ui.lastViewMode = viewMode;
        ui.lastDoneA = null;
        ui.lastDoneB = null;

        drawComparisonHistogram(histCanvas, runA, runB, ui.snapA, ui.snapB, {
          metric: ui.histMetric,
        });
        renderComparisonKpisAndTable(ui.snapA, ui.snapB, ui.deltas, u);
      } else {
        syncDoneBadges(u);
      }

      // Paired Time-Space diagrams on identical shared X axis [curMinTick .. curMaxTick]
      const tsMetaA = drawTimeSpace(tsACanvas, runA, u, {
        activeBank: -1,
        selectedCar: selectedRun === 0 ? selectedCar : -1,
        minTickAxis: curMinTick,
        maxTickAxis: curMaxTick,
      });
      if (tsMetaA) ui.tsPlotA = tsMetaA;

      const tsMetaB = drawTimeSpace(tsBCanvas, runB, u, {
        activeBank: -1,
        selectedCar: selectedRun === 1 ? selectedCar : -1,
        minTickAxis: curMinTick,
        maxTickAxis: curMaxTick,
      });
      if (tsMetaB) ui.tsPlotB = tsMetaB;

      // Overlaid Queue Depth Trend on shared X axis
      const trendMeta = drawComparisonQueueTrend(trendCanvas, runA, runB, u, {
        minTickAxis: curMinTick,
        maxTickAxis: curMaxTick,
      });
      if (trendMeta) ui.trendPlot = trendMeta;

      // Side-by-side 2D Shaft Matrices in Dashboard mode
      if (viewMode === "dashboard" && ui.snapA && ui.snapB) {
        if (matrixACanvas) {
          ui.matrixHitA = drawShaftMatrix(matrixACanvas, runA, uA, ui.snapA, {
            activeBank: -1,
            selectedCar: selectedRun === 0 ? selectedCar : -1,
          });
        }
        if (matrixBCanvas) {
          ui.matrixHitB = drawShaftMatrix(matrixBCanvas, runB, uB, ui.snapB, {
            activeBank: -1,
            selectedCar: selectedRun === 1 ? selectedCar : -1,
          });
        }
      }
    }

    function resize(viewMode, selectedRun, selectedCar) {
      update(ui.lastTick, {
        viewMode: viewMode || ui.lastViewMode || "split",
        selectedRun: selectedRun != null ? selectedRun : ui.lastSelectedRun,
        selectedCar: selectedCar != null ? selectedCar : ui.lastSelectedCar,
        force: true,
      });
    }

    function dispose() {
      for (let i = 0; i < cleanups.length; i++) cleanups[i]();
      cleanups.length = 0;
      if (hoverTip) hoverTip.style.display = "none";
    }

    return {
      update,
      resize,
      setHistMetric,
      getLatestSnapshots: () => ({ snapA: ui.snapA, snapB: ui.snapB, deltas: ui.deltas }),
      dispose,
    };
  }

  return {
    ELEVATOR_PALETTE,
    DOOR_CODES,
    DOOR_NAMES,
    DOOR_SHORT,
    RUN_A_HEX,
    RUN_B_HEX,
    percentile,
    urgencyHex,
    loadHex,
    formatTicks,
    synthesizeBuildingLayout,
    buildDoorPhaseRuns,
    buildNextStopTable,
    formatFloorList,
    getCarDestinationsAtTick,
    getFloorQueueDestinations,
    prepareRunData,
    createLiveRunData,
    appendLiveTick,
    computeSnapshot,
    computeKpiDeltas,
    prepCanvas,
    drawTimeSpace,
    drawHistogram,
    drawQueueTrend,
    drawShaftMatrix,
    drawComparisonHistogram,
    drawComparisonQueueTrend,
    createSingleRunController,
    createComparisonController,
  };
})();
