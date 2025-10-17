#!/usr/bin/env python3

from pathlib import Path
import re
import pandas as pd

# ---------- EDIT THESE ----------
PDF_PATH = r"D:\Downloads\VisionIAS Monthly Current Affairs January 2024 January 2024.pdf"
OUT_XLSX = "visionias_articles.xlsx"
ALSO_CSV = True
# Parsing options (defaults you asked for)
INCLUDE_NEWS_IN_SHORTS = False     # skip "NEWS IN SHORT(S)"
SPLIT_SUBSECTIONS = True           # True = keep 2.3.1 as separate rows
REMOVE_BULLETS = True              # remove bullet symbols
KEEP_PARAGRAPH_BREAKS = True       # keep blank lines between paragraphs
# --------------------------------

# headings like 2.3.1 Title...
HEADING_RE = re.compile(
    r'(?m)^(?P<num>\d+(?:\.\d+)+)\.?\s+(?P<title>[A-Z0-9][A-Z0-9\s\-\(\)\/:&\',\.]+)$'
)

def extract_pdf_text(pdf_path: Path, pdfminer=None) -> str:
    from pdfminer.high_level import extract_text
    return extract_text(str(pdf_path))

def normalize_whitespace(s: str) -> str:
    s = s.replace("\r", "\n")
    s = re.sub(r'\n[ \t]+', '\n', s)
    s = re.sub(r'[ \t]+\n', '\n', s)
    s = re.sub(r'\n{3,}', '\n\n', s)

    out = []
    for line in s.splitlines():
        t = line.strip()
        if not t:
            out.append("")
            continue
        # drop common headers/footers/page numbers
        if (
            "www.visionias.in" in t
            or "©Vision IAS" in t
            or t == "http://www.visionias.in/"
            or re.fullmatch(r'\d{1,3}', t)
        ):
            continue
        out.append(t)
    return "\n".join(out)

def clean_body(body: str, remove_bullets: bool, keep_par_breaks: bool) -> str:
    lines = body.splitlines()
    cleaned = []
    for ln in lines:
        x = ln
        if remove_bullets:
            x = re.sub(r'^\s*[•◦●▪▫\-–—]\s*', '', x)
            x = re.sub(r'^\(\w\)\s+', '', x)     # (a) ...
            x = re.sub(r'^\d+\)\s+', '', x)      # 1) ...
            x = re.sub(r'^\d+\.\s+', '', x)      # 1. ...
        x = re.sub(r'\s{2,}', ' ', x).strip()
        cleaned.append(x)

    if keep_par_breaks:
        out = []
        prev_blank = False
        for x in cleaned:
            if not x:
                if not prev_blank:
                    out.append("")
                prev_blank = True
            else:
                out.append(x)
                prev_blank = False
        return "\n".join(out).strip()
    else:
        return " ".join([x for x in cleaned if x]).strip()

def parse_articles(text: str) -> list[dict]:
    text = normalize_whitespace(text)
    matches = list(HEADING_RE.finditer(text))
    rows = []

    for i, m in enumerate(matches):
        num = m.group("num")
        title = m.group("title").strip()

        title_upper = title.upper()
        is_news_in_shorts = ("NEWS IN SHORT" in title_upper)
        if not INCLUDE_NEWS_IN_SHORTS and is_news_in_shorts:
            continue

        start = m.end()
        end = matches[i + 1].start() if (i + 1) < len(matches) else len(text)
        body_raw = text[start:end].strip()
        body = clean_body(body_raw, REMOVE_BULLETS, KEEP_PARAGRAPH_BREAKS)

        if SPLIT_SUBSECTIONS:
            rows.append({"s_no": f"{num}.", "article_title": title, "article_body": body})
        else:
            parent = ".".join(num.split(".")[:2])  # 2.3.1 -> 2.3
            merged = False
            for r in rows:
                if r["s_no"].rstrip(".") == parent:
                    r["article_body"] += ("\n\n" + f"[{num} {title}]\n" + body)
                    merged = True
                    break
            if not merged:
                rows.append({
                    "s_no": f"{parent}.",
                    "article_title": f"SECTION {parent}",
                    "article_body": f"[{num} {title}]\n{body}"
                })

    return rows

def main():
    pdf_path = Path(PDF_PATH)
    if not pdf_path.exists():
        raise FileNotFoundError(f"PDF not found: {pdf_path}")

    try:
        raw = extract_pdf_text(pdf_path)
    except Exception as e:
        raise RuntimeError(f"Failed to extract text: {e}")

    articles = parse_articles(raw)
    df = pd.DataFrame(articles, columns=["s_no", "article_title", "article_body"])

    # write Excel (use xlsxwriter if available for column widths)
    engine = None
    try:
        import xlsxwriter  # noqa
        engine = "xlsxwriter"
    except Exception:
        engine = None

    if engine:
        with pd.ExcelWriter(OUT_XLSX, engine="xlsxwriter") as writer:
            df.to_excel(writer, index=False, sheet_name="Articles")
            ws = writer.sheets["Articles"]
            ws.set_column(0, 0, 12)    # s_no
            ws.set_column(1, 1, 60)    # title
            ws.set_column(2, 2, 120)   # body
    else:
        # fallback without width tuning
        df.to_excel(OUT_XLSX, index=False, sheet_name="Articles")

    print(f"Saved Excel: {Path(OUT_XLSX).resolve()} (rows: {len(df)})")

    if ALSO_CSV:
        out_csv = Path(OUT_XLSX).with_suffix(".csv")
        df.to_csv(out_csv, index=False)
        print(f"Saved CSV:   {out_csv.resolve()}")

if __name__ == "__main__":
    main()
