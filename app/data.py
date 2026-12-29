"""Loads the supplied dataset once and refuses to start if it is not exactly as expected."""
import csv
import json
import os
import re
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path

DATA_DIR = Path(os.getenv("DATA_DIR", Path(__file__).parent.parent / "data"))

BUILDING_IDS = {"GIFT-T1", "GIFT-T2", "GIFT-R1", "GIFT-D1"}
UNITS = {
    "energy_kwh": "kWh",
    "water_kl": "kl",
    "chw_supply_temp_c": "°C",
    "pm25_ugm3": "µg/m³",
}
SOP_FILES = {
    "SOP-W01": "water-leak.md",
    "SOP-H02": "chiller.md",
    "SOP-A03": "indoor-air.md",
    "SOP-E04": "after-hours-energy.md",
}
FIRST_HOUR = datetime.fromisoformat("2026-12-07T00:00:00+05:30")
LAST_HOUR = datetime.fromisoformat("2026-12-13T23:00:00+05:30")
IST = FIRST_HOUR.tzinfo
HOURS = 168  # 7 days x 24


class DatasetError(Exception):
    """The dataset is missing something or has unexpected contents."""


class Dataset:
    def __init__(self, folder=DATA_DIR):
        folder = Path(folder)
        wanted = ["buildings.json", "readings.csv"] + [f"sops/{f}" for f in SOP_FILES.values()]
        missing = [name for name in wanted if not (folder / name).is_file()]
        if missing:
            raise DatasetError(f"Missing dataset files in {folder}: {', '.join(missing)}")

        rows = json.loads((folder / "buildings.json").read_text(encoding="utf-8"))
        self.buildings = {b["building_id"]: b for b in rows}
        if set(self.buildings) != BUILDING_IDS or len(rows) != len(BUILDING_IDS):
            raise DatasetError(f"Expected buildings {sorted(BUILDING_IDS)}, found {sorted(self.buildings)}")

        self.sops = {}
        for sop_id, name in SOP_FILES.items():
            text = (folder / "sops" / name).read_text(encoding="utf-8").strip()
            if sop_id not in text:
                raise DatasetError(f"sops/{name} does not contain {sop_id}")
            self.sops[sop_id] = text

        # (building_id, metric) -> [(time, value), ...] in time order
        self.series = self._load_readings(folder / "readings.csv")

    @staticmethod
    def _load_readings(path):
        series = defaultdict(list)
        with open(path, newline="", encoding="utf-8") as f:
            for line, row in enumerate(csv.DictReader(f), start=2):
                try:
                    key = (row["building_id"], row["metric"])
                    series[key].append((datetime.fromisoformat(row["timestamp"]), float(row["value"])))
                except (KeyError, TypeError, ValueError) as e:
                    raise DatasetError(f"readings.csv line {line} is not readable: {e}")

        expected_keys = {(b, m) for b in BUILDING_IDS for m in UNITS}
        if set(series) != expected_keys:
            raise DatasetError(f"readings.csv has unexpected or missing series: {set(series) ^ expected_keys}")

        expected_times = [FIRST_HOUR + timedelta(hours=i) for i in range(HOURS)]
        for (building, metric), points in series.items():
            points.sort()
            if [t for t, _ in points] != expected_times:
                raise DatasetError(
                    f"{building} {metric}: expected {HOURS} hourly rows from 7 to 13 December 2026, found {len(points)}"
                )
        return dict(series)

    def find_buildings(self, text):
        """Match an ID, a name, a type or 'all'. Returns a list, empty if nothing matches.

        Whole words are compared, so 'Tower 12' never matches 'Tower 1'.
        """
        wanted = _words(text)
        if not wanted:
            return []
        if wanted <= {"all", "building", "every"}:
            return list(self.buildings.values())
        found = []
        for b in self.buildings.values():
            building_id, name = _words(b["building_id"]), _words(b["name"])
            short_id = {b["building_id"].split("-")[1].lower()}  # "t1"
            if building_id <= wanted or name <= wanted or wanted == short_id:
                found.append(b)
        if found:
            return found
        # Otherwise a partial name or type: "riverfront", "data centre", "office towers"
        return [b for b in self.buildings.values() if wanted <= _words(b["name"] + " " + b["type"])]

    def building_list(self):
        return ", ".join(f"{b['building_id']} ({b['name']})" for b in self.buildings.values())


def _words(text):
    text = str(text).lower().replace("datacent", "data cent").replace("center", "centre")
    words = re.findall(r"[a-z0-9]+", text)
    return {w[:-1] if len(w) > 4 and w.endswith("s") else w for w in words} - {"the", "at", "in"}
