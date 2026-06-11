"""Garmin — file-import adapter (FIT / Connect JSON / TCX).

Why no API sync: since March 2026 Garmin fronts its consumer endpoints
with Cloudflare TLS fingerprinting that blocks plain-Python HTTP (the
popular garth library was deprecated over it), and the official Health
API is business-partners-only. File import is the durable, ToS-clean
path — and the data is identical.

What to feed it (python3 -m whoops import --provider garmin --file X):
  *.fit       activity FIT ("Export Original" on connect.garmin.com) —
              1-second HR during activities; or wellness/monitoring FIT
              (watch's GARMIN/Monitor folder over USB, or the DI_CONNECT
              full-account export) — ~1-minute all-day HR
  *.zip       a zip containing FIT files (Export Original zips,
              DI_CONNECT/DI-Connect-Fitness-Uploaded-Files/UploadedFiles_*.zip)
  *.json      a saved dailyHeartRate response (connect.garmin.com -> open
              the day's HR page with browser DevTools -> copy the
              wellness-service/wellness/dailyHeartRate response; key
              "heartRateValues": [[epochMillis, bpm], ...]) — ~2-min HR
  *.tcx       TCX activity export (XML, per-trackpoint HR)
  directory   recursively imports all of the above

Full-history route: garmin.com/account/datamanagement/exportdata
("Export Your Data") emails a DI_CONNECT zip within ~48h.
"""

from __future__ import annotations

import io
import json
import struct
import zipfile
from datetime import datetime, timezone
from pathlib import Path

from ..config import tzinfo
from .base import HRProvider, bucket_minutes

FIT_EPOCH_OFFSET = 631065600  # 1989-12-31T00:00:00Z in unix seconds

# global message numbers / field ids we care about
MSG_RECORD = 20          # activity samples: 253=timestamp, 3=heart_rate
MSG_MONITORING = 55      # wellness: 253=timestamp, 26=timestamp_16, 27=heart_rate

INVALID = {1: 0xFF, 2: 0xFFFF, 4: 0xFFFFFFFF}


class GarminProvider(HRProvider):
    name = "garmin"

    def import_file(self, path: Path) -> dict[str, list[tuple[int, float]]]:
        tz = tzinfo(self.cfg)
        samples: list[tuple[float, float]] = []
        for kind, blob in _iter_blobs(path):
            if kind == "fit":
                samples.extend(parse_fit(blob))
            elif kind == "json":
                samples.extend(_parse_daily_hr_json(blob))
            elif kind == "tcx":
                samples.extend(_parse_tcx(blob))
        if not samples:
            raise SystemExit(f"no heart-rate samples found in {path}")
        from .google_health import _group_by_day

        return _group_by_day(bucket_minutes(samples), tz)


def _iter_blobs(path: Path):
    """Yield (kind, bytes) for every parseable file under path."""
    if path.is_dir():
        for f in sorted(path.rglob("*")):
            if f.is_file() and f.suffix.lower() in (".fit", ".zip", ".json", ".tcx"):
                yield from _iter_blobs(f)
        return
    suffix = path.suffix.lower()
    if suffix == ".zip":
        with zipfile.ZipFile(path) as z:
            for n in z.namelist():
                low = n.lower()
                if low.endswith(".fit"):
                    yield "fit", z.read(n)
                elif low.endswith(".zip"):  # DI_CONNECT nests zips
                    inner = zipfile.ZipFile(io.BytesIO(z.read(n)))
                    for m in inner.namelist():
                        if m.lower().endswith(".fit"):
                            yield "fit", inner.read(m)
    elif suffix == ".fit":
        yield "fit", path.read_bytes()
    elif suffix == ".json":
        yield "json", path.read_bytes()
    elif suffix == ".tcx":
        yield "tcx", path.read_bytes()


# -- FIT binary parser (stdlib-only, HR fields only) -------------------


def parse_fit(blob: bytes) -> list[tuple[float, float]]:
    """Extract (epoch_seconds_utc, bpm) from record + monitoring messages.

    Implements just enough of the FIT container: normal + compressed-
    timestamp record headers, definition messages (incl. developer
    fields), little/big endian, chained files.
    """
    out: list[tuple[float, float]] = []
    pos = 0
    n = len(blob)
    while pos + 12 <= n:
        hdr_size = blob[pos]
        if hdr_size < 12 or blob[pos + 8 : pos + 12] != b".FIT":
            break
        data_size = struct.unpack_from("<I", blob, pos + 4)[0]
        data_start = pos + hdr_size
        data_end = data_start + data_size
        if data_end > n:
            break
        _parse_fit_records(blob, data_start, data_end, out)
        pos = data_end + 2  # skip file CRC; loop handles chained files


    return out


def _parse_fit_records(blob: bytes, pos: int, end: int, out: list) -> None:
    defs: dict[int, dict] = {}
    last_ts: int | None = None

    while pos < end:
        hdr = blob[pos]
        pos += 1

        if hdr & 0x80:  # compressed timestamp data message
            local_id = (hdr >> 5) & 0x03
            offset = hdr & 0x1F
            d = defs.get(local_id)
            if d is None:
                return  # corrupt stream; bail on this file
            if last_ts is not None:
                ts = (last_ts & ~0x1F) | offset
                if ts < last_ts:  # 5-bit offset rolled over
                    ts += 0x20
                last_ts = ts
            pos, fields = _read_data(blob, pos, d, end)
            new_last, sample = _hr_from_fields(d["global"], fields, last_ts, last_ts)
            if new_last is not None:
                last_ts = new_last
            if sample:
                out.append(sample)
            continue

        if hdr & 0x40:  # definition message
            local_id = hdr & 0x0F
            has_dev = bool(hdr & 0x20)
            if pos + 5 > end:
                return
            arch = blob[pos + 1]
            fmt = ">" if arch == 1 else "<"
            global_num = struct.unpack_from(fmt + "H", blob, pos + 2)[0]
            n_fields = blob[pos + 4]
            pos += 5
            fields = []
            for _ in range(n_fields):
                if pos + 3 > end:
                    return
                fields.append((blob[pos], blob[pos + 1], blob[pos + 2]))
                pos += 3
            dev_bytes = 0
            if has_dev:
                if pos >= end:
                    return
                n_dev = blob[pos]
                if pos + 1 + n_dev * 3 > end:  # truncated dev-field defs
                    return
                pos += 1
                # each dev field def is (field_num, size, dev_data_index);
                # we only need the sizes to know how many bytes to skip in
                # the data message body.
                dev_defs = [
                    (blob[pos + i * 3], blob[pos + i * 3 + 1], blob[pos + i * 3 + 2])
                    for i in range(n_dev)
                ]
                pos += n_dev * 3
                dev_bytes = sum(s for _, s, _ in dev_defs)
            defs[local_id] = {
                "global": global_num,
                "fmt": fmt,
                "fields": fields,
                "dev_bytes": dev_bytes,
            }
            continue

        # normal data message
        local_id = hdr & 0x0F
        d = defs.get(local_id)
        if d is None:
            return
        pos, fields = _read_data(blob, pos, d, end)
        new_last, sample = _hr_from_fields(d["global"], fields, None, last_ts)
        if new_last is not None:
            last_ts = new_last
        if sample:
            out.append(sample)


def _read_data(blob: bytes, pos: int, d: dict, end: int) -> tuple[int, dict[int, int]]:
    """Read one data message, return (new_pos, {field_num: int_value})."""
    fmt = d["fmt"]
    msg_len = sum(size for _, size, _ in d["fields"]) + d["dev_bytes"]
    if pos + msg_len > end:  # truncated final message — stop cleanly
        return end, {}
    values: dict[int, int] = {}
    for field_num, size, _base in d["fields"]:
        raw = blob[pos : pos + size]
        pos += size
        if field_num in (253, 26, 27, 3) and size in (1, 2, 4):
            code = {1: "B", 2: "H", 4: "I"}[size]
            try:
                v = struct.unpack(fmt + code, raw)[0]
            except struct.error:
                continue
            if v != INVALID[size]:
                values[field_num] = v
    pos += d["dev_bytes"]
    return pos, values


def _hr_from_fields(
    global_num: int, fields: dict[int, int], ts_compressed, last_ts
):
    """Return (new_last_timestamp, (epoch_sec, bpm)|None) for one message."""
    ts = fields.get(253)
    if ts is None:
        ts = ts_compressed
    new_last = fields.get(253, None)

    if global_num == MSG_RECORD:
        hr = fields.get(3)
        if ts is not None and hr is not None and 25 <= hr <= 250:
            return new_last, (ts + FIT_EPOCH_OFFSET, float(hr))
        return new_last, None

    if global_num == MSG_MONITORING:
        hr = fields.get(27)
        t16 = fields.get(26)
        if ts is None and t16 is not None and last_ts is not None:
            ts = last_ts + ((t16 - (last_ts & 0xFFFF)) & 0xFFFF)
            # advance the base so the next timestamp_16 is relative to THIS
            # message, not the last full (field-253) timestamp
            new_last = ts
        if ts is not None and hr is not None and 25 <= hr <= 250:
            return new_last, (ts + FIT_EPOCH_OFFSET, float(hr))
        return new_last, None

    return new_last, None


# -- Garmin Connect dailyHeartRate JSON --------------------------------


def _parse_daily_hr_json(blob: bytes) -> list[tuple[float, float]]:
    data = json.loads(blob)
    if isinstance(data, list):  # maybe a list of day responses
        days = data
    else:
        days = [data]
    out: list[tuple[float, float]] = []
    for d in days:
        for pair in d.get("heartRateValues") or []:
            if isinstance(pair, list) and len(pair) >= 2 and pair[1]:
                out.append((pair[0] / 1000.0, float(pair[1])))
    return out


# -- TCX ----------------------------------------------------------------


def _parse_tcx(blob: bytes) -> list[tuple[float, float]]:
    import xml.etree.ElementTree as ET

    out: list[tuple[float, float]] = []
    ns = "{http://www.garmin.com/xmlschemas/TrainingCenterDatabase/v2}"
    root = ET.fromstring(blob)
    for tp in root.iter(f"{ns}Trackpoint"):
        t = tp.find(f"{ns}Time")
        hr = tp.find(f"{ns}HeartRateBpm/{ns}Value")
        if t is None or hr is None or not t.text or not hr.text:
            continue
        try:
            dt = datetime.fromisoformat(t.text.replace("Z", "+00:00"))
            out.append((dt.timestamp(), float(hr.text)))
        except ValueError:
            continue
    return out
