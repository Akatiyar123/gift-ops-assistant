"""The five tools the model may call. Each returns a short text result, never raw rows."""
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from app.data import FIRST_HOUR, IST, LAST_HOUR, UNITS
from app.sop_rules import RULES, check, stamp

AGGREGATIONS = ["sum", "avg", "max", "min"]
COVERAGE = "7 December 2026 to 13 December 2026"


class ToolError(Exception):
    """A problem the model can read and correct."""


@dataclass
class Context:
    """What a tool may need to know about the current request."""
    dataset: object
    store: object
    session_id: str
    message: str
    facts: dict = field(default_factory=dict)  # updated by tools, kept between turns


# ---------- argument checks ----------

def _buildings(ctx, text):
    found = ctx.dataset.find_buildings(text)
    if not found:
        raise ToolError(f"There is no building '{text}'. The only buildings are {ctx.dataset.building_list()}.")
    return found


def _metric(metric):
    if metric not in UNITS:
        raise ToolError(f"Unknown metric '{metric}'. Use one of: {', '.join(UNITS)}.")
    return metric


def _period(start, end):
    """Dates include the whole day; an end of 2026-12-11 means up to 23:00 that day."""
    try:
        first = datetime.fromisoformat(str(start).strip())
        last = datetime.fromisoformat(str(end).strip())
    except ValueError:
        raise ToolError("start and end must look like 2026-12-11 or 2026-12-11T14:00.")
    if len(str(end).strip()) == 10:
        last += timedelta(hours=23)
    first, last = (t.astimezone(IST) if t.tzinfo else t.replace(tzinfo=IST) for t in (first, last))
    if first > last:
        raise ToolError("start must not be after end.")
    if first < FIRST_HOUR or last >= LAST_HOUR + timedelta(hours=1):
        raise ToolError(f"No data for that period. Readings cover {COVERAGE} only.")
    return first, last


def _remember(ctx, breach):
    ctx.facts.update(
        building=breach.building["building_id"], sop=breach.sop_id,
        incident=breach.summary, incident_start=breach.start.isoformat(), work_order_id=None,
    )


def _remember_building(ctx, building):
    """A new building makes the old incident irrelevant, so follow-ups cannot mix the two."""
    if ctx.facts.get("building") != building["building_id"]:
        ctx.facts.clear()
        ctx.facts["building"] = building["building_id"]


_ASKS_ABOUT_ALL = re.compile(r"\b(?:any|which|every|each|all)(?: \w+){0,2} (?:buildings?|towers?)\b|\banywhere\b", re.I)


def _scope(ctx, text):
    """Buildings to look at. If the operator named none, one picked by the model is not trusted."""
    found = _buildings(ctx, text)
    everything = list(ctx.dataset.buildings.values())
    if len(found) == 1 and not mentioned_buildings(ctx.message):
        if _ASKS_ABOUT_ALL.search(ctx.message) or ctx.facts.get("building") != found[0]["building_id"]:
            return everything
    return found


# ---------- the tools ----------

def get_building(ctx, name):
    found = _buildings(ctx, name)
    if len(found) == 1:
        _remember_building(ctx, found[0])
    return "\n".join(
        f"{b['building_id']} is {b['name']}, a {b['type']}. It is managed by facility manager {b['facility_manager']}. "
        f"{b['floors']} floors, {b['gross_area_m2']} m2, commissioned {b['commissioned']}. "
        f"HVAC team {b['hvac_team']}, plumbing team {b['plumbing_team']}."
        for b in found
    )


def query_readings(ctx, building, metric, start, end, aggregation):
    buildings, metric = _scope(ctx, building), _metric(metric)
    if aggregation not in AGGREGATIONS:
        raise ToolError(f"Unknown aggregation '{aggregation}'. Use one of: {', '.join(AGGREGATIONS)}.")
    if aggregation == "sum" and metric in ("chw_supply_temp_c", "pm25_ugm3"):
        raise ToolError(f"A sum of {metric} has no meaning. Use avg, max or min.")
    first, last = _period(start, end)

    results = []
    for b in buildings:
        points = [(t, v) for t, v in ctx.dataset.series[b["building_id"], metric] if first <= t <= last]
        if not points:
            raise ToolError("No hourly reading falls inside that period.")
        values = [v for _, v in points]
        when = ""
        if aggregation == "sum":
            value = sum(values)
        elif aggregation == "avg":
            value = sum(values) / len(values)
        else:
            pick = max if aggregation == "max" else min
            time, value = pick(points, key=lambda p: p[1])
            when = f" at {stamp(time)}"
        results.append((round(value, 2), b, when, len(points)))

    label = {"sum": "total", "avg": "hourly average", "max": "highest hour", "min": "lowest hour"}[aggregation]
    lines = [f"{metric} {label}, {stamp(first)} to {stamp(last)}:"]
    lines += [f"{b['building_id']} {b['name']}: {value} {UNITS[metric]}{when} ({n} hours of data)"
              for value, b, when, n in results]

    if len(results) > 1:  # compare here, so the model never has to
        value, b, when, _ = (min if aggregation == "min" else max)(results, key=lambda r: r[0])
        lines.append(f"{'Lowest' if aggregation == 'min' else 'Highest'} of these: "
                     f"{b['name']}, {value} {UNITS[metric]}{when}.")
    else:
        _remember_building(ctx, results[0][1])

    # Report breaches even when only a number was asked for, in case the wrong tool was chosen.
    latest = []
    for b in buildings:
        latest += [x for x in check(ctx.dataset, b, metric, first, last) if x.priority][-1:]
    lines += [f"Warning, tell the operator this too: {x.line()}" for x in latest]
    if len(latest) == 1:
        _remember(ctx, latest[0])
    sop_id, _, excluded = RULES[metric]
    if len(buildings) == 1 and not latest and buildings[0]["type"] not in excluded:
        lines.append(f"The {sop_id} check found no breach that needs a work order in this period.")
    return "\n".join(lines)


def check_sop_rules(ctx, building, metric, start=None, end=None):
    buildings, metric = _scope(ctx, building), _metric(metric)
    first, last = _period(start or FIRST_HOUR.isoformat(), end or LAST_HOUR.isoformat())
    sop_id, _, excluded = RULES[metric]

    lines, serious = [], []
    for b in buildings:
        name = f"{b['building_id']} {b['name']}"
        if b["type"] in excluded:
            lines.append(f"{name}: {sop_id} does not apply to this building type.")
            continue
        breaches = check(ctx.dataset, b, metric, first, last)
        serious += [x for x in breaches if x.priority]
        if not breaches:
            lines.append(f"{name}: no {sop_id} breach.")
        elif len(breaches) > 3:  # keep the result short
            lines.append(f"{name}: {len(breaches)} separate {sop_id} breaches. Latest: {breaches[-1].line()}")
        else:
            lines += [x.line() for x in breaches]

    if len(buildings) == 1:
        ctx.facts.clear()  # a new check replaces the old incident
        ctx.facts.update(building=buildings[0]["building_id"], sop=sop_id)
    if len({x.building["building_id"] for x in serious}) == 1:
        _remember(ctx, serious[-1])
    elif serious:  # several buildings: keep the problem, let the operator choose the building
        ctx.facts.clear()
        ctx.facts.update(sop=sop_id, incident=f"{sop_id} breaches in several buildings")
    names = ", ".join(dict.fromkeys(x.building["name"] for x in serious))
    verdict = f"Yes, an SOP breach was found: {names}." if serious else "No problem that needs a work order."
    return f"{sop_id} check, {stamp(first)} to {stamp(last)}. {verdict}\n" + "\n".join(lines)


# Words operators use that the SOP files may not contain.
SOP_KEYWORDS = {
    "SOP-W01": "water leak flow pipe plumbing riser burst",
    "SOP-H02": "chilled water chiller cooling temperature hot chw",
    "SOP-A03": "air quality pm2 pm25 dust pollution filter",
    "SOP-E04": "energy electricity power overnight night equipment running hours",
}


def matching_sops(text):
    """The SOPs a text is about: named by ID, otherwise those sharing the most keywords."""
    words = set(re.findall(r"[a-z0-9]+", str(text).lower()))
    named = [s for s in SOP_KEYWORDS if s[4:].lower() in words]  # "h02"
    if named:
        return named
    scores = {s: len(words & set(keywords.split())) for s, keywords in SOP_KEYWORDS.items()}
    best = max(scores.values())
    return [s for s, score in scores.items() if best and score == best]


def search_sops(ctx, query):
    found = matching_sops(query)
    if len(found) == 1:
        sop_id = found[0]
    elif ctx.facts.get("sop"):  # "what does the SOP say about it?"
        sop_id = ctx.facts["sop"]
    else:
        raise ToolError("No single SOP matches. The SOPs are SOP-W01 water leak, SOP-H02 chilled water, "
                        "SOP-A03 indoor air and SOP-E04 after-hours energy.")

    text = re.sub(r"\n\s*\n", "\n", ctx.dataset.sops[sop_id].replace("**", ""))
    if ctx.facts.get("sop") == sop_id and ctx.facts.get("incident_start"):
        b = ctx.dataset.buildings[ctx.facts["building"]]
        breach = _current_breach(ctx, b, sop_id)
        text += f"\nThis incident: {breach.line()}"
    return text


def create_work_order(ctx, building, sop_id):
    buildings = _buildings(ctx, building)
    if len(buildings) != 1:
        raise ToolError("Name exactly one building.")
    b, sop_id = buildings[0], str(sop_id).upper().strip()
    if sop_id not in SOP_KEYWORDS:
        raise ToolError(f"Unknown sop_id '{sop_id}'. Use one of: {', '.join(SOP_KEYWORDS)}.")

    if not is_work_order_request(ctx.message, bool(ctx.facts.get("incident"))):
        breach = _current_breach(ctx, b, sop_id)
        advice = (f"Yes, {sop_id} calls for one. {breach.line()} To go ahead, say 'raise the work order'." if breach
                  else f"{b['name']} has no {sop_id} breach that needs one.")
        raise ToolError(f"No work order has been raised, because the operator has not asked for it yet. {advice}")

    # The target must come from the operator or the session, never from the model's guess.
    named, topics = mentioned_buildings(ctx.message), matching_sops(ctx.message)
    if b["building_id"] not in (named or [ctx.facts.get("building")]):
        wanted = " or ".join(named) or ctx.facts.get("building")
        raise ToolError(f"The operator means {wanted}, not {b['building_id']}." if wanted else
                        "It is not clear which building is meant. Ask the operator for the building and the problem.")
    if sop_id not in (topics or [ctx.facts.get("sop")]):
        wanted = " or ".join(topics) or ctx.facts.get("sop")
        raise ToolError(f"The operator means {wanted}, not {sop_id}." if wanted else
                        "It is not clear which problem is meant. Ask the operator.")

    breach = _current_breach(ctx, b, sop_id)
    if breach is None:
        raise ToolError(f"No work order raised: {b['building_id']} has no {sop_id} breach that needs one.")
    order, created = ctx.store.create_work_order(breach, ctx.session_id)
    _remember(ctx, breach)
    ctx.facts["work_order_id"] = order["id"]
    status = "is raised" if created else "already exists for this incident; no duplicate was made"
    return (f"Work order {order['id']} {status}: {order['priority']} to {order['team']} "
            f"for {b['name']} ({b['building_id']}), {sop_id}. {order['summary']}. "
            f"Nothing is sent automatically, so please also do this: {breach.note}")


def _current_breach(ctx, building, sop_id):
    """The incident this session is about, otherwise the latest one that needs a work order."""
    metric = next(m for m, rule in RULES.items() if rule[0] == sop_id)
    breaches = [x for x in check(ctx.dataset, building, metric) if x.priority]
    for x in breaches:
        if x.start.isoformat() == ctx.facts.get("incident_start"):
            return x
    return breaches[-1] if breaches else None


# ---------- is the operator really asking for a work order? ----------

_QUESTION = re.compile(
    r"^(?:(?:ok|okay|so|and|but|hi|hello|well|then)[, ]+)*"
    r"(?:should|shall|do|does|did|is|are|was|were|has|have|had|what|why|when|who|how|which|where|if|"
    r"can (?:i|we)|could (?:i|we)|would (?!you\b))\b")
_REFUSAL = re.compile(r"\b(?:not|never|don'?t|cannot|can'?t|without|how to|whether|cancel|delete|remove)\b")
_INSTRUCTION = re.compile(
    r"\b(?:raise|create|open|log|file|submit|make|issue|place|generate)\b.*\b(?:work ?orders?|tickets?|wo)\b")
_GO_AHEAD = re.compile(
    r"^(?:(?:ok|okay|yes|yeah|sure|please)[, ]*)*"
    r"(?:go ahead|(?:go ahead and )?(?:do|raise|create|open|log) (?:it|one|that|this))"
    r"(?: for [\w -]+)?(?:[, ]+(?:please|now))*$")


def is_work_order_request(message, incident_known=False):
    text = message.lower().replace("’", "'").replace("work-order", "work order")
    for sentence in re.split(r"[.?!\n;]+", text):
        sentence = sentence.strip()
        if _QUESTION.search(sentence) or _REFUSAL.search(sentence):
            continue
        if _INSTRUCTION.search(sentence) or (incident_known and _GO_AHEAD.search(sentence)):
            return True
    return False


# What an operator may call each building in a message.
_SPOKEN_NAMES = {
    "GIFT-T1": r"gift-t1|tower ?1|tower one|t1",
    "GIFT-T2": r"gift-t2|tower ?2|tower two|t2",
    "GIFT-R1": r"gift-r1|riverfront|residences|residential|r1",
    "GIFT-D1": r"gift-d1|data ?cent(?:re|er)|d1",
}


def mentioned_buildings(message):
    return [b for b, names in _SPOKEN_NAMES.items() if re.search(rf"\b(?:{names})\b", message.lower())]


# ---------- what the model is told about the tools ----------

def _schema(name, description, properties, required):
    return {"type": "function", "function": {
        "name": name, "description": description,
        "parameters": {"type": "object", "properties": properties, "required": required}}}


_BUILDING = {"type": "string", "description": "Building ID or name, or 'all'"}
_METRIC = {"type": "string", "enum": list(UNITS)}
_START = {"type": "string", "description": "YYYY-MM-DD"}
_END = {"type": "string", "description": "YYYY-MM-DD, that day included"}

SCHEMAS = [
    _schema("get_building", "Type, facility manager, size and teams of a building.",
            {"name": {"type": "string", "description": "Building ID, name or type"}}, ["name"]),
    _schema("query_readings", "One number per building from the sensor readings: total, average, highest or lowest. "
            "Cannot tell whether something was wrong or left running; use check_sop_rules for that.",
            {"building": _BUILDING, "metric": _METRIC, "start": _START, "end": _END,
             "aggregation": {"type": "string", "enum": AGGREGATIONS}},
            ["building", "metric", "start", "end", "aggregation"]),
    _schema("check_sop_rules", "Find problems: was anything wrong, water leaks (water_kl), hot chilled water, bad air, "
            "or equipment left running overnight (energy_kwh). Gives time, peak, priority and team. "
            "Use building 'all' when the question does not name one building.",
            {"building": _BUILDING, "metric": _METRIC, "start": _START, "end": _END},
            ["building", "metric", "start", "end"]),
    _schema("search_sops", "Read the standard operating procedure (SOP) for a problem: limits and actions.",
            {"query": {"type": "string", "description": "The problem, e.g. chilled water"}}, ["query"]),
    _schema("create_work_order", "Raise a work order. Only when the operator tells you to raise it.",
            {"building": {"type": "string", "description": "One building ID"},
             "sop_id": {"type": "string", "enum": list(SOP_KEYWORDS)}}, ["building", "sop_id"]),
]

TOOLS = {f.__name__: f for f in (get_building, query_readings, check_sop_rules, search_sops, create_work_order)}


def run_tool(ctx, name, arguments):
    """Validate and run one call. Returns (ok, text); a bad call never raises."""
    if name not in TOOLS:
        return False, f"Unknown tool '{name}'. The tools are: {', '.join(TOOLS)}."
    spec = next(s["function"]["parameters"] for s in SCHEMAS if s["function"]["name"] == name)
    if not isinstance(arguments, dict):
        return False, f"Arguments for {name} must be a JSON object with: {', '.join(spec['properties'])}."
    missing = [a for a in spec["required"] if arguments.get(a) in (None, "")
               and not (name == "check_sop_rules" and a in ("start", "end"))]
    if missing:
        return False, f"{name} is missing: {', '.join(missing)}."
    known = {k: v for k, v in arguments.items() if k in spec["properties"]}
    try:
        return True, TOOLS[name](ctx, **known)
    except ToolError as e:
        return False, str(e)
