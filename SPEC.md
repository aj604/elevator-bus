# Spec: Elevator System Simulation

Status: reconciled after design review; ready to implement.

## Problem Statement

Build a discrete-time simulation of a destination-dispatch elevator system in Python. The core model fixes the input format, two primary outputs, discrete 1-floor-per-tick travel, and three core goals (serve everyone, minimise total time per passenger, honour capacity and direction), while making the scheduling algorithm, stop timing, boarding/alighting mechanics, and idle behaviour configurable and pluggable.

The simulation should be correct and easy to reason about, allow swapping scheduling algorithms and resting behaviour without touching the passenger-input or output sides, quantify real trade-offs (fairness vs. efficiency, static express banks vs. dynamic destination dispatch), and produce an interactive visualisation that works for any number of elevators and floors rather than a fixed layout.

## Solution

A Python package with three parts, built in this order:

1. **Engine and required outputs.** A tick-by-tick simulation that takes a plain list of requests and a configuration, assigns each passenger to an elevator at request time, and produces an event log. From that log it writes the elevator positions file and the passenger summary statistics.
2. **Pluggable strategies, scenarios and comparison.** Dispatchers (which elevator gets a request) and idle policies (where idle elevators stage) are swappable strategies. Several of each ship with the project—including marginal-cost and fairness-weighted dispatchers, an adaptive prior+demand idle policy, and an RTT-balanced express band calculator—and a comparison run executes the same workload under each strategy and tabulates the results.
3. **3D viewer and analytical overlay.** A Three.js replay generated entirely from the event log: an animated building with any number of elevators and floors, passengers, a time scrubber, a live time–space diagram, a live wait-time histogram, and a side-by-side comparison of two runs.

Glossary used throughout:

- **Elevator**: one car in its shaft.
- **Tick**: one discrete time unit. A moving elevator travels one floor per tick.
- **Dwell**: the ticks an elevator spends stopped at a floor: `door_open_ticks + (alighting + boarding) * transfer_ticks_per_passenger + door_close_ticks` (default `2t + n*t`, configurable down to `0`).
- **Dispatcher**: the strategy that assigns a request to an elevator.
- **Idle policy**: the strategy that decides where idle elevators stage.
- **Event log**: the complete, ordered record of a simulation run. The only thing outputs read.
- **Workload**: a list of requests.
- **Viewer**: the Three.js replay and analytical overlay.

## User Stories

Operator

1. As a user, I want to run the simulation on a CSV of requests with one command, so that I can demonstrate it live.
2. As a user, I want the number of elevators, number of floors and elevator capacity to be configuration values, so that I can model different building layouts.
3. As a user, I want stop timing (`door_open_ticks`, `door_close_ticks`, `transfer_ticks_per_passenger`) to be configuration values defaulting to `2t + n*t` (and supporting `0`), so that I can model realistic per-person boarding/alighting cost and compare against the literal 0-dwell model.
4. As a user, I want to set each elevator's starting floor, so that I can set up specific scenarios.
5. As a user, I want to choose the dispatcher by name at run time, so that I can switch algorithms without editing code.
6. As a user, I want to choose the idle policy by name at run time, so that I can show how resting position affects wait time.
7. As a user, I want idle policies to be consulted every tick for idle elevators, including an adaptive policy that blends building priors (lobby, cafeteria/hubs) with observed demand, so that idle cars smoothly rebalance as traffic shifts.
8. As a user, I want to restrict elevators to subsets of floors (express elevators) and compute RTT-balanced vertical bands for tall buildings (e.g. 100 floors), so that I can compare equal bands, balanced bands and unbanded destination dispatch.
9. As a user, I want a comparison run that executes one workload under every dispatcher (including fairness-weighted variants), so that I have a results table and fairness-vs.-efficiency data for analysis.
10. As a user, I want seeded workload generators for realistic building regimes (morning up-peak, evening down-peak, midday inter-floor with hub/cafeteria traffic, and tall-building stress tests), so that comparisons are repeatable and tell a clear story.
11. As a user, I want runs to be deterministic, so that experiments produce the same result every time.
12. As a user, I want a 3D replay of any run, so that it is easy to see the system working.
13. As a user, I want the viewer to lay out any number of elevators and floors automatically, so that I can change the building size on the fly.
14. As a user, I want the viewer to open offline from a single file, so that it does not depend on the network.
15. As a user, I want to scrub, pause and change playback speed, so that I can jump to the interesting moment.
16. As a user, I want two runs shown side by side on one timeline, so that I can show one dispatcher beating another on the same workload.
17. As a user, I want a time–space diagram drawn alongside the replay, so that I can point to bunching and starvation directly.
18. As a user, I want a live wait-time histogram and KPI deltas in the viewer, so that fairness versus efficiency is visible as the replay runs.
19. As a user, I want the README to document how to run the code, modelling assumptions and future improvements, so that the project is self-contained.

Analyst

20. As an analyst, I want to run the project with no setup beyond a Python install, so that I can evaluate it quickly.
21. As an analyst, I want a positions file with one row per tick from tick 0 listing every elevator's floor, so that I can inspect car trajectories.
22. As an analyst, I want minimum, maximum and average wait times and total times printed at the end of a run, so that I can check headline metrics.
23. As an analyst, I want further observations such as median, 95th percentile, per-elevator load, missed pickups and idle share, so that I can see how the time is distributed.
24. As an analyst, I want the simulation to tick one unit at a time through gaps with no requests, so that the time model stays uniform.
25. As an analyst, I want assurance the scheduler never sees a request before its timestamp, so that the no-peeking rule holds.
26. As an analyst, I want invalid rows reported with a reason and skipped, so that one bad row does not hide the rest of the run.
27. As an analyst, I want every assumption written down, so that the modelling decisions are transparent.
28. As an analyst, I want a test suite I can run, so that I can trust the constraints are enforced.
29. As an analyst, I want a clean top-level Python function that accepts a plain list of requests with sensible defaults, so that programmatic usage is straightforward.

Passenger (simulated)

30. As a passenger, I want to be assigned an elevator the moment I submit my request, so that I know where to wait.
31. As a passenger, I want my assignment never to change, so that I am not sent to a different elevator after walking to one.
32. As a passenger, I want to be picked up eventually however busy the system is, so that I never wait indefinitely.
33. As a passenger, I want to be dropped at my destination eventually, so that my trip completes.
34. As a passenger, I want an elevator never to carry more than its capacity, so that the constraint is honoured.
35. As a passenger, I want an elevator I board to keep going my way until I am dropped off, so that I am not carried in the wrong direction.
36. As a passenger, I want to step on during the current stop if my assigned elevator is at my floor with doors opening/open (before closing), heading my way and with room, so that I do not wait needlessly.
37. As a passenger, I want hallway boarding to be FIFO so I keep my place ahead of later arrivals when my elevator arrives full, while passengers inside the car alight in LIFO order (last in, closest to the doors, first out) at a shared destination floor.
38. As a passenger, I want to be assigned only to an elevator that serves both my floors, so that an express elevator never strands me.

Extender

39. As someone adding a dispatcher, I want to implement one small interface, so that a new algorithm needs no engine changes.
40. As someone adding a dispatcher, I want a read-only view of system state, so that my algorithm cannot corrupt the simulation.
41. As someone adding a dispatcher, I want the engine to reject an invalid assignment loudly, so that my bugs surface at once.
42. As someone adding an idle policy, I want to implement one small interface, so that new resting behaviour needs no engine changes.
43. As someone adding an output, I want to read only the event log, so that new outputs need no engine changes.
44. As someone adding a dispatcher, I want it to appear in the viewer and the comparison run automatically, so that I do no extra work to visualise it.

## Implementation Decisions

### Modules

- **Request parsing & public API.** A plain function reads the CSV (`time,id,source,dest`, header row) into a list of requests. A top-level `simulate(requests, ...)` entry point accepts a plain list of requests (tuples, dicts, or `Request` objects) with sensible defaults, not a file. No request-source abstraction.
- **Engine.** Owns time, movement, door states, capacity, boarding and alighting. It knows nothing about which dispatcher or idle policy is running.
- **Dispatcher (strategy).** Given one request and a read-only snapshot of system state, returns an elevator id. Called exactly once per valid request, at the request's tick.
- **Idle policy (strategy).** Given a read-only snapshot, returns a target floor (or `None`) for each idle elevator. Called every tick, enabling dynamic/adaptive policies.
- **Event log.** Produced by the engine. Holds the run configuration and the ordered events and per-tick states.
- **Outputs.** Positions file, summary statistics and viewer are each pure functions of an event log.
- **Workload generators & express band helper.** Seeded generators for up-peak, down-peak, inter-floor (with hub/cafeteria weights) and tall-building scenarios, plus `compute_balanced_bands` to calculate RTT-balanced express bands.
- **Command line.** `python -m elevator_bus` runs a single simulation (`requests.csv` or `--workload`); `python -m elevator_bus compare` runs dispatcher, idle-policy, fairness-weight, and express-banking sweeps (optionally emitting a multi-run comparison viewer via `--viewer-out`); `python -m elevator_bus.viewer` renders an offline HTML viewer from one or two `EventLog` JSON files; and `python -m elevator_bus studio` starts the zero-dependency local Launchpad web UI (`127.0.0.1`).

The only strategy interfaces are dispatcher and idle policy.

### Time model and stop lifecycle

- Floors are numbered from `1` to `n`.
- A moving elevator travels strictly `1` floor per tick.
- Stop timing is configured by three non-negative integer parameters:
  - `door_open_ticks` (default `1`)
  - `transfer_ticks_per_passenger` (default `1`)
  - `door_close_ticks` (default `1`)
  Together these yield a variable dwell of **`2t + n*t`** where `n = alighting + boarding` at that stop. Fixed per-stop deceleration/acceleration overhead is naturally absorbed into `door_open_ticks + door_close_ticks`. Setting all three to `0` reproduces a literal 0-dwell model; setting `transfer_ticks_per_passenger = 0` yields fixed dwell.
- **Stop state machine:** each elevator is in one of `IDLE`, `REPOSITIONING`, `MOVING`, `OPENING`, `ALIGHTING`, `BOARDING`, or `CLOSING`.
  - `REPOSITIONING` represents an elevator moving purely toward an idle-policy target (no real onboard or assigned-waiting passengers); it is immediately preempted the instant a real request is assigned to that car, and remains eligible for idle-policy re-targeting subject to cooldown/deadband.
  - **Zero-delay phase chaining at tick boundaries:** each tick `t` is an instant and each interval `[t, t+1)` executes 1 unit of work (`MOVING`/`REPOSITIONING` 1 floor, or 1 tick of `OPENING`/`ALIGHTING`/`BOARDING`/`CLOSING`). When a phase timer hits `0` in Step 1 of tick `t`, the car immediately transitions to the next phase (or `MOVING`/`IDLE`) on that same tick `t` so `[t, t+1)` immediately performs the next phase's work with zero phantom stationary ticks.
  - Under the default `2t + n*t` model:
    - When an elevator stops at a floor on tick `t`, it enters `OPENING` (`door_open_ticks`).
    - Next it enters `ALIGHTING`, exiting onboard passengers bound for that floor one per `transfer_ticks_per_passenger` in **LIFO** order (last boarded exits first, freeing capacity immediately as each passenger steps out). `alight_tick` is recorded when the passenger's transfer completes.
    - Next it enters `BOARDING`, boarding waiting passengers assigned to this car whose travel direction matches the car's departure direction, one per `transfer_ticks_per_passenger` in **FIFO** order (request order) until either none remain or capacity is reached. `board_tick` is recorded when the passenger's transfer completes.
    - Next it enters `CLOSING` (`door_close_ticks`), and departs on the tick `CLOSING` finishes (or transitions to `IDLE` if no pending stops remain).
  - A passenger who requests at a floor while their assigned elevator is `OPENING`, `ALIGHTING`, or `BOARDING`, heading their way (or becoming idle) and with room, joins that stop's boarding queue (extending dwell by `transfer_ticks_per_passenger`). A passenger arriving after the car enters `CLOSING` waits for the next sweep. If the car is closing with no other pending work, it is idle the tick `CLOSING` finishes, so the next rule applies and it reopens on that tick.
  - An idle elevator assigned a passenger at its current floor immediately begins `OPENING` on that tick.
  - When all three dwell parameters are `0`, `OPENING`, `ALIGHTING`, `BOARDING` and `CLOSING` chain in zero ticks on the arrival tick (all alighting and boarding complete on that tick and the car sets `MOVING` on that same tick).
- **Canonical intra-tick order** (executed at every tick `t = 0, 1, 2, ...`):
  1. Advance elevators that were `MOVING` (step 1 floor toward target) and advance elapsed timers on in-progress door phases (`OPENING`, `ALIGHTING`, `BOARDING`, `CLOSING`).
  2. Reveal valid requests with `time == t` and assign each via the dispatcher (strictly no peeking at `time > t`).
  3. Process stop actions at the current floor: begin stops for arriving/idle cars that have alighting or eligible boarding passengers; complete due alightings (LIFO) and boardings (FIFO, up to capacity; record missed pickups when full and boarding phase finishes); complete closing transitions.
  4. Resolve LOOK direction and next-tick intent (`MOVING` vs. `IDLE`), consulting the idle policy for idle cars (and immediately preempting any in-flight idle repositioning move if a real request is assigned to that car).
  5. Snapshot every elevator's floor, direction, door state and load into the event log for tick `t`.
- Wait time is `board_tick - request_tick`. Travel time is `alight_tick - board_tick`. Total time is `alight_tick - request_tick`.
- The run starts at tick `0` and ends on the tick the last valid passenger alights. It advances one tick at a time, including through empty gaps before future requests (never terminating early while later requests remain unrevealed).
- Input that is not sorted by time is sorted first, preserving original file order within a tick.

### Assignment, boarding/alighting and capacity

- Assignment is binding. Once the dispatcher returns an elevator, the passenger rides that elevator and no other.
- The engine rejects an assignment to an elevator that does not exist or does not serve both the source and destination floors. This is a programming error and stops the run.
- **FIFO hall boarding & full-car bypass:** Waiting passengers at a floor board in request order until the elevator reaches capacity. A passenger left behind by a full elevator keeps their assignment and their place at the front of the queue; the engine records a `missed_pickup` event and retains the floor as a pending stop so the elevator returns on a later sweep. If a car arrives already at capacity (`load == capacity`) at a floor with `0` alighting passengers, it **bypasses the floor without stopping** (avoiding wasted door open/close dwell) and records a `missed_pickup` for each eligible waiting passenger left behind.
- **LIFO car alighting:** When multiple onboard passengers share the same destination floor, they exit in LIFO order (most recently boarded exits first), reflecting physical position near the doors.
- Capacity is enforced by the engine, never by the dispatcher.
- No passenger waits indefinitely because every elevator sweeps (LOOK), hall boarding is FIFO, pending stops are never dropped, and the workload is finite.

### Direction logic

- Each elevator follows a LOOK sweep: it keeps moving in its current direction while any pending stop (pickup or drop-off) lies ahead (including same-direction waiting passengers at its current floor), reverses when none does and pending stops remain behind, and becomes `IDLE` when it has none.
- **Initial direction from `IDLE`:** When an `IDLE` car has pending work in both directions (above and below, or both UP- and DOWN-bound waiters at its current floor), it chooses the direction with the earliest `request_tick`; if tied on earliest `request_tick`, it chooses the **shorter excursion** (smaller furthest distance in that direction, tie-break `UP`). Once `MOVING` on real requests, it never reverses mid-sweep for a closer request behind it (preventing starvation).
- **Reverse-direction pickup chasing:** An elevator may travel in one direction (e.g. UP, empty or finishing UP drop-offs) to reach a pending pickup at a higher floor whose passenger wants to go DOWN. Upon reaching the furthest pending stop in its current sweep direction (with no same-direction waiters at that floor), its departure direction reverses (to DOWN) and DOWN-bound waiting passengers board (FIFO).
- A passenger boards only if their travel direction matches the direction the elevator will leave the floor in. At a reversal floor that is the new direction.
- An elevator never reverses while a passenger on board has a destination ahead.
- **Preempting idle moves:** An elevator in `REPOSITIONING` carries no real-request commitment; the instant a passenger is assigned to it, the idle target is cancelled and the elevator follows LOOK toward the real request.

### Express elevators and vertical banking

- Each elevator has a `served_floors` set, defaulting to all floors `1..n`.
- An elevator passes through floors it does not serve without stopping.
- There are no transfers. A request that no single elevator can serve end to end is rejected at validation.
- **RTT-balanced band calculator (`compute_balanced_bands`):** For tall buildings (e.g. 40–100 floors), a helper partitions non-lobby floors across `B` vertical banks (each also serving Floor 1) to equalise `demand(bank) * RTT(bank) / cars(bank)` using standard up-peak expected stops and highest-reversal-floor formulas rather than equal floor chunks. Lower banks therefore serve more floors (short RTT, high turnover) while upper banks serve fewer floors (long express shaft run). This allows direct comparison of equal-floor banks, RTT-balanced banks and unbanded dynamic destination dispatch.

### Validation

- A row is rejected, with a reason, if its source equals its destination, a floor is out of range (`< 1` or `> n`), its time is negative or not an integer, its id repeats an earlier row's id (including earlier rejected rows), or no elevator serves both floors.
- Rejected rows are reported in the summary and event log. The run continues with the valid rows.

### Dispatchers shipped

- **Round robin (`round_robin`)**: cycles across eligible elevators serving both floors.
- **Nearest car (`nearest_car`)**: picks the closest eligible elevator, preferring one already heading the right way or idle.
- **Zone-based (`zone_based`)**: splits floors into contiguous zones (equal or RTT-balanced), keying off the non-lobby floor (`dest` if `source == 1`, `source` if `dest == 1`, else `dest`) with fallback to nearest eligible car.
- **Cost-based (`cost_based`)**: runs an exact, stop-jumping (`O(stops)`) single-car LOOK rollout under the active dwell model (`2t + n*t`), sharing the pure LOOK stop-selection logic with the engine, and minimises **marginal system-wide total time**: `(new passenger's projected total time) + (added delay to all already-assigned and onboard passengers on that elevator)`. Capacity overflow is priced at its exact multi-sweep return cost and FIFO displacement rather than a magic constant.
- **Fairness-weighted cost (`fair_cost`)**: extends `cost_based` using a configurable wait-time exponent (`fairness_exponent`, default `2.0`) and fairness weight (`fairness_weight`, $\lambda$) with scale-normalized objective $\Phi_{\lambda,\alpha}(S) = \sum T_i + \lambda \sum (w_i^\alpha / n_{\text{floors}}^{\alpha - 1})$ (`0.0` recovers `cost_based` identically), so the comparison runner can sweep $\lambda$ (or $\alpha$) and plot a scale-invariant **Fairness vs. Efficiency** Pareto frontier (mean total time vs. p95/max wait time).

### Read-Only Snapshot Contract & Strategy Lifecycle

- Dispatchers and idle policies receive a frozen `SystemSnapshot` containing: `tick`, `num_floors`, `timing` (`door_open_ticks`, `door_close_ticks`, `transfer_ticks_per_passenger`), `revealed_requests` (valid requests with `time == tick` only, ensuring zero peeking for `adaptive`), and per-elevator snapshots (`id`, `floor`, `direction`, `door_state`, `phase_ticks_remaining`, `capacity`, `served_floors`, `onboard` in boarding order for LIFO, `waiting` in FIFO order with `request_tick`, `idle_target`, `idle_since_tick`).
- When multiple requests share the same `time == t`, the snapshot is rebuilt after each binding assignment so subsequent requests at tick `t` see updated `waiting` queues.
- Both `Dispatcher` and `IdlePolicy` expose a `reset(config)` hook (default no-op), called by the engine at tick `0`, ensuring stateful strategies (`round_robin`, `adaptive`) are deterministic across repeated runs.

Ties break towards the lowest-numbered elevator. Nothing in the engine or the dispatchers uses randomness.

### Idle policies shipped

- **Stay (`stay`)**: remain where the last trip ended.
- **Return to lobby (`return_to_lobby`)**: return to floor 1.
- **Spread (`spread`)**: distribute idle elevators evenly across their served floors.
- **Adaptive (`adaptive`)**: maintains floor demand weights `w(f) = w_prior(f) + decayed_origins(f)` combining a configurable building prior (highest weight at Floor 1 lobby, optional elevated weights for hub floors like a cafeteria, small uniform baseline elsewhere) with an exponentially decayed count of observed request origin floors (strictly no peeking). Places `k` idle cars at the `(i - 0.5) / k` weighted demand quantiles (naturally stacking multiple cars at the lobby when lobby share exceeds `1/k` and centering remaining cars in active floor bands, restricted to each car's served floors). Matches idle cars to targets via sorted 1D min-distance assignment, guarded by an idle cooldown and floor deadband to prevent thrashing.

### Event log

- Holds the configuration: floors, elevator count, capacity, `door_open_ticks`, `door_close_ticks`, `transfer_ticks_per_passenger`, served floors, starting floors, idle prior weights (if any), and the dispatcher and idle policy names.
- Holds every elevator's floor, direction, door state (`IDLE`/`REPOSITIONING`/`MOVING`/`OPENING`/`ALIGHTING`/`BOARDING`/`CLOSING`) and load at every tick.
- Holds passenger events with their tick: `requested`, `assigned` (with elevator), `boarded`, `alighted`, `missed_pickup`.
- Holds rejected rows with reasons.
- Serialises to JSON for the viewer.

### Required outputs

- **Positions file**: CSV with one row per tick starting at tick `0` and one column per elevator, each cell being that elevator's floor.
- **Summary statistics**: minimum, maximum and average of wait time and of total time, printed and written to a file. Also median and 95th percentile of both, passengers carried and peak load per elevator, missed-pickup count, rejected rows with their reasons, and the share of ticks each elevator was idle (counting both `IDLE` and `REPOSITIONING` ticks—every tick the elevator is not serving real passengers).

### Comparison run

- Runs one workload under every dispatcher (and optionally sweeps idle policies, fairness weights, or express banking modes) with the same configuration.
- Outputs a formatted comparison table of summary statistics (highlighting mean total time alongside p95 and max wait for fairness vs. efficiency), an event log JSON per run, and optionally a self-contained multi-run comparison HTML viewer (`--viewer-out`) with an interactive Run A / Run B selector.

### Viewer

- Built with Three.js. Reads nothing but event logs.
- Python writes one self-contained HTML file with the event log data and the Three.js library inlined, so it opens from a double-click with no server and no network. Verified early in a browser; fallback is a documented `python -m http.server` command in the README.
- The scene is generated from the configuration. Shafts come from the elevator count: one row for small counts, two facing banks for larger ones. Floors come from the floor count. The camera is framed from the building's bounding box.
- Floors and passengers are drawn with instancing so large buildings (up to 100 floors) and heavy workloads stay smooth.
- Elevator motion is interpolated between ticks, with door-phase state reflected visually.
- Elevators are coloured by load. Passengers are coloured by their assigned elevator and shift towards red the longer they wait.
- Controls: play, pause, speed, a time scrubber, and three view modes (**3D View**, **Split**, and **2D Dashboard**).
- Analytical overlay kept prominent alongside the 3D shafts: current tick, KPI summary/deltas, live wait-time histogram, and a time–space diagram (floor against time, one line per elevator) that draws as the replay runs.
- Comparison mode shows two event logs as two buildings on one shared timeline, with multi-run payloads providing an interactive Run A / Run B algorithm selector and Swap A ↔ B toggle.
- An optional local **Studio / Launchpad** server (`python -m elevator_bus studio`, stdlib `http.server` bound to `127.0.0.1`) wraps the same viewer runtime with curated interview presets, custom CSV upload/paste, interactive Fairness Pareto sweeps, endless live-tick streaming (`SimulationSession` + `LiveFeedGenerator`), and 1-click offline HTML export.
- Express elevators visually indicate which floors they skip.

### Technology

- Python standard library only for the runtime (engine, CLI, required outputs, offline HTML viewer generator, and local Studio server). `pytest` for tests.
- The Three.js library is vendored into the repository, not loaded from a CDN.

### README

Covers how to run the code, every modelling assumption in this spec (`2t + n*t` variable dwell and how door overhead absorbs per-stop accel/decel under the 1-floor/tick rule, binding assignment, 1-indexed floors, starting floors, FIFO hall boarding vs. LIFO car alighting, adaptive idle policy prior + decay, full-elevator missed-pickup handling, validation rules, RTT-balanced express banding, no transfers), and improvements with more time (trapezoidal acceleration / high-speed express shafts, sky lobbies and transfers, predictive traffic models, passenger reneging).

## Testing Decisions

A good test asserts on what a run did, as recorded in the event log or an output, and never on engine internals. It should still pass if the engine is rewritten.

### Seam 1: simulation run (primary)

One entry point takes a configuration, a list of requests, a dispatcher and an idle policy, and returns an event log. Tests use small hand-built workloads and assert on the log:

- Every valid passenger boards and alights, on their assigned elevator.
- Load never exceeds capacity at any tick.
- No passenger boards an elevator leaving in the opposite direction, and no elevator reverses with a passenger whose destination lies ahead.
- Ticks are consecutive from `0` with no gaps, including across idle periods and empty gaps before future requests (never terminating early).
- An elevator's floor changes by at most `1` per tick, and not at all during `OPENING`/`ALIGHTING`/`BOARDING`/`CLOSING`.
- No request appears in a dispatcher's snapshot before its tick (checked with a recording dispatcher).
- Wait, travel and total times match hand-calculated values for small cases under both `2t + n*t` variable dwell and `0t` dwell, including:
  - a request arriving while the assigned car is `OPENING`/`ALIGHTING`/`BOARDING` (boards and extends dwell by `+1t`), vs. arriving during `CLOSING` (waits for next sweep),
  - an idle car assigned a passenger at its current floor.
- Hall boarding is FIFO: a passenger left by a full elevator keeps their place and boards ahead of later arrivals on the car's return.
- Car alighting is LIFO: when multiple passengers alight at the same floor under `transfer_ticks_per_passenger = 1`, the last one who boarded alights first.
- Reverse-direction pickup chasing: an elevator travels up to pick up a down-bound passenger at a higher floor, reverses there, and completes the trip.
- Idle preemption: an elevator mid-flight on an idle move immediately abandons its idle target when assigned a real request.
- An express elevator never stops at a floor it does not serve.
- Invalid rows are rejected with the right reason and the rest of the run completes.
- An invalid assignment from a dispatcher stops the run with an error.
- The same inputs produce an identical event log.

Each shipped dispatcher and idle policy is tested through this seam: all invariants hold for every one, plus targeted tests verifying each strategy's characteristic choice (e.g. `cost_based` co-destination batching & marginal externality avoidance, `fair_cost` capping max wait vs. `cost_based`, `adaptive` shifting idle targets toward observed demand without peeking and respecting cooldown/deadband, and `compute_balanced_bands` assigning more floors to lower banks than upper banks).

### Seam 2: event log to outputs

Given a fixed event log:

- The positions file has one row per tick from `0` and the right floor per elevator.
- The summary statistics match hand-calculated values (min, max, avg, median, p95, per-elevator load/passengers/idle share, missed pickups).
- The viewer data validates against the event log schema.
- The viewer's layout function returns sensible, non-overlapping shaft positions for a range of elevator counts.

There are no automated rendering tests. The viewer is checked by eye.

### Prior art

None. Green-field implementation from this spec.

## Out of Scope

- Reassigning a passenger after assignment (including as a comparison baseline, unless explicitly added later as a clearly labelled non-compliant stretch experiment).
- Transfers between elevators and sky lobbies.
- Variable top speed / trapezoidal acceleration curves (the model fixes `1` floor per tick; per-stop accel/decel is absorbed into door open/close overhead).
- Syncing to real clock time.
- Passengers changing or cancelling a request.
- Group requests, priority passengers and accessibility modes.
- Machine-learning or offline-trained dispatchers.
- Automated rendering tests for the viewer.
- Creating or publishing the GitHub repository.
- Packaging for distribution.

## Further Notes

- **Build order matters.** A heavy viewer on a thin engine is brittle. Finish Phase 1 (engine, required outputs, invariants and tests) first, then Phase 2 (all dispatchers, idle policies, balanced-band helper, workload generators and comparison runner), then Phase 3 (viewer).
- **Possible stretch.** A clearly labelled non-compliant "reassignment allowed" mode would quantify what binding destination-dispatch assignment costs in wait time.
