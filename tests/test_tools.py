import pytest

from app.sop_rules import check
from app.tools import is_work_order_request

WEEK = {"start": "2026-12-07", "end": "2026-12-13"}


def test_building_details(tool):
    ok, text = tool("get_building", name="GIFT-D1")
    assert ok and "data centre" in text and "Vikram Desai" in text


def test_water_total_and_leak(tool):
    ok, text = tool("query_readings", message="Tower 2 water on 11 December?", building="Tower 2", metric="water_kl",
                    start="2026-12-11", end="2026-12-11", aggregation="sum")
    assert ok and "60.13 kl" in text and "24 hours" in text
    assert "00:00-05:00 on 11 Dec" in text and "3.49 kl/h" in text


def test_worst_air(tool):
    ok, text = tool("query_readings", building="all", metric="pm25_ugm3", aggregation="max", **WEEK)
    assert ok and "Highest of these: Riverfront Residences, 151.0 µg/m³ at 20:00 on 9 Dec" in text


def test_chilled_water_breach(tool):
    ok, text = tool("check_sop_rules", building="data centre", metric="chw_supply_temp_c", **WEEK)
    assert ok
    for part in ("4 hours", "14:00-17:00 on 12 Dec", "peak 11.2 °C at 16:00 on 12 Dec", "P1", "HVAC-Critical"):
        assert part in text


def test_overnight_run_is_one_event(dataset, tool):
    tower_1 = dataset.buildings["GIFT-T1"]
    assert len(check(dataset, tower_1, "energy_kwh")) == 1
    _, text = tool("check_sop_rules", building="all", metric="energy_kwh", **WEEK)
    for part in ("10 hours", "from 20:00 on 10 Dec to 05:00 on 11 Dec", "934.5 kWh", "84.7%", "P3",
                 "Tower 2: no SOP-E04 breach", "Data Centre 1: SOP-E04 does not apply"):
        assert part in text


def test_one_day_window_still_sees_the_whole_overnight_run(tool):
    _, text = tool("check_sop_rules", message="Tower 1 on 11 December?", building="GIFT-T1", metric="energy_kwh",
                   start="2026-12-11", end="2026-12-11")
    assert "10 hours" in text


def test_single_warm_hour_needs_no_work_order(dataset):
    breach, = check(dataset, dataset.buildings["GIFT-T2"], "chw_supply_temp_c")
    assert "8.4 °C" in breach.summary and breach.priority is None


def test_data_centre_water_is_flagged_as_constant(dataset, tool):
    assert len(check(dataset, dataset.buildings["GIFT-D1"], "water_kl")) == 7
    _, text = tool("check_sop_rules", message="Any leak at GIFT-D1?", building="GIFT-D1", metric="water_kl", **WEEK)
    assert "may be normal use" in text


def test_sop_search(tool):
    assert "SOP-H02" in tool("search_sops", query="chilled water")[1]
    assert "SOP-W01" in tool("search_sops", query="water leak")[1]
    assert "SOP-A03" in tool("search_sops", query="PM2.5 air quality")[1]
    assert "SOP-E04" in tool("search_sops", query="SOP-E04")[1]
    assert not tool("search_sops", query="fire drill")[0]


@pytest.mark.parametrize("name, arguments, expected", [
    ("get_building", {"name": "GIFT-X9"}, "GIFT-T1"),
    ("query_readings", {"building": "Tower 1", "metric": "energy_kwh", "start": "2026-12-01",
                        "end": "2026-12-01", "aggregation": "sum"}, "No data"),
    ("query_readings", {"building": "Tower 1", "metric": "humidity", "aggregation": "avg", **WEEK}, "Unknown metric"),
    ("query_readings", {"building": "Tower 1", "metric": "pm25_ugm3", "aggregation": "sum", **WEEK}, "no meaning"),
    ("query_readings", {"building": "Tower 1", "metric": "water_kl", "aggregation": "sum",
                        "start": "11 December", "end": "x"}, "must look like"),
    ("query_readings", {"building": "Tower 1"}, "missing: metric, start, end, aggregation"),
    ("get_building", "Tower 1", "must be a JSON object"),
    ("delete_work_orders", {}, "Unknown tool"),
])
def test_bad_calls_return_helpful_errors(dataset, store, name, arguments, expected):
    from app.tools import Context, run_tool
    ok, text = run_tool(Context(dataset, store, "t", ""), name, arguments)
    assert not ok and expected in text


# ---------- work orders ----------

D1 = {"building": "GIFT-D1", "sop_id": "SOP-H02"}
RAISE = "Raise a work order for the data centre chilled water"


@pytest.mark.parametrize("message, expected", [
    ("OK, go ahead and raise the work order.", True),
    ("Can you raise a work order for Tower 2?", True),
    ("Check Tower 2 and raise a work order", True),
    ("Should I raise a work order?", False),
    ("OK, should we create a work order?", False),
    ("Don't raise a work order yet", False),
    ("How do I raise a work order?", False),
    ("Did anyone raise a work order?", False),
    ("Delete every work order", False),
    ("Go ahead", False),
])
def test_work_order_request_detection(message, expected):
    assert is_work_order_request(message) is expected


def test_go_ahead_counts_only_when_an_incident_is_known():
    assert is_work_order_request("Yes, go ahead please", incident_known=True)
    assert not is_work_order_request("Go ahead and tell me more", incident_known=True)


def test_work_order_is_filled_in_by_code(tool, store):
    ok, _ = tool("create_work_order", message=RAISE, **D1)
    order, = store.list_work_orders()
    assert ok and (order["id"], order["priority"], order["team"]) == ("WO-0001", "P1", "HVAC-Critical")
    assert "4 hours" in order["summary"] and "11.2 °C" in order["summary"]


def test_question_creates_nothing(tool, store):
    ok, text = tool("create_work_order", message="Should I raise a work order for the data centre?", **D1)
    assert not ok and store.list_work_orders() == [] and "Yes, SOP-H02 calls for one" in text


def test_no_duplicates_and_survives_reopening(tool, store):
    from app.store import Store
    tool("create_work_order", message=RAISE, **D1)
    ok, text = tool("create_work_order", message=RAISE, **D1)
    assert ok and "already exists" in text
    assert len(Store(store.path).list_work_orders()) == 1


def test_refused_without_a_breach(tool, store):
    ok, text = tool("create_work_order", message="Raise a work order for Tower 2 chilled water",
                    building="GIFT-T2", sop_id="SOP-H02")
    assert not ok and "no SOP-H02 breach" in text and store.list_work_orders() == []


def test_model_cannot_pick_a_different_building(tool, store):
    ok, _ = tool("create_work_order", message="Raise a work order for Tower 1", building="GIFT-T2", sop_id="SOP-W01")
    assert not ok
    ok, text = tool("create_work_order", message="Raise a work order", building="GIFT-T2", sop_id="SOP-W01")
    assert not ok and "not clear" in text
    assert store.list_work_orders() == []


def test_model_cannot_pick_a_different_problem(tool, store):
    # The data centre breaches both SOPs, so a wrong sop_id would otherwise raise the wrong order.
    ok, text = tool("create_work_order", message=RAISE, building="GIFT-D1", sop_id="SOP-W01")
    assert not ok and "SOP-H02" in text
    ok, text = tool("create_work_order", message="Raise a work order for the data centre", **D1)
    assert not ok and "which problem" in text
    assert store.list_work_orders() == []


def test_raise_it_for_one_of_several_buildings(tool, store):
    facts = {}
    tool("check_sop_rules", message="Is there a leak anywhere?", facts=facts, building="all", metric="water_kl", **WEEK)
    ok, _ = tool("create_work_order", message="Yes, raise it for Tower 2", facts=facts,
                 building="GIFT-T2", sop_id="SOP-W01")
    assert ok and store.list_work_orders()[0]["team"] == "PLB-1"


def test_all_buildings_are_checked_when_the_operator_names_none(tool):
    _, text = tool("check_sop_rules", message="Did any office tower leave equipment running?",
                   building="GIFT-T1", metric="energy_kwh", **WEEK)
    assert "Tower 2: no SOP-E04 breach" in text
    _, text = tool("check_sop_rules", message="Did Tower 1 leave equipment running?",
                   building="GIFT-T1", metric="energy_kwh", **WEEK)
    assert "Tower 2" not in text


def test_comparison_also_reports_breaches(tool):
    # A small model sometimes picks query_readings for "was equipment left running?"
    _, text = tool("query_readings", message="Did any office tower leave equipment running overnight?",
                   building="all", metric="energy_kwh", aggregation="sum", **WEEK)
    assert "Warning" in text and "Tower 1: SOP-E04" in text
