import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from exchange import build_ods_workbook, parse_ods_import  # noqa: E402
from ods import build_ods, parse_ods_bytes  # noqa: E402
from storage import ENTITY_ORDER, ReviewStore, StorageError, collection_key  # noqa: E402
from validate_data import validate  # noqa: E402


def entity_items(collections):
    return {
        entity_type: collections[entity_type][collection_key(entity_type)]
        for entity_type in ENTITY_ORDER
    }


class OdsTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.store = ReviewStore(Path(self.tempdir.name) / "review.db", seed_dir=ROOT / "seed")
        self.schema = json.loads((ROOT / "schemas.json").read_text(encoding="utf-8"))

    def test_basic_ods_roundtrip_with_types(self):
        sheets = [{
            "name": "Hoja 1",
            "rows": [
                ["Texto", "Número", "Booleano", "Lista JSON"],
                ["hola & <mundo>", 42, True, json.dumps(["a", "b"])],
                ["con\ttabulador", 3.5, False, "[]"],
            ],
        }]
        raw = build_ods(sheets)
        self.assertTrue(raw.startswith(b"PK"))
        parsed = parse_ods_bytes(raw)
        self.assertEqual([name for name, _ in parsed], ["Hoja 1"])
        rows = parsed[0][1]
        self.assertEqual(rows[0], ["Texto", "Número", "Booleano", "Lista JSON"])
        self.assertEqual(rows[1][0], "hola & <mundo>")
        self.assertEqual(rows[1][1], 42)
        self.assertIs(rows[1][2], True)
        self.assertEqual(json.loads(rows[1][3]), ["a", "b"])
        self.assertEqual(rows[2][0], "con\ttabulador")
        self.assertEqual(rows[2][1], 3.5)
        self.assertIs(rows[2][2], False)

    def test_workbook_roundtrip_matches_candidates(self):
        original = self.store.get_entities()
        raw = build_ods_workbook(self.store, self.schema)
        sheets = parse_ods_bytes(raw)
        names = [name for name, _ in sheets]
        self.assertEqual(names, [*ENTITY_ORDER, "_info"])

        collections, aux = parse_ods_import(raw, self.schema)
        self.assertEqual(aux, {})
        imported = entity_items(collections)
        for entity_type in ENTITY_ORDER:
            self.assertEqual(len(imported[entity_type]), len(original[entity_type]))
            for before, after in zip(original[entity_type], imported[entity_type]):
                self.assertEqual(after["record"], before["record"])
                self.assertEqual(after["reviewStatus"], before["reviewStatus"])
                self.assertEqual(after["issues"], before["issues"])
                for key, value in before.items():
                    if key in {"record", "reviewStatus", "issues"} or value is None:
                        continue
                    self.assertEqual(after.get(key), value)
        self.assertEqual(len(collections["films"]["films"]), 42)
        self.assertIn("sourceGeneratedAt", collections["films"])

        errors, warnings = validate(imported)
        self.assertEqual(errors, [])
        self.assertEqual(len(warnings), 95)

    def test_workbook_exports_lists_as_json_and_supports_text_list_editing(self):
        raw = build_ods_workbook(self.store, self.schema)
        sheets = parse_ods_bytes(raw)

        rows = [list(row) for row in dict(sheets)["films"]]
        key_row = rows[1]
        directors_col = key_row.index("record.directors")
        status_col = key_row.index("_reviewStatus")
        self.assertGreaterEqual(len(rows), 3)
        self.assertTrue(rows[2][directors_col].startswith("["))
        rows[2][directors_col] = "Ana · Luis"
        rows[2][status_col] = "reviewed"

        info_rows = [list(row) for row in dict(sheets)["_info"]]
        rebuilt = build_ods([
            {"name": name, "rows": rows if name == "films" else (
                info_rows if name == "_info" else [list(row) for row in sheet_rows]
            )}
            for name, sheet_rows in sheets
        ])
        collections, _ = parse_ods_import(rebuilt, self.schema)
        first = collections["films"]["films"][0]
        self.assertEqual(first["record"]["directors"], ["Ana", "Luis"])
        self.assertEqual(first["reviewStatus"], "reviewed")

    def test_import_rejects_missing_sheet_or_unknown_column(self):
        raw = build_ods_workbook(self.store, self.schema)
        sheets = [(name, [list(row) for row in rows]) for name, rows in parse_ods_bytes(raw)]

        missing = build_ods([{"name": name, "rows": rows} for name, rows in sheets if name != "people"])
        with self.assertRaises(StorageError):
            parse_ods_import(missing, self.schema)

        modified = []
        for name, rows in sheets:
            rows = [list(row) for row in rows]
            if name == "venues":
                rows[1].append("columnaInventada")
                for data_row in rows[2:]:
                    data_row.append(None)
            modified.append({"name": name, "rows": rows})
        with self.assertRaises(StorageError):
            parse_ods_import(build_ods(modified), self.schema)

    def test_import_rejects_duplicate_ids_and_invalid_status(self):
        raw = build_ods_workbook(self.store, self.schema)
        sheets = [(name, [list(row) for row in rows]) for name, rows in parse_ods_bytes(raw)]

        duplicate_data = []
        for name, rows in sheets:
            rows = [list(row) for row in rows]
            if name == "films":
                rows[2][rows[1].index("record.id")] = rows[3][rows[1].index("record.id")]
            duplicate_data.append({"name": name, "rows": rows})
        with self.assertRaises(StorageError):
            parse_ods_import(build_ods(duplicate_data), self.schema)

        bad_status = []
        for name, rows in sheets:
            rows = [list(row) for row in rows]
            if name == "films":
                rows[2][rows[1].index("_reviewStatus")] = "inventado"
            bad_status.append({"name": name, "rows": rows})
        with self.assertRaises(StorageError):
            parse_ods_import(build_ods(bad_status), self.schema)

    def test_invalid_zip_is_rejected(self):
        with self.assertRaises(StorageError):
            parse_ods_import(b"esto no es un ods", self.schema)

    @unittest.skipUnless(shutil.which("libreoffice") or shutil.which("soffice"), "LibreOffice no disponible")
    def test_libreoffice_open_and_resave_roundtrip(self):
        binary = shutil.which("libreoffice") or shutil.which("soffice")
        work = Path(self.tempdir.name) / "lo"
        out = work / "out"
        profile = work / "profile"
        out.mkdir(parents=True)
        profile.mkdir(parents=True)
        source = work / "musoc-review.ods"
        source.write_bytes(build_ods_workbook(self.store, self.schema))

        result = subprocess.run(
            [
                binary,
                "--headless",
                "--norestore",
                f"-env:UserInstallation={profile.as_uri()}",
                "--convert-to",
                "ods",
                "--outdir",
                str(out),
                str(source),
            ],
            capture_output=True,
            text=True,
            timeout=120,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        resaved = out / source.name
        self.assertTrue(resaved.exists(), result.stdout + result.stderr)

        collections, _ = parse_ods_import(resaved.read_bytes(), self.schema)
        imported = entity_items(collections)
        original = self.store.get_entities()
        for entity_type in ENTITY_ORDER:
            self.assertEqual(len(imported[entity_type]), len(original[entity_type]))
            for before, after in zip(original[entity_type], imported[entity_type]):
                self.assertEqual(after["record"], before["record"])
                self.assertEqual(after["reviewStatus"], before["reviewStatus"])
                self.assertEqual(after["issues"], before["issues"])
        errors, _ = validate(imported)
        self.assertEqual(errors, [])


if __name__ == "__main__":
    unittest.main()
