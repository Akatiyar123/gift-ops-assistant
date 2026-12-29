"""The four SOPs as code. Every threshold here is copied from data/sops/*.md.

Each rule returns a list of breaches. A breach with priority None needs no work order.
Rules always look at the whole week, so a run that crosses midnight is never cut in two.
"""
from dataclasses import dataclass
from datetime import datetime, timedelta

# SOP-H02 chilled water
CHW_WARN_C = 7.5
CHW_CRITICAL_C = 9.0
CHW_WARN_HOURS = 3
# SOP-W01 water leak
LEAK_KLH = 1.0
LEAK_HOURS = 2
LEAK_ISOLATE_KLH = 3.0
# SOP-A03 indoor air
PM_ADVISORY = 60
PM_HIGH = 100
PM_NOTIFY = 150
PM_HOURS = 2
# SOP-E04 after-hours energy
AFTER_HOURS_SHARE = 0.45
AFTER_HOURS_RUN = 4


@dataclass
class Breach:
    sop_id: str
    building: dict
    start: datetime
    end: datetime  # time of the last hourly reading in the run
    summary: str
    priority: str | None = None
    team: str | None = None
    note: str = ""

    def line(self):
        b = self.building
        text = f"{b['building_id']} {b['name']}: {self.sop_id}. {self.summary}."
        if self.priority:
            text += f" Needs a {self.priority} work order to {self.team}."
        else:
            text += " No work order needed."
        return f"{text} {self.note}".strip()


# ---------- helpers ----------

def runs(points, test):
    """Split hourly points into unbroken runs where test(time, value) is true."""
    found, current = [], []
    for time, value in points:
        if test(time, value):
            if current and time - current[-1][0] != timedelta(hours=1):
                found.append(current)
                current = []
            current.append((time, value))
        elif current:
            found.append(current)
            current = []
    if current:
        found.append(current)
    return found


def stamp(time):
    return f"{time:%H:%M} on {time.day} {time:%b}"


def window(start, end):
    if start == end:
        return stamp(start)
    if start.date() == end.date():
        return f"{start:%H:%M}-{stamp(end)}"
    return f"from {stamp(start)} to {stamp(end)}"


def hours_text(run):
    return f"{len(run)} hour" + ("" if len(run) == 1 else "s")


def peak_of(run):
    return max(run, key=lambda point: point[1])


# ---------- the rules ----------

def chilled_water(building, points):
    breaches = []
    data_centre = building["type"] == "data centre"
    for run in runs(points, lambda t, v: v > CHW_CRITICAL_C):
        time, value = peak_of(run)
        breaches.append(Breach(
            "SOP-H02", building, run[0][0], run[-1][0],
            f"Chilled water above {CHW_CRITICAL_C} °C for {hours_text(run)}, "
            f"{window(run[0][0], run[-1][0])}, peak {value} °C at {stamp(time)}",
            priority="P1" if data_centre else "P2", team=building["hvac_team"],
            note=f"Notify facility manager {building['facility_manager']} immediately "
                 "and check the standby chiller." if data_centre else "",
        ))
    for run in runs(points, lambda t, v: CHW_WARN_C < v <= CHW_CRITICAL_C):
        time, value = peak_of(run)
        lasting = len(run) >= CHW_WARN_HOURS
        breaches.append(Breach(
            "SOP-H02", building, run[0][0], run[-1][0],
            f"Chilled water above {CHW_WARN_C} °C for {hours_text(run)}, "
            f"{window(run[0][0], run[-1][0])}, peak {value} °C at {stamp(time)}, "
            f"0 hours above {CHW_CRITICAL_C} °C",
            priority="P3" if lasting else None, team=building["hvac_team"] if lasting else None,
            note="" if lasting else "Log it and keep monitoring.",
        ))
    return breaches


def water_leak(building, points):
    if building["type"] == "residential":
        return []
    # A flow that never drops to the limit, day or night, looks like normal use for the building.
    constant = min(value for _, value in points) > LEAK_KLH
    breaches = []
    for run in runs(points, lambda t, v: t.hour < 6 and v > LEAK_KLH):
        if len(run) < LEAK_HOURS:
            continue
        time, value = peak_of(run)
        note = "Ask the facility manager to check floor meters within 4 hours."
        if value > LEAK_ISOLATE_KLH:
            note += " Isolate riser valves floor by floor."
        breaches.append(Breach(
            "SOP-W01", building, run[0][0], run[-1][0],
            ("Possible leak, but this building's flow is above the limit day and night all week, "
             "so it may be normal use: " if constant else "Suspected water leak: ") +
            f"flow above {LEAK_KLH} kl/h for {hours_text(run)}, "
            f"{window(run[0][0], run[-1][0])}, peak {value} kl/h at {stamp(time)}",
            priority="P1", team=building["plumbing_team"], note=note,
        ))
    return breaches


def indoor_air(building, points):
    breaches, covered = [], set()
    for run in runs(points, lambda t, v: v > PM_HIGH):
        if len(run) < PM_HOURS:
            continue
        covered.update(t for t, _ in run)
        time, value = peak_of(run)
        note = "Inspect AHU filters and fresh-air dampers."
        if value > PM_NOTIFY:
            note += (f" Peak is above {PM_NOTIFY}: also notify facility manager "
                     f"{building['facility_manager']} and tell occupants to keep windows closed.")
        breaches.append(Breach(
            "SOP-A03", building, run[0][0], run[-1][0],
            f"PM2.5 above {PM_HIGH} µg/m³ for {hours_text(run)}, "
            f"{window(run[0][0], run[-1][0])}, peak {value} µg/m³ at {stamp(time)}",
            priority="P2", team=building["hvac_team"], note=note,
        ))
    for run in runs(points, lambda t, v: v >= PM_ADVISORY and t not in covered):
        time, value = peak_of(run)
        note = "Mention it in the daily report."
        if value > PM_NOTIFY:
            note += f" Notify facility manager {building['facility_manager']}; keep windows closed."
        breaches.append(Breach(
            "SOP-A03", building, run[0][0], run[-1][0],
            f"Advisory: PM2.5 at or above {PM_ADVISORY} µg/m³ for {hours_text(run)}, "
            f"{window(run[0][0], run[-1][0])}, peak {value} µg/m³ at {stamp(time)}",
            note=note,
        ))
    return breaches


def after_hours_energy(building, points):
    if building["type"] != "commercial office":
        return []
    daytime = [v for t, v in points if t.weekday() < 5 and 8 <= t.hour < 20]
    normal = sum(daytime) / len(daytime)
    limit = AFTER_HOURS_SHARE * normal
    breaches = []
    for run in runs(points, lambda t, v: (t.hour >= 20 or t.hour < 6) and v > limit):
        if len(run) < AFTER_HOURS_RUN:
            continue
        average = sum(v for _, v in run) / len(run)
        breaches.append(Breach(
            "SOP-E04", building, run[0][0], run[-1][0],
            f"Equipment left running overnight: {hours_text(run)}, {window(run[0][0], run[-1][0])}, "
            f"average {average:.1f} kWh per hour, which is {100 * average / normal:.1f}% of its normal daytime use "
            f"(the SOP allows {AFTER_HOURS_SHARE:.0%})",
            priority="P3", team=building["hvac_team"],
            note="Check BMS schedules and equipment left running.",
        ))
    return breaches


# metric -> (SOP ID, rule, building types the SOP leaves out)
RULES = {
    "chw_supply_temp_c": ("SOP-H02", chilled_water, set()),
    "water_kl": ("SOP-W01", water_leak, {"residential"}),
    "pm25_ugm3": ("SOP-A03", indoor_air, set()),
    "energy_kwh": ("SOP-E04", after_hours_energy, {"residential", "data centre"}),
}


def check(dataset, building, metric, start=None, end=None):
    """All breaches for one building and metric that overlap start..end."""
    _, rule, _ = RULES[metric]
    found = rule(building, dataset.series[building["building_id"], metric])
    return sorted(
        (b for b in found if (end is None or b.start <= end) and (start is None or b.end >= start)),
        key=lambda b: b.start,
    )
