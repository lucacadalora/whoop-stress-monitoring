"""Apple Watch / Apple Health — file-import adapter.

There is no Apple cloud API for Health data; everything goes through the
iPhone. Two supported inputs (python3 -m whoops import --provider
apple_health --file X):

  export.zip / export.xml
      Health app -> profile picture -> "Export All Health Data".
      Contains every raw HR sample ever recorded (~1-7 min apart at
      rest, ~5 s during workouts). Files run 200 MB-1.5 GB — parsed
      with a streaming parser, constant memory. The broken DOCTYPE
      Apple ships is skipped automatically.

  *.json (Health Auto Export app)
      App Store: "Health Auto Export - JSON+CSV". Create an automation
      (REST API or file export) with metric heart_rate, time grouping
      "Minutes". This adapter reads its JSON payloads
      ({"data": {"metrics": [{"name": "heart_rate", "data": [...]}]}}).
      For a continuous pipeline, point the app's REST automation at your
      own endpoint and drop the payloads in a folder; import the folder.

A directory is imported recursively (.xml/.zip/.json).
"""

from __future__ import annotations

import io
import json
import xml.etree.ElementTree as ET
import zipfile
from datetime import datetime
from pathlib import Path

from ..config import tzinfo
from .base import HRProvider, bucket_minutes

HR_TYPE = "HKQuantityTypeIdentifierHeartRate"
APPLE_DT = "%Y-%m-%d %H:%M:%S %z"  # "2026-06-10 14:03:22 +0700" — not ISO


class AppleHealthProvider(HRProvider):
    name = "apple_health"

    def import_file(self, path: Path) -> dict[str, list[tuple[int, float]]]:
        tz = tzinfo(self.cfg)
        samples: list[tuple[float, float]] = []

        if path.is_dir():
            for f in sorted(path.rglob("*")):
                if f.suffix.lower() in (".xml", ".zip", ".json"):
                    samples.extend(self._parse_one(f))
        else:
            samples.extend(self._parse_one(path))

        if not samples:
            raise SystemExit(f"no heart-rate samples found in {path}")
        from .google_health import _group_by_day

        return _group_by_day(bucket_minutes(samples), tz)

    def _parse_one(self, path: Path) -> list[tuple[float, float]]:
        suffix = path.suffix.lower()
        if suffix == ".zip":
            out: list[tuple[float, float]] = []
            with zipfile.ZipFile(path) as z:
                for n in z.namelist():
                    if n.endswith("export.xml"):
                        with z.open(n) as fh:
                            out.extend(_parse_export_xml(fh))
            return out
        if suffix == ".xml":
            with path.open("rb") as fh:
                return _parse_export_xml(fh)
        if suffix == ".json":
            return _parse_auto_export_json(path.read_text())
        return []


class _SkipDoctype(io.RawIOBase):
    """Wrap a binary stream, dropping everything before <HealthData.

    Apple's export.xml ships a malformed inline DTD that can crash expat;
    the document proper starts at the <HealthData> root.
    """

    MARKER = b"<HealthData"

    def __init__(self, fh):
        self.fh = fh
        self.started = False
        self.tail = b""

    def readable(self) -> bool:
        return True

    def readinto(self, b) -> int:
        if not self.started:
            buf = self.tail
            while True:
                chunk = self.fh.read(1 << 16)
                if not chunk:
                    return 0
                buf += chunk
                i = buf.find(self.MARKER)
                if i >= 0:
                    self.tail = buf[i:]
                    self.started = True
                    break
                self.tail = buf[-len(self.MARKER):]
                buf = self.tail
        if self.tail:
            n = min(len(b), len(self.tail))
            b[:n] = self.tail[:n]
            self.tail = self.tail[n:]
            return n
        data = self.fh.read(len(b))
        n = len(data)
        b[:n] = data
        return n


def _parse_export_xml(fh) -> list[tuple[float, float]]:
    out: list[tuple[float, float]] = []
    stream = io.BufferedReader(_SkipDoctype(fh), buffer_size=1 << 20)
    for _, elem in ET.iterparse(stream, events=("end",)):
        if elem.tag == "Record":
            if elem.get("type") == HR_TYPE:
                start = elem.get("startDate")
                value = elem.get("value")
                if start and value:
                    try:
                        dt = datetime.strptime(start, APPLE_DT)
                        out.append((dt.timestamp(), float(value)))
                    except ValueError:
                        pass
            elem.clear()  # constant memory on GB-scale exports
    return out


def _parse_auto_export_json(text: str) -> list[tuple[float, float]]:
    doc = json.loads(text)
    metrics = (doc.get("data") or {}).get("metrics") or doc.get("metrics") or []
    out: list[tuple[float, float]] = []
    for metric in metrics:
        if "heart_rate" not in (metric.get("name") or ""):
            continue
        for point in metric.get("data", []):
            dt = _parse_hae_date(point.get("date", ""))
            if dt is None:
                continue
            # keys vary by version: Avg/avg/qty — match case-insensitively
            low = {k.lower(): v for k, v in point.items()}
            bpm = low.get("avg", low.get("qty", low.get("max", low.get("min"))))
            if bpm is not None:
                out.append((dt.timestamp(), float(bpm)))
    return out


def _parse_hae_date(raw: str) -> datetime | None:
    for fmt in (APPLE_DT, "%Y-%m-%dT%H:%M:%S%z"):
        try:
            return datetime.strptime(raw, fmt)
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(raw)
    except ValueError:
        return None
