"""
CAR OS - Safe Trip Management Demo Data Seeding Script
======================================================
Inserts a realistic, idempotent demonstration dataset of manual odometer-based
trips and linked trip expenses into the existing CAR OS SQLite database.

Safety & Integrity Guarantees:
  - Uses existing registered vehicles without creating duplicate vehicles.
  - Adds one distinct Hybrid vehicle (DEMO-KA-009, Urban Cruiser Hyryder) only if
    missing, so Hybrid units (L) and the genuine 'Unavailable' fuel history
    scenario can be demonstrated without modifying or deleting existing FuelRecords.
  - Uses clear markers (`[DEMO_TRIP_SEED:<id>]`) so re-running the script never
    duplicates demo trips or expenses, and `--remove` deletes ONLY seeded demo
    records without touching user data or resetting the database.
  - Uses existing `sync_trip_expense_to_ledger()` and `linked_trip_expense_id`
    to guarantee zero Fleet TCO double-counting.

Usage:
    python scripts/seed_trip_demo_data.py            # Insert demo trips safely (idempotent)
    python scripts/seed_trip_demo_data.py --dry-run  # Preview without modifying DB
    python scripts/seed_trip_demo_data.py --remove   # Safely remove only demo trip data
"""

import argparse
import os
import sys
from datetime import date

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from app import create_app
from models import db, ExpenseRecord, FuelRecord, Trip, TripExpense, Vehicle
from services.health_service import calculate_health_score
from services.trip_service import (
    aggregate_trip_analytics,
    calculate_trip_fuel_details,
    delete_synced_expense_for_trip_expense,
    parse_trip_times,
    sync_trip_expense_to_ledger,
)
from services.valuation_service import calculate_resale_value

DEMO_TRIP_PREFIX = "[DEMO_TRIP_SEED:"
DEMO_VEHICLE_TAG = "[DEMO_TRIP_VEHICLE]"


def _build_demo_trip_specs():
    """Return 20 realistic Indian manual odometer trip definitions across 4 months."""
    return [
        {
            "slug": "TRIP01",
            "reg": "DEMO-MH-001",
            "trip_date": date(2026, 9, 12),
            "start_location": "Bengaluru",
            "destination": "Mysuru",
            "start_odometer": 23850.0,
            "end_odometer": 23995.0,
            "start_time": "07:30",
            "end_time": "10:15",
            "category": "Business",
            "purpose": "Client inspection & site review",
            "notes": "Smooth morning run via Bengaluru-Mysuru Expressway.",
            "actual_fuel_consumed": None,
            "actual_fuel_cost": None,
            "expenses": [
                {"category": "Toll", "amount": 165.0, "description": "Expressway Toll Plaza"},
                {"category": "Food", "amount": 320.0, "description": "Highway breakfast stop"},
            ],
        },
        {
            "slug": "TRIP02",
            "reg": "DEMO-HR-006",
            "trip_date": date(2026, 9, 15),
            "start_location": "Bengaluru",
            "destination": "Mangaluru",
            "start_odometer": 70850.0,
            "end_odometer": 71202.0,
            "start_time": "05:30",
            "end_time": "12:45",
            "category": "Business",
            "purpose": "Regional warehouse audit",
            "notes": "Shiradi Ghat highway transit.",
            "actual_fuel_consumed": None,
            "actual_fuel_cost": None,
            "expenses": [
                {"category": "Toll", "amount": 385.0, "description": "NH75 toll booths"},
                {"category": "Food", "amount": 620.0, "description": "Breakfast and lunch en route"},
            ],
        },
        {
            "slug": "TRIP03",
            "reg": "DEMO-KA-002",
            "trip_date": date(2026, 9, 20),
            "start_location": "Bengaluru Whitefield",
            "destination": "Nandi Hills",
            "start_odometer": 16210.0,
            "end_odometer": 16274.0,
            "start_time": "06:00",
            "end_time": "07:35",
            "category": "Personal",
            "purpose": "Weekend sunrise drive",
            "notes": "Regenerative braking recovered energy on descent.",
            "actual_fuel_consumed": None,
            "actual_fuel_cost": None,
            "expenses": [
                {"category": "Parking", "amount": 50.0, "description": "Hilltop EV parking fee"},
            ],
        },
        {
            "slug": "TRIP04",
            "reg": "DEMO-DL-003",
            "trip_date": date(2026, 9, 27),
            "start_location": "Bengaluru",
            "destination": "Hassan",
            "start_odometer": 47420.0,
            "end_odometer": 47604.0,
            "start_time": "06:45",
            "end_time": "10:15",
            "category": "Business",
            "purpose": "Vendor onboarding meeting",
            "notes": "Steady cruising speed on NH75.",
            "actual_fuel_consumed": None,
            "actual_fuel_cost": None,
            "expenses": [
                {"category": "Toll", "amount": 210.0, "description": "Nelamangala-Hassan tolls"},
                {"category": "Food", "amount": 280.0, "description": "Morning refreshments"},
            ],
        },
        {
            "slug": "TRIP05",
            "reg": "DEMO-TN-008",
            "trip_date": date(2026, 10, 3),
            "start_location": "Bengaluru",
            "destination": "Hosur",
            "start_odometer": 83820.0,
            "end_odometer": 83864.0,
            "start_time": "13:00",
            "end_time": "14:15",
            "category": "Rental",
            "purpose": "Short-term corporate rental transfer",
            "notes": "Electronic City elevated flyover route.",
            "actual_fuel_consumed": None,
            "actual_fuel_cost": None,
            "expenses": [
                {"category": "Parking", "amount": 50.0, "description": "Industrial estate parking"},
            ],
        },
        {
            "slug": "TRIP06",
            "reg": "DEMO-KA-004",
            "trip_date": date(2026, 10, 6),
            "start_location": "Tumakuru",
            "destination": "Chitradurga",
            "start_odometer": 97780.0,
            "end_odometer": 97912.0,
            "start_time": "08:30",
            "end_time": "10:45",
            "category": "Personal",
            "purpose": "Family function visit",
            "notes": "NH48 four-lane highway drive.",
            "actual_fuel_consumed": None,
            "actual_fuel_cost": None,
            "expenses": [
                {"category": "Toll", "amount": 145.0, "description": "NH48 highway tolls"},
            ],
        },
        {
            "slug": "TRIP07",
            "reg": "DEMO-MH-005",
            "trip_date": date(2026, 10, 12),
            "start_location": "Hassan",
            "destination": "Sakleshpur",
            "start_odometer": 214710.0,
            "end_odometer": 214756.0,
            "start_time": "09:30",
            "end_time": "11:00",
            "category": "Rental",
            "purpose": "Estate trail rental charter",
            "notes": "Actual diesel top-up recorded at Sakleshpur pump.",
            "actual_fuel_consumed": 5.1,
            "actual_fuel_cost": 460.0,
            "expenses": [
                {"category": "Other", "amount": 250.0, "description": "Checkpost & estate entry permit"},
            ],
        },
        {
            "slug": "TRIP08",
            "reg": "DEMO-MH-001",
            "trip_date": date(2026, 10, 18),
            "start_location": "Mysuru",
            "destination": "Madikeri",
            "start_odometer": 24040.0,
            "end_odometer": 24158.0,
            "start_time": "08:00",
            "end_time": "10:45",
            "category": "Personal",
            "purpose": "Weekend hill trip",
            "notes": "Scenic Coorg highway drive.",
            "actual_fuel_consumed": None,
            "actual_fuel_cost": None,
            "expenses": [
                {"category": "Parking", "amount": 80.0, "description": "Town centre parking"},
            ],
        },
        {
            "slug": "TRIP09",
            "reg": "DEMO-KA-002",
            "trip_date": date(2026, 10, 25),
            "start_location": "Bengaluru",
            "destination": "Hosur",
            "start_odometer": 16420.0,
            "end_odometer": 16468.0,
            "start_time": "10:00",
            "end_time": "11:20",
            "category": "Business",
            "purpose": "Manufacturing partner visit",
            "notes": "Actual DC fast charging session logged on return.",
            "actual_fuel_consumed": 6.4,
            "actual_fuel_cost": 72.0,
            "expenses": [
                {"category": "Toll", "amount": 60.0, "description": "Attibele Toll Plaza"},
            ],
        },
        {
            "slug": "TRIP10",
            "reg": "DEMO-GJ-007",
            "trip_date": date(2026, 10, 29),
            "start_location": "Bengaluru",
            "destination": "Mysuru",
            "start_odometer": 41580.0,
            "end_odometer": 41724.0,
            "start_time": "07:00",
            "end_time": "09:45",
            "category": "Personal",
            "purpose": "Festive family travel",
            "notes": "Ran entirely on CNG mode.",
            "actual_fuel_consumed": None,
            "actual_fuel_cost": None,
            "expenses": [
                {"category": "Toll", "amount": 165.0, "description": "Mysuru Expressway toll"},
                {"category": "Parking", "amount": 70.0, "description": "Palace visitor parking"},
            ],
        },
        {
            "slug": "TRIP11",
            "reg": "DEMO-HR-006",
            "trip_date": date(2026, 11, 5),
            "start_location": "Mangaluru",
            "destination": "Udupi",
            "start_odometer": 71410.0,
            "end_odometer": 71468.0,
            "start_time": "14:00",
            "end_time": "15:25",
            "category": "Rental",
            "purpose": "Coastal airport transfer rental",
            "notes": "Coastal NH66 smooth tarmac.",
            "actual_fuel_consumed": None,
            "actual_fuel_cost": None,
            "expenses": [
                {"category": "Parking", "amount": 60.0, "description": "Commercial parking"},
            ],
        },
        {
            "slug": "TRIP12",
            "reg": "DEMO-DL-003",
            "trip_date": date(2026, 11, 11),
            "start_location": "Bengaluru",
            "destination": "Chikmagalur",
            "start_odometer": 47730.0,
            "end_odometer": 47972.0,
            "start_time": "06:15",
            "end_time": "11:15",
            "category": "Rental",
            "purpose": "Outstation weekend charter",
            "notes": "Actual tank refill measured on return.",
            "actual_fuel_consumed": 16.8,
            "actual_fuel_cost": 1740.0,
            "expenses": [
                {"category": "Toll", "amount": 210.0, "description": "NH75 toll charges"},
                {"category": "Parking", "amount": 100.0, "description": "Resort parking"},
            ],
        },
        {
            "slug": "TRIP13",
            "reg": "DEMO-KA-009",
            "trip_date": date(2026, 11, 14),
            "start_location": "Bengaluru",
            "destination": "Tumakuru",
            "start_odometer": 6520.0,
            "end_odometer": 6592.0,
            "start_time": "08:15",
            "end_time": "09:45",
            "category": "Personal",
            "purpose": "Initial delivery run (no fuel logs yet)",
            "notes": "Delivered with dealer tank; no FuelRecord history exists yet so fuel stays Unavailable.",
            "actual_fuel_consumed": None,
            "actual_fuel_cost": None,
            "expenses": [
                {"category": "Toll", "amount": 95.0, "description": "Nelamangala-Tumakuru toll"},
            ],
        },
        {
            "slug": "TRIP14",
            "reg": "DEMO-GJ-007",
            "trip_date": date(2026, 11, 19),
            "start_location": "Mysuru",
            "destination": "Mandya",
            "start_odometer": 41840.0,
            "end_odometer": 41884.0,
            "start_time": "10:15",
            "end_time": "11:20",
            "category": "Personal",
            "purpose": "Relative visit",
            "notes": "Actual CNG refill weighed at station.",
            "actual_fuel_consumed": 1.8,
            "actual_fuel_cost": 155.0,
            "expenses": [
                {"category": "Food", "amount": 140.0, "description": "Tea & snacks"},
            ],
        },
        {
            "slug": "TRIP15",
            "reg": "DEMO-MH-001",
            "trip_date": date(2026, 11, 22),
            "start_location": "Bengaluru",
            "destination": "Tumakuru",
            "start_odometer": 24280.0,
            "end_odometer": 24354.0,
            "start_time": "09:15",
            "end_time": "10:45",
            "category": "Business",
            "purpose": "Dealer stock audit",
            "notes": "Actual petrol refill receipt attached.",
            "actual_fuel_consumed": 5.4,
            "actual_fuel_cost": 560.0,
            "expenses": [
                {"category": "Toll", "amount": 95.0, "description": "Tumakuru Road toll"},
            ],
        },
        {
            "slug": "TRIP16",
            "reg": "DEMO-KA-002",
            "trip_date": date(2026, 11, 28),
            "start_location": "Bengaluru",
            "destination": "Ramanagara",
            "start_odometer": 16690.0,
            "end_odometer": 16745.0,
            "start_time": "15:00",
            "end_time": "16:25",
            "category": "Personal",
            "purpose": "Evening highway drive",
            "notes": "Smooth EV cruise at 75 km/h.",
            "actual_fuel_consumed": None,
            "actual_fuel_cost": None,
            "expenses": [
                {"category": "Food", "amount": 240.0, "description": "Evening dinner stop"},
            ],
        },
        {
            "slug": "TRIP17",
            "reg": "DEMO-KA-004",
            "trip_date": date(2026, 12, 1),
            "start_location": "Bengaluru",
            "destination": "Kolar",
            "start_odometer": 98080.0,
            "end_odometer": 98148.0,
            "start_time": "11:00",
            "end_time": "12:30",
            "category": "Business",
            "purpose": "Parts supplier pickup",
            "notes": "NH75 highway transit.",
            "actual_fuel_consumed": None,
            "actual_fuel_cost": None,
            "expenses": [
                {"category": "Food", "amount": 180.0, "description": "Lunch break"},
            ],
        },
        {
            "slug": "TRIP18",
            "reg": "DEMO-MH-001",
            "trip_date": date(2026, 12, 3),
            "start_location": "Bengaluru Indiranagar",
            "destination": "Kempegowda Airport",
            "start_odometer": 24410.0,
            "end_odometer": 24452.0,
            "start_time": "05:45",
            "end_time": "06:40",
            "category": "Personal",
            "purpose": "Early morning airport drop",
            "notes": "Airport expressway toll + short stay parking.",
            "actual_fuel_consumed": None,
            "actual_fuel_cost": None,
            "expenses": [
                {"category": "Toll", "amount": 115.0, "description": "Sadahalli Airport Toll"},
                {"category": "Parking", "amount": 120.0, "description": "Terminal arrival parking"},
            ],
        },
        {
            "slug": "TRIP19",
            "reg": "DEMO-HR-006",
            "trip_date": date(2026, 12, 5),
            "start_location": "Mysuru",
            "destination": "Bengaluru",
            "start_odometer": 71790.0,
            "end_odometer": 71936.0,
            "start_time": "16:30",
            "end_time": "19:15",
            "category": "Business",
            "purpose": "Executive return transit",
            "notes": "Actual diesel consumption logged after full-tank top-up.",
            "actual_fuel_consumed": 12.8,
            "actual_fuel_cost": 1152.0,
            "expenses": [
                {"category": "Toll", "amount": 165.0, "description": "Expressway toll"},
                {"category": "Other", "amount": 120.0, "description": "Windshield wash & quick clean"},
            ],
        },
        {
            "slug": "TRIP20",
            "reg": "DEMO-KA-009",
            "trip_date": date(2026, 12, 6),
            "start_location": "Bengaluru",
            "destination": "Hassan",
            "start_odometer": 6640.0,
            "end_odometer": 6824.0,
            "start_time": "07:00",
            "end_time": "10:30",
            "category": "Business",
            "purpose": "Outstation client demo (Hybrid actual fill logged)",
            "notes": "Actual Hybrid fuel consumption recorded at destination pump.",
            "actual_fuel_consumed": 9.2,
            "actual_fuel_cost": 952.0,
            "expenses": [
                {"category": "Toll", "amount": 210.0, "description": "NH75 expressway tolls"},
                {"category": "Food", "amount": 310.0, "description": "Client coffee & lunch"},
            ],
        },
    ]


def _get_or_create_hybrid_vehicle(dry_run: bool = False):
    """
    Ensure one non-duplicate Hybrid vehicle (DEMO-KA-009) exists with zero
    FuelRecords so Hybrid units (L) and 'Unavailable' fuel history are genuinely
    demonstrated without modifying any existing vehicle's FuelRecords.
    """
    existing = Vehicle.query.filter_by(registration_number="DEMO-KA-009").first()
    if existing:
        return existing, False

    if dry_run:
        return None, True

    health = calculate_health_score(
        manufacturing_year=2025,
        odometer_km=6850.0,
        service_history="Full",
        reported_issues=0,
    )
    valuation = calculate_resale_value(
        make="Toyota",
        model="Urban Cruiser Hyryder",
        manufacturing_year=2025,
        odometer_km=6850.0,
        health_score=health["score"],
        fuel_type="Hybrid",
        transmission="Automatic",
        engine="auto",
        variant="V Strong Hybrid",
        service_history="Full",
        reported_issues=0,
        original_showroom_price=1999000.0,
    )

    veh = Vehicle(
        make="Toyota",
        model="Urban Cruiser Hyryder",
        variant="V Strong Hybrid",
        transmission="Automatic",
        registration_number="DEMO-KA-009",
        manufacturing_year=2025,
        odometer_km=6850.0,
        fuel_type="Hybrid",
        service_history="Full",
        reported_issues=0,
        original_showroom_price=1999000.0,
        showroom_price_source="Demo Reference",
        showroom_price_verified=False,
        current_market_price=valuation.get("current_market_price"),
        health_score=health["score"],
        health_status=health["status"],
        estimated_resale_value=valuation["estimated_value"],
        notes=f"{DEMO_VEHICLE_TAG} Added solely for Hybrid & Unavailable fuel history demo.",
    )
    db.session.add(veh)
    db.session.flush()
    return veh, True


def seed_demo_trips(dry_run: bool = False) -> dict:
    """Insert demo trips and synchronized trip expenses idempotently."""
    specs = _build_demo_trip_specs()
    vehicles_by_reg = {v.registration_number: v for v in Vehicle.query.all()}

    created_vehicle = False
    if "DEMO-KA-009" not in vehicles_by_reg:
        hybrid_v, created_vehicle = _get_or_create_hybrid_vehicle(dry_run=dry_run)
        if hybrid_v:
            vehicles_by_reg["DEMO-KA-009"] = hybrid_v

    inserted_trips = 0
    skipped_trips = 0
    inserted_expenses = 0
    vehicles_used = set()
    fuel_scenario_counts = {"Actual": 0, "Estimated": 0, "Unavailable": 0}

    for spec in specs:
        marker = f"{DEMO_TRIP_PREFIX}{spec['slug']}]"
        already = Trip.query.filter(Trip.notes.contains(marker)).first()
        if already:
            skipped_trips += 1
            continue

        veh = vehicles_by_reg.get(spec["reg"])
        if veh is None:
            if dry_run and spec["reg"] == "DEMO-KA-009":
                vehicles_used.add("DEMO-KA-009 (Planned Hybrid)")
                inserted_trips += 1
                inserted_expenses += len(spec["expenses"])
                continue
            print(f"[SKIP] Vehicle {spec['reg']} not found for {spec['slug']}")
            skipped_trips += 1
            continue

        start_dt, end_dt, dur_sec, time_err = parse_trip_times(
            spec["trip_date"], spec["start_time"], spec["end_time"]
        )
        if time_err:
            raise ValueError(f"{spec['slug']}: {time_err}")

        distance_km = round(spec["end_odometer"] - spec["start_odometer"], 2)
        if distance_km < 0:
            raise ValueError(f"{spec['slug']}: end_odometer < start_odometer")

        fuel_details = calculate_trip_fuel_details(
            veh,
            distance_km,
            actual_fuel_consumed=spec["actual_fuel_consumed"],
            actual_fuel_cost=spec["actual_fuel_cost"],
        )

        # Determine source scenario for reporting
        if fuel_details["actual_fuel_consumed"] is not None or fuel_details["actual_fuel_cost"] is not None:
            fuel_scenario_counts["Actual"] += 1
        elif fuel_details["estimated_fuel_consumed"] is not None or fuel_details["estimated_fuel_cost"] is not None:
            fuel_scenario_counts["Estimated"] += 1
        else:
            fuel_scenario_counts["Unavailable"] += 1

        vehicles_used.add(f"{veh.registration_number} ({veh.make} {veh.model}, {veh.fuel_type})")

        if dry_run:
            inserted_trips += 1
            inserted_expenses += len(spec["expenses"])
            continue

        trip = Trip(
            vehicle_id=veh.id,
            trip_date=spec["trip_date"],
            start_time=start_dt,
            end_time=end_dt,
            duration_seconds=dur_sec,
            start_location=spec["start_location"],
            destination=spec["destination"],
            start_odometer=spec["start_odometer"],
            end_odometer=spec["end_odometer"],
            distance_km=distance_km,
            purpose=spec["purpose"],
            category=spec["category"],
            notes=f"{spec['notes']} {marker}",
            fuel_type=fuel_details["fuel_type"],
            fuel_unit=fuel_details["fuel_unit"],
            actual_fuel_consumed=fuel_details["actual_fuel_consumed"],
            actual_fuel_cost=fuel_details["actual_fuel_cost"],
            estimated_fuel_consumed=fuel_details["estimated_fuel_consumed"],
            estimated_fuel_cost=fuel_details["estimated_fuel_cost"],
            fuel_calculation_method=fuel_details["fuel_calculation_method"],
            is_fuel_estimated=fuel_details["is_fuel_estimated"],
        )
        db.session.add(trip)
        db.session.flush()
        inserted_trips += 1

        for exp_spec in spec["expenses"]:
            te = TripExpense(
                trip_id=trip.id,
                vehicle_id=veh.id,
                expense_date=spec["trip_date"],
                category=exp_spec["category"],
                amount=round(exp_spec["amount"], 2),
                description=exp_spec["description"],
            )
            db.session.add(te)
            db.session.flush()
            sync_trip_expense_to_ledger(te, trip)
            inserted_expenses += 1

    if not dry_run:
        db.session.commit()

    return {
        "dry_run": dry_run,
        "created_hybrid_vehicle": created_vehicle,
        "inserted_trips": inserted_trips,
        "skipped_trips": skipped_trips,
        "inserted_expenses": inserted_expenses,
        "vehicles_used": sorted(list(vehicles_used)),
        "fuel_scenarios": fuel_scenario_counts,
    }


def remove_demo_trips(dry_run: bool = False) -> dict:
    """Safely remove ONLY demo trips, their synced expenses, and the demo Hybrid vehicle (if unused)."""
    demo_trips = Trip.query.filter(Trip.notes.contains(DEMO_TRIP_PREFIX)).all()
    removed_trips = len(demo_trips)
    removed_trip_expenses = 0

    for t in demo_trips:
        tes = t.trip_expenses.all()
        removed_trip_expenses += len(tes)
        if not dry_run:
            for te in tes:
                delete_synced_expense_for_trip_expense(te)
            db.session.delete(t)

    if not dry_run:
        db.session.flush()

    removed_hybrid = False
    hybrid_v = Vehicle.query.filter_by(registration_number="DEMO-KA-009").first()
    if hybrid_v and hybrid_v.notes and DEMO_VEHICLE_TAG in hybrid_v.notes:
        remaining_user_data = (
            hybrid_v.trips.count()
            + hybrid_v.fuel_records.count()
            + hybrid_v.maintenance_records.count()
            + hybrid_v.expense_records.count()
        )
        if remaining_user_data == 0:
            removed_hybrid = True
            if not dry_run:
                db.session.delete(hybrid_v)

    if not dry_run:
        db.session.commit()

    return {
        "dry_run": dry_run,
        "removed_trips": removed_trips,
        "removed_trip_expenses": removed_trip_expenses,
        "removed_hybrid_vehicle": removed_hybrid,
    }


def main():
    parser = argparse.ArgumentParser(description="Safe CAR OS Trip Demo Data Seeder")
    parser.add_argument("--dry-run", action="store_true", help="Preview changes without committing")
    parser.add_argument("--remove", action="store_true", help="Remove only seeded demo trip records")
    args = parser.parse_args()

    app = create_app("development")
    with app.app_context():
        try:
            if args.remove:
                res = remove_demo_trips(dry_run=args.dry_run)
                print("=== Demo Trip Removal Summary ===")
                print(f"Dry Run:                 {res['dry_run']}")
                print(f"Removed Demo Trips:      {res['removed_trips']}")
                print(f"Removed Trip Expenses:   {res['removed_trip_expenses']}")
                print(f"Removed Demo Hybrid Car: {res['removed_hybrid_vehicle']}")
                return

            res = seed_demo_trips(dry_run=args.dry_run)
            print("=== Demo Trip Seeding Summary ===")
            print(f"Dry Run:                 {res['dry_run']}")
            print(f"Hybrid Vehicle Created:  {res['created_hybrid_vehicle']}")
            print(f"Inserted Demo Trips:     {res['inserted_trips']}")
            print(f"Skipped Existing Trips:  {res['skipped_trips']}")
            print(f"Inserted Trip Expenses:  {res['inserted_expenses']}")
            print(f"Fuel Scenarios Added:    {res['fuel_scenarios']}")
            print("Vehicles Used:")
            for v_label in res["vehicles_used"]:
                print(f"  - {v_label}")

            if not args.dry_run:
                all_trips = Trip.query.all()
                analytics = aggregate_trip_analytics(all_trips, vehicles=Vehicle.query.all())
                print("\n=== Live Dashboard Totals (/trips) ===")
                print(f"Total Trips:             {analytics['total_trips']}")
                print(f"Total Distance:          {analytics['total_distance_km']} km")
                print(f"Total Fuel Cost:         Rs. {analytics['total_fuel_cost']:,.2f}")
                print(f"Total Other Expenses:    Rs. {analytics['total_other_expenses']:,.2f}")
                print(f"Total Trip Cost:         Rs. {analytics['total_trip_cost']:,.2f}")
                print(f"Avg Cost/km:             Rs. {analytics['avg_cost_per_km']}")
                if analytics["most_used_vehicle"]:
                    mu = analytics["most_used_vehicle"]
                    print(f"Most-Used Vehicle:       {mu['label']} ({mu['distance_km']} km)")
        except Exception as exc:
            db.session.rollback()
            print(f"[ERROR] Transaction rolled back: {exc}")
            sys.exit(1)


if __name__ == "__main__":
    main()
