"""
CAR OS - Manual Odometer Trip Management Service
Handles distance & duration calculation, fuel/energy estimation integrated
with Fuel Management (strictly unit-segregated), expense ledger synchronization
without TCO double-counting, and monthly/vehicle trip analytics.
"""
from collections import defaultdict
from datetime import date, datetime, time
from typing import Optional

from models import db, ExpenseRecord, FuelRecord
from services.fuel_service import EFFICIENCY_LABEL_MAP, FUEL_UNIT_MAP

TRIP_CATEGORIES = ["Personal", "Business", "Rental"]
TRIP_EXPENSE_CATEGORIES = ["Toll", "Parking", "Food", "Other"]


def parse_trip_times(trip_date: date, start_time_str: str, end_time_str: str) -> tuple[Optional[datetime], Optional[datetime], Optional[int], Optional[str]]:
    """
    Parse optional HH:MM start and end times on trip_date and compute duration_seconds.

    Returns:
        (start_dt, end_dt, duration_seconds, error_message)
    """
    s_raw = (start_time_str or "").strip()
    e_raw = (end_time_str or "").strip()

    if not s_raw and not e_raw:
        return None, None, None, None

    if (s_raw and not e_raw) or (e_raw and not s_raw):
        return None, None, None, "Please provide both Start Time and End Time, or leave both blank."

    try:
        s_t = time.fromisoformat(s_raw)
        e_t = time.fromisoformat(e_raw)
    except ValueError:
        return None, None, None, "Start Time and End Time must be valid times (HH:MM)."

    start_dt = datetime.combine(trip_date, s_t)
    end_dt = datetime.combine(trip_date, e_t)
    if end_dt < start_dt:
        return None, None, None, "End Time cannot be earlier than Start Time."

    duration_sec = int((end_dt - start_dt).total_seconds())
    return start_dt, end_dt, duration_sec, None


def calculate_trip_fuel_details(
    vehicle,
    distance_km: float,
    actual_fuel_consumed: Optional[float] = None,
    actual_fuel_cost: Optional[float] = None,
) -> dict:
    """
    Determine trip fuel/energy consumption and fuel cost, strictly distinguishing
    Actual user-recorded trip data from Estimated data derived from FuelRecords.

    Respects units:
      - Petrol / Diesel / Hybrid: L (km/L)
      - CNG: kg (km/kg)
      - Electric (EV): kWh (km/kWh)

    Never fabricates values when vehicle Fuel & Energy records are insufficient.
    """
    fuel_type = (vehicle.fuel_type if vehicle else "Petrol") or "Petrol"
    qty_unit = FUEL_UNIT_MAP.get(fuel_type, "L")
    eff_unit = EFFICIENCY_LABEL_MAP.get(fuel_type, "km/L")

    # Query existing vehicle Fuel & Energy logs
    records = []
    if vehicle is not None:
        raw_records = FuelRecord.query.filter_by(vehicle_id=vehicle.id).all()
        if fuel_type == "Hybrid":
            records = [
                r for r in raw_records
                if r.distance_km and r.distance_km > 0 and r.quantity and r.quantity > 0
            ]
        else:
            records = [
                r for r in raw_records
                if r.distance_km and r.distance_km > 0
                and r.quantity and r.quantity > 0
                and (not r.fuel_type or r.fuel_type == fuel_type)
            ]

    total_dist = sum(r.distance_km for r in records)
    total_qty = sum(r.quantity for r in records)
    total_cost = sum(r.cost for r in records if r.cost and r.cost > 0)

    avg_efficiency = (total_dist / total_qty) if total_qty > 0 else None
    avg_unit_price = (total_cost / total_qty) if (total_qty > 0 and total_cost > 0) else None

    # Case 1: Actual trip-level fuel consumed or cost was logged by user
    if actual_fuel_consumed is not None or actual_fuel_cost is not None:
        resolved_qty = round(actual_fuel_consumed, 2) if actual_fuel_consumed is not None else None
        resolved_cost = round(actual_fuel_cost, 2) if actual_fuel_cost is not None else None
        est_qty = None
        est_cost = None
        is_est = False

        if resolved_qty is not None and resolved_cost is None and avg_unit_price is not None:
            est_cost = round(resolved_qty * avg_unit_price, 2)
            method_desc = (
                f"Actual quantity recorded ({resolved_qty:.2f} {qty_unit}); fuel cost estimated "
                f"at ₹{avg_unit_price:.2f}/{qty_unit} from vehicle's Fuel & Energy average (₹{est_cost:,.2f})."
            )
            is_est = True
        elif resolved_qty is not None and resolved_cost is not None:
            method_desc = (
                f"Actual trip-level data recorded: {resolved_qty:.2f} {qty_unit}, ₹{resolved_cost:,.2f}."
            )
        elif resolved_cost is not None and resolved_qty is None:
            if avg_unit_price is not None and avg_unit_price > 0:
                est_qty = round(resolved_cost / avg_unit_price, 2)
                method_desc = (
                    f"Actual fuel expense recorded (₹{resolved_cost:,.2f}); quantity estimated "
                    f"using ₹{avg_unit_price:.2f}/{qty_unit} average ({est_qty:.2f} {qty_unit})."
                )
            else:
                method_desc = f"Actual fuel expense recorded: ₹{resolved_cost:,.2f}."
        else:
            method_desc = f"Actual fuel quantity recorded ({resolved_qty:.2f} {qty_unit}); fuel price unavailable."

        return {
            "fuel_type": fuel_type,
            "fuel_unit": qty_unit,
            "efficiency_unit": eff_unit,
            "actual_fuel_consumed": resolved_qty,
            "actual_fuel_cost": resolved_cost,
            "estimated_fuel_consumed": est_qty,
            "estimated_fuel_cost": est_cost,
            "is_fuel_estimated": is_est,
            "avg_efficiency": round(avg_efficiency, 2) if avg_efficiency else None,
            "avg_unit_price": round(avg_unit_price, 2) if avg_unit_price else None,
            "fuel_calculation_method": method_desc,
        }

    # Case 2: No actual trip fuel entered — estimate from vehicle Fuel & Energy records
    if not distance_km or distance_km <= 0:
        return {
            "fuel_type": fuel_type,
            "fuel_unit": qty_unit,
            "efficiency_unit": eff_unit,
            "actual_fuel_consumed": None,
            "actual_fuel_cost": None,
            "estimated_fuel_consumed": None,
            "estimated_fuel_cost": None,
            "is_fuel_estimated": True,
            "avg_efficiency": round(avg_efficiency, 2) if avg_efficiency else None,
            "avg_unit_price": round(avg_unit_price, 2) if avg_unit_price else None,
            "fuel_calculation_method": "Trip distance is 0 km — fuel/energy consumption unavailable.",
        }

    if avg_efficiency is None or avg_efficiency <= 0:
        return {
            "fuel_type": fuel_type,
            "fuel_unit": qty_unit,
            "efficiency_unit": eff_unit,
            "actual_fuel_consumed": None,
            "actual_fuel_cost": None,
            "estimated_fuel_consumed": None,
            "estimated_fuel_cost": None,
            "is_fuel_estimated": True,
            "avg_efficiency": None,
            "avg_unit_price": None,
            "fuel_calculation_method": (
                f"Unavailable — insufficient {fuel_type} Fuel & Energy records for this vehicle "
                f"to determine empirical {eff_unit}."
            ),
        }

    est_qty = round(distance_km / avg_efficiency, 2)
    est_cost = round(est_qty * avg_unit_price, 2) if avg_unit_price is not None else None
    method_desc = (
        f"Estimated from {len(records)} logged {fuel_type} record(s): "
        f"{distance_km:.1f} km ÷ {avg_efficiency:.2f} {eff_unit} = {est_qty:.2f} {qty_unit}"
    )
    if est_cost is not None:
        method_desc += f" × ₹{avg_unit_price:.2f}/{qty_unit} = ₹{est_cost:,.2f}."
    else:
        method_desc += " (fuel price unavailable)."

    return {
        "fuel_type": fuel_type,
        "fuel_unit": qty_unit,
        "efficiency_unit": eff_unit,
        "actual_fuel_consumed": None,
        "actual_fuel_cost": None,
        "estimated_fuel_consumed": est_qty,
        "estimated_fuel_cost": est_cost,
        "is_fuel_estimated": True,
        "avg_efficiency": round(avg_efficiency, 2),
        "avg_unit_price": round(avg_unit_price, 2) if avg_unit_price else None,
        "fuel_calculation_method": method_desc,
    }


def map_trip_expense_category_to_ledger(trip_category: str) -> str:
    """Map trip-level additional expense categories to standard ExpenseRecord categories."""
    mapping = {
        "Toll": "Parking & Tolls",
        "Parking": "Parking & Tolls",
        "Food": "Other",
        "Other": "Other",
    }
    return mapping.get(trip_category, "Other")


def sync_trip_expense_to_ledger(trip_expense, trip) -> ExpenseRecord:
    """
    Create or update a linked ExpenseRecord for a TripExpense so tolls, parking,
    food, and other trip expenses appear in the main Expenses module and Fleet TCO
    exactly once, never double-counted.
    """
    ledger_cat = map_trip_expense_category_to_ledger(trip_expense.category)
    desc = f"Trip #{trip.id} ({trip.start_location} → {trip.destination}) — {trip_expense.category}"
    if trip_expense.description:
        desc += f": {trip_expense.description}"

    existing = None
    if trip_expense.expense_record_id:
        existing = db.session.get(ExpenseRecord, trip_expense.expense_record_id)
    if existing is None:
        existing = ExpenseRecord.query.filter_by(linked_trip_expense_id=trip_expense.id).first()

    if existing is not None:
        existing.vehicle_id = trip_expense.vehicle_id
        existing.date = trip_expense.expense_date
        existing.category = ledger_cat
        existing.amount = trip_expense.amount
        existing.description = desc
        existing.linked_trip_expense_id = trip_expense.id
        trip_expense.expense_record_id = existing.id
        return existing

    exp = ExpenseRecord(
        vehicle_id=trip_expense.vehicle_id,
        date=trip_expense.expense_date,
        category=ledger_cat,
        amount=trip_expense.amount,
        description=desc,
        linked_trip_expense_id=trip_expense.id,
    )
    db.session.add(exp)
    db.session.flush()
    trip_expense.expense_record_id = exp.id
    return exp


def delete_synced_expense_for_trip_expense(trip_expense) -> None:
    """Delete any ExpenseRecord synchronized from this TripExpense."""
    linked = ExpenseRecord.query.filter_by(linked_trip_expense_id=trip_expense.id).all()
    for exp in linked:
        db.session.delete(exp)
    if trip_expense.expense_record_id:
        exp_by_id = db.session.get(ExpenseRecord, trip_expense.expense_record_id)
        if exp_by_id and exp_by_id not in linked:
            db.session.delete(exp_by_id)


def aggregate_trip_analytics(trips, vehicles=None) -> dict:
    """
    Compute comprehensive Trip Management metrics and analytics:
    - Total trips, total distance, average distance per trip
    - Total fuel cost (separating Actual vs Estimated), total other expenses, total trip cost
    - Average trip cost per km
    - Monthly distance travelled, fuel expenses, other expenses, total trip expenses
    - Most-used vehicle & vehicle-wise distance comparison
    - Personal vs Business vs Rental breakdown
    - Segregated fuel/energy totals by unit (L, kg, kWh)
    """
    trip_list = list(trips)
    total_trips = len(trip_list)
    total_distance = round(sum(t.distance_km or 0.0 for t in trip_list), 2)
    avg_distance = round(total_distance / total_trips, 2) if total_trips > 0 else 0.0

    total_actual_fuel_cost = round(sum((t.actual_fuel_cost or 0.0) for t in trip_list), 2)
    total_est_fuel_cost = round(
        sum((t.estimated_fuel_cost or 0.0) for t in trip_list if t.actual_fuel_cost is None), 2
    )
    total_fuel_cost = round(sum((t.effective_fuel_cost or 0.0) for t in trip_list), 2)
    total_other_expenses = round(sum(t.other_expenses_total for t in trip_list), 2)
    total_trip_cost = round(total_fuel_cost + total_other_expenses, 2)

    avg_cost_per_km = round(total_trip_cost / total_distance, 2) if (total_distance > 0 and total_trip_cost > 0) else None

    # Segregated fuel consumption by powertrain (never mix L, kg, kWh)
    fuel_by_type = defaultdict(
        lambda: {"quantity": 0.0, "actual_qty": 0.0, "estimated_qty": 0.0, "cost": 0.0, "distance_km": 0.0, "trips": 0, "unit": ""}
    )
    for t in trip_list:
        qty = t.effective_fuel_consumed
        cost = t.effective_fuel_cost
        if (qty is not None or cost is not None) and t.fuel_type:
            ft = t.fuel_type
            if qty is not None:
                fuel_by_type[ft]["quantity"] += qty
                if t.actual_fuel_consumed is not None:
                    fuel_by_type[ft]["actual_qty"] += t.actual_fuel_consumed
                elif t.estimated_fuel_consumed is not None:
                    fuel_by_type[ft]["estimated_qty"] += t.estimated_fuel_consumed
            if cost is not None:
                fuel_by_type[ft]["cost"] += cost
            fuel_by_type[ft]["distance_km"] += (t.distance_km or 0.0)
            fuel_by_type[ft]["trips"] += 1
            fuel_by_type[ft]["unit"] = t.fuel_unit or FUEL_UNIT_MAP.get(ft, "L")

    segregated_fuel = {
        ft: {
            "quantity": round(d["quantity"], 2),
            "actual_qty": round(d["actual_qty"], 2),
            "estimated_qty": round(d["estimated_qty"], 2),
            "cost": round(d["cost"], 2),
            "distance_km": round(d["distance_km"], 1),
            "trips": d["trips"],
            "unit": d["unit"],
        }
        for ft, d in sorted(fuel_by_type.items())
    }

    # Monthly statistics & trend
    monthly_map = defaultdict(
        lambda: {"trip_count": 0, "distance_km": 0.0, "fuel_cost": 0.0, "other_expenses": 0.0, "total_cost": 0.0}
    )
    for t in trip_list:
        key = t.trip_date.strftime("%Y-%m")
        fuel_c = t.effective_fuel_cost or 0.0
        other_c = t.other_expenses_total
        monthly_map[key]["trip_count"] += 1
        monthly_map[key]["distance_km"] += (t.distance_km or 0.0)
        monthly_map[key]["fuel_cost"] += fuel_c
        monthly_map[key]["other_expenses"] += other_c
        monthly_map[key]["total_cost"] += (fuel_c + other_c)

    monthly_stats = [
        {
            "month": k,
            "trip_count": v["trip_count"],
            "distance_km": round(v["distance_km"], 1),
            "fuel_cost": round(v["fuel_cost"], 2),
            "other_expenses": round(v["other_expenses"], 2),
            "total_cost": round(v["total_cost"], 2),
        }
        for k, v in sorted(monthly_map.items())
    ]

    # Vehicle-wise trip summary
    vehicle_map = {}
    if vehicles:
        for v in vehicles:
            vehicle_map[v.id] = {
                "vehicle": v,
                "vehicle_id": v.id,
                "label": f"{v.registration_number} ({v.make} {v.model})",
                "registration_number": v.registration_number,
                "fuel_type": v.fuel_type,
                "trip_count": 0,
                "distance_km": 0.0,
                "fuel_cost": 0.0,
                "other_expenses": 0.0,
                "total_cost": 0.0,
                "avg_distance_km": 0.0,
                "avg_cost_per_km": None,
            }

    for t in trip_list:
        if t.vehicle_id not in vehicle_map:
            v_obj = getattr(t, "vehicle", None)
            vehicle_map[t.vehicle_id] = {
                "vehicle": v_obj,
                "vehicle_id": t.vehicle_id,
                "label": f"{v_obj.registration_number} ({v_obj.make} {v_obj.model})" if v_obj else f"Vehicle #{t.vehicle_id}",
                "registration_number": v_obj.registration_number if v_obj else f"#{t.vehicle_id}",
                "fuel_type": v_obj.fuel_type if v_obj else (t.fuel_type or "Petrol"),
                "trip_count": 0,
                "distance_km": 0.0,
                "fuel_cost": 0.0,
                "other_expenses": 0.0,
                "total_cost": 0.0,
                "avg_distance_km": 0.0,
                "avg_cost_per_km": None,
            }
        entry = vehicle_map[t.vehicle_id]
        entry["trip_count"] += 1
        entry["distance_km"] += (t.distance_km or 0.0)
        fuel_c = t.effective_fuel_cost or 0.0
        other_c = t.other_expenses_total
        entry["fuel_cost"] += fuel_c
        entry["other_expenses"] += other_c
        entry["total_cost"] += (fuel_c + other_c)

    vehicle_summary = []
    for entry in vehicle_map.values():
        if entry["trip_count"] > 0:
            entry["distance_km"] = round(entry["distance_km"], 1)
            entry["fuel_cost"] = round(entry["fuel_cost"], 2)
            entry["other_expenses"] = round(entry["other_expenses"], 2)
            entry["total_cost"] = round(entry["total_cost"], 2)
            entry["avg_distance_km"] = round(entry["distance_km"] / entry["trip_count"], 1)
            entry["avg_cost_per_km"] = (
                round(entry["total_cost"] / entry["distance_km"], 2)
                if (entry["distance_km"] > 0 and entry["total_cost"] > 0)
                else None
            )
        vehicle_summary.append(entry)

    vehicle_summary.sort(key=lambda x: (-x["distance_km"], -x["trip_count"]))
    active_vehicles = [v for v in vehicle_summary if v["trip_count"] > 0]
    most_used_vehicle = active_vehicles[0] if active_vehicles else None

    # Personal vs Business vs Rental comparison
    cat_comp = {
        cat: {"category": cat, "trip_count": 0, "distance_km": 0.0, "fuel_cost": 0.0, "other_expenses": 0.0, "total_cost": 0.0}
        for cat in TRIP_CATEGORIES
    }
    for t in trip_list:
        cat = t.category if t.category in cat_comp else "Personal"
        fuel_c = t.effective_fuel_cost or 0.0
        other_c = t.other_expenses_total
        cat_comp[cat]["trip_count"] += 1
        cat_comp[cat]["distance_km"] += (t.distance_km or 0.0)
        cat_comp[cat]["fuel_cost"] += fuel_c
        cat_comp[cat]["other_expenses"] += other_c
        cat_comp[cat]["total_cost"] += (fuel_c + other_c)

    for v in cat_comp.values():
        v["distance_km"] = round(v["distance_km"], 1)
        v["fuel_cost"] = round(v["fuel_cost"], 2)
        v["other_expenses"] = round(v["other_expenses"], 2)
        v["total_cost"] = round(v["total_cost"], 2)

    return {
        "total_trips": total_trips,
        "total_distance_km": total_distance,
        "average_distance_km": avg_distance,
        "total_actual_fuel_cost": total_actual_fuel_cost,
        "total_estimated_fuel_cost": total_est_fuel_cost,
        "total_fuel_cost": total_fuel_cost,
        "total_other_expenses": total_other_expenses,
        "total_trip_cost": total_trip_cost,
        "avg_cost_per_km": avg_cost_per_km,
        "most_used_vehicle": most_used_vehicle,
        "segregated_fuel": segregated_fuel,
        "monthly_stats": monthly_stats,
        "vehicle_summary": vehicle_summary,
        "category_comparison": cat_comp,
    }
