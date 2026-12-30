import copy
import json
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from exchange import build_json_backup, build_ods_workbook, parse_ods_bytes  # noqa: E402
from ods import build_ods  # noqa: E402
from server import ReviewHandler  # noqa: E402
from storage import ENTITY_ORDER, ReviewStore, collection_key  # noqa: E402


class QuietHandler(ReviewHandler):
    def log_message(self, fmt, *args):
        pass


class HttpTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.schema = json.loads((ROOT / "schemas.json").read_text(encoding="utf-8"))
        self.store = ReviewStore(Path(self.tempdir.name) / "review.db", seed_dir=ROOT / "seed")
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), QuietHandler)
        self.server.store = self.store
        self.server.schema = self.schema
        self.server.pdf_path = ROOT / "seed" / "sources" / "programa-web-MUSOC2027.pdf"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self._stop_server)
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def _stop_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)

    def request(self, method, path, body=None, headers=None):
        request = urllib.request.Request(
            self.base + path,
            data=body,
            method=method,
            headers=headers or {},
        )
        try:
            with self.opener.open(request, timeout=20) as response:
                return response.status, dict(response.headers), response.read()
        except urllib.error.HTTPError as error:
            try:
                return error.code, dict(error.headers), error.read()
            finally:
                error.close()

    def json_request(self, method, path, payload=None, headers=None):
        body = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
        request_headers = {"Content-Type": "application/json"}
        request_headers.update(headers or {})
        status, response_headers, response_body = self.request(method, path, body, request_headers)
        return status, response_headers, json.loads(response_body.decode("utf-8"))

    def test_health_data_schema_static_and_pdf(self):
        status, _, payload = self.json_request("GET", "/api/health")
        self.assertEqual(status, 200)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["storage"], "sqlite")
        self.assertTrue(payload["dbPath"].endswith("review.db"))

        status, _, data = self.json_request("GET", "/api/data")
        self.assertEqual(status, 200)
        self.assertEqual(len(data["entities"]["films"]), 42)
        self.assertEqual(len(data["entities"]["activities"]), 23)
        self.assertEqual(len(data["entities"]["people"]), 33)
        self.assertEqual(len(data["entities"]["venues"]), 20)
        self.assertEqual(len(data["entities"]["screenings"]), 31)
        self.assertEqual(len(data["filmReview"]), 42)

        status, _, schema = self.json_request("GET", "/api/schema")
        self.assertEqual(status, 200)
        self.assertEqual([entity["id"] for entity in schema["entities"]], list(ENTITY_ORDER))

        status, headers, body = self.request("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn("text/html", headers["Content-Type"])
        html = body.decode("utf-8")
        self.assertIn('id="importInput"', html)
        self.assertIn('id="issuesTab"', html)
        self.assertIn("/api/export/json", html)
        self.assertIn("/api/export/ods", html)

        status, _, body = self.request("GET", "/static/app.js")
        self.assertEqual(status, 200)
        app_js = body.decode("utf-8")
        self.assertIn("/api/import", app_js)
        self.assertIn("renderIssuesOverview", app_js)
        self.assertIn("https://www.imdb.com/", app_js)
        self.assertNotIn("filmaffinity", app_js.lower())

        status, headers, body = self.request("GET", "/sources/programa-web-MUSOC2027.pdf")
        self.assertEqual(status, 200)
        self.assertEqual(headers["Content-Type"], "application/pdf")
        self.assertTrue(body.startswith(b"%PDF"))

        status, headers, body = self.request(
            "GET", "/sources/programa-web-MUSOC2027.pdf", headers={"Range": "bytes=0-9"}
        )
        self.assertEqual(status, 206)
        self.assertEqual(len(body), 10)
        self.assertTrue(headers["Content-Range"].startswith("bytes 0-9/"))

    def test_export_json_and_ods(self):
        status, headers, body = self.request("GET", "/api/export/json")
        self.assertEqual(status, 200)
        self.assertIn("application/json", headers["Content-Type"])
        self.assertIn("attachment", headers["Content-Disposition"])
        self.assertTrue(headers["Content-Disposition"].endswith('.json"'))
        backup = json.loads(body.decode("utf-8"))
        self.assertEqual(backup["format"], "musoc-review-backup")
        self.assertEqual(backup["version"], 1)
        for entity_type in ENTITY_ORDER:
            self.assertEqual(
                len(backup["collections"][entity_type][collection_key(entity_type)]),
                len(self.store.get_entities()[entity_type]),
            )
        self.assertIsNotNone(backup["filmReview"])
        self.assertIsNotNone(backup["sourceInventory"])

        status, headers, body = self.request("GET", "/api/export/ods")
        self.assertEqual(status, 200)
        self.assertEqual(
            headers["Content-Type"], "application/vnd.oasis.opendocument.spreadsheet"
        )
        self.assertIn("attachment", headers["Content-Disposition"])
        self.assertTrue(body.startswith(b"PK"))
        sheets = dict(parse_ods_bytes(body))
        self.assertEqual(set(sheets), set(ENTITY_ORDER) | {"_info"})
        self.assertEqual(len(sheets["films"]), 42 + 2)

    def test_import_json_replaces_data_and_restores_auxiliary(self):
        original_entities = self.store.get_entities()
        original_film_review = self.store.get_aux("filmReview")
        original_inventory = self.store.get_aux("sourceInventory")

        status, _, raw = self.request("GET", "/api/export/json")
        backup = json.loads(raw.decode("utf-8"))

        modified = copy.deepcopy(backup)
        modified["collections"]["films"]["films"][0]["record"]["title"] = "Importado desde JSON"
        modified["collections"]["films"]["films"][0]["reviewStatus"] = "reviewed"
        modified["filmReview"] = None
        modified["sourceInventory"] = None
        status, _, result = self.json_request(
            "POST", "/api/import?format=json", modified,
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(status, 200, result)
        self.assertTrue(result["ok"])
        self.assertEqual(result["format"], "json")
        self.assertEqual(result["counts"], {
            "films": 42, "activities": 23, "people": 33, "venues": 20, "screenings": 31,
        })
        self.assertEqual(result["validation"]["errors"], 0)
        self.assertEqual(result["validation"]["warnings"], 95)
        self.assertEqual(
            self.store.get_entities()["films"][0]["record"]["title"],
            "Importado desde JSON",
        )
        self.assertEqual(self.store.get_entities()["films"][0]["reviewStatus"], "reviewed")
        self.assertIsNone(self.store.get_aux("filmReview"))
        self.assertIsNone(self.store.get_aux("sourceInventory"))

        # Restore the complete original backup, including auxiliary documents.
        status, _, raw = self.request("GET", "/api/export/json")
        payload = json.loads(raw.decode("utf-8"))
        payload["collections"] = {
            entity_type: backup["collections"][entity_type] for entity_type in ENTITY_ORDER
        }
        payload["filmReview"] = backup["filmReview"]
        payload["sourceInventory"] = backup["sourceInventory"]
        status, _, result = self.json_request(
            "POST", "/api/import", payload, headers={"X-Filename": "respaldo.json"}
        )
        self.assertEqual(status, 200, result)
        self.assertEqual(self.store.get_entities(), original_entities)
        self.assertEqual(self.store.get_aux("filmReview"), original_film_review)
        self.assertEqual(self.store.get_aux("sourceInventory"), original_inventory)

    def test_import_ods_with_edits(self):
        raw = build_ods_workbook(self.store, self.schema)
        sheets = [(name, [list(row) for row in rows]) for name, rows in parse_ods_bytes(raw)]
        edited = []
        for name, rows in sheets:
            rows = [list(row) for row in rows]
            if name == "films":
                rows[2][rows[1].index("record.title")] = "Editado en ODS"
                rows[2][rows[1].index("record.directors")] = "Ana · Luis"
                rows[2][rows[1].index("_reviewStatus")] = "reviewed"
            edited.append({"name": name, "rows": rows})
        body = build_ods(edited)

        status, _, response_body = self.request(
            "POST",
            "/api/import?format=ods",
            body=body,
            headers={"Content-Type": "application/vnd.oasis.opendocument.spreadsheet"},
        )
        result = json.loads(response_body.decode("utf-8"))
        self.assertEqual(status, 200, result)
        self.assertEqual(result["format"], "ods")
        self.assertEqual(result["validation"]["errors"], 0)
        film = self.store.get_entities()["films"][0]
        self.assertEqual(film["record"]["title"], "Editado en ODS")
        self.assertEqual(film["record"]["directors"], ["Ana", "Luis"])
        self.assertEqual(film["reviewStatus"], "reviewed")
        # ODS does not carry auxiliary documents; existing ones stay untouched.
        self.assertIsNotNone(self.store.get_aux("filmReview"))
        self.assertIsNotNone(self.store.get_aux("sourceInventory"))

    def test_import_failure_leaves_store_unchanged(self):
        before = self.store.get_collections()
        before_aux = self.store.get_aux("filmReview")

        status, _, result = self.json_request("POST", "/api/import?format=json", {"foo": "bar"})
        self.assertEqual(status, 400)
        self.assertIn("error", result)
        self.assertEqual(self.store.get_collections(), before)
        self.assertEqual(self.store.get_aux("filmReview"), before_aux)

        status, _, raw = self.request(
            "POST", "/api/import?format=ods", body=b"no es un ods", headers={}
        )
        self.assertEqual(status, 400)
        self.assertEqual(self.store.get_collections(), before)

        status, _, raw = self.request("POST", "/api/import?format=xml", body=b"{}")
        self.assertEqual(status, 400)
        self.assertIn("Formato no reconocido", json.loads(raw.decode("utf-8"))["error"])

        # Duplicate IDs in a structurally valid backup must also be rejected atomically.
        status, _, raw = self.request("GET", "/api/export/json")
        backup = json.loads(raw.decode("utf-8"))
        backup["collections"]["films"]["films"][0]["record"]["title"] = "No guardar"
        backup["collections"]["films"]["films"].append(
            copy.deepcopy(backup["collections"]["films"]["films"][0])
        )
        status, _, raw = self.request(
            "POST", "/api/import?format=json",
            body=json.dumps(backup).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(status, 400)
        self.assertEqual(self.store.get_collections(), before)

    def test_put_update_validates_and_persists(self):
        film = self.store.get_entities()["films"][0]
        film_id = film["record"]["id"]
        status, _, result = self.json_request(
            "PUT",
            f"/api/entities/films/{film_id}",
            {
                "record": {"title": "Título actualizado"},
                "reviewStatus": "reviewed",
                "issues": ["revisar sinopsis", "revisar sinopsis", " "],
            },
        )
        self.assertEqual(status, 200, result)
        updated = self.store.get_entities()["films"][0]
        self.assertEqual(updated["record"]["title"], "Título actualizado")
        self.assertEqual(updated["reviewStatus"], "reviewed")
        self.assertEqual(updated["issues"], ["revisar sinopsis"])
        self.assertEqual(updated["record"]["directors"], film["record"]["directors"])

        venue = self.store.get_entities()["venues"][0]
        status, _, result = self.json_request(
            "PUT",
            f"/api/entities/venues/{venue['record']['id']}",
            {
                "record": {"name": venue["record"]["name"]},
                "reviewStatus": "reviewed",
                "meta": {"verificationNote": "Comprobado en la web"},
            },
        )
        self.assertEqual(status, 200, result)
        saved_venue = self.store.get_entities()["venues"][0]
        self.assertEqual(saved_venue["verificationNote"], "Comprobado en la web")

        status, _, result = self.json_request(
            "PUT",
            f"/api/entities/films/{film_id}",
            {"record": {"title": "No guardar"}, "reviewStatus": "estado-invalido"},
        )
        self.assertEqual(status, 400)
        self.assertEqual(self.store.get_entities()["films"][0]["record"]["title"], "Título actualizado")

        status, _, result = self.json_request(
            "PUT", "/api/entities/films/no-existe", {"record": {"title": "X"}, "reviewStatus": "reviewed"}
        )
        self.assertEqual(status, 404)

        status, _, result = self.json_request(
            "PUT", "/api/entities/desconocido/x", {"record": {}, "reviewStatus": "reviewed"}
        )
        self.assertEqual(status, 404)

    def test_put_syncs_external_image_issue(self):
        film = self.store.get_entities()["films"][0]
        film_id = film["record"]["id"]
        status, _, result = self.json_request(
            "PUT",
            f"/api/entities/films/{film_id}",
            {
                "record": {"imageUrl": "https://example.com/poster.jpg"},
                "reviewStatus": "reviewed",
                "issues": [],
            },
        )
        self.assertEqual(status, 200, result)
        saved = self.store.get_entities()["films"][0]
        self.assertIn("image-hosted-externally", saved["issues"])

        status, _, result = self.json_request(
            "PUT",
            f"/api/entities/films/{film_id}",
            {
                "record": {"imageUrl": "https://musocasturies.org/poster.jpg"},
                "reviewStatus": "reviewed",
                "issues": ["image-hosted-externally", "revisar sinopsis"],
            },
        )
        self.assertEqual(status, 200, result)
        saved = self.store.get_entities()["films"][0]
        self.assertEqual(saved["issues"], ["revisar sinopsis"])

    def test_screening_put_allows_incremental_repair(self):
        screenings = self.store.get_entities()["screenings"]
        # Pick a screening whose venue exists so the happy path can be exercised.
        venues = {venue["record"]["id"]: venue["record"] for venue in self.store.get_entities()["venues"]}
        screening = next(
            item for item in screenings if item["record"].get("venueId") in venues
        )
        screening_id = screening["record"]["candidateId"]
        status, _, result = self.json_request(
            "PUT",
            f"/api/entities/screenings/{screening_id}",
            {
                "record": {
                    "venueId": screening["record"]["venueId"],
                    "accessType": screening["record"].get("accessType"),
                    "accessNotes": "Entrada general",
                },
                "reviewStatus": "reviewed",
            },
        )
        self.assertEqual(status, 200, result)
        saved = next(
            item for item in self.store.get_entities()["screenings"]
            if item["record"]["candidateId"] == screening_id
        )
        self.assertEqual(saved["record"]["accessNotes"], "Entrada general")
        expected_currency = "EUR" if screening["record"].get("accessType") == "paid" else None
        self.assertEqual(saved["record"]["priceCurrency"], expected_currency)
        self.assertEqual(saved["record"]["venue"], venues[screening["record"]["venueId"]]["name"])
        self.assertEqual(saved["record"]["locality"], venues[screening["record"]["venueId"]]["locality"])


if __name__ == "__main__":
    unittest.main()
