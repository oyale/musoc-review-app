"""Validate the editorial dataset offline. Errors block export."""

import json
import math
import re
import sys
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

FILES = {
    "films": "film",
    "activities": "activity",
    "people": "people",
    "venues": "venue",
    "screenings": "screening",
}
EDITION = {
    "id": "musoc-15",
    "name": "XV MUSOC",
    "year": 2027,
    "startDate": "2027-01-15",
    "endDate": "2027-01-29",
}
# Whitelist also defines the record fields available for export.
FIELDS = {
    "films": "id title originalTitle directors countries year durationMinutes sections synopsis synopsisSource pageUrl imageUrl trailerUrl tmdbUrl originalLanguage originalLanguageSource screeningLanguage screeningVersion",
    "activities": "id title category description personIds pageUrl imageUrl filmIds",
    "people": "id name identityPending role bio imageUrl pageUrl",
    "venues": "id name locality pageUrl",
    "screenings": "candidateId date time venueId venue locality title filmIds activityIds eventLabels accessType priceAmount priceCurrency durationMinutes accessNotes screeningLanguage screeningVersion",
}
REFS = {"filmIds": "films", "activityIds": "activities", "personIds": "people"}
ARRAYS = {*REFS, "eventLabels", "directors", "countries", "sections"}
REQUIRED = {"id", "candidateId", "name", "venueId", "venue", "locality", "date", "time"}
STATUSES = ("reviewed", "autoverified", "needs-review")
MUSOC_IMAGE_HOSTS = frozenset({"musocasturies.org", "www.musocasturies.org"})
EXTERNAL_IMAGE_ISSUE = "image-hosted-externally"


def load(root=Path("build")):
    data = {}
    for key, stem in FILES.items():
        path = root / f"{stem}-candidates.json"
        doc = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(doc, dict) or doc.get("schemaVersion") != 1:
            raise ValueError(f"{path}: schemaVersion")
        data[key] = doc.get(key)
    return data


def url(value):
    try:
        parts = urlsplit(value)
        return bool(
            parts.scheme in ("https", "http")
            and parts.hostname
            and not parts.username
            and not parts.password
            and parts.port != 0
            and all(
                re.fullmatch(r"(?!-)[^\W_][\w-]*", label) and not label.endswith("-")
                for label in parts.hostname.split(".")
            )
            and not re.search(r'[\s\\<>"]', value)
        )
    except ValueError:
        return False


def is_musoc_image(value):
    if not value:
        return False
    try:
        return (urlsplit(value).hostname or "").lower() in MUSOC_IMAGE_HOSTS
    except ValueError:
        return False


def is_external_image(value):
    return bool(value) and not is_musoc_image(value)


def strings(value):
    return isinstance(value, list) and all(isinstance(s, str) and s.strip() for s in value)


def valid_field(key, value, group):
    if key in ARRAYS:
        return strings(value) and len(value) == len(set(value))
    if key == "identityPending":
        return type(value) is bool
    if key in REQUIRED or (key == "title" and group != "screenings"):
        return isinstance(value, str) and value.strip()
    if value is None:
        return True
    if key in ("year", "durationMinutes"):
        return type(value) is int and value > 0
    if key == "priceAmount":
        return type(value) in (float, int) and 0 < value < math.inf
    return isinstance(value, str) and (not key.endswith("Url") or not value or url(value))


def valid_schedule(record):
    stamp = f"{record.get('date')} {record.get('time')}"
    try:
        parsed = datetime.strptime(stamp, "%Y-%m-%d %H:%M")
    except ValueError:
        return False
    return (
        parsed.strftime("%Y-%m-%d %H:%M") == stamp
        and EDITION["startDate"] <= record["date"] <= EDITION["endDate"]
    )


def validate(data):
    errors, warnings = [], []
    index = {k: {} for k in FILES}
    slots = set()
    for group in FILES:
        rows = data.get(group)
        if not isinstance(rows, list) or not rows:
            errors.append(f"{group}: colección vacía o inválida")
            continue
        for n, item in enumerate(rows):
            r = item.get("record") if isinstance(item, dict) else None
            if not isinstance(r, dict):
                errors.append(f"{group}[{n}]: record")
                continue
            sid = r.get("candidateId" if group == "screenings" else "id")
            if not isinstance(sid, str) or not re.fullmatch("[a-z0-9]+(-[a-z0-9]+)*", sid):
                errors.append(f"{group}[{n}]: ID inválido")
                continue
            if sid in index[group]:
                errors.append(f"{group}/{sid}: ID duplicado")
            index[group][sid] = r
            label = f"{group}/{sid}"
            if item.get("reviewStatus") not in STATUSES:
                errors.append(f"{label}: reviewStatus")
            sources = item.get("sourceUrls")
            if not strings(sources) or not sources or not all(map(url, sources)):
                errors.append(f"{label}: sourceUrls")
            if "unconfirmedFields" in item:
                fields = item["unconfirmedFields"]
                if group != "films" or not strings(fields) or set(fields) - {"year", "durationMinutes"}:
                    errors.append(f"{label}: unconfirmedFields")
                elif fields:
                    warnings.append(f"{label}: sin confirmar {fields}")
            if not strings(item.get("issues")):
                errors.append(f"{label}: issues")
            elif item["issues"] or item.get("reviewStatus") == "needs-review":
                warnings.append(f"{label}: {item.get('reviewStatus')} {item['issues']}")
            bad = [k for k in FIELDS[group].split() if k not in r or not valid_field(k, r[k], group)]
            if bad:
                errors.append(f"{label}: {', '.join(bad)}")
                continue
            if group in {"films", "people"} and strings(item.get("issues")):
                external_image = is_external_image(r.get("imageUrl"))
                has_issue = EXTERNAL_IMAGE_ISSUE in item["issues"]
                if external_image and not has_issue:
                    errors.append(f"{label}: falta {EXTERNAL_IMAGE_ISSUE} para imagen externa")
                elif not external_image and has_issue:
                    errors.append(f"{label}: {EXTERNAL_IMAGE_ISSUE} sin imagen externa")
            for key in ("imageUrl", "trailerUrl", "tmdbUrl", "bio"):
                if key in r and not r[key]:
                    warnings.append(f"{label}: falta {key}")
            if group == "activities" and item.get("sourceSchedule") is not None:
                schedule = item["sourceSchedule"]
                if not isinstance(schedule, dict) or not valid_schedule(schedule):
                    errors.append(f"{label}: sourceSchedule")
            if group != "screenings":
                continue
            if not valid_schedule(r):
                errors.append(f"{label}: fecha u hora")
            if not (r["filmIds"] or r["activityIds"] or (r["title"] or "").strip()):
                errors.append(f"{label}: sin contenido")
            slot = (r["date"], r["time"], r["venueId"])
            if slot in slots:
                errors.append(f"{label}: posible pase duplicado {slot}")
            slots.add(slot)
            access = r["accessType"]
            if access == "paid":
                valid = r["priceAmount"] is not None and r["priceCurrency"] == "EUR"
            else:
                valid = (
                    access in ("free-capacity", "free-reservation", "restricted", "unknown", None)
                    and r["priceAmount"] is None
                    and r["priceCurrency"] is None
                )
            if not valid:
                errors.append(f"{label}: acceso, precio o moneda")
            if access in ("unknown", None) and item.get("reviewStatus") != "needs-review":
                errors.append(f"{label}: acceso pendiente sin marcar")
            venue = index["venues"].get(r["venueId"], {})
            if (r["venue"], r["locality"]) != (venue.get("name"), venue.get("locality")):
                errors.append(f"{label}: venueId, sede o localidad")
    for group, records in index.items():
        for sid, r in records.items():
            for field, target in REFS.items():
                if strings(r.get(field)):
                    for ref in r[field]:
                        if ref not in index[target]:
                            errors.append(f"{group}/{sid}: {field} -> {ref}")
    return errors, warnings


if __name__ == "__main__":
    try:
        data = load()
        errors, warnings = validate(data)
    except (OSError, ValueError) as exc:
        sys.exit(str(exc))
    for warning in warnings:
        print("AVISO", warning)
    for error in errors:
        print("ERROR", error)
    print({k: len(v) for k, v in data.items() if isinstance(v, list)})
    print(f"{len(errors)} errores, {len(warnings)} avisos")
    sys.exit(bool(errors))
