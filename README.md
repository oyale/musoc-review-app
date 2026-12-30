# MUSOC 2027 · Revisión de datos (Docker + SQLite)

Versión independiente de la app de revisión de datos de MUSOC 2027. Conserva la
interfaz de edición por entidades (películas, actividades, personas, sedes y
pases), la vista agrupada de **Incidencias** (por ejemplo, todas las películas
con `poster-missing`), la navegación persistente anterior/siguiente dentro de
cada grupo de incidencias, los enlaces a IMDb, el PDF del programa y la búsqueda
en TMDB, y añade:

- almacenamiento persistente en **SQLite** (`/data/review.db`);
- **exportación e importación JSON** de respaldo completo;
- **exportación e importación ODS** para editar las colecciones en LibreOffice
  Calc;
- imagen Docker con proceso no root, volumen `/data` y healthcheck.

El directorio es autocontenido: no necesita los scripts ni los datos de la app
original para arrancar. La base de datos se crea y se siembra la primera vez
desde `seed/` (42 películas, 23 actividades, 33 personas, 20 sedes y 31 pases al
preparar esta versión).

## Arranque con Docker

```bash
docker build -t musoc-review:local .
docker run --rm -p 8765:8765 -v musoc-review-data:/data musoc-review:local
```

Abre <http://127.0.0.1:8765/>. El volumen `musoc-review-data` conserva la base
de datos entre reinicios y reconstrucciones; sin volumen, cada contenedor nuevo
se inicializa con las semillas.

Para usar la búsqueda de películas en TMDB (opcional), pasa un **TMDB API Read
Access Token**; las peticiones usan autenticación Bearer en la cabecera
`Authorization` y nunca se incluye en la URL:

```bash
docker run --rm -p 8765:8765 -v musoc-review-data:/data \
  -e TMDB_READ_ACCESS_TOKEN=tu_read_access_token musoc-review:local
```

Para proteger la interfaz y la API con HTTP Basic Auth (opcional; `/api/health`
sigue siendo público):

```bash
docker run --rm -p 8765:8765 -v musoc-review-data:/data \
  -e BASIC_AUTH=usuario:contraseña musoc-review:local
```

O con Compose (si tu instalación incluye `docker compose`):

```bash
docker compose up -d --build
docker compose logs -f review
```

`docker-compose.yml` también lee `BASIC_AUTH` y `TMDB_READ_ACCESS_TOKEN` del
entorno o de un archivo `.env` junto al compose. La app funciona sin esas
variables; sin token, la búsqueda TMDB responde `503` indicando que falta
configurarlo.

## Despliegue en Railway

El `Dockerfile` del repositorio se puede desplegar directamente en Railway.
Configura el servicio con:

- **1 réplica**.
- **Persistent Volume** montado en `/data` (allí se guarda `/data/review.db`).
- Variables de entorno:
  - `RAILWAY_RUN_UID=0` para que el volumen sea escribible por el usuario no
    root de la imagen (`USER musoc`);
  - `BASIC_AUTH=usuario:contraseña` (opcional);
  - `TMDB_READ_ACCESS_TOKEN` (opcional; TMDB API Read Access Token, Bearer).
- **Healthcheck Path**: `/api/health`.
- **Serverless (App Sleeping)** activado.

El servidor escucha en `0.0.0.0` y toma el puerto de la variable `PORT` que
inyecta Railway (en local usa `8765` por defecto). El `HEALTHCHECK` de la
imagen también respeta `PORT`. El apagado por `SIGTERM`/`SIGINT` es ordenado:
espera a las peticiones activas, cierra SQLite y trunca el WAL.

Comprobación rápida:

```bash
curl http://127.0.0.1:8765/api/health
# {"ok": true, "storage": "sqlite", "dbPath": "/data/review.db"}
```

La redacción de secretos se aplica a errores y diagnósticos, nunca a los datos
de la API: un usuario o contraseña de `BASIC_AUTH` que coincida con texto real
(por ejemplo, `musoc`) no debe sustituir ese texto en la interfaz. Si una
versión anterior mostró `[REDACTED]` en campos como `imageUrl`, `pageUrl` o
`synopsisSource`, actualiza la imagen. Si además se guardaron cambios desde la
interfaz con esa versión, esos campos pueden haberse persistido ya con
`[REDACTED]`; conviene revisar el respaldo JSON o la base y reimportar los
valores originales.

## Importar y exportar

Los controles están en la barra superior de la interfaz:

- **Exportar JSON**: descarga un respaldo completo con formato
  `musoc-review-backup`, versión 1, fecha, las cinco colecciones (con sus
  metadatos y el orden de los registros) y los auxiliares `filmReview` y
  `sourceInventory` si existen.
- **Exportar ODS**: descarga un libro con una hoja por colección (`films`,
  `activities`, `people`, `venues`, `screenings`) y una hoja `_info` con el
  formato, la versión y los metadatos de colección.
- **Importar…**: acepta `.json` u `.ods`, sustituye **todos** los datos
  candidatos en una única transacción y recarga la interfaz. Antes de importar
  avisa de que se reemplazarán los datos actuales; si hay cambios sin guardar,
  pide confirmación y la importación descarta el borrador.

La importación valida la estructura, los IDs y los campos obligatorios del
formato. Si el archivo está corrupto o no tiene la estructura esperada,
responde con error y **no deja la base de datos a medias**. Después de importar
devuelve los recuentos y un resumen de la validación editorial: los errores o
avisos previos del validador (por ejemplo, campos pendientes de confirmar) no
impiden cargar los datos, para poder seguir reparándolos de forma incremental.
El ODS no transporta `filmReview` ni `sourceInventory`: al importarlo se
conservan los auxiliares que ya haya en la base. Para llevarlos a otra
instalación o restaurarlos usa el respaldo JSON.

### Actualizar una instalación existente con los datos originales

Las semillas de `seed/` solo se copian al crear una base vacía. Si el volumen
Docker ya contiene una base SQLite, reconstruir la imagen no actualiza sus
datos. Para sustituirla por los candidatos y auxiliares actuales de `build/`
—por ejemplo, después de modificar los originales— usa la importación completa
desde línea de comandos (equivale a importar el respaldo JSON, pero leyendo el
directorio de candidatos):

```bash
docker run --rm --user 0:0 -v musoc-review-data:/data \
  -v "$PWD/../build:/import:ro" musoc-review:local \
  --db /data/review.db --import-dir /import --import-only
```

El `--user 0:0` de este comando puntual permite leer el directorio montado aunque
los archivos originales tengan permisos `600` (el contenedor normal sigue
ejecutándose como `musoc`). La importación es transaccional y conserva campos
desconocidos y auxiliares
(`film-review.json` y `source-inventory.json`). Ten en cuenta que reemplaza
cualquier edición hecha dentro de la app Docker; exporta antes un respaldo JSON
si quieres conservarla. Para una instalación nueva basta con reconstruir la
imagen con las semillas sincronizadas.

### Formato del respaldo JSON

```json
{
  "format": "musoc-review-backup",
  "version": 1,
  "exportedAt": "2026-12-30T12:00:00Z",
  "application": "MUSOC 2027 · Revisión de datos",
  "collections": {
    "films": { "schemaVersion": 1, "sourceGeneratedAt": "...", "films": [ ... ] },
    "activities": { "...": "..." },
    "people": { "...": "..." },
    "venues": { "...": "..." },
    "screenings": { "...": "..." }
  },
  "filmReview": { "schemaVersion": 1, "films": [ ... ] },
  "sourceInventory": { "pages": [ ... ] }
}
```

Cada elemento de una colección conserva su `record`, `reviewStatus`, `issues` y
los metadatos de procedencia desconocidos para el editor. La importación acepta
también el formato `{ "schemaVersion": 1, "entities": { ... }, "filmReview": [...] }`
que sirve `/api/data`, y documentos por entidad con la lista bajo la clave de la
colección.

### Formato del ODS

Cada hoja de entidad tiene dos filas de cabecera:

1. etiquetas legibles para personas;
2. claves estables que usa la importación: `record.<campo>` para los campos del
   registro (incluidos los que no aparecen en el esquema, como
   `record.priceCurrency` o `record.venue` en pases), `_reviewStatus`,
   `_issues` y `envelope.<clave>` para los metadatos del candidato.

Reglas para editar en LibreOffice Calc:

- No cambies el nombre de las hojas ni la segunda fila de claves. Puedes editar
  las etiquetas de la primera fila y los datos de las filas siguientes.
- Los valores de `_reviewStatus` válidos son `needs-review`, `autoverified` y
  `reviewed`.
- Las listas, relaciones y objetos se exportan como JSON (`["Ana", "Luis"]`,
  `{"clave": "valor"}`) para conservar el viaje de ida y vuelta. En campos de
  texto que son lista también se admite escribirlos separados por `·`, por
  ejemplo `Ana · Luis`. Las incidencias (`_issues`) admiten JSON o texto
  separado por `·` o comas.
- Las celdas vacías se interpretan como valor ausente o `null`; en los campos
  de metadatos opcionales vacío equivale a no informado.
- No añadas columnas con claves sin prefijo `record.` o `envelope.`: la
  importación las rechaza, igual que una hoja de entidad ausente. Las columnas
  adicionales `record.<campo>` se conservan como campos desconocidos del
  registro. La hoja `_info` es necesaria para conservar los metadatos de
  colección.
- El ODS se puede abrir, guardar y reimportar desde LibreOffice; el lector usa
  solo la biblioteca estándar de Python (ZIP + XML), sin `odfpy`.

Las hojas se exportan con los campos del esquema más cualquier clave adicional
observada en los registros, de modo que los datos de procedencia no se pierden.

## Desarrollo y pruebas locales

Requisitos: Python 3.10+ (la imagen usa 3.12). No hay dependencias externas.

```bash
python3 server.py --db data/review.db
python3 -m unittest discover -s tests -v
```

Opciones útiles del servidor:

```text
--host 0.0.0.0        interfaz de escucha (por defecto 0.0.0.0)
--port 8765           puerto (por defecto toma la variable PORT o 8765)
--db data/review.db   archivo SQLite
--seed-dir seed       directorio de candidatos iniciales
--pdf ...             PDF del programa servido en /sources/programa-web-MUSOC2027.pdf
--import-dir DIR      importar candidatos desde un directorio
--import-only         salir después de importar
--open                abrir el navegador al arrancar
```

Rutas HTTP principales: `GET /api/health`, `GET /api/data`, `GET /api/schema`,
`GET /api/export/json`, `GET /api/export/ods`, `POST /api/import?format=json|ods`,
`PUT /api/entities/<tipo>/<id>`, `GET /api/source-page?url=...`,
`GET /api/tmdb/search?q=...` y `GET /sources/programa-web-MUSOC2027.pdf`.

Las pruebas cubren SQLite (siembra, persistencia, transacciones), round-trip
JSON y ODS, rutas HTTP y, si `libreoffice` está instalado, el guardado del ODS
desde LibreOffice y su reimportación. Las pruebas de LibreOffice se omiten
automáticamente si el binario no está disponible.

## Estructura

```text
Dockerfile            imagen python:3.12-slim, usuario musoc, /data
docker-compose.yml    servicio review + volumen review-data
server.py             servidor HTTP estándar y rutas de la API
storage.py            ReviewStore sobre SQLite (colecciones, entidades, auxiliares)
exchange.py           respaldo JSON y libro ODS (construcción y lectura)
ods.py                lector/escritor ODS con ZIP/XML de la biblioteca estándar
validate_data.py      contrato y validación editorial de los datos
schemas.json          campos y metadatos editables de la interfaz
static/               interfaz de revisión (HTML/CSS/JS)
seed/                 candidatos y auxiliares iniciales + PDF del programa
tests/                pruebas unittest
```

## Notas de migración

Respecto a `data-review-app/`, esta versión sustituye la escritura de los JSON de
`build/` por SQLite como fuente de verdad: las semillas se copian a `seed/` y
solo se leen al crear una base vacía. La API de lectura/edición y la interfaz
son compatibles; se añaden las rutas de exportación/importación y `/api/health`.
El respaldo JSON conserva todos los campos y auxiliares; el ODS está pensado
para revisión tabular y el JSON es el formato recomendado para copias íntegras.
