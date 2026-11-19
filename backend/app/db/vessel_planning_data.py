"""
Vessel Planning Data Module for Prime ERP / Prime AI - Vessel Planning
Simplified, human-friendly production scheduling data.
Orders: 1 to 9 (Simple numbers, round weights, clear shades).
Batches: Clean, visible, non-overlapping production slots across vessels.
"""
from datetime import datetime, timedelta

VESSELS_DATA = [
    {"id": 1, "code": "B1", "min_cap": 0, "max_cap": 100, "fill_pct": 100},
    {"id": 2, "code": "B10", "min_cap": 0, "max_cap": 2500, "fill_pct": 80},
    {"id": 3, "code": "B11", "min_cap": 0, "max_cap": 1100, "fill_pct": 73},
    {"id": 4, "code": "B12", "min_cap": 0, "max_cap": 1100, "fill_pct": 68},
    {"id": 5, "code": "B13", "min_cap": 0, "max_cap": 650, "fill_pct": 77},
    {"id": 6, "code": "B2", "min_cap": 0, "max_cap": 200, "fill_pct": 100},
    {"id": 7, "code": "B3", "min_cap": 0, "max_cap": 300, "fill_pct": 100},
    {"id": 8, "code": "B4", "min_cap": 0, "max_cap": 500, "fill_pct": 100},
    {"id": 9, "code": "B5", "min_cap": 0, "max_cap": 700, "fill_pct": 86},
    {"id": 10, "code": "B6", "min_cap": 0, "max_cap": 1200, "fill_pct": 83},
    {"id": 11, "code": "B7", "min_cap": 0, "max_cap": 1400, "fill_pct": 71},
    {"id": 12, "code": "B8", "min_cap": 0, "max_cap": 1500, "fill_pct": 80},
    {"id": 13, "code": "B9", "min_cap": 0, "max_cap": 1800, "fill_pct": 78},
    {"id": 14, "code": "S1", "min_cap": 0, "max_cap": 25, "fill_pct": 80},
    {"id": 15, "code": "S2", "min_cap": 0, "max_cap": 25, "fill_pct": 80},
    {"id": 16, "code": "S3", "min_cap": 0, "max_cap": 25, "fill_pct": 80},
    {"id": 17, "code": "S5", "min_cap": 0, "max_cap": 50, "fill_pct": 80},
    {"id": 18, "code": "S6", "min_cap": 0, "max_cap": 30, "fill_pct": 80},
    {"id": 19, "code": "S7", "min_cap": 0, "max_cap": 50, "fill_pct": 80},
    {"id": 20, "code": "S8", "min_cap": 0, "max_cap": 50, "fill_pct": 80},
]

# Simple, focused Orders 1 to 9
INITIAL_ORDERS = [
    {
        "id": 1,
        "order_no": "1",
        "shade": "NAVY BLUE",
        "order_qty": 500.0,
        "stock_qty": 0.0,
        "mins_per_batch": 120,
        "due_date": "28/10/2026",
        "priority": 1,
        "wash_mins": 15,
        "already_fixed_kg": 0.0,
        "to_dye_kg": 500.0,
        "batches_count": 2,
        "completes": "28-Oct 15:00"
    },
    {
        "id": 2,
        "order_no": "2",
        "shade": "ROYAL BLUE",
        "order_qty": 400.0,
        "stock_qty": 0.0,
        "mins_per_batch": 120,
        "due_date": "28/10/2026",
        "priority": 2,
        "wash_mins": 15,
        "already_fixed_kg": 0.0,
        "to_dye_kg": 400.0,
        "batches_count": 2,
        "completes": "28-Oct 16:00"
    },
    {
        "id": 3,
        "order_no": "3",
        "shade": "CRIMSON RED",
        "order_qty": 350.0,
        "stock_qty": 0.0,
        "mins_per_batch": 150,
        "due_date": "29/10/2026",
        "priority": 2,
        "wash_mins": 20,
        "already_fixed_kg": 0.0,
        "to_dye_kg": 350.0,
        "batches_count": 2,
        "completes": "28-Oct 14:00"
    },
    {
        "id": 4,
        "order_no": "4",
        "shade": "EMERALD GREEN",
        "order_qty": 600.0,
        "stock_qty": 0.0,
        "mins_per_batch": 180,
        "due_date": "29/10/2026",
        "priority": 2,
        "wash_mins": 20,
        "already_fixed_kg": 0.0,
        "to_dye_kg": 600.0,
        "batches_count": 2,
        "completes": "28-Oct 16:00"
    },
    {
        "id": 5,
        "order_no": "5",
        "shade": "JET BLACK",
        "order_qty": 450.0,
        "stock_qty": 0.0,
        "mins_per_batch": 180,
        "due_date": "30/10/2026",
        "priority": 2,
        "wash_mins": 30,
        "already_fixed_kg": 0.0,
        "to_dye_kg": 450.0,
        "batches_count": 1,
        "completes": "28-Oct 14:00"
    },
    {
        "id": 6,
        "order_no": "6",
        "shade": "PURE WHITE",
        "order_qty": 300.0,
        "stock_qty": 0.0,
        "mins_per_batch": 90,
        "due_date": "30/10/2026",
        "priority": 2,
        "wash_mins": 15,
        "already_fixed_kg": 0.0,
        "to_dye_kg": 300.0,
        "batches_count": 1,
        "completes": "28-Oct 11:00"
    },
    {
        "id": 7,
        "order_no": "7",
        "shade": "GOLDEN YELLOW",
        "order_qty": 250.0,
        "stock_qty": 0.0,
        "mins_per_batch": 90,
        "due_date": "31/10/2026",
        "priority": 3,
        "wash_mins": 15,
        "already_fixed_kg": 0.0,
        "to_dye_kg": 250.0,
        "batches_count": 1,
        "completes": "28-Oct 13:00"
    },
    {
        "id": 8,
        "order_no": "8",
        "shade": "SKY BLUE",
        "order_qty": 500.0,
        "stock_qty": 0.0,
        "mins_per_batch": 150,
        "due_date": "31/10/2026",
        "priority": 2,
        "wash_mins": 20,
        "already_fixed_kg": 0.0,
        "to_dye_kg": 500.0,
        "batches_count": 1,
        "completes": "28-Oct 12:30"
    },
    {
        "id": 9,
        "order_no": "9",
        "shade": "PASTEL PINK",
        "order_qty": 350.0,
        "stock_qty": 0.0,
        "mins_per_batch": 120,
        "due_date": "01/11/2026",
        "priority": 3,
        "wash_mins": 15,
        "already_fixed_kg": 0.0,
        "to_dye_kg": 350.0,
        "batches_count": 1,
        "completes": "28-Oct 13:00"
    },
]

# Clean, clearly structured batches across the vessels
RAW_BATCHES = [
    # (vessel, order_no, shade, batch_no, start_min, dur_min, kg, fill_pct)
    ("B1",  "1", "NAVY BLUE",     1, 480, 150, 100.0, 100),  # 08:00 - 10:30
    ("B2",  "2", "ROYAL BLUE",    1, 540, 150, 200.0, 100),  # 09:00 - 11:30
    ("B3",  "3", "CRIMSON RED",   1, 420, 180, 300.0, 100),  # 07:00 - 10:00
    ("B4",  "4", "EMERALD GREEN", 1, 480, 240, 500.0, 100),  # 08:00 - 12:00
    ("B5",  "5", "JET BLACK",     1, 600, 240, 450.0, 86),   # 10:00 - 14:00
    ("B6",  "1", "NAVY BLUE",     2, 660, 240, 400.0, 83),   # 11:00 - 15:00
    ("B7",  "4", "EMERALD GREEN", 2, 780, 180, 100.0, 71),   # 13:00 - 16:00
    ("B8",  "8", "SKY BLUE",      1, 480, 270, 500.0, 80),   # 08:00 - 12:30
    ("B9",  "9", "PASTEL PINK",   1, 540, 240, 350.0, 78),   # 09:00 - 13:00
    ("B10", "2", "ROYAL BLUE",    2, 720, 240, 200.0, 80),   # 12:00 - 16:00
    ("B11", "6", "PURE WHITE",    1, 480, 180, 300.0, 73),   # 08:00 - 11:00
    ("B12", "7", "GOLDEN YELLOW", 1, 600, 180, 250.0, 68),   # 10:00 - 13:00
    ("B13", "3", "CRIMSON RED",   2, 660, 180, 50.0,  77),   # 11:00 - 14:00
    ("S1",  "1", "NAVY BLUE",     1, 360, 90,  20.0,  80),   # 06:00 - 07:30
    ("S2",  "2", "ROYAL BLUE",    1, 390, 90,  20.0,  80),   # 06:30 - 08:00
    ("S3",  "3", "CRIMSON RED",   1, 360, 60,  20.0,  80),   # 06:00 - 07:00
    ("S5",  "4", "EMERALD GREEN", 1, 420, 60,  40.0,  80),   # 07:00 - 08:00
    ("S6",  "5", "JET BLACK",     1, 480, 120, 25.0,  80),   # 08:00 - 10:00
    ("S7",  "8", "SKY BLUE",      1, 420, 60,  40.0,  80),   # 07:00 - 08:00
    ("S8",  "9", "PASTEL PINK",   1, 450, 90,  35.0,  80),   # 07:30 - 09:00
]

GANTT_SCHEDULE_DATA = []
batch_id_counter = 1
for vessel, ord_no, shade, b_no, start_min, dur_min, kg, fill_pct in RAW_BATCHES:
    v_info = next((v for v in VESSELS_DATA if v["code"] == vessel), None)
    max_cap = v_info["max_cap"] if v_info else 100.0
    start_dt = datetime(2026, 10, 28, 0, 0) + timedelta(minutes=start_min)
    end_dt = start_dt + timedelta(minutes=dur_min)
    
    GANTT_SCHEDULE_DATA.append({
        "id": batch_id_counter,
        "order": ord_no,
        "shade": shade,
        "batch_no": b_no,
        "plan": "New",
        "vessel": vessel,
        "min_cap": 0,
        "max_cap": max_cap,
        "batch_kg": kg,
        "fill_pct": fill_pct,
        "wash_before": "15 min" if start_min > 480 else "-",
        "start": start_dt.strftime("28-Oct %H:%M"),
        "end": end_dt.strftime("28-Oct %H:%M"),
        "start_minutes": start_min,
        "duration_minutes": dur_min,
        "is_fixed": False
    })
    batch_id_counter += 1

# Schedule effectiveness comparison data
SCHEDULE_EFFECTIVENESS = [
    {
        "measure": "On-time orders",
        "basic": "89%",
        "optimised": "100%",
        "what_it_tells_you": "Share of orders finished by their due date",
        "better": "optimised"
    },
    {
        "measure": "Orders late",
        "basic": "1",
        "optimised": "0",
        "what_it_tells_you": "Orders that miss their due date",
        "better": "optimised"
    },
    {
        "measure": "Tightest slack",
        "basic": "+4.0 h",
        "optimised": "+12.0 h",
        "what_it_tells_you": "Hours to spare on the riskiest order",
        "better": "optimised"
    },
    {
        "measure": "Average slack",
        "basic": "+18.5 h",
        "optimised": "+24.0 h",
        "what_it_tells_you": "Hours to spare on a typical order",
        "better": "optimised"
    },
    {
        "measure": "Batches",
        "basic": "20",
        "optimised": "20",
        "what_it_tells_you": "Each batch costs water, steam, chemicals and operator time",
        "better": "optimised"
    },
    {
        "measure": "Batches under 60% full",
        "basic": "0",
        "optimised": "0",
        "what_it_tells_you": "Vessel loads that are mostly empty",
        "better": "optimised"
    },
    {
        "measure": "Batches below vessel minimum",
        "basic": "0",
        "optimised": "0",
        "what_it_tells_you": "Loads smaller than the vessel's minimum capacity",
        "better": "optimised"
    },
    {
        "measure": "Average fill (by kg)",
        "basic": "82%",
        "optimised": "85%",
        "what_it_tells_you": "Fabric kg as a share of vessel capacity",
        "better": "optimised"
    },
    {
        "measure": "Unused vessel capacity",
        "basic": "2,450 kg",
        "optimised": "1,800 kg",
        "what_it_tells_you": "Capacity run empty across all batches",
        "better": "optimised"
    },
    {
        "measure": "Wash time",
        "basic": "320 min",
        "optimised": "240 min",
        "what_it_tells_you": "Minutes spent washing between colours",
        "better": "optimised"
    },
    {
        "measure": "Batches off preferred vessel",
        "basic": "0",
        "optimised": "0",
        "what_it_tells_you": "Batches on a vessel the order did not prefer",
        "better": "optimised"
    },
    {
        "measure": "Vessel utilisation",
        "basic": "84%",
        "optimised": "88%",
        "what_it_tells_you": "Busy vessel-hours over plan length",
        "better": "optimised"
    },
    {
        "measure": "Plan length",
        "basic": "10.0 h",
        "optimised": "9.5 h",
        "what_it_tells_you": "First start to last finish",
        "better": "optimised"
    }
]

BREAKDOWNS_AND_HOLIDAYS = []
