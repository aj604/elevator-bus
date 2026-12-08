"""Deterministic, seeded workload generators for realistic elevator traffic regimes."""

from __future__ import annotations

import math
import random
from collections.abc import Callable, Iterable, Mapping, Sequence
from types import MappingProxyType
from typing import Any

from elevator_bus.models import Request, SimulationConfig

_WeightedPool = tuple[tuple[int, ...], tuple[float, ...] | None]

LIVE_FEED_MODES: tuple[str, ...] = (
    "random",
    "up_peak",
    "down_peak",
    "midday_interfloor",
)


def _validate_int(name: str, value: Any, *, minimum: int) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < minimum:
        raise ValueError(f"{name} must be an integer >= {minimum}, got {value!r}")
    return value


def _validate_seed(seed: Any) -> int:
    if not isinstance(seed, int) or isinstance(seed, bool):
        raise ValueError(f"seed must be an integer, got {seed!r}")
    return seed


def _make_rng(seed: int) -> random.Random:
    # CPython's random.Random(int) hashes abs(seed), so +n and -n collide.
    # Zigzag-encode signed ints bijectively onto non-negative ints before seeding.
    encoded = (seed << 1) if seed >= 0 else ((-seed) << 1) - 1
    return random.Random(encoded)


def _validate_share(name: str, value: Any) -> float:
    if (
        not isinstance(value, (int, float))
        or isinstance(value, bool)
        or not math.isfinite(value)
        or value < 0.0
        or value > 1.0
    ):
        raise ValueError(f"{name} must be a finite number in [0.0, 1.0], got {value!r}")
    return float(value)


def _validate_id_prefix(id_prefix: Any) -> str:
    if not isinstance(id_prefix, str) or not id_prefix.strip():
        raise ValueError(f"id_prefix must be a non-empty string, got {id_prefix!r}")
    return id_prefix.strip()


def _validate_floor_weights(
    name: str,
    weights: Mapping[int, float] | None,
    num_floors: int,
) -> dict[int, float] | None:
    if weights is None:
        return None
    if not isinstance(weights, Mapping):
        raise ValueError(f"{name} must be a mapping of floor -> weight, got {type(weights).__name__}")
    validated: dict[int, float] = {}
    for floor, weight in weights.items():
        if not isinstance(floor, int) or isinstance(floor, bool) or floor < 1 or floor > num_floors:
            raise ValueError(f"{name} floor {floor!r} out of range 1..{num_floors}")
        if (
            not isinstance(weight, (int, float))
            or isinstance(weight, bool)
            or not math.isfinite(weight)
            or weight < 0.0
        ):
            raise ValueError(
                f"{name}[{floor}]={weight!r} must be a finite non-negative number"
            )
        validated[floor] = float(weight)
    return validated


def _build_reachability(
    num_floors: int,
    served_floors: Sequence[Iterable[int]] | None,
) -> dict[int, tuple[int, ...]]:
    """Map each floor `1..num_floors` to sorted floors reachable on a single elevator."""
    if served_floors is None:
        all_floors = tuple(range(1, num_floors + 1))
        return {
            f: tuple(d for d in all_floors if d != f)
            for f in all_floors
        }

    served_list = list(served_floors)
    if not served_list:
        raise ValueError("served_floors cannot be empty when provided")

    served_sets: list[frozenset[int]] = []
    for idx, raw_floors in enumerate(served_list):
        floors: set[int] = set()
        for fl in raw_floors:
            if not isinstance(fl, int) or isinstance(fl, bool) or fl < 1 or fl > num_floors:
                raise ValueError(
                    f"served_floors[{idx}] contains out-of-range floor {fl!r}"
                )
            floors.add(fl)
        if not floors:
            raise ValueError(f"served_floors[{idx}] cannot be empty")
        served_sets.append(frozenset(floors))

    adj: dict[int, set[int]] = {f: set() for f in range(1, num_floors + 1)}
    for fs in served_sets:
        if len(fs) >= 2:
            for f in fs:
                adj[f].update(fs)
                adj[f].discard(f)

    reachable = {f: tuple(sorted(neighbors)) for f, neighbors in adj.items()}
    if not any(reachable.values()):
        raise ValueError(
            "served_floors does not permit any valid trip (every elevator serves fewer than 2 floors)"
        )
    return reachable


def _build_weighted_pool(
    candidates: Iterable[int],
    weights_map: Mapping[int, float] | None,
    *,
    default_weight: float = 1.0,
) -> _WeightedPool:
    """Filter sorted candidates to positive weights and return `(items, weights_or_None)`."""
    ordered = tuple(sorted(candidates))
    if not ordered:
        return ((), None)
    if weights_map is None:
        return (ordered, None)

    kept_items: list[int] = []
    kept_weights: list[float] = []
    for item in ordered:
        w = weights_map.get(item, default_weight)
        if w > 0.0:
            kept_items.append(item)
            kept_weights.append(w)
    if not kept_items:
        return ((), None)

    # Scale by max first to prevent overflow (e.g. 1e308) and subnormal underflow/skew (e.g. 5e-324).
    max_w = max(kept_weights)
    scaled = [w / max_w for w in kept_weights]
    total = math.fsum(scaled)
    normalized = tuple(s / total for s in scaled)
    return (tuple(kept_items), normalized)


def _sample_pool(rng: random.Random, pool: _WeightedPool) -> int:
    items, weights = pool
    if weights is None:
        return rng.choice(items)
    return rng.choices(items, weights=weights, k=1)[0]


def _sample_uniform_times(rng: random.Random, num_requests: int, duration: int) -> list[int]:
    if duration == 0:
        return [0] * num_requests
    return sorted(rng.randint(0, duration) for _ in range(num_requests))


def _sample_wave_times(
    rng: random.Random,
    num_requests: int,
    duration: int,
    burst_waves: int,
) -> list[int]:
    if duration == 0 or burst_waves == 1:
        return _sample_uniform_times(rng, num_requests, duration)

    centers = tuple((k + 0.5) * duration / burst_waves for k in range(burst_waves))
    sigma = max(1.0, duration / (burst_waves * 4.0))
    times: list[int] = []
    for _ in range(num_requests):
        if rng.random() < 0.7:
            center = rng.choice(centers)
            t = round(rng.gauss(center, sigma))
            times.append(max(0, min(duration, t)))
        else:
            times.append(rng.randint(0, duration))
    times.sort()
    return times


def generate_up_peak(
    *,
    num_floors: int = 12,
    num_requests: int = 100,
    duration: int = 300,
    seed: int = 0,
    lobby_share: float = 0.85,
    floor_weights: Mapping[int, float] | None = None,
    served_floors: Sequence[Iterable[int]] | None = None,
    id_prefix: str = "up",
) -> list[Request]:
    """Generate a morning up-peak workload dominated by lobby-to-upper-floor trips.

    Args:
        num_floors: Total building floors (`>= 2`), 1-indexed with Floor 1 as lobby.
        num_requests: Number of requests to generate (`>= 0`).
        duration: Maximum arrival tick (`>= 0`); ticks are sampled in `[0, duration]`.
        seed: Deterministic RNG seed.
        lobby_share: Probability in `[0.0, 1.0]` that a request originates at Floor 1.
        floor_weights: Optional per-floor relative demand weights. Unmentioned floors
            default to `1.0`; setting a floor to `0.0` excludes it.
        served_floors: Optional express elevator floor sets. When supplied, every
            generated `(source, dest)` pair is served by at least one elevator.
        id_prefix: Prefix for unique string passenger IDs (`f"{id_prefix}-{i}"`).
    """
    num_floors = _validate_int("num_floors", num_floors, minimum=2)
    num_requests = _validate_int("num_requests", num_requests, minimum=0)
    duration = _validate_int("duration", duration, minimum=0)
    seed = _validate_seed(seed)
    lobby_share = _validate_share("lobby_share", lobby_share)
    prefix = _validate_id_prefix(id_prefix)
    weights = _validate_floor_weights("floor_weights", floor_weights, num_floors)
    reachable = _build_reachability(num_floors, served_floors)
    rng = _make_rng(seed)
    sampler = _build_up_peak_sampler(rng, num_floors, reachable, weights, lobby_share)

    if num_requests == 0:
        return []

    times = _sample_uniform_times(rng, num_requests, duration)
    return [
        Request(time=tick, id=f"{prefix}-{idx}", source=source, dest=dest)
        for idx, tick in enumerate(times, start=1)
        for source, dest in (sampler(),)
    ]


def generate_down_peak(
    *,
    num_floors: int = 12,
    num_requests: int = 100,
    duration: int = 300,
    seed: int = 0,
    lobby_share: float = 0.85,
    floor_weights: Mapping[int, float] | None = None,
    served_floors: Sequence[Iterable[int]] | None = None,
    id_prefix: str = "down",
) -> list[Request]:
    """Generate an evening down-peak workload converging from upper floors to Floor 1.

    Args:
        num_floors: Total building floors (`>= 2`), 1-indexed with Floor 1 as lobby.
        num_requests: Number of requests to generate (`>= 0`).
        duration: Maximum arrival tick (`>= 0`); ticks are sampled in `[0, duration]`.
        seed: Deterministic RNG seed.
        lobby_share: Probability in `[0.0, 1.0]` that a request terminates at Floor 1.
        floor_weights: Optional per-floor relative demand weights. Unmentioned floors
            default to `1.0`; setting a floor to `0.0` excludes it.
        served_floors: Optional express elevator floor sets. When supplied, every
            generated `(source, dest)` pair is served by at least one elevator.
        id_prefix: Prefix for unique string passenger IDs (`f"{id_prefix}-{i}"`).
    """
    num_floors = _validate_int("num_floors", num_floors, minimum=2)
    num_requests = _validate_int("num_requests", num_requests, minimum=0)
    duration = _validate_int("duration", duration, minimum=0)
    seed = _validate_seed(seed)
    lobby_share = _validate_share("lobby_share", lobby_share)
    prefix = _validate_id_prefix(id_prefix)
    weights = _validate_floor_weights("floor_weights", floor_weights, num_floors)
    reachable = _build_reachability(num_floors, served_floors)
    rng = _make_rng(seed)
    sampler = _build_down_peak_sampler(rng, num_floors, reachable, weights, lobby_share)

    if num_requests == 0:
        return []

    times = _sample_uniform_times(rng, num_requests, duration)
    return [
        Request(time=tick, id=f"{prefix}-{idx}", source=source, dest=dest)
        for idx, tick in enumerate(times, start=1)
        for source, dest in (sampler(),)
    ]


def generate_midday_interfloor(
    *,
    num_floors: int = 12,
    num_requests: int = 120,
    duration: int = 400,
    seed: int = 0,
    hub_weights: Mapping[int, float] | None = None,
    hub_share: float = 0.45,
    lobby_share: float = 0.20,
    served_floors: Sequence[Iterable[int]] | None = None,
    id_prefix: str = "mid",
) -> list[Request]:
    """Generate a midday inter-floor workload with configurable hub/cafeteria traffic.

    Args:
        num_floors: Total building floors (`>= 2`), 1-indexed with Floor 1 as lobby.
        num_requests: Number of requests to generate (`>= 0`).
        duration: Maximum arrival tick (`>= 0`); ticks are sampled in `[0, duration]`.
        seed: Deterministic RNG seed.
        hub_weights: Optional mapping of hub floor -> relative weight (e.g.
            `{6: 3.0, 9: 1.0}` for a cafeteria and conference floor). When `None`,
            defaults to a single mid-building hub floor near `num_floors // 2`. Pass
            an empty mapping `{}` to disable hub concentration.
        hub_share: Probability in `[0.0, 1.0]` that a request travels to or from a hub.
            Non-lobby hubs pair with reachable non-lobby floors whenever available so
            the hub branch does not inflate `lobby_share`.
        lobby_share: Probability in `[0.0, 1.0]` that a request travels to or from Floor 1
            (exact when non-lobby hubs and inter-floor pairs exist and Floor 1 is not a hub).
            Must satisfy `hub_share + lobby_share <= 1.0`.
        served_floors: Optional express elevator floor sets. When supplied, every
            generated `(source, dest)` pair is served by at least one elevator.
        id_prefix: Prefix for unique string passenger IDs (`f"{id_prefix}-{i}"`).
    """
    num_floors = _validate_int("num_floors", num_floors, minimum=2)
    num_requests = _validate_int("num_requests", num_requests, minimum=0)
    duration = _validate_int("duration", duration, minimum=0)
    seed = _validate_seed(seed)
    hub_share = _validate_share("hub_share", hub_share)
    lobby_share = _validate_share("lobby_share", lobby_share)
    if hub_share + lobby_share > 1.0 + 1e-12:
        raise ValueError(
            f"hub_share ({hub_share}) + lobby_share ({lobby_share}) must be <= 1.0"
        )
    prefix = _validate_id_prefix(id_prefix)
    validated_hubs = _validate_floor_weights("hub_weights", hub_weights, num_floors)
    reachable = _build_reachability(num_floors, served_floors)
    rng = _make_rng(seed)
    sampler = _build_midday_sampler(
        rng, num_floors, reachable, validated_hubs, hub_share, lobby_share
    )

    if num_requests == 0:
        return []

    times = _sample_uniform_times(rng, num_requests, duration)
    return [
        Request(time=tick, id=f"{prefix}-{idx}", source=source, dest=dest)
        for idx, tick in enumerate(times, start=1)
        for source, dest in (sampler(),)
    ]


def generate_tall_building_stress(
    *,
    num_floors: int = 60,
    num_requests: int = 400,
    duration: int = 600,
    seed: int = 0,
    up_share: float = 0.85,
    interfloor_share: float = 0.0,
    burst_waves: int = 3,
    floor_weights: Mapping[int, float] | None = None,
    served_floors: Sequence[Iterable[int]] | None = None,
    id_prefix: str = "tall",
) -> list[Request]:
    """Generate a high-rise stress workload for 40-100 floor banking comparisons.

    By default (`interfloor_share=0.0`), every trip is lobby-anchored (`1 <-> upper`),
    so the exact same workload runs with zero rejected requests across equal floor
    bands, RTT-balanced express bands, and unbanded destination dispatch.

    Args:
        num_floors: Total building floors (`>= 2`, default `60` for high-rise benchmarks).
        num_requests: Number of requests to generate (`>= 0`).
        duration: Maximum arrival tick (`>= 0`); ticks are sampled in `[0, duration]`.
        seed: Deterministic RNG seed.
        up_share: Probability in `[0.0, 1.0]` that a lobby-anchored trip goes up
            (`1 -> upper`) rather than down (`upper -> 1`).
        interfloor_share: Probability in `[0.0, 1.0]` of non-lobby inter-floor trips
            (default `0.0` for universal express-bank compatibility).
        burst_waves: Number of arrival surge waves across `duration` (`>= 1`).
        floor_weights: Optional per-floor relative demand weights. Unmentioned floors
            default to `1.0`; setting a floor to `0.0` excludes it.
        served_floors: Optional express elevator floor sets. When supplied, every
            generated `(source, dest)` pair is served by at least one elevator.
        id_prefix: Prefix for unique string passenger IDs (`f"{id_prefix}-{i}"`).
    """
    num_floors = _validate_int("num_floors", num_floors, minimum=2)
    num_requests = _validate_int("num_requests", num_requests, minimum=0)
    duration = _validate_int("duration", duration, minimum=0)
    seed = _validate_seed(seed)
    up_share = _validate_share("up_share", up_share)
    interfloor_share = _validate_share("interfloor_share", interfloor_share)
    burst_waves = _validate_int("burst_waves", burst_waves, minimum=1)
    prefix = _validate_id_prefix(id_prefix)
    weights = _validate_floor_weights("floor_weights", floor_weights, num_floors)
    reachable = _build_reachability(num_floors, served_floors)

    lobby_upper_pool = _build_weighted_pool(reachable[1], weights, default_weight=1.0)
    if interfloor_share < 1.0 and not lobby_upper_pool[0]:
        raise ValueError(
            "Lobby floor 1 has no servable upper floors with positive weight under this configuration"
        )

    inter_dest_pools: dict[int, _WeightedPool] = {}
    for floor in range(2, num_floors + 1):
        non_lobby = [d for d in reachable[floor] if d != 1]
        dest_pool = _build_weighted_pool(non_lobby, weights, default_weight=1.0)
        if dest_pool[0]:
            inter_dest_pools[floor] = dest_pool
    inter_origin_pool = _build_weighted_pool(inter_dest_pools.keys(), weights, default_weight=1.0)
    if interfloor_share > 0.0 and not inter_origin_pool[0]:
        raise ValueError(
            "interfloor_share > 0 requires at least one servable non-lobby floor pair with positive weight"
        )

    if num_requests == 0:
        return []

    rng = _make_rng(seed)
    times = _sample_wave_times(rng, num_requests, duration, burst_waves)
    requests: list[Request] = []
    for idx, tick in enumerate(times, start=1):
        if interfloor_share == 1.0 or (
            interfloor_share > 0.0 and rng.random() < interfloor_share
        ):
            source = _sample_pool(rng, inter_origin_pool)
            dest = _sample_pool(rng, inter_dest_pools[source])
        else:
            upper = _sample_pool(rng, lobby_upper_pool)
            if up_share == 1.0 or (up_share > 0.0 and rng.random() < up_share):
                source, dest = 1, upper
            else:
                source, dest = upper, 1
        requests.append(Request(time=tick, id=f"{prefix}-{idx}", source=source, dest=dest))
    return requests


WORKLOAD_GENERATORS: Mapping[str, Callable[..., list[Request]]] = MappingProxyType(
    {
        "up_peak": generate_up_peak,
        "down_peak": generate_down_peak,
        "midday_interfloor": generate_midday_interfloor,
        "tall_building_stress": generate_tall_building_stress,
    }
)


def list_workload_regimes() -> tuple[str, ...]:
    """Return the canonical names of all built-in seeded workload regimes."""
    return tuple(WORKLOAD_GENERATORS)


def generate_workload(regime: str, /, **kwargs: Any) -> list[Request]:
    """Generate a deterministic workload by canonical regime name."""
    try:
        generator = WORKLOAD_GENERATORS[regime]
    except KeyError as exc:
        valid = ", ".join(WORKLOAD_GENERATORS)
        raise ValueError(f"Unknown workload regime {regime!r}; expected one of: {valid}") from exc
    return generator(**kwargs)


MAX_LIVE_ARRIVAL_RATE: float = 1000.0


def _validate_rate(name: str, value: Any) -> float:
    if (
        not isinstance(value, (int, float))
        or isinstance(value, bool)
        or not math.isfinite(value)
        or value < 0.0
        or value > MAX_LIVE_ARRIVAL_RATE
    ):
        raise ValueError(
            f"{name} must be a finite number in [0.0, {MAX_LIVE_ARRIVAL_RATE:g}], got {value!r}"
        )
    return float(value)


def _sample_poisson(rng: random.Random, lam: float) -> int:
    """Sample an exact Poisson(`lam`) variate using Knuth's step-scaled algorithm."""
    lam = _validate_rate("lam", lam)
    if lam <= 0.0:
        return 0
    step = 30.0
    lam_left = lam
    k = 0
    p = 1.0
    while True:
        k += 1
        p *= rng.random()
        while p < 1.0 and lam_left > 0.0:
            if lam_left > step:
                p *= math.exp(step)
                lam_left -= step
            else:
                p *= math.exp(lam_left)
                lam_left = 0.0
        if p <= 1.0:
            return k - 1


def _intersect_reachabilities(
    num_floors: int,
    served_floors_list: Sequence[Sequence[Iterable[int]] | None],
) -> dict[int, tuple[int, ...]]:
    """Intersect single-elevator trip reachability across one or more served_floors specs."""
    common = _build_reachability(num_floors, served_floors_list[0])
    for sf in served_floors_list[1:]:
        other = _build_reachability(num_floors, sf)
        other_sets = {f: frozenset(ds) for f, ds in other.items()}
        common = {
            f: tuple(d for d in common[f] if d in other_sets[f])
            for f in range(1, num_floors + 1)
        }
    if not any(common.values()):
        raise ValueError("Intersected served_floors do not permit any valid trip")
    return common


def _build_random_sampler(
    rng: random.Random,
    num_floors: int,
    reachable: Mapping[int, tuple[int, ...]],
    weights: Mapping[int, float] | None,
) -> Callable[[], tuple[int, int]]:
    dest_pools: dict[int, _WeightedPool] = {}
    for floor in range(1, num_floors + 1):
        pool = _build_weighted_pool(reachable[floor], weights, default_weight=1.0)
        if pool[0]:
            dest_pools[floor] = pool
    origin_pool = _build_weighted_pool(dest_pools.keys(), weights, default_weight=1.0)
    if not origin_pool[0]:
        raise ValueError("No servable floor pair with positive weight exists for random mode")

    def _sample() -> tuple[int, int]:
        source = _sample_pool(rng, origin_pool)
        dest = _sample_pool(rng, dest_pools[source])
        return source, dest

    return _sample


def _build_up_peak_sampler(
    rng: random.Random,
    num_floors: int,
    reachable: Mapping[int, tuple[int, ...]],
    weights: Mapping[int, float] | None,
    lobby_share: float,
) -> Callable[[], tuple[int, int]]:
    lobby_dest_pool = _build_weighted_pool(reachable[1], weights, default_weight=1.0)
    if lobby_share > 0.0 and not lobby_dest_pool[0]:
        raise ValueError(
            "Lobby floor 1 has no servable destinations with positive weight under this configuration"
        )

    bg_dest_pools: dict[int, _WeightedPool] = {}
    for floor in range(2, num_floors + 1):
        dest_pool = _build_weighted_pool(reachable[floor], weights, default_weight=1.0)
        if dest_pool[0]:
            bg_dest_pools[floor] = dest_pool
    bg_origin_pool = _build_weighted_pool(bg_dest_pools.keys(), weights, default_weight=1.0)
    if lobby_share < 1.0 and not bg_origin_pool[0]:
        raise ValueError(
            "No non-lobby origin has a servable destination with positive weight for background traffic"
        )

    def _sample() -> tuple[int, int]:
        if lobby_share == 1.0 or (lobby_share > 0.0 and rng.random() < lobby_share):
            return 1, _sample_pool(rng, lobby_dest_pool)
        source = _sample_pool(rng, bg_origin_pool)
        return source, _sample_pool(rng, bg_dest_pools[source])

    return _sample


def _build_down_peak_sampler(
    rng: random.Random,
    num_floors: int,
    reachable: Mapping[int, tuple[int, ...]],
    weights: Mapping[int, float] | None,
    lobby_share: float,
) -> Callable[[], tuple[int, int]]:
    lobby_origin_pool = _build_weighted_pool(reachable[1], weights, default_weight=1.0)
    if lobby_share > 0.0 and not lobby_origin_pool[0]:
        raise ValueError(
            "No upper floor with positive weight can reach lobby floor 1 under this configuration"
        )

    bg_dest_pools: dict[int, _WeightedPool] = {}
    for floor in range(1, num_floors + 1):
        upper_dests = [d for d in reachable[floor] if d != 1]
        dest_pool = _build_weighted_pool(upper_dests, weights, default_weight=1.0)
        if dest_pool[0]:
            bg_dest_pools[floor] = dest_pool
    bg_origin_pool = _build_weighted_pool(bg_dest_pools.keys(), weights, default_weight=1.0)
    if lobby_share < 1.0 and not bg_origin_pool[0]:
        raise ValueError(
            "No servable non-lobby-destined trip with positive weight exists for background traffic"
        )

    def _sample() -> tuple[int, int]:
        if lobby_share == 1.0 or (lobby_share > 0.0 and rng.random() < lobby_share):
            return _sample_pool(rng, lobby_origin_pool), 1
        source = _sample_pool(rng, bg_origin_pool)
        return source, _sample_pool(rng, bg_dest_pools[source])

    return _sample


def _build_midday_sampler(
    rng: random.Random,
    num_floors: int,
    reachable: Mapping[int, tuple[int, ...]],
    validated_hubs: Mapping[int, float] | None,
    hub_share: float,
    lobby_share: float,
) -> Callable[[], tuple[int, int]]:
    effective_hub_share = hub_share
    if validated_hubs is None:
        servable_non_lobby = [f for f in range(2, num_floors + 1) if reachable[f]]
        target_mid = max(2, num_floors // 2)
        default_hub = min(servable_non_lobby, key=lambda f: (abs(f - target_mid), f))
        resolved_hubs: Mapping[int, float] = {default_hub: 1.0}
    elif not validated_hubs:
        effective_hub_share = 0.0
        resolved_hubs = {}
    else:
        resolved_hubs = validated_hubs

    hub_candidates = [h for h in resolved_hubs if reachable[h]]
    hub_pool = _build_weighted_pool(hub_candidates, resolved_hubs, default_weight=0.0)
    if effective_hub_share > 0.0 and not hub_pool[0]:
        raise ValueError(
            "hub_weights contains no servable floor with positive weight under this configuration"
        )
    hub_partners: dict[int, tuple[int, ...]] = {}
    for hub in hub_pool[0]:
        if hub == 1:
            hub_partners[hub] = reachable[hub]
        else:
            non_lobby_partners = tuple(d for d in reachable[hub] if d != 1)
            hub_partners[hub] = non_lobby_partners if non_lobby_partners else reachable[hub]

    effective_lobby_share = lobby_share
    if effective_lobby_share > 0.0 and not reachable[1]:
        if effective_hub_share == 0.0 and effective_lobby_share >= 1.0 - 1e-12:
            raise ValueError(
                "Lobby floor 1 is not served by any elevator with at least two floors"
            )
        effective_lobby_share = 0.0

    interfloor_dests: dict[int, tuple[int, ...]] = {}
    for floor in range(2, num_floors + 1):
        non_lobby = tuple(d for d in reachable[floor] if d != 1)
        if non_lobby:
            interfloor_dests[floor] = non_lobby
    if not interfloor_dests:
        interfloor_dests = {f: ds for f, ds in reachable.items() if ds}
    interfloor_origins = tuple(sorted(interfloor_dests))

    lobby_cutoff = (
        1.0
        if effective_hub_share + effective_lobby_share >= 1.0 - 1e-12
        else effective_hub_share + effective_lobby_share
    )

    def _sample() -> tuple[int, int]:
        u = rng.random()
        if u < effective_hub_share:
            hub = _sample_pool(rng, hub_pool)
            partner = rng.choice(hub_partners[hub])
            return (partner, hub) if rng.random() < 0.5 else (hub, partner)
        if u < lobby_cutoff:
            other = rng.choice(reachable[1])
            return (1, other) if rng.random() < 0.5 else (other, 1)
        source = rng.choice(interfloor_origins)
        return source, rng.choice(interfloor_dests[source])

    return _sample


class LiveFeedGenerator:
    """Deterministic endless tick-by-tick passenger stream generator.

    Produces Poisson-distributed passenger arrivals per tick in one of four modes
    (``"random"``, ``"up_peak"``, ``"down_peak"``, ``"midday_interfloor"``) and
    supports live ``set_arrival_rate`` and ``set_mode`` updates without resetting
    stream state or passenger ID sequencing.
    """

    def __init__(
        self,
        num_floors: int = 12,
        *,
        mode: str = "random",
        arrival_rate: float = 0.5,
        seed: int = 0,
        served_floors: Sequence[Iterable[int]] | None = None,
        intersect_served_floors: Sequence[Iterable[int]] | None = None,
        floor_weights: Mapping[int, float] | None = None,
        hub_weights: Mapping[int, float] | None = None,
        peak_lobby_share: float = 0.85,
        midday_hub_share: float = 0.45,
        midday_lobby_share: float = 0.20,
        id_prefix: str = "live",
    ) -> None:
        validated_floors = _validate_int("num_floors", num_floors, minimum=2)
        specs: list[Sequence[Iterable[int]] | None] = [served_floors]
        if intersect_served_floors is not None:
            specs.append(intersect_served_floors)
        reachable = _intersect_reachabilities(validated_floors, specs)
        self._init_with_reachability(
            num_floors=validated_floors,
            reachable=reachable,
            mode=mode,
            arrival_rate=arrival_rate,
            seed=seed,
            floor_weights=floor_weights,
            hub_weights=hub_weights,
            peak_lobby_share=peak_lobby_share,
            midday_hub_share=midday_hub_share,
            midday_lobby_share=midday_lobby_share,
            id_prefix=id_prefix,
        )

    @classmethod
    def from_configs(
        cls,
        *configs: SimulationConfig,
        mode: str = "random",
        arrival_rate: float = 0.5,
        seed: int = 0,
        floor_weights: Mapping[int, float] | None = None,
        hub_weights: Mapping[int, float] | None = None,
        peak_lobby_share: float = 0.85,
        midday_hub_share: float = 0.45,
        midday_lobby_share: float = 0.20,
        id_prefix: str = "live",
    ) -> LiveFeedGenerator:
        """Build a LiveFeedGenerator whose trips are reachable under every given config."""
        if not configs:
            raise ValueError("from_configs requires at least one SimulationConfig")
        for idx, cfg in enumerate(configs):
            if not isinstance(cfg, SimulationConfig):
                raise TypeError(
                    f"configs[{idx}] must be a SimulationConfig, got {type(cfg).__name__}"
                )
        num_floors = configs[0].num_floors
        for idx, cfg in enumerate(configs[1:], start=1):
            if cfg.num_floors != num_floors:
                raise ValueError(
                    f"All configs must have the same num_floors: configs[0] has {num_floors}, "
                    f"configs[{idx}] has {cfg.num_floors}"
                )
        reachable = _intersect_reachabilities(
            num_floors, [cfg.served_floors for cfg in configs]
        )
        instance = cls.__new__(cls)
        instance._init_with_reachability(
            num_floors=num_floors,
            reachable=reachable,
            mode=mode,
            arrival_rate=arrival_rate,
            seed=seed,
            floor_weights=floor_weights,
            hub_weights=hub_weights,
            peak_lobby_share=peak_lobby_share,
            midday_hub_share=midday_hub_share,
            midday_lobby_share=midday_lobby_share,
            id_prefix=id_prefix,
        )
        return instance

    def _init_with_reachability(
        self,
        *,
        num_floors: int,
        reachable: dict[int, tuple[int, ...]],
        mode: str,
        arrival_rate: float,
        seed: int,
        floor_weights: Mapping[int, float] | None,
        hub_weights: Mapping[int, float] | None,
        peak_lobby_share: float,
        midday_hub_share: float,
        midday_lobby_share: float,
        id_prefix: str,
    ) -> None:
        self._num_floors = num_floors
        self._reachable = reachable
        self._seed = _validate_seed(seed)
        self._rng = _make_rng(self._seed)
        self._arrival_rate = _validate_rate("arrival_rate", arrival_rate)
        self._id_prefix = _validate_id_prefix(id_prefix)
        self._floor_weights = _validate_floor_weights("floor_weights", floor_weights, num_floors)
        self._hub_weights = _validate_floor_weights("hub_weights", hub_weights, num_floors)
        self._peak_lobby_share = _validate_share("peak_lobby_share", peak_lobby_share)
        self._midday_hub_share = _validate_share("midday_hub_share", midday_hub_share)
        self._midday_lobby_share = _validate_share("midday_lobby_share", midday_lobby_share)
        if self._midday_hub_share + self._midday_lobby_share > 1.0 + 1e-12:
            raise ValueError(
                f"midday_hub_share ({self._midday_hub_share}) + "
                f"midday_lobby_share ({self._midday_lobby_share}) must be <= 1.0"
            )
        self._next_seq = 0
        self._samplers: dict[str, Callable[[], tuple[int, int]]] = {}
        self._mode = ""
        self.set_mode(mode)

    @property
    def num_floors(self) -> int:
        return self._num_floors

    @property
    def mode(self) -> str:
        return self._mode

    @property
    def arrival_rate(self) -> float:
        return self._arrival_rate

    @property
    def seed(self) -> int:
        return self._seed

    @property
    def generated_count(self) -> int:
        return self._next_seq

    @property
    def reachable_floors(self) -> Mapping[int, tuple[int, ...]]:
        return MappingProxyType(self._reachable)

    def _get_or_build_sampler(self, mode: str) -> Callable[[], tuple[int, int]]:
        if mode in self._samplers:
            return self._samplers[mode]
        if mode == "random":
            sampler = _build_random_sampler(
                self._rng, self._num_floors, self._reachable, self._floor_weights
            )
        elif mode == "up_peak":
            sampler = _build_up_peak_sampler(
                self._rng,
                self._num_floors,
                self._reachable,
                self._floor_weights,
                self._peak_lobby_share,
            )
        elif mode == "down_peak":
            sampler = _build_down_peak_sampler(
                self._rng,
                self._num_floors,
                self._reachable,
                self._floor_weights,
                self._peak_lobby_share,
            )
        elif mode == "midday_interfloor":
            sampler = _build_midday_sampler(
                self._rng,
                self._num_floors,
                self._reachable,
                self._hub_weights,
                self._midday_hub_share,
                self._midday_lobby_share,
            )
        else:
            valid = ", ".join(LIVE_FEED_MODES)
            raise ValueError(f"Unknown live feed mode {mode!r}; expected one of: {valid}")
        self._samplers[mode] = sampler
        return sampler

    def set_arrival_rate(self, rate: float) -> None:
        """Update expected passengers per tick mid-stream without resetting state."""
        self._arrival_rate = _validate_rate("arrival_rate", rate)

    def set_mode(self, mode: str) -> None:
        """Switch traffic regime mid-stream without resetting RNG state or IDs."""
        if not isinstance(mode, str) or mode not in LIVE_FEED_MODES:
            valid = ", ".join(LIVE_FEED_MODES)
            raise ValueError(f"Unknown live feed mode {mode!r}; expected one of: {valid}")
        self._get_or_build_sampler(mode)
        self._mode = mode

    def next_tick(self, tick: int) -> tuple[Request, ...]:
        """Generate the passenger requests arriving at `tick`."""
        validated_tick = _validate_int("tick", tick, minimum=0)
        count = _sample_poisson(self._rng, self._arrival_rate)
        if count == 0:
            return ()
        sampler = self._samplers[self._mode]
        requests: list[Request] = []
        for _ in range(count):
            self._next_seq += 1
            source, dest = sampler()
            requests.append(
                Request(
                    time=validated_tick,
                    id=f"{self._id_prefix}-{self._next_seq}",
                    source=source,
                    dest=dest,
                )
            )
        return tuple(requests)
