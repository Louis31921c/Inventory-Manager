"""Goods going out to the sites, with the paper that goes with them.

A stored list of what a site needs becomes a dispatch: a van, a day, and the lines to load.
Loading it and handing it over are two steps, and the second records who signed for it and
what really arrived, line by line. Short delivery marks the dispatch part delivered, which
leaves it open to finish. The paper is the delivery note to print for the driver, with a box
to sign, and one label per line to stick on the pallets.
"""

import io
from datetime import date, datetime, timedelta

from . import db
from .models import normalize_name, parse_date

STATES = ("planned", "loaded", "delivered", "part delivered", "failed")


def create_from_order(db_path, list_id, vehicle_id=None, planned_on=None, user=None, note=None):
    head = db.read(db_path, "SELECT site, work_item FROM purchase_orders WHERE list_id = ?", [list_id])
    if not head:
        raise ValueError(f"No order #{list_id} to deliver.")
    lines = db.read(db_path, """
            SELECT article, designation, quantity FROM purchase_order_lines
            WHERE list_id = ? AND quantity IS NOT NULL AND quantity > 0 ORDER BY line_no""",
                    [list_id])
    if not lines:
        raise ValueError(f"Order #{list_id} has no line with a quantity.")
    made = db.write(db_path, """
            INSERT INTO dispatches (list_id, site, work_item, vehicle_id, planned_on, note, created_by)
            VALUES (?, ?, ?, ?, ?, ?, ?) RETURNING dispatch_id""",
                    [list_id, head[0][0], head[0][1], vehicle_id, parse_date(planned_on),
                     note, user])
    dispatch_id = made[0]
    for number, (article, designation, quantity) in enumerate(lines, 1):
        db.write(db_path, "INSERT INTO dispatch_lines (dispatch_id, line_no, article, designation, "
                          "quantity) VALUES (?, ?, ?, ?, ?) RETURNING line_no",
                 [dispatch_id, number, article, designation, quantity])
    return one(db_path, dispatch_id)


def _lines(db_path, dispatch_id):
    return [{"line_no": n, "article": a, "designation": d, "quantity": float(q),
             "delivered": None if got is None else float(got)}
            for n, a, d, q, got in db.read(
                db_path, "SELECT line_no, article, designation, quantity, delivered "
                         "FROM dispatch_lines WHERE dispatch_id = ? ORDER BY line_no", [dispatch_id])]


def one(db_path, dispatch_id):
    rows = db.read(db_path, f"{_SELECT} WHERE d.dispatch_id = ?", [dispatch_id])
    if not rows:
        return None
    row = _shape(rows[0])
    row["lines"] = _lines(db_path, dispatch_id)
    return row


_SELECT = """SELECT d.dispatch_id, d.list_id, d.site, d.work_item, d.vehicle_id, v.name,
                    d.planned_on, d.state, d.loaded_at, d.delivered_at, d.received_by, d.note,
                    (SELECT count(*) FROM dispatch_lines l WHERE l.dispatch_id = d.dispatch_id)
             FROM dispatches d LEFT JOIN vehicles v USING (vehicle_id)"""


def _shape(values):
    (dispatch_id, list_id, site, work_item, vehicle_id, vehicle, planned, state, loaded, delivered,
     received_by, note, count) = values
    return {"dispatch_id": dispatch_id, "list_id": list_id, "site": site, "work_item": work_item,
            "vehicle_id": vehicle_id, "vehicle": vehicle,
            "planned_on": planned.isoformat() if planned else None, "state": state,
            "loaded_at": loaded.isoformat(timespec="minutes") if loaded else None,
            "delivered_at": delivered.isoformat(timespec="minutes") if delivered else None,
            "received_by": received_by, "note": note, "lines": count}


def listing(db_path, limit=100):
    rows = db.read(db_path, f"{_SELECT} ORDER BY (d.state IN ('delivered', 'failed')), d.dispatch_id DESC "
                            "LIMIT ?", [limit])
    return [_shape(r) for r in rows]


def load(db_path, dispatch_id):
    done = db.write(db_path, "UPDATE dispatches SET state = 'loaded', loaded_at = now() "
                             "WHERE dispatch_id = ? AND state = 'planned' RETURNING dispatch_id",
                    [dispatch_id])
    if done is None:
        raise ValueError("Only a planned dispatch can be marked loaded.")
    return one(db_path, dispatch_id)


def deliver(db_path, dispatch_id, received_by, delivered=None, note=None, now=None):
    """Hand the goods over. `delivered` maps a line number to what arrived; a line left out
    arrived in full. Who signed for it is required: that is the proof."""
    held = one(db_path, dispatch_id)
    if held is None:
        raise ValueError("No such dispatch.")
    if held["state"] in ("delivered", "failed"):
        raise ValueError("That dispatch is already closed.")
    who = (received_by or "").strip()
    if not who:
        raise ValueError("Say who signed for the goods.")
    delivered = {int(k): float(v) for k, v in (delivered or {}).items()}
    short = False
    for line in held["lines"]:
        got = delivered.get(line["line_no"], line["quantity"])
        if got < 0:
            raise ValueError("A delivered quantity cannot be below zero.")
        short = short or got + 1e-9 < line["quantity"]
        db.write(db_path, "UPDATE dispatch_lines SET delivered = ? WHERE dispatch_id = ? "
                          "AND line_no = ? RETURNING line_no", [got, dispatch_id, line["line_no"]])
    db.write(db_path, """
            UPDATE dispatches SET state = ?, delivered_at = ?, received_by = ?,
                   note = coalesce(?, note)
            WHERE dispatch_id = ? RETURNING dispatch_id""",
             ["part delivered" if short else "delivered", now or datetime.now(), who, note, dispatch_id])
    return one(db_path, dispatch_id)


def fail(db_path, dispatch_id, note):
    done = db.write(db_path, "UPDATE dispatches SET state = 'failed', note = ? WHERE dispatch_id = ? "
                             "AND state NOT IN ('delivered', 'failed') RETURNING dispatch_id",
                    [note, dispatch_id])
    if done is None:
        raise ValueError("That dispatch cannot be marked failed.")
    return one(db_path, dispatch_id)


def auto_dispatch(db_path, list_id, today=None):
    """A list of what a site needs has been stored: send what the shelf already holds.

    Lines the shelf covers in full go out on the next working day in the van with the
    fewest stops that day. What the shelf cannot cover stays on the order for the buyer.
    Nothing is made for a list with no site, for what Plutus wrote to buy from a supplier,
    or for a list that already has a dispatch. Gives back the dispatch, or None.
    """
    from . import stock, workdays

    head = db.read(db_path, "SELECT site, drafter FROM purchase_orders WHERE list_id = ?", [list_id])
    if not head or not head[0][0] or str(head[0][1] or "").upper() == "PLUTUS":
        return None
    if db.read(db_path, "SELECT 1 FROM dispatches WHERE list_id = ?", [list_id]):
        return None
    wanted = db.read(db_path, """
            SELECT line_no, article, designation, quantity FROM purchase_order_lines
            WHERE list_id = ? AND quantity IS NOT NULL AND quantity > 0
              AND coalesce(in_stock, TRUE) ORDER BY line_no""", [list_id])
    held = stock.on_hand_map(db_path)
    sendable = []
    for _n, article, designation, quantity in wanted:
        # Two lines of the same article draw from the same shelf.
        left = held.get(article, 0.0)
        if left + 1e-9 >= float(quantity):
            held[article] = left - float(quantity)
            sendable.append((article, designation, float(quantity)))
    if not sendable:
        return None

    day = workdays.Calendar(db_path).next_working((today or date.today()) + timedelta(days=1))
    vans = [row[0] for row in db.read(db_path, "SELECT vehicle_id FROM vehicles ORDER BY vehicle_id")]
    busy = dict(db.read(db_path, """
            SELECT vehicle_id, count(*) FROM dispatches
            WHERE planned_on = ? AND vehicle_id IS NOT NULL GROUP BY vehicle_id""", [day]))
    van = min(vans, key=lambda v: (busy.get(v, 0), v)) if vans else None
    made = db.write(db_path, """
            INSERT INTO dispatches (list_id, site, work_item, vehicle_id, planned_on, note, created_by)
            SELECT list_id, site, work_item, ?, ?, ?, 'AUTO' FROM purchase_orders WHERE list_id = ?
            RETURNING dispatch_id""", [van, day, "made by itself when the list was stored", list_id])
    dispatch_id = made[0]
    for number, (article, designation, quantity) in enumerate(sendable, 1):
        db.write(db_path, "INSERT INTO dispatch_lines (dispatch_id, line_no, article, designation, "
                          "quantity) VALUES (?, ?, ?, ?, ?) RETURNING line_no",
                 [dispatch_id, number, article, designation, quantity])
    return one(db_path, dispatch_id)


# ---- the week's truck plan ---------------------------------------------------

def week_of(text=None, today=None):
    """(label, monday) for "2026-W48", or for the week of `today` when nothing is asked."""
    if text:
        try:
            year, week = str(text).upper().split("-W")
            monday = date.fromisocalendar(int(year), int(week), 1)
        except (ValueError, TypeError):
            raise ValueError("A week is written like 2026-W48.") from None
    else:
        monday = (today or date.today()) - timedelta(days=(today or date.today()).weekday())
    year, week, _day = monday.isocalendar()
    return f"{year}-W{week:02d}", monday


def week_plan(db_path, week=None, today=None):
    """Every truck against every day of one week, with the runs behind each cell.

    A run is the day's dispatches on one truck, in the order they were planned. Dispatches with no
    truck yet come back apart, so a day is never short of a stop because nobody picked a van."""
    label, monday = week_of(week, today)
    days = [monday + timedelta(days=n) for n in range(7)]
    stops = {}                                    # (vehicle_id, day) -> the stops of that run
    loose = []
    for dispatch_id, in db.read(db_path, "SELECT dispatch_id FROM dispatches WHERE planned_on BETWEEN ? AND ? "
                                         "ORDER BY planned_on, dispatch_id", [days[0], days[-1]]):
        held = one(db_path, dispatch_id)
        if held["vehicle_id"] is None:
            loose.append(held)
        else:
            stops.setdefault((held["vehicle_id"], held["planned_on"]), []).append(held)
    trucks = []
    for vehicle_id, name, shape, plate in db.read(db_path, "SELECT vehicle_id, name, shape, plate FROM vehicles "
                                                           "ORDER BY vehicle_id"):
        runs = {day.isoformat(): stops.get((vehicle_id, day.isoformat()), []) for day in days}
        trucks.append({"vehicle_id": vehicle_id, "name": name, "shape": shape, "plate": plate,
                       "runs": runs, "stops": sum(len(run) for run in runs.values()),
                       "days_taken": sum(1 for run in runs.values() if run)})
    return {"week": label, "monday": monday.isoformat(), "days": [day.isoformat() for day in days],
            "previous": week_of(None, monday - timedelta(days=7))[0],
            "next": week_of(None, monday + timedelta(days=7))[0],
            "trucks": trucks, "no_truck": loose}
