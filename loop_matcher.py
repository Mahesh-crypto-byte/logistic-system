"""Configurable Loop Load matching, ranking, delay-recheck, and replacement engine."""

from __future__ import annotations

import math
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Optional


@dataclass(frozen=True)
class LoopConfig:
    """Configurable business rules and limits for Loop Load chaining."""

    max_deadhead_km: float = 50.0
    max_legs: int = 3
    average_speed_kmh: float = 45.0
    default_loading_minutes: int = 60
    flexible_discount_pct: float = 12.0
    flexible_grace_minutes: int = 120


DEFAULT_LOOP_CONFIG = LoopConfig()


def parse_iso_dt(value: str) -> datetime:
    """Parse an ISO-8601 timestamp string into a UTC-aware datetime."""
    cleaned = str(value or "").strip()
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    dt = datetime.fromisoformat(cleaned)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance in kilometers between two lat/lon points."""
    r = 6371.0
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    a = (
        math.sin(dphi / 2.0) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2.0) ** 2
    )
    return round(2.0 * r * math.atan2(math.sqrt(a), math.sqrt(1.0 - a)), 1)


def load_hub_map(conn: sqlite3.Connection) -> dict[str, tuple[float, float]]:
    """Load hub coordinates keyed by lowercase hub name."""
    rows = conn.execute("SELECT hub_name, latitude, longitude FROM hub_coordinates").fetchall()
    return {
        row["hub_name"].strip().lower(): (float(row["latitude"]), float(row["longitude"]))
        for row in rows
    }


def distance_between_hubs(
    hub_a: str, hub_b: str, hub_map: dict[str, tuple[float, float]]
) -> Optional[float]:
    """Return distance in km between two hubs, or None if coordinates are unknown."""
    a = hub_a.strip().lower()
    b = hub_b.strip().lower()
    if not a or not b:
        return None
    if a == b:
        return 0.0
    # Treat JNPT and JNPA as the same port hub
    if {a, b} == {"jnpt", "jnpa"}:
        return 0.0
    coord_a = hub_map.get(a)
    coord_b = hub_map.get(b)
    if not coord_a or not coord_b:
        return None
    return haversine_km(coord_a[0], coord_a[1], coord_b[0], coord_b[1])


def _split_tokens(csv_str: str) -> set[str]:
    return {tok.strip().lower() for tok in str(csv_str or "").split(",") if tok.strip()}


def check_leg_compatibility(
    vehicle: dict[str, Any],
    prev_drop_location: str,
    prev_drop_time: datetime,
    candidate: dict[str, Any],
    hub_map: dict[str, tuple[float, float]],
    config: LoopConfig = DEFAULT_LOOP_CONFIG,
    prev_loading_minutes: int = 0,
) -> Optional[dict[str, Any]]:
    """Validate all matching rules for attaching `candidate` after `prev_drop_location`.

    Returns enriched leg metrics if valid, or None if any rule fails.
    """
    empty_km = distance_between_hubs(
        prev_drop_location, candidate["pickup_location"], hub_map
    )
    if empty_km is None or empty_km > config.max_deadhead_km:
        return None

    loaded_km = distance_between_hubs(
        candidate["pickup_location"], candidate["drop_location"], hub_map
    )
    if loaded_km is None:
        loaded_km = 120.0

    # Vehicle capacity, type, cargo restriction, and permit checks
    if float(candidate["weight_tonnes"]) > float(vehicle["max_weight_tonnes"]):
        return None
    if float(candidate["volume_cbm"]) > float(vehicle["max_volume_cbm"]):
        return None
    if (
        str(candidate["required_vehicle_type"]).strip().lower()
        != str(vehicle["vehicle_type"]).strip().lower()
    ):
        return None

    allowed_cargo = _split_tokens(vehicle["allowed_cargo_types"])
    if allowed_cargo and str(candidate["cargo_type"]).strip().lower() not in allowed_cargo:
        return None

    req_permits = _split_tokens(candidate.get("required_permits", ""))
    veh_permits = _split_tokens(vehicle.get("permits", ""))
    if req_permits and not req_permits.issubset(veh_permits):
        return None

    # Time-window reachability including loading & deadhead travel
    deadhead_mins = (empty_km / config.average_speed_kmh) * 60.0
    prep_mins = prev_loading_minutes if prev_loading_minutes > 0 else config.default_loading_minutes
    earliest_arrival = prev_drop_time + timedelta(minutes=prep_mins + deadhead_mins)

    win_start = parse_iso_dt(candidate["pickup_window_start"])
    win_end = parse_iso_dt(candidate["pickup_window_end"])
    if int(candidate.get("is_flexible_window", 0)) == 1:
        effective_end = win_end + timedelta(minutes=config.flexible_grace_minutes)
    else:
        effective_end = win_end

    if earliest_arrival > effective_end:
        return None

    waiting_minutes = max(0, int(round((win_start - earliest_arrival).total_seconds() / 60.0)))
    actual_pickup = max(earliest_arrival, win_start)
    load_mins = int(candidate.get("loading_minutes") or config.default_loading_minutes)
    loaded_travel_mins = (loaded_km / config.average_speed_kmh) * 60.0
    estimated_drop = actual_pickup + timedelta(minutes=load_mins + loaded_travel_mins)

    payout = int(candidate["discounted_rate"])
    return {
        "loadOfferId": candidate["id"],
        "businessName": candidate["business_name"],
        "pickupLocation": candidate["pickup_location"],
        "dropLocation": candidate["drop_location"],
        "pickupWindowStart": candidate["pickup_window_start"],
        "pickupWindowEnd": candidate["pickup_window_end"],
        "isFlexibleWindow": bool(candidate.get("is_flexible_window", 0)),
        "weightTonnes": float(candidate["weight_tonnes"]),
        "volumeCbm": float(candidate["volume_cbm"]),
        "cargoType": candidate["cargo_type"],
        "vehicleType": candidate["required_vehicle_type"],
        "baseRate": int(candidate["base_rate"]),
        "payout": payout,
        "emptyKm": round(empty_km, 1),
        "loadedKm": round(loaded_km, 1),
        "waitingMinutes": waiting_minutes,
        "loadingMinutes": load_mins,
        "estimatedArrivalAtPickup": earliest_arrival.replace(microsecond=0).isoformat(),
        "estimatedDropTime": estimated_drop.replace(microsecond=0).isoformat(),
    }


def _leg_rank_key(item: dict[str, Any]) -> tuple[float, int, int]:
    """Rank strictly by: least empty km, then higher earnings, then less waiting."""
    return (
        float(item["emptyKm"]),
        -int(item["payout"]),
        int(item["waitingMinutes"]),
    )


def _loop_rank_key(loop_plan: dict[str, Any]) -> tuple[float, int, int]:
    """Rank loop chains by: least total empty km, higher total earnings, less total waiting."""
    return (
        float(loop_plan["totalEmptyKm"]),
        -int(loop_plan["totalPayout"]),
        int(loop_plan["totalWaitingMinutes"]),
    )


def estimate_anchor_drop_time(
    anchor_shipment: dict[str, Any],
    hub_map: dict[str, tuple[float, float]],
    config: LoopConfig = DEFAULT_LOOP_CONFIG,
) -> datetime:
    """Estimate drop completion timestamp of the anchor shipment."""
    pickup = anchor_shipment.get("pickup_location") or ""
    drop = anchor_shipment.get("drop_location") or ""
    dist = float(anchor_shipment.get("distance_km") or 0)
    if dist <= 0 and pickup and drop:
        dist = distance_between_hubs(pickup, drop, hub_map) or 140.0
    if dist <= 0:
        dist = 140.0

    start_str = anchor_shipment.get("pickup_window_start") or anchor_shipment.get("created_at")
    start_dt = parse_iso_dt(start_str)
    travel_mins = (dist / config.average_speed_kmh) * 60.0
    return start_dt + timedelta(minutes=config.default_loading_minutes + travel_mins)


def suggest_next_and_loops(
    vehicle: dict[str, Any],
    anchor_shipment: dict[str, Any],
    open_offers: list[dict[str, Any]],
    hub_map: dict[str, tuple[float, float]],
    declined_offer_ids: Optional[set[int]] = None,
    existing_leg_count: int = 1,
    config: LoopConfig = DEFAULT_LOOP_CONFIG,
) -> dict[str, Any]:
    """Generate ranked next-leg suggestions and full multi-leg chains (up to max_legs)."""
    declined = declined_offer_ids or set()
    available_offers = [
        o
        for o in open_offers
        if o["status"] == "Open" and o["id"] not in declined
    ]

    remaining_slots = max(0, config.max_legs - existing_leg_count)
    anchor_drop_loc = anchor_shipment.get("drop_location") or vehicle.get("current_hub") or ""
    anchor_drop_time = estimate_anchor_drop_time(anchor_shipment, hub_map, config)

    if remaining_slots == 0:
        return {"nextLegs": [], "fullLoops": []}

    # 1. Ranked direct next legs
    next_legs: list[dict[str, Any]] = []
    for offer in available_offers:
        leg = check_leg_compatibility(
            vehicle=vehicle,
            prev_drop_location=anchor_drop_loc,
            prev_drop_time=anchor_drop_time,
            candidate=offer,
            hub_map=hub_map,
            config=config,
        )
        if leg:
            next_legs.append(leg)

    next_legs.sort(key=_leg_rank_key)

    # 2. Full loop chains (DFS up to remaining_slots, capped at config.max_legs total)
    full_loops: list[dict[str, Any]] = []

    def _dfs(
        current_drop_loc: str,
        current_drop_time: datetime,
        used_ids: set[int],
        chosen_legs: list[dict[str, Any]],
    ) -> None:
        if chosen_legs:
            total_empty = round(sum(l["emptyKm"] for l in chosen_legs), 1)
            total_payout = sum(l["payout"] for l in chosen_legs)
            total_wait = sum(l["waitingMinutes"] for l in chosen_legs)
            route_chain = [anchor_shipment.get("pickup_location") or "Origin", anchor_drop_loc]
            for l in chosen_legs:
                if route_chain[-1].lower() != l["pickupLocation"].lower():
                    route_chain.append(l["pickupLocation"])
                route_chain.append(l["dropLocation"])
            returns_home = (
                chosen_legs[-1]["dropLocation"].strip().lower()
                == (anchor_shipment.get("pickup_location") or vehicle.get("home_hub") or "").strip().lower()
            )
            full_loops.append(
                {
                    "legs": list(chosen_legs),
                    "addedLegCount": len(chosen_legs),
                    "totalLoopLegs": existing_leg_count + len(chosen_legs),
                    "totalEmptyKm": total_empty,
                    "totalPayout": total_payout,
                    "totalWaitingMinutes": total_wait,
                    "returnsToOrigin": returns_home,
                    "routeSummary": " → ".join(route_chain),
                }
            )

        if len(chosen_legs) >= remaining_slots:
            return

        for offer in available_offers:
            if offer["id"] in used_ids:
                continue
            leg = check_leg_compatibility(
                vehicle=vehicle,
                prev_drop_location=current_drop_loc,
                prev_drop_time=current_drop_time,
                candidate=offer,
                hub_map=hub_map,
                config=config,
                prev_loading_minutes=chosen_legs[-1]["loadingMinutes"] if chosen_legs else config.default_loading_minutes,
            )
            if leg:
                _dfs(
                    leg["dropLocation"],
                    parse_iso_dt(leg["estimatedDropTime"]),
                    used_ids | {offer["id"]},
                    chosen_legs + [leg],
                )

    _dfs(anchor_drop_loc, anchor_drop_time, set(), [])
    # Prefer multi-leg loops (or return-to-origin chains) while honoring strict rank order
    full_loops.sort(key=lambda lp: (0 if lp["returnsToOrigin"] else 1, *_loop_rank_key(lp)))

    return {
        "nextLegs": next_legs,
        "fullLoops": full_loops,
        "config": {
            "maxDeadheadKm": config.max_deadhead_km,
            "maxLegs": config.max_legs,
            "loadingMinutes": config.default_loading_minutes,
        },
    }


def find_replacement_legs(
    vehicle: dict[str, Any],
    prev_leg: Optional[dict[str, Any]],
    next_leg: Optional[dict[str, Any]],
    open_offers: list[dict[str, Any]],
    hub_map: dict[str, tuple[float, float]],
    config: LoopConfig = DEFAULT_LOOP_CONFIG,
) -> list[dict[str, Any]]:
    """Find replacement Open loads when a middle or trailing leg is cancelled."""
    if prev_leg:
        prev_drop_loc = prev_leg["drop_location"]
        prev_drop_time = estimate_anchor_drop_time(prev_leg, hub_map, config)
    else:
        prev_drop_loc = vehicle["current_hub"]
        prev_drop_time = datetime.now(timezone.utc)

    candidates: list[dict[str, Any]] = []
    for offer in open_offers:
        if offer["status"] != "Open":
            continue
        leg = check_leg_compatibility(
            vehicle=vehicle,
            prev_drop_location=prev_drop_loc,
            prev_drop_time=prev_drop_time,
            candidate=offer,
            hub_map=hub_map,
            config=config,
        )
        if not leg:
            continue

        if next_leg:
            bridge_km = distance_between_hubs(
                leg["dropLocation"], next_leg["pickup_location"], hub_map
            )
            if bridge_km is None or bridge_km > config.max_deadhead_km:
                continue
            bridge_mins = (bridge_km / config.average_speed_kmh) * 60.0
            arrival_next = parse_iso_dt(leg["estimatedDropTime"]) + timedelta(
                minutes=config.default_loading_minutes + bridge_mins
            )
            next_end = parse_iso_dt(next_leg["pickup_window_end"])
            if arrival_next > next_end:
                continue
            leg["bridgeEmptyKmToNext"] = bridge_km

        candidates.append(leg)

    candidates.sort(key=_leg_rank_key)
    return candidates


def recheck_downstream_legs(
    delayed_leg: dict[str, Any],
    delay_minutes: int,
    downstream_legs: list[dict[str, Any]],
    hub_map: dict[str, tuple[float, float]],
    config: LoopConfig = DEFAULT_LOOP_CONFIG,
) -> list[dict[str, Any]]:
    """Propagate a delay across later legs in a loop and report impacted legs."""
    base_drop = estimate_anchor_drop_time(delayed_leg, hub_map, config)
    current_drop_time = base_drop + timedelta(minutes=max(0, delay_minutes))
    current_drop_loc = delayed_leg["drop_location"]

    impacts: list[dict[str, Any]] = []
    for leg in downstream_legs:
        if leg["status"] == "Cancelled":
            continue
        empty_km = distance_between_hubs(
            current_drop_loc, leg["pickup_location"], hub_map
        )
        if empty_km is None:
            empty_km = 0.0
        deadhead_mins = (empty_km / config.average_speed_kmh) * 60.0
        new_arrival = current_drop_time + timedelta(
            minutes=config.default_loading_minutes + deadhead_mins
        )

        win_start = parse_iso_dt(leg["pickup_window_start"])
        win_end = parse_iso_dt(leg["pickup_window_end"])
        window_missed = new_arrival > win_end
        late_by_mins = max(0, int(round((new_arrival - win_end).total_seconds() / 60.0)))

        loaded_km = float(leg.get("distance_km") or 0) or (
            distance_between_hubs(leg["pickup_location"], leg["drop_location"], hub_map) or 120.0
        )
        actual_pickup = max(new_arrival, win_start)
        next_drop_time = actual_pickup + timedelta(
            minutes=config.default_loading_minutes
            + (loaded_km / config.average_speed_kmh) * 60.0
        )

        impacts.append(
            {
                "shipmentId": leg["id"],
                "legOrder": leg["leg_order"],
                "exporterId": leg["user_id"],
                "route": leg["route"],
                "newEstimatedArrival": new_arrival.replace(microsecond=0).isoformat(),
                "pickupWindowEnd": leg["pickup_window_end"],
                "windowMissed": window_missed,
                "lateByMinutes": late_by_mins,
            }
        )

        current_drop_time = next_drop_time
        current_drop_loc = leg["drop_location"]

    return impacts
