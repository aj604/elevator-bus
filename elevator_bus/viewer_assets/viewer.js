(() => {
  "use strict";

  const EA = window.ElevatorAnalytics;
  const ELEVATOR_PALETTE = EA.ELEVATOR_PALETTE;
  const DOOR_CODES = EA.DOOR_CODES;
  const DOOR_NAMES = EA.DOOR_NAMES;
  const DOOR_SHORT = EA.DOOR_SHORT;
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
  const DEST_UP_COLOR = new THREE.Color("#2dd4bf");
  const DEST_DOWN_COLOR = new THREE.Color("#fbbf24");
  const DEST_DROP_COLOR = new THREE.Color("#34d399");
  const DEST_PICK_COLOR = new THREE.Color("#f59e0b");
  const DEST_NEXT_COLOR = new THREE.Color("#38bdf8");
  const DEST_REPOS_COLOR = new THREE.Color("#a78bfa");
  const DEST_SEL_COLOR = new THREE.Color("#f8fafc");
  const DEST_MODES = ["auto", "all", "focus", "off"];
  const DEST_MODE_LABELS = {
    auto: "Dest: Auto",
    all: "Dest: All",
    focus: "Dest: Focus",
    off: "Dest: Off",
  };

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

  function truncateCanvasText(ctx, text, maxWidth) {
    if (ctx.measureText(text).width <= maxWidth) return text;
    let s = text;
    while (s.length > 1 && ctx.measureText(s + "…").width > maxWidth) {
      s = s.slice(0, -1);
    }
    return s + "…";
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
    ctx.fillText(truncateCanvasText(ctx, title, 444), 46, subtitle ? 48 : 64);

    if (subtitle) {
      ctx.fillStyle = "#cbd5e1";
      ctx.font = "600 28px ui-monospace, SFMono-Regular, Menlo, monospace";
      ctx.fillText(truncateCanvasText(ctx, subtitle, 444), 46, 90);
    }

    const texture = new THREE.CanvasTexture(canvas);
    texture.colorSpace = THREE.SRGBColorSpace;
    texture.needsUpdate = true;
    return texture;
  }

  function makeRunHeaderTexture(runTag, runLabel, subtitle, accentHex, doneText) {
    const canvas = document.createElement("canvas");
    canvas.width = 768;
    canvas.height = 200;
    const ctx = canvas.getContext("2d");

    ctx.fillStyle = "rgba(9, 15, 28, 0.94)";
    ctx.beginPath();
    ctx.roundRect(10, 10, 748, 180, 24);
    ctx.fill();

    ctx.strokeStyle = accentHex;
    ctx.lineWidth = 7;
    ctx.stroke();

    ctx.fillStyle = accentHex;
    ctx.fillRect(24, 30, 16, 140);

    // Run tag badge pill ("RUN A" / "RUN B")
    ctx.fillStyle = accentHex;
    ctx.beginPath();
    ctx.roundRect(58, 34, 152, 54, 12);
    ctx.fill();

    ctx.fillStyle = "#070b14";
    ctx.font = "800 34px -apple-system, BlinkMacSystemFont, Segoe UI, sans-serif";
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.fillText(`RUN ${runTag}`, 134, 62);

    // Run label
    ctx.fillStyle = "#f8fafc";
    ctx.font = "700 42px -apple-system, BlinkMacSystemFont, Segoe UI, sans-serif";
    ctx.textAlign = "left";
    ctx.textBaseline = "middle";
    ctx.fillText(truncateCanvasText(ctx, runLabel, 504), 228, 62);

    // Subtitle / done indicator
    if (doneText) {
      ctx.fillStyle = "rgba(16, 185, 129, 0.22)";
      ctx.beginPath();
      ctx.roundRect(58, 108, 300, 52, 10);
      ctx.fill();
      ctx.strokeStyle = "#34d399";
      ctx.lineWidth = 3;
      ctx.stroke();

      ctx.fillStyle = "#6ee7b7";
      ctx.font = "700 30px ui-monospace, SFMono-Regular, Menlo, monospace";
      ctx.fillText(truncateCanvasText(ctx, doneText, 276), 74, 136);

      ctx.fillStyle = "#94a3b8";
      ctx.font = "600 26px ui-monospace, SFMono-Regular, Menlo, monospace";
      ctx.fillText(truncateCanvasText(ctx, subtitle, 354), 378, 136);
    } else {
      ctx.fillStyle = "#cbd5e1";
      ctx.font = "600 30px ui-monospace, SFMono-Regular, Menlo, monospace";
      ctx.fillText(truncateCanvasText(ctx, subtitle, 670), 58, 136);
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

  function computeDoorOpenAmount(dCode, isStationary, e, slot0, u, phaseRuns) {
    if (dCode === DOOR_CODES.ALIGHTING || dCode === DOOR_CODES.BOARDING) {
      return 1.0;
    }
    if (dCode === DOOR_CODES.OPENING) {
      const start = phaseRuns.phaseStart[e][slot0];
      const len = Math.max(1, phaseRuns.phaseLen[e][slot0]);
      return Math.max(0, Math.min(1, (u - start) / len));
    }
    if (dCode === DOOR_CODES.CLOSING) {
      const start = phaseRuns.phaseStart[e][slot0];
      const len = Math.max(1, phaseRuns.phaseLen[e][slot0]);
      return Math.max(0, Math.min(1, 1.0 - (u - start) / len));
    }
    if (isStationary && phaseRuns.zeroDwellFlash[e][slot0]) {
      return 0.75;
    }
    return 0.0;
  }

  /**
   * Build one 100%-instanced 3D building inside a dedicated THREE.Group.
   * Reused for both single-run mode (1 instance at offsetX = 0) and
   * side-by-side comparison mode (2 instances at dynamically morphing -offsetX / +offsetX).
   */
  function createBuildingSceneInstance(scene, run, opts = {}) {
    const offsetXFlat = opts.offsetXFlat || 0;
    const offsetXCore = opts.offsetXCore || 0;
    const runTag = opts.runTag || null;
    const runLabel = opts.runLabel || null;
    const runAccent = opts.runAccent || null;
    const globalMaxTick = opts.globalMaxTick != null ? opts.globalMaxTick : run.maxTick;

    const config = run.config;
    const bLayout = run.buildingLayout;
    const numFloors = run.numFloors;
    const numElevators = run.numElevators;
    const capacity = run.capacity;
    const initMaxTick = run.maxTick;
    const floorHeight = bLayout.floor_height;
    const buildingH = numFloors * floorHeight;
    const banks = run.banks;
    const shafts = run.shafts;
    const numBanks = run.numBanks;
    const isSmallBuilding = run.isSmallBuilding;
    const isExpressCar = run.isExpressCar;

    const rootGroup = new THREE.Group();
    scene.add(rootGroup);

    function getOffsetX(m) {
      return offsetXFlat + (offsetXCore - offsetXFlat) * m;
    }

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
      out.w =
        (b.flat_bounds.max_x - b.flat_bounds.min_x) * (1 - m) +
        (b.core_bounds.max_x - b.core_bounds.min_x) * m;
      out.d =
        (b.flat_bounds.max_z - b.flat_bounds.min_z) * (1 - m) +
        (b.core_bounds.max_z - b.core_bounds.min_z) * m;
    }

    function getWorldBounds(bankId, morphTarget) {
      const useCore = morphTarget > 0.5;
      const offX = useCore ? offsetXCore : offsetXFlat;
      if (bankId >= 0 && banks[bankId]) {
        const b = banks[bankId];
        const bb = useCore ? b.core_bounds : b.flat_bounds;
        return {
          min_x: bb.min_x + offX,
          max_x: bb.max_x + offX,
          min_y: 0.0,
          max_y: Math.max(
            Math.min(buildingH, 10 * floorHeight),
            b.max_zone_floor * floorHeight + floorHeight
          ),
          min_z: bb.min_z,
          max_z: bb.max_z,
        };
      }
      const bb = useCore ? bLayout.core_bounds : bLayout.flat_bounds;
      return {
        min_x: bb.min_x + offX,
        max_x: bb.max_x + offX,
        min_y: bb.min_y,
        max_y: bb.max_y,
        min_z: bb.min_z,
        max_z: bb.max_z,
      };
    }

    const scratchObj = new THREE.Object3D();
    const scratchColor = new THREE.Color();
    const scratchColor2 = new THREE.Color();
    const carColorTmp = new THREE.Color();
    const headColorTmp = new THREE.Color();
    const bankColors = banks.map((b) => new THREE.Color(b.color));
    const elevatorColors = Array.from(
      { length: numElevators },
      (_, e) => new THREE.Color(elevatorAccentHex(e))
    );

    // 1) Express shaft guide rails (2 sleek vertical rails per shaft = 1 InstancedMesh)
    const railGeo = new THREE.BoxGeometry(0.06, buildingH, 0.06);
    const railMat = new THREE.MeshBasicMaterial({ color: 0xffffff, transparent: true, opacity: 0.28 });
    const railMesh = new THREE.InstancedMesh(railGeo, railMat, numElevators * 2);
    railMesh.frustumCulled = false;
    rootGroup.add(railMesh);

    // 2) Served-zone stair-step backdrop panels
    const zonePanelGeo = new THREE.BoxGeometry(1, 1, 1);
    const zonePanelMat = new THREE.MeshBasicMaterial({
      color: 0xffffff,
      transparent: true,
      opacity: 0.08,
      depthWrite: false,
    });
    const zonePanelMesh = new THREE.InstancedMesh(zonePanelGeo, zonePanelMat, numBanks);
    zonePanelMesh.frustumCulled = false;
    rootGroup.add(zonePanelMesh);

    // 3) Architectural floor slab trims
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
    const floorTrimMesh = new THREE.InstancedMesh(
      floorTrimGeo,
      floorTrimMat,
      numBanks * majorFloors.length
    );
    floorTrimMesh.frustumCulled = false;
    rootGroup.add(floorTrimMesh);

    // 4) Served landing sills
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
    rootGroup.add(sillMesh);

    // 5) Header badges / bank banners
    const shaftBadges = [];
    const bankBanners = [];
    if (isSmallBuilding) {
      for (let e = 0; e < numElevators; e++) {
        const tex = makeBadgeTexture(`E${e}`, isExpressCar[e] ? "EXP" : "", elevatorAccentHex(e));
        const spr = new THREE.Sprite(
          new THREE.SpriteMaterial({ map: tex, transparent: true, depthWrite: false })
        );
        spr.scale.set(2.0, 0.75, 1);
        rootGroup.add(spr);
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
        rootGroup.add(spr);
        bankBanners.push(spr);
      }
    }

    // Comparison mode floating Run A / Run B header sprite + base accent plinth
    let runHeaderSprite = null;
    let runHeaderActiveTex = null;
    let runHeaderDoneTex = null;
    let runHeaderShowingDone = false;
    let basePlinthMesh = null;

    if (runTag && runAccent) {
      const sub = `${numFloors}F · ${numElevators} cars · cap ${capacity}`;
      runHeaderActiveTex = makeRunHeaderTexture(runTag, runLabel || `Run ${runTag}`, sub, runAccent, null);
      if (!run.isLive && initMaxTick < globalMaxTick) {
        runHeaderDoneTex = makeRunHeaderTexture(
          runTag,
          runLabel || `Run ${runTag}`,
          sub,
          runAccent,
          `✓ Done @ t${initMaxTick}`
        );
      }
      runHeaderSprite = new THREE.Sprite(
        new THREE.SpriteMaterial({ map: runHeaderActiveTex, transparent: true, depthWrite: false })
      );
      const refSpan = Math.max(
        bLayout.core_bounds.max_x - bLayout.core_bounds.min_x,
        bLayout.flat_bounds.max_x - bLayout.flat_bounds.min_x
      );
      const hdrW = Math.max(9.0, Math.min(28.0, refSpan * 0.85));
      runHeaderSprite.scale.set(hdrW, hdrW * (200 / 768), 1);
      rootGroup.add(runHeaderSprite);

      basePlinthMesh = new THREE.Mesh(
        new THREE.BoxGeometry(1, 0.22, 1),
        new THREE.MeshBasicMaterial({
          color: new THREE.Color(runAccent),
          transparent: true,
          opacity: 0.24,
          depthWrite: false,
        })
      );
      rootGroup.add(basePlinthMesh);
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
      rootGroup.add(spr);
      floorSprites.push({ f, spr });
    }

    // 6) INSTANCED ELEVATOR CARS (7 InstancedMeshes total regardless of elevator count!)
    const carW = bLayout.shaft_width * 0.84;
    const carD = bLayout.shaft_depth * 0.82;
    const carH = floorHeight * 0.84;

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
    rootGroup.add(carBodyMesh);

    const carFaceMesh = new THREE.InstancedMesh(
      new THREE.BoxGeometry(carW * 0.9, isSmallBuilding ? 0.14 : carH * 0.72, 0.08),
      new THREE.MeshBasicMaterial({ color: 0xffffff }),
      numElevators
    );
    carFaceMesh.frustumCulled = false;
    rootGroup.add(carFaceMesh);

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
    rootGroup.add(leftDoorMesh, rightDoorMesh);

    const beaconMesh = new THREE.InstancedMesh(
      new THREE.BoxGeometry(carW * 0.7, 0.18, 0.3),
      new THREE.MeshBasicMaterial({ color: 0xffffff }),
      numElevators
    );
    beaconMesh.frustumCulled = false;
    rootGroup.add(beaconMesh);

    const thresholdMesh = new THREE.InstancedMesh(
      new THREE.BoxGeometry(carW * 0.88, 0.08, 0.16),
      new THREE.MeshBasicMaterial({ color: 0xffffff }),
      numElevators
    );
    thresholdMesh.frustumCulled = false;
    rootGroup.add(thresholdMesh);

    const dirMesh = new THREE.InstancedMesh(
      new THREE.ConeGeometry(0.22, 0.42, 4),
      new THREE.MeshBasicMaterial({ color: 0xffffff }),
      numElevators
    );
    dirMesh.frustumCulled = false;
    rootGroup.add(dirMesh);

    const selRing = new THREE.Mesh(
      new THREE.BoxGeometry(carW + 0.36, carH + 0.36, carD + 0.36),
      new THREE.MeshBasicMaterial({
        color: runAccent ? new THREE.Color(runAccent) : 0x38bdf8,
        wireframe: true,
      })
    );
    selRing.visible = false;
    rootGroup.add(selRing);

    // 7) INSTANCED FLOOR QUEUE HEATBARS
    const heatbarMesh = new THREE.InstancedMesh(
      new THREE.BoxGeometry(1, floorHeight * 0.42, 0.52),
      new THREE.MeshBasicMaterial({ color: 0xffffff }),
      Math.max(1, numBanks * numFloors)
    );
    heatbarMesh.count = 0;
    heatbarMesh.frustumCulled = false;
    rootGroup.add(heatbarMesh);

    // 8) INSTANCED 3D PASSENGERS (body + head) — pre-allocated pool for constant draw calls
    const defaultLiveCap = Math.min(2048, Math.max(256, numElevators * capacity * 8));
    const maxPax = Math.max(
      1,
      opts.paxCapacity != null
        ? opts.paxCapacity
        : run.isLive
        ? Math.max(defaultLiveCap, run.passengers.length)
        : run.passengers.length
    );
    const paxBodyMesh = new THREE.InstancedMesh(
      new THREE.CylinderGeometry(0.14, 0.19, 0.7, 7),
      new THREE.MeshBasicMaterial({ color: 0xffffff }),
      maxPax
    );
    paxBodyMesh.count = 0;
    paxBodyMesh.frustumCulled = false;
    rootGroup.add(paxBodyMesh);

    const paxHeadMesh = new THREE.InstancedMesh(
      new THREE.SphereGeometry(0.15, 7, 7),
      new THREE.MeshBasicMaterial({ color: 0xffffff }),
      maxPax
    );
    paxHeadMesh.count = 0;
    paxHeadMesh.frustumCulled = false;
    rootGroup.add(paxHeadMesh);

    // 9) INSTANCED DESTINATION VISIBILITY (shaft traces, target sills, selected stops, pax dir pips)
    const destBeamMesh = new THREE.InstancedMesh(
      new THREE.BoxGeometry(0.11, 1.0, 0.11),
      new THREE.MeshBasicMaterial({
        color: 0xffffff,
        transparent: true,
        opacity: 0.46,
        depthWrite: false,
      }),
      Math.max(1, numElevators)
    );
    destBeamMesh.count = 0;
    destBeamMesh.frustumCulled = false;
    rootGroup.add(destBeamMesh);

    const destMarkerMesh = new THREE.InstancedMesh(
      new THREE.BoxGeometry(carW * 0.94, 0.12, 0.2),
      new THREE.MeshBasicMaterial({
        color: 0xffffff,
        transparent: true,
        opacity: 0.8,
        depthWrite: false,
      }),
      Math.max(1, numElevators)
    );
    destMarkerMesh.count = 0;
    destMarkerMesh.frustumCulled = false;
    rootGroup.add(destMarkerMesh);

    const focusStopMesh = new THREE.InstancedMesh(
      new THREE.BoxGeometry(carW + 0.28, 0.12, carD + 0.28),
      new THREE.MeshBasicMaterial({
        color: 0xffffff,
        transparent: true,
        opacity: 0.54,
        depthWrite: false,
      }),
      Math.max(1, numFloors * 2)
    );
    focusStopMesh.count = 0;
    focusStopMesh.frustumCulled = false;
    rootGroup.add(focusStopMesh);

    const paxDirMesh = new THREE.InstancedMesh(
      new THREE.ConeGeometry(0.095, 0.22, 4),
      new THREE.MeshBasicMaterial({ color: 0xffffff }),
      maxPax
    );
    paxDirMesh.count = 0;
    paxDirMesh.frustumCulled = false;
    rootGroup.add(paxDirMesh);

    const paxHoverBeamMat = new THREE.MeshBasicMaterial({
      color: 0x2dd4bf,
      transparent: true,
      opacity: 0.85,
      depthWrite: false,
    });
    const paxHoverBeam = new THREE.Mesh(
      new THREE.CylinderGeometry(0.055, 0.055, 1.0, 6),
      paxHoverBeamMat
    );
    paxHoverBeam.visible = false;
    rootGroup.add(paxHoverBeam);

    const paxHoverRingMat = new THREE.MeshBasicMaterial({
      color: 0x2dd4bf,
      transparent: true,
      opacity: 0.72,
      depthWrite: false,
    });
    const paxHoverRing = new THREE.Mesh(
      new THREE.BoxGeometry(carW + 0.42, 0.14, carD + 0.42),
      paxHoverRingMat
    );
    paxHoverRing.visible = false;
    rootGroup.add(paxHoverRing);

    // Pre-allocated scratch buffers
    const paxInstanceRefs = new Array(maxPax);
    const paxInstancePos = new Float32Array(maxPax * 3);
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

    function invalidateGeometry() {
      lastGeoMorph = -1;
      lastGeoIso = -999;
      lastGeoCut = null;
    }

    function updateArchitecture(m, isolatedBank, cutawayMode) {
      rootGroup.position.x = getOffsetX(m);

      if (
        Math.abs(m - lastGeoMorph) < 1e-4 &&
        isolatedBank === lastGeoIso &&
        cutawayMode === lastGeoCut
      ) {
        return;
      }
      lastGeoMorph = m;
      lastGeoIso = isolatedBank;
      lastGeoCut = cutawayMode;

      // Shaft guide rails
      let rIdx = 0;
      for (let e = 0; e < numElevators; e++) {
        const bankId = shafts[e].bank_id;
        const hidden = isolatedBank >= 0 && bankId !== isolatedBank && cutawayMode;
        const dimmed = isolatedBank >= 0 && bankId !== isolatedBank;
        shaftPos(e, m, sPos);
        const col = dimmed
          ? DIM_COLOR
          : isSmallBuilding
          ? elevatorColors[e]
          : bankColors[bankId];

        for (let side = -1; side <= 1; side += 2) {
          scratchObj.position.set(
            sPos.x + side * (bLayout.shaft_width * 0.48),
            buildingH * 0.5,
            sPos.z
          );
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
        const hidden = isolatedBank >= 0 && bIdx !== isolatedBank && cutawayMode;
        const dimmed = isolatedBank >= 0 && bIdx !== isolatedBank;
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
        const hidden = isolatedBank >= 0 && sp.bankId !== isolatedBank && cutawayMode;
        const dimmed = isolatedBank >= 0 && sp.bankId !== isolatedBank;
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
      const fb = bLayout.flat_bounds;
      const cb = bLayout.core_bounds;
      const minXInterp = fb.min_x + (cb.min_x - fb.min_x) * m;
      const maxXInterp = fb.max_x + (cb.max_x - fb.max_x) * m;
      const minZInterp = fb.min_z + (cb.min_z - fb.min_z) * m;
      const maxZInterp = fb.max_z + (cb.max_z - fb.max_z) * m;
      const labelOffX = numFloors > 25 ? 2.6 : 1.1;
      for (let i = 0; i < floorSprites.length; i++) {
        const fs = floorSprites[i];
        fs.spr.position.set(
          minXInterp - labelOffX,
          (fs.f - 1) * floorHeight + 0.55,
          m > 0.5 ? maxZInterp - 0.3 : 0.35
        );
      }

      // Comparison Run Header Sprite & Base Plinth
      const localCX = (minXInterp + maxXInterp) * 0.5;
      const localCZ = (minZInterp + maxZInterp) * 0.5;
      if (runHeaderSprite) {
        const hdrElev = isSmallBuilding ? 2.9 : 7.4;
        runHeaderSprite.position.set(localCX, buildingH + hdrElev, localCZ);
      }
      if (basePlinthMesh) {
        basePlinthMesh.position.set(localCX, -0.22, localCZ);
        basePlinthMesh.scale.set(
          Math.max(4, maxXInterp - minXInterp + 1.2),
          1,
          Math.max(3, maxZInterp - minZInterp + 1.2)
        );
      }
    }

    function uploadPassengerInstance(
      idx,
      x,
      bodyY,
      headY,
      z,
      sx,
      sy,
      sz,
      bodyCol,
      headCol,
      passenger,
      status
    ) {
      if (idx >= maxPax) return false;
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

      paxInstanceRefs[idx] = { passenger, status };
      paxInstancePos[idx * 3] = x;
      paxInstancePos[idx * 3 + 1] = bodyY;
      paxInstancePos[idx * 3 + 2] = z;
      return true;
    }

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
      return bestScore >= 0 ? { bankId: bestBank, floor: bestFloor, score: bestScore } : null;
    }

    function updateAtTick(u, nowMs, frameOpts) {
      const m = frameOpts.morph;
      const isOrtho = frameOpts.isOrtho;
      const isolatedBank = frameOpts.isolatedBank;
      const cutawayMode = frameOpts.cutawayMode;
      const selectedCar = frameOpts.selectedCar;
      const followCar = frameOpts.followCar;
      const controls = frameOpts.controls;
      const followVec = frameOpts.followVec;
      const tickChanged = frameOpts.tickChanged;
      const destMode = frameOpts.destMode || "auto";
      const hoveredPax = frameOpts.hoveredPax || null;
      const onSelectedCarText = frameOpts.onSelectedCarText;
      const onCarTickUi = frameOpts.onCarTickUi;

      const curMaxTick = run.maxTick;
      const tickOffset = run.tickOffset || 0;
      const floorArr = run.floorArr;
      const loadArr = run.loadArr;
      const doorArr = run.doorArr;
      const dirArr = run.dirArr;
      const nextStopFloor = run.nextStopFloor;
      const passengers = run.passengers;
      const phaseRuns = run.phaseRuns;

      const clampedU = Math.max(tickOffset, Math.min(curMaxTick, u));
      const isClamped = !run.isLive && u > curMaxTick + 1e-4;
      const t0 = Math.min(curMaxTick, Math.floor(clampedU));
      const t1 = Math.min(curMaxTick, t0 + 1);
      const slot0 = Math.max(0, Math.min(Math.max(0, run.numTicks - 1), t0 - tickOffset));
      const slot1 = Math.max(0, Math.min(Math.max(0, run.numTicks - 1), t1 - tickOffset));
      const alpha = clampedU - t0;
      const base0 = slot0 * numElevators;
      const base1 = slot1 * numElevators;
      const pulse = 0.5 + 0.5 * Math.sin(nowMs * 0.008);

      updateArchitecture(m, isolatedBank, cutawayMode);

      // Swap floating Run header sprite texture when a shorter run finishes
      if (runHeaderSprite && runHeaderDoneTex && isClamped !== runHeaderShowingDone) {
        runHeaderShowingDone = isClamped;
        runHeaderSprite.material.map = isClamped ? runHeaderDoneTex : runHeaderActiveTex;
        runHeaderSprite.material.needsUpdate = true;
      }

      bankLoadSum.fill(0);
      let selVisible = false;
      let destIdx = 0;

      // 1) Update all instanced elevator cars
      for (let e = 0; e < numElevators; e++) {
        const bankId = shafts[e].bank_id;
        const hidden = isolatedBank >= 0 && bankId !== isolatedBank && cutawayMode;
        const dimmed = isolatedBank >= 0 && bankId !== isolatedBank;

        const f0 = floorArr[base0 + e];
        const f1 = floorArr[base1 + e];
        const interpFloor = f0 + (f1 - f0) * alpha;
        const yPos = (interpFloor - 1) * floorHeight;
        carCurrentY[e] = yPos;

        const load = loadArr[base0 + e];
        const dCode = doorArr[base0 + e];
        const dir = dirArr[base0 + e];
        const nextStop = nextStopFloor ? nextStopFloor[base0 + e] : 0;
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
        const openAmt = computeDoorOpenAmount(dCode, isStationary, e, slot0, clampedU, phaseRuns);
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
        const hasZeroDwell = phaseRuns.zeroDwellFlash[e][slot0] === 1 && (isStationary || alpha < 0.25);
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

        // Next-stop shaft trace & glowing target landing marker (InstancedMesh, zero text)
        const isSelCar = e === selectedCar;
        const wantsDest =
          destMode !== "off" &&
          !hidden &&
          nextStop > 0 &&
          dCode !== DOOR_CODES.IDLE &&
          Math.abs(nextStop - interpFloor) > 0.08 &&
          (isSelCar ||
            destMode === "all" ||
            (destMode === "auto" && (isSmallBuilding || isolatedBank === bankId)));
        if (wantsDest) {
          const curMidY = yPos + carH * 0.5;
          const targetMidY = (nextStop - 1) * floorHeight + carH * 0.5;
          const spanY = Math.max(0.15, Math.abs(targetMidY - curMidY));
          const beamZ = sPos.z + sPos.facing * (carD * 0.5 + 0.14);
          const beamThick = isSelCar ? 1.55 : destMode === "all" && !isSmallBuilding ? 0.72 : 1.0;

          if (isSelCar) scratchColor.copy(DEST_SEL_COLOR);
          else if (dimmed) scratchColor.copy(DIM_COLOR);
          else if (dCode === DOOR_CODES.REPOSITIONING) scratchColor.copy(DEST_REPOS_COLOR);
          else scratchColor.copy(DEST_NEXT_COLOR);

          scratchObj.position.set(sPos.x, (curMidY + targetMidY) * 0.5, beamZ);
          scratchObj.rotation.set(0, 0, 0);
          scratchObj.scale.set(beamThick, spanY, beamThick);
          scratchObj.updateMatrix();
          destBeamMesh.setMatrixAt(destIdx, scratchObj.matrix);
          destBeamMesh.setColorAt(destIdx, scratchColor);

          scratchObj.position.set(sPos.x, (nextStop - 1) * floorHeight + 0.11, beamZ);
          scratchObj.scale.set(isSelCar ? 1.06 : 0.92, isSelCar ? 1.35 : 1.0, 1.0);
          scratchObj.updateMatrix();
          destMarkerMesh.setMatrixAt(destIdx, scratchObj.matrix);
          destMarkerMesh.setColorAt(destIdx, scratchColor);
          destIdx++;
        }

        // Selected car wireframe + live badge + smooth camera follow
        if (isSelCar) {
          selVisible = !hidden;
          selRing.position.set(sPos.x, yPos + carH * 0.5, sPos.z);
          if (onSelectedCarText) {
            onSelectedCarText(e, bankId, f0, load, dCode, nextStop, clampedU);
          }
          if (followCar && controls && followVec) {
            followVec.set(sPos.x + getOffsetX(m), yPos + carH * 0.5, sPos.z);
            controls.target.lerp(followVec, 0.14);
          }
        }

        if (tickChanged && onCarTickUi) {
          onCarTickUi(e, f0, load, dCode, nextStop);
        }
      }
      selRing.visible = selVisible;

      destBeamMesh.count = destIdx;
      destMarkerMesh.count = destIdx;
      if (destIdx > 0) {
        destBeamMesh.instanceMatrix.needsUpdate = true;
        destBeamMesh.instanceColor.needsUpdate = true;
        destMarkerMesh.instanceMatrix.needsUpdate = true;
        destMarkerMesh.instanceColor.needsUpdate = true;
      }

      // Selected car full stop rings (onboard drop-offs in mint + assigned pickups in amber)
      let fStopIdx = 0;
      if (selectedCar >= 0 && selectedCar < numElevators && destMode !== "off") {
        const selBankId = shafts[selectedCar].bank_id;
        const selHidden = isolatedBank >= 0 && selBankId !== isolatedBank && cutawayMode;
        if (!selHidden) {
          const destInfo = EA.getCarDestinationsAtTick(run, selectedCar, clampedU);
          shaftPos(selectedCar, m, sPos);
          const dropSet = new Set(destInfo.onboardDests);
          for (let k = 0; k < destInfo.onboardDests.length; k++) {
            const fl = destInfo.onboardDests[k];
            scratchObj.position.set(sPos.x, (fl - 1) * floorHeight + 0.09, sPos.z);
            scratchObj.rotation.set(0, 0, 0);
            scratchObj.scale.set(1, 1, 1);
            scratchObj.updateMatrix();
            focusStopMesh.setMatrixAt(fStopIdx, scratchObj.matrix);
            focusStopMesh.setColorAt(fStopIdx, DEST_DROP_COLOR);
            fStopIdx++;
          }
          for (let k = 0; k < destInfo.pickupFloors.length; k++) {
            const fl = destInfo.pickupFloors[k];
            const yOff = dropSet.has(fl) ? 0.24 : 0.09;
            scratchObj.position.set(sPos.x, (fl - 1) * floorHeight + yOff, sPos.z);
            scratchObj.rotation.set(0, 0, 0);
            scratchObj.scale.set(0.96, 1, 0.96);
            scratchObj.updateMatrix();
            focusStopMesh.setMatrixAt(fStopIdx, scratchObj.matrix);
            focusStopMesh.setColorAt(fStopIdx, DEST_PICK_COLOR);
            fStopIdx++;
          }
        }
      }
      focusStopMesh.count = fStopIdx;
      if (fStopIdx > 0) {
        focusStopMesh.instanceMatrix.needsUpdate = true;
        focusStopMesh.instanceColor.needsUpdate = true;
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

      // 2) Update instanced passengers & aggregate live queue counts
      bankFloorWaitCount.fill(0);
      bankFloorMaxWait.fill(0);
      floorWaitCount.fill(0);
      floorMaxWait.fill(0);
      bankWaitTotal.fill(0);
      bankMaxWait.fill(0);
      waitSlots.fill(0);
      onboardSlots.fill(0);

      let activeIdx = 0;
      let paxDirIdx = 0;
      let waitingTotal = 0;
      let onboardTotal = 0;
      let deliveredTotal = 0;

      const maxRowDist = bLayout.corridor_depth * 0.44;
      const carCols = capacity === 1 ? 1 : Math.max(2, Math.ceil(Math.sqrt(capacity)));
      const carRows = Math.max(1, Math.ceil(capacity / carCols));
      const renderIndividualPax = isSmallBuilding || isolatedBank >= 0 || !isOrtho;

      for (let i = 0; i < passengers.length; i++) {
        const p = passengers[i];
        if (p.reqTick > clampedU) break;

        const isAlighted = p.alightTick !== null && clampedU >= p.alightTick;
        if (isAlighted) {
          deliveredTotal++;
          const sinceAlight = clampedU - p.alightTick;
          if (renderIndividualPax && sinceAlight < 0.55) {
            const hidden = isolatedBank >= 0 && p.bankId !== isolatedBank && cutawayMode;
            if (!hidden) {
              shaftPos(p.elevatorId, m, sPos);
              const fade = Math.max(0.05, 1.0 - sinceAlight / 0.55);
              const wx = sPos.x + ((i % 3) - 1) * 0.34;
              const wz =
                sPos.z + sPos.facing * (bLayout.shaft_depth * 0.5 + 0.55 + sinceAlight * 0.8);
              const wy = (p.dest - 1) * floorHeight;
              if (
                activeIdx < maxPax &&
                uploadPassengerInstance(
                  activeIdx,
                  wx,
                  wy + 0.35 * fade,
                  wy + 0.86 * fade,
                  wz,
                  fade,
                  fade,
                  fade,
                  ALIGHT_MINT,
                  ALIGHT_MINT,
                  p,
                  "alighting"
                )
              ) {
                activeIdx++;
              }
            }
          }
          continue;
        }

        const isOnboard = p.boardTick !== null && clampedU >= p.boardTick;
        if (!isOnboard) {
          waitingTotal++;
          const waitElapsed = Math.max(0, clampedU - p.reqTick);
          const fIdx = p.source - 1;
          const bfKey = p.bankId * numFloors + fIdx;

          bankFloorWaitCount[bfKey]++;
          if (waitElapsed > bankFloorMaxWait[bfKey]) bankFloorMaxWait[bfKey] = waitElapsed;
          floorWaitCount[fIdx]++;
          if (waitElapsed > floorMaxWait[fIdx]) floorMaxWait[fIdx] = waitElapsed;
          bankWaitTotal[p.bankId]++;
          if (waitElapsed > bankMaxWait[p.bankId]) bankMaxWait[p.bankId] = waitElapsed;

          if (renderIndividualPax) {
            const hidden = isolatedBank >= 0 && p.bankId !== isolatedBank && cutawayMode;
            if (!hidden) {
              const dimmed = isolatedBank >= 0 && p.bankId !== isolatedBank;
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
                const dt = clampedU - p.missedTicks[k];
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
                scratchColor
                  .copy(elevatorColors[p.elevatorId])
                  .lerp(URGENT_RED, Math.pow(urgency, 0.85));
                headColorTmp.copy(scratchColor).lerp(ONBOARD_TINT, 0.28);
              } else {
                sampleUrgencyColor(waitElapsed / waitUrgencyScale, scratchColor);
                headColorTmp.copy(scratchColor).lerp(ONBOARD_TINT, 0.25);
              }

              if (
                activeIdx < maxPax &&
                uploadPassengerInstance(
                  activeIdx,
                  wx,
                  wy + 0.36,
                  wy + 0.88,
                  wz,
                  1,
                  1,
                  1,
                  scratchColor,
                  headColorTmp,
                  p,
                  "waiting"
                )
              ) {
                activeIdx++;
              }

              // Subtle UP/DOWN direction micro-pip floating above waiting passenger
              if (destMode !== "off" && p.dest !== p.source && paxDirIdx < maxPax) {
                scratchObj.position.set(wx, wy + 1.18, wz);
                scratchObj.rotation.set(p.dest < p.source ? Math.PI : 0, 0, 0);
                scratchObj.scale.set(1, 1, 1);
                scratchObj.updateMatrix();
                paxDirMesh.setMatrixAt(paxDirIdx, scratchObj.matrix);
                paxDirMesh.setColorAt(
                  paxDirIdx,
                  dimmed ? DIM_COLOR : p.dest > p.source ? DEST_UP_COLOR : DEST_DOWN_COLOR
                );
                paxDirIdx++;
              }
            }
          }
        } else {
          onboardTotal++;
          if (isSmallBuilding || isolatedBank === p.bankId) {
            const hidden = isolatedBank >= 0 && p.bankId !== isolatedBank && cutawayMode;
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

              if (
                activeIdx < maxPax &&
                uploadPassengerInstance(
                  activeIdx,
                  sPos.x + lx,
                  wy + 0.34,
                  wy + 0.82,
                  sPos.z + lz,
                  0.86,
                  0.88,
                  0.86,
                  scratchColor,
                  headColorTmp,
                  p,
                  "riding"
                )
              ) {
                activeIdx++;
              }
            }
          }
        }
      }

      paxBodyMesh.count = activeIdx;
      paxHeadMesh.count = activeIdx;
      paxDirMesh.count = paxDirIdx;
      if (activeIdx > 0) {
        paxBodyMesh.instanceMatrix.needsUpdate = true;
        paxBodyMesh.instanceColor.needsUpdate = true;
        paxHeadMesh.instanceMatrix.needsUpdate = true;
        paxHeadMesh.instanceColor.needsUpdate = true;
      }
      if (paxDirIdx > 0) {
        paxDirMesh.instanceMatrix.needsUpdate = true;
        paxDirMesh.instanceColor.needsUpdate = true;
      }

      // Single clean 3D destination guide beam + target floor ring for hovered passenger
      let showHoverGuide = false;
      if (hoveredPax && hoveredPax.passenger && activeIdx > 0) {
        let matchIdx = -1;
        const hintIdx = hoveredPax.instanceId;
        if (
          hintIdx >= 0 &&
          hintIdx < activeIdx &&
          paxInstanceRefs[hintIdx] &&
          paxInstanceRefs[hintIdx].passenger === hoveredPax.passenger
        ) {
          matchIdx = hintIdx;
        } else {
          for (let k = 0; k < activeIdx; k++) {
            if (paxInstanceRefs[k] && paxInstanceRefs[k].passenger === hoveredPax.passenger) {
              matchIdx = k;
              break;
            }
          }
        }
        if (matchIdx >= 0) {
          const p = hoveredPax.passenger;
          const px = paxInstancePos[matchIdx * 3];
          const py = paxInstancePos[matchIdx * 3 + 1];
          const pz = paxInstancePos[matchIdx * 3 + 2];
          const destY = (p.dest - 1) * floorHeight + 0.14;
          const guideHex = p.dest >= p.source ? 0x2dd4bf : 0xfbbf24;
          paxHoverBeamMat.color.setHex(guideHex);
          paxHoverRingMat.color.setHex(guideHex);

          const beamH = Math.max(0.25, Math.abs(destY - py));
          paxHoverBeam.position.set(px, (py + destY) * 0.5, pz);
          paxHoverBeam.scale.set(1, beamH, 1);

          shaftPos(p.elevatorId, m, sPos);
          paxHoverRing.position.set(sPos.x, destY, sPos.z);
          showHoverGuide = true;
        }
      }
      paxHoverBeam.visible = showHoverGuide;
      paxHoverRing.visible = showHoverGuide;

      // 3) Update Instanced Floor Queue Heatbars
      let hbIdx = 0;
      if (!isSmallBuilding || isOrtho) {
        for (let bIdx = 0; bIdx < numBanks; bIdx++) {
          const hidden = isolatedBank >= 0 && bIdx !== isolatedBank && cutawayMode;
          if (hidden) continue;
          const dimmed = isolatedBank >= 0 && bIdx !== isolatedBank;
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

      return {
        t0,
        clampedU,
        isClamped,
        waitingTotal,
        onboardTotal,
        deliveredTotal,
        bankLoadSum,
        bankWaitTotal,
        bankMaxWait,
      };
    }

    function dispose() {
      const geometries = new Set();
      const materials = new Set();
      const textures = new Set();

      if (runHeaderActiveTex) textures.add(runHeaderActiveTex);
      if (runHeaderDoneTex) textures.add(runHeaderDoneTex);

      rootGroup.traverse((obj) => {
        if (obj.geometry) geometries.add(obj.geometry);
        if (obj.material) {
          const mats = Array.isArray(obj.material) ? obj.material : [obj.material];
          for (let i = 0; i < mats.length; i++) {
            const mat = mats[i];
            if (!mat) continue;
            materials.add(mat);
            if (mat.map) textures.add(mat.map);
          }
        }
        if (obj.isInstancedMesh && typeof obj.dispose === "function") {
          obj.dispose();
        }
      });

      for (const tex of textures) {
        if (typeof tex.dispose === "function") tex.dispose();
      }
      for (const mat of materials) {
        if (typeof mat.dispose === "function") mat.dispose();
      }
      for (const geo of geometries) {
        if (typeof geo.dispose === "function") geo.dispose();
      }

      if (scene && typeof scene.remove === "function") {
        scene.remove(rootGroup);
      }
      if (typeof rootGroup.clear === "function") {
        rootGroup.clear();
      }
    }

    return {
      run,
      rootGroup,
      carBodyMesh,
      paxBodyMesh,
      paxHeadMesh,
      paxCapacity: maxPax,
      getPaxRef: (idx) => (idx >= 0 && idx < paxBodyMesh.count ? paxInstanceRefs[idx] : null),
      selRing,
      floorWaitCount,
      floorMaxWait,
      waitUrgencyScale,
      buildingH,
      floorHeight,
      getOffsetX,
      getWorldBounds,
      invalidateGeometry,
      updateArchitecture,
      updateAtTick,
      findHotspotQueue,
      dispose,
    };
  }

  function parseFairnessFromName(name) {
    if (!name || typeof name !== "string") return { w: null, a: null };
    const m = name.match(/\(([^)]+)\)/);
    if (!m) return { w: null, a: null };
    const inner = m[1];
    const wm = inner.match(/(?:^|[,;\s])(?:w|λ)\s*=\s*([0-9.eE+-]+)/);
    const am = inner.match(/(?:^|[,;\s])(?:a|α)\s*=\s*([0-9.eE+-]+)/);
    return {
      w: wm ? Number(wm[1]) : null,
      a: am ? Number(am[1]) : null,
    };
  }

  function formatCompactNumber(val) {
    if (val === null || val === undefined || !Number.isFinite(Number(val))) return "";
    const num = Number(val);
    return Number.isInteger(num) ? String(num) : String(parseFloat(num.toFixed(4)));
  }

  function formatFairnessParams(meta, dispatcherName) {
    const parsed = parseFairnessFromName(dispatcherName);
    const w = meta && meta.fairness_weight != null ? meta.fairness_weight : parsed.w;
    const a = meta && meta.fairness_exponent != null ? meta.fairness_exponent : parsed.a;
    const parts = [];
    if (w != null && Number.isFinite(Number(w))) parts.push(`λ=${formatCompactNumber(w)}`);
    if (a != null && Number.isFinite(Number(a))) parts.push(`α=${formatCompactNumber(a)}`);
    return parts.join(", ");
  }

  function formatDispatcherDisplay(run, meta) {
    const raw = run.dispatcher || "unknown";
    const fairStr = formatFairnessParams(meta, raw);
    if (!fairStr) return raw;
    const base = raw.replace(/\s*\([^)]*(?:w|λ|a|α)=[^)]*\)\s*$/, "").trim() || raw;
    return `${base} (${fairStr})`;
  }

  function inferBankingMode(run, meta) {
    if (meta && meta.banking_mode) return String(meta.banking_mode);
    const banks = run.buildingLayout && Array.isArray(run.buildingLayout.banks)
      ? run.buildingLayout.banks
      : [];
    if (banks.length === 1 && !banks[0].is_express) return "unbanded";
    if (banks.length === 1) return "express (1 bank)";
    if (banks.length > 1) return `express (${banks.length} banks)`;
    return "unbanded";
  }

  function formatDwellConfig(cfg) {
    if (!cfg) return "—";
    return `${cfg.door_open_ticks}/${cfg.transfer_ticks_per_passenger}/${cfg.door_close_ticks}t`;
  }

  function summarizeRejectedRows(rows) {
    const list = Array.isArray(rows) ? rows : [];
    if (list.length === 0) return { count: 0, tooltip: "" };
    const counts = new Map();
    for (let i = 0; i < list.length; i++) {
      const reason = (list[i] && list[i].reason ? String(list[i].reason) : "invalid row").trim();
      counts.set(reason, (counts.get(reason) || 0) + 1);
    }
    const sorted = Array.from(counts.entries()).sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]));
    const lines = [`${list.length} rejected ${list.length === 1 ? "row" : "rows"}:`];
    for (let i = 0; i < sorted.length && i < 8; i++) {
      lines.push(`• ${sorted[i][1]}× ${sorted[i][0]}`);
    }
    if (sorted.length > 8) {
      lines.push(`• +${sorted.length - 8} more reason(s)`);
    }
    return { count: list.length, tooltip: lines.join("\n") };
  }

  function synthesizeFallbackLayoutFromConfig(config) {
    const numElevators = Math.max(1, config.num_elevators || 1);
    const numFloors = Math.max(2, config.num_floors || 2);
    const fh = 2.3;
    const sw = 2.1;
    const sd = 1.95;
    const gap = 0.6;
    const cd = 4.5;
    const pitch = sw + gap;
    const shafts = [];
    for (let e = 0; e < numElevators; e++) {
      const x = (e - (numElevators - 1) * 0.5) * pitch;
      shafts.push({
        elevator_id: e,
        bank: 0,
        slot_in_bank: e,
        x,
        z: -(cd * 0.25 + sd * 0.5),
        facing: 1,
        width: sw,
        depth: sd,
      });
    }
    const halfSpan = ((numElevators - 1) * pitch + sw) * 0.5 + 2.0;
    const bounds = {
      min_x: -halfSpan,
      max_x: halfSpan,
      min_y: 0,
      max_y: numFloors * fh,
      min_z: -(cd * 0.25 + sd + 0.8),
      max_z: cd * 0.75 + 0.8,
    };
    return {
      num_elevators: numElevators,
      num_floors: numFloors,
      num_banks: 1,
      floor_height: fh,
      shaft_width: sw,
      shaft_depth: sd,
      shaft_gap: gap,
      corridor_depth: cd,
      shafts,
      bounds,
    };
  }

  function normalizeSingleEntry(raw, isLive) {
    let eventLog = raw.event_log;
    if (!eventLog && raw.config) {
      eventLog = {
        config: raw.config,
        dispatcher: raw.dispatcher || raw.dispatcher_name || "unknown",
        idle_policy: raw.idle_policy || raw.idle_policy_name || "stay",
        ticks: Array.isArray(raw.ticks) ? raw.ticks : [],
        events: Array.isArray(raw.events) ? raw.events : [],
        rejected: Array.isArray(raw.rejected) ? raw.rejected : [],
      };
    }
    if (!eventLog || !eventLog.config) {
      throw new Error("Viewer payload missing event_log/config");
    }
    const legacyLayout =
      raw.layout || (!raw.building_layout ? synthesizeFallbackLayoutFromConfig(eventLog.config) : null);
    const meta = raw.meta && typeof raw.meta === "object" ? { ...raw.meta } : {};
    if (raw.banking_mode != null && meta.banking_mode == null) meta.banking_mode = raw.banking_mode;
    if (raw.fairness_weight != null && meta.fairness_weight == null) {
      meta.fairness_weight = raw.fairness_weight;
    }
    if (raw.fairness_exponent != null && meta.fairness_exponent == null) {
      meta.fairness_exponent = raw.fairness_exponent;
    }
    return {
      id: raw.id || "single",
      label: raw.label || `${eventLog.dispatcher || "unknown"} / ${eventLog.idle_policy || "stay"}`,
      event_log: eventLog,
      building_layout: raw.building_layout || null,
      layout: legacyLayout,
      meta,
      isLive: Boolean(isLive),
    };
  }

  function mkEl(tag, attrs, children) {
    const el = document.createElement(tag);
    if (attrs) {
      for (const [k, v] of Object.entries(attrs)) {
        if (v === undefined || v === null) continue;
        if (k === "className") el.className = v;
        else if (k === "textContent") el.textContent = v;
        else if (k === "dataset") {
          for (const [dk, dv] of Object.entries(v)) el.dataset[dk] = dv;
        } else if (k === "style" && typeof v === "object") {
          Object.assign(el.style, v);
        } else {
          el.setAttribute(k, String(v));
        }
      }
    }
    if (children) {
      for (let i = 0; i < children.length; i++) {
        const c = children[i];
        if (c == null) continue;
        el.appendChild(typeof c === "string" ? document.createTextNode(c) : c);
      }
    }
    return el;
  }

  function boundsApproximatelyEqual(a, b) {
    if (!a || !b) return false;
    return (
      Math.abs(a.min_x - b.min_x) < 1e-2 &&
      Math.abs(a.max_x - b.max_x) < 1e-2 &&
      Math.abs(a.min_y - b.min_y) < 1e-2 &&
      Math.abs(a.max_y - b.max_y) < 1e-2 &&
      Math.abs(a.min_z - b.min_z) < 1e-2 &&
      Math.abs(a.max_z - b.max_z) < 1e-2
    );
  }

  function initViewer() {
    const payloadEl = document.getElementById("elevator-bus-data");
    if (!payloadEl) {
      throw new Error("Missing embedded #elevator-bus-data payload");
    }
    const initialPayload = JSON.parse(payloadEl.textContent);

    const appEl = document.getElementById("app");
    const brandModeTag = document.getElementById("brand-mode-tag");
    const viewport = document.getElementById("viewport");
    const floorHeatCanvas = document.getElementById("floor-heat-canvas");
    const floorHoverTip = document.getElementById("floor-hover-tip");
    const selCarPill = document.getElementById("selected-car-pill");
    const selCarText = document.getElementById("selected-car-text");
    const selCarStops = document.getElementById("selected-car-stops");
    const paxHoverTip = document.getElementById("pax-hover-tip");
    const btnFollowCar = document.getElementById("btn-follow-car");
    const btnClearCar = document.getElementById("btn-clear-car");
    const btnDestMode = document.getElementById("btn-dest-mode");
    const btnMorph = document.getElementById("btn-morph");
    const btnToggleOrtho = document.getElementById("btn-toggle-ortho");
    const btnCutaway = document.getElementById("btn-cutaway");
    const btnToggleControls = document.getElementById("btn-toggle-controls");
    const viewTabBtns = Array.from(document.querySelectorAll("#view-switcher .view-tab"));
    const btnAddPin = document.getElementById("btn-add-pin");
    const customPinsEl = document.getElementById("custom-pins");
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
    const btnToggleLegend = document.getElementById("btn-toggle-legend");
    const legendBody = document.getElementById("legend-body");

    const setText = (id, text) => {
      const el = document.getElementById(id);
      if (el) el.textContent = text;
    };

    // Initialize WebGLRenderer once per page lifetime (graceful 2D fallback if unavailable)
    let renderer = null;
    try {
      renderer = new THREE.WebGLRenderer({
        antialias: true,
        alpha: true,
        powerPreference: "high-performance",
      });
      renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
      renderer.setSize(
        Math.max(1, viewport ? viewport.clientWidth : 1),
        Math.max(1, viewport ? viewport.clientHeight : 1)
      );
      renderer.shadowMap.enabled = false;
      renderer.outputColorSpace = THREE.SRGBColorSpace;
      if (viewport) viewport.appendChild(renderer.domElement);
    } catch (err) {
      renderer = null;
      const fb = document.getElementById("webgl-fallback");
      if (fb) {
        fb.classList.remove("collapsed");
        fb.textContent = `WebGL unavailable (switched to 2D Dashboard): ${
          err && err.message ? err.message : String(err)
        }`;
      }
    }

    const scene = new THREE.Scene();
    scene.add(new THREE.HemisphereLight(0xe0f2fe, 0x0f172a, 1.35));

    const keyLight = new THREE.DirectionalLight(0xffffff, 1.12);
    keyLight.position.set(1.1, 1.6, 1.4);
    scene.add(keyLight);

    const rimLight = new THREE.DirectionalLight(0x38bdf8, 0.48);
    rimLight.position.set(-1.3, 0.7, -1.1);
    scene.add(rimLight);

    const initAspect = Math.max(
      0.25,
      (viewport ? viewport.clientWidth : 800) / Math.max(1, viewport ? viewport.clientHeight : 600)
    );
    const perspCam = new THREE.PerspectiveCamera(40, initAspect, 0.15, 2500);
    const orthoCam = new THREE.OrthographicCamera(
      -50 * initAspect,
      50 * initAspect,
      50,
      -50,
      -1500,
      2500
    );
    let activeCam = perspCam;

    const controls = renderer
      ? new OrbitControls(activeCam, renderer.domElement)
      : {
          object: activeCam,
          target: new THREE.Vector3(),
          enableDamping: false,
          dampingFactor: 0,
          screenSpacePanning: true,
          mouseButtons: {},
          addEventListener: () => {},
          update: () => {},
          dispose: () => {},
        };
    controls.enableDamping = true;
    controls.dampingFactor = 0.09;
    controls.screenSpacePanning = true;

    const initialMode = renderer
      ? (appEl && appEl.dataset.viewMode) || "split"
      : "dashboard";
    if (appEl) appEl.dataset.viewMode = initialMode;

    // Mutable session state replaced cleanly on loadPayload / resetLive / setComparisonPair
    let isComparison = false;
    let runs = [];
    let runLabels = [];
    let runMetas = [];
    let allComparisonRuns = [];
    let activePairIds = [];
    let maxTick = 0;
    let windowStartTick = 0;
    let maxFloors = 2;
    let primaryRun = null;
    let primaryFloorHeight = 2.3;
    let maxBuildingH = 10;
    let maxSpan = 50;
    let canMorph = false;
    let buildings = [];
    let fullFlatBounds = null;
    let fullCoreBounds = null;
    let analyticsCtrl = null;
    let bankPillEls = [];
    let bankCardEls = [];
    let carChipEls = [];
    let rosterCells = [];
    let focusPillEls = [];
    let cmpRunCards = [];
    let modeCleanups = [];
    let hoveredFloor = -1;
    let rafId = null;
    let disposed = false;

    const state = {
      viewMode: initialMode, // "3d" | "split" | "dashboard"
      liveMode: false,
      liveWindowTicks: 300,
      livePaxCapacity: undefined,
      liveTargetTick: 0,
      livePace: 4.0,
      rafActive: false,
      currentTick: 0,
      playing: false,
      speed: 2.0,
      lastTimestamp: null,
      morph: 1.0, // 1.0 = 3D architectural core, 0.0 = flat unfolded elevation wall
      targetMorph: 1.0,
      isOrtho: false,
      isolatedBank: -1, // single-run only
      focusedRun: -1, // comparison mode: -1 = both, 0 = Run A, 1 = Run B
      selectedRun: -1, // 0 or 1 when a car is selected
      selectedCar: -1,
      followCar: false,
      cutawayMode: false,
      destMode: "auto", // "auto" | "all" | "focus" | "off"
      hoveredPax: null, // { runIdx, passenger, status, instanceId } | null
      pendingCameraReframe: false,
      pendingFloorFocus: null,
      lastUiTick: -1,
      fpsFrames: 0,
      fpsAccum: 0,
      cameraFly: null,
      customPins: [],
      nextPinNum: 1,
    };

    const followVec = new THREE.Vector3();
    const railScratchCol = new THREE.Color();

    controls.addEventListener("start", () => {
      state.cameraFly = null;
    });

    function addModeListener(target, type, handler) {
      if (!target || typeof target.addEventListener !== "function") return;
      target.addEventListener(type, handler);
      modeCleanups.push(() => {
        if (typeof target.removeEventListener === "function") {
          target.removeEventListener(type, handler);
        }
      });
    }

    function clearModeListeners() {
      for (let i = 0; i < modeCleanups.length; i++) modeCleanups[i]();
      modeCleanups.length = 0;
    }

    function disposeActiveSceneAndAnalytics() {
      clearModeListeners();
      clearHoveredPax();
      if (analyticsCtrl && typeof analyticsCtrl.dispose === "function") {
        analyticsCtrl.dispose();
      }
      analyticsCtrl = null;
      for (let i = 0; i < buildings.length; i++) {
        if (buildings[i] && typeof buildings[i].dispose === "function") {
          buildings[i].dispose();
        }
      }
      buildings = [];
    }

    function unionBounds(a, b) {
      return {
        min_x: Math.min(a.min_x, b.min_x),
        max_x: Math.max(a.max_x, b.max_x),
        min_y: Math.min(a.min_y, b.min_y),
        max_y: Math.max(a.max_y, b.max_y),
        min_z: Math.min(a.min_z, b.min_z),
        max_z: Math.max(a.max_z, b.max_z),
      };
    }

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

    function getActiveBounds(bankId, morphTarget = state.targetMorph, focusRun = state.focusedRun) {
      if (!buildings.length) {
        return { min_x: -10, max_x: 10, min_y: 0, max_y: 20, min_z: -5, max_z: 5 };
      }
      if (isComparison && buildings.length >= 2) {
        if (focusRun === 0 || focusRun === 1) {
          return buildings[focusRun].getWorldBounds(-1, morphTarget);
        }
        return unionBounds(
          buildings[0].getWorldBounds(-1, morphTarget),
          buildings[1].getWorldBounds(-1, morphTarget)
        );
      }
      return buildings[0].getWorldBounds(bankId, morphTarget);
    }

    function computeCameraPose(
      preset,
      bankId = state.isolatedBank,
      floorFocus = null,
      morphTarget = state.targetMorph,
      forceOrtho = null,
      focusRun = state.focusedRun
    ) {
      const b = getActiveBounds(bankId, morphTarget, focusRun);
      let cx = (b.min_x + b.max_x) * 0.5;
      let cy = (b.min_y + b.max_y) * 0.5;
      const cz = (b.min_z + b.max_z) * 0.5;
      const w = Math.max(4, b.max_x - b.min_x);
      let h = Math.max(4, b.max_y - b.min_y);
      const d = Math.max(4, b.max_z - b.min_z);

      const refRun =
        isComparison && (focusRun === 0 || focusRun === 1) && runs[focusRun]
          ? runs[focusRun]
          : primaryRun;
      const fh = refRun ? refRun.buildingLayout.floor_height : 2.3;
      const refNumFloors = isComparison && focusRun < 0 ? maxFloors : refRun ? refRun.numFloors : 10;
      const refBuildingH = isComparison && focusRun < 0 ? maxBuildingH : refNumFloors * fh;

      const vpW = viewport ? viewport.clientWidth : 800;
      const vpH = viewport ? viewport.clientHeight : 600;
      const aspect = Math.max(0.25, vpW / Math.max(1, vpH));
      const useCore = morphTarget > 0.5;

      if (preset === "corridor" && !isComparison && primaryRun) {
        const focusBankIdx = bankId >= 0 ? bankId : 0;
        const bk = primaryRun.banks[focusBankIdx];
        const bb = useCore ? bk.core_bounds : bk.flat_bounds;
        const bcx = (bb.min_x + bb.max_x) * 0.5;
        const bcz = (bb.min_z + bb.max_z) * 0.5;
        const midFloor = Math.round((bk.min_zone_floor + bk.max_zone_floor) * 0.5);
        const focusY = (Math.max(1, midFloor) - 1) * fh + fh * 0.6;
        const target = new THREE.Vector3(bcx, focusY, bcz);
        const pos = useCore
          ? new THREE.Vector3(bb.min_x - 3.2, focusY + 1.8, bcz + 0.25)
          : new THREE.Vector3(bcx, focusY + 1.4, bb.max_z + 10.5);
        return { pos, target, isOrtho: false, orthoHalfH: 14, orthoZoom: 1.0 };
      }

      const isFullHeight =
        floorFocus === null && preset !== "lobby" && preset !== "mid" && preset !== "sky";
      if (floorFocus !== null) {
        const clampedFloor = Math.max(1, Math.min(refNumFloors, floorFocus));
        cy = (clampedFloor - 1) * fh + fh * 0.5;
        h = Math.min(h, Math.max(8, Math.min(16, refNumFloors * 0.4)) * fh);
      } else if (preset === "lobby") {
        cy = Math.min(refBuildingH * 0.35, 4.5 * fh);
        h = Math.min(refBuildingH, 10 * fh);
      } else if (preset === "mid") {
        cy = refBuildingH * 0.5;
        h = Math.min(refBuildingH, Math.max(10, refNumFloors * 0.36) * fh);
      } else if (preset === "sky") {
        const topSlice = Math.min(refBuildingH, Math.max(10, refNumFloors * 0.34) * fh);
        cy = Math.max(topSlice * 0.5, refBuildingH - topSlice * 0.5);
        h = topSlice;
      }

      const wantsOrtho =
        forceOrtho !== null
          ? forceOrtho
          : state.isOrtho && preset !== "top" && preset !== "lobby";

      let fitW = w;
      let fitH = h;
      if (wantsOrtho) {
        const bottomExtra = isFullHeight ? Math.max(2.5, fh * 1.3) : 1.5;
        const anyLarge = isComparison
          ? focusRun === 0 || focusRun === 1
            ? runs[focusRun] && !runs[focusRun].isSmallBuilding
            : runs.some((r) => !r.isSmallBuilding)
          : primaryRun && !primaryRun.isSmallBuilding;
        const baseTop = anyLarge ? 6.5 : 3.2;
        const topExtra = isFullHeight ? baseTop + (isComparison ? 5.2 : 0) : 2.0;
        const leftExtra = bankId < 0 ? (refNumFloors > 25 ? 6.0 : 4.2) : 3.5;
        const rightExtra = 4.2;
        fitW = w + leftExtra + rightExtra;
        fitH = h + topExtra + bottomExtra;
        if (isFullHeight) {
          cy = (b.min_y - bottomExtra + b.max_y + topExtra) * 0.5;
        }
        if (bankId < 0) {
          cx -= (leftExtra - rightExtra) * 0.5;
        }
      } else if (isComparison && isFullHeight) {
        cy += Math.min(4.0, refBuildingH * 0.06);
      }

      const target = new THREE.Vector3(cx, cy, cz);

      let dir;
      if (preset === "front" || wantsOrtho) {
        dir = new THREE.Vector3(0.0, 0.0, 1.0);
      } else if (preset === "top") {
        dir = new THREE.Vector3(0.0, 0.96, 0.28).normalize();
      } else if (preset === "lobby") {
        dir = new THREE.Vector3(isComparison ? 0.14 : 0.32, 0.14, 0.96).normalize();
      } else if (isComparison && focusRun < 0) {
        dir = useCore
          ? new THREE.Vector3(0.18, 0.22, 0.96).normalize()
          : new THREE.Vector3(0.08, 0.08, 0.99).normalize();
      } else {
        dir = useCore
          ? new THREE.Vector3(0.60, 0.26, 0.75).normalize()
          : new THREE.Vector3(0.22, 0.10, 0.97).normalize();
      }

      const halfH = Math.max(fitH * 0.5, (fitW * 0.5) / aspect) * 1.10;
      const tanV = Math.tan(THREE.MathUtils.degToRad(perspCam.fov * 0.5));
      const tanH = tanV * aspect;
      const effW =
        isComparison && focusRun < 0
          ? (w + d * 0.35) * 0.56
          : Math.hypot(w, d) * (preset === "front" ? 0.58 : 0.68);
      const effH =
        preset === "top"
          ? Math.hypot(w, d) * 0.66
          : (h + (isComparison && isFullHeight ? 4.5 : 0)) * 0.54;
      const dist = Math.max(effH / tanV, effW / tanH) * 1.14 + Math.max(w, d) * 0.28;

      const pos = wantsOrtho
        ? target.clone().addScaledVector(dir, Math.max(220, maxSpan * 2.4))
        : target.clone().addScaledVector(dir, dist);

      return { pos, target, isOrtho: wantsOrtho, orthoHalfH: halfH, orthoZoom: 1.0 };
    }

    function applyCameraImmediate(pose) {
      const vpW = viewport ? viewport.clientWidth : 800;
      const vpH = viewport ? viewport.clientHeight : 600;
      const aspect = Math.max(0.25, vpW / Math.max(1, vpH));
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
      forceOrtho = null,
      focusRun = state.focusedRun
    ) {
      const pose = computeCameraPose(
        preset,
        bankId,
        floorFocus,
        state.targetMorph,
        forceOrtho,
        focusRun
      );
      if (instant) {
        state.cameraFly = null;
        applyCameraImmediate(pose);
      } else {
        flyToPose(pose);
      }
    }

    // ---- Dynamic Mode DOM Builder (enables hot-swapping Single <-> Comparison without page reload) ----
    function ensureModeDom(targetIsComparison) {
      const wantMode = targetIsComparison ? "comparison" : "single";
      const curMode = appEl ? appEl.dataset.viewerMode : wantMode;
      const hasTargetWorkspace = targetIsComparison
        ? Boolean(document.getElementById("cmp-kpi-strip"))
        : Boolean(document.getElementById("kpi-strip"));
      if (curMode === wantMode && hasTargetWorkspace) {
        return;
      }

      if (appEl) appEl.dataset.viewerMode = wantMode;
      if (brandModeTag) brandModeTag.classList.toggle("brand-tag-cmp", targetIsComparison);

      const railTitle = document.querySelector("#floor-rail .rail-title");
      if (railTitle) railTitle.textContent = targetIsComparison ? "A | B" : "Floors";

      // 1) Rebuild #meta-pills in topbar
      const metaPills = document.getElementById("meta-pills") || document.querySelector(".meta-pills");
      if (metaPills) {
        metaPills.textContent = "";
        if (targetIsComparison) {
          metaPills.append(
            mkEl("span", { className: "pill pill-run-a" }, [
              mkEl("span", { className: "run-dot run-dot-a" }),
              mkEl("span", { className: "pill-label", textContent: "A" }),
              mkEl("span", { id: "meta-run-a" }),
              mkEl("select", {
                id: "select-run-a",
                className: "cmp-run-select collapsed",
                "aria-label": "Select Run A algorithm",
              }),
              mkEl("span", { id: "meta-run-a-done", className: "run-done-badge collapsed" }),
            ]),
            mkEl("button", {
              type: "button",
              id: "btn-swap-runs",
              className: "btn btn-sm btn-swap-runs",
              title: "Swap Run A and Run B",
              textContent: "⇄",
            }),
            mkEl("span", { className: "pill pill-run-b" }, [
              mkEl("span", { className: "run-dot run-dot-b" }),
              mkEl("span", { className: "pill-label", textContent: "B" }),
              mkEl("span", { id: "meta-run-b" }),
              mkEl("select", {
                id: "select-run-b",
                className: "cmp-run-select collapsed",
                "aria-label": "Select Run B algorithm",
              }),
              mkEl("span", { id: "meta-run-b-done", className: "run-done-badge collapsed" }),
            ]),
            mkEl("span", { className: "pill pill-fairness collapsed", id: "meta-fairness-pill" }, [
              mkEl("span", { className: "pill-label", textContent: "Fairness" }),
              mkEl("span", { id: "meta-fairness" }),
            ]),
            mkEl("span", { className: "pill" }, [
              mkEl("span", { className: "pill-label", textContent: "Idle" }),
              mkEl("span", { id: "meta-idle" }),
            ]),
            mkEl("span", { className: "pill" }, [
              mkEl("span", { className: "pill-label", textContent: "Banking" }),
              mkEl("span", { id: "meta-banking" }),
            ]),
            mkEl("span", { className: "pill" }, [
              mkEl("span", { className: "pill-label", textContent: "Building" }),
              mkEl("span", { id: "meta-building" }),
            ]),
            mkEl("span", { className: "pill" }, [
              mkEl("span", { className: "pill-label", textContent: "Dwell" }),
              mkEl("span", { id: "meta-dwell" }),
            ]),
            mkEl("span", { className: "pill pill-rejected collapsed", id: "meta-rejected-pill" }, [
              mkEl("span", { className: "pill-label", textContent: "Rejected" }),
              mkEl("span", { id: "meta-rejected", textContent: "0" }),
            ]),
            mkEl("span", { className: "pill pill-live collapsed", id: "perpetual-badge" }, [
              mkEl("span", { className: "live-dot" }),
              mkEl("span", { id: "perpetual-counter-text", textContent: "LIVE" }),
            ])
          );
        } else {
          metaPills.append(
            mkEl("span", { className: "pill" }, [
              mkEl("span", { className: "pill-label", textContent: "Dispatcher" }),
              mkEl("span", { id: "meta-dispatcher" }),
            ]),
            mkEl("span", { className: "pill" }, [
              mkEl("span", { className: "pill-label", textContent: "Idle" }),
              mkEl("span", { id: "meta-idle" }),
            ]),
            mkEl("span", { className: "pill" }, [
              mkEl("span", { className: "pill-label", textContent: "Banking" }),
              mkEl("span", { id: "meta-banking" }),
            ]),
            mkEl("span", { className: "pill" }, [
              mkEl("span", { className: "pill-label", textContent: "Building" }),
              mkEl("span", { id: "meta-building" }),
            ]),
            mkEl("span", { className: "pill" }, [
              mkEl("span", { className: "pill-label", textContent: "Dwell" }),
              mkEl("span", { id: "meta-dwell" }),
            ]),
            mkEl("span", { className: "pill pill-rejected collapsed", id: "meta-rejected-pill" }, [
              mkEl("span", { className: "pill-label", textContent: "Rejected" }),
              mkEl("span", { id: "meta-rejected", textContent: "0" }),
            ]),
            mkEl("span", { className: "pill pill-live collapsed", id: "perpetual-badge" }, [
              mkEl("span", { className: "live-dot" }),
              mkEl("span", { id: "perpetual-counter-text", textContent: "LIVE" }),
            ])
          );
        }
      }

      // 2) Rebuild preset pins & middle sidebar card
      const presetPins = document.getElementById("preset-pins");
      if (presetPins) {
        presetPins.textContent = "";
        if (targetIsComparison) {
          presetPins.append(
            mkEl("button", { type: "button", id: "btn-cam-iso", className: "btn pin-btn", title: "Both towers overview (R)", textContent: "Full Tower" }),
            mkEl("button", { type: "button", id: "btn-cam-front", className: "btn pin-btn", title: "Straight-on elevation", textContent: "Front" }),
            mkEl("button", { type: "button", id: "btn-cam-focus-a", className: "btn pin-btn btn-focus-a", title: "Frame Run A tower (A)", textContent: "Focus A" }),
            mkEl("button", { type: "button", id: "btn-cam-focus-b", className: "btn pin-btn btn-focus-b", title: "Frame Run B tower (B)", textContent: "Focus B" }),
            mkEl("button", { type: "button", id: "btn-cam-lobby", className: "btn pin-btn", title: "Ground floor lobby (F1)", textContent: "Lobby F1" }),
            mkEl("button", { type: "button", id: "btn-cam-mid", className: "btn pin-btn", title: "Mid-tower floors", textContent: "Mid-Tower" }),
            mkEl("button", { type: "button", id: "btn-cam-sky", className: "btn pin-btn", title: "Upper floors & penthouse", textContent: "Sky / Roof" }),
            mkEl("button", { type: "button", id: "btn-cam-top", className: "btn pin-btn", title: "Overhead core plan", textContent: "Top Plan" }),
            mkEl("button", { type: "button", id: "btn-cam-hotspot", className: "btn pin-btn btn-hotspot pin-span-2", title: "Fly to worst live queue (H)", textContent: "Hotspot" })
          );
        } else {
          presetPins.append(
            mkEl("button", { type: "button", id: "btn-cam-iso", className: "btn pin-btn", title: "Full building overview (R)", textContent: "Full Tower" }),
            mkEl("button", { type: "button", id: "btn-cam-front", className: "btn pin-btn", title: "Straight-on elevation", textContent: "Front" }),
            mkEl("button", { type: "button", id: "btn-cam-lobby", className: "btn pin-btn", title: "Ground floor lobby (F1)", textContent: "Lobby F1" }),
            mkEl("button", { type: "button", id: "btn-cam-mid", className: "btn pin-btn", title: "Mid-tower floors", textContent: "Mid-Tower" }),
            mkEl("button", { type: "button", id: "btn-cam-sky", className: "btn pin-btn", title: "Upper floors & penthouse", textContent: "Sky / Roof" }),
            mkEl("button", { type: "button", id: "btn-cam-top", className: "btn pin-btn", title: "Overhead core plan", textContent: "Top Plan" }),
            mkEl("button", { type: "button", id: "btn-cam-corridor", className: "btn pin-btn", title: "Step inside active bank corridor", textContent: "Inside Bay" }),
            mkEl("button", { type: "button", id: "btn-cam-hotspot", className: "btn pin-btn btn-hotspot", title: "Fly to floor with worst live queue (H)", textContent: "Hotspot" })
          );
        }
      }

      const sidebar = document.getElementById("hud-sidebar");
      const hudCards = sidebar ? sidebar.querySelectorAll(".hud-card") : [];
      if (hudCards.length >= 2) {
        const midCard = hudCards[1];
        midCard.textContent = "";
        if (targetIsComparison) {
          midCard.append(
            mkEl("div", { className: "section-header" }, [
              mkEl("span", { className: "section-title", textContent: "Runs" }),
              mkEl("span", { className: "section-hint", textContent: "Click to focus" }),
            ]),
            mkEl("div", { id: "cmp-sidebar-runs", className: "cmp-sidebar-runs" })
          );
        } else {
          midCard.append(
            mkEl("div", { className: "section-header" }, [
              mkEl("span", { className: "section-title", id: "roster-title", textContent: "Elevators" }),
              mkEl("span", { className: "section-hint", id: "roster-hint", textContent: "Click to follow" }),
            ]),
            mkEl("div", { id: "bank-list" }),
            mkEl("div", { id: "car-roster" })
          );
        }
      }

      const stageHint = document.getElementById("stage-hint");
      if (stageHint) {
        stageHint.textContent = targetIsComparison
          ? "Drag to orbit/pan · Scroll to zoom · Hover/click pax or car · 1/2/3 view · A/B focus · D dest · M morph · H hotspot · R reset"
          : "Drag to orbit/pan · Scroll to zoom · Hover/click pax or car · 1/2/3 view · D dest · M morph · H hotspot · R reset";
      }

      // 3) Rebuild #analytics-workspace
      const ws = document.getElementById("analytics-workspace");
      if (ws) {
        ws.textContent = "";
        if (targetIsComparison) {
          delete ws.dataset.splitTable;
          ws.dataset.compareMode = "true";
          const mkCmpKpi = (label, prefix, defVal, wide) =>
            mkEl("div", { className: `kpi-card cmp-kpi-card${wide ? " kpi-card-wide" : ""}` }, [
              mkEl("div", { className: "cmp-kpi-top" }, [
                mkEl("span", { className: "kpi-label", textContent: label }),
                mkEl("span", { className: "cmp-delta delta-neutral", id: `${prefix}-d`, textContent: "—" }),
              ]),
              mkEl("div", { className: "cmp-kpi-vals" }, [
                mkEl("span", { className: "cmp-val-a", id: `${prefix}-a`, textContent: defVal }),
                mkEl("span", { className: "cmp-val-b", id: `${prefix}-b`, textContent: defVal }),
              ]),
            ]);

          ws.append(
            mkEl("section", { id: "cmp-kpi-strip", "aria-label": "Live head-to-head KPI delta summary" }, [
              mkCmpKpi("Avg Wait", "cmp-kpi-avg-wait", "—", false),
              mkCmpKpi("P95 Wait", "cmp-kpi-p95-wait", "—", false),
              mkCmpKpi("Max Wait", "cmp-kpi-max-wait", "0t", false),
              mkCmpKpi("Avg Total", "cmp-kpi-avg-total", "—", false),
              mkCmpKpi("Delivered", "cmp-kpi-done", "0/0", false),
              mkCmpKpi("Missed", "cmp-kpi-missed", "0", false),
              mkCmpKpi("Idle %", "cmp-kpi-idle", "0%", true),
            ]),
            mkEl("div", { id: "cmp-dash-grid" }, [
              mkEl("section", { id: "panel-cmp-matrices", className: "a-panel" }, [
                mkEl("div", { className: "a-panel-head" }, [
                  mkEl("span", { className: "a-panel-title", textContent: "Side-by-Side 2D Shaft Matrices" }),
                  mkEl("span", { className: "a-panel-sub", textContent: "Synced tick-for-tick" }),
                ]),
                mkEl("div", { className: "a-panel-body no-pad cmp-matrix-pair" }, [
                  mkEl("div", { className: "cmp-matrix-col" }, [
                    mkEl("div", { className: "cmp-subhead cmp-subhead-a" }, [
                      mkEl("span", { className: "cmp-subhead-label" }, [
                        mkEl("span", { className: "run-dot run-dot-a" }),
                        mkEl("span", { id: "cmp-matrix-a-title", textContent: "Run A" }),
                      ]),
                      mkEl("span", { className: "cmp-subhead-status", id: "cmp-matrix-a-status" }),
                    ]),
                    mkEl("div", { className: "cmp-canvas-wrap" }, [
                      mkEl("canvas", { id: "cmp-matrix-a-canvas", className: "chart-canvas cmp-matrix-canvas" }),
                    ]),
                  ]),
                  mkEl("div", { className: "cmp-matrix-col" }, [
                    mkEl("div", { className: "cmp-subhead cmp-subhead-b" }, [
                      mkEl("span", { className: "cmp-subhead-label" }, [
                        mkEl("span", { className: "run-dot run-dot-b" }),
                        mkEl("span", { id: "cmp-matrix-b-title", textContent: "Run B" }),
                      ]),
                      mkEl("span", { className: "cmp-subhead-status", id: "cmp-matrix-b-status" }),
                    ]),
                    mkEl("div", { className: "cmp-canvas-wrap" }, [
                      mkEl("canvas", { id: "cmp-matrix-b-canvas", className: "chart-canvas cmp-matrix-canvas" }),
                    ]),
                  ]),
                ]),
              ]),
              mkEl("section", { id: "panel-cmp-timespace", className: "a-panel" }, [
                mkEl("div", { className: "a-panel-head" }, [
                  mkEl("span", { className: "a-panel-title", textContent: "Paired Time–Space Trajectories" }),
                  mkEl("span", { className: "a-panel-sub", id: "cmp-ts-sub", textContent: "Shared time axis · drag either chart to scrub" }),
                ]),
                mkEl("div", { className: "a-panel-body cmp-ts-stack" }, [
                  mkEl("div", { className: "cmp-ts-row" }, [
                    mkEl("div", { className: "cmp-ts-tag cmp-ts-tag-a" }, [
                      mkEl("span", { className: "run-dot run-dot-a" }),
                      mkEl("span", { id: "cmp-ts-a-label", textContent: "Run A" }),
                      mkEl("span", { className: "cmp-subhead-status", id: "cmp-ts-a-status" }),
                    ]),
                    mkEl("div", { className: "cmp-canvas-wrap" }, [
                      mkEl("canvas", { id: "cmp-ts-a-canvas", className: "chart-canvas cmp-scrub-canvas" }),
                    ]),
                  ]),
                  mkEl("div", { className: "cmp-ts-row" }, [
                    mkEl("div", { className: "cmp-ts-tag cmp-ts-tag-b" }, [
                      mkEl("span", { className: "run-dot run-dot-b" }),
                      mkEl("span", { id: "cmp-ts-b-label", textContent: "Run B" }),
                      mkEl("span", { className: "cmp-subhead-status", id: "cmp-ts-b-status" }),
                    ]),
                    mkEl("div", { className: "cmp-canvas-wrap" }, [
                      mkEl("canvas", { id: "cmp-ts-b-canvas", className: "chart-canvas cmp-scrub-canvas" }),
                    ]),
                  ]),
                ]),
              ]),
              mkEl("div", { id: "panel-cmp-bottom-mid" }, [
                mkEl("section", { id: "panel-cmp-hist", className: "a-panel" }, [
                  mkEl("div", { className: "a-panel-head" }, [
                    mkEl("span", { className: "a-panel-title", textContent: "Distribution (A vs B)" }),
                    mkEl("div", { className: "seg-tabs" }, [
                      mkEl("button", { type: "button", id: "tab-wait", className: "seg-btn active", textContent: "Wait" }),
                      mkEl("button", { type: "button", id: "tab-total", className: "seg-btn", textContent: "Total" }),
                    ]),
                  ]),
                  mkEl("div", { className: "a-panel-body" }, [
                    mkEl("canvas", { id: "cmp-hist-canvas", className: "chart-canvas" }),
                  ]),
                ]),
                mkEl("section", { id: "panel-cmp-trend", className: "a-panel" }, [
                  mkEl("div", { className: "a-panel-head" }, [
                    mkEl("span", { className: "a-panel-title", textContent: "Queue Depth Overlay" }),
                    mkEl("span", { className: "a-panel-sub", id: "cmp-trend-sub", textContent: "Drag to scrub" }),
                  ]),
                  mkEl("div", { className: "a-panel-body" }, [
                    mkEl("canvas", { id: "cmp-trend-canvas", className: "chart-canvas cmp-scrub-canvas" }),
                  ]),
                ]),
              ]),
              mkEl("section", { id: "panel-cmp-table", className: "a-panel" }, [
                mkEl("div", { className: "a-panel-head" }, [
                  mkEl("span", { className: "a-panel-title", textContent: "Head-to-Head Summary" }),
                  mkEl("span", { className: "a-panel-sub", textContent: "Live Δ (B − A)" }),
                ]),
                mkEl("div", { className: "a-panel-body no-pad table-wrap" }, [
                  mkEl("table", { className: "a-table cmp-table" }, [
                    mkEl("thead", null, [
                      mkEl("tr", null, [
                        mkEl("th", { textContent: "Metric" }),
                        mkEl("th", { className: "col-a", id: "cmp-tbl-head-a", textContent: "Run A" }),
                        mkEl("th", { className: "col-b", id: "cmp-tbl-head-b", textContent: "Run B" }),
                        mkEl("th", { textContent: "Δ (B−A)" }),
                        mkEl("th", { textContent: "% Chg" }),
                      ]),
                    ]),
                    mkEl("tbody", { id: "cmp-summary-table-body" }),
                  ]),
                ]),
              ]),
            ])
          );
        } else {
          delete ws.dataset.compareMode;
          ws.dataset.splitTable = "banks";
          const mkSingleKpi = (label, valId, defVal, valCls, subId, subDef, wide) => {
            const mainKids = [mkEl("span", { className: `kpi-val${valCls ? " " + valCls : ""}`, id: valId, textContent: defVal })];
            if (subId) mainKids.push(mkEl("span", { className: "kpi-sub", id: subId, textContent: subDef || "" }));
            return mkEl("div", { className: `kpi-card${wide ? " kpi-card-wide" : ""}` }, [
              mkEl("div", { className: "kpi-label", textContent: label }),
              mkEl("div", { className: "kpi-main" }, mainKids),
            ]);
          };

          ws.append(
            mkEl("section", { id: "kpi-strip", "aria-label": "Live KPI summary" }, [
              mkSingleKpi("Avg Wait", "kpi-avg-wait", "—", "", null, null, false),
              mkSingleKpi("P95 Wait", "kpi-p95-wait", "—", "", null, null, false),
              mkSingleKpi("Max Wait", "kpi-max-wait", "0t", "", null, null, false),
              mkSingleKpi("Avg Total", "kpi-avg-total", "—", "", "kpi-p95-total", "p95 —", false),
              mkSingleKpi("Delivered", "kpi-done", "0/0", "ok", "kpi-done-pct", "—", false),
              mkSingleKpi("Active Queue", "kpi-queue", "0", "warn", "kpi-riding", "0 riding", false),
              mkSingleKpi("Missed / Idle", "kpi-missed", "0", "ok", "kpi-idle", "0% idle", true),
            ]),
            mkEl("div", { id: "dash-grid" }, [
              mkEl("section", { id: "panel-matrix", className: "a-panel" }, [
                mkEl("div", { className: "a-panel-head" }, [
                  mkEl("span", { className: "a-panel-title", textContent: "Live 2D Shaft × Floor Matrix" }),
                  mkEl("span", { className: "a-panel-sub", textContent: "Click bank header or car" }),
                ]),
                mkEl("div", { className: "a-panel-body no-pad" }, [
                  mkEl("canvas", { id: "matrix-canvas", className: "chart-canvas" }),
                ]),
              ]),
              mkEl("section", { id: "panel-timespace", className: "a-panel" }, [
                mkEl("div", { className: "a-panel-head" }, [
                  mkEl("span", { className: "a-panel-title", textContent: "Time–Space Trajectories" }),
                  mkEl("span", { className: "a-panel-sub", id: "ts-sub", textContent: "Drag to scrub" }),
                ]),
                mkEl("div", { className: "a-panel-body" }, [
                  mkEl("canvas", { id: "ts-canvas", className: "chart-canvas" }),
                ]),
              ]),
              mkEl("div", { id: "panel-bottom-mid" }, [
                mkEl("section", { id: "panel-hist", className: "a-panel" }, [
                  mkEl("div", { className: "a-panel-head" }, [
                    mkEl("span", { className: "a-panel-title", textContent: "Distribution" }),
                    mkEl("div", { className: "seg-tabs" }, [
                      mkEl("button", { type: "button", id: "tab-wait", className: "seg-btn active", textContent: "Wait" }),
                      mkEl("button", { type: "button", id: "tab-total", className: "seg-btn", textContent: "Total" }),
                    ]),
                  ]),
                  mkEl("div", { className: "a-panel-body" }, [
                    mkEl("canvas", { id: "hist-canvas", className: "chart-canvas" }),
                  ]),
                ]),
                mkEl("section", { id: "panel-trend", className: "a-panel" }, [
                  mkEl("div", { className: "a-panel-head" }, [
                    mkEl("span", { className: "a-panel-title", textContent: "Queue & Fleet Util" }),
                    mkEl("span", { className: "a-panel-sub", textContent: "Drag to scrub" }),
                  ]),
                  mkEl("div", { className: "a-panel-body" }, [
                    mkEl("canvas", { id: "trend-canvas", className: "chart-canvas" }),
                  ]),
                ]),
              ]),
              mkEl("div", { id: "split-table-switcher", className: "split-table-bar" }, [
                mkEl("div", { className: "seg-tabs" }, [
                  mkEl("button", { type: "button", id: "split-tab-banks", className: "seg-btn active", textContent: "Bank Performance" }),
                  mkEl("button", { type: "button", id: "split-tab-worst", className: "seg-btn", textContent: "Longest Waits (Live)" }),
                ]),
                mkEl("span", { className: "a-panel-sub", textContent: "Click row to filter / select" }),
              ]),
              mkEl("section", { id: "panel-banks", className: "a-panel" }, [
                mkEl("div", { className: "a-panel-head" }, [
                  mkEl("span", { className: "a-panel-title", textContent: "Bank Performance" }),
                  mkEl("span", { className: "a-panel-sub", textContent: "Click row to filter" }),
                ]),
                mkEl("div", { className: "a-panel-body no-pad table-wrap" }, [
                  mkEl("table", { className: "a-table" }, [
                    mkEl("thead", null, [
                      mkEl("tr", null, [
                        mkEl("th", { textContent: "Bank" }),
                        mkEl("th", { textContent: "Load" }),
                        mkEl("th", { textContent: "Q" }),
                        mkEl("th", { textContent: "Avg W" }),
                        mkEl("th", { textContent: "Max W" }),
                        mkEl("th", { textContent: "Miss" }),
                        mkEl("th", { textContent: "Idle" }),
                      ]),
                    ]),
                    mkEl("tbody", { id: "bank-table-body" }),
                  ]),
                ]),
              ]),
              mkEl("section", { id: "panel-worst", className: "a-panel" }, [
                mkEl("div", { className: "a-panel-head" }, [
                  mkEl("span", { className: "a-panel-title", textContent: "Longest Waits (Live)" }),
                  mkEl("span", { className: "a-panel-sub", textContent: "Click to highlight car" }),
                ]),
                mkEl("div", { className: "a-panel-body no-pad table-wrap" }, [
                  mkEl("table", { className: "a-table" }, [
                    mkEl("thead", null, [
                      mkEl("tr", null, [
                        mkEl("th", { textContent: "Pax" }),
                        mkEl("th", { textContent: "Trip" }),
                        mkEl("th", { textContent: "Car" }),
                        mkEl("th", { textContent: "Wait" }),
                        mkEl("th", { textContent: "State" }),
                      ]),
                    ]),
                    mkEl("tbody", { id: "worst-table-body" }),
                  ]),
                ]),
              ]),
            ])
          );
        }
      }
    }

    // ---- Topbar Metadata & Rejected-Row Indicator & Live Perpetual Counter ----
    function updateRejectedBadge() {
      const pill = document.getElementById("meta-rejected-pill");
      const valEl = document.getElementById("meta-rejected");
      if (!pill || !valEl) return;

      if (isComparison && runs.length >= 2) {
        const sA = summarizeRejectedRows(runs[0].rejected);
        const sB = summarizeRejectedRows(runs[1].rejected);
        if (sA.count === 0 && sB.count === 0) {
          pill.classList.add("collapsed");
          pill.title = "";
          valEl.textContent = "0";
          return;
        }
        pill.classList.remove("collapsed");
        if (sA.count === sB.count) {
          valEl.textContent = `${sA.count} ${sA.count === 1 ? "row" : "rows"}`;
        } else {
          valEl.textContent = `A:${sA.count} · B:${sB.count}`;
        }
        const tipParts = [];
        if (sA.count > 0) tipParts.push(`Run A (${runLabels[0]}):\n${sA.tooltip}`);
        if (sB.count > 0) tipParts.push(`Run B (${runLabels[1]}):\n${sB.tooltip}`);
        pill.title = tipParts.join("\n\n");
      } else if (primaryRun) {
        const s = summarizeRejectedRows(primaryRun.rejected);
        if (s.count === 0) {
          pill.classList.add("collapsed");
          pill.title = "";
          valEl.textContent = "0";
          return;
        }
        pill.classList.remove("collapsed");
        valEl.textContent = `${s.count} ${s.count === 1 ? "row" : "rows"}`;
        pill.title = s.tooltip;
      }
    }

    function updateTopbarMetadata() {
      if (isComparison && runs.length >= 2) {
        const rA = runs[0];
        const rB = runs[1];
        const mA = runMetas[0] || {};
        const mB = runMetas[1] || {};
        const fairA = formatFairnessParams(mA, rA.dispatcher) || formatFairnessParams(mA, runLabels[0]);
        const fairB = formatFairnessParams(mB, rB.dispatcher) || formatFairnessParams(mB, runLabels[1]);
        const bankA = inferBankingMode(rA, mA);
        const bankB = inferBankingMode(rB, mB);
        const dwellA = formatDwellConfig(rA.config);
        const dwellB = formatDwellConfig(rB.config);

        const hasSelector = allComparisonRuns.length >= 3;
        const metaRunAEl = document.getElementById("meta-run-a");
        const metaRunBEl = document.getElementById("meta-run-b");
        const selectA = document.getElementById("select-run-a");
        const selectB = document.getElementById("select-run-b");
        const btnSwap = document.getElementById("btn-swap-runs");

        setText("meta-run-a", runLabels[0]);
        setText("meta-run-b", runLabels[1]);
        const tipA = `${runLabels[0]} · ${formatDispatcherDisplay(rA, mA)} · idle: ${rA.idlePolicy} · banking: ${bankA} · dwell: ${dwellA}`;
        const tipB = `${runLabels[1]} · ${formatDispatcherDisplay(rB, mB)} · idle: ${rB.idlePolicy} · banking: ${bankB} · dwell: ${dwellB}`;
        if (metaRunAEl) {
          metaRunAEl.title = tipA;
          metaRunAEl.classList.toggle("collapsed", hasSelector);
        }
        if (metaRunBEl) {
          metaRunBEl.title = tipB;
          metaRunBEl.classList.toggle("collapsed", hasSelector);
        }
        if (selectA && selectB) {
          selectA.textContent = "";
          selectB.textContent = "";
          for (let i = 0; i < allComparisonRuns.length; i++) {
            const entry = allComparisonRuns[i];
            const optA = document.createElement("option");
            optA.value = entry.id;
            optA.textContent = entry.label;
            selectA.appendChild(optA);
            const optB = document.createElement("option");
            optB.value = entry.id;
            optB.textContent = entry.label;
            selectB.appendChild(optB);
          }
          selectA.value = activePairIds[0] || "";
          selectB.value = activePairIds[1] || "";
          selectA.title = tipA;
          selectB.title = tipB;
          selectA.classList.toggle("collapsed", !hasSelector);
          selectB.classList.toggle("collapsed", !hasSelector);
        }
        if (btnSwap) {
          btnSwap.classList.toggle("collapsed", allComparisonRuns.length < 2);
        }

        const fairPill = document.getElementById("meta-fairness-pill");
        const fairVal = document.getElementById("meta-fairness");
        if (fairPill && fairVal) {
          if (fairA || fairB) {
            fairPill.classList.remove("collapsed");
            if (fairA && fairB && fairA === fairB) {
              fairVal.textContent = fairA;
            } else if (fairA && fairB) {
              fairVal.textContent = `A:${fairA} · B:${fairB}`;
            } else if (fairA) {
              fairVal.textContent = `A:${fairA}`;
            } else {
              fairVal.textContent = `B:${fairB}`;
            }
          } else {
            fairPill.classList.add("collapsed");
            fairVal.textContent = "";
          }
        }

        setText(
          "meta-idle",
          rA.idlePolicy === rB.idlePolicy ? rA.idlePolicy : `${rA.idlePolicy} vs ${rB.idlePolicy}`
        );
        setText("meta-banking", bankA === bankB ? bankA : `${bankA} vs ${bankB}`);
        const sameBuilding =
          rA.numFloors === rB.numFloors &&
          rA.numElevators === rB.numElevators &&
          rA.capacity === rB.capacity;
        setText(
          "meta-building",
          sameBuilding
            ? `${rA.numFloors}F · ${rA.numElevators} cars · cap ${rA.capacity}`
            : `${rA.numFloors}F/${rA.numElevators}c vs ${rB.numFloors}F/${rB.numElevators}c`
        );
        setText("meta-dwell", dwellA === dwellB ? dwellA : `${dwellA} vs ${dwellB}`);
      } else if (primaryRun) {
        const meta0 = runMetas[0] || {};
        setText("meta-dispatcher", formatDispatcherDisplay(primaryRun, meta0));
        setText("meta-idle", primaryRun.idlePolicy);
        setText("meta-banking", inferBankingMode(primaryRun, meta0));
        setText(
          "meta-building",
          `${primaryRun.numFloors}F · ${primaryRun.numElevators} cars · cap ${primaryRun.capacity}`
        );
        setText("meta-dwell", formatDwellConfig(primaryRun.config));
      }

      updateRejectedBadge();
    }

    function getLiveCounters() {
      if (!state.liveMode || runs.length === 0) return null;
      const extract = (r) => {
        const lm = r.liveMetrics || {};
        return {
          ticks: r.maxTick,
          totalRequested: lm.total_requested != null ? lm.total_requested : r._totalRequested || 0,
          totalDelivered: lm.total_delivered != null ? lm.total_delivered : r._totalDelivered || 0,
          throughputPer100: lm.throughput_per_100_ticks != null ? lm.throughput_per_100_ticks : 0,
          activeQueue: lm.active_waiting != null ? lm.active_waiting : 0,
          activeRiding: lm.active_riding != null ? lm.active_riding : 0,
          avgWait: lm.avg_wait != null ? lm.avg_wait : null,
          p95Wait: lm.p95_wait != null ? lm.p95_wait : null,
          maxWait: lm.max_wait != null ? lm.max_wait : null,
        };
      };
      if (isComparison && runs.length >= 2) {
        return { a: extract(runs[0]), b: extract(runs[1]) };
      }
      return extract(runs[0]);
    }

    function syncPerpetualBadge() {
      const badge = document.getElementById("perpetual-badge");
      const textEl = document.getElementById("perpetual-counter-text");
      if (!badge || !textEl) return;
      if (!state.liveMode) {
        badge.classList.add("collapsed");
        return;
      }
      badge.classList.remove("collapsed");
      const counters = getLiveCounters();
      if (!counters) {
        textEl.textContent = "LIVE";
        return;
      }
      if (isComparison && counters.a && counters.b) {
        const a = counters.a;
        const b = counters.b;
        textEl.textContent =
          `LIVE · t${maxTick} · Served ${a.totalDelivered}|${b.totalDelivered} · ` +
          `${a.throughputPer100.toFixed(1)}|${b.throughputPer100.toFixed(1)}/100t · Q ${a.activeQueue}|${b.activeQueue}`;
      } else {
        textEl.textContent =
          `LIVE · t${counters.ticks} · ${counters.totalDelivered} served · ` +
          `${counters.throughputPer100.toFixed(1)}/100t · Q ${counters.activeQueue}`;
      }
    }

    // ---- Bank / Run / Car Selection ----
    function clearHoveredPax() {
      state.hoveredPax = null;
      if (paxHoverTip) paxHoverTip.style.display = "none";
      if (renderer && renderer.domElement) renderer.domElement.style.cursor = "";
    }

    function syncFollowButton() {
      if (!btnFollowCar) return;
      btnFollowCar.classList.toggle("active", state.followCar);
      btnFollowCar.textContent = state.followCar ? "Following" : "Follow";
    }

    function focusComparisonRun(focusIdx, floorFocus = null) {
      if (!isComparison) return;
      state.focusedRun = focusIdx;
      state.followCar = false;
      syncFollowButton();
      for (const p of focusPillEls) {
        p.el.classList.toggle("active", p.focusIdx === focusIdx);
      }
      if (renderer && state.viewMode !== "dashboard") {
        state.pendingCameraReframe = false;
        state.pendingFloorFocus = null;
        frameCamera(state.isOrtho ? "front" : "iso", -1, floorFocus, false, null, focusIdx);
      } else if (renderer) {
        state.pendingCameraReframe = true;
        state.pendingFloorFocus = floorFocus;
      }
    }

    function selectBank(bankId, shouldFrame = true) {
      if (isComparison || !primaryRun) return;
      state.isolatedBank = bankId;
      state.followCar = false;

      if (
        state.selectedCar >= 0 &&
        bankId >= 0 &&
        primaryRun.shafts[state.selectedCar] &&
        primaryRun.shafts[state.selectedCar].bank_id !== bankId
      ) {
        state.selectedRun = -1;
        state.selectedCar = -1;
        for (let i = 0; i < primaryRun.numElevators; i++) {
          if (carChipEls[i]) carChipEls[i].chip.classList.remove("selected");
          if (rosterCells[i]) rosterCells[i].row.classList.remove("selected");
        }
        if (selCarPill) selCarPill.classList.remove("visible");
        if (selCarStops) {
          selCarStops.textContent = "";
          selCarStops.classList.add("collapsed");
        }
        for (const bldg of buildings) bldg.selRing.visible = false;
      }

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
      if (buildings[0]) buildings[0].invalidateGeometry();
      if (shouldFrame && renderer) {
        if (state.viewMode !== "dashboard") {
          state.pendingCameraReframe = false;
          state.pendingFloorFocus = null;
          frameCamera(state.isOrtho ? "front" : "iso", bankId);
        } else {
          state.pendingCameraReframe = true;
          state.pendingFloorFocus = null;
        }
      }
      if (analyticsCtrl) {
        analyticsCtrl.update(state.currentTick, {
          viewMode: state.viewMode,
          activeBank: state.isolatedBank,
          selectedCar: state.selectedCar,
          force: true,
        });
      }
    }

    function selectCar(runIdx, eid, focusBank = false) {
      if (eid < 0 || runIdx < 0 || !runs[runIdx]) {
        state.selectedRun = -1;
        state.selectedCar = -1;
      } else {
        state.selectedRun = runIdx;
        state.selectedCar = eid;
      }

      if (!isComparison && primaryRun) {
        for (let i = 0; i < primaryRun.numElevators; i++) {
          if (carChipEls[i]) carChipEls[i].chip.classList.toggle("selected", i === state.selectedCar);
          if (rosterCells[i]) rosterCells[i].row.classList.toggle("selected", i === state.selectedCar);
        }
      }

      if (state.selectedCar >= 0) {
        if (selCarPill) {
          selCarPill.classList.add("visible");
          if (isComparison) {
            selCarPill.style.borderColor = state.selectedRun === 0 ? EA.RUN_A_HEX : EA.RUN_B_HEX;
          } else {
            selCarPill.style.borderColor = "";
          }
        }
        if (!isComparison && focusBank && primaryRun && primaryRun.numBanks > 1) {
          const bId = primaryRun.shafts[state.selectedCar].bank_id;
          if (state.isolatedBank !== bId) selectBank(bId);
        }
      } else {
        if (selCarPill) selCarPill.classList.remove("visible");
        if (selCarStops) {
          selCarStops.textContent = "";
          selCarStops.classList.add("collapsed");
        }
        state.followCar = false;
        syncFollowButton();
        for (const bldg of buildings) bldg.selRing.visible = false;
      }

      if (analyticsCtrl) {
        if (isComparison) {
          analyticsCtrl.update(state.currentTick, {
            viewMode: state.viewMode,
            selectedRun: state.selectedRun,
            selectedCar: state.selectedCar,
            force: true,
          });
        } else {
          analyticsCtrl.update(state.currentTick, {
            viewMode: state.viewMode,
            activeBank: state.isolatedBank,
            selectedCar: state.selectedCar,
            force: true,
          });
        }
      }
    }

    if (btnFollowCar) {
      btnFollowCar.addEventListener("click", () => {
        if (state.selectedCar < 0) return;
        state.followCar = !state.followCar;
        state.cameraFly = null;
        syncFollowButton();
      });
    }
    if (btnClearCar) {
      btnClearCar.addEventListener("click", () => selectCar(-1, -1));
    }

    // Raycast click & hover on instanced elevator cars and 3D passengers (reads current `buildings` dynamically)
    const raycaster = new THREE.Raycaster();
    const pointer = new THREE.Vector2();
    let downXY = null;
    let isPointerDown = false;
    let lastPaxHoverMs = 0;

    function refreshPickBounds(meshes) {
      for (let i = 0; i < meshes.length; i++) {
        const mesh = meshes[i];
        mesh.boundingSphere = null;
        mesh.boundingBox = null;
        if (mesh.count > 0 && typeof mesh.computeBoundingSphere === "function") {
          mesh.computeBoundingSphere();
        }
      }
    }

    function getCurrentPickSets() {
      const carPickMeshes = buildings.map((b) => b.carBodyMesh);
      const paxPickMeshes = [];
      const meshToPaxRun = new Map();
      for (let rIdx = 0; rIdx < buildings.length; rIdx++) {
        paxPickMeshes.push(buildings[rIdx].paxBodyMesh, buildings[rIdx].paxHeadMesh);
        meshToPaxRun.set(buildings[rIdx].paxBodyMesh, rIdx);
        meshToPaxRun.set(buildings[rIdx].paxHeadMesh, rIdx);
      }
      return { carPickMeshes, paxPickMeshes, meshToPaxRun };
    }

    if (renderer) {
      renderer.domElement.addEventListener("pointerdown", (ev) => {
        isPointerDown = true;
        downXY = [ev.clientX, ev.clientY];
        clearHoveredPax();
      });

      renderer.domElement.addEventListener("pointermove", (ev) => {
        if (isPointerDown || state.viewMode === "dashboard" || !buildings.length) {
          clearHoveredPax();
          return;
        }
        const now = performance.now();
        if (now - lastPaxHoverMs < 28) return;
        lastPaxHoverMs = now;

        const { paxPickMeshes, meshToPaxRun } = getCurrentPickSets();
        const activePaxMeshes = [];
        for (let i = 0; i < paxPickMeshes.length; i++) {
          if (paxPickMeshes[i].count > 0) activePaxMeshes.push(paxPickMeshes[i]);
        }
        if (activePaxMeshes.length === 0) {
          clearHoveredPax();
          return;
        }

        const rect = renderer.domElement.getBoundingClientRect();
        if (rect.width <= 0 || rect.height <= 0) return;
        pointer.x = ((ev.clientX - rect.left) / rect.width) * 2 - 1;
        pointer.y = -((ev.clientY - rect.top) / rect.height) * 2 + 1;
        raycaster.setFromCamera(pointer, activeCam);
        refreshPickBounds(activePaxMeshes);
        const hits = raycaster.intersectObjects(activePaxMeshes, false);

        if (hits.length > 0 && hits[0].instanceId != null) {
          const hitRunIdx = meshToPaxRun.get(hits[0].object);
          const ref = hitRunIdx != null && buildings[hitRunIdx]
            ? buildings[hitRunIdx].getPaxRef(hits[0].instanceId)
            : null;
          if (ref && ref.passenger) {
            const p = ref.passenger;
            const run = runs[hitRunIdx];
            const clampedU = Math.max(run.tickOffset || 0, Math.min(run.maxTick, state.currentTick));
            state.hoveredPax = {
              runIdx: hitRunIdx,
              passenger: p,
              status: ref.status,
              instanceId: hits[0].instanceId,
            };
            renderer.domElement.style.cursor = "pointer";
            if (paxHoverTip) {
              const prefix = isComparison ? (hitRunIdx === 0 ? "A · " : "B · ") : "";
              const arrow = p.dest > p.source ? "↑" : p.dest < p.source ? "↓" : "•";
              let line;
              if (ref.status === "riding") {
                line = `${prefix}${p.id} · Riding E${p.elevatorId} · F${p.source} → F${p.dest} (${arrow})`;
              } else if (ref.status === "alighting") {
                line = `${prefix}${p.id} · Arrived F${p.dest} via E${p.elevatorId}`;
              } else {
                const waitT = Math.round(Math.max(0, clampedU - p.reqTick));
                line = `${prefix}${p.id} · F${p.source} → F${p.dest} (${arrow}) · Car E${p.elevatorId} · Wait ${waitT}t`;
              }
              paxHoverTip.textContent = line;
              paxHoverTip.style.display = "block";
              const tipW = paxHoverTip.offsetWidth || 220;
              const tipH = paxHoverTip.offsetHeight || 28;
              const left = Math.min(window.innerWidth - tipW - 10, ev.clientX + 14);
              const top = Math.max(8, Math.min(window.innerHeight - tipH - 10, ev.clientY - 12));
              paxHoverTip.style.left = `${left}px`;
              paxHoverTip.style.top = `${top}px`;
            }
            return;
          }
        }
        clearHoveredPax();
      });

      renderer.domElement.addEventListener("pointerleave", () => {
        isPointerDown = false;
        clearHoveredPax();
      });

      renderer.domElement.addEventListener("pointerup", (ev) => {
        isPointerDown = false;
        if (!downXY || !buildings.length) return;
        const dragDist = Math.hypot(ev.clientX - downXY[0], ev.clientY - downXY[1]);
        downXY = null;
        if (dragDist > 5) return;
        const rect = renderer.domElement.getBoundingClientRect();
        if (rect.width <= 0 || rect.height <= 0) return;
        pointer.x = ((ev.clientX - rect.left) / rect.width) * 2 - 1;
        pointer.y = -((ev.clientY - rect.top) / rect.height) * 2 + 1;
        raycaster.setFromCamera(pointer, activeCam);

        const { carPickMeshes, paxPickMeshes, meshToPaxRun } = getCurrentPickSets();
        const activePickMeshes = carPickMeshes.slice();
        for (let i = 0; i < paxPickMeshes.length; i++) {
          if (paxPickMeshes[i].count > 0) activePickMeshes.push(paxPickMeshes[i]);
        }
        refreshPickBounds(activePickMeshes);
        const hits = raycaster.intersectObjects(activePickMeshes, false);
        if (hits.length > 0 && hits[0].instanceId != null) {
          const hitObj = hits[0].object;
          const hitCarRun = carPickMeshes.indexOf(hitObj);
          if (hitCarRun >= 0) {
            selectCar(hitCarRun, hits[0].instanceId, false);
            return;
          }
          const hitPaxRun = meshToPaxRun.get(hitObj);
          if (hitPaxRun != null && buildings[hitPaxRun]) {
            const ref = buildings[hitPaxRun].getPaxRef(hits[0].instanceId);
            if (ref && ref.passenger) {
              selectCar(hitPaxRun, ref.passenger.elevatorId, false);
            }
          }
        }
      });
    }

    // ---- Topbar Mode Controls & 3-Mode View Switcher ----
    function getModeTagLabels() {
      if (state.liveMode) {
        return isComparison
          ? { "3d": "Live Compare · 3D", split: "Live Compare", dashboard: "Live Compare · 2D" }
          : { "3d": "Live Feed · 3D", split: "Live Feed", dashboard: "Live Feed · 2D" };
      }
      return isComparison
        ? { "3d": "Compare · 3D", split: "Compare · Split", dashboard: "Compare · 2D" }
        : { "3d": "3D Replay", split: "Split View", dashboard: "2D Dashboard" };
    }

    function syncViewToggleUI() {
      if (btnDestMode) {
        btnDestMode.textContent = DEST_MODE_LABELS[state.destMode] || "Dest: Auto";
        btnDestMode.classList.toggle(
          "active",
          state.destMode === "all" || state.destMode === "focus"
        );
      }
      if (btnToggleOrtho) {
        btnToggleOrtho.textContent = state.isOrtho ? "View: Flat Ortho" : "View: 3D Persp";
        btnToggleOrtho.classList.toggle("active", state.isOrtho);
      }
      if (btnMorph) {
        btnMorph.classList.toggle("collapsed", !canMorph);
        btnMorph.textContent =
          state.targetMorph < 0.5 ? "Morph → 3D Core (M)" : "Morph → Flat Wall (M)";
      }
      if (btnCutaway) {
        btnCutaway.classList.toggle(
          "collapsed",
          isComparison || !primaryRun || primaryRun.numBanks <= 1
        );
        btnCutaway.textContent = state.cutawayMode ? "Isolate: Cutaway" : "Isolate: Ghost Dim";
        btnCutaway.classList.toggle("active", state.cutawayMode);
      }
      if (btnToggleControls && appEl) {
        btnToggleControls.classList.toggle("active", appEl.classList.contains("sidebar-open"));
      }
      for (let i = 0; i < viewTabBtns.length; i++) {
        const btn = viewTabBtns[i];
        const active = btn.dataset.viewMode === state.viewMode;
        btn.classList.toggle("active", active);
        btn.setAttribute("aria-selected", active ? "true" : "false");
        if (!renderer && btn.dataset.viewMode !== "dashboard") {
          btn.disabled = true;
          btn.title = "WebGL unavailable";
        }
      }
      if (brandModeTag) {
        const labels = getModeTagLabels();
        brandModeTag.textContent = labels[state.viewMode] || labels.split;
      }
    }

    function cycleDestMode() {
      const idx = DEST_MODES.indexOf(state.destMode);
      state.destMode = DEST_MODES[(idx + 1) % DEST_MODES.length];
      syncViewToggleUI();
    }

    if (btnDestMode) btnDestMode.addEventListener("click", cycleDestMode);

    if (btnToggleControls && appEl) {
      btnToggleControls.addEventListener("click", () => {
        if (state.viewMode !== "split") return;
        appEl.classList.toggle("sidebar-open");
        syncViewToggleUI();
      });
    }

    if (btnMorph) {
      btnMorph.addEventListener("click", () => {
        if (!canMorph) return;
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
        for (const bldg of buildings) bldg.invalidateGeometry();
      });
    }

    function findBestHotspot() {
      let best = null;
      for (let rIdx = 0; rIdx < buildings.length; rIdx++) {
        const hot = buildings[rIdx].findHotspotQueue();
        if (hot && (!best || hot.score > best.score)) {
          best = { runIdx: rIdx, bankId: hot.bankId, floor: hot.floor, score: hot.score };
        }
      }
      return best;
    }

    function jumpToHotspot() {
      const hot = findBestHotspot();
      if (!hot) {
        frameCamera("lobby");
        return;
      }
      if (isComparison) {
        focusComparisonRun(hot.runIdx, hot.floor);
      } else {
        if (primaryRun && primaryRun.numBanks > 1 && state.isolatedBank !== hot.bankId) {
          selectBank(hot.bankId, false);
        }
        frameCamera(state.isOrtho ? "front" : "iso", hot.bankId, hot.floor);
      }
    }

    function bindModeButtons() {
      const btnCamIso = document.getElementById("btn-cam-iso");
      const btnCamFront = document.getElementById("btn-cam-front");
      const btnCamFocusA = document.getElementById("btn-cam-focus-a");
      const btnCamFocusB = document.getElementById("btn-cam-focus-b");
      const btnCamLobby = document.getElementById("btn-cam-lobby");
      const btnCamMid = document.getElementById("btn-cam-mid");
      const btnCamSky = document.getElementById("btn-cam-sky");
      const btnCamTop = document.getElementById("btn-cam-top");
      const btnCamCorridor = document.getElementById("btn-cam-corridor");
      const btnCamHotspot = document.getElementById("btn-cam-hotspot");

      if (btnCamMid) btnCamMid.classList.toggle("collapsed", maxFloors < 10);
      if (btnCamSky) btnCamSky.classList.toggle("collapsed", maxFloors < 10);

      addModeListener(btnCamIso, "click", () => {
        if (isComparison) focusComparisonRun(-1);
        else frameCamera(state.isOrtho ? "front" : "iso");
      });
      addModeListener(btnCamFront, "click", () => frameCamera("front"));
      addModeListener(btnCamFocusA, "click", () => focusComparisonRun(0));
      addModeListener(btnCamFocusB, "click", () => focusComparisonRun(1));
      addModeListener(btnCamLobby, "click", () => frameCamera("lobby"));
      addModeListener(btnCamMid, "click", () => frameCamera("mid"));
      addModeListener(btnCamSky, "click", () => frameCamera("sky"));
      addModeListener(btnCamTop, "click", () => frameCamera("top"));
      addModeListener(btnCamCorridor, "click", () => {
        frameCamera("corridor", state.isolatedBank, null, false, false);
      });
      addModeListener(btnCamHotspot, "click", jumpToHotspot);

      if (isComparison) {
        const selectA = document.getElementById("select-run-a");
        const selectB = document.getElementById("select-run-b");
        const btnSwap = document.getElementById("btn-swap-runs");
        addModeListener(selectA, "change", () => {
          if (selectA && selectA.value) {
            setComparisonPair(selectA.value, activePairIds[1]);
          }
        });
        addModeListener(selectB, "change", () => {
          if (selectB && selectB.value) {
            setComparisonPair(activePairIds[0], selectB.value);
          }
        });
        addModeListener(btnSwap, "click", () => {
          swapComparisonPair();
        });
      }
    }

    function renderCustomPins() {
      if (!customPinsEl) return;
      customPinsEl.textContent = "";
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
          if (isComparison) {
            state.focusedRun = pin.focusedRun;
            for (const p of focusPillEls) {
              p.el.classList.toggle("active", p.focusIdx === state.focusedRun);
            }
          } else if (pin.isolatedBank !== state.isolatedBank) {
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

    if (btnAddPin) {
      btnAddPin.addEventListener("click", () => {
        const approxFloor = Math.max(
          1,
          Math.min(maxFloors, Math.round(controls.target.y / primaryFloorHeight) + 1)
        );
        const tag = isComparison
          ? state.focusedRun === 0
            ? "A "
            : state.focusedRun === 1
            ? "B "
            : ""
          : state.isolatedBank >= 0 && primaryRun && primaryRun.banks[state.isolatedBank]
          ? `${primaryRun.banks[state.isolatedBank].short} `
          : "";
        const label = `P${state.nextPinNum} · ${tag}F${approxFloor}`;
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
          focusedRun: state.focusedRun,
        });
        renderCustomPins();
      });
    }

    // ---- Left Floor Heatmap Rail ----
    function drawFloorRail() {
      if (!floorHeatCanvas || floorHeatCanvas.offsetParent === null || !buildings.length) return;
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

      const rowH = h / maxFloors;
      const labelEvery = maxFloors <= 12 ? 1 : maxFloors <= 30 ? 5 : 10;

      if (isComparison && buildings.length >= 2) {
        const bA = buildings[0];
        const bB = buildings[1];
        const colLeft = 16;
        const availW = Math.max(10, w - colLeft - 2);
        const halfW = (availW - 2) * 0.5;
        const qNorm = Math.max(
          4,
          Math.min(
            20,
            Math.ceil(
              Math.max(runs[0].passengers.length, runs[1].passengers.length) /
                Math.max(8, maxFloors)
            )
          )
        );

        ctx.fillStyle = "rgba(148, 163, 184, 0.2)";
        ctx.fillRect(colLeft + halfW + 0.5, 0, 1, h);

        for (let f = 1; f <= maxFloors; f++) {
          const y = h - f * rowH;
          const cntA = f <= runs[0].numFloors ? bA.floorWaitCount[f - 1] : 0;
          const cntB = f <= runs[1].numFloors ? bB.floorWaitCount[f - 1] : 0;

          if (cntA > 0) {
            const barW = Math.max(3, Math.min(halfW, (cntA / qNorm) * halfW));
            ctx.fillStyle = EA.RUN_A_HEX;
            ctx.fillRect(colLeft, y + 0.5, barW, Math.max(1.5, rowH - 1));
          }
          if (cntB > 0) {
            const barW = Math.max(3, Math.min(halfW, (cntB / qNorm) * halfW));
            ctx.fillStyle = EA.RUN_B_HEX;
            ctx.fillRect(colLeft + halfW + 2, y + 0.5, barW, Math.max(1.5, rowH - 1));
          }
          if (cntA === 0 && cntB === 0 && (f === 1 || f % labelEvery === 0)) {
            ctx.fillStyle = "rgba(148, 163, 184, 0.14)";
            ctx.fillRect(colLeft, y + rowH * 0.5, availW, 1);
          }

          if (f === 1 || f === maxFloors || f % labelEvery === 0) {
            ctx.fillStyle = f === 1 ? "#fbbf24" : "#64748b";
            ctx.font = "600 8px ui-monospace, monospace";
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
      } else {
        const bldg = buildings[0];
        const queueNorm = Math.max(
          4,
          Math.min(20, Math.ceil(primaryRun.passengers.length / Math.max(8, maxFloors)))
        );

        for (let f = 1; f <= maxFloors; f++) {
          const y = h - f * rowH;
          const cnt = bldg.floorWaitCount[f - 1];
          const maxW = bldg.floorMaxWait[f - 1];
          if (cnt > 0) {
            const barW = Math.max(4, Math.min(w - 19, (cnt / queueNorm) * (w - 19)));
            const urg = Math.min(1, maxW / bldg.waitUrgencyScale);
            sampleUrgencyColor(urg, railScratchCol);
            ctx.fillStyle = `#${railScratchCol.getHexString()}`;
            ctx.fillRect(17, y + 0.5, barW, Math.max(1.5, rowH - 1));
          } else if (f === 1 || f % labelEvery === 0) {
            ctx.fillStyle = "rgba(148, 163, 184, 0.14)";
            ctx.fillRect(17, y + rowH * 0.5, w - 19, 1);
          }

          if (f === 1 || f === maxFloors || f % labelEvery === 0) {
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
      }
      ctx.restore();
    }

    if (floorHeatCanvas) {
      const floorFromClientY = (clientY) => {
        const rect = floorHeatCanvas.getBoundingClientRect();
        const frac = 1 - (clientY - rect.top) / Math.max(1, rect.height);
        return Math.max(1, Math.min(maxFloors, Math.floor(frac * maxFloors) + 1));
      };
      floorHeatCanvas.addEventListener("mousemove", (ev) => {
        if (!buildings.length) return;
        hoveredFloor = floorFromClientY(ev.clientY);
        if (floorHoverTip) {
          if (isComparison && buildings.length >= 2) {
            const cA = hoveredFloor <= runs[0].numFloors ? buildings[0].floorWaitCount[hoveredFloor - 1] : 0;
            const cB = hoveredFloor <= runs[1].numFloors ? buildings[1].floorWaitCount[hoveredFloor - 1] : 0;
            floorHoverTip.textContent = `F${hoveredFloor}\nA:${cA} B:${cB}`;
          } else {
            const cnt = buildings[0].floorWaitCount[hoveredFloor - 1];
            const mw = buildings[0].floorMaxWait[hoveredFloor - 1];
            floorHoverTip.textContent = `F${hoveredFloor}\nQ:${cnt}${cnt ? " " + Math.round(mw) + "t" : ""}`;
          }
        }
        drawFloorRail();
      });
      floorHeatCanvas.addEventListener("mouseleave", () => {
        hoveredFloor = -1;
        if (floorHoverTip) floorHoverTip.textContent = "Click\nfloor";
        drawFloorRail();
      });
      floorHeatCanvas.addEventListener("click", (ev) => {
        const clickedFloor = floorFromClientY(ev.clientY);
        hoveredFloor = clickedFloor;
        frameCamera(state.isOrtho ? "front" : "iso", state.isolatedBank, clickedFloor);
      });
    }

    // ---- Playback Controls ----
    function syncPlayButton() {
      if (btnPlay) btnPlay.textContent = state.playing ? "Pause" : "Play";
    }

    function syncScrubberBounds() {
      if (!scrubber) return;
      scrubber.min = String(windowStartTick);
      scrubber.max = String(maxTick);
      scrubber.step = "0.05";
      scrubber.value = state.currentTick.toFixed(2);
      const disabled = maxTick <= windowStartTick;
      scrubber.disabled = disabled;
      if (btnPlay) btnPlay.disabled = state.liveMode ? false : disabled;
      if (btnStepBack) btnStepBack.disabled = disabled;
      if (btnStepFwd) btnStepFwd.disabled = disabled;
    }

    function setTick(u) {
      state.currentTick = Math.max(windowStartTick, Math.min(maxTick, u));
      if (scrubber) scrubber.value = state.currentTick.toFixed(2);
    }

    if (btnPlay) {
      btnPlay.addEventListener("click", () => {
        if (!state.liveMode && maxTick === 0) return;
        if (!state.liveMode && !state.playing && state.currentTick >= maxTick - 1e-4) {
          setTick(windowStartTick);
        }
        state.playing = !state.playing;
        syncPlayButton();
      });
    }

    if (btnStepBack) {
      btnStepBack.addEventListener("click", () => {
        state.playing = false;
        syncPlayButton();
        setTick(Math.max(windowStartTick, Math.floor(state.currentTick - 1e-4)));
      });
    }

    if (btnStepFwd) {
      btnStepFwd.addEventListener("click", () => {
        state.playing = false;
        syncPlayButton();
        setTick(Math.min(maxTick, Math.floor(state.currentTick) + 1));
      });
    }

    if (scrubber) {
      scrubber.addEventListener("input", () => {
        state.playing = false;
        syncPlayButton();
        state.currentTick = Math.max(
          windowStartTick,
          Math.min(maxTick, parseFloat(scrubber.value) || windowStartTick)
        );
      });
    }

    if (speedSelect) {
      speedSelect.addEventListener("change", () => {
        const val = parseFloat(speedSelect.value);
        if (Number.isFinite(val) && val > 0) {
          state.speed = val;
        }
      });
    }

    if (btnToggleLegend && legendBody) {
      btnToggleLegend.addEventListener("click", () => {
        const collapsed = legendBody.classList.toggle("collapsed");
        btnToggleLegend.textContent = collapsed ? "Show" : "Hide";
      });
    }

    // ---- Analytics Controller + 3-Mode View Switcher ----
    function updateAnalyticsNow(force = false) {
      if (!analyticsCtrl) return;
      if (isComparison) {
        analyticsCtrl.update(state.currentTick, {
          viewMode: state.viewMode,
          selectedRun: state.selectedRun,
          selectedCar: state.selectedCar,
          force,
        });
      } else {
        analyticsCtrl.update(state.currentTick, {
          viewMode: state.viewMode,
          activeBank: state.isolatedBank,
          selectedCar: state.selectedCar,
          force,
        });
      }
    }

    function handleViewportResize(refitOrtho = false) {
      if (state.viewMode !== "dashboard" && renderer && viewport) {
        const w = Math.max(1, viewport.clientWidth);
        const h = Math.max(1, viewport.clientHeight);
        renderer.setSize(w, h);
        const asp = w / h;
        perspCam.aspect = asp;
        perspCam.updateProjectionMatrix();

        if (state.isOrtho) {
          if (refitOrtho) {
            frameCamera("front", state.isolatedBank, null, true, true);
          } else {
            const fitPose = computeCameraPose(
              "front",
              state.isolatedBank,
              null,
              state.targetMorph,
              true
            );
            const hh = fitPose.orthoHalfH;
            orthoCam.left = -hh * asp;
            orthoCam.right = hh * asp;
            orthoCam.top = hh;
            orthoCam.bottom = -hh;
            orthoCam.updateProjectionMatrix();
          }
        } else {
          const halfH = orthoCam.top;
          orthoCam.left = -halfH * asp;
          orthoCam.right = halfH * asp;
          orthoCam.updateProjectionMatrix();
        }
        drawFloorRail();
      }
      if (analyticsCtrl && state.viewMode !== "3d") {
        if (isComparison) {
          analyticsCtrl.resize(state.viewMode, state.selectedRun, state.selectedCar);
        } else {
          analyticsCtrl.resize(state.viewMode, state.isolatedBank, state.selectedCar);
        }
      }
    }

    function setViewMode(mode) {
      if (mode !== "3d" && mode !== "split" && mode !== "dashboard") return;
      if (!renderer && mode !== "dashboard") return;
      const prevMode = state.viewMode;
      state.viewMode = mode;
      if (appEl) {
        appEl.dataset.viewMode = mode;
        if (mode !== "split") {
          appEl.classList.remove("sidebar-open");
        }
      }
      if (mode === "dashboard") {
        clearHoveredPax();
      }
      syncViewToggleUI();

      if (mode === "dashboard") {
        if (analyticsCtrl) {
          if (isComparison) {
            analyticsCtrl.resize("dashboard", state.selectedRun, state.selectedCar);
          } else {
            analyticsCtrl.resize("dashboard", state.isolatedBank, state.selectedCar);
          }
          if (typeof requestAnimationFrame === "function") {
            requestAnimationFrame(() => {
              if (state.viewMode === "dashboard" && analyticsCtrl) {
                if (isComparison) {
                  analyticsCtrl.resize("dashboard", state.selectedRun, state.selectedCar);
                } else {
                  analyticsCtrl.resize("dashboard", state.isolatedBank, state.selectedCar);
                }
              }
            });
          }
        }
      } else {
        const cameFromOtherWidth = prevMode !== mode;
        const hadPendingReframe = state.pendingCameraReframe;
        const savedFloorFocus = state.pendingFloorFocus;
        handleViewportResize(cameFromOtherWidth);
        if (hadPendingReframe && renderer) {
          state.pendingCameraReframe = false;
          state.pendingFloorFocus = null;
          frameCamera(
            state.isOrtho ? "front" : "iso",
            state.isolatedBank,
            savedFloorFocus,
            true,
            null,
            state.focusedRun
          );
        }
        if (renderer && buildings.length) {
          state.lastUiTick = -1;
          updateSceneAtTick(state.currentTick, performance.now());
          controls.update();
          renderer.render(scene, activeCam);
        }
        if (typeof requestAnimationFrame === "function") {
          requestAnimationFrame(() => {
            if (state.viewMode === mode) {
              handleViewportResize(cameFromOtherWidth);
              if (hadPendingReframe && renderer) {
                frameCamera(
                  state.isOrtho ? "front" : "iso",
                  state.isolatedBank,
                  savedFloorFocus,
                  true,
                  null,
                  state.focusedRun
                );
              }
            }
          });
        }
      }
    }

    for (let i = 0; i < viewTabBtns.length; i++) {
      viewTabBtns[i].addEventListener("click", () => {
        setViewMode(viewTabBtns[i].dataset.viewMode);
      });
    }

    window.addEventListener("keydown", (ev) => {
      if (
        ev.target &&
        (ev.target.tagName === "INPUT" ||
          ev.target.tagName === "SELECT" ||
          ev.target.tagName === "TEXTAREA" ||
          ev.target.isContentEditable)
      ) {
        return;
      }
      if (ev.metaKey || ev.ctrlKey || ev.altKey) {
        return;
      }
      if (ev.key === "1") {
        ev.preventDefault();
        setViewMode("3d");
      } else if (ev.key === "2") {
        ev.preventDefault();
        setViewMode("split");
      } else if (ev.key === "3") {
        ev.preventDefault();
        setViewMode("dashboard");
      } else if (ev.code === "Space") {
        if (
          typeof Element !== "undefined" &&
          ev.target instanceof Element &&
          ev.target.closest("button, [role='button'], [role='tab'], a, summary")
        ) {
          return;
        }
        ev.preventDefault();
        if (btnPlay) btnPlay.click();
      } else if (ev.code === "ArrowLeft") {
        ev.preventDefault();
        if (btnStepBack) btnStepBack.click();
      } else if (ev.code === "ArrowRight") {
        ev.preventDefault();
        if (btnStepFwd) btnStepFwd.click();
      } else if (ev.code === "Home") {
        state.playing = false;
        syncPlayButton();
        setTick(windowStartTick);
      } else if (ev.code === "End") {
        state.playing = false;
        syncPlayButton();
        setTick(maxTick);
      } else if ((ev.key === "d" || ev.key === "D") && state.viewMode !== "dashboard") {
        cycleDestMode();
      } else if (
        (ev.key === "m" || ev.key === "M") &&
        canMorph &&
        btnMorph &&
        state.viewMode !== "dashboard"
      ) {
        btnMorph.click();
      } else if ((ev.key === "h" || ev.key === "H") && state.viewMode !== "dashboard") {
        jumpToHotspot();
      } else if ((ev.key === "r" || ev.key === "R") && state.viewMode !== "dashboard") {
        if (isComparison) focusComparisonRun(-1);
        else frameCamera(state.isOrtho ? "front" : "iso");
      } else if (isComparison && (ev.key === "a" || ev.key === "A") && state.viewMode !== "dashboard") {
        focusComparisonRun(0);
      } else if (isComparison && (ev.key === "b" || ev.key === "B") && state.viewMode !== "dashboard") {
        focusComparisonRun(1);
      } else if (ev.key === "Escape") {
        if (appEl && appEl.classList.contains("sidebar-open")) {
          appEl.classList.remove("sidebar-open");
          syncViewToggleUI();
        }
        if (isComparison && state.focusedRun >= 0) focusComparisonRun(-1);
        if (!isComparison && state.isolatedBank >= 0) selectBank(-1);
        if (state.selectedCar >= 0) selectCar(-1, -1);
      }
    });

    window.addEventListener("resize", () => handleViewportResize(false));
    let vpObserver = null;
    if (typeof ResizeObserver !== "undefined" && viewport) {
      let lastVpW = viewport.clientWidth;
      let lastVpH = viewport.clientHeight;
      vpObserver = new ResizeObserver(() => {
        if (state.viewMode === "dashboard") return;
        const w = viewport.clientWidth;
        const h = viewport.clientHeight;
        if (w > 0 && h > 0 && (Math.abs(w - lastVpW) > 1 || Math.abs(h - lastVpH) > 1)) {
          lastVpW = w;
          lastVpH = h;
          handleViewportResize(false);
        }
      });
      vpObserver.observe(viewport);
    }

    // ---- Build Dynamic Sidebar & Top Bank/Focus Pills ----
    function rebuildSessionUiChrome() {
      const topPillsEl = document.getElementById("bank-pills");
      const bankListEl = document.getElementById("bank-list");
      const rosterEl = document.getElementById("car-roster");
      const rosterTitle = document.getElementById("roster-title");
      const rosterHint = document.getElementById("roster-hint");
      const cmpSidebarRunsEl = document.getElementById("cmp-sidebar-runs");

      if (topPillsEl) {
        topPillsEl.textContent = "";
        topPillsEl.classList.remove("empty");
      }
      if (bankListEl) {
        bankListEl.textContent = "";
        bankListEl.classList.remove("collapsed");
      }
      if (rosterEl) {
        rosterEl.textContent = "";
        rosterEl.classList.remove("collapsed");
      }
      if (cmpSidebarRunsEl) cmpSidebarRunsEl.textContent = "";

      bankPillEls = [];
      bankCardEls = [];
      carChipEls = isComparison ? [] : new Array(primaryRun.numElevators);
      rosterCells = isComparison ? [] : new Array(primaryRun.numElevators);
      focusPillEls = [];
      cmpRunCards = [];

      if (isComparison) {
        const addFocusPill = (label, color, focusIdx) => {
          const btn = document.createElement("button");
          btn.type = "button";
          btn.className = "bank-pill" + (focusIdx === state.focusedRun ? " active" : "");
          if (color) {
            const dot = document.createElement("span");
            dot.className = "bank-dot";
            dot.style.background = color;
            btn.appendChild(dot);
          }
          btn.appendChild(document.createTextNode(label));
          addModeListener(btn, "click", () => focusComparisonRun(focusIdx));
          if (topPillsEl) topPillsEl.appendChild(btn);
          focusPillEls.push({ focusIdx, el: btn });
        };
        addFocusPill("Both Runs", null, -1);
        addFocusPill("Focus A", EA.RUN_A_HEX, 0);
        addFocusPill("Focus B", EA.RUN_B_HEX, 1);

        if (cmpSidebarRunsEl) {
          for (let rIdx = 0; rIdx < 2; rIdx++) {
            const r = runs[rIdx];
            const card = document.createElement("div");
            card.className = `cmp-run-card ${rIdx === 0 ? "run-a" : "run-b"}`;

            const head = document.createElement("div");
            head.className = "cmp-run-card-head";
            const nameEl = document.createElement("span");
            nameEl.className = "cmp-run-card-name";
            nameEl.textContent = `${rIdx === 0 ? "A" : "B"} · ${runLabels[rIdx]}`;
            nameEl.title = runLabels[rIdx];
            const doneBadge = document.createElement("span");
            doneBadge.className = "run-done-badge collapsed";
            head.append(nameEl, doneBadge);

            const meta = document.createElement("div");
            meta.className = "cmp-run-card-meta";
            const waitSpan = document.createElement("span");
            waitSpan.textContent = "Wait 0";
            const rideSpan = document.createElement("span");
            rideSpan.textContent = "Ride 0";
            const doneSpan = document.createElement("span");
            doneSpan.textContent = r.isLive ? "Served 0" : `Done 0/${r.passengers.length}`;
            meta.append(waitSpan, rideSpan, doneSpan);

            card.append(head, meta);
            addModeListener(card, "click", () => focusComparisonRun(rIdx));
            cmpSidebarRunsEl.appendChild(card);
            cmpRunCards.push({ card, doneBadge, waitSpan, rideSpan, doneSpan });
          }
        }
      } else {
        const numBanks = primaryRun.numBanks;
        const banks = primaryRun.banks;
        const numElevators = primaryRun.numElevators;
        const numFloors = primaryRun.numFloors;
        const capacity = primaryRun.capacity;
        const isSmallBuilding = primaryRun.isSmallBuilding;
        const isExpressCar = primaryRun.isExpressCar;
        const servedSets = primaryRun.servedSets;

        if (numBanks > 1 && topPillsEl) {
          const addTopPill = (label, sub, color, bankId) => {
            const btn = document.createElement("button");
            btn.type = "button";
            btn.className = "bank-pill" + (bankId === state.isolatedBank ? " active" : "");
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
            addModeListener(btn, "click", () => selectBank(bankId));
            topPillsEl.appendChild(btn);
            bankPillEls.push({ bankId, el: btn });
          };
          addTopPill(`All ${numElevators}`, `F1–${numFloors}`, null, -1);
          for (let bIdx = 0; bIdx < numBanks; bIdx++) {
            const b = banks[bIdx];
            addTopPill(b.short, b.band_label, b.color, bIdx);
          }
        } else if (topPillsEl) {
          topPillsEl.classList.add("empty");
        }

        if (isSmallBuilding && bankListEl && rosterEl) {
          bankListEl.classList.add("collapsed");
          if (rosterTitle) rosterTitle.textContent = `Elevators (${numElevators})`;
          if (rosterHint) rosterHint.textContent = "Click to follow";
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
            addModeListener(row, "click", () => selectCar(0, e, false));
            rosterEl.appendChild(row);
            rosterCells[e] = { row, floorSpan, loadSpan, stateSpan };
          }
        } else if (bankListEl && rosterEl) {
          rosterEl.classList.add("collapsed");
          if (rosterTitle) rosterTitle.textContent = `Banks (${numBanks} · ${numElevators} cars)`;
          if (rosterHint) rosterHint.textContent = "Click to expand";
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
            addModeListener(isoBtn, "click", (ev) => {
              ev.stopPropagation();
              selectBank(state.isolatedBank === bIdx ? -1 : bIdx);
            });

            head.append(nameWrap, isoBtn);
            addModeListener(head, "click", () => card.classList.toggle("expanded"));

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
              addModeListener(chip, "click", () => selectCar(0, eid, true));
              carsWrap.appendChild(chip);
              carChipEls[eid] = { chip, cdot, cinfo };
            }

            card.append(head, stats, carsWrap);
            bankListEl.appendChild(card);
            bankCardEls.push({ card, isoBtn, loadText, meterFill, waitText });
          }
        }
      }
    }

    // ---- Core Scene & Analytics Mounting ----
    function mountActiveRuns(nextRuns, nextLabels, nextMetas, opts = {}) {
      const prevModeComparison = isComparison;
      const prevCoreBounds = fullCoreBounds;
      const nextIsComparison = nextRuns.length >= 2;
      const isLive = Boolean(opts.isLive);

      disposeActiveSceneAndAnalytics();
      ensureModeDom(nextIsComparison);

      isComparison = nextIsComparison;
      runs = nextRuns;
      runLabels = nextLabels;
      runMetas = nextMetas;
      state.liveMode = isLive;
      state.livePaxCapacity = isLive ? opts.paxCapacity : undefined;

      primaryRun = runs[0];
      maxTick = isComparison
        ? opts.maxTick != null && !isLive
          ? opts.maxTick
          : Math.max(runs[0].maxTick, runs[1].maxTick)
        : runs[0].maxTick;
      windowStartTick = isComparison
        ? Math.min(runs[0].tickOffset || 0, runs[1].tickOffset || 0)
        : runs[0].tickOffset || 0;

      maxFloors = isComparison
        ? Math.max(runs[0].numFloors, runs[1].numFloors)
        : primaryRun.numFloors;
      primaryFloorHeight = primaryRun.buildingLayout.floor_height;
      maxBuildingH = isComparison
        ? Math.max(
            runs[0].numFloors * runs[0].buildingLayout.floor_height,
            runs[1].numFloors * runs[1].buildingLayout.floor_height
          )
        : primaryRun.numFloors * primaryFloorHeight;
      canMorph = runs.some((r) => r.numElevators > 4 || r.numBanks > 1);

      if (!canMorph) {
        state.morph = 1.0;
        state.targetMorph = 1.0;
      }

      // Build 1 (single) or 2 (comparison) 100%-instanced building scene instances
      if (isComparison) {
        const bA = runs[0].buildingLayout;
        const bB = runs[1].buildingLayout;
        const wCoreA = bA.core_bounds.max_x - bA.core_bounds.min_x;
        const wCoreB = bB.core_bounds.max_x - bB.core_bounds.min_x;
        const gapCore = Math.max(7.5, Math.max(wCoreA, wCoreB) * 0.24);
        const totalCoreW = wCoreA + gapCore + wCoreB;
        const offsetXCoreA = -totalCoreW * 0.5 - bA.core_bounds.min_x;
        const offsetXCoreB = -totalCoreW * 0.5 + wCoreA + gapCore - bB.core_bounds.min_x;

        const wFlatA = bA.flat_bounds.max_x - bA.flat_bounds.min_x;
        const wFlatB = bB.flat_bounds.max_x - bB.flat_bounds.min_x;
        const gapFlat = Math.max(7.5, Math.max(wFlatA, wFlatB) * 0.24);
        const totalFlatW = wFlatA + gapFlat + wFlatB;
        const offsetXFlatA = -totalFlatW * 0.5 - bA.flat_bounds.min_x;
        const offsetXFlatB = -totalFlatW * 0.5 + wFlatA + gapFlat - bB.flat_bounds.min_x;

        buildings = [
          createBuildingSceneInstance(scene, runs[0], {
            offsetXFlat: offsetXFlatA,
            offsetXCore: offsetXCoreA,
            runTag: "A",
            runLabel: runLabels[0],
            runAccent: EA.RUN_A_HEX,
            globalMaxTick: maxTick,
            paxCapacity: opts.paxCapacity,
          }),
          createBuildingSceneInstance(scene, runs[1], {
            offsetXFlat: offsetXFlatB,
            offsetXCore: offsetXCoreB,
            runTag: "B",
            runLabel: runLabels[1],
            runAccent: EA.RUN_B_HEX,
            globalMaxTick: maxTick,
            paxCapacity: opts.paxCapacity,
          }),
        ];
      } else {
        buildings = [
          createBuildingSceneInstance(scene, runs[0], {
            offsetXFlat: 0,
            offsetXCore: 0,
            globalMaxTick: maxTick,
            paxCapacity: opts.paxCapacity,
          }),
        ];
      }

      fullFlatBounds = isComparison
        ? unionBounds(buildings[0].getWorldBounds(-1, 0), buildings[1].getWorldBounds(-1, 0))
        : buildings[0].getWorldBounds(-1, 0);
      fullCoreBounds = isComparison
        ? unionBounds(buildings[0].getWorldBounds(-1, 1), buildings[1].getWorldBounds(-1, 1))
        : buildings[0].getWorldBounds(-1, 1);

      maxSpan = Math.max(
        maxBuildingH,
        fullFlatBounds.max_x - fullFlatBounds.min_x,
        fullCoreBounds.max_x - fullCoreBounds.min_x
      );
      perspCam.far = Math.max(2500, maxSpan * 18);
      perspCam.updateProjectionMatrix();
      orthoCam.near = -Math.max(1500, maxSpan * 8);
      orthoCam.far = Math.max(2500, maxSpan * 18);
      orthoCam.updateProjectionMatrix();

      // Selection & filter state reset cleanly when incompatible
      state.selectedRun = -1;
      state.selectedCar = -1;
      state.followCar = false;
      state.cameraFly = null;
      state.lastUiTick = -1;
      if (selCarPill) selCarPill.classList.remove("visible");
      if (selCarStops) {
        selCarStops.textContent = "";
        selCarStops.classList.add("collapsed");
      }
      if (isComparison) {
        state.isolatedBank = -1;
        if (prevModeComparison !== isComparison) state.focusedRun = -1;
      } else {
        state.focusedRun = -1;
        if (state.isolatedBank >= primaryRun.numBanks) state.isolatedBank = -1;
      }
      if (opts.viewMode && (opts.viewMode === "3d" || opts.viewMode === "split" || opts.viewMode === "dashboard")) {
        if (renderer || opts.viewMode === "dashboard") {
          state.viewMode = opts.viewMode;
          if (appEl) appEl.dataset.viewMode = state.viewMode;
        }
      }
      if (opts.isOrtho != null) {
        state.isOrtho = Boolean(opts.isOrtho);
      }
      if (opts.speed != null && Number.isFinite(opts.speed) && opts.speed > 0) {
        state.speed = opts.speed;
      }
      if (opts.destMode && DEST_MODES.includes(opts.destMode)) {
        state.destMode = opts.destMode;
      }

      if (opts.preserveTick) {
        state.currentTick = Math.max(windowStartTick, Math.min(maxTick, state.currentTick));
      } else if (opts.startTick != null) {
        state.currentTick = Math.max(windowStartTick, Math.min(maxTick, opts.startTick));
      } else {
        state.currentTick = windowStartTick;
      }
      state.liveTargetTick = state.currentTick;

      if (isLive) {
        state.playing = opts.autoplay != null ? Boolean(opts.autoplay) : true;
      } else if (opts.preservePlaying) {
        state.playing = state.playing && maxTick > windowStartTick;
      } else if (opts.autoplay != null) {
        state.playing = Boolean(opts.autoplay) && maxTick > windowStartTick;
      } else {
        state.playing = maxTick > windowStartTick;
      }

      updateTopbarMetadata();
      rebuildSessionUiChrome();
      bindModeButtons();
      syncViewToggleUI();
      syncFollowButton();
      syncScrubberBounds();
      syncPlayButton();
      syncPerpetualBadge();

      if (isComparison) {
        analyticsCtrl = EA.createComparisonController(runs[0], runs[1], {
          labelA: runLabels[0],
          labelB: runLabels[1],
          maxTick: isLive ? null : maxTick,
          onScrub: (targetTick) => {
            state.playing = false;
            syncPlayButton();
            setTick(targetTick);
            updateAnalyticsNow(true);
          },
          onSelectCar: (runIdx, eid) => {
            selectCar(runIdx, eid, false);
          },
        });
      } else {
        analyticsCtrl = EA.createSingleRunController(runs[0], {
          onScrub: (targetTick) => {
            state.playing = false;
            syncPlayButton();
            setTick(targetTick);
            updateAnalyticsNow(true);
          },
          onSelectBank: (bankId) => {
            selectBank(bankId, true);
          },
          onSelectCar: (eid) => {
            selectCar(0, eid, false);
          },
        });
      }

      const canPreservePose =
        Boolean(opts.preserveCameraPose) &&
        prevModeComparison === isComparison &&
        boundsApproximatelyEqual(prevCoreBounds, fullCoreBounds) &&
        (activeCam === orthoCam) === state.isOrtho;

      if (renderer && state.viewMode !== "dashboard") {
        if (!canPreservePose) {
          frameCamera(
            state.isOrtho ? "front" : "iso",
            state.isolatedBank,
            null,
            true,
            state.isOrtho,
            state.focusedRun
          );
        }
        updateSceneAtTick(state.currentTick, performance.now());
        controls.update();
        renderer.render(scene, activeCam);
      } else if (renderer && !canPreservePose) {
        state.pendingCameraReframe = true;
      }
      updateAnalyticsNow(true);
      if (!renderer || state.viewMode === "dashboard") {
        syncDashboardFooterCounts(state.currentTick);
      }
    }

    // ---- Public Programmatic Controller Methods ----
    function resolveCatalogEntry(selector) {
      if (typeof selector === "number" && Number.isInteger(selector)) {
        if (selector >= 0 && selector < allComparisonRuns.length) {
          return allComparisonRuns[selector];
        }
        return null;
      }
      if (typeof selector === "string") {
        for (let i = 0; i < allComparisonRuns.length; i++) {
          if (allComparisonRuns[i].id === selector) return allComparisonRuns[i];
        }
        for (let i = 0; i < allComparisonRuns.length; i++) {
          if (allComparisonRuns[i].label === selector) return allComparisonRuns[i];
        }
      }
      return null;
    }

    function ensureCatalogRunPrepared(entry) {
      if (!entry.runData) {
        entry.runData = EA.prepareRunData(
          entry.event_log,
          entry.building_layout,
          entry.layout
        );
      }
      return entry.runData;
    }

    function loadPayload(payload, options = {}) {
      if (!payload || typeof payload !== "object") {
        throw new Error("loadPayload requires a valid payload object");
      }
      const nextIsComparison =
        payload.mode === "comparison" || (Array.isArray(payload.runs) && payload.runs.length >= 2);

      if (nextIsComparison) {
        if (!Array.isArray(payload.runs) || payload.runs.length < 2) {
          throw new Error("Comparison payload requires at least 2 runs");
        }
        allComparisonRuns = payload.runs.map((r, idx) => {
          const norm = normalizeSingleEntry(r, false);
          if (!r.id) norm.id = `run_${idx}`;
          norm.runData = null;
          return norm;
        });

        let entryA = allComparisonRuns[0];
        let entryB = allComparisonRuns[1];
        if (Array.isArray(payload.active_pair) && payload.active_pair.length === 2) {
          const foundA = resolveCatalogEntry(payload.active_pair[0]);
          const foundB = resolveCatalogEntry(payload.active_pair[1]);
          if (foundA) entryA = foundA;
          if (foundB) entryB = foundB;
        }
        activePairIds = [entryA.id, entryB.id];

        const runA = ensureCatalogRunPrepared(entryA);
        const runB = ensureCatalogRunPrepared(entryB);
        const computedMax =
          allComparisonRuns.length === 2 && payload.max_tick != null
            ? payload.max_tick
            : Math.max(runA.maxTick, runB.maxTick);

        mountActiveRuns([runA, runB], [entryA.label, entryB.label], [entryA.meta, entryB.meta], {
          ...options,
          isLive: false,
          maxTick: computedMax,
        });
      } else {
        allComparisonRuns = [];
        activePairIds = [];
        const norm = normalizeSingleEntry(payload, false);
        const runData = EA.prepareRunData(norm.event_log, norm.building_layout, norm.layout);
        mountActiveRuns([runData], [null], [norm.meta], {
          ...options,
          isLive: false,
        });
      }
      return getState();
    }

    function setComparisonPair(runIdA, runIdB, options = {}) {
      if (!isComparison || allComparisonRuns.length < 2) {
        throw new Error("setComparisonPair requires an active comparison payload with at least 2 runs");
      }
      const entryA = resolveCatalogEntry(runIdA);
      const entryB = resolveCatalogEntry(runIdB);
      if (!entryA) throw new Error(`Unknown Run A selector: ${String(runIdA)}`);
      if (!entryB) throw new Error(`Unknown Run B selector: ${String(runIdB)}`);
      const keepLive = Boolean(state.liveMode);
      if (keepLive && entryA === entryB) {
        throw new Error("Cannot compare the same live run against itself");
      }

      activePairIds = [entryA.id, entryB.id];
      const runA = ensureCatalogRunPrepared(entryA);
      const runB = ensureCatalogRunPrepared(entryB);

      mountActiveRuns([runA, runB], [entryA.label, entryB.label], [entryA.meta, entryB.meta], {
        preserveCameraPose: options.preserveCameraPose !== false,
        preserveTick: options.preserveTick !== false,
        preservePlaying: options.preservePlaying !== false,
        ...options,
        isLive: keepLive,
        paxCapacity: keepLive
          ? options.paxCapacity != null
            ? options.paxCapacity
            : state.livePaxCapacity
          : options.paxCapacity,
        maxTick: Math.max(runA.maxTick, runB.maxTick),
      });

      return {
        runIdA: entryA.id,
        runIdB: entryB.id,
        labelA: entryA.label,
        labelB: entryB.label,
        maxTick,
      };
    }

    function swapComparisonPair(options = {}) {
      if (!isComparison || activePairIds.length < 2) {
        throw new Error("swapComparisonPair requires an active comparison pair");
      }
      return setComparisonPair(activePairIds[1], activePairIds[0], options);
    }

    function resetLive(initPayload, options = {}) {
      if (!initPayload || typeof initPayload !== "object") {
        throw new Error("resetLive requires an initPayload object");
      }
      const windowTicks = Math.max(
        10,
        Math.floor(options.windowTicks || initPayload.window_ticks || 300)
      );
      state.liveWindowTicks = windowTicks;
      const paxCapacity = options.paxCapacity || initPayload.max_pax_capacity || undefined;
      const nextIsComparison =
        initPayload.mode === "comparison" ||
        (Array.isArray(initPayload.runs) && initPayload.runs.length >= 2);

      if (nextIsComparison) {
        if (!Array.isArray(initPayload.runs) || initPayload.runs.length < 2) {
          throw new Error("Comparison live initPayload requires at least 2 runs");
        }
        const normA = normalizeSingleEntry(initPayload.runs[0], true);
        const normB = normalizeSingleEntry(initPayload.runs[1], true);
        if (!initPayload.runs[0].id) normA.id = "a";
        if (!initPayload.runs[1].id) normB.id = "b";
        normA.liveSlot = 0;
        normB.liveSlot = 1;

        const liveRunA = EA.createLiveRunData(normA.event_log, normA.building_layout, normA.layout, {
          windowTicks,
        });
        const liveRunB = EA.createLiveRunData(normB.event_log, normB.building_layout, normB.layout, {
          windowTicks,
        });
        normA.runData = liveRunA;
        normB.runData = liveRunB;
        allComparisonRuns = [normA, normB];
        activePairIds = [normA.id, normB.id];

        mountActiveRuns([liveRunA, liveRunB], [normA.label, normB.label], [normA.meta, normB.meta], {
          ...options,
          isLive: true,
          paxCapacity,
        });
      } else {
        allComparisonRuns = [];
        activePairIds = [];
        const norm = normalizeSingleEntry(initPayload, true);
        const liveRun = EA.createLiveRunData(norm.event_log, norm.building_layout, norm.layout, {
          windowTicks,
        });
        mountActiveRuns([liveRun], [null], [norm.meta], {
          ...options,
          isLive: true,
          paxCapacity,
        });
      }
      return getState();
    }

    function resolveLiveComparisonFrame(frame, entry, fallbackSlot) {
      const slot = entry && Number.isInteger(entry.liveSlot) ? entry.liveSlot : fallbackSlot;
      const slotKey = slot === 0 ? "a" : slot === 1 ? "b" : null;
      if (Array.isArray(frame.runs)) {
        return slot >= 0 && slot < frame.runs.length ? frame.runs[slot] : null;
      }
      if (frame.runs && typeof frame.runs === "object") {
        if (entry && entry.id && Object.prototype.hasOwnProperty.call(frame.runs, entry.id)) {
          return frame.runs[entry.id];
        }
        if (slotKey && Object.prototype.hasOwnProperty.call(frame.runs, slotKey)) {
          return frame.runs[slotKey];
        }
        return null;
      }
      if (entry && entry.id && Object.prototype.hasOwnProperty.call(frame, entry.id)) {
        return frame[entry.id];
      }
      if (slotKey && Object.prototype.hasOwnProperty.call(frame, slotKey)) {
        return frame[slotKey];
      }
      return null;
    }

    function appendLiveTick(frame, options = {}) {
      if (!state.liveMode || runs.length === 0) {
        throw new Error("appendLiveTick requires an active live session (call resetLive first)");
      }
      if (!frame || typeof frame !== "object") {
        throw new Error("appendLiveTick requires a tick frame object");
      }

      let hadNewRejected = false;
      if (isComparison && runs.length >= 2) {
        const entryA = resolveCatalogEntry(activePairIds[0]);
        const entryB = resolveCatalogEntry(activePairIds[1]);
        const frameA = resolveLiveComparisonFrame(frame, entryA, 0);
        const frameB = resolveLiveComparisonFrame(frame, entryB, 1);
        if (!frameA || !frameB) {
          throw new Error("Comparison appendLiveTick frame must provide { a, b } or { runs: [a, b] }");
        }
        if ((frameA.rejected && frameA.rejected.length) || (frameB.rejected && frameB.rejected.length)) {
          hadNewRejected = true;
        }
        EA.appendLiveTick(runs[0], frameA);
        EA.appendLiveTick(runs[1], frameB);
        maxTick = Math.max(runs[0].maxTick, runs[1].maxTick);
        windowStartTick = Math.min(runs[0].tickOffset || 0, runs[1].tickOffset || 0);
      } else {
        const singleFrame = frame.run && typeof frame.run === "object" ? frame.run : frame;
        if (singleFrame.rejected && singleFrame.rejected.length) {
          hadNewRejected = true;
        }
        EA.appendLiveTick(runs[0], singleFrame);
        maxTick = runs[0].maxTick;
        windowStartTick = runs[0].tickOffset || 0;
      }

      if (hadNewRejected) {
        updateRejectedBadge();
      }

      state.liveTargetTick = maxTick;
      const shouldSmooth = Boolean(state.rafActive && options.immediate !== true && state.playing);
      if (!state.playing) {
        if (state.currentTick < windowStartTick) {
          state.currentTick = windowStartTick;
        } else if (state.currentTick > maxTick) {
          state.currentTick = maxTick;
        }
      } else if (!shouldSmooth || state.currentTick < windowStartTick) {
        state.currentTick = maxTick;
      } else if (maxTick - state.currentTick > 2.0) {
        state.currentTick = maxTick - 1.0;
      }

      syncScrubberBounds();
      syncPerpetualBadge();

      if (renderer && state.viewMode !== "dashboard" && (!shouldSmooth || options.immediate)) {
        updateSceneAtTick(state.currentTick, performance.now());
        controls.update();
        renderer.render(scene, activeCam);
      }
      if (analyticsCtrl && state.viewMode !== "3d") {
        updateAnalyticsNow(true);
      }
      if (!renderer || state.viewMode === "dashboard") {
        syncDashboardFooterCounts(state.currentTick);
      }

      return getState();
    }

    function getState() {
      const rejectedCount = isComparison && runs.length >= 2
        ? { a: runs[0].rejected.length, b: runs[1].rejected.length }
        : primaryRun
        ? primaryRun.rejected.length
        : 0;
      return {
        mode: isComparison ? "comparison" : "single",
        liveMode: state.liveMode,
        viewMode: state.viewMode,
        currentTick: state.currentTick,
        maxTick,
        windowStartTick,
        playing: state.playing,
        speed: state.speed,
        morph: state.morph,
        targetMorph: state.targetMorph,
        isOrtho: state.isOrtho,
        destMode: state.destMode,
        activePair: isComparison ? activePairIds.slice() : null,
        availableRuns: isComparison
          ? allComparisonRuns.map((r) => ({ id: r.id, label: r.label }))
          : [],
        liveCounters: getLiveCounters(),
        rejectedCount,
      };
    }

    function dispose() {
      disposed = true;
      if (rafId != null && typeof cancelAnimationFrame === "function") {
        cancelAnimationFrame(rafId);
        rafId = null;
      }
      if (vpObserver && typeof vpObserver.disconnect === "function") {
        vpObserver.disconnect();
      }
      disposeActiveSceneAndAnalytics();
      if (controls && typeof controls.dispose === "function") controls.dispose();
      if (renderer && typeof renderer.dispose === "function") renderer.dispose();
    }

    // ---- Per-Frame Update ----
    function syncComparisonDoneBadges(u) {
      if (!isComparison || runs.length < 2) return;
      const doneA = !state.liveMode && u > runs[0].maxTick + 1e-4;
      const doneB = !state.liveMode && u > runs[1].maxTick + 1e-4;
      const metaRunADoneEl = document.getElementById("meta-run-a-done");
      const metaRunBDoneEl = document.getElementById("meta-run-b-done");
      if (metaRunADoneEl) {
        metaRunADoneEl.classList.toggle("collapsed", !doneA);
        if (doneA) metaRunADoneEl.textContent = `Done @ t${runs[0].maxTick}`;
      }
      if (metaRunBDoneEl) {
        metaRunBDoneEl.classList.toggle("collapsed", !doneB);
        if (doneB) metaRunBDoneEl.textContent = `Done @ t${runs[1].maxTick}`;
      }
      if (cmpRunCards[0]) {
        cmpRunCards[0].doneBadge.classList.toggle("collapsed", !doneA);
        if (doneA) cmpRunCards[0].doneBadge.textContent = `Done @ t${runs[0].maxTick}`;
      }
      if (cmpRunCards[1]) {
        cmpRunCards[1].doneBadge.classList.toggle("collapsed", !doneB);
        if (doneB) cmpRunCards[1].doneBadge.textContent = `Done @ t${runs[1].maxTick}`;
      }
    }

    function liveMetricsForTick(run, tick) {
      if (!run || !run.isLive) return null;
      if (Array.isArray(run.liveMetricsByTick) && run.numTicks > 0) {
        const offset = run.tickOffset || 0;
        const slot = Math.max(0, Math.min(run.numTicks - 1, Math.floor(tick) - offset));
        if (run.liveMetricsByTick[slot]) return run.liveMetricsByTick[slot];
      }
      return run.liveMetrics || null;
    }

    function updateSceneAtTick(u, nowMs) {
      if (!buildings.length) return;
      const tGlobal = Math.max(windowStartTick, Math.min(maxTick, Math.floor(u)));
      const tickChanged = state.lastUiTick !== tGlobal;

      const results = [];
      for (let rIdx = 0; rIdx < buildings.length; rIdx++) {
        const bldg = buildings[rIdx];
        const run = bldg.run;
        const isSelRun = state.selectedRun === rIdx;

        const res = bldg.updateAtTick(u, nowMs, {
          morph: state.morph,
          isOrtho: state.isOrtho,
          isolatedBank: isComparison ? -1 : state.isolatedBank,
          cutawayMode: isComparison ? false : state.cutawayMode,
          selectedCar: isSelRun ? state.selectedCar : -1,
          followCar: isSelRun && state.followCar,
          destMode: state.destMode,
          hoveredPax: state.hoveredPax && state.hoveredPax.runIdx === rIdx ? state.hoveredPax : null,
          controls,
          followVec,
          tickChanged,
          onSelectedCarText: (e, bankId, f0, load, dCode, nextStop, clampedU) => {
            if (!selCarText) return;
            const prefix = isComparison ? (rIdx === 0 ? "A · " : "B · ") : "";
            const bankTag = run.numBanks > 1 ? ` (${run.banks[bankId].short})` : "";
            const curF = Math.round(f0);
            const floorStr = nextStop > 0 && nextStop !== curF ? `F${curF} → F${nextStop}` : `F${curF}`;
            selCarText.textContent = `${prefix}E${e}${bankTag} · ${floorStr} · ${load}/${run.capacity} · ${DOOR_SHORT[dCode]}`;
            if (selCarStops) {
              const destInfo = EA.getCarDestinationsAtTick(run, e, clampedU);
              const stopParts = [];
              if (destInfo.onboardDests.length > 0) {
                stopParts.push(`Drop: ${EA.formatFloorList(destInfo.onboardDests, 6)}`);
              }
              if (destInfo.pickupFloors.length > 0) {
                stopParts.push(`Pick: ${EA.formatFloorList(destInfo.pickupFloors, 4)}`);
              }
              if (stopParts.length > 0) {
                selCarStops.textContent = stopParts.join(" · ");
                selCarStops.classList.remove("collapsed");
              } else {
                selCarStops.textContent = "";
                selCarStops.classList.add("collapsed");
              }
            }
          },
          onCarTickUi: isComparison
            ? null
            : (e, f0, load, dCode, nextStop) => {
                const curF = Math.round(f0);
                const floorShort = nextStop > 0 && nextStop !== curF ? `F${curF}→${nextStop}` : `F${curF}`;
                if (rosterCells[e]) {
                  const cell = rosterCells[e];
                  cell.floorSpan.textContent = floorShort;
                  cell.loadSpan.textContent = `${load}/${run.capacity}`;
                  cell.stateSpan.textContent = DOOR_NAMES[dCode];
                  cell.stateSpan.className = `car-state state-${DOOR_NAMES[dCode]}`;
                }
                if (carChipEls[e]) {
                  carChipEls[e].cdot.style.background =
                    "#" + DOOR_HEX[dCode].toString(16).padStart(6, "0");
                  carChipEls[e].cinfo.textContent = `${floorShort} ${load}/${run.capacity}`;
                }
              },
        });
        results.push(res);
      }

      if (tickReadout) {
        tickReadout.textContent = state.liveMode
          ? `LIVE · Tick ${tGlobal}`
          : `Tick ${tGlobal} / ${maxTick}`;
      }
      if (isComparison && results.length >= 2) {
        const rA = results[0];
        const rB = results[1];
        if (state.liveMode) {
          const lmA = liveMetricsForTick(runs[0], tGlobal) || {};
          const lmB = liveMetricsForTick(runs[1], tGlobal) || {};
          if (countWaiting) {
            countWaiting.textContent = `${lmA.active_waiting ?? rA.waitingTotal} | ${lmB.active_waiting ?? rB.waitingTotal}`;
          }
          if (countOnboard) {
            countOnboard.textContent = `${lmA.active_riding ?? rA.onboardTotal} | ${lmB.active_riding ?? rB.onboardTotal}`;
          }
          if (countDelivered) {
            countDelivered.textContent = `${lmA.total_delivered ?? rA.deliveredTotal} | ${lmB.total_delivered ?? rB.deliveredTotal}`;
          }
        } else {
          if (countWaiting) countWaiting.textContent = `${rA.waitingTotal} | ${rB.waitingTotal}`;
          if (countOnboard) countOnboard.textContent = `${rA.onboardTotal} | ${rB.onboardTotal}`;
          if (countDelivered) {
            countDelivered.textContent = `${rA.deliveredTotal}/${runs[0].passengers.length} | ${rB.deliveredTotal}/${runs[1].passengers.length}`;
          }
        }
        syncComparisonDoneBadges(u);
      } else if (results.length >= 1) {
        const r0 = results[0];
        if (state.liveMode && primaryRun.liveMetrics) {
          const lm = liveMetricsForTick(primaryRun, tGlobal) || primaryRun.liveMetrics;
          if (countWaiting) countWaiting.textContent = String(lm.active_waiting ?? r0.waitingTotal);
          if (countOnboard) countOnboard.textContent = String(lm.active_riding ?? r0.onboardTotal);
          if (countDelivered) countDelivered.textContent = String(lm.total_delivered ?? r0.deliveredTotal);
        } else {
          if (countWaiting) countWaiting.textContent = String(r0.waitingTotal);
          if (countOnboard) countOnboard.textContent = String(r0.onboardTotal);
          if (countDelivered) countDelivered.textContent = `${r0.deliveredTotal}/${primaryRun.passengers.length}`;
        }
      }

      if (tickChanged) {
        state.lastUiTick = tGlobal;
        const btnCamHotspot = document.getElementById("btn-cam-hotspot");
        if (isComparison) {
          for (let rIdx = 0; rIdx < 2; rIdx++) {
            const card = cmpRunCards[rIdx];
            const res = results[rIdx];
            const r = runs[rIdx];
            if (card && res) {
              const lm = r.isLive ? liveMetricsForTick(r, tGlobal) : null;
              card.waitSpan.textContent = `Wait ${lm ? lm.active_waiting : res.waitingTotal}`;
              card.rideSpan.textContent = `Ride ${lm ? lm.active_riding : res.onboardTotal}`;
              card.doneSpan.textContent = r.isLive
                ? `Served ${lm ? lm.total_delivered : res.deliveredTotal}`
                : `Done ${res.deliveredTotal}/${r.passengers.length}`;
            }
          }
          const hot = findBestHotspot();
          if (btnCamHotspot) {
            btnCamHotspot.textContent = hot
              ? `Hotspot · ${hot.runIdx === 0 ? "A" : "B"} F${hot.floor}`
              : "Hotspot";
          }
        } else {
          const r0 = results[0];
          for (let bIdx = 0; bIdx < bankCardEls.length; bIdx++) {
            const b = primaryRun.banks[bIdx];
            const capSum = Math.max(1, b.elevator_ids.length * primaryRun.capacity);
            const pct = Math.round((r0.bankLoadSum[bIdx] / capSum) * 100);
            const bc = bankCardEls[bIdx];
            bc.loadText.textContent = `Load ${pct}%`;
            bc.meterFill.style.width = `${pct}%`;
            const qw = r0.bankWaitTotal[bIdx];
            const mw = Math.round(r0.bankMaxWait[bIdx]);
            bc.waitText.textContent = qw > 0 ? `Q ${qw} (${mw}t)` : "Q 0";
            bc.waitText.style.color =
              mw > buildings[0].waitUrgencyScale * 0.7
                ? "#f87171"
                : mw > buildings[0].waitUrgencyScale * 0.35
                ? "#fbbf24"
                : "#94a3b8";
          }
          const hot = findBestHotspot();
          if (btnCamHotspot) {
            btnCamHotspot.textContent = hot ? `Hotspot · F${hot.floor}` : "Hotspot";
          }
        }
        drawFloorRail();
      }
    }

    function syncDashboardFooterCounts(u) {
      const t0 = Math.max(windowStartTick, Math.min(maxTick, Math.floor(u)));
      if (tickReadout) {
        tickReadout.textContent = state.liveMode ? `LIVE · Tick ${t0}` : `Tick ${t0} / ${maxTick}`;
      }
      if (isComparison && runs.length >= 2) {
        const snaps = analyticsCtrl ? analyticsCtrl.getLatestSnapshots() : null;
        if (snaps && snaps.snapA && snaps.snapB) {
          if (countWaiting) {
            countWaiting.textContent = `${snaps.snapA.globalWaiting} | ${snaps.snapB.globalWaiting}`;
          }
          if (countOnboard) {
            countOnboard.textContent = `${snaps.snapA.globalRiding} | ${snaps.snapB.globalRiding}`;
          }
          if (countDelivered) {
            countDelivered.textContent = state.liveMode
              ? `${snaps.snapA.globalDelivered} | ${snaps.snapB.globalDelivered}`
              : `${snaps.snapA.globalDelivered}/${runs[0].passengers.length} | ${snaps.snapB.globalDelivered}/${runs[1].passengers.length}`;
          }
        }
        syncComparisonDoneBadges(u);
      } else if (primaryRun) {
        const snap = analyticsCtrl ? analyticsCtrl.getLatestSnapshot() : null;
        if (snap) {
          if (countWaiting) countWaiting.textContent = String(snap.globalWaiting);
          if (countOnboard) countOnboard.textContent = String(snap.globalRiding);
          if (countDelivered) {
            countDelivered.textContent = state.liveMode
              ? String(snap.globalDelivered)
              : `${snap.globalDelivered}/${primaryRun.passengers.length}`;
          }
        }
      }
    }

    // Expose programmatic runtime controller on window
    const controllerApi = {
      loadPayload,
      resetLive,
      appendLiveTick,
      setComparisonPair,
      swapComparisonPair,
      setViewMode,
      getState,
      dispose,
    };
    window.ElevatorBusViewer = controllerApi;

    // Load initial embedded payload
    loadPayload(initialPayload);

    function animate(nowMs) {
      if (disposed) return;
      state.rafActive = true;
      rafId = requestAnimationFrame(animate);

      const render3D = Boolean(renderer && state.viewMode !== "dashboard");

      if (state.lastTimestamp !== null) {
        const dtSec = Math.min(0.1, (nowMs - state.lastTimestamp) * 0.001);
        if (state.liveMode) {
          if (state.playing && state.currentTick < state.liveTargetTick) {
            const gap = state.liveTargetTick - state.currentTick;
            const step = Math.min(gap, dtSec * Math.max(state.speed, gap * 4.5));
            setTick(state.currentTick + step);
          }
        } else if (state.playing && maxTick > windowStartTick) {
          const nextTick = state.currentTick + dtSec * state.speed;
          if (nextTick >= maxTick) {
            setTick(maxTick);
            state.playing = false;
            syncPlayButton();
          } else {
            setTick(nextTick);
          }
        }

        if (render3D) {
          if (Math.abs(state.morph - state.targetMorph) > 1e-4) {
            state.morph += (state.targetMorph - state.morph) * Math.min(1, dtSec * 7.5);
            if (Math.abs(state.morph - state.targetMorph) < 1e-3) {
              state.morph = state.targetMorph;
            }
          }

          if (state.cameraFly) {
            const cf = state.cameraFly;
            const rawT = Math.min(1, (nowMs - cf.startMs) / Math.max(1, cf.durationMs));
            const ease = 1 - Math.pow(1 - rawT, 3);
            activeCam.position.lerpVectors(cf.startPos, cf.endPos, ease);
            controls.target.lerpVectors(cf.startTarget, cf.endTarget, ease);
            if (state.isOrtho) {
              const vpW = viewport ? viewport.clientWidth : 800;
              const vpH = viewport ? viewport.clientHeight : 600;
              const asp = Math.max(0.25, vpW / Math.max(1, vpH));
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
        }

        state.fpsFrames++;
        state.fpsAccum += dtSec;
        if (state.fpsAccum >= 0.5) {
          const fps = Math.round(state.fpsFrames / state.fpsAccum);
          if (fpsChip) {
            fpsChip.textContent = render3D
              ? `${fps} FPS · ${renderer.info.render.calls} draws`
              : `${fps} FPS · 2D`;
          }
          state.fpsFrames = 0;
          state.fpsAccum = 0;
        }
      }
      state.lastTimestamp = nowMs;

      if (render3D) {
        updateSceneAtTick(state.currentTick, nowMs);
        controls.update();
        renderer.render(scene, activeCam);
      }

      if (analyticsCtrl && state.viewMode !== "3d") {
        updateAnalyticsNow(false);
      }

      if (!render3D) {
        syncDashboardFooterCounts(state.currentTick);
      }
    }

    if (typeof requestAnimationFrame === "function") {
      rafId = requestAnimationFrame(animate);
    }

    return controllerApi;
  }

  if (typeof document !== "undefined") {
    if (document.readyState === "loading") {
      document.addEventListener("DOMContentLoaded", initViewer, { once: true });
    } else {
      initViewer();
    }
  }
})();
