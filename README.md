# elevator-bus

A deterministic, discrete-time **destination-dispatch elevator system simulator** in pure Python — with pluggable scheduling algorithms, adaptive idle staging, RTT-balanced express banking, offline Three.js 3D/2D replays, and a zero-dependency local interactive **Studio** web app.

- **Zero runtime dependencies:** Simulation engine, CSV/summary outputs, comparison runner, offline 3D HTML viewer generator (with vendored Three.js), and local Studio server all run on the **Python 3.11+ standard library only** (`pytest>=8.0` is used only for the test suite).
- **Full transparency:** Every physical rule, stop-timing phase, dispatch contract, and validation invariant is documented below and enforced by 393 automated tests, including a 360-cell deterministic invariant fuzz matrix.

---

## Contents

1. [Quick Start](#quick-start)
2. [Interactive Studio / Launchpad](#interactive-studio--launchpad)
3. [CLI Reference](#cli-reference)
4. [Programmatic Python API](#programmatic-python-api)
5. [Offline 3D & 2D Viewer](#offline-3d--2d-viewer)
6. [Modelling Assumptions & Mechanics](#modelling-assumptions--mechanics)
7. [Shipped Strategies & Express Banking](#shipped-strategies--express-banking)
8. [Repeatable Benchmarks](#repeatable-benchmarks)
9. [Architecture, Extensibility & Verification](#architecture-extensibility--verification)
10. [Future Improvements](#future-improvements)
11. [Time Spent & Workflow Notes](#time-spent--workflow-notes)

---

## Quick Start

No `pip install`, virtual environment, or external package is required to run simulations, generate replays, or launch the Studio. From the repository root:

### Make targets

A `Makefile` wraps the common commands (run `make` to list them). Override the interpreter with `PYTHON=...` (default `python3`) and the output root with `OUT=...` (default `out`).

| Target | Runs |
| --- | --- |
| `make sample` | Quick Start step 1 (`examples/sample.csv` → `out/sample/`, incl. `replay.html`) |
| `make compare` | Quick Start step 2 (all dispatchers on `examples/morning_rush.csv` → `out/morning_rush/`) |
| `make studio` | Quick Start step 3 (`python3 -m elevator_bus studio`) |
| `make smoke` | CI's stdlib-only smoke run (→ `out/smoke/`) |
| `make install` | `pip install "pytest>=8.0"` |
| `make test` | `python3 -m pytest -q` |
| `make clean` | Removes `out/`, `.pytest_cache`, `__pycache__` |

### 1. Run on the sample CSV (`examples/sample.csv`)

`examples/sample.csv` contains the classic 3-passenger prompt scenario (`time,id,source,dest`):

```csv
time,id,source,dest
0,passenger1,1,51
0,passenger2,1,37
10,passenger3,20,1
```

Run a simulation and write `positions.csv`, `summary.txt`, and an offline 3D replay (`replay.html`):

```bash
python3 -m elevator_bus examples/sample.csv \
  --floors 60 --elevators 4 --dispatcher cost_based \
  --output-dir out/sample \
  --viewer-out out/sample/replay.html
```

Output printed to stdout (and written to `out/sample/summary.txt`):

```text
Dispatcher: cost_based | Idle Policy: stay
Passengers served: 3 | Rejected rows: 0 | Ticks simulated: 56 | Missed pickups: 0
  Wait time:   min=2.0  avg=8.33  median=2.0  p95=19.1  max=21.0
  Travel time: min=22.0  avg=38.00  median=39.0  p95=51.6  max=53.0
  Total time:  min=41.0  avg=46.33  median=43.0  p95=53.8  max=55.0
Per-elevator stats:
  Elevator 0: carried=1  peak_load=1  idle_ticks=0  idle_share=0.0%
  Elevator 1: carried=1  peak_load=1  idle_ticks=14  idle_share=25.0%
  Elevator 2: carried=1  peak_load=1  idle_ticks=12  idle_share=21.4%
  Elevator 3: carried=0  peak_load=0  idle_ticks=56  idle_share=100.0%
```

Every flag is optional: `python3 -m elevator_bus examples/sample.csv` also serves all 3 passengers. When `--floors` is omitted for a CSV, the building is sized to the highest floor the CSV references (at least `10`, ignoring rows that would be rejected anyway, such as a floor above `200`) and, whenever that raises the count above `10`, a `note:` line on stderr reports the inferred value.

#### `positions.csv` output format

`positions.csv` is a **headerless CSV** with **one row per simulated tick starting at tick `0`** (line 1 = tick `0`, line `t+1` = tick `t`) and **one column per elevator** (`elevator 0, elevator 1, ...`), where each cell is that car's 1-indexed floor at the end of the tick:

```csv
1,1,1,1
1,1,1,1
1,1,1,1
1,1,1,1
2,2,1,1
...
51,37,1,1
```

*(Under the default `2t + n*t` variable dwell, cars 0 and 1 spend ticks `0..3` opening, boarding 1 passenger, and closing doors at Floor 1 before advancing to Floor 2 on tick `4`. Pass `--door-open-ticks 0 --transfer-ticks 0 --door-close-ticks 0` for the literal `0t` dwell model, which finishes in `51` ticks with `avg wait = 6.33`, `avg total = 41.33`.)*

### 2. Compare all 5 dispatchers on `examples/morning_rush.csv`

`examples/morning_rush.csv` is a bundled 30-passenger morning up-peak sample for a 10-floor building:

```bash
python3 -m elevator_bus compare examples/morning_rush.csv \
  --floors 10 --elevators 3 \
  --output-dir out/morning_rush \
  --viewer-out out/morning_rush/compare.html
```

This prints a side-by-side summary table, writes `comparison.txt` and per-run `EventLog` JSON files, and writes a **single offline HTML viewer** (`compare.html`) containing all 5 runs with interactive **Run A / Run B** algorithm selectors.

### 3. Launch the Interactive Studio

```bash
python3 -m elevator_bus studio
```

Opens `http://127.0.0.1:8765` in your browser (use `--no-open` to print the URL without auto-launching, or `--port <PORT>` to pick a port).

---

## Interactive Studio / Launchpad

`python3 -m elevator_bus studio` starts a zero-dependency local web application (Python stdlib `ThreadingHTTPServer`, bound strictly to loopback `127.0.0.1` with automatic port fallback if `8765` is busy). It wraps the same engine and Three.js viewer runtime with:

- **Live parameter controls:** Building geometry (floors, elevators, capacity), dwell timing (`door_open_ticks`, `transfer_ticks`, `door_close_ticks`), dispatcher, idle policy, express banking (`unbanded`, `equal_bands`, `balanced_bands`, bank count), fairness weight/exponent ($\lambda, \alpha$), seeded workloads, or custom CSV upload/paste.
- **Comparison Algorithm Selector:** Run multiple strategies on the exact same workload and switch **Run A** and **Run B** (or **Swap A ↔ B**) live on a synchronized 3D/2D timeline with KPI deltas.
- **5 Curated Presets:**
  1. **Perpetual Dance** — Endless Live Feed · 16F · 6 cars · `random` (`round_robin` vs `cost_based`)
  2. **Morning Rush** — 12F · 4 cars · `up_peak` · `round_robin` vs `cost_based`
  3. **Fairness vs Efficiency** — 12F · 4 cars · `midday_interfloor` · `cost_based` ($\lambda = 0$) vs `fair_cost` ($\lambda = 1.5$)
  4. **Tall Tower Express Banking** — 60F · 12 cars · 4 banks · `tall_building_stress` · `equal_bands` vs `balanced_bands`
  5. **Adaptive Idle & Dwell** — 16F · 4 cars · `midday_interfloor` · `stay` vs `adaptive`
- **Interactive Fairness Pareto Frontier:** Sweep $\lambda$ values in one click, plot mean total time vs. p95/max wait, and click any point on the curve to load that exact run into the viewer.
- **Perpetual Live Feed / Endless Dance Mode:** Streams unbounded Poisson-arrival traffic tick-by-tick via `SimulationSession` + `LiveFeedGenerator` (single or side-by-side comparison), allowing live changes to arrival rate and traffic regime (`random`, `up_peak`, `down_peak`, `midday_interfloor`) without restarting.
- **1-Click Offline HTML Export & Copyable CLI:** Export any configured single run, multi-run comparison, or live-session snapshot as a standalone offline `.html` file, or copy the equivalent `python -m elevator_bus ...` CLI command.

```bash
python3 -m elevator_bus studio --port 8765 --no-open
```

---

## CLI Reference

All CLI commands accept either a `requests.csv` path (`time,id,source,dest` header) **or** a deterministic seeded workload (`--workload`), never both.

### Single Run (`python3 -m elevator_bus`)

```bash
# CSV input with custom dispatcher, idle policy, starting floors, and outputs
python3 -m elevator_bus examples/morning_rush.csv \
  --floors 10 --elevators 3 --capacity 8 \
  --starting-floors 1,5,10 \
  --dispatcher cost_based \
  --idle-policy adaptive \
  --idle-prior-weights "1:4,6:2" \
  --output-dir out/single \
  --event-log-out out/single/run.json \
  --viewer-out out/single/replay.html

# Seeded workload with RTT-balanced express banking
python3 -m elevator_bus --workload tall_building_stress --seed 0 \
  --floors 60 --elevators 12 --num-requests 250 --duration 400 \
  --banking-mode balanced_bands --num-banks 4 \
  --dispatcher fair_cost --fairness-weight 1.5 --fairness-exponent 2.0 \
  --output-dir out/tall_single \
  --viewer-out out/tall_single/replay.html

# Literal 0-dwell mode (instant door/boarding/alighting on arrival tick)
python3 -m elevator_bus examples/sample.csv --floors 60 --elevators 4 \
  --door-open-ticks 0 --transfer-ticks 0 --door-close-ticks 0 \
  --output-dir out/sample_0t

# Explicit per-elevator served floor sets (semicolon-separated ranges/lists)
python3 -m elevator_bus examples/morning_rush.csv --floors 10 --elevators 2 \
  --served-floors "1-6;1,6-10" --dispatcher cost_based --output-dir out/custom_banks
```

Key flags:
- **Workloads:** `--workload {up_peak,down_peak,midday_interfloor,tall_building_stress}`, `--seed INT` (default `0`), `--num-requests INT`, `--duration INT`.
- **Building & dwell:** `--floors INT` (default for CSV: the highest floor referenced, at least `10`; `12` for standard workloads; `60` for `tall_building_stress`), `--elevators INT` (default `2`), `--capacity INT` (default `8`), `--door-open-ticks INT` (default `1`), `--transfer-ticks INT` (default `1`), `--door-close-ticks INT` (default `1`), `--starting-floors "1,1,..."`.
- **Banking:** `--banking-mode {unbanded,equal_bands,balanced_bands}` with optional `--num-banks INT`, or manual `--served-floors "1-5;1,6-10"`.
- **Strategies:** `--dispatcher {cost_based,fair_cost,nearest_car,round_robin,zone_based}` (default `round_robin`), `--fairness-weight FLOAT` & `--fairness-exponent FLOAT` (with `--dispatcher fair_cost`), `--idle-policy {adaptive,return_to_lobby,spread,stay}` (default `stay`), `--idle-prior-weights "1:4,6:2"` (or JSON `'{"1": 4, "6": 2}'`).
- **Outputs:** `--output-dir DIR`, `--positions-out PATH`, `--summary-out PATH`, `--event-log-out PATH`, `--viewer-out PATH`.

### Comparison Runs (`python3 -m elevator_bus compare`)

`compare` runs one workload across dispatchers, idle policies, fairness weights, and/or express banking modes, prints the formatted table, writes `comparison.txt` plus per-run `EventLog` JSON files, and optionally emits a **multi-run offline comparison HTML** with interactive Run A / Run B dropdowns:

```bash
# Compare all 5 registered dispatchers and emit multi-run comparison viewer
python3 -m elevator_bus compare --workload up_peak --seed 0 \
  --floors 12 --elevators 4 --num-requests 100 --duration 260 \
  --output-dir out/compare_up \
  --viewer-out out/compare_up/compare.html \
  --compare-pair "round_robin,cost_based"

# Fairness Pareto sweep (lambda = 0 recovers cost_based identically)
python3 -m elevator_bus compare --workload up_peak --seed 0 \
  --floors 16 --elevators 4 --num-requests 160 --duration 260 \
  --dispatchers fair_cost --fairness-weights 0,0.5,1,2,5 \
  --output-dir out/pareto \
  --viewer-out out/pareto/pareto.html \
  --compare-pair "fair_cost(w=0),fair_cost(w=5)"

# Tall-building express banking sweep
python3 -m elevator_bus compare --workload tall_building_stress --seed 0 \
  --floors 60 --elevators 12 --num-requests 250 --duration 400 \
  --dispatchers cost_based --banking-modes unbanded,equal_bands,balanced_bands --num-banks 4 \
  --output-dir out/tall_compare \
  --viewer-out out/tall_compare/banking.html

# Idle-policy sweep across all 4 built-in policies ('all' expands all registered policies)
python3 -m elevator_bus compare --workload up_peak --seed 0 \
  --floors 12 --elevators 4 --num-requests 100 --duration 300 \
  --dispatchers cost_based --idle-policies all \
  --output-dir out/idle_sweep
```

### Standalone Viewer CLI (`python3 -m elevator_bus.viewer`)

Generate an offline single-run or side-by-side 3D viewer directly from saved `EventLog` JSON files:

```bash
# Single EventLog -> offline HTML
python3 -m elevator_bus.viewer out/single/run.json -o out/single/from_json.html

# Two EventLogs -> side-by-side comparison HTML
python3 -m elevator_bus.viewer \
  out/compare_up/round_robin.json \
  out/compare_up/cost_based.json \
  --label-a "Round Robin" --label-b "Cost-Based" \
  -o out/compare_up/pair.html
```

---

## Programmatic Python API

The top-level `simulate(...)` entry point accepts a plain list of requests — `(time, id, source, dest)` tuples, dicts, or `Request` instances — with sensible defaults (floors sized to the highest floor requested, at least `10`, when `num_floors` is omitted; `2` elevators, capacity `8`, `2t + n*t` dwell, `round_robin`, `stay`):

```python
from elevator_bus import (
    compute_summary,
    format_positions_csv,
    format_summary,
    simulate,
    write_viewer_html,
)

requests = [
    (0, "p1", 1, 10),
    (0, "p2", 1, 6),
    (4, "p3", 8, 1),
    {"time": 6, "id": "p4", "source": 3, "dest": 9},
]

log = simulate(
    requests,
    num_floors=10,
    num_elevators=2,
    capacity=8,
    dispatcher="cost_based",
    idle_policy="adaptive",
)

summary = compute_summary(log)
print(format_summary(summary))
positions_csv_text = format_positions_csv(log)
write_viewer_html(log, "out/api_replay.html")
```

### Sweeps, RTT-Balanced Bands, and Endless Live Feeds

```python
from elevator_bus import (
    LiveFeedGenerator,
    SimulationConfig,
    SimulationSession,
    compute_balanced_bands,
    create_dispatcher,
    create_idle_policy,
    format_comparison_table,
    generate_workload,
    run_comparison,
)

# 1. Compute RTT-balanced express bands for a 60-floor tower with 4 banks
bands = compute_balanced_bands(num_floors=60, num_banks=4)
# Each band is a frozenset containing Floor 1 plus a contiguous non-lobby range:
#   Bank 1: 1 + 2..23 (22 floors) | Bank 2: 1 + 24..38 (15 floors)
#   Bank 3: 1 + 39..50 (12 floors) | Bank 4: 1 + 51..60 (10 floors)

# 2. Programmatic comparison sweep
reqs = generate_workload("up_peak", num_floors=12, num_requests=80, duration=200, seed=42)
result = run_comparison(
    reqs,
    config=SimulationConfig(num_floors=12, num_elevators=4),
    dispatchers=("round_robin", "cost_based", "fair_cost"),
    idle_policy="adaptive",
)
print(format_comparison_table(result))

# 3. Incremental tick-by-tick simulation with endless Poisson LiveFeedGenerator
cfg = SimulationConfig(num_floors=16, num_elevators=4)
session = SimulationSession(
    cfg,
    dispatcher=create_dispatcher("cost_based"),
    idle_policy=create_idle_policy("adaptive"),
    max_history_ticks=500,  # bounded ring buffer for perpetual sessions
)
feed = LiveFeedGenerator(num_floors=16, mode="up_peak", arrival_rate=0.6, seed=42)
for t in range(100):
    step = session.step(feed.next_tick(t))
live_log = session.to_event_log()
```

---

## Offline 3D & 2D Viewer

Every HTML file written by `--viewer-out`, `python3 -m elevator_bus.viewer`, or the Studio **Export Offline HTML** button is **100% self-contained**: the `EventLog` JSON, layout geometry, analytics UI, CSS, and vendored Three.js library are all inlined into a single `.html` file with **zero CDN or network requests**.

- **Automatic layout for any building size:** Small fleets render in a single row; larger fleets and express-banked buildings automatically organize into facing multi-bay cores (with a toggle between **Architectural 3D Core** and **Flat Elevation** views). Floors and passengers use Three.js instancing so 60–100 floor towers stay smooth.
- **Visual encoding:** Cars are coloured by occupancy load with door-phase indicators; express shafts highlight skipped floors; waiting passengers are coloured by assigned car and shift toward red as wait time increases.
- **Three view modes & live analytics:** Switch seamlessly between **3D View**, **Split**, and **2D Dashboard** with play/pause, speed controls, a time scrubber, a live **time–space diagram** (floor vs. tick per car, exposing bunching and starvation immediately), a live **wait-time histogram**, and real-time **KPI deltas** in side-by-side comparison mode.

### Local-file browser fallback (`http.server`)

Self-contained HTML viewers are designed to open directly via double-click (`file://`). If a browser's local-file policy restricts inline ES module execution in your environment, serve the directory locally with Python's built-in HTTP server (zero dependencies):

```bash
python3 -m http.server 8000 --directory out/sample
# Then open http://127.0.0.1:8000/replay.html
```

---

## Modelling Assumptions & Mechanics

Every assumption below matches `SPEC.md` and is verified directly by the test suite:

| Area | Rule / Assumption | Rationale |
|---|---|---|
| **Floors & Geometry** | **1-indexed** (`1..num_floors`), with Floor `1` as the ground lobby. | Matches building conventions and assignment CSVs (`1,51`, `20,1`). |
| **Starting Floors** | Default Floor `1` for every car; individually configurable via `starting_floors` / `--starting-floors`. | Enables custom initial-state and staging experiments. |
| **Travel Speed** | Discrete **1 floor per tick** while `MOVING` or `REPOSITIONING`; stationary (`0` floors/tick) during door phases. | Keeps the time grid uniform and deterministic across gaps with no requests. |
| **Variable Dwell (`2t + n*t`) & `0t` Mode** | Stop dwell is `door_open_ticks + (alighting + boarding) * transfer_ticks_per_passenger + door_close_ticks`. Defaults to `(1, 1, 1)` → **`2t + n*t`** where `n = alighting + boarding`. Setting all three to `0` recovers the literal **`0t`** instant-stop model; setting `transfer_ticks = 0` yields fixed dwell. | Under 1-floor/tick travel, fixed per-stop deceleration + acceleration overhead is naturally absorbed into `door_open_ticks + door_close_ticks`, while per-passenger transfer time makes batching and stop consolidation economically meaningful. |
| **Stop State Machine & Zero-Delay Phase Chaining** | Each car is in one of 7 states: `IDLE`, `REPOSITIONING`, `MOVING`, `OPENING`, `ALIGHTING`, `BOARDING`, `CLOSING`. Each interval `[t, t+1)` executes 1 unit of work; when a phase timer reaches `0` at tick `t`, the car immediately transitions into the next phase on tick `t` (no phantom stationary ticks). Under `0t` dwell, `OPENING → ALIGHTING → BOARDING → CLOSING → MOVING` chains in zero ticks on the arrival tick. | Guarantees exact, intuitive hand-calculable wait, travel, and total times. |
| **Mid-Stop Arrivals** | A passenger arriving at a car's floor while their assigned car is `OPENING`, `ALIGHTING`, or `BOARDING`, heading their direction (or becoming idle), and with remaining capacity joins that stop's boarding queue (extending dwell by `+transfer_ticks`). Once `CLOSING` begins, new arrivals wait for the next sweep (if no other work remains, the car reopens when `CLOSING` finishes). An `IDLE` car assigned a request at its current floor begins `OPENING` immediately on that tick. | Models realistic door-hold vs. committed door-closure behaviour cleanly. |
| **Canonical Intra-Tick Order** | At every tick `t = 0, 1, 2, ...`: **(1)** Advance `MOVING`/`REPOSITIONING` cars 1 floor and decrement door timers; **(2)** Reveal valid requests with `time == t` and assign each via the dispatcher (rebuilding the snapshot after each assignment so same-tick requests see updated queues); **(3)** Process stops (begin stops, LIFO alightings, FIFO boardings up to capacity, `missed_pickup` events, closing transitions); **(4)** Resolve LOOK direction and consult the idle policy for idle cars (preempting `REPOSITIONING` if assigned real work); **(5)** Record tick `t` snapshot to the `EventLog`. | Strictly causal, order-independent, and deterministic. |
| **Metrics & Run Horizon** | `wait_time = board_tick - request_tick`, `travel_time = alight_tick - board_tick`, `total_time = alight_tick - request_tick`. Runs start at tick `0`, step one tick at a time through empty gaps (never terminating early while future requests remain), and end on the tick the last valid passenger alights. | Uniform time axis across sparse and bursty workloads. |
| **Binding Assignment** | Every valid request is assigned to one elevator at its request tick and **never reassigned**. Dispatchers returning an unknown or ineligible elevator ID raise `InvalidAssignmentError` immediately. | Faithfully models modern destination-dispatch kiosks (passengers walk to the assigned shaft and cannot be redirected mid-wait). |
| **FIFO Boarding vs. LIFO Alighting** | Waiting passengers at a floor board in **FIFO** request order up to `capacity`. Onboard passengers sharing a destination floor exit in **LIFO** order (last boarded exits first, freeing capacity immediately per passenger). | Mirrors physical queuing in the hallway vs. standing closest to the car doors inside the cab. |
| **Full-Car Bypass & Missed Pickups** | Capacity is enforced strictly by the engine. If a car arrives already full (`load == capacity`) at a floor with `0` alighters, it **bypasses the floor without opening doors** (avoiding wasted dwell) and emits a `missed_pickup` event for each eligible waiter left behind. Waiters left behind at a partial or bypassed stop retain their binding assignment and front-of-FIFO queue position; the floor stays pending so the car returns on a later sweep. | Prevents wasted door cycles on full cars while guaranteeing zero starvation on finite workloads. |
| **Direction Logic (LOOK Sweep)** | Cars continue in their current direction while any pending pickup or drop-off lies ahead (including same-direction waiters at the current floor), reverse only when none remain ahead, and never reverse while an onboard passenger has a destination ahead. Supports **reverse-direction pickup chasing** (travelling UP to reach a DOWN-bound pickup at a higher floor, then reversing there to board). From `IDLE` with work in both directions, chooses the direction with the earliest `request_tick` (tie-break: shorter furthest excursion, then `UP`). | Standard starvation-free LOOK scheduling shared identically by engine and `cost_based`/`fair_cost` rollouts (`elevator_bus/look.py`). |
| **`REPOSITIONING` Preemption & Idle Share Accounting** | Idle policies move empty cars into `REPOSITIONING`. The instant a real request is assigned to a `REPOSITIONING` car, its idle target is cancelled and it switches to LOOK toward the passenger. In summaries, `idle_ticks` and `idle_share` count **both `IDLE` and `REPOSITIONING` ticks** (every tick not serving real passengers). | Prevents idle policies from inflating utilization metrics by deadheading empty cars. |
| **No Peeking & Determinism** | `SystemSnapshot` is frozen and exposes only `revealed_requests` with `time == tick` (never `time > tick`). Unsorted inputs are sorted stably by `time` preserving file order. Strategies receive `reset(config)` at tick `0`, use zero randomness, and break ties toward the lowest elevator ID. | Guarantees causal validity and bit-for-bit reproducibility. |
| **Express Banking & No Transfers** | Each elevator has a `served_floors` set (default `1..num_floors`) and skips unserved floors without stopping. **No transfers** between cars are modelled: every valid trip must have at least one elevator serving both `source` and `dest`. | Keeps the core model crisp while isolating static vertical banking vs. dynamic destination dispatch. |
| **Input Validation** | A row is rejected (with an explicit reason logged in `EventLog.rejected` and `summary.txt`) if: `source == dest`, any floor is `< 1` or `> num_floors`, `time` is negative or non-integer, `id` is empty or repeats any earlier row's `id` (including earlier rejected rows), or no single elevator serves both `source` and `dest`. Missing required CSV headers (`time,id,source,dest`) are also reported. Valid rows continue uninterrupted. | One malformed row never aborts or silently corrupts a run. |

---

## Shipped Strategies & Express Banking

### Dispatchers (`list_dispatchers()`)

- **`round_robin`** — Cycles deterministically across eligible elevators serving `(source, dest)`.
- **`nearest_car`** — Selects the closest eligible car, preferring cars already moving toward the call in the matching direction or idle.
- **`zone_based`** — Partitions floors into contiguous vertical zones (keying off the non-lobby floor: `dest` from lobby, `source` to lobby, else `dest`) with fallback to nearest eligible car.
- **`cost_based`** — Runs an exact, stop-jumping (`O(stops)`) single-car LOOK rollout (`rollout_car`) under the active dwell model, sharing `elevator_bus/look.py` with the engine, and minimises **marginal system-wide total time**:
  $$\Delta T = T_{\text{new}} + \sum_{j \in \text{existing}} \left(T_j' - T_j\right)$$
  Capacity overflow is priced at its exact multi-sweep return cost and FIFO displacement rather than a heuristic penalty.
- **`fair_cost`** — Extends `cost_based` with a scale-normalized convex wait-time penalty (default $\lambda = 1.0$, $\alpha = 2.0$, compared in log-space to avoid overflow):
  $$\Phi_{\lambda,\alpha}(S) = \sum_i T_i + \lambda \sum_i \frac{w_i^\alpha}{n_{\text{floors}}^{\alpha - 1}}$$
  Setting $\lambda = 0.0$ recovers `cost_based` identically; increasing $\lambda$ penalises long individual waits super-linearly to trade a small amount of mean total time for sharply lower p95 and max wait.

### Idle Staging Policies (`list_idle_policies()`)

- **`stay`** — Park where the last trip ended.
- **`return_to_lobby`** — Stage idle cars at Floor `1` (or the lowest served floor for express cars).
- **`spread`** — Distribute idle cars evenly across their served floors via uniform quantiles and 1D min-distance matching.
- **`adaptive`** — Combines a configurable building prior (default `60%` lobby weight + uniform baseline, or custom `--idle-prior-weights`) with an exponentially decayed count of observed request origin floors (`decay = 0.98`, updated strictly from `snapshot.revealed_requests` with zero peeking):
  $$w(f) = w_{\text{prior}}(f) + \text{decayed\_origins}(f)$$
  Places $k$ idle cars at the $(i - 0.5)/k$ weighted demand quantiles within each car's served floors via optimal 1D min-distance matching, guarded by an idle cooldown (`3` ticks) and floor deadband (`1` floor) to prevent thrashing.

### RTT-Balanced Express Banking (`compute_balanced_bands`)

For tall buildings with `B` vertical banks (each serving Floor `1` plus a contiguous non-lobby range `lo..hi`), equal-floor chunks overload upper banks whose round-trip express run is much longer. `compute_balanced_bands` uses dynamic programming to partition `2..num_floors` into `B` bands that equalise bottleneck per-car load `demand(bank) * RTT(bank) / cars(bank)` using standard up-peak expected stops $S$ and highest reversal floor $H$:

$$S = \sum_{f=\text{lo}}^{\text{hi}} \left(1 - (1 - p_f)^P\right), \quad H = \text{hi} - \sum_{f=\text{lo}}^{\text{hi}-1} C_f^P, \quad \text{RTT} = 2(H - 1) + (S + 1)(t_{\text{open}} + t_{\text{close}}) + 2 P \, t_{\text{transfer}}$$

Resulting floor partitions (4 banks, default `2t + n*t` dwell, capacity `8`, `0.8` load factor):

| Building | `equal_bands` (Floor 1 + range) | `balanced_bands` (Floor 1 + range) |
|---|---|---|
| **60 floors, 4 banks** | `2–16` (15F), `17–31` (15F), `32–46` (15F), `47–60` (14F) | `2–23` (22F), `24–38` (15F), `39–50` (12F), `51–60` (10F) |
| **100 floors, 4 banks** | `2–26` (25F), `27–51` (25F), `52–76` (25F), `77–100` (24F) | `2–40` (39F), `41–65` (25F), `66–84` (19F), `85–100` (16F) |

Lower banks absorb more floors (short RTT, fast turnaround) while upper banks serve fewer floors to compensate for long express shaft runs.

---

## Repeatable Benchmarks

Every table below was generated directly with bare system Python (`python3`) from this repository with zero third-party dependencies. All commands are deterministic and reproduce these exact numbers.

### 1. Dispatcher Comparison — Morning Up-Peak (`12F, 4 cars`)

Matches the Studio **Morning Rush** preset:

```bash
python3 -m elevator_bus compare --workload up_peak --seed 0 \
  --floors 12 --elevators 4 --num-requests 100 --duration 260 \
  --output-dir out/bench_dispatchers
```

| Run | Idle | Mean Total | Mean Wait | P95 Wait | Max Wait | Mean Travel | Missed | Idle Share |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `cost_based` | `stay` | `21.50` | `9.72` | `20.0` | `23.0` | `11.78` | `0` | `11.2%` |
| `fair_cost` ($\lambda=1$) | `stay` | **`19.51`** | **`6.35`** | **`13.0`** | **`17.0`** | `13.16` | `0` | `22.2%` |
| `nearest_car` | `stay` | `21.89` | `7.75` | `17.1` | `62.0` | `14.14` | `2` | `22.5%` |
| `round_robin` | `stay` | `25.39` | `13.81` | `30.0` | `36.0` | `11.58` | `0` | `7.0%` |
| `zone_based` | `stay` | `22.88` | `11.78` | `28.0` | `37.0` | `11.10` | `0` | `16.4%` |

**Takeaways:**
- `nearest_car` looks fast on average wait (`7.75`), but greedy overloading causes **2 missed pickups** and a **`62.0`-tick max wait** tail spike.
- `cost_based` eliminates missed pickups and slashes max wait to `23.0` while cutting mean total time by `15%` vs. `round_robin`.
- `fair_cost` ($\lambda=1$) cuts **P95 wait to `13.0`** and **max wait to `17.0`** (-73% vs. `nearest_car`, -53% vs. `round_robin`) while also achieving the lowest mean total time (`19.51`) on this bursty up-peak workload.

---

### 2. Fairness vs. Efficiency Pareto Trade-Off (`cost_based` vs. `fair_cost`)

Sweeping $\lambda \in \{0, 0.5, 1, 2, 5\}$ under heavy up-peak congestion (`16F, 4 cars, 160 requests in 260 ticks`):

```bash
python3 -m elevator_bus compare --workload up_peak --seed 0 \
  --floors 16 --elevators 4 --num-requests 160 --duration 260 \
  --dispatchers fair_cost --fairness-weights 0,0.5,1,2,5 \
  --output-dir out/bench_pareto \
  --viewer-out out/bench_pareto/pareto.html \
  --compare-pair "fair_cost(w=0),fair_cost(w=5)"
```

| Run | Idle | Mean Total | Mean Wait | P95 Wait | Max Wait | Mean Travel | Missed | Idle Share |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `fair_cost(w=0)` (= `cost_based`) | `stay` | **`40.20`** | **`20.29`** | `43.1` | `76.0` | **`19.91`** | `1` | `3.2%` |
| `fair_cost(w=0.5)` | `stay` | `47.09` | `26.29` | `45.0` | `66.0` | `20.81` | `0` | `4.3%` |
| `fair_cost(w=1)` | `stay` | `43.95` | `22.44` | `40.0` | `82.0` | `21.51` | `0` | `9.0%` |
| `fair_cost(w=2)` | `stay` | `42.43` | `21.02` | **`37.0`** | `52.0` | `21.41` | `1` | `7.1%` |
| `fair_cost(w=5)` | `stay` | `43.38` | `21.94` | **`37.0`** | **`50.0`** | `21.43` | `0` | `7.8%` |

**Takeaways:**
- Pure efficiency (`w=0` / `cost_based`) achieves the lowest **Mean Total (`40.20`)** and **Mean Travel (`19.91`)** by packing co-destination batches tightly, at the cost of starving outlier riders (**Max Wait `76.0`**, **P95 `43.1`**).
- Raising $\lambda$ to `2–5` shifts along the Pareto frontier: **Max Wait drops 31–34%** (`76.0 → 52.0 → 50.0`), **P95 Wait drops 14%** (`43.1 → 37.0`), and missed pickups drop to `0` at `w=5`, trading ~`5.5–7.9%` in mean total time (`40.20 → 42.43–43.38`) and `+1.5` ticks of in-car travel.
- Notice also that discrete, non-peeking online assignment is **non-monotonic** at intermediate $\lambda$ values (`w=0.5`, `w=1`): a single early binding decision shifts car phase alignment for dozens of downstream arrivals. Sweeping $\lambda$ (via CLI or the Studio Pareto panel) lets operators pick the exact operating point on the empirical frontier.

---

### 3. Tall-Building Express Banking: Equal Bands vs. RTT-Balanced Bands vs. Unbanded Destination Dispatch

`tall_building_stress` generates pure lobby-to-floor and floor-to-lobby trips (`0` rejected rows across all 3 banking modes), giving an exact apples-to-apples comparison on identical requests.

#### 60-Floor Tower (`12 cars, 4 banks, 250 requests in 400 ticks`)

```bash
python3 -m elevator_bus compare --workload tall_building_stress --seed 0 \
  --floors 60 --elevators 12 --num-requests 250 --duration 400 \
  --dispatchers cost_based --banking-modes unbanded,equal_bands,balanced_bands --num-banks 4 \
  --output-dir out/bench_tall60 \
  --viewer-out out/bench_tall60/tall60.html \
  --compare-pair "cost_based / equal_bands,cost_based / balanced_bands"
```

| Run | Banking | Mean Total | Mean Wait | P95 Wait | Max Wait | Mean Travel | Missed | Idle Share |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| `cost_based / unbanded` | `unbanded` | `65.67` | **`22.91`** | **`55.0`** | **`65.0`** | `42.76` | `0` | `25.1%` |
| `cost_based / equal_bands` | `equal_bands` | `65.86` | `27.12` | `84.0` | `116.0` | **`38.74`** | `0` | `30.4%` |
| `cost_based / balanced_bands` | `balanced_bands` | **`65.35`** | `26.02` | `66.1` | `102.0` | `39.32` | `0` | **`18.8%`** |

#### 100-Floor Tower (`12 cars, 4 banks, 300 requests in 500 ticks`)

```bash
python3 -m elevator_bus compare --workload tall_building_stress --seed 0 \
  --floors 100 --elevators 12 --num-requests 300 --duration 500 \
  --dispatchers cost_based --banking-modes unbanded,equal_bands,balanced_bands --num-banks 4 \
  --output-dir out/bench_tall100
```

| Run | Banking | Mean Total | Mean Wait | P95 Wait | Max Wait | Mean Travel | Missed | Idle Share |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| `cost_based / unbanded` | `unbanded` | `123.32` | `61.72` | **`109.1`** | **`130.0`** | `61.60` | **`0`** | `13.7%` |
| `cost_based / equal_bands` | `equal_bands` | **`111.73`** | **`53.95`** | `192.0` | `249.0` | **`57.78`** | `7` | `26.8%` |
| `cost_based / balanced_bands` | `balanced_bands` | `116.87` | `57.32` | `147.1` | `201.0` | `59.55` | `6` | `18.9%` |

**Takeaways:**
- **Equal bands vs. RTT-balanced bands:** Naive equal floor chunks starve the top bank (where round trips are longest) while leaving lower-bank cars underutilized (idle share `30.4%` on 60F, `26.8%` on 100F). Rebalancing floor boundaries by `demand * RTT / cars` slashes **P95 wait by 21–23%** (`84.0 → 66.1` on 60F; `192.0 → 147.1` on 100F) and **Max wait by 12–19%** (`116.0 → 102.0`; `249.0 → 201.0`), while evening fleet utilization (`18.8%` / `18.9%` idle share).
- **Static banking vs. unbanded destination dispatch:** Unbanded `cost_based` pools all 12 cars dynamically across any surge, delivering **0 missed pickups** and the tightest tail waits (**P95 `55.0` / `109.1`**, **Max `65.0` / `130.0`**). Static banking trims in-car travel time by keeping stops tightly clustered per shaft (`-3.4` to `-4.0` ticks on 60F; `-2.1` to `-3.8` ticks on 100F) — and on 100F, cuts mean total time (`116.87` vs. `123.32`) — at the cost of losing cross-bank pooling during bursts.

---

### 4. Idle Staging Policies (`12F, 4 cars, up_peak`)

```bash
python3 -m elevator_bus compare --workload up_peak --seed 0 \
  --floors 12 --elevators 4 --num-requests 100 --duration 300 \
  --dispatchers cost_based --idle-policies all \
  --output-dir out/bench_idle
```

| Run | Idle Policy | Mean Total | Mean Wait | P95 Wait | Max Wait | Mean Travel | Missed | Idle Share |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| `cost_based / adaptive` | `adaptive` | **`17.50`** | **`6.76`** | **`16.1`** | **`20.0`** | `10.74` | `0` | `17.6%` |
| `cost_based / spread` | `spread` | `18.36` | `7.50` | `19.0` | `22.0` | `10.86` | `0` | `17.7%` |
| `cost_based / return_to_lobby` | `return_to_lobby` | `18.75` | `8.11` | `20.0` | `21.0` | `10.64` | `0` | `13.9%` |
| `cost_based / stay` | `stay` | `19.94` | `8.98` | `21.0` | `29.0` | `10.96` | `0` | `16.2%` |

With zero peeking, `adaptive` learns the heavy lobby demand from revealed requests while keeping cars positioned for secondary inter-floor calls, beating `stay` by **-25% mean wait** (`6.76` vs. `8.98`) and **-31% max wait** (`20.0` vs. `29.0`).

---

## Architecture, Extensibility & Verification

### Module Layout

```text
elevator_bus/
├── models.py            # Frozen dataclasses: SimulationConfig, TimingConfig, SystemSnapshot, EventLog
├── look.py              # Pure LOOK sweep direction logic (shared by engine and cost rollouts)
├── engine.py            # Tick-by-tick simulation engine + incremental SimulationSession
├── strategies.py        # Dispatcher & IdlePolicy ABCs + global registry + round_robin / stay
├── spatial.py           # nearest_car, zone_based, compute_balanced_bands (RTT DP)
├── cost_dispatchers.py  # Stop-jumping O(stops) rollout_car, cost_based, fair_cost
├── idle_policies.py     # return_to_lobby, spread, adaptive (prior + exponential decay)
├── workloads.py         # Seeded batch generators + Poisson LiveFeedGenerator
├── io.py                # CSV loader, headerless positions.csv, summary statistics formatter
├── comparison.py        # Multi-axis comparison runner, banking builders, table formatter
├── viewer.py            # Self-contained offline Three.js HTML generator + layout solver
├── studio.py            # Zero-dependency local Launchpad / Studio HTTP server (127.0.0.1)
├── cli.py               # Unified CLI: single run, compare, studio
└── viewer_assets/       # Vendored Three.js + OrbitControls + viewer/analytics/studio JS & CSS
```

### Adding a Custom Strategy

Registering a new `Dispatcher` or `IdlePolicy` requires zero engine changes and automatically makes it available in `simulate(...)`, `run_comparison(...)`, the CLI, and the viewer:

```python
from elevator_bus import Dispatcher, Request, SystemSnapshot, register_dispatcher, simulate

class TopFloorBiasedDispatcher(Dispatcher):
    name = "top_biased"

    def assign(self, request: Request, snapshot: SystemSnapshot) -> int:
        eligible = [e for e in snapshot.elevators if e.serves(request.source, request.dest)]
        return max(eligible, key=lambda e: (e.floor, -e.id)).id

register_dispatcher("top_biased", TopFloorBiasedDispatcher)
log = simulate([(0, "p1", 1, 8)], num_floors=10, num_elevators=2, dispatcher="top_biased")
```

### Verification, Invariant Fuzz Suite & CI

Run the full test suite (requires `pytest>=8.0`):

```bash
python3 -m pytest -q   # or: make test
```

- **393 tests** covering engine state transitions, exact hand-calculated `2t + n*t` and `0t` timings, FIFO boarding / LIFO alighting, reverse-direction pickup chasing, `REPOSITIONING` preemption, validation edge cases, all dispatchers and idle policies, `SimulationSession` / `LiveFeedGenerator` parity, offline viewer payloads, and Studio HTTP/QA regression tests.
- **360-cell deterministic invariant fuzz matrix** (`tests/test_invariants_fuzz.py`): crosses all **5 dispatchers × 4 idle policies × 2 dwell modes (`0t`, `2t + n*t`) × 3 banking modes × 3 tight capacities (`1, 2, 4`)** with burst workloads, asserting universal invariants (zero missed deliveries, capacity compliance, direction consistency, FIFO/LIFO ordering, express floor constraints, `no-peeking` spy wrappers, `EventLog` JSON round-trip equality, and bit-for-bit repeat-run determinism), plus **20 causal prefix-invariance tests** verifying that future requests after tick `T` never alter any state or event at `<= T`.
- **CI matrix** (`.github/workflows/ci.yml`): runs on **Python 3.11, 3.12, and 3.13**, executing a **zero-dependency stdlib smoke test** (`python -m elevator_bus examples/sample.csv --floors 60 --elevators 4`) before installing `pytest` and running the full suite.

---

## Future Improvements

With additional time, the highest-leverage extensions to the model would be:

1. **Trapezoidal acceleration & high-speed express shafts:** Replace the uniform 1-floor/tick travel rule with kinematic velocity profiles (jerk-limited accel/cruise/decel) and distinct shaft speeds for high-rise express vs. local cars. This would quantify the true express speed advantage on 60–100+ floor towers beyond stop-count reduction alone.
2. **Sky lobbies & multi-leg transfers:** For supertall buildings (80–120+ floors), dedicated full-height shafts consume prohibitive core floor area. Adding shuttle-to-sky-lobby transfers with double-deck or high-capacity express shuttles would let the simulator model real core-footprint economics alongside passenger transfer penalties.
3. **Predictive traffic models:** Augment the reactive `adaptive` idle policy (exponentially decayed origin counts) with online time-of-day regime detection or short-horizon arrival-rate forecasting (e.g., pre-staging cars at the lobby minutes before an expected up-peak or cafeteria lunch surge) while keeping a strict causal no-peeking boundary.
4. **Passenger reneging & balking:** Allow simulated passengers to abandon the queue (take stairs on short trips or renege after exceeding a wait threshold), capturing realistic demand loss under severe congestion rather than assuming infinite patience.
5. **Non-compliant reassignment stretch baseline:** Add an explicitly labelled non-compliant "dynamic reassignment allowed" mode purely as an analytical upper bound to measure the exact efficiency price of binding destination-dispatch assignments.

---

## Time Spent & Workflow Notes

- **Total active hands-on human time:** **~2.5 to 3 hours**, worked across Dec 3 and Dec 6–7, 2026:
  - **Dec 3 (~10–15 min):** Initial assignment read-through, problem framing, and core invariants.
  - **Dec 6 (~1.75–2 hrs):** Two focused ~30–40 min design/review blocks (domain modelling + `SPEC.md` reconciliation, and PR `#1` review + ticket breakdown) plus short ~5-min evening check-ins reviewing Phase 2 and inspecting the 3D/2D viewer (`#22`, `#23`).
  - **Dec 7 (~30–40 min across short ~5-min check-ins):** Final viewer merges, scoping `#25`, kicking off the Launchpad/Perpetual Feed/hardening pass, and final review.
- **Workflow transparency:** Implementation, invariant/mutation testing, and code-review iterations were accelerated using parallel AI coding and review agents directed through explicit architectural specifications (`SPEC.md`), cleanly defined strategy/log seams, and strict test criteria. All design trade-offs, domain modelling decisions, visual/UX evaluations, and final acceptance decisions were human-directed and verified.
