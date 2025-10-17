import argparse
import csv
import json
import logging
import re
import sqlite3
import time
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple
from urllib.parse import urljoin, urlparse

import dateutil.parser as dateparser
import dateutil.tz as tz
import pandas as pd
import requests
from bs4 import BeautifulSoup
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

# -------------------- CONFIG --------------------
HOME = {
    "indianexpress": "https://indianexpress.com/",
    "moneycontrol":  "https://www.moneycontrol.com/",
}
KOLKATA_TZ = tz.gettz("Asia/Kolkata")

SESSION = requests.Session()
SESSION.headers.update({
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                  "AppleWebKit/537.36 (KHTML, like Gecko) "
                  "Chrome/127.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "Connection": "close",
})

def _mount_retries(sess: requests.Session):
    retry = Retry(
        total=3, connect=3, read=3, backoff_factor=0.6,
        status_forcelist=[429, 500, 502, 503, 504],
        allowed_methods=["GET", "HEAD"]
    )
    adapter = HTTPAdapter(max_retries=retry, pool_connections=50, pool_maxsize=50)
    sess.mount("http://", adapter)
    sess.mount("https://", adapter)

_mount_retries(SESSION)
# ------------------------------------------------


@dataclass
class Article:
    title: str
    author: Optional[str]
    publication_date: str  # ISO8601 UTC
    article_url: str
    content: str


# -------------------- DB ------------------------
def create_schema(con: sqlite3.Connection) -> None:
    con.execute(
        """
        CREATE TABLE IF NOT EXISTS articles (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          title TEXT NOT NULL,
          author TEXT,
          publication_date TEXT NOT NULL,
          article_url TEXT NOT NULL UNIQUE,
          content TEXT NOT NULL
        );
        """
    )
    con.commit()

# ----------------- UTIL PARSERS -----------------
def parse_meta(soup: BeautifulSoup, name=None, prop=None) -> Optional[str]:
    if name:
        el = soup.select_one(f'meta[name="{name}"]')
        return el.get("content") if el and el.get("content") else None
    if prop:
        el = soup.select_one(f'meta[property="{prop}"]')
        return el.get("content") if el and el.get("content") else None
    return None

def parse_jsonld(soup: BeautifulSoup) -> dict:

    out = {"headline": None, "description": None, "datePublished": None, "dateModified": None, "author_names": [], "publisher": None}
    for tag in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(tag.string or "")
        except Exception:
            continue
        objs = data if isinstance(data, list) else [data]
        for obj in objs:
            if not isinstance(obj, dict):
                continue
            out["headline"] = out["headline"] or obj.get("headline")
            out["description"] = out["description"] or obj.get("description")
            out["datePublished"] = out["datePublished"] or obj.get("datePublished")
            out["dateModified"] = out["dateModified"] or obj.get("dateModified")

            def _names(v):
                if not v: return []
                if isinstance(v, str): return [v]
                if isinstance(v, dict): return [v.get("name")] if v.get("name") else []
                if isinstance(v, list):
                    acc = []
                    for x in v: acc += _names(x)
                    return acc
                return []
            out["author_names"] += _names(obj.get("author")) + _names(obj.get("creator"))

            pub = obj.get("publisher")
            if isinstance(pub, dict) and pub.get("name"):
                out["publisher"] = out["publisher"] or pub.get("name")

    out["author_names"] = [re.sub(r"^\s*By\s+","", a, flags=re.I).strip() for a in out["author_names"] if a]
    out["author_names"] = list(dict.fromkeys(out["author_names"]))
    return out

def parse_title_generic(soup: BeautifulSoup) -> Optional[str]:
    for sel in ["h1", "meta[property='og:title']", "meta[name='twitter:title']", "title"]:
        el = soup.select_one(sel)
        if not el:
            continue
        v = el.get("content") if el.name == "meta" else el.get_text(strip=True)
        if v:
            return v
    return None

def parse_author_generic(soup: BeautifulSoup) -> Optional[str]:
    for sel in [
        'meta[name="author"]',
        'meta[property="article:author"]',
        '[itemprop="author"] [itemprop="name"]',
        '[rel="author"]',
        '.author, .ieauthor, .byline, .story-byline, .posted-by',
        '.article_author a', '.article_author',
        '[itemprop="author"]',
    ]:
        el = soup.select_one(sel)
        if el:
            v = el.get("content") if el.name == "meta" else el.get_text(" ", strip=True)
            if v:
                v = re.sub(r"^\s*By\s+","", v, flags=re.I).strip()
                v = re.sub(r"\s*\|\s*.*$", "", v).strip()
                if v:
                    return v
    j = parse_jsonld(soup)
    if j.get("author_names"):
        return ", ".join(j["author_names"])
    return None

def parse_author_moneycontrol(soup: BeautifulSoup) -> Optional[str]:
    for sel in [
        ".article_author a", ".article_author",
        ".author_name a", ".author_name",
        'meta[name="author"]', 'meta[property="article:author"]'
    ]:
        el = soup.select_one(sel)
        if el:
            v = el.get("content") if el.name == "meta" else el.get_text(" ", strip=True)
            if v:
                v = re.sub(r"^\s*By\s+", "", v, flags=re.I).strip()
                v = re.sub(r"\s*\|\s*.*$", "", v).strip()
                if v:
                    return v
    j = parse_jsonld(soup)
    if j.get("author_names"):
        return ", ".join(j["author_names"])
    return None

def dt_from_any(val: Optional[str]) -> Optional[datetime]:
    if not val:
        return None
    try:
        d = dateparser.parse(val)
        if not d.tzinfo:
            d = d.replace(tzinfo=KOLKATA_TZ)
        return d.astimezone(timezone.utc)
    except Exception:
        return None

def parse_datetime_generic(soup: BeautifulSoup) -> Optional[datetime]:
    for sel in [
        'meta[property="article:published_time"]',
        'meta[name="article:published_time"]',
        'meta[name="pubdate"]',
        'meta[itemprop="datePublished"]',
        'time[datetime]',
    ]:
        el = soup.select_one(sel)
        if el:
            val = el.get("content") or el.get("datetime")
            d = dt_from_any(val)
            if d:
                return d
    j = parse_jsonld(soup)
    return dt_from_any(j.get("datePublished"))

def _parse_mc_date_text(txt: str) -> Optional[datetime]:

    if not txt:
        return None
    txt = re.sub(r"\bUpdated\s*[:\-]\s*", "", txt, flags=re.I).strip()
    # normalize separators
    txt = txt.replace("|", "/").replace("•", "/")

    # try a few patterns
    patterns = [
        r"([A-Za-z]{3,9}\s+\d{1,2},\s+\d{4})\s*/\s*([\d:]{3,8}\s*[AP]M?\s*IST)",
        r"([A-Za-z]{3,9}\s+\d{1,2},\s+\d{4})\s+([\d:]{3,8}\s*[AP]M?\s*IST)",
        r"([A-Za-z]{3,9}\s+\d{1,2},\s+\d{4})",  # date only
    ]
    for pat in patterns:
        m = re.search(pat, txt, flags=re.I)
        if not m:
            continue
        if len(m.groups()) == 2:
            dpart, tpart = m.group(1), m.group(2)
            # remove IST label for parsing, we’ll add tz below
            tpart_clean = re.sub(r"\s*IST\s*$", "", tpart, flags=re.I).strip()
            cand = f"{dpart} {tpart_clean}"
        else:
            cand = m.group(1)
        try:
            d = dateparser.parse(cand)
            if not d:
                continue
            if not d.tzinfo:
                d = d.replace(tzinfo=KOLKATA_TZ)  # assume IST
            return d.astimezone(timezone.utc)
        except Exception:
            continue
    return None

def parse_datetime_moneycontrol(soup: BeautifulSoup) -> Optional[datetime]:
    # 1) Meta first (fast)
    for sel in [
        'meta[property="article:published_time"]',
        'meta[name="article:published_time"]',
        'meta[name="publish_date"]',
        'meta[name="publishdate"]',
        'meta[name="publish-date"]',
        'meta[itemprop="datePublished"]',
    ]:
        el = soup.select_one(sel)
        if el:
            val = el.get("content") or el.get("datetime")
            d = dt_from_any(val)
            if d: return d

    # 2) Visible schedule/byline blocks
    for sel in [
        ".article_schedule", ".article-schedule", ".content_datetime",
        ".article_info", ".article_meta", ".article-date", "#content_datetime",
    ]:
        el = soup.select_one(sel)
        if el:
            txt = el.get_text(" ", strip=True)
            d = _parse_mc_date_text(txt)
            if d: return d

    # 3) <time datetime> element anywhere
    t = soup.select_one("time[datetime]")
    if t:
        d = dt_from_any(t.get("datetime"))
        if d: return d

    # 4) JSON-LD fallback
    j = parse_jsonld(soup)
    return dt_from_any(j.get("datePublished"))


def clean_content_blocks(soup: BeautifulSoup) -> None:
    for rm_sel in [
        ".read-more", ".related", ".also-read", ".author-bio", ".social", ".share",
        ".wp-caption", ".inline-share", ".newsletter", ".tags", ".story-tags",
        ".mrec", ".ad", ".advertisement", ".article_social", ".story_share"
    ]:
        for bad in soup.select(rm_sel):
            bad.decompose()

def parse_content_generic(soup: BeautifulSoup, body_selectors: List[str]) -> Optional[str]:
    containers = []
    for sel in body_selectors:
        containers += soup.select(sel)
    if not containers:
        containers = soup.select("article, main, #main, .main, .container") or [soup]

    clean_content_blocks(soup)

    paras, seen = [], set()
    for box in containers:
        for node in box.find_all(["p", "h2", "li"]):
            txt = node.get_text(" ", strip=True)
            if not txt:
                continue
            if re.search(r"\b(Read More|Click here)\b", txt, flags=re.I):
                continue
            if re.search(r"\bis (a|an) (Senior|Deputy|Principal)?\s*.* with The Indian Express\b", txt, flags=re.I):
                continue
            if len(txt) < 25 and not txt.endswith("."):
                continue
            if txt in seen:
                continue
            seen.add(txt)
            paras.append(txt)

    content = "\n\n".join(paras).strip()
    return content or None

# --------------- SITE-SPECIFIC BITS -------------
MC_ARTICLE_RE = re.compile(r"^/news/business/[a-z0-9\-/]+-\d{5,}\.html$", re.I)

def get_homepage(site: str) -> BeautifulSoup:
    url = HOME[site]
    resp = SESSION.get(url, timeout=(8, 15))
    resp.raise_for_status()
    return BeautifulSoup(resp.text, "lxml")

MC_EXCLUDE_PATTERNS = (
    "/liveblog", "-liveblog-",  # live updates templates (structure often different)
)

def homepage_business_links(site: str, soup: BeautifulSoup) -> Iterable[str]:
    seen = set()
    for a in soup.select("a[href]"):
        href = a.get("href", "").strip()
        if not href:
            continue
        href = urljoin(HOME[site], href)
        parsed = urlparse(href)
        if parsed.scheme not in {"http", "https"}:
            continue
        host = parsed.netloc.lower()
        path = parsed.path

        if site == "indianexpress":
            if "indianexpress.com" not in host:
                continue
            if not path.startswith("/article/business/"):
                continue
            if any(seg in path for seg in ("/photos/", "/video/")):
                continue


        else:  # moneycontrol

            if "moneycontrol.com" not in host:
                continue

            p = path.rstrip("/")

            if not MC_ARTICLE_RE.match(p):
                continue

            # exclude liveblogs etc.

            if any(ex in p for ex in MC_EXCLUDE_PATTERNS):
                continue

        if href not in seen:
            seen.add(href)
            yield href

def fetch_amp_variant(url: str) -> Optional[BeautifulSoup]:

    candidates = []

    if "?" in url:
        candidates.append(url + "&outputType=amp")
    else:
        candidates.append(url + "?outputType=amp")

    if not url.rstrip("/").endswith("/amp"):
        candidates.append(url.rstrip("/") + "/amp")

    for amp_url in candidates:
        try:
            r = SESSION.get(amp_url, timeout=(8, 15))
            if r.status_code == 200 and len(r.text) > 5000:
                return BeautifulSoup(r.text, "lxml")
        except Exception:
            continue
    return None

def fetch_article(site: str, url: str, dump_bad_html: bool = False) -> Tuple[Optional[Article], List[str]]:
    try:
        r = SESSION.get(url, timeout=(8, 15))
        r.raise_for_status()
    except KeyboardInterrupt:
        raise
    except Exception as e:
        logging.warning("Fetch failed %s: %s", url, e)
        return None, ["network"]

    soup = BeautifulSoup(r.text, "lxml")

    # detect paywalls quickly (skip to save time)
    if site == "moneycontrol":
        if soup.select_one(".proPaywall, .paywall, #paywall"):
            return None, ["paywall"]

    title = parse_title_generic(soup)
    date_dt = parse_datetime_moneycontrol(soup) if site == "moneycontrol" else parse_datetime_generic(soup)
    author = parse_author_moneycontrol(soup) if site == "moneycontrol" else parse_author_generic(soup)

    if site == "indianexpress":
        body_selectors = [
            "article", ".ie--article-body", ".story", ".story__content",
            ".article-body", ".full-details", ".native-story-content",
            ".content-area", "#pcl-full-content",
        ]
    else:
        body_selectors = [
            "#contentdata",
            "#article-main .article_content",
            ".article_content",
            ".content_wrapper .article_content",
            ".arti-flow", ".articlePage .content_block", "article"
        ]
    content = parse_content_generic(soup, body_selectors)

    # If date or content missing on MC, try AMP once
    tried_amp = False
    if site == "moneycontrol" and (not date_dt or not content):
        amp_soup = fetch_amp_variant(url)
        tried_amp = True
        if amp_soup:
            if not date_dt:
                date_dt = parse_datetime_moneycontrol(amp_soup) or parse_datetime_generic(amp_soup)
            if not content:
                content = parse_content_generic(amp_soup, ["article", ".article_content", "#contentdata"])
            if not title:
                title = parse_title_generic(amp_soup)
            if not author:
                author = parse_author_moneycontrol(amp_soup) or parse_author_generic(amp_soup)

    missing = []
    if not title:   missing.append("title")
    if not content: missing.append("content")
    if not date_dt: missing.append("publication_date")
    if missing:
        logging.info(
            "Missing fields for %s -> %s%s",
            url, ", ".join(missing),
            " (after AMP)" if tried_amp else ""
        )
        if dump_bad_html:
            safe = re.sub(r"[^a-zA-Z0-9]+", "_", url)[:120]
            Path("output/bad_html").mkdir(parents=True, exist_ok=True)
            Path("output/bad_html", f"{safe}.html").write_text(soup.prettify(), encoding="utf-8")
        return None, missing

    time.sleep(0.35)  # be gentle

    iso_utc = date_dt.astimezone(timezone.utc).isoformat()
    art = Article(
        title=title.strip(),
        author=(author.strip() if author else None),
        publication_date=iso_utc,
        article_url=url,
        content=content.strip(),
    )
    return art, []

# ---------------- SAVE & FILTER -----------------
def save_article(con: sqlite3.Connection, art: Article) -> bool:
    try:
        con.execute(
            """
            INSERT INTO articles (title, author, publication_date, article_url, content)
            VALUES (?, ?, ?, ?, ?)
            """,
            (art.title, art.author, art.publication_date, art.article_url, art.content),
        )
        con.commit()
        return True
    except sqlite3.IntegrityError:
        logging.info("Duplicate URL skipped: %s", art.article_url)
        return False
    except Exception as e:
        logging.exception("DB insert failed for %s: %s", art.article_url, e)
        return False

def date_matches(iso_utc: str, target_date_ist: datetime) -> bool:
    dt = dateparser.parse(iso_utc)
    ist = dt.astimezone(KOLKATA_TZ)
    return ist.date() == target_date_ist.date()

def within_days_ist(iso_utc: str, days: int) -> bool:
    dt_utc = dateparser.parse(iso_utc)
    ist = dt_utc.astimezone(KOLKATA_TZ)
    now_ist = datetime.now(timezone.utc).astimezone(KOLKATA_TZ)
    delta = now_ist.date() - ist.date()
    return 0 <= delta.days <= days

# -------------------- RUN -----------------------
def run(
    site: str,
    db_path: str,
    target_date: Optional[str] = None,
    no_date_filter: bool = False,
    since_days: Optional[int] = None,
    max_links: Optional[int] = None,
    dump_bad_html: bool = False,
) -> Tuple[int, int, List[Dict[str, str]], List[Dict[str, str]], Dict[str, int]]:
    """
    Returns (found_count, saved_count, saved_articles, skipped_list, missing_counts)
    """
    if target_date:
        target = datetime.strptime(target_date, "%Y-%m-%d").replace(tzinfo=KOLKATA_TZ)
    else:
        now_utc = datetime.now(timezone.utc)
        target = now_utc.astimezone(KOLKATA_TZ)

    con = sqlite3.connect(db_path)
    create_schema(con)

    soup = get_homepage(site)
    links = list(homepage_business_links(site, soup))
    if max_links is not None:
        links = links[:max_links]
    logging.info("Found %d /business/ article links on %s homepage", len(links), site)

    found = 0
    saved = 0
    saved_articles: List[Dict[str, str]] = []
    skipped: List[Dict[str, str]] = []
    miss_counter = Counter()

    for url in links:
        art, miss = fetch_article(site, url, dump_bad_html=dump_bad_html)
        if not art:
            skipped.append({"url": url, "reason": ("missing: " + ", ".join(miss)) if miss else "unknown"})
            miss_counter.update(miss or ["unknown"])
            continue

        found += 1

        if no_date_filter:
            should_save = True
        elif since_days is not None:
            should_save = within_days_ist(art.publication_date, since_days)
        else:
            should_save = date_matches(art.publication_date, target)

        if should_save:
            if save_article(con, art):
                saved += 1
                saved_articles.append({
                    "title": art.title,
                    "author": art.author,
                    "publication_date": art.publication_date,
                    "article_url": art.article_url,
                    "content": art.content
                })
        else:
            logging.info("Date mismatch (skip): %s", url)

    con.close()
    return found, saved, saved_articles, skipped, dict(miss_counter)

# ------------------- MAIN -----------------------
def main():
    parser = argparse.ArgumentParser(
        description="Business homepage scraper (IndianExpress / Moneycontrol) → SQLite (+ Excel + skipped report)"
    )
    parser.add_argument("--site", choices=["indianexpress", "moneycontrol"], default="indianexpress",
                        help="Which site to scrape (default: indianexpress)")
    parser.add_argument("--date", help="Filter articles by IST date (YYYY-MM-DD). Default: today.")
    parser.add_argument("--since-days", type=int, default=None,
                        help="Save only articles from the last N days (IST).")
    parser.add_argument("--no-date-filter", action="store_true",
                        help="Disable date filtering and save all parsed articles.")
    parser.add_argument("--max-links", type=int, default=None,
                        help="Process at most N links from homepage (debug/testing).")
    parser.add_argument("--dump-bad-html", action="store_true",
                        help="Save HTML of pages that fail field validation to output/bad_html/")
    parser.add_argument("--db",   default="output/scraped.db", help="SQLite DB path. Default: output/scraped.db")
    parser.add_argument("--log",  default="output/run.log",    help="Log file path. Default: output/run.log")
    parser.add_argument("--xlsx", default="output/articles.xlsx",
                        help="Excel output path for rows saved in this run. Default: output/articles.xlsx")
    parser.add_argument("--skipped-csv", default="output/skipped.csv",
                        help="CSV report of skipped URLs and reasons. Default: output/skipped.csv")
    args = parser.parse_args()

    # Ensure directories for log/db/xlsx/skipped exist
    Path(args.log).parent.mkdir(parents=True, exist_ok=True)
    Path(args.db).parent.mkdir(parents=True, exist_ok=True)
    Path(args.xlsx).parent.mkdir(parents=True, exist_ok=True)
    Path(args.skipped_csv).parent.mkdir(parents=True, exist_ok=True)
    if args.dump_bad_html:
        Path("output/bad_html").mkdir(parents=True, exist_ok=True)

    # Logging
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        handlers=[logging.FileHandler(args.log, encoding="utf-8"), logging.StreamHandler()]
    )

    try:
        found, saved, saved_articles, skipped, miss_counts = run(
            site=args.site,
            db_path=args.db,
            target_date=args.date,
            no_date_filter=args.no_date_filter,
            since_days=args.since_days,
            max_links=args.max_links,
            dump_bad_html=args.dump_bad_html
        )
        logging.info("Done. Parsed articles: %d; saved to DB: %d", found, saved)

        # Excel export (only what we saved in this run)
        if saved_articles:
            df = pd.DataFrame(saved_articles, columns=[
                "title", "author", "publication_date", "article_url", "content"
            ])
            with pd.ExcelWriter(args.xlsx, engine="openpyxl") as writer:
                df.to_excel(writer, index=False, sheet_name="Articles")
                ws = writer.sheets["Articles"]
                from openpyxl.styles import Alignment
                header_idx = {c: i+1 for i,c in enumerate(df.columns)}
                for col_name in ["content"]:
                    if col_name in header_idx:
                        col = header_idx[col_name]
                        for row in ws.iter_rows(min_col=col, max_col=col, min_row=2, max_row=ws.max_row):
                            for cell in row:
                                cell.alignment = Alignment(wrap_text=True)
                ws.column_dimensions["A"].width = 40  # title
                ws.column_dimensions["B"].width = 26  # author
                ws.column_dimensions["C"].width = 22  # publication_date
                ws.column_dimensions["D"].width = 60  # article_url
            logging.info("Excel written: %s (rows: %d)", args.xlsx, len(df))
        else:
            logging.info("No rows saved in this run — Excel not written.")

        # Skipped report
        with open(args.skipped_csv, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=["url", "reason"])
            writer.writeheader()
            writer.writerows(skipped)
        logging.info("Skipped report: %s (rows: %d)", args.skipped_csv, len(skipped))

        if miss_counts:
            logging.info("Missing fields summary: %s", miss_counts)

    except Exception:
        logging.exception("Fatal error")
        raise


if __name__ == "__main__":
    main()
