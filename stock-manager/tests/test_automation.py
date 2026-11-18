import datetime as dt

from inventory import db, outbound, prices


def _fresh(tmp_path):
    path = tmp_path / "t.duckdb"
    db.init(path)
    return path


def _history(path, supplier, days, n=4):
    for k in range(n):
        db.write(path, "INSERT INTO inventory_lines (note_id, line_no, supplier, order_date, delivery_date, "
                       "article, quantity) VALUES (?, 1, ?, ?, ?, 'X', 1) RETURNING note_id",
                 [abs(hash((supplier, k))) % 10**6, supplier, dt.date(2026, 1, 1),
                  dt.date(2026, 1, 1) + dt.timedelta(days=days)])


def _stock_bolts(path):
    db.write(path, "INSERT INTO inventory_lines (note_id, line_no, supplier, delivery_date, article, quantity) "
                   "VALUES (1, 1, 'S', ?, 'BOLT', 10) RETURNING note_id", [dt.date(2026, 1, 1)])


def test_cheapest_is_plain_price_without_history(tmp_path):
    path = _fresh(tmp_path)
    prices.remember(path, "x", 0.10, "A")
    prices.remember(path, "x", 0.09, "B")
    assert prices.cheapest(path, "x")["supplier"] == "B"


def test_slow_supplier_loses_a_small_price_gap(tmp_path):
    path = _fresh(tmp_path)
    prices.remember(path, "x", 0.10, "A")
    prices.remember(path, "x", 0.09, "B")
    _history(path, "A", 2)
    _history(path, "B", 30)
    best = prices.cheapest(path, "x")
    assert best["supplier"] == "A" and best["passed_over"]["supplier"] == "B"


def test_auto_dispatch_sends_only_what_the_shelf_holds(tmp_path):
    path = _fresh(tmp_path)
    _stock_bolts(path)
    list_id = db.save_purchase_order(path, {"site": "A", "lines": [
        {"article": "BOLT", "quantity": 4}, {"article": "NUT", "quantity": 2},
        {"article": "BOLT", "quantity": 7}]}, None, None, "u")
    made = outbound.auto_dispatch(path, list_id, dt.date(2026, 11, 13))
    assert [(l["article"], l["quantity"]) for l in made["lines"]] == [("BOLT", 4.0)]
    assert made["planned_on"] == "2026-11-16"
    assert outbound.auto_dispatch(path, list_id) is None


def test_no_dispatch_without_a_site_or_for_plutus(tmp_path):
    path = _fresh(tmp_path)
    _stock_bolts(path)
    plain = db.save_purchase_order(path, {"lines": [{"article": "BOLT", "quantity": 1}]}, None, None, "u")
    robot = db.save_purchase_order(path, {"site": "A", "drafter": "PLUTUS",
                                          "lines": [{"article": "BOLT", "quantity": 1}]}, None, None, "u")
    assert outbound.auto_dispatch(path, plain) is None
    assert outbound.auto_dispatch(path, robot) is None


def test_an_order_is_billed_to_the_company_unless_it_names_someone_else(tmp_path):
    from inventory import outbox
    path = _fresh(tmp_path)
    db.write(path, "INSERT INTO bill_to_default (id, company, contact, address) VALUES (1, 'ACME', 'Anne', '1 rue X') "
                   "RETURNING id")
    plain = db.save_purchase_order(path, {"lines": [{"article": "BOLT", "quantity": 1}]}, None, None, "u")
    other = db.save_purchase_order(path, {"bill_company": "ELSE", "bill_address": "2 rue Y",
                                          "lines": [{"article": "BOLT", "quantity": 1}]}, None, None, "u")
    assert outbox.bill_to(path, plain)["address"] == "1 rue X"
    assert outbox.bill_to(path, other)["company"] == "ELSE"
    assert outbox.bill_to_lines(outbox.bill_to(path, plain))[0] == "Facturation à : ACME"


def test_a_notice_about_an_article_splits_the_name_from_the_reason():
    from inventory import watch
    assert watch.split_article("anomaly-use:BOLT M8", "BOLT M8: use spiked") == ("BOLT M8", "use spiked")
    assert watch.split_article("stockout:NUT", "NUT is at zero") == ("NUT", "is at zero")
    assert watch.split_article("anomaly-price:NUT:ACME", "NUT: price rose 30% out of line") == (
        "NUT", "price rose 30% out of line")
    assert watch.split_article("bill:3", "ACME bill 3 is due") == (None, "ACME bill 3 is due")


def test_the_week_plan_puts_each_dispatch_on_its_truck_and_day(tmp_path):
    path = _fresh(tmp_path)
    _stock_bolts(path)
    one = db.save_purchase_order(path, {"site": "A", "lines": [{"article": "BOLT", "quantity": 1}]}, None, None, "u")
    two = db.save_purchase_order(path, {"site": "B", "lines": [{"article": "BOLT", "quantity": 2}]}, None, None, "u")
    three = db.save_purchase_order(path, {"site": "C", "lines": [{"article": "BOLT", "quantity": 3}]}, None, None, "u")
    outbound.create_from_order(path, one, 1, "2026-11-24")
    outbound.create_from_order(path, two, 1, "2026-11-24")
    outbound.create_from_order(path, three, None, "2026-11-26")
    plan = outbound.week_plan(path, "2026-W48")
    first = plan["trucks"][0]
    assert plan["monday"] == "2026-11-23" and plan["previous"] == "2026-W47" and plan["next"] == "2026-W49"
    assert [s["site"] for s in first["runs"]["2026-11-24"]] == ["A", "B"]
    assert first["stops"] == 2 and first["days_taken"] == 1
    assert [s["site"] for s in plan["no_truck"]] == ["C"]
    assert outbound.week_plan(path, "2026-W49")["trucks"][0]["stops"] == 0
    import pytest
    with pytest.raises(ValueError):
        outbound.week_plan(path, "soon")
