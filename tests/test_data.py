import shutil

import pytest

from app.data import DATA_DIR, Dataset, DatasetError


def test_supplied_dataset_passes(dataset):
    assert len(dataset.buildings) == 4
    assert sum(len(points) for points in dataset.series.values()) == 2688


@pytest.mark.parametrize("name", ["buildings.json", "readings.csv", "sops/chiller.md"])
def test_missing_file_stops_startup(tmp_path, name):
    copy = shutil.copytree(DATA_DIR, tmp_path / "data")
    (copy / name).unlink()
    with pytest.raises(DatasetError, match=name):
        Dataset(copy)


def test_missing_row_stops_startup(tmp_path):
    copy = shutil.copytree(DATA_DIR, tmp_path / "data")
    lines = (copy / "readings.csv").read_text().splitlines()
    del lines[500]
    (copy / "readings.csv").write_text("\n".join(lines))
    with pytest.raises(DatasetError, match="found 167"):
        Dataset(copy)


@pytest.mark.parametrize("text, ids", [
    ("GIFT-D1", ["GIFT-D1"]), ("data center", ["GIFT-D1"]), ("tower 2", ["GIFT-T2"]), ("T1", ["GIFT-T1"]),
    ("office towers", ["GIFT-T1", "GIFT-T2"]), ("residential", ["GIFT-R1"]),
    ("Tower 12", []), ("GIFT-X9", []), ("", []),
])
def test_find_buildings(dataset, text, ids):
    assert [b["building_id"] for b in dataset.find_buildings(text)] == ids
    assert len(dataset.find_buildings("all")) == 4
