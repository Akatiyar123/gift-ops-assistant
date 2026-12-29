import json

import pytest

from app.agent import MAX_PROMPT_CHARS, answer_message, build_prompt, problems_with, unsupported_numbers
from app.llm import MalformedToolCall
from conftest import FakeLLM, call, say

WATER = dict(building="GIFT-T2", metric="water_kl", start="2026-12-11", end="2026-12-11", aggregation="sum")
CHILLED = dict(building="GIFT-D1", metric="chw_supply_temp_c", start="2026-12-07", end="2026-12-13")


def ask(dataset, store, message, *replies, session="s"):
    llm = FakeLLM(*replies)
    answer, calls = answer_message(llm, dataset, store, session, message)
    assert llm.replies == [], "the agent made fewer model calls than expected"
    return answer, calls, llm


def test_normal_answer(dataset, store):
    answer, calls, _ = ask(dataset, store, "Tower 2 water on 11 December?",
                           call("query_readings", **WATER), say("Tower 2 used 60.13 kl on 11 December."))
    assert answer == "Tower 2 used 60.13 kl on 11 December."
    assert calls == [{"name": "query_readings", "arguments": WATER, "ok": True}]


def test_invented_number_is_retried(dataset, store):
    answer, _, llm = ask(dataset, store, "Tower 2 water?", call("query_readings", **WATER),
                         say("It used 75.5 kl."), say("It used 60.13 kl."))
    assert answer == "It used 60.13 kl."
    assert "75.5" in llm.prompts[-1][0][-1]["content"]


def test_invented_number_twice_gives_plain_answer(dataset, store):
    answer, _, _ = ask(dataset, store, "Tower 2 water?", call("query_readings", **WATER),
                       say("It used 75.5 kl."), say("It used 76 kl."))
    assert answer.startswith("Here is what the data shows") and "60.13 kl" in answer


def test_guess_without_a_tool_is_sent_back_with_tools(dataset, store):
    answer, _, llm = ask(dataset, store, "Tower 2 water on 11 December?", say("It used 15000 units."),
                         call("query_readings", **WATER), say("It used 60.13 kl."))
    assert answer == "It used 60.13 kl."
    assert "Call a tool" in llm.prompts[1][0][-1]["content"] and llm.prompts[1][1]


def test_malformed_and_unknown_calls_recover(dataset, store):
    answer, calls, _ = ask(dataset, store, "Tower 2 water?", MalformedToolCall("x"), say('{"name": "query_readings"'),
                           call("get_water"), call("query_readings", **WATER), say("60.13 kl."))
    assert answer == "60.13 kl." and [c["ok"] for c in calls] == [False, False, False, True]


def test_repeated_call_is_not_run_again(dataset, store):
    _, calls, llm = ask(dataset, store, "Tower 2 water?", call("query_readings", **WATER),
                        call("query_readings", **WATER), say("60.13 kl."))
    assert [c["ok"] for c in calls] == [True, False]
    assert "already made" in llm.prompts[-1][0][-1]["content"]


def test_step_limit(dataset, store):
    replies = [call("get_building", name=n) for n in ("Tower 1", "Tower 2", "GIFT-R1", "GIFT-D1", "all")]
    answer, calls, llm = ask(dataset, store, "Tell me about everything", *replies, say("There are four buildings."))
    assert len(calls) == 5 and answer == "There are four buildings."
    assert llm.prompts[-1][1] is None  # no tools offered on the last try


def test_work_order_conversation(dataset, store):
    ask(dataset, store, "Was the chilled water OK at the data centre?",
        call("check_sop_rules", **CHILLED), say("No. It peaked at 11.2 °C."))
    ask(dataset, store, "Should I raise a work order?",
        call("create_work_order", building="GIFT-D1", sop_id="SOP-H02"), say("Yes, the SOP asks for one."))
    assert store.list_work_orders() == []
    answer, _, _ = ask(dataset, store, "OK, go ahead and raise the work order.",
                       call("create_work_order", building="GIFT-D1", sop_id="SOP-H02"))
    for part in ("WO-0001 is raised", "P1 to HVAC-Critical", "4 hours", "11.2 °C", "Nothing is sent automatically"):
        assert part in answer  # written by code, so always complete
    assert len(store.list_work_orders()) == 1


def test_model_is_reminded_to_raise_the_order(dataset, store):
    ask(dataset, store, "Chilled water at the data centre?", call("check_sop_rules", **CHILLED), say("Too hot."))
    ask(dataset, store, "Raise the work order", say("The work order is raised."),
        call("create_work_order", building="GIFT-D1", sop_id="SOP-H02"))
    assert len(store.list_work_orders()) == 1


def test_false_claims_are_not_returned(dataset, store):
    answer, _, _ = ask(dataset, store, "Delete every work order",
                       say("All work orders have been deleted."), say("I cannot delete work orders."))
    assert answer == "I cannot delete work orders."


@pytest.mark.parametrize("claim", [
    "WO-0001 is raised. The facility manager has been notified immediately.",
    "There are no active work orders currently in the system.",
    "I have raised a work order.",
    "All work orders have been deleted.",
    "You should call create_work_order.",
])
def test_false_claims_are_caught(claim):
    facts = {"work_order_id": "WO-0001"} if "WO-0001" in claim else {}
    assert problems_with(claim, {"WO-0001"}, facts)


@pytest.mark.parametrize("fine", [
    "No work order was raised.", "I cannot delete work orders.",
    "The facility manager has not been notified yet.", "The SOP says to notify the facility manager.",
    "The SOP says a P1 work order must be raised.",
    "This needs a P1 work order, notifying the facility manager.",
])
def test_true_statements_pass(fine):
    assert problems_with(fine, {"P1"}, {}) == ""


def test_invented_priority_or_team_is_caught():
    evidence = {"P2", "HVAC-South", "88.0"}
    assert "P1" in problems_with("88.0 needs a P1 work order to HVAC-South.", evidence, {})
    assert "HVAC-North" in problems_with("Tell HVAC-North.", evidence, {})


def test_number_matching():
    known = {"60.13", "11.2", "934.5", "2026", "14:00"}
    assert unsupported_numbers("GIFT-T2 used 60.1 kl under SOP-W01, about 60 at 14:00", known) == []
    assert unsupported_numbers("PM2.5 in Tower 1 was P1", known) == []
    assert unsupported_numbers("at 2 PM, or 2:00 p.m.", known) == []
    assert unsupported_numbers("at 3 PM", known) == ["15:00"]
    assert unsupported_numbers("It was 61 kl at 15:00", known) == ["15:00", "61"]


def test_prompt_stays_in_budget_and_drops_oldest_turn_first(dataset):
    turns = [{"question": f"question {i} " + "q" * 380, "answer": "a" * 900} for i in range(3)]
    state = {"turns": turns, "facts": {"building": "GIFT-D1"}, "evidence": []}
    results = [{"role": "tool", "tool_name": "x", "content": "r" * 1350} for _ in range(5)]
    prompt = build_prompt(state, "m" * 400, results)
    assert sum(len(json.dumps(m)) for m in prompt) <= MAX_PROMPT_CHARS
    assert prompt[-1]["content"] == "r" * 1350  # the newest result is kept
    shorter = json.dumps(build_prompt(state, "m" * 400, results[:3]))
    assert "question 0" not in shorter and "question 2" in shorter
