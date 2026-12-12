import pytest
from fastapi import HTTPException

from app.routers import vessel_planning as vp


@pytest.fixture(autouse=True)
def fresh_state():
    vp.reset_schedule()
    yield
    vp.reset_schedule()


def test_changes_are_saved_and_survive_a_restart():
    """Simulates a server restart: wipe memory, reload from the saved file."""
    vp.add_order(vp.OrderCreate(order_no="Order 11", shade="TEAL", order_qty=300, due_date="2026-12-10"))
    vp.update_vessel(vp.current_vessels[0]["id"], vp.VesselUpdate(min_cap=5))
    saved_batches = len(vp.current_batches)

    vp.current_orders, vp.current_batches = [], []
    assert vp._load_state() is True

    assert any(o["order_no"] == "Order 11" for o in vp.current_orders)
    assert vp.current_vessels[0]["min_cap"] == 5
    assert len(vp.current_batches) == saved_batches


def test_unreadable_state_file_falls_back_to_defaults():
    vp.STATE_FILE.write_text("{not json", encoding="utf-8")
    assert vp._load_state() is False


def test_batch_end_time_rolls_over_to_next_day():
    b = {"start_minutes": 1380, "duration_minutes": 120}
    vp._refresh_batch_times(b)
    day0 = vp.PLAN_BASE_TIME
    assert b["start"] == day0.strftime("%d-%b") + " 23:00"
    assert b["end"] == (day0 + vp.timedelta(days=1)).strftime("%d-%b") + " 01:00"


def test_plan_starts_today_and_follows_vessels_free_from():
    from datetime import datetime
    assert vp.PLAN_BASE_TIME.date() == datetime.now().date() or vp.PLAN_BASE_TIME.hour == 0
    vp.build_schedule({"vessels_free_from": "2026-12-01T06:30"})
    assert vp.PLAN_BASE_TIME == datetime(2026, 12, 1)
    assert all(b["start_iso"] >= "2026-12-01T06:30" for b in vp.current_batches)


def test_due_date_picker_format_is_accepted_and_normalised():
    o = vp.add_order(vp.OrderCreate(order_no="Order 11", shade="RED", order_qty=50, due_date="2026-12-05"))["order"]
    assert o["due_date"] == "05/12/2026"
    with pytest.raises(HTTPException):
        vp.add_order(vp.OrderCreate(order_no="Order 12", shade="RED", order_qty=50, due_date="not a date"))


def test_calendar_export_contains_batches_and_due_dates():
    body = vp.export_calendar().body.decode()
    assert body.startswith("BEGIN:VCALENDAR") and body.rstrip().endswith("END:VCALENDAR")
    assert body.count("BEGIN:VEVENT") == len(vp.current_batches) + len(vp.current_orders)
    assert "DUE: Order 1" in body


def test_initial_plan_matches_order_quantities():
    for o in vp.current_orders:
        kg = sum(b["batch_kg"] for b in vp.current_batches if b["order"] == o["order_no"])
        assert abs(kg - o["to_dye_kg"]) < 0.1


def test_starts_with_renamed_orders_and_more_can_be_added():
    n = min(vp.INITIAL_ORDER_COUNT, len(vp.INITIAL_ORDERS))
    names = [f"Order {i}" for i in range(1, n + 1)]
    assert [o["order_no"] for o in vp.current_orders] == names
    assert {b["order"] for b in vp.current_batches} <= set(names)
    added = vp.add_order(vp.OrderCreate(order_no="Order 99", shade="NAVY", order_qty=120))["order"]
    assert added["order_no"] == "Order 99"
    assert len(vp.current_orders) == n + 1
    with pytest.raises(HTTPException):
        vp.add_order(vp.OrderCreate(order_no="order 99", shade="NAVY", order_qty=120))


def test_shared_stock_is_used_up_in_order_sequence():
    """One pool for all orders: Order 1 takes first, each next order gets what's left."""
    qtys = [o["order_qty"] for o in vp.current_orders]
    pool = qtys[0] + qtys[1] / 2           # enough for Order 1, half of Order 2
    vp.update_stock(vp.StockUpdate(material_stock_kg=pool))
    orders = vp.get_planning_state()["orders"]

    first, second, third = orders[0], orders[1], orders[2]
    assert first["stock_available_kg"] == pool and not first["stock_short"]
    assert second["stock_available_kg"] == round(pool - qtys[0], 2)
    assert second["stock_short"] and second["stock_short_kg"] == round(qtys[1] / 2, 2)
    assert third["stock_available_kg"] == 0 and third["stock_short_kg"] == third["order_qty"]
    assert orders[-1]["stock_left_kg"] == 0


def test_enough_shared_stock_means_no_order_is_short():
    vp.update_stock(vp.StockUpdate(material_stock_kg=sum(o["order_qty"] for o in vp.current_orders) + 10))
    orders = vp.get_planning_state()["orders"]
    assert not any(o["stock_short"] for o in orders)
    assert orders[-1]["stock_left_kg"] == 10


def test_shared_stock_is_saved_and_validated():
    vp.update_stock(vp.StockUpdate(material_stock_kg=1234))
    vp.current_config["material_stock_kg"] = 0
    assert vp._load_state() and vp.current_config["material_stock_kg"] == 1234
    with pytest.raises(HTTPException):
        vp.update_stock(vp.StockUpdate(material_stock_kg=-5))


def test_batch_edit_is_kept_and_rest_reorganised():
    batch = vp.current_batches[0]
    target = max(vp.current_vessels, key=lambda v: v["max_cap"])
    later = vp._now_min() + 600  # hand placement must not be in the past
    res = vp.update_batch(batch["id"], vp.BatchUpdate(vessel=target["code"], batch_kg=10, start_minutes=later))
    edited = res["batch"]
    assert edited in vp.current_batches and edited["moved_by_hand"]
    assert edited["vessel"] == target["code"] and edited["start_minutes"] == later
    with pytest.raises(HTTPException):
        vp.update_batch(edited["id"], vp.BatchUpdate(batch_kg=10**6))
    with pytest.raises(HTTPException):
        vp.update_batch(edited["id"], vp.BatchUpdate(order="No Such Order"))


def test_kpis_are_computed_not_hardcoded():
    state = vp.get_planning_state()
    assert state["proposed_summary"]["new_batches"] == len(vp.current_batches)
    before = state["kpis"]["orders_to_dye"]
    vp.add_order(vp.OrderCreate(order_no="NEW-1", shade="RED", order_qty=50))
    assert vp.get_planning_state()["kpis"]["orders_to_dye"] == before + 1


def test_duplicate_vessel_and_bad_capacity_rejected():
    code = vp.current_vessels[0]["code"]
    with pytest.raises(HTTPException) as e:
        vp.add_vessel(vp.VesselCreate(code=code.lower(), min_cap=0, max_cap=100))
    assert e.value.status_code == 409
    with pytest.raises(HTTPException):
        vp.update_vessel(vp.current_vessels[0]["id"], vp.VesselUpdate(min_cap=10**6))


def test_deleting_vessel_replans_its_batches_but_fixed_blocks_it():
    victim = vp.current_vessels[0]
    kg_before = round(sum(b["batch_kg"] for b in vp.current_batches), 1)
    vp.delete_vessel(victim["id"])
    assert not any(b["vessel"] == victim["code"] for b in vp.current_batches)
    assert round(sum(b["batch_kg"] for b in vp.current_batches), 1) == kg_before
    vp.save_plan()
    with pytest.raises(HTTPException) as e:
        vp.delete_vessel(vp.current_batches[0] and vp._vessel_by_code(vp.current_batches[0]["vessel"])["id"])
    assert e.value.status_code == 409


def _overlaps():
    by_vessel = {}
    for b in vp.current_batches:
        by_vessel.setdefault(b["vessel"], []).append((b["start_minutes"], b["start_minutes"] + b["duration_minutes"]))
    for spans in by_vessel.values():
        spans.sort()
        for (s1, e1), (s2, e2) in zip(spans, spans[1:]):
            if s2 < e1:
                return True
    return False


def test_adding_order_schedules_it_without_overlaps():
    vp.add_order(vp.OrderCreate(order_no="Order 11", shade="NAVY", order_qty=900, mins_per_batch=90))
    mine = [b for b in vp.current_batches if b["order"] == "Order 11"]
    assert mine and round(sum(b["batch_kg"] for b in mine), 1) == 900
    assert all(b["batch_kg"] <= b["max_cap"] for b in mine)
    assert not _overlaps()


def test_deleting_order_reorganises_remaining_orders():
    vp.reschedule()
    end_before = max(b["start_minutes"] + b["duration_minutes"] for b in vp.current_batches)
    biggest = max(vp.current_orders, key=lambda o: o["to_dye_kg"])
    vp.delete_order(biggest["id"])
    assert not any(b["order"] == biggest["order_no"] for b in vp.current_batches)
    end_after = max(b["start_minutes"] + b["duration_minutes"] for b in vp.current_batches)
    assert end_after <= end_before
    assert not _overlaps()


def test_scheduler_avoids_downtime():
    start = vp._parse_start(vp.current_config["vessels_free_from"])
    end = start + vp.timedelta(hours=6)
    vp.add_downtime(vp.DowntimeCreate(start_time=start.strftime("%Y-%m-%dT%H:%M"),
                                      end_time=end.strftime("%Y-%m-%dT%H:%M"), reason="holiday"))
    assert all(b["start_iso"] >= end.strftime("%Y-%m-%dT%H:%M") for b in vp.current_batches)


def test_deleting_order_removes_its_batches():
    order = next(o for o in vp.current_orders if any(b["order"] == o["order_no"] for b in vp.current_batches))
    vp.delete_order(order["id"])
    assert not any(b["order"] == order["order_no"] for b in vp.current_batches)


def test_downtime_validation_and_unique_ids():
    with pytest.raises(HTTPException):
        vp.add_downtime(vp.DowntimeCreate(start_time="2026-10-28T12:00", end_time="2026-10-28T08:00", reason="x"))
    a = vp.add_downtime(vp.DowntimeCreate(start_time="2026-10-28T08:00", end_time="2026-10-28T09:00", reason="a"))["downtime"]
    b = vp.add_downtime(vp.DowntimeCreate(start_time="2026-10-28T08:00", end_time="2026-10-28T09:00", reason="b"))["downtime"]
    vp.delete_downtime(a["id"])
    c = vp.add_downtime(vp.DowntimeCreate(start_time="2026-10-28T08:00", end_time="2026-10-28T09:00", reason="c"))["downtime"]
    assert c["id"] != b["id"]


def test_move_batch_validates_vessel_and_updates_caps():
    batch = next(b for b in vp.current_batches if not b.get("is_fixed"))
    with pytest.raises(HTTPException):
        vp.move_batch(vp.MoveBatchRequest(batch_id=batch["id"], target_vessel="NOPE", target_start_min=0))
    target = max(vp.current_vessels, key=lambda v: v["max_cap"])
    moved = vp.move_batch(vp.MoveBatchRequest(batch_id=batch["id"], target_vessel=target["code"], target_start_min=vp._now_min() + 60))["batch"]
    assert moved["max_cap"] == target["max_cap"]
    assert moved["moved_by_hand"] is True
