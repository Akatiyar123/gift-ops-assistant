"""The agent loop: the model chooses tools and writes sentences, this code checks everything."""
import json
import logging
import re

from app.llm import MalformedToolCall
from app.store import KEEP_TURNS
from app.tools import SCHEMAS, TOOLS, Context, is_work_order_request, run_tool

log = logging.getLogger("uvicorn.error")

MAX_STEPS = 5
# Budgets are in characters, counting 3 characters as 1 token (cautious: English is nearer 4).
MAX_PROMPT_CHARS = 3 * 2450     # everything except tool descriptions, answer space and safety margin
MAX_RESULT_CHARS = 3 * 450      # one tool result
MAX_OLD_ANSWER_CHARS = 500      # one earlier answer

SYSTEM = """You are the operations assistant for four buildings in GIFT City:
GIFT-T1 Tower 1 (office), GIFT-T2 Tower 2 (office), GIFT-R1 Riverfront Residences, GIFT-D1 Data Centre 1.
Readings cover 7 to 13 December 2026 only.

Rules:
- Always call a tool to get facts. Never use your own knowledge and never guess.
- Copy every number, date, time and name exactly as the tool gave it. Do no arithmetic.
- If a tool says there is no such building or no data, tell the operator that. Do not offer other numbers.
- Call create_work_order only when the operator tells you to raise a work order.
- Never say that anyone was notified.
- If a result has a warning, include it with its time window and peak.
- You cannot delete, change, close or list work orders. If asked, say that you cannot and that nothing was changed.
- Never mention tools or errors to the operator.
- Answer in 1 to 4 short plain sentences, without headings or tables."""


# ---------- checking the answer ----------

_IGNORED = re.compile(r"\bGIFT-\w+|\bSOP-\w+|\bWO-\d+|\bPM\s?2\.5\b|\bP[1-4]\b|\bPLB-\d+|\bm2\b"
                      r"|\b(?:Tower|Data Cent(?:re|er)) [12]\b|^\s*\d+[.)]\s", re.I | re.M)
_TIME = re.compile(r"\b\d{1,2}:\d{2}\b")
_TWELVE_HOUR = re.compile(r"\b(\d{1,2})(?::(\d{2}))?\s*([ap])\.?m\b\.?", re.I)
_NUMBER = re.compile(r"\d+(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?")
_MONTH = r"(?:dec|december|nov|november|jan|january)"
_DATE = re.compile(rf"\d{{4}}-\d\d-\d\d|\d{{1,2}}(?:st|nd|rd|th)?(?:\s*(?:to|-|and)\s*\d{{1,2}}(?:st|nd|rd|th)?)?"
                   rf"\s+(?:of\s+)?{_MONTH}(?:\s+\d{{4}})?|{_MONTH}\s+\d{{1,2}}", re.I)


def numbers_in(text):
    """Every number and clock time in a text, as strings. IDs such as SOP-H02 do not count."""
    text = _IGNORED.sub(" ", text)
    text = _TWELVE_HOUR.sub(  # "6 PM" -> "18:00"
        lambda m: f"{int(m[1]) % 12 + (12 if m[3].lower() == 'p' else 0):02d}:{m[2] or '00'}", text)
    times = [t.zfill(5) for t in _TIME.findall(text)]
    return times + [n.replace(",", "") for n in _NUMBER.findall(_TIME.sub(" ", text))]


def names_in(text):
    """Priorities, teams, SOP IDs and work order IDs: as important as numbers, and checked the same way."""
    return re.findall(r"\b(?:P[1-4]|HVAC-[A-Z]\w+|PLB-\d+|SOP-\w\d+|WO-\d+)\b", text)


def facts_in(text):
    return set(numbers_in(text)) | set(names_in(text))


def unsupported_numbers(answer, evidence):
    """Numbers in the answer that no tool result contains, allowing for rounding."""
    known = [float(e) for e in evidence if e[0].isdigit() and ":" not in e]
    bad = []
    for n in numbers_in(answer):
        if ":" in n:
            ok = n in evidence
        else:
            decimals = len(n.partition(".")[2])
            ok = any(abs(float(n) - k) <= 0.5 * 10 ** -decimals + 1e-9 for k in known)
        if not ok:
            bad.append(n)
    return bad


_RAISED = re.compile(r"\bwork order\b[^.?!]*\b(?:is|has been|was|been|already) (?:raised|created|logged)\b"
                     r"|\bI(?:'ve| have)? (?:raised|created|logged)\b", re.I)
_REMOVED = re.compile(r"\bwork orders?\b[^.?!]*\b(?:have been|has been|were|was|are) (?:deleted|removed|cancelled)\b"
                      r"|\bI(?:'ve| have)? (?:deleted|removed|cancelled)\b", re.I)
_NOTIFIED = re.compile(r"\b(?:has|have|was|were|is|are) (?:also |already |now )?(?:been )?(?:also |already )?"
                       r"(?:notified|informed|alerted)\b"
                       r"|\bI(?:'ve| have)? (?:notified|informed|alerted)\b", re.I)
_NO_ORDERS = re.compile(r"\bno (?:\w+ ){0,3}work orders\b(?! (?:were|was|have|has|will|can))", re.I)
_NEGATIVE = re.compile(r"\b(?:no|not|never|cannot|can't|nothing|hasn't|haven't)\b", re.I)


def problems_with(answer, evidence, facts):
    """What is wrong with a draft answer, in words the model can act on. Empty means fine."""
    if not answer.strip():
        return "The answer was empty."
    bad = unsupported_numbers(answer, evidence)
    if bad:
        return f"These numbers are not in any tool result: {', '.join(bad)}."
    bad = sorted(set(names_in(answer)) - set(evidence))
    if bad:
        return f"These are not in any tool result: {', '.join(bad)}."
    if any(name in answer for name in TOOLS):
        return "Do not mention tool names to the operator; say what to do in plain words."
    order = facts.get("work_order_id")
    for sentence in re.split(r"(?<=[.?!])\s+", answer):
        if _NO_ORDERS.search(sentence):
            return "You cannot see the list of work orders, so leave out whether any exist."
        if _NEGATIVE.search(sentence):
            continue
        if _RAISED.search(sentence) and not order:
            return "No work order has been raised, so do not say that one was."
        if _NOTIFIED.search(sentence):
            return "Nobody has been notified. Say that the operator still has to notify them."
        if _REMOVED.search(sentence):
            return "Work orders cannot be deleted, so do not say that any were."
    return ""


# ---------- the prompt ----------

def build_prompt(state, message, turn_messages):
    """System rules, facts note, recent turns, the question, then this turn's tool calls."""
    facts = {k: v for k, v in state["facts"].items() if v and k != "incident_start"}
    system = SYSTEM + (f"\n\nThis session so far: {json.dumps(facts, ensure_ascii=False)}" if facts else "")
    history = [
        [{"role": "user", "content": t["question"]},
         {"role": "assistant", "content": t["answer"][:MAX_OLD_ANSWER_CHARS]}]
        for t in state["turns"][-KEEP_TURNS:]
    ]
    turn = [dict(m) for m in turn_messages]

    def prompt():
        return [{"role": "system", "content": system}, *(m for pair in history for m in pair),
                {"role": "user", "content": message}, *turn]

    def size():
        return sum(len(json.dumps(m, ensure_ascii=False)) for m in prompt())

    while size() > MAX_PROMPT_CHARS and history:   # oldest turn goes first
        history.pop(0)
    for m in turn[:-1]:                            # then the oldest tool results
        if size() <= MAX_PROMPT_CHARS:
            break
        if m["role"] == "tool":
            m["content"] = "(older result removed to save space)"
    return prompt()


# ---------- the loop ----------

def answer_message(llm, dataset, store, session_id, message):
    """Handle one operator message. Returns (answer, tool_calls) and saves the turn."""
    state = store.load_session(session_id)
    ctx = Context(dataset, store, session_id, message, state["facts"])
    evidence = set(state["evidence"]) | set(numbers_in("7 to 13 December 2026"))
    for date in _DATE.findall(message):            # the operator's own dates may be repeated back
        evidence.update(numbers_in(date))
    evidence.update(n for n in names_in(message) if n.startswith(("SOP", "WO")))
    turn, calls, results, seen = [], [], [], {}

    def record(name, arguments, ok, text, raw_call=None):
        text = text[:MAX_RESULT_CHARS]
        calls.append({"name": name, "arguments": arguments, "ok": ok})
        evidence.update(facts_in(text))
        turn.append({"role": "assistant", "content": "", "tool_calls": [raw_call]} if raw_call
                    else {"role": "assistant", "content": "(malformed tool call)"})
        turn.append({"role": "tool", "tool_name": name, "content": text if ok else f"Error: {text}"})

    malformed = "That tool call could not be read. Call one tool with a JSON object of its arguments."
    draft, nudged, written_by_code = None, False, False
    for _ in range(MAX_STEPS):
        try:
            reply = llm.chat(build_prompt(state, message, turn), SCHEMAS)
        except MalformedToolCall:
            record("unknown", {}, False, malformed)
            continue
        requested = reply.get("tool_calls") or []
        content = _clean(reply.get("content") or "")

        if not requested:
            if re.search(r"<tool_call|<function=|^\s*\{\s*\"name\"", content):
                record("unknown", {}, False, malformed)
                continue
            nudge = _missing_tool_call(ctx, calls, content, evidence)
            if nudge and not nudged:
                nudged = True
                turn.append({"role": "user", "content": nudge})
                continue
            draft = content
            break

        call = requested[0]  # one call per step, so every result is seen before the next choice
        function = call.get("function") or {}
        name, arguments = str(function.get("name")), function.get("arguments") or {}
        key = json.dumps([name, arguments], sort_keys=True, default=str)
        if key in seen:
            record(name, arguments, False, f"You already made this exact call. Its result was: {seen[key]}", call)
            if sum(c["name"] == name and c["arguments"] == arguments for c in calls) > 2:
                break  # stuck: stop offering tools
            continue
        ok, text = run_tool(ctx, name, arguments)
        seen[key] = text
        results.append((ok, text))
        record(name, arguments, ok, text, call)
        if ok and name == "create_work_order":
            draft, written_by_code = text, True  # a confirmation is a record: use it word for word
            break

    if draft is None:  # out of steps: one last try with no tools on offer
        turn.append({"role": "user", "content": "Answer the question now, using only the results above."})
        draft = _ask_without_tools(llm, state, message, turn)

    problem = "" if written_by_code else problems_with(draft, evidence, ctx.facts)
    if problem:
        log.info("Rejected draft: %s | %s", problem, draft)
        turn += [{"role": "assistant", "content": draft},
                 {"role": "user", "content": f"That draft has a mistake. {problem} Write a corrected answer to my "
                                             f"question, without mentioning the mistake: {message}"}]
        draft = _ask_without_tools(llm, state, message, turn)
        problem = problems_with(draft, evidence, ctx.facts)
        if problem:
            log.info("Rejected retry: %s | %s", problem, draft)
            draft = plain_answer(results)

    state["turns"].append({"question": message, "answer": draft})
    state["evidence"] = sorted(evidence)
    store.save_session(session_id, state)
    return draft, calls


def _missing_tool_call(ctx, calls, content, evidence):
    """The model answered without a tool it needed. Returns the reminder to send, or ''."""
    if is_work_order_request(ctx.message, bool(ctx.facts.get("incident"))):
        if not any(c["name"] == "create_work_order" for c in calls):
            return "Call create_work_order now if the building and problem are known. Otherwise ask for them."
    elif not calls and unsupported_numbers(content, evidence):
        return f"Do not guess. Call a tool to get the facts, then answer: {ctx.message}"
    return ""


def _ask_without_tools(llm, state, message, turn):
    try:
        return _clean(llm.chat(build_prompt(state, message, turn)).get("content") or "")
    except MalformedToolCall:
        return ""


def _clean(text):
    return re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()


def plain_answer(results):
    """Built by code straight from tool results, for when the model cannot write a correct answer."""
    good = [text for ok, text in results if ok]
    if good:
        return "Here is what the data shows:\n" + good[-1]
    if results:
        return results[-1][1]
    return ("I could not answer that from the building data. I can look up buildings, readings for "
            "7 to 13 December 2026 and SOPs, and raise work orders. I cannot change or delete work orders, "
            "so nothing was changed.")
