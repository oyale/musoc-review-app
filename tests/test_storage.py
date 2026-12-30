import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from exchange import build_json_backup, parse_json_backup  # noqa: E402
from storage import ENTITY_FILES, ENTITY_ORDER, ReviewStore, StorageError  # noqa: E402


class StorageTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.db_path = Path(self.tempdir.name) / "review.db"
        self.store = ReviewStore(self.db_path, seed_dir=ROOT / "seed")

    def test_seed_counts_and_documents_match_seed_files(self):
        entities = self.store.get_entities()
        expected_counts = {
            "films": 42,
            "activities": 23,
            "people": 33,
            "venues": 20,
            "screenings": 31,
        }
        self.assertEqual({key: len(value) for key, value in entities.items()}, expected_counts)

        collections = self.store.get_collections()
        for entity_type in ENTITY_ORDER:
            filename, collection = ENTITY_FILES[entity_type]
            seed_doc = json.loads((ROOT / "seed" / filename).read_text(encoding="utf-8"))
            self.assertEqual(entities[entity_type], seed_doc[collection])
            self.assertEqual(collections[entity_type]["sourceGeneratedAt"], seed_doc["sourceGeneratedAt"])
            self.assertEqual(collections[entity_type]["schemaVersion"], 1)

        self.assertIsNotNone(self.store.get_aux("filmReview"))
        self.assertIsNotNone(self.store.get_aux("sourceInventory"))

        data = self.store.get_data()
        self.assertEqual(data["schemaVersion"], 1)
        self.assertEqual(len(data["filmReview"]), 42)
        self.assertEqual(data["entities"]["films"][0]["record"]["id"], "a-riano-vivo")

    def test_seed_not_reapplied_after_edits(self):
        film = copy.deepcopy(self.store.get_entities()["films"][0])
        film["record"]["title"] = "Título editado"
        film["reviewStatus"] = "reviewed"
        self.store.save_item("films", film)

        reopened = ReviewStore(self.db_path, seed_dir=ROOT / "seed")
        stored = reopened.get_entities()["films"][0]
        self.assertEqual(stored["record"]["title"], "Título editado")
        self.assertEqual(stored["reviewStatus"], "reviewed")
        self.assertEqual(len(reopened.get_entities()["films"]), 42)

    def test_save_preserves_unknown_fields_and_order(self):
        entities = self.store.get_entities()
        original_ids = [item["record"]["id"] for item in entities["films"]]
        film = copy.deepcopy(entities["films"][0])
        film["record"]["campoDesconocido"] = {"origen": "prueba"}
        film["extraEnvelope"] = ["a", "b"]
        film["record"]["title"] = "Otro título"
        self.store.save_item("films", film)

        stored = self.store.get_entities()["films"]
        self.assertEqual([item["record"]["id"] for item in stored], original_ids)
        self.assertEqual(stored[0]["record"]["campoDesconocido"], {"origen": "prueba"})
        self.assertEqual(stored[0]["extraEnvelope"], ["a", "b"])
        self.assertEqual(stored[0]["record"]["title"], "Otro título")

    def test_replace_all_rejects_duplicate_ids_without_changes(self):
        before = self.store.get_collections()
        collections = copy.deepcopy(before)
        duplicate = copy.deepcopy(collections["films"]["films"][0])
        collections["films"]["films"].append(duplicate)
        with self.assertRaises(StorageError):
            self.store.replace_all(collections)
        self.assertEqual(self.store.get_collections(), before)

    def test_replace_all_rolls_back_on_invalid_collection(self):
        before = self.store.get_collections()
        collections = copy.deepcopy(before)
        collections["films"]["films"][0]["record"]["title"] = "No debe guardarse"
        collections["venues"]["venues"][0]["record"].pop("id")
        with self.assertRaises(StorageError):
            self.store.replace_all(collections)
        self.assertEqual(self.store.get_collections(), before)

    def test_journal_is_sqlite_wal(self):
        import sqlite3

        connection = sqlite3.connect(self.db_path)
        try:
            mode = connection.execute("PRAGMA journal_mode").fetchone()[0]
        finally:
            connection.close()
        self.assertEqual(mode.lower(), "wal")

    def test_json_backup_roundtrip_preserves_everything(self):
        original_entities = self.store.get_entities()
        original_collections = self.store.get_collections()
        original_film_review = self.store.get_aux("filmReview")
        original_inventory = self.store.get_aux("sourceInventory")

        raw = json.dumps(build_json_backup(self.store), ensure_ascii=False).encode("utf-8")
        payload = json.loads(raw)
        self.assertEqual(payload["format"], "musoc-review-backup")
        self.assertEqual(payload["version"], 1)
        self.assertEqual(set(payload["collections"]), set(ENTITY_ORDER))

        collections, aux = parse_json_backup(raw)
        self.assertEqual(collections, original_collections)
        self.assertEqual(aux["filmReview"], original_film_review)
        self.assertEqual(aux["sourceInventory"], original_inventory)

        empty_db = Path(self.tempdir.name) / "imported.db"
        imported = ReviewStore(empty_db, seed_dir=None)
        imported.replace_all(collections, aux)
        self.assertEqual(imported.get_entities(), original_entities)
        self.assertEqual(imported.get_collections(), original_collections)
        self.assertEqual(imported.get_aux("filmReview"), original_film_review)
        self.assertEqual(imported.get_aux("sourceInventory"), original_inventory)

    def test_parse_json_accepts_legacy_data_format(self):
        data = {
            "schemaVersion": 1,
            "entities": self.store.get_entities(),
            "filmReview": self.store.get_aux("filmReview")["films"],
        }
        collections, aux = parse_json_backup(json.dumps(data).encode("utf-8"))
        self.assertEqual(len(collections["films"]["films"]), 42)
        self.assertEqual(aux["filmReview"]["films"], data["filmReview"])
        self.assertNotIn("sourceInventory", aux)

    def test_parse_json_rejects_malformed_or_missing_collections(self):
        with self.assertRaises(StorageError):
            parse_json_backup(b"{no es json")
        with self.assertRaises(StorageError):
            parse_json_backup(json.dumps({"collections": {"films": []}}).encode("utf-8"))


if __name__ == "__main__":
    unittest.main()
