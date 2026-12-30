"""SQLite persistence for the MUSOC review application."""
from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

ENTITY_FILES = {
    "screenings": ("screening-candidates.json", "screenings"),
    "films": ("film-candidates.json", "films"),
    "activities": ("activity-candidates.json", "activities"),
    "people": ("people-candidates.json", "people"),
    "venues": ("venue-candidates.json", "venues"),
}
ENTITY_ORDER = ("films", "activities", "people", "venues", "screenings")
AUX_FILES = {
    "filmReview": "film-review.json",
    "sourceInventory": "source-inventory.json",
}
DEFAULT_ID_FIELDS = {
    "films": "id",
    "activities": "id",
    "people": "id",
    "venues": "id",
    "screenings": "candidateId",
}


class StorageError(ValueError):
    """Raised when stored or imported data does not have the expected shape."""


def utc_timestamp():
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def load_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def collection_key(entity_type):
    return ENTITY_FILES[entity_type][1]


def entity_id(item, entity_type, id_fields=None):
    fields = id_fields or DEFAULT_ID_FIELDS
    record = item.get("record") if isinstance(item, dict) else None
    if not isinstance(record, dict):
        raise StorageError(f"{entity_type}: cada registro necesita un objeto record")
    identifier = record.get(fields.get(entity_type, "id"))
    if not isinstance(identifier, str) or not identifier.strip():
        raise StorageError(f"{entity_type}: falta un ID válido")
    return identifier


def validate_items(entity_type, items, id_fields=None):
    if not isinstance(items, list):
        raise StorageError(f"{entity_type}: la colección debe ser una lista")
    seen = set()
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            raise StorageError(f"{entity_type}[{index}]: el registro debe ser un objeto")
        identifier = entity_id(item, entity_type, id_fields)
        if identifier in seen:
            raise StorageError(f"{entity_type}/{identifier}: ID duplicado")
        seen.add(identifier)
        if not isinstance(item.get("record"), dict):
            raise StorageError(f"{entity_type}/{identifier}: falta record")
        if "issues" in item and not isinstance(item["issues"], list):
            raise StorageError(f"{entity_type}/{identifier}: issues debe ser una lista")


def normalize_collection_doc(entity_type, doc, id_fields=None):
    """Return (metadata, items) from a candidate document or bare item list."""
    collection = collection_key(entity_type)
    if isinstance(doc, list):
        metadata = {"schemaVersion": 1}
        items = doc
    elif isinstance(doc, dict):
        if collection in doc:
            items = doc.get(collection)
            metadata = {key: value for key, value in doc.items() if key != collection}
        elif isinstance(doc.get("items"), list):
            items = doc.get("items")
            metadata = {key: value for key, value in doc.items() if key not in {"items", collection}}
        else:
            raise StorageError(f"{entity_type}: el documento no contiene la colección '{collection}'")
        metadata.setdefault("schemaVersion", 1)
    else:
        raise StorageError(f"{entity_type}: formato de colección no válido")
    validate_items(entity_type, items, id_fields)
    if metadata.get("schemaVersion") != 1:
        raise StorageError(f"{entity_type}: schemaVersion debe ser 1")
    return metadata, items


class ReviewStore:
    def __init__(self, db_path, seed_dir=None, id_fields=None):
        self.db_path = Path(db_path)
        self.seed_dir = Path(seed_dir) if seed_dir else None
        self.id_fields = dict(DEFAULT_ID_FIELDS, **(id_fields or {}))
        self._lock = threading.RLock()
        self._initialize()

    def _connect(self):
        connection = sqlite3.connect(self.db_path, timeout=30)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    def _initialize(self):
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as connection:
            connection.execute("PRAGMA journal_mode = WAL")
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS collections (
                    entity_type TEXT PRIMARY KEY,
                    metadata TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS entities (
                    entity_type TEXT NOT NULL REFERENCES collections(entity_type) ON DELETE CASCADE,
                    entity_id TEXT NOT NULL,
                    position INTEGER NOT NULL,
                    payload TEXT NOT NULL,
                    PRIMARY KEY (entity_type, entity_id),
                    UNIQUE (entity_type, position)
                );
                CREATE TABLE IF NOT EXISTS aux (
                    name TEXT PRIMARY KEY,
                    payload TEXT NOT NULL
                );
                """
            )
            connection.commit()
        with self._lock:
            with closing(self._connect()) as connection:
                count = connection.execute("SELECT COUNT(*) FROM collections").fetchone()[0]
                if count == 0:
                    self._seed(connection)

    def _seed(self, connection):
        seeded = 0
        if self.seed_dir and self.seed_dir.is_dir():
            for entity_type in ENTITY_ORDER:
                filename, _ = ENTITY_FILES[entity_type]
                path = self.seed_dir / filename
                if not path.exists():
                    continue
                metadata, items = normalize_collection_doc(entity_type, load_json(path), self.id_fields)
                self._write_collection(connection, entity_type, metadata, items)
                seeded += 1
            for name, filename in AUX_FILES.items():
                path = self.seed_dir / filename
                if path.exists():
                    connection.execute(
                        "INSERT OR REPLACE INTO aux (name, payload) VALUES (?, ?)",
                        (name, json.dumps(load_json(path), ensure_ascii=False)),
                    )
        if seeded < len(ENTITY_ORDER):
            existing = {
                row["entity_type"]
                for row in connection.execute("SELECT entity_type FROM collections")
            }
            for entity_type in ENTITY_ORDER:
                if entity_type not in existing:
                    self._write_collection(connection, entity_type, {"schemaVersion": 1}, [])
        connection.commit()

    def _write_collection(self, connection, entity_type, metadata, items):
        connection.execute(
            "INSERT OR REPLACE INTO collections (entity_type, metadata) VALUES (?, ?)",
            (entity_type, json.dumps(metadata, ensure_ascii=False)),
        )
        connection.execute("DELETE FROM entities WHERE entity_type = ?", (entity_type,))
        for position, item in enumerate(items):
            identifier = entity_id(item, entity_type, self.id_fields)
            connection.execute(
                "INSERT INTO entities (entity_type, entity_id, position, payload) VALUES (?, ?, ?, ?)",
                (entity_type, identifier, position, json.dumps(item, ensure_ascii=False)),
            )

    def get_collections(self):
        with closing(self._connect()) as connection:
            metadata = {
                row["entity_type"]: json.loads(row["metadata"])
                for row in connection.execute("SELECT entity_type, metadata FROM collections")
            }
            grouped = {entity_type: [] for entity_type in ENTITY_ORDER}
            for row in connection.execute(
                "SELECT entity_type, payload FROM entities ORDER BY entity_type, position"
            ):
                grouped.setdefault(row["entity_type"], []).append(json.loads(row["payload"]))
        collections = {}
        for entity_type in ENTITY_ORDER:
            meta = dict(metadata.get(entity_type, {"schemaVersion": 1}))
            meta.setdefault("schemaVersion", 1)
            meta[collection_key(entity_type)] = grouped.get(entity_type, [])
            collections[entity_type] = meta
        return collections

    def get_entities(self):
        collections = self.get_collections()
        return {
            entity_type: collections[entity_type][collection_key(entity_type)]
            for entity_type in ENTITY_ORDER
        }

    def get_aux(self, name):
        with closing(self._connect()) as connection:
            row = connection.execute("SELECT payload FROM aux WHERE name = ?", (name,)).fetchone()
        return json.loads(row["payload"]) if row else None

    def get_data(self, schema_version=1):
        film_review = self.get_aux("filmReview") or {}
        return {
            "schemaVersion": schema_version,
            "entities": self.get_entities(),
            "filmReview": film_review.get("films", []) if isinstance(film_review, dict) else [],
        }

    def save_item(self, entity_type, item):
        if entity_type not in ENTITY_ORDER:
            raise StorageError("Tipo de entidad desconocido")
        identifier = entity_id(item, entity_type, self.id_fields)
        validate_items(entity_type, [item], self.id_fields)
        with self._lock, closing(self._connect()) as connection:
            cursor = connection.execute(
                "UPDATE entities SET payload = ? WHERE entity_type = ? AND entity_id = ?",
                (json.dumps(item, ensure_ascii=False), entity_type, identifier),
            )
            if cursor.rowcount == 0:
                raise KeyError(identifier)
            connection.commit()

    def replace_collections(self, collections):
        """
        Replace the five candidate collections in one transaction.

        ``collections`` maps entity type to either a full document, a bare list,
        or a source document accepted by ``normalize_collection_doc``.
        """
        normalized = {}
        for entity_type in ENTITY_ORDER:
            if entity_type not in collections:
                raise StorageError(f"Falta la colección '{entity_type}'")
            normalized[entity_type] = normalize_collection_doc(
                entity_type, collections[entity_type], self.id_fields
            )
        aux_updates = {
            name: collections[name]
            for name in AUX_FILES
            if name in collections
        }
        with self._lock, closing(self._connect()) as connection:
            try:
                connection.execute("BEGIN IMMEDIATE")
                connection.execute("DELETE FROM entities")
                connection.execute("DELETE FROM collections")
                for entity_type in ENTITY_ORDER:
                    metadata, items = normalized[entity_type]
                    self._write_collection(connection, entity_type, metadata, items)
                for name, payload in aux_updates.items():
                    if payload is None:
                        connection.execute("DELETE FROM aux WHERE name = ?", (name,))
                    else:
                        connection.execute(
                            "INSERT OR REPLACE INTO aux (name, payload) VALUES (?, ?)",
                            (name, json.dumps(payload, ensure_ascii=False)),
                        )
                connection.commit()
            except Exception:
                connection.rollback()
                raise

    def replace_all(self, collections, aux=None):
        """Replace everything in one transaction, including optional auxiliary documents."""
        merged = dict(collections)
        if aux:
            merged.update(aux)
        self.replace_collections(merged)

    def checkpoint(self):
        """Close transient connections and truncate the WAL when WAL mode is active."""
        with self._lock, closing(self._connect()) as connection:
            mode = connection.execute("PRAGMA journal_mode").fetchone()[0]
            if str(mode).lower() == "wal":
                connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                connection.commit()

    def close(self):
        """Flush SQLite state before shutdown."""
        self.checkpoint()
