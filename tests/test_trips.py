"""
Comprehensive unit & integration tests for simplified Manual Odometer Trip Management.
Covers:
  - Trip Dashboard, History, Add Manual, Detail, Edit, Delete routes
  - Verification that GPS tracking routes (/trips/track, /api/trips/gps/*) are removed (404)
  - Manual odometer validation (end >= start, valid vehicle, start/end time duration)
  - Fuel & Energy calculation (Petrol/Diesel L, CNG kg, EV kWh, Hybrid)
  - Strict distinction between Actual vs Estimated vs Unavailable fuel data
  - Other Trip Expenses (Toll, Parking, Food, Other) synced 1:1 with ExpenseRecord
  - Zero double-counting in Fleet TCO (/api/dashboard, /api/reports)
  - Trip History filters (vehicle, date range, category) & Monthly Analytics
"""
import os
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import unittest
from datetime import date

from app import create_app
from models import db, Vehicle, FuelRecord, ExpenseRecord, Trip, TripExpense


class TestManualTripManagement(unittest.TestCase):

    def setUp(self):
        self.app = create_app("testing")
        self.client = self.app.test_client()
        with self.app.app_context():
            db.create_all()
            v_petrol = Vehicle(
                make="Hyundai", model="Creta", registration_number="KA01TR1001",
                manufacturing_year=2022, odometer_km=20000.0, fuel_type="Petrol",
                service_history="Full", reported_issues=0,
            )
            v_ev = Vehicle(
                make="Tata", model="Nexon EV", registration_number="KA02EV2002",
                manufacturing_year=2023, odometer_km=12000.0, fuel_type="Electric",
                service_history="Full", reported_issues=0,
            )
            v_cng = Vehicle(
                make="Maruti Suzuki", model="Baleno", registration_number="KA03CN3003",
                manufacturing_year=2023, odometer_km=15000.0, fuel_type="CNG",
                service_history="Full", reported_issues=0,
            )
            v_hybrid = Vehicle(
                make="Toyota", model="Hyryder", registration_number="KA04HY4004",
                manufacturing_year=2024, odometer_km=8000.0, fuel_type="Hybrid",
                service_history="Full", reported_issues=0,
            )
            db.session.add_all([v_petrol, v_ev, v_cng, v_hybrid])
            db.session.flush()

            # Fuel records: Petrol (15 km/L, ₹105/L), EV (7 km/kWh, ₹10/kWh), Hybrid (20 km/L, ₹100/L)
            # CNG intentionally has NO FuelRecords to test honest Unavailable handling
            db.session.add(FuelRecord(
                vehicle_id=v_petrol.id, date=date(2026, 1, 5),
                distance_km=450.0, quantity=30.0, cost=3150.0, fuel_type="Petrol",
            ))
            db.session.add(FuelRecord(
                vehicle_id=v_ev.id, date=date(2026, 1, 8),
                distance_km=210.0, quantity=30.0, cost=300.0, fuel_type="Electric",
            ))
            db.session.add(FuelRecord(
                vehicle_id=v_hybrid.id, date=date(2026, 1, 10),
                distance_km=400.0, quantity=20.0, cost=2000.0, fuel_type="Hybrid",
            ))
            db.session.commit()

            self.petrol_id = v_petrol.id
            self.ev_id = v_ev.id
            self.cng_id = v_cng.id
            self.hybrid_id = v_hybrid.id

    def tearDown(self):
        with self.app.app_context():
            db.session.remove()
            db.drop_all()

    # ── Navigation & GPS Removal Verification ────────────────────────────────

    def test_manual_pages_load_and_gps_routes_removed(self):
        for path in ["/trips", "/trips/add", "/trips/history"]:
            resp = self.client.get(path)
            self.assertEqual(resp.status_code, 200, f"Failed loading {path}")
            self.assertIn(b'data-path="/trips"', resp.data)
            self.assertNotIn(b"leaflet", resp.data.lower())
            self.assertNotIn(b"geolocation", resp.data.lower())

        # Ensure GPS routes return 404
        self.assertEqual(self.client.get("/trips/track").status_code, 404)
        self.assertEqual(self.client.post("/api/trips/gps/start", json={}).status_code, 404)

    # ── Manual Entry, Duration, Distance & Estimated Fuel ────────────────────

    def test_manual_trip_with_time_duration_estimated_fuel_and_other_expenses(self):
        resp = self.client.post("/trips/add", data={
            "vehicle_id": str(self.petrol_id),
            "trip_date": "2026-02-10",
            "start_location": "Bengaluru",
            "destination": "Mysuru",
            "start_odometer": "20000",
            "end_odometer": "20150",
            "start_time": "08:30",
            "end_time": "11:00",
            "category": "Business",
            "purpose": "Client inspection",
            "notes": "Expressway drive",
            "expense_category[]": ["Toll", "Parking", "Food"],
            "expense_amount[]": ["250", "50", "150"],
            "expense_description[]": ["Expressway Toll", "Mall Parking", "Breakfast"],
        }, follow_redirects=True)
        self.assertEqual(resp.status_code, 200)

        with self.app.app_context():
            trip = Trip.query.filter_by(vehicle_id=self.petrol_id).first()
            self.assertIsNotNone(trip)
            self.assertEqual(trip.distance_km, 150.0)
            self.assertEqual(trip.duration_seconds, 9000)
            self.assertEqual(trip.duration_formatted, "2h 30m")
            self.assertEqual(trip.category, "Business")

            # Estimated fuel: 150 km / 15 km/L = 10.0 L; 10 L * ₹105/L = ₹1,050
            self.assertEqual(trip.fuel_data_source, "Estimated")
            self.assertTrue(trip.is_fuel_estimated)
            self.assertEqual(trip.fuel_unit, "L")
            self.assertAlmostEqual(trip.effective_fuel_consumed, 10.0, places=2)
            self.assertAlmostEqual(trip.effective_fuel_cost, 1050.0, places=2)

            # Other expenses: 250 + 50 + 150 = 450; Total = 1050 + 450 = 1500; Cost/km = 10.0
            self.assertAlmostEqual(trip.other_expenses_total, 450.0, places=2)
            self.assertAlmostEqual(trip.total_trip_cost, 1500.0, places=2)
            self.assertAlmostEqual(trip.cost_per_km, 10.0, places=2)

            # 3 synced ExpenseRecords with linked_trip_expense_id
            synced = ExpenseRecord.query.filter(ExpenseRecord.linked_trip_expense_id.isnot(None)).all()
            self.assertEqual(len(synced), 3)
            self.assertAlmostEqual(sum(e.amount for e in synced), 450.0, places=2)

    def test_actual_trip_fuel_distinct_from_estimated(self):
        """User-recorded actual trip fuel consumed and cost must be labeled Actual, not Estimated."""
        resp = self.client.post("/trips/add", data={
            "vehicle_id": str(self.ev_id),
            "trip_date": "2026-02-14",
            "start_location": "Bengaluru",
            "destination": "Tumakuru",
            "start_odometer": "12000",
            "end_odometer": "12080",
            "start_time": "09:00",
            "end_time": "10:45",
            "category": "Personal",
            "actual_fuel_consumed": "12.5",
            "actual_fuel_cost": "180.0",
        }, follow_redirects=True)
        self.assertEqual(resp.status_code, 200)

        with self.app.app_context():
            trip = Trip.query.filter_by(vehicle_id=self.ev_id).first()
            self.assertIsNotNone(trip)
            self.assertEqual(trip.fuel_unit, "kWh")
            self.assertEqual(trip.fuel_data_source, "Actual")
            self.assertFalse(trip.is_fuel_estimated)
            self.assertAlmostEqual(trip.actual_fuel_consumed, 12.5, places=2)
            self.assertAlmostEqual(trip.actual_fuel_cost, 180.0, places=2)
            self.assertAlmostEqual(trip.effective_fuel_cost, 180.0, places=2)
            self.assertAlmostEqual(trip.cost_per_km, 2.25, places=2)

    def test_hybrid_vehicle_and_cng_unavailable_fuel(self):
        """Hybrid uses L from records; CNG with zero FuelRecords reports Unavailable honestly."""
        # Hybrid
        self.client.post("/trips/add", data={
            "vehicle_id": str(self.hybrid_id),
            "trip_date": "2026-02-16",
            "start_location": "City A",
            "destination": "City B",
            "start_odometer": "8000",
            "end_odometer": "8100",
            "category": "Rental",
        })
        with self.app.app_context():
            t_hyb = Trip.query.filter_by(vehicle_id=self.hybrid_id).first()
            self.assertEqual(t_hyb.fuel_unit, "L")
            self.assertAlmostEqual(t_hyb.effective_fuel_consumed, 5.0, places=2)
            self.assertAlmostEqual(t_hyb.effective_fuel_cost, 500.0, places=2)
            self.assertEqual(t_hyb.fuel_data_source, "Estimated")

        # CNG without FuelRecords
        self.client.post("/trips/add", data={
            "vehicle_id": str(self.cng_id),
            "trip_date": "2026-02-17",
            "start_location": "City C",
            "destination": "City D",
            "start_odometer": "15000",
            "end_odometer": "15050",
            "category": "Personal",
        })
        with self.app.app_context():
            t_cng = Trip.query.filter_by(vehicle_id=self.cng_id).first()
            self.assertEqual(t_cng.fuel_unit, "kg")
            self.assertEqual(t_cng.fuel_data_source, "Unavailable")
            self.assertIsNone(t_cng.effective_fuel_consumed)
            self.assertIsNone(t_cng.effective_fuel_cost)
            self.assertIsNone(t_cng.total_trip_cost)
            self.assertIsNone(t_cng.cost_per_km)

    # ── Server-Side Validation ───────────────────────────────────────────────

    def test_validation_rejects_invalid_odometer_time_and_vehicle(self):
        # End odometer < start odometer
        resp = self.client.post("/trips/add", data={
            "vehicle_id": str(self.petrol_id),
            "trip_date": "2026-02-10",
            "start_location": "A",
            "destination": "B",
            "start_odometer": "20500",
            "end_odometer": "20400",
            "category": "Personal",
        }, follow_redirects=True)
        self.assertIn(b"cannot be less than starting odometer", resp.data)
        with self.app.app_context():
            self.assertEqual(Trip.query.count(), 0)

        # End time before start time
        resp_t = self.client.post("/trips/add", data={
            "vehicle_id": str(self.petrol_id),
            "trip_date": "2026-02-10",
            "start_location": "A",
            "destination": "B",
            "start_odometer": "20000",
            "end_odometer": "20020",
            "start_time": "14:00",
            "end_time": "12:00",
            "category": "Personal",
        }, follow_redirects=True)
        self.assertIn(b"End Time cannot be earlier than Start Time", resp_t.data)
        with self.app.app_context():
            self.assertEqual(Trip.query.count(), 0)

        # Non-existent vehicle
        resp_v = self.client.post("/trips/add", data={
            "vehicle_id": "999999",
            "trip_date": "2026-02-10",
            "start_location": "A",
            "destination": "B",
            "start_odometer": "100",
            "end_odometer": "120",
            "category": "Personal",
        }, follow_redirects=True)
        self.assertIn(b"valid registered vehicle", resp_v.data)
        with self.app.app_context():
            self.assertEqual(Trip.query.count(), 0)

    # ── Edit, Delete & Expense Ledger Sync / TCO Anti-Double-Counting ────────

    def test_edit_delete_and_tco_no_double_counting(self):
        self.client.post("/trips/add", data={
            "vehicle_id": str(self.petrol_id),
            "trip_date": "2026-02-20",
            "start_location": "Bengaluru",
            "destination": "Pune",
            "start_odometer": "20000",
            "end_odometer": "20150",  # est fuel = ₹1,050 (must NOT double-count on top of FuelRecord!)
            "start_time": "06:00",
            "end_time": "09:00",
            "category": "Business",
            "expense_category[]": ["Toll"],
            "expense_amount[]": ["400"],
            "expense_description[]": ["Highway Toll"],
        })

        # Verify Fleet TCO counts Toll (400) ONCE and uses FuelRecords (3150+300+2000=5450)
        dash = self.client.get("/api/dashboard").get_json()
        self.assertAlmostEqual(dash["non_maint_expenses"], 400.0, places=2)
        self.assertAlmostEqual(dash["total_tco"], 5850.0, places=2)

        with self.app.app_context():
            trip = Trip.query.filter_by(vehicle_id=self.petrol_id).first()
            tid = trip.id

        # Edit trip distance 150 -> 300 km and add inline Parking expense
        self.client.post(f"/trips/{tid}/edit", data={
            "vehicle_id": str(self.petrol_id),
            "trip_date": "2026-02-21",
            "start_location": "Bengaluru",
            "destination": "Pune",
            "start_odometer": "20000",
            "end_odometer": "20300",
            "start_time": "06:00",
            "end_time": "10:00",
            "category": "Business",
        })
        self.client.post(f"/trips/{tid}/expenses/add", data={
            "category": "Parking",
            "amount": "100",
            "description": "Hotel Parking",
        })

        with self.app.app_context():
            trip = db.session.get(Trip, tid)
            self.assertEqual(trip.distance_km, 300.0)
            self.assertEqual(trip.duration_formatted, "4h 0m")
            self.assertAlmostEqual(trip.other_expenses_total, 500.0, places=2)
            # 300 km / 15 = 20L * ₹105 = ₹2100 fuel + ₹500 other = ₹2600
            self.assertAlmostEqual(trip.total_trip_cost, 2600.0, places=2)

        # Deleting trip removes TripExpenses and synced ExpenseRecords
        self.client.post(f"/trips/{tid}/delete", follow_redirects=True)
        with self.app.app_context():
            self.assertIsNone(db.session.get(Trip, tid))
            self.assertEqual(TripExpense.query.count(), 0)
            self.assertEqual(ExpenseRecord.query.count(), 0)

    # ── Filters & Monthly Analytics ──────────────────────────────────────────

    def test_trip_history_filters_and_monthly_analytics(self):
        self.client.post("/trips/add", data={
            "vehicle_id": str(self.petrol_id),
            "trip_date": "2026-01-15",
            "start_location": "Loc1",
            "destination": "Dest1",
            "start_odometer": "20000",
            "end_odometer": "20150",
            "category": "Personal",
            "expense_category[]": ["Toll"],
            "expense_amount[]": ["100"],
            "expense_description[]": ["Toll 1"],
        })
        self.client.post("/trips/add", data={
            "vehicle_id": str(self.ev_id),
            "trip_date": "2026-02-20",
            "start_location": "Loc2",
            "destination": "Dest2",
            "start_odometer": "12000",
            "end_odometer": "12070",
            "category": "Business",
            "expense_category[]": ["Food"],
            "expense_amount[]": ["200"],
            "expense_description[]": ["Lunch"],
        })

        # Filter by category
        resp_bus = self.client.get("/trips/history?category=Business")
        self.assertIn(b"Dest2", resp_bus.data)
        self.assertNotIn(b"Dest1", resp_bus.data)

        # Filter by date range Jan only
        resp_jan = self.client.get("/trips/history?date_from=2026-01-01&date_to=2026-01-31")
        self.assertIn(b"Dest1", resp_jan.data)
        self.assertNotIn(b"Dest2", resp_jan.data)

        # Analytics API
        analytics = self.client.get("/api/trips/analytics").get_json()
        self.assertEqual(analytics["total_trips"], 2)
        self.assertAlmostEqual(analytics["total_distance_km"], 220.0, places=1)
        self.assertAlmostEqual(analytics["total_other_expenses"], 300.0, places=2)
        # Fuel: Petrol 10L * 105 = 1050; EV 10kWh * 10 = 100 => total fuel = 1150
        self.assertAlmostEqual(analytics["total_fuel_cost"], 1150.0, places=2)
        self.assertAlmostEqual(analytics["total_trip_cost"], 1450.0, places=2)
        self.assertIsNotNone(analytics["avg_cost_per_km"])
        self.assertEqual(analytics["most_used_vehicle"]["registration_number"], "KA01TR1001")
        self.assertEqual(len(analytics["monthly_stats"]), 2)
        self.assertEqual(analytics["segregated_fuel"]["Petrol"]["unit"], "L")
        self.assertEqual(analytics["segregated_fuel"]["Electric"]["unit"], "kWh")


if __name__ == "__main__":
    unittest.main()
