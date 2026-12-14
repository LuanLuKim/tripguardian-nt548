"""Offline import of licensed destinations without the private data bundle."""

import hashlib
import importlib.util
import json
from pathlib import Path

import pytest
import yaml

pytest.importorskip("lancedb")

SCRIPT = Path(__file__).resolve().parents[2] / "ops/nt548/sample-data/import_bundle.py"
spec = importlib.util.spec_from_file_location("import_bundle", SCRIPT)
bundle = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bundle)

SAMPLE = {
    "poi_id": "sample", "name_vi": "Test fixture", "lat": 11.94, "lon": 108.44, "category": "attraction",
    "source_url": "https://example.org/source", "verified_at": "2026-11-18", "license": "ODbL",
}


def test_yaml_is_explicit_and_tracks_the_selected_source(tmp_path):
    source = tmp_path / "destinations"
    source.mkdir()
    (source / "pois.json").write_text('{"pois":[]}')
    raw = yaml.safe_dump({"pois": [SAMPLE]}).encode()
    (source / "pois.yaml").write_bytes(raw)
    out = tmp_path / "demo"
    release = out / "releases" / bundle.compile_bundle(tmp_path, out, input_format="yaml")
    manifest = bundle.validate(release)
    assert manifest["inputs"] == [{"path": "destinations/pois.yaml", "sha256": hashlib.sha256(raw).hexdigest()}]
    intel = json.loads((release / "intel/places/sample.json").read_bytes())
    assert "hours" not in intel["operation"] and "entry_fee" not in intel["estimates"]
    visit = intel["estimates"]["visit_minutes"]
    assert visit["source"] == "category_default" and visit["n"] == 0
    assert 0 < visit["short"] <= visit["typical"] <= visit["long"]
    served = bundle.build(intel)["operation"]["visit_minutes"]
    assert served == {**visit, "kind": "estimate"}
    with pytest.raises(ValueError, match="empty"):
        bundle.compile_bundle(tmp_path, out)
    assert (out / "releases/current").read_text().strip() == release.name


@pytest.mark.parametrize("change", [
    {"license": " "}, {"lat": 100}, {"source_url": None},
    {"official_fields": ["opening_hours"], "opening_hours": "24/7"},
    {"official_fields": ["ticket_price_vnd"], "ticket_price_vnd": 0, "official_url": "https://example.org/fee"},
])
def test_invalid_source_stops_before_staging(tmp_path, change):
    source = tmp_path / "destinations"
    source.mkdir()
    (source / "pois.json").write_text(json.dumps({"pois": [SAMPLE | change]}))
    with pytest.raises(ValueError):
        bundle.compile_bundle(tmp_path, tmp_path / "demo")
    assert not (tmp_path / "demo").exists()
