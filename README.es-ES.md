# Descargador de PDF

[![CI](https://github.com/alaminopu/pdf_downloader/actions/workflows/ci.yml/badge.svg)](https://github.com/alaminopu/pdf_downloader/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/alaminopu/pdf_downloader)](https://github.com/alaminopu/pdf_downloader/releases/latest)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](https://www.python.org/downloads/)
[![License: GPL-3.0](https://img.shields.io/badge/license-GPL--3.0-green.svg)](./LICENSE)

> [English (EN)](./README.md)

Una herramienta CLI asíncrona, rápida y ligera para descargar archivos PDF (y otros documentos como EPUB o ZIP) desde cualquier página web — sin necesidad de editar código.

---

## Características

- **Un solo comando** — pasa cualquier URL de página web (o URL directa de un PDF) desde la terminal.
- **Detección inteligente de enlaces** — detecta automáticamente `<a href>`, `<embed>`, `<iframe>`, `<object>` y visores tipo PDF.js, incluyendo archivos alojados en CDNs externos.
- **Rastreo recursivo** — sigue subpáginas del mismo dominio con `--depth N`.
- **Nombres seguros y reanudación** — decodifica URLs, respeta `Content-Disposition`, conserva nombres con puntos (como IDs de arXiv `2401.12345.pdf`), evita colisiones/traversal, valida cabeceras `%PDF-` y omite archivos ya descargados por defecto.
- **Descargas asíncronas rápidas** — descargas concurrentes con reintentos automáticos, límite de velocidad compartido (`--delay`), escrituras atómicas `.part`, límites de tamaño (`--min-size` / `--max-size`), `--keep-structure` y barras de progreso con Rich.
- **Filtros, JS y autenticación segura** — `--ext`, `--selector`, `--include`/`--exclude`, `--dry-run`, soporte opcional `--js` (Playwright) para páginas con JavaScript, entrada por stdin (`--from-file -`), manifiesto SHA-256 (`--manifest`), cabeceras y cookies restringidas al origen inicial, `cookies.txt` y salida `--json`.

---

## Inicio Rápido

### Ejecutar sin clonar (recomendado con `uvx`)

```bash
uvx --from git+https://github.com/alaminopu/pdf_downloader.git pdf-downloader https://example.com/slides/
```

### Instalar con `pip`

```bash
pip install git+https://github.com/alaminopu/pdf_downloader.git
```

O instalar localmente desde el repositorio clonado:

```bash
git clone https://github.com/alaminopu/pdf_downloader.git
cd pdf_downloader
pip install .
```

### Ejecutar

```bash
pdf-downloader https://example.com/slides/
```

Por defecto, los archivos descargados se guardan en `./downloads`.

---

## Ejemplos Comunes

```bash
# Ver los archivos detectados antes de descargar
pdf-downloader https://example.com/slides/ --dry-run

# Guardar en una carpeta específica
pdf-downloader https://example.com/slides/ -o ./apuntes

# Rastrear subpáginas a 1 nivel de profundidad (mismo dominio)
pdf-downloader https://example.com/course/ --depth 1 -o ./curso-pdfs

# Descargar tanto PDF como EPUB
pdf-downloader https://example.com/books/ --ext pdf,epub

# Filtrar URLs con expresiones regulares
pdf-downloader https://example.com/docs/ --include 'capitulo-\d+' --exclude 'borrador'

# Usar un selector CSS personalizado (omite --ext; compatible con ::attr(href) de Scrapy)
pdf-downloader https://example.com/slides/ --selector 'table a[href$=".pdf"]'

# Descargar desde una lista de URLs en un archivo (una por línea)
pdf-downloader --from-file urls.txt -o ./lote-pdfs

# Páginas con autenticación mediante cabeceras o archivo cookies.txt
pdf-downloader https://portal.example.com/docs/ -H "Authorization: Bearer TOKEN"
pdf-downloader https://portal.example.com/docs/ --cookies-file cookies.txt

# Salida JSON para scripts
pdf-downloader https://example.com/slides/ --json

# Descargar formularios públicos específicos (ejemplo real: formularios 1040 del IRS)
pdf-downloader https://www.irs.gov/forms-instructions --include '1040' -o ./irs-1040

# Descargar artículos de arXiv directamente (conserva IDs con puntos como 1706.03762.pdf)
pdf-downloader https://arxiv.org/pdf/1706.03762 https://arxiv.org/pdf/2303.08774 -o ./articulos

# Rastreo recursivo respetuoso con límite de velocidad para servidores universitarios
pdf-downloader https://university.edu/cs101/ --depth 2 --max-pages 50 -c 2 --delay 1.5 -o ./cs101

# Descarga concurrente rápida con mayor timeout y reintentos para archivos grandes
pdf-downloader https://example.com/reports/ -c 10 --timeout 60 --retries 5 -o ./informes

# Reanudar una descarga interrumpida (omite existentes por defecto) o sobrescribir todo
pdf-downloader https://example.com/slides/ -o ./apuntes
pdf-downloader https://example.com/slides/ -o ./apuntes --overwrite

# Descargar desde varias páginas web en un solo comando
pdf-downloader https://example.com/2025/ https://example.com/2026/ -o ./informes-anuales

# Enviar cookies en línea y un User-Agent personalizado
pdf-downloader https://intranet.example.com/docs/ --cookie "session_id=abc123" --user-agent "Mozilla/5.0"

# Descargar desde un servidor interno con certificado TLS autofirmado
pdf-downloader https://internal.corp.local/manuals/ --insecure -o ./manuales

# Descargar varios formatos de documentos y presentaciones (PDF, PPTX, DOCX, ZIP)
pdf-downloader https://example.com/workshop/ --ext pdf,pptx,docx,zip -o ./taller

# Automatización con jq y modo silencioso para tareas cron (los errores siguen saliendo por stderr)
pdf-downloader https://example.com/docs/ --json | jq '.files[] | select(.status == "failed")'
pdf-downloader https://example.com/daily-reports/ -o ./informes-diarios --quiet

# Conservar estructura de carpetas, limitar tamaños y guardar manifiesto SHA-256
pdf-downloader https://example.com/course/ --depth 1 --keep-structure \
  --min-size 10KB --max-size 50MB --manifest ./downloads/manifest.json

# Leer URLs desde stdin
cat urls.txt | pdf-downloader --from-file - -o ./piped-pdfs

# Páginas renderizadas con JavaScript (requiere: pip install 'pdf-downloader[js]' && playwright install chromium)
pdf-downloader https://spa.example.com/docs/ --js -o ./spa-pdfs
```

---

## Ejecutar con Docker

Sin necesidad de instalar Python. Los archivos descargados se guardan en `./downloads` en tu equipo:

```bash
# Ejecutar la imagen precompilada desde GitHub Container Registry (sin clonar)
mkdir -p downloads
docker run --rm --user "$(id -u):$(id -g)" -v "$PWD/downloads:/downloads" \
  ghcr.io/alaminopu/pdf_downloader:latest https://example.com/slides/

# O usando Docker Compose desde el repositorio clonado
docker compose run --rm pdf-downloader https://example.com/slides/
```

---

## Opciones de la CLI

| Opción | Por defecto | Descripción |
| --- | --- | --- |
| `URL [URL ...]` | — | Una o más URLs de páginas web o archivos directos |
| `-f, --from-file PATH` | — | Leer URLs desde un archivo o `-` para stdin (una por línea, ignora `#`) |
| `-o, --output DIR` | `./downloads` | Carpeta de salida (también configurable con `PDF_DOWNLOADER_OUTPUT`) |
| `--keep-structure` | desactivado | Conservar estructura de dominio y carpetas dentro de la salida |
| `-e, --ext EXT` | `pdf` | Extensiones a descargar, separadas por comas o repetidas (ej. `pdf,epub`) |
| `-s, --selector CSS` | auto | Selector CSS personalizado para extraer enlaces (omite `--ext`) |
| `-d, --depth N` | `0` | Profundidad de rastreo recursivo en el mismo dominio |
| `--max-pages N` | `100` | Número máximo de páginas HTML a rastrear con `--depth > 0` |
| `--include REGEX` | — | Descargar solo URLs que coincidan con el patrón |
| `--exclude REGEX` | — | Omitir URLs que coincidan con el patrón |
| `--min-size SIZE` | — | Omitir archivos menores que `SIZE` (ej. `10KB`, `1MB`) |
| `--max-size SIZE` | — | Omitir archivos mayores que `SIZE` (ej. `50MB`, `1GB`) |
| `--js` | desactivado | Renderizar páginas en Chromium con Playwright (`pdf-downloader[js]`) |
| `--manifest PATH` | — | Guardar manifiesto JSON (URL, ruta, tamaño, SHA-256) en `PATH` |
| `-c, --concurrency N` | `5` | Número de descargas concurrentes |
| `--delay SEC` | `0` | Espera en segundos entre el inicio de cada solicitud |
| `--timeout SEC` | `30` | Tiempo máximo de espera por solicitud HTTP |
| `--retries N` | `3` | Reintentos ante errores de red o respuestas 5xx |
| `--overwrite` | desactivado | Sobrescribir archivos existentes en lugar de omitirlos |
| `--no-verify-content` | desactivado | Desactivar la validación de cabecera PDF / páginas HTML |
| `--insecure` | desactivado | Desactivar verificación TLS/SSL |
| `-H, --header "K: V"` | — | Cabecera HTTP personalizada (repetible; solo en el mismo origen) |
| `--cookie "K=V"` | — | Cookie personalizada (repetible; limitada al dominio inicial) |
| `--cookies-file PATH` | — | Cargar cookies desde un archivo Netscape `cookies.txt` |
| `--user-agent UA` | `pdf-downloader/...` | Cabecera `User-Agent` personalizada |
| `-n, --dry-run` | desactivado | Listar archivos encontrados sin descargarlos |
| `-q, --quiet` | desactivado | Ocultar barras de progreso y mensajes que no sean errores |
| `--json` | desactivado | Mostrar resumen estructurado en formato JSON |
| `-V, --version` | — | Mostrar versión y salir |

---

## ¿Buscas los spiders de Scrapy de la v1?

En la **v2.0.0**, `pdf-downloader` pasó de Scrapy a una CLI asíncrona ligera (`httpx` + `beautifulsoup4` + `rich`) para instalarse rápido y sin complicaciones.

- Los ejemplos de Scrapy y el script legado de Humble Bundle están en [`examples/`](./examples/).
- El código original exacto de la v1.0.0 se conserva en el [release v1.0.0](https://github.com/alaminopu/pdf_downloader/releases/tag/v1.0.0).

---

## Desarrollo

```bash
pip install -e ".[dev]"
ruff check src tests examples
pytest -v
```

## Licencia

[GPL-3.0](./LICENSE)
