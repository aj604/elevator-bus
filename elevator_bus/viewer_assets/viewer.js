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

  const DOOR_STATE_COLORS = {
    IDLE: 0x64748b,
    REPOSITIONING: 0xa855f7,
    MOVING: 0x06b6d4,
    OPENING: 0xf59e0b,
    ALIGHTING: 0x38bdf8,
    BOARDING: 0x10b981,
    CLOSING: 0xfb923c,
  };

  const LOAD_STOPS = [
    { t: 0.0, color: new THREE.Color("#38bdf8") },
    { t: 0.30, color: new THREE.Color("#22c55e") },
    { t: 0.68, color: new THREE.Color("#f59e0b") },
    { t: 1.0, color: new THREE.Color("#ef4444") },
  ];

  const URGENT_RED = new THREE.Color("#ef233c");
  const ALIGHT_MINT = new THREE.Color("#6ee7b7");
  const ONBOARD_TINT = new THREE.Color("#f8fafc");
  const IDLE_CAR_COLOR = new THREE.Color("#475569");
  const REPOS_CAR_COLOR = new THREE.Color("#7c3aed");

  function sampleLoadColor(ratio, targetColor) {
    const r = Math.max(0, Math.min(1, ratio));
    for (let i = 0; i < LOAD_STOPS.length - 1; i++) {
      const a = LOAD_STOPS[i];
      const b = LOAD_STOPS[i + 1];
      if (r <= b.t) {
        const local = b.t === a.t ? 0 : (r - a.t) / (b.t - a.t);
        return targetColor.copy(a.color).lerp(b.color, local);
      }
    }
    return targetColor.copy(LOAD_STOPS[LOAD_STOPS.length - 1].color);
  }

  function elevatorAccentHex(elevatorId) {
    return ELEVATOR_PALETTE[elevatorId % ELEVATOR_PALETTE.length];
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
    canvas.height = 64;
    const ctx = canvas.getContext("2d");

    ctx.fillStyle = isLobby ? "rgba(120, 53, 15, 0.85)" : "rgba(15, 23, 42, 0.78)";
    ctx.beginPath();
    ctx.roundRect(4, 4, 152, 56, 10);
    ctx.fill();

    ctx.strokeStyle = isLobby ? "#f59e0b" : "rgba(148, 163, 184, 0.35)";
    ctx.lineWidth = 2.5;
    ctx.stroke();

    ctx.fillStyle = isLobby ? "#fde68a" : "#cbd5e1";
    ctx.font = "700 28px ui-monospace, SFMono-Regular, Menlo, monospace";
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.fillText(isLobby ? "F1 · L" : `F${floorNum}`, 80, 33);

    const texture = new THREE.CanvasTexture(canvas);
    texture.colorSpace = THREE.SRGBColorSpace;
    texture.needsUpdate = true;
    return texture;
  }

  function buildPassengerTimeline(events) {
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
        if (ev.elevator_id != null) p.elevatorId = ev.elevator_id;
        if (ev.source != null) p.source = ev.source;
        if (ev.dest != null) p.dest = ev.dest;
      } else if (ev.event_type === "boarded") {
        p.boardTick = ev.tick;
        if (ev.elevator_id != null) p.elevatorId = ev.elevator_id;
      } else if (ev.event_type === "alighted") {
        p.alightTick = ev.tick;
        if (ev.elevator_id != null) p.elevatorId = ev.elevator_id;
      } else if (ev.event_type === "missed_pickup") {
        p.missedTicks.push(ev.tick);
      }
    }

    // Preserve FIFO order (reqTick ascending, stable by insertion).
    return list;
  }

  function buildDoorPhaseRuns(ticks, numElevators, events) {
    const numTicks = ticks.length;
    const phaseStart = [];
    const phaseLen = [];
    const zeroDwellFlash = [];

    for (let e = 0; e < numElevators; e++) {
      const starts = new Int32Array(numTicks);
      const lens = new Int32Array(numTicks);
      const flashes = new Uint8Array(numTicks);

      let t = 0;
      while (t < numTicks) {
        const st = ticks[t].elevators[e].door_state;
        if (st === "OPENING" || st === "CLOSING") {
          let end = t + 1;
          while (end < numTicks && ticks[end].elevators[e].door_state === st) {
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
        const carState = ticks[ev.tick].elevators[ev.elevator_id];
        if (carState && (carState.door_state === "MOVING" || carState.door_state === "IDLE" || carState.door_state === "REPOSITIONING")) {
          zeroDwellFlash[ev.elevator_id][ev.tick] = 1;
        }
      }
    }

    return { phaseStart, phaseLen, zeroDwellFlash };
  }

  function computeDoorOpenAmount(doorState, isStationary, e, t0, u, phaseRuns) {
    if (doorState === "ALIGHTING" || doorState === "BOARDING") {
      return 1.0;
    }
    if (doorState === "OPENING") {
      const start = phaseRuns.phaseStart[e][t0];
      const len = Math.max(1, phaseRuns.phaseLen[e][t0]);
      return Math.max(0, Math.min(1, (u - start) / len));
    }
    if (doorState === "CLOSING") {
      const start = phaseRuns.phaseStart[e][t0];
      const len = Math.max(1, phaseRuns.phaseLen[e][t0]);
      return Math.max(0, Math.min(1, 1.0 - (u - start) / len));
    }
    if (isStationary && phaseRuns.zeroDwellFlash[e][t0]) {
      return 0.75;
    }
    return 0.0;
  }

  function createElevatorCarMesh(shaft, floorHeight, accentHex) {
    const group = new THREE.Group();
    const carW = shaft.width * 0.84;
    const carD = shaft.depth * 0.84;
    const carH = floorHeight * 0.82;
    const facing = shaft.facing;

    // Base & roof frame
    const frameMat = new THREE.MeshStandardMaterial({
      color: 0x1e293b,
      roughness: 0.45,
      metalness: 0.6,
    });
    const baseGeo = new THREE.BoxGeometry(carW, 0.14, carD);
    const baseMesh = new THREE.Mesh(baseGeo, frameMat);
    baseMesh.position.y = 0.07;
    group.add(baseMesh);

    const roofGeo = new THREE.BoxGeometry(carW, 0.14, carD);
    const roofMesh = new THREE.Mesh(roofGeo, frameMat);
    roofMesh.position.y = carH - 0.07;
    group.add(roofMesh);

    // Load-colored cabin body (translucent tinted glazing + solid corner pillars)
    const loadMat = new THREE.MeshStandardMaterial({
      color: 0x38bdf8,
      emissive: 0x38bdf8,
      emissiveIntensity: 0.22,
      roughness: 0.35,
      metalness: 0.2,
      transparent: true,
      opacity: 0.36,
      depthWrite: false,
    });
    const wallH = carH - 0.28;
    const backWall = new THREE.Mesh(new THREE.BoxGeometry(carW - 0.06, wallH, 0.06), loadMat);
    backWall.position.set(0, carH * 0.5, -facing * (carD * 0.5 - 0.03));
    group.add(backWall);

    const sideWallGeo = new THREE.BoxGeometry(0.06, wallH, carD - 0.06);
    const leftWall = new THREE.Mesh(sideWallGeo, loadMat);
    leftWall.position.set(-carW * 0.5 + 0.03, carH * 0.5, 0);
    group.add(leftWall);

    const rightWall = new THREE.Mesh(sideWallGeo, loadMat);
    rightWall.position.set(carW * 0.5 - 0.03, carH * 0.5, 0);
    group.add(rightWall);

    // Solid load-colored vertical corner strips for high readability at distance
    const loadSolidMat = new THREE.MeshStandardMaterial({
      color: 0x38bdf8,
      emissive: 0x38bdf8,
      emissiveIntensity: 0.45,
      roughness: 0.3,
      metalness: 0.3,
    });
    const pillarGeo = new THREE.BoxGeometry(0.11, wallH, 0.11);
    const corners = [
      [-carW * 0.5 + 0.055, -carD * 0.5 + 0.055],
      [carW * 0.5 - 0.055, -carD * 0.5 + 0.055],
      [-carW * 0.5 + 0.055, carD * 0.5 - 0.055],
      [carW * 0.5 - 0.055, carD * 0.5 - 0.055],
    ];
    for (const [cx, cz] of corners) {
      const pillar = new THREE.Mesh(pillarGeo, loadSolidMat);
      pillar.position.set(cx, carH * 0.5, cz);
      group.add(pillar);
    }

    // Elevator identity accent strip along the top front & sides
    const idMat = new THREE.MeshBasicMaterial({ color: accentHex });
    const idBand = new THREE.Mesh(new THREE.BoxGeometry(carW + 0.02, 0.08, carD + 0.02), idMat);
    idBand.position.y = carH + 0.02;
    group.add(idBand);

    // Animated sliding doors on the facing side
    const doorW = (carW - 0.18) * 0.5;
    const doorGeo = new THREE.BoxGeometry(doorW, wallH, 0.05);
    const doorMat = new THREE.MeshStandardMaterial({
      color: 0x94a3b8,
      emissive: 0x0f172a,
      emissiveIntensity: 0.15,
      roughness: 0.35,
      metalness: 0.55,
      transparent: true,
      opacity: 0.82,
    });
    const doorZ = facing * (carD * 0.5 - 0.04);
    const leftDoor = new THREE.Mesh(doorGeo, doorMat);
    leftDoor.position.set(-doorW * 0.5, carH * 0.5, doorZ);
    group.add(leftDoor);

    const rightDoor = new THREE.Mesh(doorGeo, doorMat);
    rightDoor.position.set(doorW * 0.5, carH * 0.5, doorZ);
    group.add(rightDoor);

    // Roof state beacon + doorway threshold glow strip
    const beaconMat = new THREE.MeshBasicMaterial({ color: DOOR_STATE_COLORS.IDLE });
    const beacon = new THREE.Mesh(new THREE.BoxGeometry(carW * 0.55, 0.12, 0.24), beaconMat);
    beacon.position.set(0, carH + 0.12, facing * (carD * 0.28));
    group.add(beacon);

    const thresholdMat = new THREE.MeshBasicMaterial({
      color: DOOR_STATE_COLORS.IDLE,
      transparent: true,
      opacity: 0.2,
    });
    const threshold = new THREE.Mesh(new THREE.BoxGeometry(carW * 0.88, 0.07, 0.14), thresholdMat);
    threshold.position.set(0, 0.12, facing * (carD * 0.5 + 0.04));
    group.add(threshold);

    // Directional chevron cone (shown while MOVING or REPOSITIONING)
    const dirMat = new THREE.MeshBasicMaterial({ color: 0x06b6d4 });
    const dirCone = new THREE.Mesh(new THREE.ConeGeometry(0.18, 0.34, 4), dirMat);
    dirCone.position.set(0, carH + 0.36, facing * (carD * 0.28));
    dirCone.visible = false;
    group.add(dirCone);

    return {
      group,
      carW,
      carD,
      carH,
      doorW,
      doorZ,
      facing,
      leftDoor,
      rightDoor,
      doorMat,
      loadMat,
      loadSolidMat,
      beaconMat,
      thresholdMat,
      dirCone,
      dirMat,
    };
  }

  function initViewer() {
    const payloadEl = document.getElementById("elevator-bus-data");
    if (!payloadEl) {
      throw new Error("Missing embedded #elevator-bus-data payload");
    }
    const payload = JSON.parse(payloadEl.textContent);
    const eventLog = payload.event_log;
    const layout = payload.layout;
    const config = eventLog.config;
    const ticks = eventLog.ticks;
    const events = eventLog.events;

    const numFloors = config.num_floors;
    const numElevators = config.num_elevators;
    const capacity = config.capacity;
    const maxTick = Math.max(0, ticks.length - 1);
    const floorHeight = layout.floor_height;

    const passengers = buildPassengerTimeline(events);
    const phaseRuns = buildDoorPhaseRuns(ticks, numElevators, events);
    const servedSets = config.served_floors.map((arr) => new Set(arr));
    const isExpressCar = servedSets.map((s) => s.size < numFloors);

    // Populate HUD metadata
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

    // Build elevator roster rows
    const rosterEl = document.getElementById("car-roster");
    const rosterCells = [];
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
      rosterEl.appendChild(row);
      rosterCells.push({ floorSpan, loadSpan, stateSpan });
    }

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
    renderer.setSize(viewport.clientWidth, viewport.clientHeight);
    renderer.shadowMap.enabled = false;
    renderer.outputColorSpace = THREE.SRGBColorSpace;
    viewport.appendChild(renderer.domElement);

    const scene = new THREE.Scene();

    // Clean studio lighting (zero shadow maps for high FPS)
    const ambient = new THREE.AmbientLight(0xdbeafe, 0.95);
    scene.add(ambient);

    const keyLight = new THREE.DirectionalLight(0xffffff, 1.15);
    keyLight.position.set(1.2, 1.8, 1.4);
    scene.add(keyLight);

    const rimLight = new THREE.DirectionalLight(0x38bdf8, 0.55);
    rimLight.position.set(-1.3, 0.7, -1.2);
    scene.add(rimLight);

    const bounds = layout.bounds;
    const buildingW = bounds.max_x - bounds.min_x;
    const buildingH = bounds.max_y - bounds.min_y;
    const buildingD = bounds.max_z - bounds.min_z;
    const centerX = (bounds.min_x + bounds.max_x) * 0.5;
    const centerY = (bounds.min_y + bounds.max_y) * 0.5;
    const centerZ = (bounds.min_z + bounds.max_z) * 0.5;

    const camera = new THREE.PerspectiveCamera(
      42,
      Math.max(1, viewport.clientWidth) / Math.max(1, viewport.clientHeight),
      0.1,
      Math.max(1500, buildingH * 14 + buildingW * 10)
    );
    const controls = new OrbitControls(camera, renderer.domElement);
    controls.enableDamping = true;
    controls.dampingFactor = 0.08;
    controls.screenSpacePanning = true;

    const corners8 = [
      new THREE.Vector3(bounds.min_x, bounds.min_y, bounds.min_z),
      new THREE.Vector3(bounds.max_x, bounds.min_y, bounds.min_z),
      new THREE.Vector3(bounds.min_x, bounds.max_y, bounds.min_z),
      new THREE.Vector3(bounds.max_x, bounds.max_y, bounds.min_z),
      new THREE.Vector3(bounds.min_x, bounds.min_y, bounds.max_z),
      new THREE.Vector3(bounds.max_x, bounds.min_y, bounds.max_z),
      new THREE.Vector3(bounds.min_x, bounds.max_y, bounds.max_z),
      new THREE.Vector3(bounds.max_x, bounds.max_y, bounds.max_z),
    ];

    function frameCamera(preset) {
      const target = new THREE.Vector3(centerX, centerY, centerZ);
      let dirVec;
      if (preset === "front") {
        dirVec = new THREE.Vector3(0.0, 0.08, 1.0).normalize();
      } else if (preset === "top") {
        dirVec = new THREE.Vector3(0.45, 0.78, 0.62).normalize();
      } else {
        // Default architectural 3/4 view
        dirVec = new THREE.Vector3(0.58, 0.24, 0.82).normalize();
      }

      const worldUp = new THREE.Vector3(0, 1, 0);
      const rightAxis = new THREE.Vector3().crossVectors(worldUp, dirVec).normalize();
      if (rightAxis.lengthSq() < 1e-6) {
        rightAxis.set(1, 0, 0);
      }
      const upAxis = new THREE.Vector3().crossVectors(dirVec, rightAxis).normalize();

      let halfW = 0;
      let halfH = 0;
      let halfD = 0;
      const rel = new THREE.Vector3();
      for (const c of corners8) {
        rel.subVectors(c, target);
        halfW = Math.max(halfW, Math.abs(rel.dot(rightAxis)));
        halfH = Math.max(halfH, Math.abs(rel.dot(upAxis)));
        halfD = Math.max(halfD, Math.abs(rel.dot(dirVec)));
      }

      const aspect = Math.max(0.25, viewport.clientWidth / Math.max(1, viewport.clientHeight));
      const tanV = Math.tan(THREE.MathUtils.degToRad(camera.fov * 0.5));
      const tanH = tanV * aspect;
      const dist = Math.max(halfH / tanV, halfW / tanH) * 1.18 + halfD;

      camera.near = Math.max(0.1, dist * 0.002);
      camera.far = Math.max(1500, dist * 12 + buildingH * 4);
      camera.updateProjectionMatrix();

      camera.position.copy(target).addScaledVector(dirVec, dist);
      controls.target.copy(target);
      controls.minDistance = Math.max(2.5, Math.min(buildingW, buildingD) * 0.35);
      controls.maxDistance = dist * 4.5;
      controls.update();
    }

    frameCamera("iso");

    // Subtle ground studio plinth beneath Floor 1
    const plinthGeo = new THREE.BoxGeometry(buildingW + 2.4, 0.36, buildingD + 2.4);
    const plinthMat = new THREE.MeshStandardMaterial({
      color: 0x0f172a,
      roughness: 0.85,
      metalness: 0.2,
    });
    const plinth = new THREE.Mesh(plinthGeo, plinthMat);
    plinth.position.set(centerX, -0.22, centerZ);
    scene.add(plinth);

    const scratchObj = new THREE.Object3D();
    const scratchColor = new THREE.Color();

    // 1) Instanced floor slabs & edge trims (1 draw call each, smooth up to 100+ floors)
    const slabGeo = new THREE.BoxGeometry(buildingW, 0.09, buildingD);
    const slabMat = new THREE.MeshStandardMaterial({
      color: 0xffffff,
      roughness: 0.75,
      metalness: 0.15,
      transparent: true,
      opacity: 0.32,
      depthWrite: false,
    });
    const floorSlabs = new THREE.InstancedMesh(slabGeo, slabMat, numFloors);
    const lobbySlabColor = new THREE.Color("#b45309");
    const majorSlabColor = new THREE.Color("#334155");
    const normalSlabColor = new THREE.Color("#1e293b");

    for (let f = 0; f < numFloors; f++) {
      scratchObj.position.set(centerX, f * floorHeight - 0.045, centerZ);
      scratchObj.rotation.set(0, 0, 0);
      scratchObj.scale.set(1, f === 0 ? 1.8 : 1, 1);
      scratchObj.updateMatrix();
      floorSlabs.setMatrixAt(f, scratchObj.matrix);
      if (f === 0) {
        floorSlabs.setColorAt(f, lobbySlabColor);
      } else if (numFloors > 20 && (f + 1) % 10 === 0) {
        floorSlabs.setColorAt(f, majorSlabColor);
      } else {
        floorSlabs.setColorAt(f, normalSlabColor);
      }
    }
    floorSlabs.instanceMatrix.needsUpdate = true;
    floorSlabs.instanceColor.needsUpdate = true;
    scene.add(floorSlabs);

    // Front & back floor edge rails (InstancedMesh)
    const edgeGeo = new THREE.BoxGeometry(buildingW, 0.055, 0.07);
    const edgeMat = new THREE.MeshBasicMaterial({ color: 0xffffff });
    const floorEdges = new THREE.InstancedMesh(edgeGeo, edgeMat, numFloors * 2);
    const lobbyEdgeColor = new THREE.Color("#f59e0b");
    const majorEdgeColor = new THREE.Color("#38bdf8");
    const normalEdgeColor = new THREE.Color("#334155");

    for (let f = 0; f < numFloors; f++) {
      const y = f * floorHeight - 0.025;
      const col = f === 0 ? lobbyEdgeColor : numFloors > 20 && (f + 1) % 10 === 0 ? majorEdgeColor : normalEdgeColor;
      for (let side = 0; side < 2; side++) {
        const idx = f * 2 + side;
        const z = side === 0 ? bounds.max_z : bounds.min_z;
        scratchObj.position.set(centerX, y, z);
        scratchObj.rotation.set(0, 0, 0);
        scratchObj.scale.set(1, 1, 1);
        scratchObj.updateMatrix();
        floorEdges.setMatrixAt(idx, scratchObj.matrix);
        floorEdges.setColorAt(idx, col);
      }
    }
    floorEdges.instanceMatrix.needsUpdate = true;
    floorEdges.instanceColor.needsUpdate = true;
    scene.add(floorEdges);

    // Adaptive sparse floor number badges along the left building edge
    const labelStep = numFloors <= 20 ? 1 : numFloors <= 50 ? 5 : 10;
    const labelScaleW = 1.65;
    const labelScaleH = 0.66;
    for (let f = 1; f <= numFloors; f++) {
      if (f !== 1 && f !== numFloors && f % labelStep !== 0) {
        continue;
      }
      const tex = makeFloorLabelTexture(f, f === 1);
      const sprMat = new THREE.SpriteMaterial({ map: tex, transparent: true, depthWrite: false });
      const spr = new THREE.Sprite(sprMat);
      spr.position.set(bounds.min_x - 0.85, (f - 1) * floorHeight + 0.5, bounds.max_z - 0.25);
      spr.scale.set(labelScaleW, labelScaleH, 1);
      scene.add(spr);
    }

    // 2) Instanced shaft guide rails (4 vertical columns per shaft)
    const railGeo = new THREE.BoxGeometry(0.06, buildingH, 0.06);
    const railMat = new THREE.MeshStandardMaterial({
      color: 0x475569,
      roughness: 0.45,
      metalness: 0.7,
    });
    const shaftRails = new THREE.InstancedMesh(railGeo, railMat, numElevators * 4);
    let railIdx = 0;
    for (let e = 0; e < numElevators; e++) {
      const sh = layout.shafts[e];
      const hw = sh.width * 0.5;
      const hd = sh.depth * 0.5;
      const offsets = [
        [-hw, -hd],
        [hw, -hd],
        [-hw, hd],
        [hw, hd],
      ];
      for (const [ox, oz] of offsets) {
        scratchObj.position.set(sh.x + ox, buildingH * 0.5, sh.z + oz);
        scratchObj.rotation.set(0, 0, 0);
        scratchObj.scale.set(1, 1, 1);
        scratchObj.updateMatrix();
        shaftRails.setMatrixAt(railIdx++, scratchObj.matrix);
      }

      // Shaft header badge at top of shaft
      const badgeTex = makeBadgeTexture(
        `E${e}`,
        isExpressCar[e] ? "EXP" : "",
        elevatorAccentHex(e)
      );
      const badgeSpr = new THREE.Sprite(
        new THREE.SpriteMaterial({ map: badgeTex, transparent: true, depthWrite: false })
      );
      badgeSpr.position.set(sh.x, buildingH + 0.85, sh.z);
      badgeSpr.scale.set(2.0, 0.75, 1);
      scene.add(badgeSpr);
    }
    shaftRails.instanceMatrix.needsUpdate = true;
    scene.add(shaftRails);

    // 3) Served landing sills & Express skipped-floor indicators (InstancedMesh)
    let servedCount = 0;
    let skippedCount = 0;
    for (let e = 0; e < numElevators; e++) {
      for (let f = 1; f <= numFloors; f++) {
        if (servedSets[e].has(f)) servedCount++;
        else skippedCount++;
      }
    }

    if (servedCount > 0) {
      const sillGeo = new THREE.BoxGeometry(layout.shaft_width * 0.86, 0.055, 0.14);
      const sillMat = new THREE.MeshBasicMaterial({ color: 0xffffff });
      const sillMesh = new THREE.InstancedMesh(sillGeo, sillMat, servedCount);
      let idx = 0;
      for (let e = 0; e < numElevators; e++) {
        const sh = layout.shafts[e];
        const accent = new THREE.Color(elevatorAccentHex(e));
        const subtle = isExpressCar[e]
          ? accent.clone()
          : accent.clone().lerp(new THREE.Color("#334155"), 0.55);
        for (let f = 1; f <= numFloors; f++) {
          if (!servedSets[e].has(f)) continue;
          scratchObj.position.set(
            sh.x,
            (f - 1) * floorHeight + 0.02,
            sh.z + sh.facing * (sh.depth * 0.5 + 0.04)
          );
          scratchObj.rotation.set(0, 0, 0);
          scratchObj.scale.set(1, 1, 1);
          scratchObj.updateMatrix();
          sillMesh.setMatrixAt(idx, scratchObj.matrix);
          sillMesh.setColorAt(idx, subtle);
          idx++;
        }
      }
      sillMesh.instanceMatrix.needsUpdate = true;
      sillMesh.instanceColor.needsUpdate = true;
      scene.add(sillMesh);
    }

    if (skippedCount > 0) {
      // Recessed frosted bypass panel + amber diagonal/horizontal skip bars on unserved floors
      const skipPanelGeo = new THREE.BoxGeometry(layout.shaft_width * 0.9, floorHeight * 0.86, 0.06);
      const skipPanelMat = new THREE.MeshStandardMaterial({
        color: 0x1e293b,
        emissive: 0x451a03,
        emissiveIntensity: 0.35,
        roughness: 0.7,
        metalness: 0.2,
        transparent: true,
        opacity: 0.52,
        depthWrite: false,
      });
      const skipPanels = new THREE.InstancedMesh(skipPanelGeo, skipPanelMat, skippedCount);

      const skipBarGeo = new THREE.BoxGeometry(layout.shaft_width * 0.88, 0.075, 0.09);
      const skipBarMat = new THREE.MeshBasicMaterial({ color: 0xf59e0b });
      const skipBars = new THREE.InstancedMesh(skipBarGeo, skipBarMat, skippedCount);

      let idx = 0;
      for (let e = 0; e < numElevators; e++) {
        const sh = layout.shafts[e];
        const doorFaceZ = sh.z + sh.facing * (sh.depth * 0.5 + 0.01);
        for (let f = 1; f <= numFloors; f++) {
          if (servedSets[e].has(f)) continue;
          const yCenter = (f - 1) * floorHeight + floorHeight * 0.45;
          scratchObj.position.set(sh.x, yCenter, doorFaceZ);
          scratchObj.rotation.set(0, 0, 0);
          scratchObj.scale.set(1, 1, 1);
          scratchObj.updateMatrix();
          skipPanels.setMatrixAt(idx, scratchObj.matrix);

          // Diagonal slash indicator across the skipped doorway
          scratchObj.position.set(sh.x, yCenter, doorFaceZ + sh.facing * 0.03);
          scratchObj.rotation.set(0, 0, 0.42);
          scratchObj.scale.set(1, 1, 1);
          scratchObj.updateMatrix();
          skipBars.setMatrixAt(idx, scratchObj.matrix);
          idx++;
        }
      }
      skipPanels.instanceMatrix.needsUpdate = true;
      skipBars.instanceMatrix.needsUpdate = true;
      scene.add(skipPanels);
      scene.add(skipBars);
    }

    // 4) Elevator cars
    const cars = [];
    for (let e = 0; e < numElevators; e++) {
      const sh = layout.shafts[e];
      const car = createElevatorCarMesh(sh, floorHeight, elevatorAccentHex(e));
      car.group.position.set(sh.x, 0, sh.z);
      scene.add(car.group);
      cars.push(car);
    }

    // 5) Instanced passengers (body + head)
    const maxPax = Math.max(1, passengers.length);
    const paxBodyGeo = new THREE.CylinderGeometry(0.14, 0.19, 0.72, 8);
    const paxBodyMat = new THREE.MeshStandardMaterial({
      color: 0xffffff,
      roughness: 0.4,
      metalness: 0.1,
    });
    const paxBodyMesh = new THREE.InstancedMesh(paxBodyGeo, paxBodyMat, maxPax);
    paxBodyMesh.count = 0;
    paxBodyMesh.frustumCulled = false;
    scene.add(paxBodyMesh);

    const paxHeadGeo = new THREE.SphereGeometry(0.15, 8, 8);
    const paxHeadMat = new THREE.MeshStandardMaterial({
      color: 0xffffff,
      roughness: 0.35,
      metalness: 0.05,
    });
    const paxHeadMesh = new THREE.InstancedMesh(paxHeadGeo, paxHeadMat, maxPax);
    paxHeadMesh.count = 0;
    paxHeadMesh.frustumCulled = false;
    scene.add(paxHeadMesh);

    // Pre-allocated scratch buffers for zero-GC per-frame updates
    const carCurrentY = new Float32Array(numElevators);
    const waitingSlots = new Int32Array(numElevators * numFloors);
    const onboardSlots = new Int32Array(numElevators);
    const elevatorColors = [];
    for (let e = 0; e < numElevators; e++) {
      elevatorColors.push(new THREE.Color(elevatorAccentHex(e)));
    }
    const waitUrgencyScale = Math.max(12, numFloors * 1.2);

    // Playback state
    const state = {
      currentTick: 0,
      playing: maxTick > 0,
      speed: 2.0, // ticks per second
      lastTimestamp: null,
      lastRosterTick: -1,
    };

    // UI elements
    const btnPlay = document.getElementById("btn-play");
    const btnStepBack = document.getElementById("btn-step-back");
    const btnStepFwd = document.getElementById("btn-step-fwd");
    const scrubber = document.getElementById("scrubber");
    const speedSelect = document.getElementById("speed-select");
    const tickReadout = document.getElementById("tick-readout");
    const countWaiting = document.getElementById("count-waiting");
    const countOnboard = document.getElementById("count-onboard");
    const countDelivered = document.getElementById("count-delivered");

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

    document.getElementById("btn-cam-iso").addEventListener("click", () => frameCamera("iso"));
    document.getElementById("btn-cam-front").addEventListener("click", () => frameCamera("front"));
    document.getElementById("btn-cam-top").addEventListener("click", () => frameCamera("top"));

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
      } else if (ev.key === "r" || ev.key === "R") {
        frameCamera("iso");
      }
    });

    window.addEventListener("resize", () => {
      const w = Math.max(1, viewport.clientWidth);
      const h = Math.max(1, viewport.clientHeight);
      camera.aspect = w / h;
      camera.updateProjectionMatrix();
      renderer.setSize(w, h);
    });

    const carColorTmp = new THREE.Color();
    const headColorTmp = new THREE.Color();

    function updateSceneAtTick(u, nowMs) {
      const t0 = Math.min(maxTick, Math.floor(u));
      const t1 = Math.min(maxTick, t0 + 1);
      const alpha = u - t0;
      const snap0 = ticks[t0];
      const snap1 = ticks[t1];
      const pulse = 0.5 + 0.5 * Math.sin(nowMs * 0.008);

      // Update elevator cars
      for (let e = 0; e < numElevators; e++) {
        const es0 = snap0.elevators[e];
        const es1 = snap1.elevators[e];
        const car = cars[e];

        const interpFloor = es0.floor + (es1.floor - es0.floor) * alpha;
        const yPos = (interpFloor - 1) * floorHeight;
        carCurrentY[e] = yPos;
        car.group.position.y = yPos;

        // Color by load ratio; distinguish empty IDLE vs REPOSITIONING subtly
        const loadRatio = capacity > 0 ? es0.load / capacity : 0;
        if (es0.load === 0 && es0.door_state === "IDLE") {
          carColorTmp.copy(IDLE_CAR_COLOR);
        } else if (es0.load === 0 && es0.door_state === "REPOSITIONING") {
          carColorTmp.copy(REPOS_CAR_COLOR).lerp(IDLE_CAR_COLOR, 0.25 * (1 - pulse));
        } else {
          sampleLoadColor(loadRatio, carColorTmp);
        }
        car.loadMat.color.copy(carColorTmp);
        car.loadMat.emissive.copy(carColorTmp);
        car.loadSolidMat.color.copy(carColorTmp);
        car.loadSolidMat.emissive.copy(carColorTmp);

        // Door-phase state visuals & smooth sliding doors (outer door edge stays flush at ±doorW)
        const isStationary = es0.floor === es1.floor;
        const openAmt = computeDoorOpenAmount(es0.door_state, isStationary, e, t0, u, phaseRuns);
        const doorScaleX = Math.max(0.28, 1 - openAmt * 0.72);
        const doorCenterX = car.doorW * (1 - doorScaleX * 0.5);
        car.leftDoor.position.x = -doorCenterX;
        car.rightDoor.position.x = doorCenterX;
        car.leftDoor.scale.x = doorScaleX;
        car.rightDoor.scale.x = doorScaleX;

        const stateColorHex = DOOR_STATE_COLORS[es0.door_state] || DOOR_STATE_COLORS.IDLE;
        const hasZeroDwellTransfer = phaseRuns.zeroDwellFlash[e][t0] === 1 && (isStationary || alpha < 0.25);
        car.beaconMat.color.setHex(hasZeroDwellTransfer ? DOOR_STATE_COLORS.BOARDING : stateColorHex);
        car.thresholdMat.color.setHex(hasZeroDwellTransfer ? DOOR_STATE_COLORS.BOARDING : stateColorHex);

        const isDoorPhase =
          es0.door_state === "OPENING" ||
          es0.door_state === "ALIGHTING" ||
          es0.door_state === "BOARDING" ||
          es0.door_state === "CLOSING" ||
          hasZeroDwellTransfer;
        car.thresholdMat.opacity = isDoorPhase ? 0.55 + 0.35 * pulse : 0.14;

        // Direction chevron for MOVING and REPOSITIONING
        if (
          (es0.door_state === "MOVING" || es0.door_state === "REPOSITIONING") &&
          (es0.direction === "UP" || es0.direction === "DOWN")
        ) {
          car.dirCone.visible = true;
          car.dirCone.rotation.x = es0.direction === "UP" ? 0 : Math.PI;
          car.dirMat.color.setHex(stateColorHex);
        } else {
          car.dirCone.visible = false;
        }

        // Update roster UI on tick transitions
        if (state.lastRosterTick !== t0) {
          const cell = rosterCells[e];
          cell.floorSpan.textContent = `F${es0.floor}`;
          cell.loadSpan.textContent = `${es0.load}/${capacity}`;
          cell.stateSpan.textContent = es0.door_state;
          cell.stateSpan.className = `car-state state-${es0.door_state}`;
        }
      }
      state.lastRosterTick = t0;

      // Update instanced passengers
      waitingSlots.fill(0);
      onboardSlots.fill(0);
      let activeIdx = 0;
      let waitingTotal = 0;
      let onboardTotal = 0;
      let deliveredTotal = 0;

      const maxRowDist = layout.num_banks === 2 ? layout.corridor_depth * 0.42 : layout.corridor_depth * 0.78;
      const carCols = capacity === 1 ? 1 : Math.max(2, Math.ceil(Math.sqrt(capacity)));
      const carRows = Math.max(1, Math.ceil(capacity / carCols));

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

      for (let i = 0; i < passengers.length; i++) {
        const p = passengers[i];
        if (p.reqTick > u) continue;

        const isAlighted = p.alightTick !== null && u >= p.alightTick;
        if (isAlighted) {
          deliveredTotal++;
          const sinceAlight = u - p.alightTick;
          if (sinceAlight < 0.55) {
            const sh = layout.shafts[p.elevatorId];
            const fade = Math.max(0.05, 1.0 - sinceAlight / 0.55);
            const wx = sh.x + ((i % 3) - 1) * 0.35;
            const wz = sh.z + sh.facing * (sh.depth * 0.5 + 0.55 + sinceAlight * 0.8);
            const wy = (p.dest - 1) * floorHeight;

            uploadPassengerInstance(
              activeIdx++,
              wx,
              wy + 0.36 * fade,
              wy + 0.88 * fade,
              wz,
              fade,
              fade,
              fade,
              ALIGHT_MINT,
              ALIGHT_MINT
            );
          }
          continue;
        }

        const isOnboard = p.boardTick !== null && u >= p.boardTick;
        const sh = layout.shafts[p.elevatorId];
        const baseCol = elevatorColors[p.elevatorId];

        if (!isOnboard) {
          waitingTotal++;
          const slotKey = p.elevatorId * numFloors + (p.source - 1);
          const slot = waitingSlots[slotKey]++;

          const cols = 4;
          const col = slot % cols;
          const row = Math.floor(slot / cols);
          const localX = (col - (cols - 1) * 0.5) * 0.44;
          const distFromDoor = Math.min(maxRowDist, 0.52 + row * 0.46);
          const wx = sh.x + localX;
          const wz = sh.z + sh.facing * (sh.depth * 0.5 + distFromDoor);
          let wy = (p.source - 1) * floorHeight;

          // Subtle hop on recent missed pickup
          for (let m = 0; m < p.missedTicks.length; m++) {
            const dt = u - p.missedTicks[m];
            if (dt >= 0 && dt < 1.2) {
              wy += Math.sin((dt / 1.2) * Math.PI) * 0.32;
              break;
            }
          }

          // Assigned elevator color shifting smoothly toward urgent red with wait time
          const waitElapsed = Math.max(0, u - p.reqTick);
          const urgency = Math.min(1, waitElapsed / waitUrgencyScale);
          const blend = Math.pow(urgency, 0.85);
          scratchColor.copy(baseCol).lerp(URGENT_RED, blend);
          headColorTmp.copy(scratchColor).lerp(ONBOARD_TINT, 0.28);

          uploadPassengerInstance(
            activeIdx++,
            wx,
            wy + 0.38,
            wy + 0.9,
            wz,
            1,
            1,
            1,
            scratchColor,
            headColorTmp
          );
        } else {
          onboardTotal++;
          const slot = onboardSlots[p.elevatorId]++;
          const car = cars[p.elevatorId];
          const col = slot % carCols;
          const row = Math.min(carRows - 1, Math.floor(slot / carCols));
          const spanX = Math.max(0.4, car.carW - 0.55);
          const spanZ = Math.max(0.4, car.carD - 0.55);
          const lx = carCols > 1 ? ((col / (carCols - 1)) - 0.5) * spanX : 0;
          const lz = carRows > 1 ? ((row / (carRows - 1)) - 0.5) * spanZ : 0;

          const wx = sh.x + lx;
          const wz = sh.z + lz;
          const wy = carCurrentY[p.elevatorId] + 0.14;

          scratchColor.copy(baseCol).lerp(ONBOARD_TINT, 0.18);
          headColorTmp.copy(ONBOARD_TINT);

          uploadPassengerInstance(
            activeIdx++,
            wx,
            wy + 0.34,
            wy + 0.82,
            wz,
            0.88,
            0.9,
            0.88,
            scratchColor,
            headColorTmp
          );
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

      tickReadout.textContent = `Tick ${t0} / ${maxTick}`;
      countWaiting.textContent = String(waitingTotal);
      countOnboard.textContent = String(onboardTotal);
      countDelivered.textContent = `${deliveredTotal}/${passengers.length}`;
    }

    function animate(nowMs) {
      requestAnimationFrame(animate);

      if (state.lastTimestamp !== null && state.playing && maxTick > 0) {
        const dtSec = Math.min(0.1, (nowMs - state.lastTimestamp) * 0.001);
        const nextTick = state.currentTick + dtSec * state.speed;
        if (nextTick >= maxTick) {
          setTick(maxTick);
          state.playing = false;
          syncPlayButton();
        } else {
          setTick(nextTick);
        }
      }
      state.lastTimestamp = nowMs;

      updateSceneAtTick(state.currentTick, nowMs);
      controls.update();
      renderer.render(scene, camera);
    }

    updateSceneAtTick(0, 0);
    requestAnimationFrame(animate);
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", initViewer, { once: true });
  } else {
    initViewer();
  }
})();
