# Examples

## Save **all** homepage business articles (no date filter)
docker run --rm -it -v "${PWD}/output:/app/output" news-scraper:local \
  python /app/news_scraper.py --no-date-filter

## Save only last **N days** (IST)
docker run --rm -it -v "${PWD}/output:/app/output" news-scraper:local \
  python /app/news_scraper.py --since-days 3

## Save for a specific **IST date**
docker run --rm -it -v "${PWD}/output:/app/output" news-scraper:local \
  python /app/news_scraper.py --date 2025-10-16

## Target **Moneycontrol**
docker run --rm -it -v "${PWD}/output:/app/output" news-scraper:local \
  python /app/news_scraper.py --site moneycontrol --no-date-filter --max-links 40 \
  --dump-bad-html --skipped-csv /app/output/skipped_mc.csv

# Outputs
- `output/scraped.db` → SQLite database with table `articles`
- `output/articles.xlsx` → Excel of rows saved **this run**
- `output/skipped.csv` → (optional) why a URL was skipped
- `output/run.log` → log file with INFO lines for duplicates/missing fields

# Verify results

## Quick SQL (sqlite3 CLI)
sqlite3 output/scraped.db "
  .mode markdown
  SELECT COUNT(*) AS total FROM articles;
  SELECT id, title, publication_date FROM articles ORDER BY id DESC LIMIT 5;
"

## With pandas (Python)
python - <<'PY'
import sqlite3, pandas as pd
con = sqlite3.connect("output/scraped.db")
print(pd.read_sql_query("SELECT COUNT(*) AS total FROM articles", con))
q1 = "SELECT id, title FROM articles WHERE article_url LIKE '%indianexpress.com%' ORDER BY id DESC LIMIT 10"
q2 = "SELECT id, title FROM articles WHERE article_url LIKE '%moneycontrol.com%' ORDER BY id DESC LIMIT 10"
print(pd.read_sql_query(q1, con).to_string(index=False))
print(pd.read_sql_query(q2, con).to_string(index=False))
con.close()
PY

# Docker Compose (optional)
# docker-compose.yml
version: "3.9"
services:
  scraper:
    build: .
    image: news-scraper:local
    volumes:
      - ./output:/app/output
    command: ["python", "/app/news_scraper.py", "--no-date-filter", "--max-links", "40"]

## Run with compose
docker compose up --build
# (Outputs go to ./output)

# Project structure
.
├─ news_scraper.py
├─ requirements.txt
├─ Dockerfile
├─ docker-compose.yml
├─ .dockerignore
├─ README.md
└─ output/
   ├─ scraped.db
   ├─ articles.xlsx
   ├─ skipped.csv        # if generated
   └─ run.log            # if enabled

# Implementation notes
- **Requests + BeautifulSoup** for static HTML (fast).
- **Date parsing**: meta tags → JSON-LD → visible date text.
- **Moneycontrol**: tries `?outputType=amp`/`/amp` fallback to extract missing date/content.
- **De-dup**: unique index on `article_url` (duplicates logged, not re-inserted).
- **Filtering**: default keeps **today’s IST** articles; override with flags above.

# Error handling
- Network/HTTP errors are caught and logged; those URLs appear in `skipped.csv`.
- Pages missing `title`/`content`/`publication_date` are skipped with reason.
- AMP fallback used for Moneycontrol when date/content missing.

# Known limitations
- Page structures may change; selectors may need updates.
- Paywalled pages are skipped.
- Homepage only; does not paginate older articles.

# License
For recruitment evaluation only.
