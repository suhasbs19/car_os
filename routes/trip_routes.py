"""
Trip Management routes: Dashboard, Manual Trip Entry, Trip History,
Trip Details, Edit/Delete, Trip Expenses, and Monthly Analytics.
"""
from datetime import date
from flask import Blueprint, flash, jsonify, redirect, render_template, request, url_for

from models import db, Trip, TripExpense, Vehicle
from services.trip_service import (
    TRIP_CATEGORIES,
    TRIP_EXPENSE_CATEGORIES,
    aggregate_trip_analytics,
    calculate_trip_fuel_details,
    delete_synced_expense_for_trip_expense,
    parse_trip_times,
    sync_trip_expense_to_ledger,
)

trip_bp = Blueprint("trips", __name__)


def _apply_fuel_details(
    trip: Trip,
    vehicle: Vehicle,
    actual_fuel_consumed=None,
    actual_fuel_cost=None,
) -> dict:
    """Compute and persist actual or estimated fuel/energy details on Trip."""
    details = calculate_trip_fuel_details(
        vehicle,
        trip.distance_km or 0.0,
        actual_fuel_consumed=actual_fuel_consumed,
        actual_fuel_cost=actual_fuel_cost,
    )
    trip.fuel_type = details["fuel_type"]
    trip.fuel_unit = details["fuel_unit"]
    trip.actual_fuel_consumed = details["actual_fuel_consumed"]
    trip.actual_fuel_cost = details["actual_fuel_cost"]
    trip.estimated_fuel_consumed = details["estimated_fuel_consumed"]
    trip.estimated_fuel_cost = details["estimated_fuel_cost"]
    trip.fuel_calculation_method = details["fuel_calculation_method"]
    trip.is_fuel_estimated = details["is_fuel_estimated"]
    return details


def _parse_optional_positive_float(raw_str: str, label: str, errors: list):
    val_s = (raw_str or "").strip()
    if not val_s:
        return None
    try:
        v = float(val_s)
        if v <= 0:
            errors.append(f"{label} must be greater than zero.")
            return None
        return round(v, 2)
    except ValueError:
        errors.append(f"{label} must be a valid number.")
        return None


# ── Dashboard & Monthly Analytics ────────────────────────────────────────────

@trip_bp.route("/trips")
def dashboard():
    vehicle_id = request.args.get("vehicle_id", type=int)
    vehicles = Vehicle.query.order_by(Vehicle.make, Vehicle.model).all()

    query = Trip.query
    if vehicle_id:
        query = query.filter_by(vehicle_id=vehicle_id)

    trips = query.order_by(Trip.trip_date.desc(), Trip.created_at.desc()).all()
    analytics = aggregate_trip_analytics(
        trips,
        vehicles=[db.session.get(Vehicle, vehicle_id)] if vehicle_id else vehicles,
    )
    recent_trips = trips[:8]

    return render_template(
        "trips.html",
        analytics=analytics,
        recent_trips=recent_trips,
        vehicles=vehicles,
        vehicle_id=vehicle_id,
    )


# ── Trip History ─────────────────────────────────────────────────────────────

@trip_bp.route("/trips/history")
def trip_history():
    vehicle_id = request.args.get("vehicle_id", type=int)
    date_from_str = request.args.get("date_from", "").strip()
    date_to_str = request.args.get("date_to", "").strip()
    category_filter = request.args.get("category", "").strip()

    query = Trip.query
    if vehicle_id:
        query = query.filter_by(vehicle_id=vehicle_id)
    if category_filter and category_filter in TRIP_CATEGORIES:
        query = query.filter_by(category=category_filter)

    if date_from_str:
        try:
            query = query.filter(Trip.trip_date >= date.fromisoformat(date_from_str))
        except ValueError:
            pass
    if date_to_str:
        try:
            query = query.filter(Trip.trip_date <= date.fromisoformat(date_to_str))
        except ValueError:
            pass

    trips = query.order_by(Trip.trip_date.desc(), Trip.created_at.desc()).all()
    vehicles = Vehicle.query.order_by(Vehicle.make, Vehicle.model).all()
    summary = aggregate_trip_analytics(trips)

    return render_template(
        "trip_history.html",
        trips=trips,
        vehicles=vehicles,
        summary=summary,
        categories=TRIP_CATEGORIES,
        vehicle_id=vehicle_id,
        date_from=date_from_str,
        date_to=date_to_str,
        category_filter=category_filter,
    )


# ── Manual Trip Entry ────────────────────────────────────────────────────────

@trip_bp.route("/trips/add", methods=["GET", "POST"])
def add_trip():
    vehicles = Vehicle.query.order_by(Vehicle.make, Vehicle.model).all()

    if request.method == "POST":
        errors = []
        vehicle_id = request.form.get("vehicle_id", type=int)
        date_str = request.form.get("trip_date", "").strip()
        start_location = request.form.get("start_location", "").strip()
        destination = request.form.get("destination", "").strip()
        start_odo_str = request.form.get("start_odometer", "").strip()
        end_odo_str = request.form.get("end_odometer", "").strip()
        start_time_str = request.form.get("start_time", "").strip()
        end_time_str = request.form.get("end_time", "").strip()
        purpose = request.form.get("purpose", "").strip()
        category = request.form.get("category", "Personal").strip()
        notes = request.form.get("notes", "").strip()
        sync_odo = request.form.get("sync_vehicle_odometer") in ["on", "true", "1"]

        actual_fuel_consumed = _parse_optional_positive_float(
            request.form.get("actual_fuel_consumed", ""), "Actual fuel/energy consumed", errors
        )
        actual_fuel_cost = _parse_optional_positive_float(
            request.form.get("actual_fuel_cost", ""), "Actual fuel cost", errors
        )

        vehicle = db.session.get(Vehicle, vehicle_id) if vehicle_id else None
        if not vehicle_id or not vehicle:
            errors.append("Please select a valid registered vehicle.")

        trip_date = None
        if not date_str:
            trip_date = date.today()
        else:
            try:
                trip_date = date.fromisoformat(date_str)
            except ValueError:
                errors.append("Invalid trip date format (must be YYYY-MM-DD).")

        start_dt, end_dt, duration_seconds, time_err = parse_trip_times(
            trip_date or date.today(), start_time_str, end_time_str
        )
        if time_err:
            errors.append(time_err)

        if not start_location:
            errors.append("Starting location is required.")
        if not destination:
            errors.append("Destination is required.")

        start_odo = None
        end_odo = None
        try:
            start_odo = float(start_odo_str)
            if start_odo < 0:
                errors.append("Starting odometer cannot be negative.")
        except ValueError:
            errors.append("Starting odometer must be a valid number.")

        try:
            end_odo = float(end_odo_str)
            if end_odo < 0:
                errors.append("Ending odometer cannot be negative.")
        except ValueError:
            errors.append("Ending odometer must be a valid number.")

        if start_odo is not None and end_odo is not None and end_odo < start_odo:
            errors.append("Ending odometer cannot be less than starting odometer.")

        if category not in TRIP_CATEGORIES:
            errors.append("Trip category must be Personal, Business, or Rental.")

        # Validate optional additional expenses (Toll, Parking, Food, Other)
        pending_expenses = []
        exp_cats = request.form.getlist("expense_category[]")
        exp_amts = request.form.getlist("expense_amount[]")
        exp_descs = request.form.getlist("expense_description[]")
        for idx, amt_raw in enumerate(exp_amts):
            amt_s = (amt_raw or "").strip()
            if not amt_s:
                continue
            cat_s = (exp_cats[idx] if idx < len(exp_cats) else "Other").strip() or "Other"
            desc_s = (exp_descs[idx] if idx < len(exp_descs) else "").strip()
            if cat_s not in TRIP_EXPENSE_CATEGORIES:
                cat_s = "Other"
            try:
                val_amt = float(amt_s)
                if val_amt <= 0:
                    errors.append(f"Trip expense #{idx + 1} ({cat_s}) must be greater than zero.")
                else:
                    pending_expenses.append({"category": cat_s, "amount": round(val_amt, 2), "description": desc_s})
            except ValueError:
                errors.append(f"Trip expense #{idx + 1} amount must be numeric.")

        if errors:
            for e in errors:
                flash(e, "error")
            return render_template(
                "add_trip.html",
                vehicles=vehicles,
                categories=TRIP_CATEGORIES,
                expense_categories=TRIP_EXPENSE_CATEGORIES,
                form_data=request.form,
                today_iso=date.today().isoformat(),
            )

        distance_km = round(end_odo - start_odo, 2)
        trip = Trip(
            vehicle_id=vehicle.id,
            trip_date=trip_date,
            start_time=start_dt,
            end_time=end_dt,
            duration_seconds=duration_seconds,
            start_location=start_location,
            destination=destination,
            start_odometer=start_odo,
            end_odometer=end_odo,
            distance_km=distance_km,
            purpose=purpose or None,
            category=category,
            notes=notes or None,
        )
        _apply_fuel_details(
            trip, vehicle,
            actual_fuel_consumed=actual_fuel_consumed,
            actual_fuel_cost=actual_fuel_cost,
        )
        db.session.add(trip)
        db.session.flush()

        for pe in pending_expenses:
            te = TripExpense(
                trip_id=trip.id,
                vehicle_id=vehicle.id,
                expense_date=trip_date,
                category=pe["category"],
                amount=pe["amount"],
                description=pe["description"] or None,
            )
            db.session.add(te)
            db.session.flush()
            sync_trip_expense_to_ledger(te, trip)

        if sync_odo and end_odo > (vehicle.odometer_km or 0):
            vehicle.odometer_km = end_odo

        try:
            db.session.commit()
            flash(f"Trip recorded ({distance_km:.1f} km).", "success")
            return redirect(url_for("trips.trip_detail", trip_id=trip.id))
        except Exception as exc:
            db.session.rollback()
            flash(f"Database error: {str(exc)}", "error")

    preselect = request.args.get("vehicle_id", type=int)
    return render_template(
        "add_trip.html",
        vehicles=vehicles,
        categories=TRIP_CATEGORIES,
        expense_categories=TRIP_EXPENSE_CATEGORIES,
        form_data={"vehicle_id": preselect or "", "trip_date": date.today().isoformat()},
        today_iso=date.today().isoformat(),
    )


# ── Trip Detail, Edit, Delete ────────────────────────────────────────────────

@trip_bp.route("/trips/<int:trip_id>")
def trip_detail(trip_id):
    trip = Trip.query.get_or_404(trip_id)
    vehicle = trip.vehicle
    trip_expenses = trip.trip_expenses.all()
    live_fuel_details = calculate_trip_fuel_details(
        vehicle,
        trip.distance_km or 0.0,
        actual_fuel_consumed=trip.actual_fuel_consumed,
        actual_fuel_cost=trip.actual_fuel_cost,
    )

    return render_template(
        "trip_detail.html",
        trip=trip,
        vehicle=vehicle,
        trip_expenses=trip_expenses,
        expense_categories=TRIP_EXPENSE_CATEGORIES,
        live_fuel_details=live_fuel_details,
    )


@trip_bp.route("/trips/<int:trip_id>/edit", methods=["GET", "POST"])
def edit_trip(trip_id):
    trip = Trip.query.get_or_404(trip_id)
    vehicles = Vehicle.query.order_by(Vehicle.make, Vehicle.model).all()

    if request.method == "POST":
        errors = []
        vehicle_id = request.form.get("vehicle_id", type=int) or trip.vehicle_id
        date_str = request.form.get("trip_date", "").strip()
        start_location = request.form.get("start_location", "").strip()
        destination = request.form.get("destination", "").strip()
        start_odo_str = request.form.get("start_odometer", "").strip()
        end_odo_str = request.form.get("end_odometer", "").strip()
        start_time_str = request.form.get("start_time", "").strip()
        end_time_str = request.form.get("end_time", "").strip()
        purpose = request.form.get("purpose", "").strip()
        category = request.form.get("category", trip.category).strip()
        notes = request.form.get("notes", "").strip()

        actual_fuel_consumed = _parse_optional_positive_float(
            request.form.get("actual_fuel_consumed", ""), "Actual fuel/energy consumed", errors
        )
        actual_fuel_cost = _parse_optional_positive_float(
            request.form.get("actual_fuel_cost", ""), "Actual fuel cost", errors
        )

        vehicle = db.session.get(Vehicle, vehicle_id)
        if not vehicle:
            errors.append("Selected vehicle does not exist.")

        trip_date = trip.trip_date
        if date_str:
            try:
                trip_date = date.fromisoformat(date_str)
            except ValueError:
                errors.append("Invalid trip date format.")

        start_dt, end_dt, duration_seconds, time_err = parse_trip_times(
            trip_date, start_time_str, end_time_str
        )
        if time_err:
            errors.append(time_err)

        if not start_location:
            errors.append("Starting location is required.")
        if not destination:
            errors.append("Destination is required.")

        start_odo = None
        end_odo = None
        try:
            start_odo = float(start_odo_str)
            if start_odo < 0:
                errors.append("Starting odometer cannot be negative.")
        except ValueError:
            errors.append("Starting odometer must be numeric.")
        try:
            end_odo = float(end_odo_str)
            if end_odo < 0:
                errors.append("Ending odometer cannot be negative.")
        except ValueError:
            errors.append("Ending odometer must be numeric.")

        if start_odo is not None and end_odo is not None and end_odo < start_odo:
            errors.append("Ending odometer cannot be less than starting odometer.")

        if category not in TRIP_CATEGORIES:
            errors.append("Invalid trip category.")

        if errors:
            for e in errors:
                flash(e, "error")
            return render_template(
                "edit_trip.html",
                trip=trip,
                vehicles=vehicles,
                categories=TRIP_CATEGORIES,
            )

        trip.vehicle_id = vehicle.id
        trip.trip_date = trip_date
        trip.start_time = start_dt
        trip.end_time = end_dt
        trip.duration_seconds = duration_seconds
        trip.start_location = start_location
        trip.destination = destination
        trip.start_odometer = start_odo
        trip.end_odometer = end_odo
        trip.distance_km = round(end_odo - start_odo, 2)
        trip.purpose = purpose or None
        trip.category = category
        trip.notes = notes or None

        _apply_fuel_details(
            trip, vehicle,
            actual_fuel_consumed=actual_fuel_consumed,
            actual_fuel_cost=actual_fuel_cost,
        )

        # Keep synced TripExpense ledger dates & vehicle consistent
        for te in trip.trip_expenses.all():
            te.vehicle_id = vehicle.id
            te.expense_date = trip_date
            sync_trip_expense_to_ledger(te, trip)

        try:
            db.session.commit()
            flash("Trip updated successfully.", "success")
            return redirect(url_for("trips.trip_detail", trip_id=trip.id))
        except Exception as exc:
            db.session.rollback()
            flash(f"Database error: {str(exc)}", "error")

    return render_template(
        "edit_trip.html",
        trip=trip,
        vehicles=vehicles,
        categories=TRIP_CATEGORIES,
    )


@trip_bp.route("/trips/<int:trip_id>/delete", methods=["POST"])
def delete_trip(trip_id):
    trip = Trip.query.get_or_404(trip_id)
    vid = trip.vehicle_id
    try:
        for te in trip.trip_expenses.all():
            delete_synced_expense_for_trip_expense(te)
        db.session.delete(trip)
        db.session.commit()
        flash("Trip and associated expenses deleted.", "success")
    except Exception as exc:
        db.session.rollback()
        flash(f"Error deleting trip: {str(exc)}", "error")
    return redirect(url_for("trips.trip_history", vehicle_id=vid))


# ── Trip Expenses ────────────────────────────────────────────────────────────

@trip_bp.route("/trips/<int:trip_id>/expenses/add", methods=["POST"])
def add_trip_expense(trip_id):
    trip = Trip.query.get_or_404(trip_id)
    category = request.form.get("category", "Toll").strip()
    amount_str = request.form.get("amount", "").strip()
    description = request.form.get("description", "").strip()

    if category not in TRIP_EXPENSE_CATEGORIES:
        category = "Other"

    try:
        amount = float(amount_str)
        if amount <= 0:
            flash("Expense amount must be greater than zero.", "error")
            return redirect(url_for("trips.trip_detail", trip_id=trip.id))
    except ValueError:
        flash("Expense amount must be a valid number.", "error")
        return redirect(url_for("trips.trip_detail", trip_id=trip.id))

    te = TripExpense(
        trip_id=trip.id,
        vehicle_id=trip.vehicle_id,
        expense_date=trip.trip_date,
        category=category,
        amount=round(amount, 2),
        description=description or None,
    )
    db.session.add(te)
    try:
        db.session.flush()
        sync_trip_expense_to_ledger(te, trip)
        db.session.commit()
        flash(f"Added ₹{te.amount:,.2f} ({te.category}) to trip.", "success")
    except Exception as exc:
        db.session.rollback()
        flash(f"Failed to add expense: {str(exc)}", "error")

    return redirect(url_for("trips.trip_detail", trip_id=trip.id))


@trip_bp.route("/trips/<int:trip_id>/expenses/<int:expense_id>/delete", methods=["POST"])
def delete_trip_expense(trip_id, expense_id):
    te = TripExpense.query.filter_by(id=expense_id, trip_id=trip_id).first_or_404()
    try:
        delete_synced_expense_for_trip_expense(te)
        db.session.delete(te)
        db.session.commit()
        flash("Trip expense removed.", "success")
    except Exception as exc:
        db.session.rollback()
        flash(f"Error removing trip expense: {str(exc)}", "error")
    return redirect(url_for("trips.trip_detail", trip_id=trip_id))


# ── JSON APIs ────────────────────────────────────────────────────────────────

@trip_bp.route("/api/trips")
def api_list_trips():
    vehicle_id = request.args.get("vehicle_id", type=int)
    category = request.args.get("category", "").strip()

    query = Trip.query
    if vehicle_id:
        query = query.filter_by(vehicle_id=vehicle_id)
    if category in TRIP_CATEGORIES:
        query = query.filter_by(category=category)

    trips = query.order_by(Trip.trip_date.desc(), Trip.created_at.desc()).all()
    return jsonify([t.to_dict() for t in trips])


@trip_bp.route("/api/trips/<int:trip_id>")
def api_get_trip(trip_id):
    trip = Trip.query.get_or_404(trip_id)
    return jsonify(trip.to_dict())


@trip_bp.route("/api/trips/analytics")
def api_trip_analytics():
    vehicle_id = request.args.get("vehicle_id", type=int)
    query = Trip.query
    if vehicle_id:
        query = query.filter_by(vehicle_id=vehicle_id)
    trips = query.all()
    vehicles = [db.session.get(Vehicle, vehicle_id)] if vehicle_id else Vehicle.query.all()
    data = aggregate_trip_analytics(trips, vehicles=vehicles)
    for v_row in data["vehicle_summary"]:
        v_row.pop("vehicle", None)
    if data.get("most_used_vehicle"):
        data["most_used_vehicle"] = {
            k: v for k, v in data["most_used_vehicle"].items() if k != "vehicle"
        }
    return jsonify(data)
