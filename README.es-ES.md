# Descargador de PDF

> [English (EN)](./README.md)

Una herramienta CLI asíncrona, rápida y ligera para descargar archivos PDF (y otros documentos como EPUB o ZIP) desde cualquier página web — sin necesidad de editar código.

---

## Características

- **Un solo comando** — pasa cualquier URL de página web (o URL directa de un PDF) desde la terminal.
- **Detección inteligente de enlaces** — detecta automáticamente `<a href>`, `<embed>`, `<iframe>`, `<object>` y visores tipo PDF.js, incluyendo archivos alojados en CDNs externos.
- **Rastreo recursivo** — sigue subpáginas del mismo dominio con `--depth N`.
- **Nombres seguros y reanudación** — decodifica URLs, respeta `Content-Disposition`, evita colisiones, valida cabeceras `%PDF-` y omite archivos ya descargados por defecto.
- **Descargas asíncronas rápidas** — descargas concurrentes con reintentos automáticos, límite de velocidad (`--delay`) y barras de progreso con Rich.
- **Filtros y autenticación flexibles** — `--ext`, `--selector`, `--include`/`--exclude`, `--dry-run`, encabezados personalizados, cookies, `cookies.txt` y salida `--json`.

---

## Inicio Rápido

### Ejecutar sin clonar (recomendado con `uvx` o `pipx`)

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

# Usar un selector CSS personalizado (compatible también con ::attr(href) de Scrapy)
pdf-downloader https://example.com/slides/ --selector 'table a[href$=".pdf"]'

# Descargar desde una lista de URLs en un archivo (una por línea)
pdf-downloader --from-file urls.txt -o ./lote-pdfs

# Páginas con autenticación mediante cabeceras o archivo cookies.txt
pdf-downloader https://portal.example.com/docs/ -H "Authorization: Bearer TOKEN"
pdf-downloader https://portal.example.com/docs/ --cookies-file cookies.txt

# Salida JSON para scripts
pdf-downloader https://example.com/slides/ --json
```

---

## Ejecutar con Docker

Sin necesidad de instalar Python. Los archivos descargados se guardan en `./downloads` en tu equipo:

```bash
# Usando Docker Compose
docker compose run --rm pdf-downloader https://example.com/slides/

# O directamente con Docker
docker build -t pdf-downloader .
docker run --rm -v "$PWD/downloads:/downloads" pdf-downloader https://example.com/slides/
```

---

## ¿Buscas los spiders de Scrapy de la v1?

En la **v2.0.0**, `pdf-downloader` pasó de Scrapy a una CLI asíncrona ligera (`httpx` + `beautifulsoup4` + `rich`) para instalarse rápido y sin complicaciones.

- Los ejemplos de Scrapy y el script legado de Humble Bundle están en [`examples/`](./examples/).
- El código original exacto de la v1.0.0 se conserva en el [release v1.0.0](https://github.com/alaminopu/pdf_downloader/releases/tag/v1.0.0).

---

## Licencia

[GPL-3.0](./LICENSE)
