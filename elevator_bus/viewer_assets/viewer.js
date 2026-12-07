(() => {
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
  const DOOR_HEX = [0x64748b, 0xa855f7, 0x06b6d4, 0xf59e0b, 0x38bdf8, 0x10b981, 0xfb923c];

  const LOAD_STOPS = [
    { t: 0.0, color: new THREE.Color("#38bdf8") },
    { t: 0.30, color: new THREE.Color("#22c55e") },
    { t: 0.68, color: new THREE.Color("#f59e0b") },
    { t: 1.0, color: new THREE.Color("#ef4444") },
  ];

  const URGENT_CYAN = new THREE.Color("#38bdf8");
  const URGENT_AMBER = new THREE.Color("#f59e0b");
  const URGENT_RED = new THREE.Color("#ef233c");
  const ALIGHT_MINT = new THREE.Color("#6ee7b7");
  const ONBOARD_TINT = new THREE.Color("#f8fafc");
  const IDLE_CAR_COLOR = new THREE.Color("#475569");
  const REPOS_CAR_COLOR = new THREE.Color("#7c3aed");
  const DIM_COLOR = new THREE.Color("#131c2e");

  function sampleLoadColor(ratio, out) {
    const r = Math.max(0, Math.min(1, ratio));
    for (let i = 0; i < LOAD_STOPS.length - 1; i++) {
      const a = LOAD_STOPS[i];
      const b = LOAD_STOPS[i + 1];
      if (r <= b.t) {
        const local = b.t === a.t ? 0 : (r - a.t) / (b.t - a.t);
        return out.copy(a.color).lerp(b.color, local);
      }
    }
    return out.copy(LOAD_STOPS[LOAD_STOPS.length - 1].color);
  }

  function sampleUrgencyColor(ratio, out) {
    const r = Math.max(0, Math.min(1, ratio));
    if (r < 0.5) return out.copy(URGENT_CYAN).lerp(URGENT_AMBER, r * 2);
    return out.copy(URGENT_AMBER).lerp(URGENT_RED, (r - 0.5) * 2);
  }

  function elevatorAccentHex(elevatorId) {
    return ELEVATOR_PALETTE[elevatorId % ELEVATOR_PALETTE.length];
  }

  function makeBannerTexture(title, subtitle, accentHex) {
    const canvas = document.createElement("canvas");
    canvas.width = 512;
    canvas.height = 128;
    const ctx = canvas.getContext("2d");

    ctx.fillStyle = "rgba(11, 18, 32, 0.92)";
    ctx.beginPath();
    ctx.roundRect(8, 8, 496, 112, 18);
    ctx.fill();

    ctx.strokeStyle = accentHex;
    ctx.lineWidth = 5;
    ctx.stroke();

    ctx.fillStyle = accentHex;
    ctx.fillRect(18, 22, 12, 84);

    ctx.fillStyle = "#f8fafc";
    ctx.font = "700 40px -apple-system, BlinkMacSystemFont, Segoe UI, sans-serif";
    ctx.textBaseline = "middle";
    ctx.fillText(title, 46, subtitle ? 48 : 64);

    if (subtitle) {
      ctx.fillStyle = "#cbd5e1";
      ctx.font = "600 28px ui-monospace, SFMono-Regular, Menlo, monospace";
      ctx.fillText(subtitle, 46, 90);
    }

    const texture = new THREE.CanvasTexture(canvas);
    texture.colorSpace = THREE.SRGBColorSpace;
    texture.needsUpdate = true;
    return texture;
  }

  function makeBadgeTexture(text, subtext, accentHex) {
    const canvas = document.createElement("canvas");
    canvas.width = 256;
    canvas.height = 96;
    const ctx = canvas.getContext("2d");

    ctx.fillStyle = "rgba(15, 23, 42, 0.92)";
    ctx.beginPath();
    ctx.roundRect(6, 6, 244, 84, 14);
    ctx.fill();

    ctx.strokeStyle = accentHex;
    ctx.lineWidth = 4;
    ctx.stroke();

    ctx.fillStyle = accentHex;
    ctx.fillRect(14, 18, 10, 60);

    ctx.fillStyle = "#f8fafc";
    ctx.font = "700 40px ui-monospace, SFMono-Regular, Menlo, monospace";
    ctx.textBaseline = "middle";
    ctx.fillText(text, 38, subtext ? 38 : 49);

    if (subtext) {
      ctx.fillStyle = "#fbbf24";
      ctx.font = "700 22px ui-monospace, SFMono-Regular, Menlo, monospace";
      ctx.fillText(subtext, 38, 70);
    }

    const texture = new THREE.CanvasTexture(canvas);
    texture.colorSpace = THREE.SRGBColorSpace;
    texture.needsUpdate = true;
    return texture;
  }

  function makeFloorLabelTexture(floorNum, isLobby) {
    const canvas = document.createElement("canvas");
    canvas.width = 160;
    canvas.height = 56;
    const ctx = canvas.getContext("2d");

    ctx.fillStyle = isLobby ? "rgba(120, 53, 15, 0.88)" : "rgba(15, 23, 42, 0.78)";
    ctx.beginPath();
    ctx.roundRect(4, 4, 152, 48, 10);
    ctx.fill();

    ctx.strokeStyle = isLobby ? "#f59e0b" : "rgba(148, 163, 184, 0.34)";
    ctx.lineWidth = 2.5;
    ctx.stroke();

    ctx.fillStyle = isLobby ? "#fde68a" : "#cbd5e1";
    ctx.font = "700 26px ui-monospace, SFMono-Regular, Menlo, monospace";
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.fillText(isLobby ? "F1 · L" : `F${floorNum}`, 80, 29);

    const texture = new THREE.CanvasTexture(canvas);
    texture.colorSpace = THREE.SRGBColorSpace;
    texture.needsUpdate = true;
    return texture;
  }

  function buildPassengerTimeline(events, shafts) {
    const byId = new Map();
    const list = [];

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
        list.push(p);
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
      }
    }

    // Sort by reqTick while keeping original insertion order for ties (FIFO).
    list.sort((a, b) => a.reqTick - b.reqTick);
    return list;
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

  function computeDoorOpenAmount(dCode, isStationary, e, t0, u, phaseRuns) {
    if (dCode === DOOR_CODES.ALIGHTING || dCode === DOOR_CODES.BOARDING) {
      return 1.0;
    }
    if (dCode === DOOR_CODES.OPENING) {
      const start = phaseRuns.phaseStart[e][t0];
      const len = Math.max(1, phaseRuns.phaseLen[e][t0]);
      return Math.max(0, Math.min(1, (u - start) / len));
    }
    if (dCode === DOOR_CODES.CLOSING) {
      const start = phaseRuns.phaseStart[e][t0];
      const len = Math.max(1, phaseRuns.phaseLen[e][t0]);
      return Math.max(0, Math.min(1, 1.0 - (u - start) / len));
    }
    if (isStationary && phaseRuns.zeroDwellFlash[e][t0]) {
      return 0.75;
    }
    return 0.0;
  }

  function synthesizeBuildingLayout(legacyLayout, config) {
    const shafts = legacyLayout.shafts.map((s, idx) => ({
      elevator_id: s.elevator_id,
      bank_id: 0,
      slot_in_bank: idx,
      width: s.width,
      depth: s.depth,
      flat: { x: (idx - (legacyLayout.num_elevators - 1) * 0.5) * (s.width + 0.6), z: 0, facing: 1 },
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
      min_zone_floor: 2,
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

  function initViewer() {
    const payloadEl = document.getElementById("elevator-bus-data");
    if (!payloadEl) {
      throw new Error("Missing embedded #elevator-bus-data payload");
    }
    const payload = JSON.parse(payloadEl.textContent);
    const eventLog = payload.event_log;
    const config = eventLog.config;
    const ticks = eventLog.ticks;
    const events = eventLog.events;
    const bLayout = payload.building_layout || synthesizeBuildingLayout(payload.layout, config);

    const numFloors = config.num_floors;
    const numElevators = config.num_elevators;
    const capacity = config.capacity;
    const numTicks = ticks.length;
    const maxTick = Math.max(0, numTicks - 1);
    const floorHeight = bLayout.floor_height;
    const banks = bLayout.banks;
    const shafts = bLayout.shafts;
    const numBanks = banks.length;
    const isSmallBuilding = numBanks === 1 && numElevators <= 8;
    const canMorph = numElevators > 4 || numBanks > 1;

    // Unpack ticks into flat TypedArrays for zero-GC scrubbing & 60 FPS at 50-100+ elevators
    const floorArr = new Float32Array(numTicks * numElevators);
    const loadArr = new Uint16Array(numTicks * numElevators);
    const doorArr = new Uint8Array(numTicks * numElevators);
    const dirArr = new Int8Array(numTicks * numElevators);

    for (let t = 0; t < numTicks; t++) {
      const elevs = ticks[t].elevators;
      const base = t * numElevators;
      for (let e = 0; e < numElevators; e++) {
        const es = elevs[e];
        floorArr[base + e] = es.floor;
        loadArr[base + e] = es.load;
        doorArr[base + e] = DOOR_CODES[es.door_state] ?? 0;
        dirArr[base + e] = es.direction === "UP" ? 1 : es.direction === "DOWN" ? -1 : 0;
      }
    }

    const passengers = buildPassengerTimeline(events, shafts);
    const phaseRuns = buildDoorPhaseRuns(doorArr, numTicks, numElevators, events);
    const servedSets = config.served_floors.map((arr) => new Set(arr));
    const isExpressCar = servedSets.map((s) => s.size < numFloors);

    // Populate topbar metadata
    const setText = (id, text) => {
      const el = document.getElementById(id);
      if (el) el.textContent = text;
    };
    setText("meta-dispatcher", eventLog.dispatcher);
    setText("meta-idle", eventLog.idle_policy);
    setText("meta-building", `${numFloors}F · ${numElevators} cars · cap ${capacity}`);
    setText(
      "meta-dwell",
      `${config.door_open_ticks}/${config.transfer_ticks_per_passenger}/${config.door_close_ticks}t`
    );

    // Initialize WebGLRenderer with lightweight performance plumbing
    const viewport = document.getElementById("viewport");
    let renderer;
    try {
      renderer = new THREE.WebGLRenderer({
        antialias: true,
        alpha: true,
        powerPreference: "high-performance",
      });
    } catch (err) {
      const fb = document.getElementById("webgl-fallback");
      if (fb) {
        fb.classList.remove("collapsed");
        fb.textContent = `WebGL unavailable: ${err && err.message ? err.message : String(err)}`;
      }
      return;
    }

    renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    renderer.setSize(Math.max(1, viewport.clientWidth), Math.max(1, viewport.clientHeight));
    renderer.shadowMap.enabled = false;
    renderer.outputColorSpace = THREE.SRGBColorSpace;
    viewport.appendChild(renderer.domElement);

    const scene = new THREE.Scene();
    scene.add(new THREE.HemisphereLight(0xe0f2fe, 0x0f172a, 1.35));

    const keyLight = new THREE.DirectionalLight(0xffffff, 1.12);
    keyLight.position.set(1.1, 1.6, 1.4);
    scene.add(keyLight);

    const rimLight = new THREE.DirectionalLight(0x38bdf8, 0.48);
    rimLight.position.set(-1.3, 0.7, -1.1);
    scene.add(rimLight);

    const buildingH = numFloors * floorHeight;
    const initAspect = Math.max(0.25, viewport.clientWidth / Math.max(1, viewport.clientHeight));
    const maxSpan = Math.max(
      buildingH,
      bLayout.flat_bounds.max_x - bLayout.flat_bounds.min_x,
      bLayout.core_bounds.max_x - bLayout.core_bounds.min_x
    );

    const perspCam = new THREE.PerspectiveCamera(40, initAspect, 0.15, Math.max(2500, maxSpan * 18));
    const orthoCam = new THREE.OrthographicCamera(
      -50 * initAspect,
      50 * initAspect,
      50,
      -50,
      -Math.max(1500, maxSpan * 8),
      Math.max(2500, maxSpan * 18)
    );
    let activeCam = perspCam;

    const controls = new OrbitControls(activeCam, renderer.domElement);
    controls.enableDamping = true;
    controls.dampingFactor = 0.09;
    controls.screenSpacePanning = true;

    const state = {
      currentTick: 0,
      playing: maxTick > 0,
      speed: 2.0,
      lastTimestamp: null,
      morph: 1.0, // 1.0 = 3D architectural core, 0.0 = flat unfolded elevation wall
      targetMorph: 1.0,
      isOrtho: false,
      isolatedBank: -1,
      selectedCar: -1,
      followCar: false,
      cutawayMode: false,
      lastUiTick: -1,
      fpsFrames: 0,
      fpsAccum: 0,
      cameraFly: null,
      customPins: [],
      nextPinNum: 1,
    };

    // Cancel automatic camera flight if user manually interacts with the viewport
    controls.addEventListener("start", () => {
      state.cameraFly = null;
    });

    function applyMouseScheme() {
      if (state.isOrtho) {
        controls.mouseButtons = {
          LEFT: THREE.MOUSE.PAN,
          MIDDLE: THREE.MOUSE.DOLLY,
          RIGHT: THREE.MOUSE.ROTATE,
        };
      } else {
        controls.mouseButtons = {
          LEFT: THREE.MOUSE.ROTATE,
          MIDDLE: THREE.MOUSE.DOLLY,
          RIGHT: THREE.MOUSE.PAN,
        };
      }
    }

    function getActiveBounds(bankId, morphTarget = state.targetMorph) {
      const useCore = morphTarget > 0.5;
      if (bankId >= 0 && banks[bankId]) {
        const b = banks[bankId];
        const bb = useCore ? b.core_bounds : b.flat_bounds;
        return {
          min_x: bb.min_x,
          max_x: bb.max_x,
          min_y: 0.0,
          max_y: Math.max(Math.min(buildingH, 10 * floorHeight), b.max_zone_floor * floorHeight + floorHeight),
          min_z: bb.min_z,
          max_z: bb.max_z,
        };
      }
      return useCore ? bLayout.core_bounds : bLayout.flat_bounds;
    }

    function computeCameraPose(
      preset,
      bankId = state.isolatedBank,
      floorFocus = null,
      morphTarget = state.targetMorph,
      forceOrtho = null
    ) {
      const b = getActiveBounds(bankId, morphTarget);
      let cx = (b.min_x + b.max_x) * 0.5;
      let cy = (b.min_y + b.max_y) * 0.5;
      const cz = (b.min_z + b.max_z) * 0.5;
      const w = Math.max(4, b.max_x - b.min_x);
      let h = Math.max(4, b.max_y - b.min_y);
      const d = Math.max(4, b.max_z - b.min_z);

      const aspect = Math.max(0.25, viewport.clientWidth / Math.max(1, viewport.clientHeight));
      const useCore = morphTarget > 0.5;

      if (preset === "corridor") {
        // Step right inside the active bank's corridor looking along its served floors
        const focusBankIdx = bankId >= 0 ? bankId : 0;
        const bk = banks[focusBankIdx];
        const bb = useCore ? bk.core_bounds : bk.flat_bounds;
        const bcx = (bb.min_x + bb.max_x) * 0.5;
        const bcz = (bb.min_z + bb.max_z) * 0.5;
        const midFloor = Math.round((bk.min_zone_floor + bk.max_zone_floor) * 0.5);
        const focusY = (Math.max(1, midFloor) - 1) * floorHeight + floorHeight * 0.6;
        const target = new THREE.Vector3(bcx, focusY, bcz);
        const pos = useCore
          ? new THREE.Vector3(bb.min_x - 3.2, focusY + 1.8, bcz + 0.25)
          : new THREE.Vector3(bcx, focusY + 1.4, bb.max_z + 10.5);
        return { pos, target, isOrtho: false, orthoHalfH: 14, orthoZoom: 1.0 };
      }

      const isFullHeight =
        floorFocus === null && preset !== "lobby" && preset !== "mid" && preset !== "sky";
      if (floorFocus !== null) {
        cy = (floorFocus - 1) * floorHeight + floorHeight * 0.5;
        h = Math.min(h, Math.max(8, Math.min(16, numFloors * 0.4)) * floorHeight);
      } else if (preset === "lobby") {
        cy = Math.min(buildingH * 0.35, 4.5 * floorHeight);
        h = Math.min(buildingH, 10 * floorHeight);
      } else if (preset === "mid") {
        cy = buildingH * 0.5;
        h = Math.min(buildingH, Math.max(10, numFloors * 0.36) * floorHeight);
      } else if (preset === "sky") {
        const topSlice = Math.min(buildingH, Math.max(10, numFloors * 0.34) * floorHeight);
        cy = Math.max(topSlice * 0.5, buildingH - topSlice * 0.5);
        h = topSlice;
      }

      const wantsOrtho =
        forceOrtho !== null
          ? forceOrtho
          : state.isOrtho && preset !== "top" && preset !== "lobby";

      // Account for top banners & left floor badges so Flat Ortho fits snugly edge-to-edge
      let fitW = w;
      let fitH = h;
      if (wantsOrtho) {
        const topExtra = isFullHeight ? (isSmallBuilding ? 2.0 : 5.2) : 1.5;
        const leftExtra = bankId < 0 ? (numFloors > 25 ? 4.8 : 2.2) : 1.0;
        fitW = w + leftExtra + 1.6;
        fitH = h + topExtra + 1.2;
        if (isFullHeight) {
          cy += (topExtra - 0.6) * 0.5;
        }
        if (bankId < 0) {
          cx -= leftExtra * 0.35;
        }
      }

      const target = new THREE.Vector3(cx, cy, cz);

      let dir;
      if (preset === "front" || wantsOrtho) {
        dir = new THREE.Vector3(0.0, 0.0, 1.0);
      } else if (preset === "top") {
        dir = new THREE.Vector3(0.0, 0.96, 0.28).normalize();
      } else if (preset === "lobby") {
        dir = new THREE.Vector3(0.32, 0.14, 0.94).normalize();
      } else {
        dir = useCore
          ? new THREE.Vector3(0.60, 0.26, 0.75).normalize()
          : new THREE.Vector3(0.22, 0.10, 0.97).normalize();
      }

      const halfH = Math.max(fitH * 0.5, (fitW * 0.5) / aspect) * 1.04;
      const tanV = Math.tan(THREE.MathUtils.degToRad(perspCam.fov * 0.5));
      const tanH = tanV * aspect;
      const effW = Math.hypot(w, d) * (preset === "front" ? 0.58 : 0.68);
      const effH = preset === "top" ? Math.hypot(w, d) * 0.66 : h * 0.54;
      const dist = Math.max(effH / tanV, effW / tanH) * 1.14 + Math.max(w, d) * 0.32;

      const pos = wantsOrtho
        ? target.clone().addScaledVector(dir, Math.max(220, maxSpan * 2.4))
        : target.clone().addScaledVector(dir, dist);

      return { pos, target, isOrtho: wantsOrtho, orthoHalfH: halfH, orthoZoom: 1.0 };
    }

    function applyCameraImmediate(pose) {
      const aspect = Math.max(0.25, viewport.clientWidth / Math.max(1, viewport.clientHeight));
      state.isOrtho = pose.isOrtho;
      if (pose.isOrtho) {
        const hh = pose.orthoHalfH;
        orthoCam.left = -hh * aspect;
        orthoCam.right = hh * aspect;
        orthoCam.top = hh;
        orthoCam.bottom = -hh;
        orthoCam.zoom = pose.orthoZoom || 1.0;
        orthoCam.position.copy(pose.pos);
        orthoCam.updateProjectionMatrix();
        activeCam = orthoCam;
      } else {
        perspCam.aspect = aspect;
        perspCam.position.copy(pose.pos);
        perspCam.updateProjectionMatrix();
        activeCam = perspCam;
      }
      controls.object = activeCam;
      controls.target.copy(pose.target);
      applyMouseScheme();
      controls.update();
      syncViewToggleUI();
    }

    function flyToPose(pose, durationMs = 420) {
      state.followCar = false;
      syncFollowButton();
      // Compare against the actual active camera so projection toggles never get skipped
      const currentlyOrtho = activeCam === orthoCam;
      if (pose.isOrtho !== currentlyOrtho) {
        applyCameraImmediate(pose);
        state.cameraFly = null;
        return;
      }
      state.cameraFly = {
        startMs: performance.now(),
        durationMs,
        startPos: activeCam.position.clone(),
        endPos: pose.pos.clone(),
        startTarget: controls.target.clone(),
        endTarget: pose.target.clone(),
        startHalfH: orthoCam.top,
        endHalfH: pose.orthoHalfH,
        startZoom: orthoCam.zoom,
        endZoom: pose.orthoZoom || 1.0,
      };
    }

    function frameCamera(
      preset,
      bankId = state.isolatedBank,
      floorFocus = null,
      instant = false,
      forceOrtho = null
    ) {
      const pose = computeCameraPose(preset, bankId, floorFocus, state.targetMorph, forceOrtho);
      if (instant) {
        state.cameraFly = null;
        applyCameraImmediate(pose);
      } else {
        flyToPose(pose);
      }
    }

    // Helper for interpolated shaft & bank positions across morph [0..1]
    function shaftPos(e, m, out) {
      const s = shafts[e];
      out.x = s.flat.x + (s.core.x - s.flat.x) * m;
      out.z = s.flat.z + (s.core.z - s.flat.z) * m;
      out.facing = m > 0.5 ? s.core.facing : s.flat.facing;
    }

    function bankCenter(bIdx, m, out) {
      const b = banks[bIdx];
      const fx = (b.flat_bounds.min_x + b.flat_bounds.max_x) * 0.5;
      const fz = (b.flat_bounds.min_z + b.flat_bounds.max_z) * 0.5;
      const cx = (b.core_bounds.min_x + b.core_bounds.max_x) * 0.5;
      const cz = (b.core_bounds.min_z + b.core_bounds.max_z) * 0.5;
      out.x = fx + (cx - fx) * m;
      out.z = fz + (cz - fz) * m;
      out.w = (b.flat_bounds.max_x - b.flat_bounds.min_x) * (1 - m) + (b.core_bounds.max_x - b.core_bounds.min_x) * m;
      out.d = (b.flat_bounds.max_z - b.flat_bounds.min_z) * (1 - m) + (b.core_bounds.max_z - b.core_bounds.min_z) * m;
    }

    // ---- Build 100% Instanced Scene (~16-20 draw calls total across 1 to 100+ elevators!) ----
    const scratchObj = new THREE.Object3D();
    const scratchColor = new THREE.Color();
    const scratchColor2 = new THREE.Color();
    const bankColors = banks.map((b) => new THREE.Color(b.color));
    const elevatorColors = Array.from({ length: numElevators }, (_, e) => new THREE.Color(elevatorAccentHex(e)));

    // 1) Express shaft guide rails (2 sleek vertical rails per shaft = 1 InstancedMesh)
    const railGeo = new THREE.BoxGeometry(0.06, buildingH, 0.06);
    const railMat = new THREE.MeshBasicMaterial({ color: 0xffffff, transparent: true, opacity: 0.28 });
    const railMesh = new THREE.InstancedMesh(railGeo, railMat, numElevators * 2);
    railMesh.frustumCulled = false;
    scene.add(railMesh);

    // 2) Served-zone stair-step backdrop panels (1 panel per bank spanning its active floors)
    const zonePanelGeo = new THREE.BoxGeometry(1, 1, 1);
    const zonePanelMat = new THREE.MeshBasicMaterial({
      color: 0xffffff,
      transparent: true,
      opacity: 0.08,
      depthWrite: false,
    });
    const zonePanelMesh = new THREE.InstancedMesh(zonePanelGeo, zonePanelMat, numBanks);
    zonePanelMesh.frustumCulled = false;
    scene.add(zonePanelMesh);

    // 3) Architectural floor slab trims (adaptive density: every floor for small buildings, every 5th + zone boundaries for tall)
    const majorFloors = [];
    const boundarySet = new Set([1, numFloors]);
    for (let bIdx = 0; bIdx < numBanks; bIdx++) {
      boundarySet.add(banks[bIdx].min_zone_floor);
      boundarySet.add(banks[bIdx].max_zone_floor);
    }
    const trimStep = numFloors <= 18 ? 1 : 5;
    for (let f = 1; f <= numFloors; f++) {
      if (f === 1 || f % trimStep === 0 || boundarySet.has(f)) {
        majorFloors.push(f);
      }
    }
    const floorTrimGeo = new THREE.BoxGeometry(1, 0.08, 1);
    const floorTrimMat = new THREE.MeshBasicMaterial({
      color: 0xffffff,
      transparent: true,
      opacity: numFloors <= 18 ? 0.22 : 0.34,
      depthWrite: false,
    });
    const floorTrimMesh = new THREE.InstancedMesh(floorTrimGeo, floorTrimMat, numBanks * majorFloors.length);
    floorTrimMesh.frustumCulled = false;
    scene.add(floorTrimMesh);

    // 4) Served landing sills (ONLY on served floors — clean express shafts without amber clutter!)
    const servedPairs = [];
    for (let e = 0; e < numElevators; e++) {
      const fs = config.served_floors[e];
      for (let k = 0; k < fs.length; k++) {
        servedPairs.push({ e, f: fs[k], bankId: shafts[e].bank_id });
      }
    }
    const sillGeo = new THREE.BoxGeometry(bLayout.shaft_width * 0.84, 0.07, 0.14);
    const sillMat = new THREE.MeshBasicMaterial({ color: 0xffffff });
    const sillMesh = new THREE.InstancedMesh(sillGeo, sillMat, Math.max(1, servedPairs.length));
    sillMesh.frustumCulled = false;
    scene.add(sillMesh);

    // 5) Header badges: per-shaft badges for small buildings, crisp Bank Banners for multi-bank/large
    const shaftBadges = [];
    const bankBanners = [];
    if (isSmallBuilding) {
      for (let e = 0; e < numElevators; e++) {
        const tex = makeBadgeTexture(`E${e}`, isExpressCar[e] ? "EXP" : "", elevatorAccentHex(e));
        const spr = new THREE.Sprite(
          new THREE.SpriteMaterial({ map: tex, transparent: true, depthWrite: false })
        );
        spr.scale.set(2.0, 0.75, 1);
        scene.add(spr);
        shaftBadges.push(spr);
      }
    } else {
      for (let bIdx = 0; bIdx < numBanks; bIdx++) {
        const b = banks[bIdx];
        const tex = makeBannerTexture(
          `${b.short} · ${b.name}`,
          `${b.band_label} (${b.elevator_ids.length} cars)`,
          b.color
        );
        const spr = new THREE.Sprite(
          new THREE.SpriteMaterial({ map: tex, transparent: true, depthWrite: false })
        );
        spr.scale.set(13.0, 3.25, 1);
        scene.add(spr);
        bankBanners.push(spr);
      }
    }

    // Sparse floor labels along left edge
    const labelStep = numFloors <= 18 ? 1 : numFloors <= 60 ? 5 : 10;
    const floorSprites = [];
    for (let f = 1; f <= numFloors; f++) {
      if (f !== 1 && f !== numFloors && f % labelStep !== 0) continue;
      const spr = new THREE.Sprite(
        new THREE.SpriteMaterial({
          map: makeFloorLabelTexture(f, f === 1),
          transparent: true,
          depthWrite: false,
        })
      );
      const scaleMult = numFloors > 25 ? 2.1 : 1.0;
      spr.scale.set(1.75 * scaleMult, 0.62 * scaleMult, 1);
      scene.add(spr);
      floorSprites.push({ f, spr });
    }

    // 6) INSTANCED ELEVATOR CARS (7 InstancedMeshes total regardless of elevator count!)
    const carW = bLayout.shaft_width * 0.84;
    const carD = bLayout.shaft_depth * 0.82;
    const carH = floorHeight * 0.84;

    // Translucent tinted cabin shell (lets you see onboard passengers inside up close!)
    const carBodyMesh = new THREE.InstancedMesh(
      new THREE.BoxGeometry(carW, carH, carD),
      new THREE.MeshStandardMaterial({
        color: 0xffffff,
        roughness: 0.35,
        metalness: 0.18,
        transparent: true,
        opacity: isSmallBuilding ? 0.38 : 0.72,
      }),
      numElevators
    );
    carBodyMesh.frustumCulled = false;
    scene.add(carBodyMesh);

    // Solid glowing load status trim along the car face (vivid even at 50x100 zoom-out)
    const carFaceMesh = new THREE.InstancedMesh(
      new THREE.BoxGeometry(carW * 0.9, isSmallBuilding ? 0.14 : carH * 0.72, 0.08),
      new THREE.MeshBasicMaterial({ color: 0xffffff }),
      numElevators
    );
    carFaceMesh.frustumCulled = false;
    scene.add(carFaceMesh);

    // Sliding doors (left + right instanced)
    const doorW = carW * 0.43;
    const doorGeo = new THREE.BoxGeometry(doorW, carH * 0.78, 0.06);
    const doorMat = new THREE.MeshStandardMaterial({
      color: 0xffffff,
      roughness: 0.38,
      metalness: 0.52,
      transparent: true,
      opacity: 0.84,
    });
    const leftDoorMesh = new THREE.InstancedMesh(doorGeo, doorMat, numElevators);
    const rightDoorMesh = new THREE.InstancedMesh(doorGeo, doorMat, numElevators);
    leftDoorMesh.frustumCulled = false;
    rightDoorMesh.frustumCulled = false;
    scene.add(leftDoorMesh, rightDoorMesh);

    // Roof door-state beacon
    const beaconMesh = new THREE.InstancedMesh(
      new THREE.BoxGeometry(carW * 0.7, 0.18, 0.3),
      new THREE.MeshBasicMaterial({ color: 0xffffff }),
      numElevators
    );
    beaconMesh.frustumCulled = false;
    scene.add(beaconMesh);

    // Threshold doorway glow strip
    const thresholdMesh = new THREE.InstancedMesh(
      new THREE.BoxGeometry(carW * 0.88, 0.08, 0.16),
      new THREE.MeshBasicMaterial({ color: 0xffffff }),
      numElevators
    );
    thresholdMesh.frustumCulled = false;
    scene.add(thresholdMesh);

    // Direction chevron cone
    const dirMesh = new THREE.InstancedMesh(
      new THREE.ConeGeometry(0.22, 0.42, 4),
      new THREE.MeshBasicMaterial({ color: 0xffffff }),
      numElevators
    );
    dirMesh.frustumCulled = false;
    scene.add(dirMesh);

    // Selection wireframe cage (1 mesh reused for currently selected car)
    const selRing = new THREE.Mesh(
      new THREE.BoxGeometry(carW + 0.36, carH + 0.36, carD + 0.36),
      new THREE.MeshBasicMaterial({ color: 0x38bdf8, wireframe: true })
    );
    selRing.visible = false;
    scene.add(selRing);

    // 7) INSTANCED FLOOR QUEUE HEATBARS (macro-scale demand bars readable from 100F away!)
    const heatbarMesh = new THREE.InstancedMesh(
      new THREE.BoxGeometry(1, floorHeight * 0.42, 0.52),
      new THREE.MeshBasicMaterial({ color: 0xffffff }),
      Math.max(1, numBanks * numFloors)
    );
    heatbarMesh.count = 0;
    heatbarMesh.frustumCulled = false;
    scene.add(heatbarMesh);

    // 8) INSTANCED 3D PASSENGERS (body + head)
    const maxPax = Math.max(1, passengers.length);
    const paxBodyMesh = new THREE.InstancedMesh(
      new THREE.CylinderGeometry(0.14, 0.19, 0.7, 7),
      new THREE.MeshBasicMaterial({ color: 0xffffff }),
      maxPax
    );
    paxBodyMesh.count = 0;
    paxBodyMesh.frustumCulled = false;
    scene.add(paxBodyMesh);

    const paxHeadMesh = new THREE.InstancedMesh(
      new THREE.SphereGeometry(0.15, 7, 7),
      new THREE.MeshBasicMaterial({ color: 0xffffff }),
      maxPax
    );
    paxHeadMesh.count = 0;
    paxHeadMesh.frustumCulled = false;
    scene.add(paxHeadMesh);

    // Pre-allocated scratch buffers
    const carCurrentY = new Float32Array(numElevators);
    const bankFloorWaitCount = new Int32Array(numBanks * numFloors);
    const bankFloorMaxWait = new Float32Array(numBanks * numFloors);
    const floorWaitCount = new Int32Array(numFloors);
    const floorMaxWait = new Float32Array(numFloors);
    const bankWaitTotal = new Int32Array(numBanks);
    const bankMaxWait = new Float32Array(numBanks);
    const bankLoadSum = new Int32Array(numBanks);
    const waitSlots = new Int32Array(numElevators * numFloors);
    const onboardSlots = new Int32Array(numElevators);
    const waitUrgencyScale = Math.max(18, numFloors * 1.4);
    const sPos = { x: 0, z: 0, facing: 1 };
    const bPos = { x: 0, z: 0, w: 0, d: 0 };

    let lastGeoMorph = -1;
    let lastGeoIso = -999;
    let lastGeoCut = null;

    function updateArchitecture(m) {
      if (
        Math.abs(m - lastGeoMorph) < 1e-4 &&
        state.isolatedBank === lastGeoIso &&
        state.cutawayMode === lastGeoCut
      ) {
        return;
      }
      lastGeoMorph = m;
      lastGeoIso = state.isolatedBank;
      lastGeoCut = state.cutawayMode;

      // Shaft guide rails
      let rIdx = 0;
      for (let e = 0; e < numElevators; e++) {
        const bankId = shafts[e].bank_id;
        const hidden = state.isolatedBank >= 0 && bankId !== state.isolatedBank && state.cutawayMode;
        const dimmed = state.isolatedBank >= 0 && bankId !== state.isolatedBank;
        shaftPos(e, m, sPos);
        const col = dimmed
          ? DIM_COLOR
          : isSmallBuilding
          ? elevatorColors[e]
          : bankColors[bankId];

        for (let side = -1; side <= 1; side += 2) {
          scratchObj.position.set(sPos.x + side * (bLayout.shaft_width * 0.48), buildingH * 0.5, sPos.z);
          scratchObj.rotation.set(0, 0, 0);
          scratchObj.scale.set(hidden ? 0 : 1, hidden ? 0 : 1, hidden ? 0 : 1);
          scratchObj.updateMatrix();
          railMesh.setMatrixAt(rIdx, scratchObj.matrix);
          railMesh.setColorAt(rIdx, col);
          rIdx++;
        }

        if (isSmallBuilding && shaftBadges[e]) {
          shaftBadges[e].position.set(sPos.x, buildingH + 0.85, sPos.z);
        }
      }
      railMesh.instanceMatrix.needsUpdate = true;
      railMesh.instanceColor.needsUpdate = true;

      // Zone backdrops, bank banners, floor trims
      let trimIdx = 0;
      for (let bIdx = 0; bIdx < numBanks; bIdx++) {
        const b = banks[bIdx];
        const hidden = state.isolatedBank >= 0 && bIdx !== state.isolatedBank && state.cutawayMode;
        const dimmed = state.isolatedBank >= 0 && bIdx !== state.isolatedBank;
        bankCenter(bIdx, m, bPos);

        const zoneY0 = (b.min_zone_floor - 1) * floorHeight;
        const zoneY1 = b.max_zone_floor * floorHeight;
        const zoneH = Math.max(floorHeight, zoneY1 - zoneY0);

        scratchObj.position.set(bPos.x, (zoneY0 + zoneY1) * 0.5, bPos.z - (1 - m) * 1.1);
        scratchObj.rotation.set(0, 0, 0);
        const showZone = !hidden && (numBanks > 1 || b.is_express);
        scratchObj.scale.set(
          showZone ? bPos.w : 0,
          showZone ? zoneH : 0,
          showZone ? (m > 0.5 ? bPos.d : 0.16) : 0
        );
        scratchObj.updateMatrix();
        zonePanelMesh.setMatrixAt(bIdx, scratchObj.matrix);
        zonePanelMesh.setColorAt(bIdx, dimmed ? DIM_COLOR : bankColors[bIdx]);

        if (!isSmallBuilding && bankBanners[bIdx]) {
          const bannerY = (m > 0.5 ? b.max_zone_floor * floorHeight : buildingH) + 3.0;
          bankBanners[bIdx].position.set(bPos.x, bannerY, bPos.z);
          bankBanners[bIdx].visible = !hidden;
          bankBanners[bIdx].material.opacity = dimmed ? 0.22 : 1.0;
        }

        for (let k = 0; k < majorFloors.length; k++) {
          const f = majorFloors[k];
          const isLobby = f === 1;
          const isBandEdge = numBanks > 1 && (f === b.min_zone_floor || f === b.max_zone_floor);
          const y = (f - 1) * floorHeight - 0.04;
          scratchObj.position.set(bPos.x, y, bPos.z);
          scratchObj.rotation.set(0, 0, 0);
          scratchObj.scale.set(
            hidden ? 0 : bPos.w,
            hidden ? 0 : isLobby ? 2.2 : isBandEdge ? 1.5 : 0.8,
            hidden ? 0 : bPos.d
          );
          scratchObj.updateMatrix();
          floorTrimMesh.setMatrixAt(trimIdx, scratchObj.matrix);
          if (dimmed) scratchColor.copy(DIM_COLOR);
          else if (isLobby) scratchColor.set("#f59e0b");
          else if (isBandEdge) scratchColor.copy(bankColors[bIdx]);
          else scratchColor.set("#334155");
          floorTrimMesh.setColorAt(trimIdx, scratchColor);
          trimIdx++;
        }
      }
      zonePanelMesh.instanceMatrix.needsUpdate = true;
      zonePanelMesh.instanceColor.needsUpdate = true;
      floorTrimMesh.instanceMatrix.needsUpdate = true;
      floorTrimMesh.instanceColor.needsUpdate = true;

      // Served landing sills
      for (let i = 0; i < servedPairs.length; i++) {
        const sp = servedPairs[i];
        const hidden = state.isolatedBank >= 0 && sp.bankId !== state.isolatedBank && state.cutawayMode;
        const dimmed = state.isolatedBank >= 0 && sp.bankId !== state.isolatedBank;
        shaftPos(sp.e, m, sPos);
        scratchObj.position.set(
          sPos.x,
          (sp.f - 1) * floorHeight + 0.03,
          sPos.z + sPos.facing * (bLayout.shaft_depth * 0.5 + 0.06)
        );
        scratchObj.rotation.set(0, 0, 0);
        scratchObj.scale.set(hidden ? 0 : 1, hidden ? 0 : 1, hidden ? 0 : 1);
        scratchObj.updateMatrix();
        sillMesh.setMatrixAt(i, scratchObj.matrix);
        if (dimmed) {
          scratchColor.copy(DIM_COLOR);
        } else {
          const baseC = isSmallBuilding ? elevatorColors[sp.e] : bankColors[sp.bankId];
          scratchColor.copy(baseC).lerp(DIM_COLOR, isExpressCar[sp.e] ? 0.15 : 0.45);
        }
        sillMesh.setColorAt(i, scratchColor);
      }
      if (servedPairs.length > 0) {
        sillMesh.instanceMatrix.needsUpdate = true;
        sillMesh.instanceColor.needsUpdate = true;
      }

      // Left-edge floor labels
      const bRef = m > 0.5 ? bLayout.core_bounds : bLayout.flat_bounds;
      const offsetX = numFloors > 25 ? 2.6 : 1.1;
      for (let i = 0; i < floorSprites.length; i++) {
        const fs = floorSprites[i];
        fs.spr.position.set(
          bRef.min_x - offsetX,
          (fs.f - 1) * floorHeight + 0.55,
          m > 0.5 ? bRef.max_z - 0.3 : 0.35
        );
      }
    }

    // ---- Build UI: Top Bank Pills + Right Sidebar Roster / Bank Accordion ----
    const topPillsEl = document.getElementById("bank-pills");
    const bankListEl = document.getElementById("bank-list");
    const rosterEl = document.getElementById("car-roster");
    const rosterTitle = document.getElementById("roster-title");
    const rosterHint = document.getElementById("roster-hint");
    const bankPillEls = [];
    const bankCardEls = [];
    const carChipEls = new Array(numElevators);
    const rosterCells = new Array(numElevators);

    if (numBanks > 1) {
      const addTopPill = (label, sub, color, bankId) => {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "bank-pill" + (bankId === -1 ? " active" : "");
        if (color) {
          const dot = document.createElement("span");
          dot.className = "bank-dot";
          dot.style.background = color;
          btn.appendChild(dot);
        }
        btn.appendChild(document.createTextNode(label));
        if (sub) {
          const sp = document.createElement("span");
          sp.className = "pill-sub";
          sp.textContent = sub;
          btn.appendChild(sp);
        }
        btn.addEventListener("click", () => selectBank(bankId));
        topPillsEl.appendChild(btn);
        bankPillEls.push({ bankId, el: btn });
      };
      addTopPill(`All ${numElevators}`, `F1–${numFloors}`, null, -1);
      for (let bIdx = 0; bIdx < numBanks; bIdx++) {
        const b = banks[bIdx];
        addTopPill(b.short, b.band_label, b.color, bIdx);
      }
    } else {
      topPillsEl.classList.add("empty");
    }

    if (isSmallBuilding) {
      bankListEl.classList.add("collapsed");
      rosterTitle.textContent = `Elevators (${numElevators})`;
      rosterHint.textContent = "Click to follow";
      for (let e = 0; e < numElevators; e++) {
        const row = document.createElement("div");
        row.className = "car-row";

        const swatch = document.createElement("span");
        swatch.className = "car-swatch";
        swatch.style.backgroundColor = elevatorAccentHex(e);

        const idSpan = document.createElement("span");
        idSpan.className = "car-id";
        idSpan.textContent = isExpressCar[e] ? `E${e}*` : `E${e}`;
        if (isExpressCar[e]) {
          idSpan.title = `Express: serves ${servedSets[e].size}/${numFloors} floors`;
        }

        const floorSpan = document.createElement("span");
        floorSpan.className = "car-floor";
        floorSpan.textContent = "F1";

        const loadSpan = document.createElement("span");
        loadSpan.className = "car-load";
        loadSpan.textContent = `0/${capacity}`;

        const stateSpan = document.createElement("span");
        stateSpan.className = "car-state state-IDLE";
        stateSpan.textContent = "IDLE";

        row.append(swatch, idSpan, floorSpan, loadSpan, stateSpan);
        row.addEventListener("click", () => selectCar(e, false));
        rosterEl.appendChild(row);
        rosterCells[e] = { row, floorSpan, loadSpan, stateSpan };
      }
    } else {
      rosterEl.classList.add("collapsed");
      rosterTitle.textContent = `Banks (${numBanks} · ${numElevators} cars)`;
      rosterHint.textContent = "Click to expand";
      for (let bIdx = 0; bIdx < numBanks; bIdx++) {
        const b = banks[bIdx];
        const card = document.createElement("div");
        card.className = "bank-card";

        const head = document.createElement("div");
        head.className = "bank-head";

        const nameWrap = document.createElement("div");
        nameWrap.className = "bank-name-wrap";
        const dot = document.createElement("span");
        dot.className = "bank-dot";
        dot.style.background = b.color;
        const nameEl = document.createElement("span");
        nameEl.className = "bank-name";
        nameEl.textContent = `${b.short} ${b.name}`;
        const bandEl = document.createElement("span");
        bandEl.className = "bank-band";
        bandEl.textContent = b.band_label;
        nameWrap.append(dot, nameEl, bandEl);

        const isoBtn = document.createElement("button");
        isoBtn.type = "button";
        isoBtn.className = "btn btn-sm";
        isoBtn.textContent = "Focus";
        isoBtn.addEventListener("click", (ev) => {
          ev.stopPropagation();
          selectBank(state.isolatedBank === bIdx ? -1 : bIdx);
        });

        head.append(nameWrap, isoBtn);
        head.addEventListener("click", () => card.classList.toggle("expanded"));

        const stats = document.createElement("div");
        stats.className = "bank-stats";
        const loadText = document.createElement("span");
        loadText.textContent = "Load 0%";
        const meter = document.createElement("div");
        meter.className = "load-meter";
        const meterFill = document.createElement("div");
        meterFill.className = "load-meter-fill";
        meterFill.style.background = b.color;
        meter.appendChild(meterFill);
        const waitText = document.createElement("span");
        waitText.textContent = "Q 0";
        stats.append(loadText, meter, waitText);

        const carsWrap = document.createElement("div");
        carsWrap.className = "bank-cars";
        for (const eid of b.elevator_ids) {
          const chip = document.createElement("div");
          chip.className = "car-chip";
          const cdot = document.createElement("span");
          cdot.className = "car-dot";
          cdot.style.background = "#64748b";
          const cid = document.createElement("span");
          cid.textContent = `E${eid}`;
          const cinfo = document.createElement("span");
          cinfo.style.color = "#94a3b8";
          cinfo.textContent = `F1 0/${capacity}`;
          chip.append(cdot, cid, cinfo);
          chip.addEventListener("click", () => selectCar(eid, true));
          carsWrap.appendChild(chip);
          carChipEls[eid] = { chip, cdot, cinfo };
        }

        card.append(head, stats, carsWrap);
        bankListEl.appendChild(card);
        bankCardEls.push({ card, isoBtn, loadText, meterFill, waitText });
      }
    }

    // ---- Bank / Car Selection & Camera Pins ----
    const selCarPill = document.getElementById("selected-car-pill");
    const selCarText = document.getElementById("selected-car-text");
    const btnFollowCar = document.getElementById("btn-follow-car");
    const btnClearCar = document.getElementById("btn-clear-car");

    function syncFollowButton() {
      btnFollowCar.classList.toggle("active", state.followCar);
      btnFollowCar.textContent = state.followCar ? "Following" : "Follow";
    }

    function selectBank(bankId, shouldFrame = true) {
      state.isolatedBank = bankId;
      state.followCar = false;
      syncFollowButton();
      for (const p of bankPillEls) {
        p.el.classList.toggle("active", p.bankId === bankId);
      }
      for (let i = 0; i < bankCardEls.length; i++) {
        const iso = i === bankId;
        bankCardEls[i].card.classList.toggle("isolated", iso);
        bankCardEls[i].isoBtn.textContent = iso ? "Show All" : "Focus";
        if (iso) bankCardEls[i].card.classList.add("expanded");
      }
      lastGeoIso = -999;
      if (shouldFrame) {
        frameCamera(state.isOrtho ? "front" : "iso", bankId);
      }
    }

    function selectCar(eid, focusBank = false) {
      state.selectedCar = eid;
      for (let i = 0; i < numElevators; i++) {
        if (carChipEls[i]) carChipEls[i].chip.classList.toggle("selected", i === eid);
        if (rosterCells[i]) rosterCells[i].row.classList.toggle("selected", i === eid);
      }
      if (eid >= 0) {
        selCarPill.classList.add("visible");
        if (focusBank && numBanks > 1) {
          const bId = shafts[eid].bank_id;
          if (state.isolatedBank !== bId) selectBank(bId);
        }
      } else {
        selCarPill.classList.remove("visible");
        state.followCar = false;
        syncFollowButton();
        selRing.visible = false;
      }
    }

    btnFollowCar.addEventListener("click", () => {
      if (state.selectedCar < 0) return;
      state.followCar = !state.followCar;
      state.cameraFly = null;
      syncFollowButton();
    });
    btnClearCar.addEventListener("click", () => selectCar(-1));

    // Raycast click on instanced elevator cars
    const raycaster = new THREE.Raycaster();
    const pointer = new THREE.Vector2();
    let downXY = null;
    renderer.domElement.addEventListener("pointerdown", (ev) => {
      downXY = [ev.clientX, ev.clientY];
    });
    renderer.domElement.addEventListener("pointerup", (ev) => {
      if (!downXY) return;
      if (Math.hypot(ev.clientX - downXY[0], ev.clientY - downXY[1]) > 5) return;
      const rect = renderer.domElement.getBoundingClientRect();
      pointer.x = ((ev.clientX - rect.left) / rect.width) * 2 - 1;
      pointer.y = -((ev.clientY - rect.top) / rect.height) * 2 + 1;
      raycaster.setFromCamera(pointer, activeCam);
      const hits = raycaster.intersectObject(carBodyMesh, false);
      if (hits.length > 0 && hits[0].instanceId != null) {
        selectCar(hits[0].instanceId, false);
      }
    });

    // ---- Topbar Mode Controls ----
    const btnMorph = document.getElementById("btn-morph");
    const btnToggleOrtho = document.getElementById("btn-toggle-ortho");
    const btnCutaway = document.getElementById("btn-cutaway");

    function syncViewToggleUI() {
      if (btnToggleOrtho) {
        btnToggleOrtho.textContent = state.isOrtho ? "View: Flat Ortho" : "View: 3D Persp";
        btnToggleOrtho.classList.toggle("active", state.isOrtho);
      }
      if (btnMorph) {
        btnMorph.textContent =
          state.targetMorph < 0.5 ? "Morph → 3D Core (M)" : "Morph → Flat Wall (M)";
      }
      if (btnCutaway) {
        btnCutaway.textContent = state.cutawayMode ? "Isolate: Cutaway" : "Isolate: Ghost Dim";
        btnCutaway.classList.toggle("active", state.cutawayMode);
      }
    }

    if (!canMorph && btnMorph) {
      btnMorph.classList.add("collapsed");
    }
    if (numBanks <= 1 && btnCutaway) {
      btnCutaway.classList.add("collapsed");
    }
    syncViewToggleUI();

    if (btnMorph) {
      btnMorph.addEventListener("click", () => {
        state.targetMorph = state.targetMorph > 0.5 ? 0.0 : 1.0;
        const nextOrtho = state.targetMorph < 0.5;
        frameCamera(nextOrtho ? "front" : "iso", state.isolatedBank, null, false, nextOrtho);
      });
    }

    if (btnToggleOrtho) {
      btnToggleOrtho.addEventListener("click", () => {
        const nextOrtho = !state.isOrtho;
        frameCamera(nextOrtho ? "front" : "iso", state.isolatedBank, null, false, nextOrtho);
      });
    }

    if (btnCutaway) {
      btnCutaway.addEventListener("click", () => {
        state.cutawayMode = !state.cutawayMode;
        syncViewToggleUI();
        lastGeoCut = null;
      });
    }

    // ---- Camera Pins (Built-in + Dynamic Hotspot + Custom User Pins) ----
    const btnCamIso = document.getElementById("btn-cam-iso");
    const btnCamFront = document.getElementById("btn-cam-front");
    const btnCamLobby = document.getElementById("btn-cam-lobby");
    const btnCamMid = document.getElementById("btn-cam-mid");
    const btnCamSky = document.getElementById("btn-cam-sky");
    const btnCamTop = document.getElementById("btn-cam-top");
    const btnCamCorridor = document.getElementById("btn-cam-corridor");
    const btnCamHotspot = document.getElementById("btn-cam-hotspot");
    const btnAddPin = document.getElementById("btn-add-pin");
    const customPinsEl = document.getElementById("custom-pins");

    if (numFloors < 10) {
      btnCamMid.classList.add("collapsed");
      btnCamSky.classList.add("collapsed");
    }

    btnCamIso.addEventListener("click", () => frameCamera(state.isOrtho ? "front" : "iso"));
    btnCamFront.addEventListener("click", () => frameCamera("front"));
    btnCamLobby.addEventListener("click", () => frameCamera("lobby"));
    btnCamMid.addEventListener("click", () => frameCamera("mid"));
    btnCamSky.addEventListener("click", () => frameCamera("sky"));
    btnCamTop.addEventListener("click", () => frameCamera("top"));
    btnCamCorridor.addEventListener("click", () => {
      frameCamera("corridor", state.isolatedBank, null, false, false);
    });

    function findHotspotQueue() {
      let bestScore = -1;
      let bestBank = -1;
      let bestFloor = -1;
      for (let bIdx = 0; bIdx < numBanks; bIdx++) {
        for (let f = 0; f < numFloors; f++) {
          const idx = bIdx * numFloors + f;
          const cnt = bankFloorWaitCount[idx];
          if (cnt <= 0) continue;
          const score = bankFloorMaxWait[idx] * 1.4 + cnt * 8.0;
          if (score > bestScore) {
            bestScore = score;
            bestBank = bIdx;
            bestFloor = f + 1;
          }
        }
      }
      return bestScore >= 0 ? { bankId: bestBank, floor: bestFloor } : null;
    }

    function jumpToHotspot() {
      const hot = findHotspotQueue();
      if (!hot) {
        frameCamera("lobby");
        return;
      }
      if (numBanks > 1 && state.isolatedBank !== hot.bankId) {
        selectBank(hot.bankId, false);
      }
      frameCamera(state.isOrtho ? "front" : "iso", hot.bankId, hot.floor);
    }
    btnCamHotspot.addEventListener("click", jumpToHotspot);

    function renderCustomPins() {
      customPinsEl.innerHTML = "";
      if (state.customPins.length === 0) {
        customPinsEl.classList.add("collapsed");
        return;
      }
      customPinsEl.classList.remove("collapsed");
      for (const pin of state.customPins) {
        const chip = document.createElement("span");
        chip.className = "custom-pin-chip";

        const goBtn = document.createElement("button");
        goBtn.type = "button";
        goBtn.className = "custom-pin-go";
        goBtn.textContent = pin.label;
        goBtn.title = "Fly to saved camera pin";
        goBtn.addEventListener("click", () => {
          state.targetMorph = pin.targetMorph;
          if (pin.isolatedBank !== state.isolatedBank) {
            selectBank(pin.isolatedBank, false);
          }
          syncViewToggleUI();
          flyToPose({
            pos: pin.pos,
            target: pin.target,
            isOrtho: pin.isOrtho,
            orthoHalfH: pin.orthoHalfH,
            orthoZoom: pin.orthoZoom,
          });
        });

        const delBtn = document.createElement("button");
        delBtn.type = "button";
        delBtn.className = "custom-pin-del";
        delBtn.textContent = "×";
        delBtn.title = "Remove pin";
        delBtn.addEventListener("click", () => {
          state.customPins = state.customPins.filter((p) => p.id !== pin.id);
          renderCustomPins();
        });

        chip.append(goBtn, delBtn);
        customPinsEl.appendChild(chip);
      }
    }

    btnAddPin.addEventListener("click", () => {
      const approxFloor = Math.max(
        1,
        Math.min(numFloors, Math.round(controls.target.y / floorHeight) + 1)
      );
      const bankTag = state.isolatedBank >= 0 ? `${banks[state.isolatedBank].short} ` : "";
      const label = `P${state.nextPinNum} · ${bankTag}F${approxFloor}`;
      state.customPins.push({
        id: state.nextPinNum++,
        label,
        pos: activeCam.position.clone(),
        target: controls.target.clone(),
        isOrtho: state.isOrtho,
        orthoHalfH: orthoCam.top,
        orthoZoom: orthoCam.zoom,
        targetMorph: state.targetMorph,
        isolatedBank: state.isolatedBank,
      });
      renderCustomPins();
    });

    // ---- Left Floor Heatmap Rail ----
    const floorHeatCanvas = document.getElementById("floor-heat-canvas");
    const floorHoverTip = document.getElementById("floor-hover-tip");
    let hoveredFloor = -1;

    function drawFloorRail() {
      if (!floorHeatCanvas || floorHeatCanvas.offsetParent === null) return;
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      const w = floorHeatCanvas.clientWidth;
      const h = floorHeatCanvas.clientHeight;
      if (w < 4 || h < 4) return;
      if (
        floorHeatCanvas.width !== Math.round(w * dpr) ||
        floorHeatCanvas.height !== Math.round(h * dpr)
      ) {
        floorHeatCanvas.width = Math.round(w * dpr);
        floorHeatCanvas.height = Math.round(h * dpr);
      }
      const ctx = floorHeatCanvas.getContext("2d");
      ctx.save();
      ctx.scale(dpr, dpr);
      ctx.clearRect(0, 0, w, h);

      const rowH = h / numFloors;
      const labelEvery = numFloors <= 12 ? 1 : numFloors <= 30 ? 5 : 10;
      const queueNorm = Math.max(4, Math.min(20, Math.ceil(passengers.length / Math.max(8, numFloors))));

      for (let f = 1; f <= numFloors; f++) {
        const y = h - f * rowH;
        const cnt = floorWaitCount[f - 1];
        const maxW = floorMaxWait[f - 1];
        if (cnt > 0) {
          const barW = Math.max(4, Math.min(w - 19, (cnt / queueNorm) * (w - 19)));
          const urg = Math.min(1, maxW / waitUrgencyScale);
          sampleUrgencyColor(urg, scratchColor);
          ctx.fillStyle = `#${scratchColor.getHexString()}`;
          ctx.fillRect(17, y + 0.5, barW, Math.max(1.5, rowH - 1));
        } else if (f === 1 || f % labelEvery === 0) {
          ctx.fillStyle = "rgba(148, 163, 184, 0.14)";
          ctx.fillRect(17, y + rowH * 0.5, w - 19, 1);
        }

        if (f === 1 || f === numFloors || f % labelEvery === 0) {
          ctx.fillStyle = f === 1 ? "#fbbf24" : "#64748b";
          ctx.font = "600 8.5px ui-monospace, monospace";
          ctx.textAlign = "right";
          ctx.textBaseline = "middle";
          ctx.fillText(String(f), 14, y + rowH * 0.5);
        }
        if (f === hoveredFloor) {
          ctx.strokeStyle = "#38bdf8";
          ctx.lineWidth = 1;
          ctx.strokeRect(1, y, w - 2, Math.max(2, rowH));
        }
      }
      ctx.restore();
    }

    if (floorHeatCanvas) {
      floorHeatCanvas.addEventListener("mousemove", (ev) => {
        const rect = floorHeatCanvas.getBoundingClientRect();
        const frac = 1 - (ev.clientY - rect.top) / Math.max(1, rect.height);
        hoveredFloor = Math.max(1, Math.min(numFloors, Math.floor(frac * numFloors) + 1));
        const cnt = floorWaitCount[hoveredFloor - 1];
        const mw = floorMaxWait[hoveredFloor - 1];
        floorHoverTip.textContent = `F${hoveredFloor}\nQ:${cnt}${cnt ? " " + Math.round(mw) + "t" : ""}`;
        drawFloorRail();
      });
      floorHeatCanvas.addEventListener("mouseleave", () => {
        hoveredFloor = -1;
        floorHoverTip.textContent = "Click\nfloor";
        drawFloorRail();
      });
      floorHeatCanvas.addEventListener("click", () => {
        if (hoveredFloor >= 1) {
          frameCamera(state.isOrtho ? "front" : "iso", state.isolatedBank, hoveredFloor);
        }
      });
    }

    // ---- Playback Controls ----
    const btnPlay = document.getElementById("btn-play");
    const btnStepBack = document.getElementById("btn-step-back");
    const btnStepFwd = document.getElementById("btn-step-fwd");
    const scrubber = document.getElementById("scrubber");
    const speedSelect = document.getElementById("speed-select");
    const tickReadout = document.getElementById("tick-readout");
    const countWaiting = document.getElementById("count-waiting");
    const countOnboard = document.getElementById("count-onboard");
    const countDelivered = document.getElementById("count-delivered");
    const fpsChip = document.getElementById("fps-chip");

    scrubber.min = "0";
    scrubber.max = String(maxTick);
    scrubber.step = "0.05";
    scrubber.value = "0";
    if (maxTick === 0) {
      scrubber.disabled = true;
      btnPlay.disabled = true;
      btnStepBack.disabled = true;
      btnStepFwd.disabled = true;
    }

    function syncPlayButton() {
      btnPlay.textContent = state.playing ? "Pause" : "Play";
    }
    syncPlayButton();

    function setTick(u) {
      state.currentTick = Math.max(0, Math.min(maxTick, u));
      scrubber.value = state.currentTick.toFixed(2);
    }

    btnPlay.addEventListener("click", () => {
      if (maxTick === 0) return;
      if (!state.playing && state.currentTick >= maxTick - 1e-4) {
        setTick(0);
      }
      state.playing = !state.playing;
      syncPlayButton();
    });

    btnStepBack.addEventListener("click", () => {
      state.playing = false;
      syncPlayButton();
      setTick(Math.max(0, Math.floor(state.currentTick - 1e-4)));
    });

    btnStepFwd.addEventListener("click", () => {
      state.playing = false;
      syncPlayButton();
      setTick(Math.min(maxTick, Math.floor(state.currentTick) + 1));
    });

    scrubber.addEventListener("input", () => {
      state.playing = false;
      syncPlayButton();
      state.currentTick = Math.max(0, Math.min(maxTick, parseFloat(scrubber.value) || 0));
    });

    speedSelect.addEventListener("change", () => {
      const val = parseFloat(speedSelect.value);
      if (Number.isFinite(val) && val > 0) {
        state.speed = val;
      }
    });

    const btnToggleLegend = document.getElementById("btn-toggle-legend");
    const legendBody = document.getElementById("legend-body");
    btnToggleLegend.addEventListener("click", () => {
      const collapsed = legendBody.classList.toggle("collapsed");
      btnToggleLegend.textContent = collapsed ? "Show" : "Hide";
    });

    window.addEventListener("keydown", (ev) => {
      if (ev.target && (ev.target.tagName === "INPUT" || ev.target.tagName === "SELECT")) {
        return;
      }
      if (ev.code === "Space") {
        ev.preventDefault();
        btnPlay.click();
      } else if (ev.code === "ArrowLeft") {
        ev.preventDefault();
        btnStepBack.click();
      } else if (ev.code === "ArrowRight") {
        ev.preventDefault();
        btnStepFwd.click();
      } else if (ev.code === "Home") {
        state.playing = false;
        syncPlayButton();
        setTick(0);
      } else if (ev.code === "End") {
        state.playing = false;
        syncPlayButton();
        setTick(maxTick);
      } else if ((ev.key === "m" || ev.key === "M") && canMorph && btnMorph) {
        btnMorph.click();
      } else if (ev.key === "h" || ev.key === "H") {
        jumpToHotspot();
      } else if (ev.key === "r" || ev.key === "R") {
        frameCamera(state.isOrtho ? "front" : "iso");
      } else if (ev.key === "Escape") {
        if (state.isolatedBank >= 0) selectBank(-1);
        if (state.selectedCar >= 0) selectCar(-1);
      }
    });

    window.addEventListener("resize", () => {
      const w = Math.max(1, viewport.clientWidth);
      const h = Math.max(1, viewport.clientHeight);
      renderer.setSize(w, h);
      const asp = w / h;
      perspCam.aspect = asp;
      perspCam.updateProjectionMatrix();
      const halfH = orthoCam.top;
      orthoCam.left = -halfH * asp;
      orthoCam.right = halfH * asp;
      orthoCam.updateProjectionMatrix();
      drawFloorRail();
    });

    // ---- Per-Frame Update ----
    const carColorTmp = new THREE.Color();
    const headColorTmp = new THREE.Color();
    const followVec = new THREE.Vector3();

    function uploadPassengerInstance(idx, x, bodyY, headY, z, sx, sy, sz, bodyCol, headCol) {
      scratchObj.position.set(x, bodyY, z);
      scratchObj.rotation.set(0, 0, 0);
      scratchObj.scale.set(sx, sy, sz);
      scratchObj.updateMatrix();
      paxBodyMesh.setMatrixAt(idx, scratchObj.matrix);
      paxBodyMesh.setColorAt(idx, bodyCol);

      scratchObj.position.set(x, headY, z);
      scratchObj.updateMatrix();
      paxHeadMesh.setMatrixAt(idx, scratchObj.matrix);
      paxHeadMesh.setColorAt(idx, headCol);
    }

    function updateSceneAtTick(u, nowMs) {
      const t0 = Math.min(maxTick, Math.floor(u));
      const t1 = Math.min(maxTick, t0 + 1);
      const alpha = u - t0;
      const base0 = t0 * numElevators;
      const base1 = t1 * numElevators;
      const m = state.morph;
      const pulse = 0.5 + 0.5 * Math.sin(nowMs * 0.008);

      updateArchitecture(m);
      bankLoadSum.fill(0);

      // 1) Update all instanced elevator cars
      for (let e = 0; e < numElevators; e++) {
        const bankId = shafts[e].bank_id;
        const hidden = state.isolatedBank >= 0 && bankId !== state.isolatedBank && state.cutawayMode;
        const dimmed = state.isolatedBank >= 0 && bankId !== state.isolatedBank;

        const f0 = floorArr[base0 + e];
        const f1 = floorArr[base1 + e];
        const interpFloor = f0 + (f1 - f0) * alpha;
        const yPos = (interpFloor - 1) * floorHeight;
        carCurrentY[e] = yPos;

        const load = loadArr[base0 + e];
        const dCode = doorArr[base0 + e];
        const dir = dirArr[base0 + e];
        bankLoadSum[bankId] += load;

        shaftPos(e, m, sPos);
        const sc = hidden ? 0 : 1;

        if (dimmed) {
          carColorTmp.copy(DIM_COLOR);
        } else if (load === 0 && dCode === DOOR_CODES.IDLE) {
          carColorTmp.copy(IDLE_CAR_COLOR);
        } else if (load === 0 && dCode === DOOR_CODES.REPOSITIONING) {
          carColorTmp.copy(REPOS_CAR_COLOR).lerp(IDLE_CAR_COLOR, 0.25 * (1 - pulse));
        } else {
          sampleLoadColor(capacity > 0 ? load / capacity : 0, carColorTmp);
        }

        // Translucent car body
        scratchObj.position.set(sPos.x, yPos + carH * 0.5, sPos.z);
        scratchObj.rotation.set(0, 0, 0);
        scratchObj.scale.set(sc, sc, sc);
        scratchObj.updateMatrix();
        carBodyMesh.setMatrixAt(e, scratchObj.matrix);
        carBodyMesh.setColorAt(e, carColorTmp);

        // Front load/identity accent plate
        const faceY = isSmallBuilding ? yPos + carH - 0.06 : yPos + carH * 0.5;
        scratchObj.position.set(sPos.x, faceY, sPos.z + sPos.facing * (carD * 0.5 + 0.02));
        scratchObj.scale.set(sc, sc, sc);
        scratchObj.updateMatrix();
        carFaceMesh.setMatrixAt(e, scratchObj.matrix);
        carFaceMesh.setColorAt(e, isSmallBuilding && !dimmed ? elevatorColors[e] : carColorTmp);

        // Smooth sliding doors
        const isStationary = f0 === f1;
        const openAmt = computeDoorOpenAmount(dCode, isStationary, e, t0, u, phaseRuns);
        const doorScaleX = Math.max(0.24, 1 - openAmt * 0.76);
        const doorCenterX = doorW * (1 - doorScaleX * 0.5);
        const doorZ = sPos.z + sPos.facing * (carD * 0.5 + 0.05);
        scratchColor2.setHex(dimmed ? 0x131c2e : 0x94a3b8);

        scratchObj.position.set(sPos.x - doorCenterX, yPos + carH * 0.5, doorZ);
        scratchObj.scale.set(sc * doorScaleX, sc, sc);
        scratchObj.updateMatrix();
        leftDoorMesh.setMatrixAt(e, scratchObj.matrix);
        leftDoorMesh.setColorAt(e, scratchColor2);

        scratchObj.position.set(sPos.x + doorCenterX, yPos + carH * 0.5, doorZ);
        scratchObj.updateMatrix();
        rightDoorMesh.setMatrixAt(e, scratchObj.matrix);
        rightDoorMesh.setColorAt(e, scratchColor2);

        // Door-phase roof beacon + threshold glow strip
        const hasZeroDwell = phaseRuns.zeroDwellFlash[e][t0] === 1 && (isStationary || alpha < 0.25);
        const stateHex = dimmed
          ? 0x131c2e
          : hasZeroDwell
          ? DOOR_HEX[DOOR_CODES.BOARDING]
          : DOOR_HEX[dCode];
        scratchColor2.setHex(stateHex);

        scratchObj.position.set(sPos.x, yPos + carH + 0.12, sPos.z + sPos.facing * (carD * 0.25));
        scratchObj.scale.set(sc, sc, sc);
        scratchObj.updateMatrix();
        beaconMesh.setMatrixAt(e, scratchObj.matrix);
        beaconMesh.setColorAt(e, scratchColor2);

        const isDoorActive =
          dCode === DOOR_CODES.OPENING ||
          dCode === DOOR_CODES.ALIGHTING ||
          dCode === DOOR_CODES.BOARDING ||
          dCode === DOOR_CODES.CLOSING ||
          hasZeroDwell;
        const threshScale = !hidden && isDoorActive ? 0.9 + 0.22 * pulse : hidden ? 0 : 0.65;
        scratchObj.position.set(sPos.x, yPos + 0.09, sPos.z + sPos.facing * (carD * 0.5 + 0.05));
        scratchObj.scale.set(sc * threshScale, sc, sc);
        scratchObj.updateMatrix();
        thresholdMesh.setMatrixAt(e, scratchObj.matrix);
        thresholdMesh.setColorAt(e, isDoorActive || dimmed ? scratchColor2 : DIM_COLOR);

        // Direction chevron cone
        const showDir =
          !hidden &&
          (dCode === DOOR_CODES.MOVING || dCode === DOOR_CODES.REPOSITIONING) &&
          dir !== 0;
        scratchObj.position.set(sPos.x, yPos + carH + 0.45, sPos.z + sPos.facing * (carD * 0.25));
        scratchObj.rotation.set(dir < 0 ? Math.PI : 0, 0, 0);
        scratchObj.scale.set(showDir ? 1 : 0, showDir ? 1 : 0, showDir ? 1 : 0);
        scratchObj.updateMatrix();
        dirMesh.setMatrixAt(e, scratchObj.matrix);
        dirMesh.setColorAt(e, scratchColor2);

        // Selected car wireframe + live badge + smooth camera follow
        if (e === state.selectedCar) {
          selRing.visible = !hidden;
          selRing.position.set(sPos.x, yPos + carH * 0.5, sPos.z);
          const bankTag = numBanks > 1 ? ` (${banks[bankId].short})` : "";
          selCarText.textContent = `E${e}${bankTag} · F${Math.round(f0)} · ${load}/${capacity} · ${DOOR_SHORT[dCode]}`;
          if (state.followCar) {
            followVec.set(sPos.x, yPos + carH * 0.5, sPos.z);
            controls.target.lerp(followVec, 0.14);
          }
        }

        // Update roster / bank chips on tick transitions
        if (state.lastUiTick !== t0) {
          if (rosterCells[e]) {
            const cell = rosterCells[e];
            cell.floorSpan.textContent = `F${Math.round(f0)}`;
            cell.loadSpan.textContent = `${load}/${capacity}`;
            cell.stateSpan.textContent = DOOR_NAMES[dCode];
            cell.stateSpan.className = `car-state state-${DOOR_NAMES[dCode]}`;
          }
          if (carChipEls[e]) {
            carChipEls[e].cdot.style.background = "#" + DOOR_HEX[dCode].toString(16).padStart(6, "0");
            carChipEls[e].cinfo.textContent = `F${Math.round(f0)} ${load}/${capacity}`;
          }
        }
      }

      carBodyMesh.instanceMatrix.needsUpdate = true;
      carBodyMesh.instanceColor.needsUpdate = true;
      carFaceMesh.instanceMatrix.needsUpdate = true;
      carFaceMesh.instanceColor.needsUpdate = true;
      leftDoorMesh.instanceMatrix.needsUpdate = true;
      leftDoorMesh.instanceColor.needsUpdate = true;
      rightDoorMesh.instanceMatrix.needsUpdate = true;
      rightDoorMesh.instanceColor.needsUpdate = true;
      beaconMesh.instanceMatrix.needsUpdate = true;
      beaconMesh.instanceColor.needsUpdate = true;
      thresholdMesh.instanceMatrix.needsUpdate = true;
      thresholdMesh.instanceColor.needsUpdate = true;
      dirMesh.instanceMatrix.needsUpdate = true;
      dirMesh.instanceColor.needsUpdate = true;

      // 2) Update instanced passengers & aggregate live queue counts for heatbars + floor rail
      bankFloorWaitCount.fill(0);
      bankFloorMaxWait.fill(0);
      floorWaitCount.fill(0);
      floorMaxWait.fill(0);
      bankWaitTotal.fill(0);
      bankMaxWait.fill(0);
      waitSlots.fill(0);
      onboardSlots.fill(0);

      let activeIdx = 0;
      let waitingTotal = 0;
      let onboardTotal = 0;
      let deliveredTotal = 0;

      const maxRowDist = bLayout.corridor_depth * 0.44;
      const carCols = capacity === 1 ? 1 : Math.max(2, Math.ceil(Math.sqrt(capacity)));
      const carRows = Math.max(1, Math.ceil(capacity / carCols));
      const renderIndividualPax = isSmallBuilding || state.isolatedBank >= 0 || !state.isOrtho;

      for (let i = 0; i < passengers.length; i++) {
        const p = passengers[i];
        if (p.reqTick > u) break; // sorted ascending by reqTick

        const isAlighted = p.alightTick !== null && u >= p.alightTick;
        if (isAlighted) {
          deliveredTotal++;
          const sinceAlight = u - p.alightTick;
          if (renderIndividualPax && sinceAlight < 0.55) {
            const hidden = state.isolatedBank >= 0 && p.bankId !== state.isolatedBank && state.cutawayMode;
            if (!hidden) {
              shaftPos(p.elevatorId, m, sPos);
              const fade = Math.max(0.05, 1.0 - sinceAlight / 0.55);
              const wx = sPos.x + ((i % 3) - 1) * 0.34;
              const wz = sPos.z + sPos.facing * (bLayout.shaft_depth * 0.5 + 0.55 + sinceAlight * 0.8);
              const wy = (p.dest - 1) * floorHeight;
              uploadPassengerInstance(
                activeIdx++,
                wx,
                wy + 0.35 * fade,
                wy + 0.86 * fade,
                wz,
                fade,
                fade,
                fade,
                ALIGHT_MINT,
                ALIGHT_MINT
              );
            }
          }
          continue;
        }

        const isOnboard = p.boardTick !== null && u >= p.boardTick;
        if (!isOnboard) {
          waitingTotal++;
          const waitElapsed = Math.max(0, u - p.reqTick);
          const fIdx = p.source - 1;
          const bfKey = p.bankId * numFloors + fIdx;

          bankFloorWaitCount[bfKey]++;
          if (waitElapsed > bankFloorMaxWait[bfKey]) bankFloorMaxWait[bfKey] = waitElapsed;
          floorWaitCount[fIdx]++;
          if (waitElapsed > floorMaxWait[fIdx]) floorMaxWait[fIdx] = waitElapsed;
          bankWaitTotal[p.bankId]++;
          if (waitElapsed > bankMaxWait[p.bankId]) bankMaxWait[p.bankId] = waitElapsed;

          if (renderIndividualPax) {
            const hidden = state.isolatedBank >= 0 && p.bankId !== state.isolatedBank && state.cutawayMode;
            if (!hidden) {
              const dimmed = state.isolatedBank >= 0 && p.bankId !== state.isolatedBank;
              shaftPos(p.elevatorId, m, sPos);
              const slotKey = p.elevatorId * numFloors + fIdx;
              const slot = waitSlots[slotKey]++;
              const cols = 4;
              const col = slot % cols;
              const row = Math.floor(slot / cols);
              const localX = (col - (cols - 1) * 0.5) * 0.42;
              const distFromDoor = Math.min(maxRowDist, 0.52 + row * 0.44);
              const wx = sPos.x + localX;
              const wz = sPos.z + sPos.facing * (bLayout.shaft_depth * 0.5 + distFromDoor);
              let wy = fIdx * floorHeight;

              for (let k = 0; k < p.missedTicks.length; k++) {
                const dt = u - p.missedTicks[k];
                if (dt >= 0 && dt < 1.2) {
                  wy += Math.sin((dt / 1.2) * Math.PI) * 0.32;
                  break;
                }
              }

              if (dimmed) {
                scratchColor.copy(DIM_COLOR);
                headColorTmp.copy(DIM_COLOR);
              } else if (isSmallBuilding) {
                const urgency = Math.min(1, waitElapsed / waitUrgencyScale);
                scratchColor.copy(elevatorColors[p.elevatorId]).lerp(URGENT_RED, Math.pow(urgency, 0.85));
                headColorTmp.copy(scratchColor).lerp(ONBOARD_TINT, 0.28);
              } else {
                sampleUrgencyColor(waitElapsed / waitUrgencyScale, scratchColor);
                headColorTmp.copy(scratchColor).lerp(ONBOARD_TINT, 0.25);
              }

              uploadPassengerInstance(
                activeIdx++,
                wx,
                wy + 0.36,
                wy + 0.88,
                wz,
                1,
                1,
                1,
                scratchColor,
                headColorTmp
              );
            }
          }
        } else {
          onboardTotal++;
          if (isSmallBuilding || state.isolatedBank === p.bankId) {
            const hidden = state.isolatedBank >= 0 && p.bankId !== state.isolatedBank && state.cutawayMode;
            if (!hidden) {
              shaftPos(p.elevatorId, m, sPos);
              const slot = onboardSlots[p.elevatorId]++;
              const col = slot % carCols;
              const row = Math.min(carRows - 1, Math.floor(slot / carCols));
              const spanX = Math.max(0.4, carW - 0.52);
              const spanZ = Math.max(0.4, carD - 0.52);
              const lx = carCols > 1 ? (col / (carCols - 1) - 0.5) * spanX : 0;
              const lz = carRows > 1 ? (row / (carRows - 1) - 0.5) * spanZ : 0;
              const wy = carCurrentY[p.elevatorId] + 0.14;

              const baseCol = isSmallBuilding ? elevatorColors[p.elevatorId] : bankColors[p.bankId];
              scratchColor.copy(baseCol).lerp(ONBOARD_TINT, 0.2);
              headColorTmp.copy(ONBOARD_TINT);

              uploadPassengerInstance(
                activeIdx++,
                sPos.x + lx,
                wy + 0.34,
                wy + 0.82,
                sPos.z + lz,
                0.86,
                0.88,
                0.86,
                scratchColor,
                headColorTmp
              );
            }
          }
        }
      }

      paxBodyMesh.count = activeIdx;
      paxHeadMesh.count = activeIdx;
      if (activeIdx > 0) {
        paxBodyMesh.instanceMatrix.needsUpdate = true;
        paxBodyMesh.instanceColor.needsUpdate = true;
        paxHeadMesh.instanceMatrix.needsUpdate = true;
        paxHeadMesh.instanceColor.needsUpdate = true;
      }

      // 3) Update Instanced Floor Queue Heatbars (shown for large / multi-bank or orthographic views)
      let hbIdx = 0;
      if (!isSmallBuilding || state.isOrtho) {
        for (let bIdx = 0; bIdx < numBanks; bIdx++) {
          const hidden = state.isolatedBank >= 0 && bIdx !== state.isolatedBank && state.cutawayMode;
          if (hidden) continue;
          const dimmed = state.isolatedBank >= 0 && bIdx !== state.isolatedBank;
          bankCenter(bIdx, m, bPos);
          for (let f = 0; f < numFloors; f++) {
            const key = bIdx * numFloors + f;
            const cnt = bankFloorWaitCount[key];
            if (cnt <= 0) continue;
            const mw = bankFloorMaxWait[key];
            const urg = Math.min(1, mw / waitUrgencyScale);
            const barW = Math.min(bPos.w * 0.94, 1.35 + cnt * 1.1);
            const barZ = m > 0.5 ? bPos.z : bLayout.shaft_depth * 0.5 + 1.4;
            const y = f * floorHeight + floorHeight * 0.28;
            const pulseScale = urg > 0.72 ? 1.0 + 0.16 * pulse : 1.0;

            scratchObj.position.set(bPos.x, y, barZ);
            scratchObj.rotation.set(0, 0, 0);
            scratchObj.scale.set(barW, pulseScale, m > 0.5 ? 1.6 : 1.0);
            scratchObj.updateMatrix();
            heatbarMesh.setMatrixAt(hbIdx, scratchObj.matrix);
            if (dimmed) scratchColor.copy(DIM_COLOR);
            else sampleUrgencyColor(urg, scratchColor);
            heatbarMesh.setColorAt(hbIdx, scratchColor);
            hbIdx++;
          }
        }
      }
      heatbarMesh.count = hbIdx;
      if (hbIdx > 0) {
        heatbarMesh.instanceMatrix.needsUpdate = true;
        heatbarMesh.instanceColor.needsUpdate = true;
      }

      // 4) Update HUD counters, bank load meters, and floor heatmap rail
      tickReadout.textContent = `Tick ${t0} / ${maxTick}`;
      countWaiting.textContent = String(waitingTotal);
      countOnboard.textContent = String(onboardTotal);
      countDelivered.textContent = `${deliveredTotal}/${passengers.length}`;

      if (state.lastUiTick !== t0) {
        state.lastUiTick = t0;
        for (let bIdx = 0; bIdx < bankCardEls.length; bIdx++) {
          const b = banks[bIdx];
          const capSum = Math.max(1, b.elevator_ids.length * capacity);
          const pct = Math.round((bankLoadSum[bIdx] / capSum) * 100);
          const bc = bankCardEls[bIdx];
          bc.loadText.textContent = `Load ${pct}%`;
          bc.meterFill.style.width = `${pct}%`;
          const qw = bankWaitTotal[bIdx];
          const mw = Math.round(bankMaxWait[bIdx]);
          bc.waitText.textContent = qw > 0 ? `Q ${qw} (${mw}t)` : "Q 0";
          bc.waitText.style.color =
            mw > waitUrgencyScale * 0.7
              ? "#f87171"
              : mw > waitUrgencyScale * 0.35
              ? "#fbbf24"
              : "#94a3b8";
        }
        const hot = findHotspotQueue();
        btnCamHotspot.textContent = hot ? `Hotspot · F${hot.floor}` : "Hotspot";
        drawFloorRail();
      }
    }

    // Initial framing & render
    frameCamera("iso", -1, null, true);
    updateSceneAtTick(0, 0);

    function animate(nowMs) {
      requestAnimationFrame(animate);

      if (state.lastTimestamp !== null) {
        const dtSec = Math.min(0.1, (nowMs - state.lastTimestamp) * 0.001);
        if (state.playing && maxTick > 0) {
          const nextTick = state.currentTick + dtSec * state.speed;
          if (nextTick >= maxTick) {
            setTick(maxTick);
            state.playing = false;
            syncPlayButton();
          } else {
            setTick(nextTick);
          }
        }

        // Smooth morph transition between 3D Core and Flat Wall
        if (Math.abs(state.morph - state.targetMorph) > 1e-4) {
          state.morph += (state.targetMorph - state.morph) * Math.min(1, dtSec * 7.5);
          if (Math.abs(state.morph - state.targetMorph) < 1e-3) {
            state.morph = state.targetMorph;
          }
        }

        // Smooth ease-out camera flight between pins
        if (state.cameraFly) {
          const cf = state.cameraFly;
          const rawT = Math.min(1, (nowMs - cf.startMs) / Math.max(1, cf.durationMs));
          const ease = 1 - Math.pow(1 - rawT, 3);
          activeCam.position.lerpVectors(cf.startPos, cf.endPos, ease);
          controls.target.lerpVectors(cf.startTarget, cf.endTarget, ease);
          if (state.isOrtho) {
            const asp = Math.max(0.25, viewport.clientWidth / Math.max(1, viewport.clientHeight));
            const hh = cf.startHalfH + (cf.endHalfH - cf.startHalfH) * ease;
            orthoCam.left = -hh * asp;
            orthoCam.right = hh * asp;
            orthoCam.top = hh;
            orthoCam.bottom = -hh;
            orthoCam.zoom = cf.startZoom + (cf.endZoom - cf.startZoom) * ease;
            orthoCam.updateProjectionMatrix();
          }
          if (rawT >= 1) {
            state.cameraFly = null;
          }
        }

        // Update FPS & draw-call indicator
        state.fpsFrames++;
        state.fpsAccum += dtSec;
        if (state.fpsAccum >= 0.5) {
          const fps = Math.round(state.fpsFrames / state.fpsAccum);
          if (fpsChip) {
            fpsChip.textContent = `${fps} FPS · ${renderer.info.render.calls} draws`;
          }
          state.fpsFrames = 0;
          state.fpsAccum = 0;
        }
      }
      state.lastTimestamp = nowMs;

      updateSceneAtTick(state.currentTick, nowMs);
      controls.update();
      renderer.render(scene, activeCam);
    }

    requestAnimationFrame(animate);
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", initViewer, { once: true });
  } else {
    initViewer();
  }
})();
