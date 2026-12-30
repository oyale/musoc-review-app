"""Import/export exchange formats: JSON backup and ODS workbook."""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone

from ods import build_ods, parse_ods_bytes
from storage import (
    AUX_FILES,
    DEFAULT_ID_FIELDS,
    ENTITY_ORDER,
    StorageError,
    collection_key,
    entity_id,
    normalize_collection_doc,
    utc_timestamp,
    validate_items,
)

BACKUP_FORMAT = "musoc-review-backup"
ODS_FORMAT = "musoc-review-ods"
BACKUP_VERSION = 1
ODS_VERSION = 1


def utc_now():
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def schema_by_entity(schema):
    return {entity["id"]: entity for entity in schema.get("entities", [])}


def id_fields_from_schema(schema):
    return {
        entity["id"]: entity.get("idField", "id")
        for entity in schema.get("entities", [])
    }


def build_json_backup(store, schema_version=1):
    collections = store.get_collections()
    return {
        "format": BACKUP_FORMAT,
        "version": BACKUP_VERSION,
        "exportedAt": utc_now(),
        "application": "MUSOC 2027 · Revisión de datos",
        "collections": {entity_type: collections[entity_type] for entity_type in ENTITY_ORDER},
        "filmReview": store.get_aux("filmReview"),
        "sourceInventory": store.get_aux("sourceInventory"),
    }


def parse_json_backup(raw):
    if isinstance(raw, (bytes, bytearray)):
        try:
            payload = json.loads(bytes(raw).decode("utf-8-sig"))
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise StorageError(f"JSON no válido: {error}") from error
    else:
        payload = raw
    if not isinstance(payload, dict):
        raise StorageError("El respaldo JSON debe ser un objeto")

    aux_updates = {}
    if "collections" in payload and isinstance(payload.get("collections"), dict):
        source = payload["collections"]
        if payload.get("format") not in (None, BACKUP_FORMAT):
            raise StorageError("El archivo JSON no tiene el formato de respaldo esperado")
    elif "entities" in payload and isinstance(payload.get("entities"), dict):
        source = {}
        for entity_type in ENTITY_ORDER:
            if entity_type in payload["entities"]:
                source[entity_type] = {
                    "schemaVersion": payload.get("schemaVersion", 1),
                    collection_key(entity_type): payload["entities"][entity_type],
                }
        if isinstance(payload.get("filmReview"), list):
            aux_updates["filmReview"] = {"schemaVersion": 1, "films": payload["filmReview"]}
    else:
        source = payload

    collections = {}
    for entity_type in ENTITY_ORDER:
        if entity_type not in source:
            raise StorageError(f"El respaldo no incluye la colección '{entity_type}'")
        value = source[entity_type]
        # Keep the original document when possible so storage preserves metadata.
        if isinstance(value, list):
            collections[entity_type] = {"schemaVersion": 1, collection_key(entity_type): value}
        elif isinstance(value, dict):
            collections[entity_type] = value
        else:
            raise StorageError(f"{entity_type}: formato de colección no válido")

    for name in AUX_FILES:
        if name in payload:
            value = payload[name]
            if name == "filmReview" and isinstance(value, list):
                value = {"schemaVersion": 1, "films": value}
            if value is not None and not isinstance(value, dict):
                raise StorageError(f"{name}: el documento auxiliar debe ser un objeto o null")
            aux_updates[name] = value
    return collections, aux_updates


def _json_cell(value):
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    return value


def _label_for_meta(key, schema_entity):
    if key == "reviewStatus":
        return "Estado de revisión"
    if key == "issues":
        return "Incidencias"
    for field in schema_entity.get("metaFields", []):
        if field.get("key") == key:
            return field.get("label") or key
    return key


def build_ods_workbook(store, schema):
    schema_entities = schema_by_entity(schema)
    collections = store.get_collections()
    sheets = []
    info_rows = [
        ["format", ODS_FORMAT],
        ["version", ODS_VERSION],
        ["exportedAt", utc_now()],
    ]
    for entity_type in ENTITY_ORDER:
        schema_entity = schema_entities.get(entity_type, {})
        document = collections[entity_type]
        items = document.get(collection_key(entity_type), [])
        metadata = {
            key: value for key, value in document.items() if key != collection_key(entity_type)
        }
        for key, value in metadata.items():
            info_rows.append([f"{entity_type}.{key}", _json_cell(value)])

        fields = schema_entity.get("fields", [])
        field_by_key = {field["key"]: field for field in fields}
        record_keys = [field["key"] for field in fields]
        seen_record_keys = set(record_keys)
        for item in items:
            record = item.get("record") or {}
            for key in record:
                if key not in seen_record_keys:
                    seen_record_keys.add(key)
                    record_keys.append(key)
        record_keys.sort(key=lambda key: (0, [f["key"] for f in fields].index(key)) if key in field_by_key else (1, key))

        meta_fields = schema_entity.get("metaFields", [])
        envelope_keys = [field["key"] for field in meta_fields]
        seen_envelope = set(envelope_keys)
        for item in items:
            for key in item:
                if key in {"record", "reviewStatus", "issues"} or key in seen_envelope:
                    continue
                seen_envelope.add(key)
                envelope_keys.append(key)

        columns = []
        for key in record_keys:
            field = field_by_key.get(key, {})
            columns.append(("record", key, field.get("label") or key))
        columns.append(("reviewStatus", "reviewStatus", "Estado de revisión"))
        columns.append(("issues", "issues", "Incidencias"))
        for key in envelope_keys:
            columns.append(("envelope", key, _label_for_meta(key, schema_entity)))

        label_row = [label for _, _, label in columns]
        key_row = []
        for kind, key, _ in columns:
            if kind == "record":
                key_row.append(f"record.{key}")
            elif kind == "reviewStatus":
                key_row.append("_reviewStatus")
            elif kind == "issues":
                key_row.append("_issues")
            else:
                key_row.append(f"envelope.{key}")

        rows = [label_row, key_row]
        for item in items:
            record = item.get("record") or {}
            row = []
            for kind, key, _ in columns:
                if kind == "record":
                    row.append(_json_cell(record.get(key)))
                elif kind == "reviewStatus":
                    row.append(item.get("reviewStatus", "needs-review"))
                elif kind == "issues":
                    row.append(json.dumps(item.get("issues", []), ensure_ascii=False))
                else:
                    row.append(_json_cell(item.get(key)))
            rows.append(row)
        sheets.append({
            "name": entity_type,
            "rows": rows,
            "styles": {0: "HeaderLabel", 1: "HeaderKey"},
        })
    sheets.append({"name": "_info", "rows": info_rows})
    return build_ods(sheets)


def _maybe_json(value):
    if isinstance(value, str):
        stripped = value.strip()
        if stripped.startswith(("[", "{")):
            try:
                return json.loads(stripped)
            except json.JSONDecodeError:
                return value
    return value


def _split_text_list(value):
    return [part.strip() for part in re.split(r"\s*·\s*|\n", value) if part.strip()]


def _coerce_issues(value, context):
    if value is None or value == "":
        return []
    if isinstance(value, list):
        return [str(entry).strip() for entry in value if str(entry).strip()]
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return []
        if text.startswith("["):
            try:
                parsed = json.loads(text)
            except json.JSONDecodeError as error:
                raise ValueError(f"{context}: _issues no es JSON válido") from error
            if not isinstance(parsed, list):
                raise ValueError(f"{context}: _issues debe ser una lista")
            return [str(entry).strip() for entry in parsed if str(entry).strip()]
        return [part.strip() for part in re.split(r"\s*[·,]\s*|\n", text) if part.strip()]
    raise ValueError(f"{context}: _issues debe ser una lista")


def _coerce_record_value(field, value, context):
    if field is None:
        return value
    kind = field.get("type")
    if kind in {"array", "relations"}:
        if value is None:
            return []
        if isinstance(value, list):
            if kind == "relations":
                return [str(entry).strip() for entry in value if entry is not None and str(entry).strip()]
            return value
        if isinstance(value, str):
            text = value.strip()
            if not text:
                return []
            if text.startswith("["):
                parsed = _maybe_json(text)
                if isinstance(parsed, list):
                    if kind == "relations":
                        return [str(entry).strip() for entry in parsed if entry is not None and str(entry).strip()]
                    return parsed
                raise ValueError(f"{context}: {field['key']} no es una lista JSON válida")
            return _split_text_list(text)
        return [str(value).strip()] if str(value).strip() else []
    if kind == "object":
        if value is None or value == "":
            return None
        if isinstance(value, dict):
            return value
        if isinstance(value, str):
            text = value.strip()
            if not text:
                return None
            if text.startswith("{"):
                parsed = _maybe_json(text)
                if isinstance(parsed, dict):
                    return parsed
                raise ValueError(f"{context}: {field['key']} no es un objeto JSON válido")
        raise ValueError(f"{context}: {field['key']} debe ser un objeto JSON")
    if kind in {"integer", "number"}:
        if value is None or value == "":
            return None
        if isinstance(value, bool):
            raise ValueError(f"{context}: {field['key']} debe ser numérico")
        if isinstance(value, str):
            text = value.strip()
            if not text:
                return None
            try:
                if kind == "integer":
                    return int(text)
                number = float(text.replace(",", "."))
                return number
            except ValueError as error:
                raise ValueError(f"{context}: {field['key']} debe ser numérico") from error
        if isinstance(value, float):
            if kind == "integer":
                if not value.is_integer():
                    raise ValueError(f"{context}: {field['key']} debe ser entero")
                return int(value)
            return value
        if isinstance(value, int):
            return value if kind == "integer" else float(value)
        raise ValueError(f"{context}: {field['key']} debe ser numérico")
    if kind == "boolean":
        if isinstance(value, bool):
            return value
        if value is None or value == "":
            return None
        if isinstance(value, (int, float)) and value in (0, 1):
            return bool(value)
        if isinstance(value, str):
            lowered = value.strip().lower()
            if lowered in {"true", "1", "sí", "si", "verdadero", "yes"}:
                return True
            if lowered in {"false", "0", "no", "falso"}:
                return False
        raise ValueError(f"{context}: {field['key']} debe ser booleano")
    # Text-like fields: keep strings untouched and convert unexpected scalar cells.
    if value is None or isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _parse_info_sheet(rows):
    info = {}
    for row in rows:
        if not row:
            continue
        key = row[0]
        if key is None:
            continue
        key = str(key).strip()
        if not key:
            continue
        value = row[1] if len(row) > 1 else None
        info[key] = _maybe_json(value)
    return info


def _parse_entity_sheet(entity_type, rows, schema_entity, id_field, allowed_statuses=None):
    fields = {field["key"]: field for field in schema_entity.get("fields", [])}
    allowed_statuses = allowed_statuses or {"needs-review", "autoverified", "reviewed"}
    header_index = None
    key_columns = None
    for index, row in enumerate(rows[:10]):
        normalized = ["" if value is None else str(value).strip() for value in row]
        if "_reviewStatus" in normalized:
            header_index = index
            key_columns = normalized
            break
    if header_index is None:
        raise StorageError(f"{entity_type}: no se encuentra la fila de claves (_reviewStatus)")

    columns = []
    seen = set()
    for column_index, key in enumerate(key_columns):
        if not key:
            continue
        if key in seen:
            raise StorageError(f"{entity_type}: columna duplicada '{key}'")
        seen.add(key)
        if key == "_reviewStatus":
            columns.append((column_index, "reviewStatus", "reviewStatus"))
        elif key == "_issues":
            columns.append((column_index, "issues", "issues"))
        elif key.startswith("record."):
            columns.append((column_index, "record", key[len("record."):]))
        elif key.startswith("envelope."):
            columns.append((column_index, "envelope", key[len("envelope."):]))
        else:
            raise StorageError(f"{entity_type}: columna desconocida '{key}'")
    if not any(kind == "record" and name == id_field for _, kind, name in columns):
        raise StorageError(f"{entity_type}: falta la columna record.{id_field}")

    items = []
    for offset, row in enumerate(rows[header_index + 1:]):
        if not row or all(value is None or (isinstance(value, str) and not value.strip()) for value in row):
            continue
        spreadsheet_row = header_index + offset + 2
        context = f"{entity_type} (fila {spreadsheet_row})"
        record = {}
        extra = {}
        status_value = None
        issues_value = None
        for column_index, kind, name in columns:
            value = row[column_index] if column_index < len(row) else None
            if kind == "record":
                try:
                    coerced = _coerce_record_value(fields.get(name), value, context)
                except ValueError as error:
                    raise StorageError(str(error)) from error
                record[name] = coerced
            elif kind == "reviewStatus":
                status_value = value
            elif kind == "issues":
                issues_value = value
            else:
                extra[name] = _maybe_json(value)
        identifier = record.get(id_field)
        if not isinstance(identifier, str) or not identifier.strip():
            raise StorageError(f"{context}: falta un ID en record.{id_field}")
        context = f"{entity_type}/{identifier}"
        status = "needs-review" if status_value in (None, "") else str(status_value).strip()
        if status not in allowed_statuses:
            raise StorageError(f"{context}: estado de revisión no válido '{status}'")
        try:
            issues = _coerce_issues(issues_value, context)
        except ValueError as error:
            raise StorageError(str(error)) from error
        item = {
            "record": record,
            "reviewStatus": status,
            "issues": issues,
        }
        for key, value in extra.items():
            # Empty spreadsheet cells represent absent optional metadata; omitting
            # them preserves the original shape (e.g. unconfirmedFields unset).
            if key not in {"reviewStatus", "issues"} and value is not None and value != "":
                item[key] = value
        items.append(item)
    try:
        validate_items(entity_type, items, {entity_type: id_field})
    except StorageError as error:
        raise StorageError(str(error)) from error
    return items


def parse_ods_import(raw, schema):
    try:
        sheets = parse_ods_bytes(raw)
    except ValueError as error:
        raise StorageError(str(error)) from error
    sheet_map = {name: rows for name, rows in sheets}
    info = _parse_info_sheet(sheet_map.get("_info", []))
    if "format" in info and info.get("format") != ODS_FORMAT:
        raise StorageError("El ODS no tiene el formato de exportación esperado")
    schema_entities = schema_by_entity(schema)
    id_fields = id_fields_from_schema(schema)
    allowed_statuses = {status["id"] for status in schema.get("statuses", [])}
    collections = {}
    for entity_type in ENTITY_ORDER:
        if entity_type not in sheet_map:
            raise StorageError(f"El ODS no incluye la hoja '{entity_type}'")
        schema_entity = schema_entities.get(entity_type, {})
        id_field = id_fields.get(entity_type, DEFAULT_ID_FIELDS[entity_type])
        items = _parse_entity_sheet(
            entity_type, sheet_map[entity_type], schema_entity, id_field, allowed_statuses
        )
        metadata = {"schemaVersion": 1}
        prefix = f"{entity_type}."
        for key, value in info.items():
            if key.startswith(prefix):
                metadata[key[len(prefix):]] = value
        if metadata.get("schemaVersion") != 1:
            metadata["schemaVersion"] = 1
        document = dict(metadata)
        document[collection_key(entity_type)] = items
        # Validate through the same normalizer used by storage.
        normalize_collection_doc(entity_type, document, id_fields)
        collections[entity_type] = document
    return collections, {}


def timestamped_filename(prefix, extension):
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    return f"{prefix}-{stamp}.{extension}"
