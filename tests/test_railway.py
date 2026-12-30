import base64
import contextlib
import io
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import server  # noqa: E402
from server import (  # noqa: E402
    BASIC_AUTH_REALM,
    ReviewHandler,
    parse_args,
    parse_basic_auth,
    redact_secrets,
    warn_legacy_tmdb_env,
)
from storage import ReviewStore  # noqa: E402

SENTINEL = "TMDB_SENTINEL_TOKEN_999"
LEGACY_SENTINEL = "LEGACY_API_KEY_SENTINEL_777"


class QuietHandler(ReviewHandler):
    def log_message(self, fmt, *args):
        pass


def free_port():
    import socket

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def header_value(headers, name):
    for key, value in headers.items():
        if key.lower() == name.lower():
            return value
    return None


def basic_header(username, password):
    token = base64.b64encode(f"{username}:{password}".encode("utf-8")).decode("ascii")
    return "Basic " + token


class FakeResponse:
    def __init__(self, payload):
        self.payload = json.dumps(payload).encode("utf-8")

    def read(self):
        return self.payload

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class ServerCase(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.schema = json.loads((ROOT / "schemas.json").read_text(encoding="utf-8"))
        self.store = ReviewStore(Path(self.tempdir.name) / "review.db", seed_dir=ROOT / "seed")
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), QuietHandler)
        self.server.store = self.store
        self.server.schema = self.schema
        self.server.pdf_path = ROOT / "seed" / "sources" / "programa-web-MUSOC2027.pdf"
        self.server.basic_auth = None
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self._stop_server)
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def _stop_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        self.store.close()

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

    def assert_no_secret(self, secret, status, headers, body):
        self.assertNotIn(secret.encode("utf-8"), body)
        for key, value in headers.items():
            self.assertNotIn(secret, key)
            self.assertNotIn(secret, str(value))


class ArgumentAndConfigTests(unittest.TestCase):
    def test_port_resolution_default_env_and_cli(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            args = parse_args([])
            self.assertEqual(args.host, "0.0.0.0")
            self.assertEqual(args.port, 8765)
        with mock.patch.dict(os.environ, {"PORT": "9123"}, clear=True):
            self.assertEqual(parse_args([]).port, 9123)
            self.assertEqual(parse_args(["--port", "9124"]).port, 9124)

    def test_parse_basic_auth(self):
        self.assertIsNone(parse_basic_auth(None))
        self.assertIsNone(parse_basic_auth(""))
        self.assertEqual(parse_basic_auth("reviewer:p@ss:word"), ("reviewer", "p@ss:word"))
        for raw in ("onlyuser", ":pass", "user:"):
            with self.assertRaises(ValueError):
                parse_basic_auth(raw)

    def test_malformed_basic_auth_exits_nonzero(self):
        for value in ("onlyuser", ":pass", "user:"):
            with self.subTest(value=value), tempfile.TemporaryDirectory() as tempdir:
                env = os.environ.copy()
                env["BASIC_AUTH"] = value
                result = subprocess.run(
                    [
                        sys.executable,
                        str(ROOT / "server.py"),
                        "--db",
                        str(Path(tempdir) / "review.db"),
                        "--host",
                        "127.0.0.1",
                    ],
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=8,
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("BASIC_AUTH", result.stderr)
                self.assertNotIn(value, result.stderr)

    def test_redact_secrets_helper(self):
        text = (
            f"token={SENTINEL} Authorization: Bearer abc.def "
            "Authorization: Basic dXNlcjpwYXNz "
            "https://api.themoviedb.org/3/search/movie?api_key=SECRET123&query=x"
        )
        redacted = redact_secrets(text, secrets=[SENTINEL])
        for secret in (SENTINEL, "abc.def", "dXNlcjpwYXNz", "SECRET123"):
            self.assertNotIn(secret, redacted)
        self.assertIn("token=[REDACTED]", redacted)
        self.assertIn("Authorization: Bearer [REDACTED]", redacted)
        self.assertIn("Authorization: Basic [REDACTED]", redacted)
        self.assertIn("api_key=[REDACTED]&query=x", redacted)

        with mock.patch.dict(
            os.environ,
            {"TMDB_READ_ACCESS_TOKEN": SENTINEL, "BASIC_AUTH": "reviewer:p@ss:word"},
            clear=False,
        ):
            env_redacted = redact_secrets(
                f"{SENTINEL} reviewer:p@ss:word p@ss:word reviewer"
            )
            for secret in (SENTINEL, "reviewer:p@ss:word", "p@ss:word", "reviewer"):
                self.assertNotIn(secret, env_redacted)

    def test_legacy_tmdb_warning_is_redacted_and_once(self):
        output = io.StringIO()
        errors = io.StringIO()
        with mock.patch.dict(
            os.environ,
            {"TMDB_API_KEY": LEGACY_SENTINEL, "TMDB_READ_ACCESS_TOKEN": ""},
            clear=False,
        ), contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
            warn_legacy_tmdb_env()
        logs = output.getvalue() + errors.getvalue()
        self.assertEqual(logs.count("Aviso:"), 1)
        self.assertIn("TMDB_READ_ACCESS_TOKEN", logs)
        self.assertIn("Bearer", logs)
        self.assertNotIn(LEGACY_SENTINEL, logs)

    def test_docker_and_compose_configuration(self):
        dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
        self.assertIn("USER musoc", dockerfile)
        self.assertNotIn("pip install", dockerfile)
        self.assertNotIn('"--port"', dockerfile)
        self.assertIn("os.environ.get('PORT', '8765')", dockerfile)
        dockerignore = (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
        for pattern in (".git", "tests/", "__pycache__/", "*.pyc", ".venv/", "*.db*"):
            self.assertIn(pattern, dockerignore)
        compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
        self.assertIn("BASIC_AUTH: ${BASIC_AUTH:-}", compose)
        self.assertIn("TMDB_READ_ACCESS_TOKEN: ${TMDB_READ_ACCESS_TOKEN:-}", compose)
        self.assertNotIn("TMDB_API_KEY", compose)
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("Despliegue en Railway", readme)
        for required in (
            "1 réplica",
            "/data",
            "RAILWAY_RUN_UID=0",
            "BASIC_AUTH=usuario:contraseña",
            "TMDB_READ_ACCESS_TOKEN",
            "/api/health",
            "Serverless (App Sleeping)",
        ):
            self.assertIn(required, readme)


class BasicAuthHttpTests(ServerCase):
    def setUp(self):
        super().setUp()
        self.server.basic_auth = ("reviewer", "p@ss:word")
        self.valid_auth = {"Authorization": basic_header("reviewer", "p@ss:word")}

    def test_health_is_public_without_credentials(self):
        status, headers, body = self.request("GET", "/api/health")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body.decode("utf-8"))["ok"], True)
        status, _, body = self.request("HEAD", "/api/health")
        self.assertEqual(status, 200)
        self.assertEqual(body, b"")
        status, _, _ = self.request(
            "GET", "/api/health", headers={"Authorization": "Bearer invalid"}
        )
        self.assertEqual(status, 200)

    def test_protected_routes_require_auth(self):
        routes = [
            ("GET", "/"),
            ("GET", "/static/app.js"),
            ("GET", "/static/styles.css"),
            ("GET", "/api/data"),
            ("GET", "/api/schema"),
            ("GET", "/api/export/json"),
            ("GET", "/api/export/ods"),
            ("POST", "/api/import?format=json"),
            ("PUT", "/api/entities/films/a-riano-vivo"),
            ("DELETE", "/"),
        ]
        for method, path in routes:
            with self.subTest(method=method, path=path):
                status, headers, _ = self.request(method, path)
                self.assertEqual(status, 401)
                self.assertEqual(header_value(headers, "WWW-Authenticate"), BASIC_AUTH_REALM)
        status, headers, _ = self.request("POST", "/api/health")
        self.assertEqual(status, 401)
        self.assertEqual(header_value(headers, "WWW-Authenticate"), BASIC_AUTH_REALM)

    def test_invalid_and_malformed_authorization_headers(self):
        invalid_headers = [
            {"Authorization": basic_header("reviewer", "wrong")},
            {"Authorization": basic_header("someone", "p@ss:word")},
            {"Authorization": "Bearer abcdef"},
            {"Authorization": "Basic"},
            {"Authorization": "Basic !!!not-base64!!!"},
            {"Authorization": "Basic " + base64.b64encode(b"reviewer").decode("ascii")},
            {"Authorization": "Basic " + base64.b64encode(b"\xff\xfe:\xff").decode("ascii")},
        ]
        for headers in invalid_headers:
            with self.subTest(headers=headers):
                status, response_headers, _ = self.request("GET", "/", headers=headers)
                self.assertEqual(status, 401)
                self.assertEqual(
                    header_value(response_headers, "WWW-Authenticate"), BASIC_AUTH_REALM
                )

    def test_valid_credentials_allow_routes_and_methods(self):
        for path in (
            "/",
            "/static/app.js",
            "/static/styles.css",
            "/static/musoc-logo-web.svg",
            "/api/data",
            "/api/schema",
            "/api/export/json",
            "/api/export/ods",
            "/sources/programa-web-MUSOC2027.pdf",
        ):
            with self.subTest(path=path):
                status, _, body = self.request("GET", path, headers=self.valid_auth)
                self.assertEqual(status, 200)
                self.assertTrue(body)

        status, _, body = self.request(
            "POST",
            "/api/import?format=json",
            body=b"{}",
            headers={"Content-Type": "application/json", **self.valid_auth},
        )
        self.assertEqual(status, 400)
        self.assertIn("error", json.loads(body.decode("utf-8")))

        status, _, _ = self.request("DELETE", "/", headers=self.valid_auth)
        self.assertEqual(status, 501)

    def test_auth_disabled_when_basic_auth_is_unset(self):
        self.server.basic_auth = None
        status, _, _ = self.request("GET", "/")
        self.assertEqual(status, 200)
        status, _, _ = self.request("GET", "/api/data")
        self.assertEqual(status, 200)

    def test_data_response_is_not_corrupted_by_auth_username_redaction(self):
        self.server.basic_auth = ("musoc", "secret-password")
        valid_auth = {"Authorization": basic_header("musoc", "secret-password")}
        with mock.patch.dict(
            os.environ,
            {"BASIC_AUTH": "musoc:secret-password", "TMDB_READ_ACCESS_TOKEN": ""},
            clear=False,
        ):
            status, _, body = self.request("GET", "/api/data", headers=valid_auth)
        self.assertEqual(status, 200)
        self.assertNotIn(b"[REDACTED]", body)
        text = body.decode("utf-8")
        self.assertIn("musocasturies.org", text)
        self.assertIn("MUSOC", text)


class TmdbTests(ServerCase):
    def setUp(self):
        super().setUp()
        self.env = mock.patch.dict(
            os.environ,
            {
                "TMDB_READ_ACCESS_TOKEN": SENTINEL,
                "TMDB_API_KEY": "",
                "BASIC_AUTH": "",
            },
            clear=False,
        )
        self.env.start()
        self.addCleanup(self.env.stop)

    def test_bearer_request_and_no_secret_exposure(self):
        captured_requests = []
        payload = {
            "results": [
                {
                    "id": 550,
                    "title": "Fight Club",
                    "original_title": "Fight Club",
                    "release_date": "1999-10-15",
                    "overview": "Una película de prueba",
                    "poster_path": "/poster.jpg",
                    "vote_average": 8.4,
                    "original_language": "en",
                }
            ],
            "total_results": 1,
        }

        def fake_urlopen(request, timeout=0):
            captured_requests.append(request)
            return FakeResponse(payload)

        with mock.patch.object(server.urllib.request, "urlopen", side_effect=fake_urlopen):
            status, headers, body = self.request("GET", "/api/tmdb/search?q=Fight%20Club&year=1999")
        self.assertEqual(status, 200)
        result = json.loads(body.decode("utf-8"))
        self.assertEqual(result["results"][0]["title"], "Fight Club")
        self.assertEqual(len(captured_requests), 1)
        request = captured_requests[0]
        self.assertNotIn("api_key", request.full_url)
        self.assertEqual(request.get_header("Authorization"), f"Bearer {SENTINEL}")
        self.assertEqual(request.get_header("Accept"), "application/json")
        self.assert_no_secret(SENTINEL, status, headers, body)

        for path in (
            "/api/health",
            "/api/data",
            "/api/schema",
            "/api/export/json",
            "/api/export/ods",
            "/",
            "/static/app.js",
        ):
            with self.subTest(path=path):
                status, headers, body = self.request("GET", path)
                self.assertEqual(status, 200)
                self.assert_no_secret(SENTINEL, status, headers, body)
        status, _, body = self.request("GET", "/api/health")
        self.assertTrue(json.loads(body.decode("utf-8"))["tmdb_configured"])

        connection = sqlite3.connect(self.store.db_path)
        try:
            rows = []
            for table, columns in (
                ("collections", "entity_type, metadata"),
                ("entities", "entity_type, entity_id, payload"),
                ("aux", "name, payload"),
            ):
                rows.extend(connection.execute(f"SELECT {columns} FROM {table}").fetchall())
        finally:
            connection.close()
        self.assertNotIn(SENTINEL, repr(rows))

    def test_upstream_errors_are_generic_and_redacted(self):
        http_error_url = (
            f"https://api.themoviedb.org/3/search/movie?api_key={SENTINEL}"
            f"&token={SENTINEL}"
        )
        failures = [
            urllib.error.HTTPError(
                http_error_url,
                401,
                f"Unauthorized {SENTINEL}",
                {"Authorization": f"Bearer {SENTINEL}"},
                io.BytesIO(json.dumps({"status_message": SENTINEL}).encode("utf-8")),
            ),
            urllib.error.URLError(f"fallo de red {SENTINEL}"),
            TimeoutError(f"timeout {SENTINEL}"),
            RuntimeError(f"error inesperado {SENTINEL}"),
        ]
        for failure in failures:
            with self.subTest(failure=type(failure).__name__):
                output = io.StringIO()
                errors = io.StringIO()
                try:
                    with mock.patch.object(
                        server.urllib.request, "urlopen", side_effect=failure
                    ), contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
                        status, headers, body = self.request("GET", "/api/tmdb/search?q=Alien")
                    self.assertEqual(status, 502)
                    self.assertEqual(
                        json.loads(body.decode("utf-8")), {"error": "TMDB request failed"}
                    )
                    self.assert_no_secret(SENTINEL, status, headers, body)
                    logs = output.getvalue() + errors.getvalue()
                    self.assertNotIn(SENTINEL, logs)
                    status, headers, body = self.request("GET", "/api/health")
                    self.assertEqual(status, 200)
                    self.assert_no_secret(SENTINEL, status, headers, body)
                finally:
                    if isinstance(failure, urllib.error.HTTPError):
                        failure.close()

    def test_legacy_api_key_is_not_used(self):
        with mock.patch.dict(
            os.environ,
            {"TMDB_API_KEY": LEGACY_SENTINEL, "TMDB_READ_ACCESS_TOKEN": ""},
            clear=False,
        ), mock.patch.object(server.urllib.request, "urlopen") as urlopen:
            status, headers, body = self.request("GET", "/api/tmdb/search?q=Alien")
            self.assertEqual(status, 503)
            urlopen.assert_not_called()
            self.assert_no_secret(LEGACY_SENTINEL, status, headers, body)
            status, headers, body = self.request("GET", "/api/health")
            self.assertFalse(json.loads(body.decode("utf-8"))["tmdb_configured"])
            self.assert_no_secret(LEGACY_SENTINEL, status, headers, body)


class SigtermTests(unittest.TestCase):
    def test_sigterm_exits_cleanly_and_persists_write(self):
        with tempfile.TemporaryDirectory() as tempdir:
            db_path = Path(tempdir) / "review.db"
            port = free_port()
            env = os.environ.copy()
            env["PORT"] = str(port)
            env["PYTHONUNBUFFERED"] = "1"
            env.pop("BASIC_AUTH", None)
            env.pop("TMDB_READ_ACCESS_TOKEN", None)
            process = subprocess.Popen(
                [
                    sys.executable,
                    str(ROOT / "server.py"),
                    "--host",
                    "127.0.0.1",
                    "--db",
                    str(db_path),
                    "--seed-dir",
                    str(ROOT / "seed"),
                    "--pdf",
                    str(ROOT / "seed" / "sources" / "programa-web-MUSOC2027.pdf"),
                ],
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            self.addCleanup(self._cleanup_process, process)
            base = f"http://127.0.0.1:{port}"
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

            deadline = time.monotonic() + 10
            while True:
                if process.poll() is not None:
                    stdout, stderr = process.communicate(timeout=2)
                    self.fail(f"El servidor terminó antes de tiempo: {stdout}\n{stderr}")
                try:
                    with opener.open(base + "/api/health", timeout=1) as response:
                        if response.status == 200:
                            break
                except (urllib.error.URLError, OSError):
                    pass
                if time.monotonic() > deadline:
                    self.fail("El servidor no respondió a tiempo")
                time.sleep(0.1)

            with opener.open(base + "/api/data", timeout=5) as response:
                data = json.loads(response.read().decode("utf-8"))
            film = data["entities"]["films"][0]
            film_id = film["record"]["id"]
            new_title = "Persistido tras SIGTERM"
            body = json.dumps({
                "record": {"title": new_title},
                "reviewStatus": "reviewed",
                "issues": ["revisar sinopsis"],
            }).encode("utf-8")
            put_request = urllib.request.Request(
                f"{base}/api/entities/films/{film_id}",
                data=body,
                method="PUT",
                headers={"Content-Type": "application/json"},
            )
            with opener.open(put_request, timeout=5) as response:
                self.assertEqual(response.status, 200)

            started = time.monotonic()
            process.terminate()
            returncode = process.wait(timeout=3)
            elapsed = time.monotonic() - started
            self.assertEqual(returncode, 0)
            self.assertLess(elapsed, 3)
            stdout, stderr = process.communicate(timeout=2)
            self.assertNotIn("Traceback", stderr)
            self.assertIn("Servidor detenido", stdout)

            connection = sqlite3.connect(db_path)
            try:
                integrity = connection.execute("PRAGMA integrity_check").fetchone()[0]
                journal_mode = connection.execute("PRAGMA journal_mode").fetchone()[0]
            finally:
                connection.close()
            self.assertEqual(integrity, "ok")
            self.assertEqual(journal_mode.lower(), "wal")
            wal_path = Path(str(db_path) + "-wal")
            if wal_path.exists():
                self.assertEqual(wal_path.stat().st_size, 0)

            reopened = ReviewStore(db_path, seed_dir=None)
            try:
                stored = next(
                    item for item in reopened.get_entities()["films"]
                    if item["record"]["id"] == film_id
                )
                self.assertEqual(stored["record"]["title"], new_title)
                self.assertEqual(stored["reviewStatus"], "reviewed")
            finally:
                reopened.close()

    def _cleanup_process(self, process):
        if process.poll() is None:
            process.kill()
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                pass


if __name__ == "__main__":
    unittest.main()
