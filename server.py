"""Docker-ready review application for MUSOC 2027 with SQLite and JSON/ODS exchange."""
from __future__ import annotations

import argparse
import base64
import binascii
import concurrent.futures
import hmac
import json
import mimetypes
import os
import re
import signal
import sys
import threading
import traceback
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from exchange import (
    build_json_backup,
    build_ods_workbook,
    id_fields_from_schema,
    parse_json_backup,
    parse_ods_import,
    timestamped_filename,
)
from storage import (
    AUX_FILES,
    ENTITY_FILES,
    ENTITY_ORDER,
    StorageError,
    ReviewStore,
    collection_key,
    load_json,
)
from validate_data import EXTERNAL_IMAGE_ISSUE, is_external_image, validate

APP_DIR = Path(__file__).resolve().parent
SCHEMA_PATH = APP_DIR / "schemas.json"
STATIC_DIR = APP_DIR / "static"
DEFAULT_DB_PATH = APP_DIR / "data" / "review.db"
DEFAULT_SEED_DIR = APP_DIR / "seed"
DEFAULT_PDF_PATH = DEFAULT_SEED_DIR / "sources" / "programa-web-MUSOC2027.pdf"
MAX_UPDATE_BYTES = 2 * 1024 * 1024
MAX_IMPORT_BYTES = 64 * 1024 * 1024
WRITE_LOCK = threading.Lock()
TMDB_CREDITS_CACHE = {}
TMDB_CREDITS_LOCK = threading.Lock()
BASIC_AUTH_REALM = 'Basic realm="MUSOC Review"'
TMDB_UPSTREAM_ERROR = "TMDB request failed"
REDACTED = "[REDACTED]"


def parse_basic_auth(raw):
    """Return (username, password) or None when BASIC_AUTH is unset/empty."""
    if raw is None or raw == "":
        return None
    if ":" not in raw:
        raise ValueError("debe tener formato usuario:contraseña")
    username, password = raw.split(":", 1)
    if not username or not password:
        raise ValueError("usuario y contraseña no pueden estar vacíos")
    return username, password


def redact_secrets(text, secrets=None):
    """Remove secret values, HTTP auth headers and api_key parameters from text."""
    if text is None:
        return text
    text = str(text)
    if secrets is None:
        values = []
        for name in ("TMDB_READ_ACCESS_TOKEN", "BASIC_AUTH", "TMDB_API_KEY"):
            value = os.environ.get(name, "")
            if value:
                values.append(value)
                stripped = value.strip()
                if stripped and stripped != value:
                    values.append(stripped)
        basic_auth = os.environ.get("BASIC_AUTH", "")
        if basic_auth:
            try:
                username, password = parse_basic_auth(basic_auth)
            except ValueError:
                pass
            else:
                values.extend([username, password])
        secrets = values
    for secret in sorted(
        {str(value) for value in secrets if value}, key=len, reverse=True
    ):
        text = text.replace(secret, REDACTED)
    text = re.sub(
        r"(?i)((?:Authorization\s*:\s*)?(?:Bearer|Basic)\s+)[^\s,;]+",
        lambda match: match.group(1) + REDACTED,
        text,
    )
    text = re.sub(
        r"(?i)(api_key=)[^&\s'\"]+",
        lambda match: match.group(1) + REDACTED,
        text,
    )
    return text


def safe_print(message, file=None):
    print(redact_secrets(message), file=file or sys.stdout)


def warn_legacy_tmdb_env():
    legacy = os.environ.get("TMDB_API_KEY", "").strip()
    current = os.environ.get("TMDB_READ_ACCESS_TOKEN", "").strip()
    if legacy and not current:
        safe_print(
            "Aviso: TMDB_API_KEY está definido pero ya no se usa; "
            "define TMDB_READ_ACCESS_TOKEN con el API Read Access Token "
            "(autenticación Bearer).",
            file=sys.stderr,
        )


def normalized_person_name(value):
    decomposed = unicodedata.normalize("NFKD", value or "").encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", " ", decomposed.lower()).strip()


def person_names_match(target, candidate):
    left = normalized_person_name(target)
    right = normalized_person_name(candidate)
    if not left or not right:
        return False
    if left == right:
        return True
    left_tokens = set(left.split())
    right_tokens = set(right.split())
    return left_tokens.issubset(right_tokens) or right_tokens.issubset(left_tokens)


def schema_entities(schema):
    return {entity["id"]: entity for entity in schema["entities"]}


def clean_value(field, value):
    kind = field["type"]
    nullable = field.get("nullable", False)
    if kind == "number":
        return None if value in (None, "") else float(value)
    if kind == "integer":
        if value in (None, ""):
            if nullable:
                return None
            raise ValueError(f"{field['key']} requiere un número entero")
        return int(value)
    if kind == "boolean":
        if isinstance(value, bool):
            return value
        if value in (0, 1):
            return bool(value)
        raise ValueError(f"{field['key']} debe ser booleano")
    if kind in {"array", "relations"}:
        if value is None:
            return []
        if not isinstance(value, list):
            raise ValueError(f"{field['key']} debe ser una lista")
        return [str(item).strip() for item in value if str(item).strip()]
    if value is None:
        return None if nullable else ""
    if not isinstance(value, str):
        value = str(value)
    value = value.strip()
    if value == "" and nullable:
        return None
    return value


class ReviewHandler(BaseHTTPRequestHandler):
    server_version = "MusocReviewSQLite/1.0"

    @property
    def store(self):
        return self.server.store

    @property
    def schema(self):
        return self.server.schema

    def send_json(self, status, payload, headers=None):
        if isinstance(payload, dict) and "error" in payload:
            payload = dict(payload)
            payload["error"] = redact_secrets(payload["error"])
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if getattr(self, "command", "") != "HEAD":
            self.wfile.write(body)

    def _auth_valid(self, expected):
        header = self.headers.get("Authorization", "")
        if not isinstance(header, str):
            return False
        parts = header.strip().split(None, 1)
        if len(parts) != 2 or parts[0].lower() != "basic":
            return False
        try:
            decoded = base64.b64decode(parts[1].strip(), validate=True).decode("utf-8")
        except (binascii.Error, ValueError, UnicodeDecodeError):
            return False
        if ":" not in decoded:
            return False
        username, password = decoded.split(":", 1)
        expected_username, expected_password = expected
        user_ok = hmac.compare_digest(
            username.encode("utf-8"), expected_username.encode("utf-8")
        )
        password_ok = hmac.compare_digest(
            password.encode("utf-8"), expected_password.encode("utf-8")
        )
        return bool(user_ok and password_ok)

    def require_auth(self):
        expected = getattr(self.server, "basic_auth", None)
        if not expected:
            return True
        if self._auth_valid(expected):
            return True
        self.send_json(
            401,
            {"error": "Autenticación requerida"},
            headers={"WWW-Authenticate": BASIC_AUTH_REALM},
        )
        return False

    def health_payload(self):
        return {
            "ok": True,
            "storage": "sqlite",
            "dbPath": str(self.store.db_path),
            "tmdb_configured": bool(os.environ.get("TMDB_READ_ACCESS_TOKEN", "").strip()),
        }

    def send_download(self, body, filename, content_type):
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def send_file(self, path):
        try:
            body = path.read_bytes()
        except OSError:
            self.send_error(404)
            return
        content_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        if content_type.startswith("text/") or content_type in {"application/javascript", "application/json"}:
            content_type += "; charset=utf-8"
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def send_pdf(self):
        try:
            data = self.server.pdf_path.read_bytes()
        except OSError:
            self.send_error(404)
            return
        total = len(data)
        start, end = 0, total - 1
        status_code = 200
        range_header = self.headers.get("Range", "")
        if range_header.startswith("bytes=") and total:
            spec = range_header[6:].split(",")[0].strip()
            first, _, last = spec.partition("-")
            try:
                if first == "":
                    length = int(last)
                    start = max(0, total - length)
                else:
                    start = int(first)
                    end = int(last) if last else total - 1
                if start > end or start >= total or start < 0:
                    self.send_error(416)
                    return
                end = min(end, total - 1)
                status_code = 206
            except ValueError:
                start, end = 0, total - 1
        chunk = data[start:end + 1]
        self.send_response(status_code)
        self.send_header("Content-Type", "application/pdf")
        self.send_header("Content-Disposition", 'inline; filename="programa-web-MUSOC2027.pdf"')
        self.send_header("Accept-Ranges", "bytes")
        if status_code == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{total}")
        self.send_header("Content-Length", str(len(chunk)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(chunk)

    def do_GET(self):
        parsed = urlsplit(self.path)
        route = parsed.path
        if route == "/api/health":
            self.send_json(200, self.health_payload())
            return
        if not self.require_auth():
            return
        if route == "/api/data":
            self.handle_data()
            return
        if route == "/api/schema":
            self.send_json(200, self.schema)
            return
        if route == "/api/export/json":
            self.handle_export_json()
            return
        if route == "/api/export/ods":
            self.handle_export_ods()
            return
        if route == "/api/source-page":
            self.handle_source_page(parse_qs(parsed.query))
            return
        if route == "/api/tmdb/search":
            self.handle_tmdb_search(parse_qs(parsed.query))
            return
        if route in {"/sources/programa-web-MUSOC2027.pdf", "/api/source-pdf"}:
            self.send_pdf()
            return
        if route in {"/", "/index.html"}:
            self.send_file(STATIC_DIR / "index.html")
            return
        if route.startswith("/static/"):
            relative = unquote(route[len("/static/"):])
            target = (STATIC_DIR / relative).resolve()
            if STATIC_DIR.resolve() not in target.parents and target != STATIC_DIR.resolve():
                self.send_error(403)
                return
            self.send_file(target)
            return
        self.send_error(404)

    def do_HEAD(self):
        route = urlsplit(self.path).path
        if route == "/api/health":
            self.send_json(200, self.health_payload())
            return
        if not self.require_auth():
            return
        self.send_error(501, "Unsupported method")

    def _unsupported_method(self):
        if not self.require_auth():
            return
        self.send_error(501, "Unsupported method")

    def __getattr__(self, name):
        if name.startswith("do_"):
            return self._unsupported_method
        raise AttributeError(name)

    def do_POST(self):
        if not self.require_auth():
            return
        parsed = urlsplit(self.path)
        if parsed.path == "/api/import":
            self.handle_import(parse_qs(parsed.query))
            return
        self.send_error(404)

    def do_PUT(self):
        if not self.require_auth():
            return
        parsed = urlsplit(self.path)
        parts = [unquote(part) for part in parsed.path.strip("/").split("/")]
        if len(parts) != 4 or parts[0] != "api" or parts[1] != "entities":
            self.send_error(404)
            return
        self.handle_update(parts[2], parts[3])

    def handle_data(self):
        self.send_json(200, self.store.get_data(self.schema.get("schemaVersion", 1)))

    def handle_export_json(self):
        backup = build_json_backup(self.store, self.schema.get("schemaVersion", 1))
        body = (json.dumps(backup, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        filename = timestamped_filename("musoc-review", "json")
        self.send_download(body, filename, "application/json; charset=utf-8")

    def handle_export_ods(self):
        body = build_ods_workbook(self.store, self.schema)
        filename = timestamped_filename("musoc-review", "ods")
        self.send_download(body, filename, "application/vnd.oasis.opendocument.spreadsheet")

    def handle_import(self, query):
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = 0
        if length <= 0 or length > MAX_IMPORT_BYTES:
            self.send_json(400, {"error": "Archivo ausente o demasiado grande (máximo 64 MB)"})
            return
        body = self.rfile.read(length)
        format_name = ((query.get("format") or [""])[0] or "").strip().lower()
        filename = self.headers.get("X-Filename", "")
        if format_name in {"", "auto"}:
            suffix = Path(filename).suffix.lower()
            if suffix == ".json":
                format_name = "json"
            elif suffix == ".ods":
                format_name = "ods"
            elif body.startswith(b"PK"):
                format_name = "ods"
            elif body.lstrip().startswith((b"{", b"[")):
                format_name = "json"
        if format_name not in {"json", "ods"}:
            self.send_json(400, {"error": "Formato no reconocido; usa JSON o ODS"})
            return
        try:
            if format_name == "json":
                collections, aux = parse_json_backup(body)
            else:
                collections, aux = parse_ods_import(body, self.schema)
            with WRITE_LOCK:
                self.store.replace_all(collections, aux)
        except (StorageError, ValueError) as error:
            self.send_json(400, {"error": str(error)})
            return
        except Exception as error:
            self.send_json(500, {"error": f"No se pudo importar: {error}"})
            return
        data = self.store.get_entities()
        errors, warnings = validate(data)
        counts = {entity_type: len(data.get(entity_type, [])) for entity_type in ENTITY_ORDER}
        self.send_json(200, {
            "ok": True,
            "format": format_name,
            "counts": counts,
            "validation": {
                "errors": len(errors),
                "warnings": len(warnings),
                "sampleErrors": errors[:10],
                "sampleWarnings": warnings[:10],
            },
        })

    def handle_source_page(self, query):
        url = (query.get("url") or [""])[0]
        if not url:
            self.send_json(400, {"error": "Falta el parámetro url"})
            return
        inventory = self.store.get_aux("sourceInventory")
        if not inventory:
            self.send_json(404, {"error": "No existe el inventario de fuentes en la base de datos"})
            return
        page = next((item for item in inventory.get("pages", []) if item.get("url") == url), None)
        if not page:
            self.send_json(404, {"error": "URL no encontrada en el inventario"})
            return
        self.send_json(200, {
            "url": page.get("url"),
            "status": page.get("status"),
            "title": page.get("title"),
            "text": page.get("text", ""),
            "links": page.get("links", []),
            "images": page.get("images", []),
            "iframes": page.get("iframes", []),
        })

    def handle_tmdb_search(self, query):
        search_query = (query.get("q") or [""])[0].strip()
        if not search_query:
            self.send_json(400, {"error": "Falta el parámetro q"})
            return
        token = os.environ.get("TMDB_READ_ACCESS_TOKEN", "").strip()
        if not token:
            self.send_json(
                503,
                {"error": "Falta TMDB_READ_ACCESS_TOKEN en el entorno del servidor (TMDB API Read Access Token, autenticación Bearer)."},
            )
            return
        year_raw = (query.get("year") or [""])[0].strip()
        year = year_raw if re.fullmatch(r"\d{4}", year_raw) else ""
        requested_directors = [name.strip() for name in query.get("director", []) if name.strip()]
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
            "User-Agent": "MUSOCReview/1.0",
        }

        def api_url(path, params=None):
            params = params or {}
            url = f"https://api.themoviedb.org/3{path}"
            if params:
                url += f"?{urllib.parse.urlencode(params)}"
            return url

        def get_json(url):
            request = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(request, timeout=15) as response:
                return json.loads(response.read().decode("utf-8"))

        def fetch_credits(movie_id):
            cache_key = str(movie_id)
            with TMDB_CREDITS_LOCK:
                cached = TMDB_CREDITS_CACHE.get(cache_key)
            if cached is not None:
                return movie_id, cached
            try:
                data = get_json(api_url(f"/movie/{movie_id}/credits"))
                names = [
                    person.get("name")
                    for person in data.get("crew", [])
                    if person.get("job") == "Director" and person.get("name")
                ]
            except Exception:
                names = []
            with TMDB_CREDITS_LOCK:
                TMDB_CREDITS_CACHE[cache_key] = names
            return movie_id, names

        base_params = {
            "query": search_query,
            "language": "es-ES",
            "include_adult": "false",
            "page": "1",
        }
        year_fallback = False
        try:
            search_params = dict(base_params)
            if year:
                search_params["year"] = year
            payload = get_json(api_url("/search/movie", search_params))
            if year and not (payload.get("results") or []):
                year_fallback = True
                payload = get_json(api_url("/search/movie", base_params))
        except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, OSError, ValueError):
            self.send_json(502, {"error": TMDB_UPSTREAM_ERROR})
            return
        except Exception:
            self.send_json(502, {"error": TMDB_UPSTREAM_ERROR})
            return
        raw_results = (payload.get("results") or [])[:20]
        director_map = {}
        if requested_directors:
            ids = [item.get("id") for item in raw_results[:12] if item.get("id")]
            if ids:
                with concurrent.futures.ThreadPoolExecutor(max_workers=5) as pool:
                    for movie_id, names in pool.map(fetch_credits, ids):
                        director_map[str(movie_id)] = names
        results = []
        for index, item in enumerate(raw_results):
            poster_path = item.get("poster_path")
            release_year = (item.get("release_date") or "")[:4] or None
            directors = director_map.get(str(item.get("id")), [])
            director_match = bool(
                requested_directors
                and directors
                and any(
                    person_names_match(target, director)
                    for target in requested_directors
                    for director in directors
                )
            )
            year_match = bool(year) and release_year == year
            results.append({
                "tmdbId": item.get("id"),
                "title": item.get("title") or item.get("original_title") or "",
                "originalTitle": item.get("original_title") or "",
                "year": release_year,
                "overview": item.get("overview") or "",
                "posterUrl": f"https://image.tmdb.org/t/p/w200{poster_path}" if poster_path else None,
                "tmdbUrl": f"https://www.themoviedb.org/movie/{item.get('id')}",
                "voteAverage": item.get("vote_average"),
                "originalLanguage": item.get("original_language"),
                "directors": directors,
                "directorMatch": director_match,
                "yearMatch": year_match,
                "_index": index,
            })
        results.sort(key=lambda item: (
            -1 if item["directorMatch"] else 0,
            -1 if item["yearMatch"] else 0,
            item["_index"],
        ))
        for result in results:
            result.pop("_index", None)
        self.send_json(200, {
            "query": search_query,
            "year": year or None,
            "directors": requested_directors,
            "yearFallback": year_fallback,
            "totalResults": payload.get("total_results", len(results)),
            "results": results,
        })

    def handle_update(self, entity_type, entity_id):
        if entity_type not in ENTITY_FILES:
            self.send_json(404, {"error": "Tipo de entidad desconocido"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = 0
        if length <= 0 or length > MAX_UPDATE_BYTES:
            self.send_json(400, {"error": "Cuerpo JSON ausente o demasiado grande"})
            return
        try:
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            self.send_json(400, {"error": f"JSON no válido: {error}"})
            return
        schema_entity = schema_entities(self.schema).get(entity_type)
        if not schema_entity:
            self.send_json(404, {"error": "Esquema de entidad desconocido"})
            return
        filename, collection = ENTITY_FILES[entity_type]
        with WRITE_LOCK:
            collections = self.store.get_collections()
            items = collections[entity_type].get(collection, [])
            id_field = schema_entity.get("idField", "id")
            item = next((entry for entry in items if entry.get("record", {}).get(id_field) == entity_id), None)
            if not item:
                self.send_json(404, {"error": "Registro no encontrado"})
                return
            record_payload = payload.get("record") or {}
            if not isinstance(record_payload, dict):
                self.send_json(400, {"error": "record debe ser un objeto"})
                return
            try:
                for field in schema_entity.get("fields", []):
                    if field.get("readonly"):
                        continue
                    key = field["key"]
                    if key in record_payload:
                        item["record"][key] = clean_value(field, record_payload[key])
                meta_payload = payload.get("meta") or {}
                if isinstance(meta_payload, dict):
                    allowed_meta = {field["key"]: field for field in schema_entity.get("metaFields", [])}
                    for key, value in meta_payload.items():
                        if key in allowed_meta:
                            item[key] = clean_value(allowed_meta[key], value)
                    for key, field in allowed_meta.items():
                        if key not in meta_payload and key not in item:
                            item[key] = None
            except (ValueError, TypeError, OverflowError) as error:
                self.send_json(400, {"error": str(error)})
                return
            allowed_statuses = {status["id"] for status in self.schema.get("statuses", [])}
            status = payload.get("reviewStatus", item.get("reviewStatus"))
            if status not in allowed_statuses:
                self.send_json(400, {"error": "Estado de revisión no válido"})
                return
            item["reviewStatus"] = status
            issues = payload.get("issues", item.get("issues", []))
            if not isinstance(issues, list):
                self.send_json(400, {"error": "issues debe ser una lista"})
                return
            cleaned_issues = []
            for issue in issues:
                text = str(issue).strip()
                if text and text not in cleaned_issues:
                    cleaned_issues.append(text)
            if entity_type in {"films", "people"}:
                external_image = is_external_image(item["record"].get("imageUrl"))
                if external_image and EXTERNAL_IMAGE_ISSUE not in cleaned_issues:
                    cleaned_issues.append(EXTERNAL_IMAGE_ISSUE)
                elif not external_image and EXTERNAL_IMAGE_ISSUE in cleaned_issues:
                    cleaned_issues = [issue for issue in cleaned_issues if issue != EXTERNAL_IMAGE_ISSUE]
            item["issues"] = cleaned_issues
            if entity_type == "screenings":
                try:
                    # Allow incremental repairs of unrelated pre-existing errors.
                    prior_data = self.store.get_entities()
                    prior, _ = validate(prior_data)
                    data = self.store.get_entities()
                    data["screenings"] = items
                    record = item["record"]
                    venue = next(
                        (
                            v["record"]
                            for v in data["venues"]
                            if v["record"]["id"] == record.get("venueId")
                        ),
                        None,
                    )
                    if not venue:
                        raise ValueError("Sede desconocida")
                    record.update(
                        venue=venue["name"],
                        locality=venue["locality"],
                        priceCurrency="EUR" if record.get("accessType") == "paid" else None,
                    )
                    errors, _ = validate(data)
                    blocking = [
                        error for error in errors
                        if error.startswith(f"screenings/{entity_id}:") or error not in prior
                    ]
                    if blocking:
                        raise ValueError(" · ".join(blocking[:3]))
                except (OSError, ValueError, OverflowError) as error:
                    self.send_json(400, {"error": str(error)})
                    return
            try:
                self.store.save_item(entity_type, item)
            except KeyError:
                self.send_json(404, {"error": "Registro no encontrado"})
                return
        self.send_json(200, {"item": item})

    def log_message(self, fmt, *args):
        safe_print("%s - %s" % (self.address_string(), fmt % args))


def import_directory(store, directory):
    directory = Path(directory)
    collections = {}
    for entity_type in ENTITY_ORDER:
        filename, _ = ENTITY_FILES[entity_type]
        path = directory / filename
        if not path.exists():
            raise StorageError(f"No existe {path}")
        collections[entity_type] = load_json(path)
    aux = {}
    for name, filename in AUX_FILES.items():
        path = directory / filename
        if path.exists():
            aux[name] = load_json(path)
    store.replace_all(collections, aux)
    return {entity_type: len(store.get_entities()[entity_type]) for entity_type in ENTITY_ORDER}


class ReviewHTTPServer(ThreadingHTTPServer):
    daemon_threads = False
    block_on_close = True

    def handle_error(self, request, client_address):
        safe_print(
            f"Error atendiendo una petición: {traceback.format_exc().rstrip()}",
            file=sys.stderr,
        )


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8765")))
    parser.add_argument("--db", type=Path, default=DEFAULT_DB_PATH, help="Ruta del archivo SQLite")
    parser.add_argument("--seed-dir", type=Path, default=DEFAULT_SEED_DIR)
    parser.add_argument("--pdf", type=Path, default=DEFAULT_PDF_PATH)
    parser.add_argument("--import-dir", type=Path, help="Importar candidate JSON de un directorio tipo build/")
    parser.add_argument("--import-only", action="store_true", help="Salir tras importar --import-dir")
    parser.add_argument("--open", action="store_true", help="Abrir la aplicación en el navegador")
    return parser.parse_args(argv)


def main():
    args = parse_args()
    try:
        basic_auth = parse_basic_auth(os.environ.get("BASIC_AUTH", ""))
    except ValueError as error:
        safe_print(f"BASIC_AUTH no es válido: {error}", file=sys.stderr)
        return 1
    warn_legacy_tmdb_env()
    schema = load_json(SCHEMA_PATH)
    try:
        store = ReviewStore(
            args.db.resolve(),
            seed_dir=args.seed_dir.resolve(),
            id_fields=id_fields_from_schema(schema),
        )
    except (StorageError, ValueError, OSError) as error:
        safe_print(f"No se pudo inicializar la base de datos: {error}", file=sys.stderr)
        return 1
    server = None
    try:
        if args.import_dir:
            try:
                counts = import_directory(store, args.import_dir)
            except (StorageError, ValueError, OSError) as error:
                safe_print(f"No se pudo importar el directorio: {error}", file=sys.stderr)
                return 1
            safe_print(f"Datos importados desde {args.import_dir.resolve()}: {counts}")
            if args.import_only:
                return 0
        server = ReviewHTTPServer((args.host, args.port), ReviewHandler)
        server.store = store
        server.schema = schema
        server.pdf_path = args.pdf.resolve()
        server.basic_auth = basic_auth
        url = f"http://{args.host}:{args.port}/"
        safe_print(f"Revisión MUSOC 2027 en {url}")
        safe_print(f"Base de datos SQLite: {store.db_path}")
        if args.open:
            webbrowser.open(url)

        stop_event = threading.Event()
        previous_handlers = {}

        def request_stop(signum, frame):
            stop_event.set()

        for signal_name in ("SIGTERM", "SIGINT"):
            signum = getattr(signal, signal_name, None)
            if signum is None:
                continue
            try:
                previous_handlers[signum] = signal.signal(signum, request_stop)
            except (OSError, ValueError):
                pass
        worker = threading.Thread(
            target=server.serve_forever,
            kwargs={"poll_interval": 0.1},
            name="musoc-http",
            daemon=True,
        )
        worker.start()
        try:
            stop_event.wait()
        except KeyboardInterrupt:
            stop_event.set()
        finally:
            server.shutdown()
            worker.join(timeout=5)
            for signum, handler in previous_handlers.items():
                try:
                    signal.signal(signum, handler)
                except (OSError, ValueError):
                    pass
        safe_print("\nServidor detenido")
        return 0
    finally:
        if server is not None:
            server.server_close()
        store.close()


if __name__ == "__main__":
    sys.exit(main())
