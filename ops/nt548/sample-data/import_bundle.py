"""Compile the supplied Da Lat POIs into an isolated NT548 corpus release."""

import argparse
import hashlib
import json
import re
import uuid
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field, HttpUrl

from corpus import category_group
from corpus.index import compile_index
from corpus.releases import project_serving, publish, validate
from corpus.serving import areas, build, near_duplicate_groups
from corpus.snapshot import compile_snapshot


CITY = "dalat"
DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
CATEGORIES = {"attraction": "Điểm tham quan", "food": "Quán ăn", "lodging": "Chỗ ở"}


class Poi(BaseModel):
    """Fields used by the offline NT548 importer from the licensed destination inventory."""

    poi_id: str = Field(pattern=r"^[a-z0-9]+(-[a-z0-9]+)*$")
    name_vi: str = Field(pattern=r"\S")
    category: Literal["attraction", "food", "lodging"]
    lat: float = Field(strict=True, ge=-90, le=90)
    lon: float = Field(strict=True, ge=-180, le=180)
    address: str | None = None
    source_url: HttpUrl
    license: str = Field(pattern=r"\S")
    verified_at: date
    opening_hours: str | None = None
    ticket_price_vnd: int | None = Field(default=None, strict=True, ge=0)
    official_fields: list[Literal["opening_hours", "ticket_price_vnd"]] = Field(default_factory=list)
    official_url: HttpUrl | None = None
    official_checked_at: date | None = None


def write_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def parse_hours(value: str | None) -> dict | None:
    if value is None:
        return None
    if value == "24/7":
        return {day: [["00:00", "24:00"]] for day in DAYS}
    match = re.fullmatch(r"Mo-Su (\d{2}:\d{2}-\d{2}:\d{2}(?:,\s*\d{2}:\d{2}-\d{2}:\d{2})*)", value)
    if match is None:
        raise ValueError(f"Unsupported opening-hours expression: {value}")
    intervals = [interval.strip().split("-") for interval in match[1].split(",")]
    return {day: intervals for day in DAYS}


def to_intel(row: Poi) -> dict:
    poi = row.model_dump(mode="json")
    pid, name = poi["poi_id"], poi["name_vi"]
    if row.official_fields and not (row.official_url and row.official_checked_at):
        raise ValueError(f"{pid}: official fields need official_url and official_checked_at")
    if any(poi[field] is None for field in row.official_fields):
        raise ValueError(f"{pid}: missing value for an official field")
    category = CATEGORIES[poi["category"]]
    group = category_group(category, name)
    source = {"url": poi["source_url"], "license": poi["license"], "at": poi["verified_at"]}
    official = {"url": poi["official_url"], "at": poi["official_checked_at"]}
    hours = parse_hours(poi["opening_hours"])
    hours_are_official = "opening_hours" in poi["official_fields"]
    operation = {}
    if hours is not None:
        evidence = official if hours_are_official else source
        operation.update(hours=hours, hours_as_of=evidence["at"], hours_evidence=evidence,
                         hours_source="official" if hours_are_official else "osm", hours_fact=hours_are_official)
    # No observed durations in this inventory. Use the same labelled prior as the offline corpus.
    short, typical, long = group["visit_minutes"]
    estimates = {"category_group": group["id"], "usable_as_default": group["usable_as"],
                 "visit_minutes": {"short": short, "typical": typical, "long": long,
                                   "source": "category_default", "n": 0},
                 "effort_hint": group["effort_hint"]}
    if "ticket_price_vnd" in poi["official_fields"] and (price := poi["ticket_price_vnd"]) is not None:
        estimates["entry_fee"] = {"source": "official", "typical_vnd": price, "evidence": official}
    inputs = [source, official] if official["url"] else [source]
    return {"place_fid": pid, "place_name": name, "as_of": poi["verified_at"],
            "identity": {"category": category, "lat": poi["lat"], "lng": poi["lon"], "address": poi.get("address")},
            "operation": operation, "features": {}, "estimates": estimates, "inputs": inputs}


def compile_bundle(source: Path, output: Path, *, input_format: Literal["json", "yaml"] = "json") -> str:
    loader = {"json": json.loads, "yaml": yaml.safe_load}[input_format]
    input_file = source / "destinations" / f"pois.{input_format}"
    input_bytes = input_file.read_bytes()
    payload = loader(input_bytes)
    if not isinstance(payload, dict) or not isinstance(payload.get("pois"), list):
        raise ValueError(f"{input_file}: expected a pois list")
    intel = [to_intel(Poi.model_validate(poi)) for poi in payload["pois"]]
    ids = {item["place_fid"] for item in intel}
    if not intel or len(ids) != len(intel):
        raise ValueError("The POI inventory is empty or has duplicate ids")

    release_id = f"r-nt548-dalat-{uuid.uuid4().hex[:8]}"
    release = output / ".staging" / release_id
    release.mkdir(parents=True)
    built_at = datetime.now(UTC).isoformat()
    records = [build(item, built=date.fromisoformat(built_at[:10])) for item in intel]
    by_area = areas(records)
    groups = {pid: i for i, group in enumerate(near_duplicate_groups(records)) for pid in group}
    for record in records:
        pid = record["id"]
        record["identity"]["area"] = by_area.get(pid)
        record["near_duplicate_group"] = groups.get(pid)
        record["details"].pop("_known_for", None)
    for item in intel:
        write_json(release / "intel" / "places" / f"{item['place_fid']}.json", item)
    write_json(release / "serving" / "places.json", {"built_at": built_at, "records": records})
    compile_snapshot(CITY, release)
    compile_index(CITY, source_root=release, output_root=release, eligible_ids=ids)
    web = project_serving(release_id, CITY, records, release, release)
    write_json(release / "projection" / "serving.json", web)
    write_json(release / "projection" / "attribution.json", {
        "openstreetmap": "https://www.openstreetmap.org/copyright",
        "places": {item["place_fid"]: item["inputs"] for item in intel},
    })
    artifacts = [{"path": path.relative_to(release).as_posix(), "sha256": digest(path)}
                 for path in sorted(release.rglob("*")) if path.is_file()]
    write_json(release / "manifest.json", {
        "release_id": release_id, "city": CITY, "built_at": built_at, "schema_version": 1,
        "eligible_ids": sorted(ids), "redirects": {}, "artifacts": artifacts,
        "inputs": [{"path": input_file.relative_to(source).as_posix(), "sha256": hashlib.sha256(input_bytes).hexdigest()}],
    })
    validate(release)
    final = output / "releases" / release_id
    final.parent.mkdir(parents=True, exist_ok=True)
    release.rename(final)
    publish(release_id, output)
    return release_id


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--format", choices=("json", "yaml"), default="json", help="Read destinations/pois.<format>")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    print(compile_bundle(args.source.resolve(), args.out.resolve(), input_format=args.format))
