#!/usr/bin/env python3
"""Scrape Dragon Games board-game catalog snapshots into SQLite."""

from __future__ import annotations

import argparse
import html
import json
import re
import sqlite3
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlparse, urlunparse, parse_qsl
from urllib.request import Request, urlopen


DEFAULT_CATALOG_URL = "https://www.dragongames.ro/jocuri"
DEFAULT_DB_PATH = "dragongames_boardgames.sqlite3"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125 Safari/537.36"
)


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def page_url(base_url: str, page_number: int) -> str:
    parsed = urlparse(base_url)
    query = dict(parse_qsl(parsed.query, keep_blank_values=True))
    if page_number <= 1:
        query.pop("p", None)
    else:
        query["p"] = str(page_number - 1)
    return urlunparse(parsed._replace(query=urlencode(query)))


def fetch(url: str, timeout: int, retries: int) -> str:
    print("I have entered fetch function.")
    last_error: Exception | None = None
    for attempt in range(1, retries + 1):
        try:
            request = Request(url, headers={"User-Agent": USER_AGENT})
            with urlopen(request, timeout=timeout) as response:
                charset = response.headers.get_content_charset() or "utf-8"
                return response.read().decode(charset, "replace")
        except (HTTPError, URLError, TimeoutError) as exc:
            last_error = exc
            if attempt < retries:
                time.sleep(min(2**attempt, 10))
    raise RuntimeError(f"Failed to fetch {url}: {last_error}")


def clean_text(value: str | None) -> str | None:
    if value is None:
        return None
    text = re.sub(r"<[^>]+>", " ", value)
    text = html.unescape(text)
    text = re.sub(r"\s+", " ", text).strip()
    return text or None


def parse_price(value: str | int | float | None) -> float | None:
    if value is None:
        return None
    text = str(value)
    match = re.search(r"\d[\d.\s]*(?:,\d+|\.\d+)?", text)
    if not match:
        return None
    number = match.group(0).replace(" ", "")
    if "," in number:
        number = number.replace(".", "").replace(",", ".")
    try:
        return round(float(number), 2)
    except ValueError:
        return None


def parse_total_pages(html_text: str) -> int:
    print("I have entered parse_total_pages")
    pages = [int(page) + 1 for page in re.findall(r"[?&]p=(\d+)", html_text)]
    product_total = re.search(r"Afiseaza:\s*\d+-\d+\s+din\s+(\d+)\s+produse", html_text)
    if product_total:
        total = int(product_total.group(1))
        pages.append((total + 23) // 24)
    return max(pages, default=1)


def product_blocks(html_text: str) -> Iterable[str]:
    starts = [match.start() for match in re.finditer(r'<div\s+class="product-box\b', html_text)]
    for index, start in enumerate(starts):
        end = starts[index + 1] if index + 1 < len(starts) else len(html_text)
        yield html_text[start:end]


def extract_json_prices(block: str) -> tuple[float | None, float | None, str | None]:
    match = re.search(r"data-Gomag='([^']+)'", block)
    if not match:
        return None, None, None
    try:
        data = json.loads(html.unescape(match.group(1)))
    except json.JSONDecodeError:
        return None, None, None

    currency = "Lei" if "Lei_price" in data or "Lei_final_price" in data else None
    original_price = parse_price(data.get("Lei_price"))
    discounted_price = parse_price(data.get("Lei_final_price"))
    return original_price, discounted_price, currency


def extract_fallback_prices(block: str) -> tuple[float | None, float | None, str | None]:
    original_match = re.search(r'<s[^>]*class="[^"]*price-full[^"]*"[^>]*>(.*?)</s>', block, re.S)
    final_match = re.search(r'<span[^>]*class="[^"]*final-price[^"]*"[^>]*>(.*?)</span>', block, re.S)
    if not final_match:
        final_match = re.search(r'<span[^>]*class="[^"]*text-main[^"]*"[^>]*>(.*?)</span>', block, re.S)

    original = parse_price(clean_text(original_match.group(1)) if original_match else None)
    final = parse_price(clean_text(final_match.group(1)) if final_match else None)
    currency = "Lei" if "Lei" in block else None
    return original, final, currency


def parse_stock(block: str) -> tuple[str, str | None]:
    labels = [
        clean_text(label)
        for label in re.findall(r">\s*(Adauga in cos|Vezi Variante|Stoc epuizat|Precomanda)\s*<", block)
    ]
    labels = [label for label in labels if label]
    stock_label = labels[-1] if labels else None
    block_text = clean_text(block) or ""

    if any(label in {"Adauga in cos", "Vezi Variante"} for label in labels):
        return "available", stock_label
    if any(label in {"Stoc epuizat", "Precomanda"} for label in labels):
        return "not_available", stock_label
    if "addToCart" in block:
        return "available", stock_label or "addToCart"
    if "Stoc epuizat" in block_text or "Nu este in stoc" in block_text:
        return "not_available", stock_label or "Stoc epuizat"
    return "unknown", stock_label


def parse_product(block: str, source_page_url: str) -> dict[str, object] | None:
    title_match = re.search(r'<a[^>]*class="[^"]*\btitle\b[^"]*"[^>]*>(.*?)</a>', block, re.S)
    if not title_match:
        return None

    title = clean_text(title_match.group(1))
    if not title:
        return None

    link_match = re.search(r'<a[^>]*href="([^"]+)"[^>]*class="[^"]*\btitle\b[^"]*"', block, re.S)
    product_id_match = re.search(r'data-product-id="(\d+)"', block)
    discount_match = re.search(r'<span[^>]*class="[^"]*\bdiscount\b[^"]*"[^>]*>\s*(-?\d+%)\s*</span>', block)

    original_price, discounted_price, currency = extract_json_prices(block)
    if original_price is None and discounted_price is None:
        original_price, discounted_price, currency = extract_fallback_prices(block)

    if discounted_price is None:
        discounted_price = original_price
    if original_price is None:
        original_price = discounted_price

    if original_price == discounted_price:
        discounted_price = None

    stock_status, stock_label = parse_stock(block)

    return {
        "dragongames_product_id": product_id_match.group(1) if product_id_match else None,
        "title": title,
        "url": html.unescape(link_match.group(1)) if link_match else None,
        "stock_status": stock_status,
        "stock_label": stock_label,
        "original_price": original_price,
        "discounted_price": discounted_price,
        "currency": currency or "Lei",
        "discount_percent": clean_text(discount_match.group(1)) if discount_match else None,
        "source_page_url": source_page_url,
    }


def init_db(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        PRAGMA foreign_keys = ON;

        CREATE TABLE IF NOT EXISTS runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            run_started_at TEXT NOT NULL,
            catalog_url TEXT NOT NULL,
            pages_scraped INTEGER NOT NULL DEFAULT 0,
            products_scraped INTEGER NOT NULL DEFAULT 0,
            completed_at TEXT
        );

        CREATE TABLE IF NOT EXISTS products (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            dragongames_product_id TEXT UNIQUE,
            title TEXT NOT NULL,
            url TEXT,
            first_seen_at TEXT NOT NULL,
            last_seen_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS price_snapshots (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            run_id INTEGER NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
            product_id INTEGER NOT NULL REFERENCES products(id) ON DELETE CASCADE,
            run_date TEXT NOT NULL,
            title TEXT NOT NULL,
            stock_status TEXT NOT NULL CHECK (stock_status IN ('available', 'not_available', 'unknown')),
            stock_label TEXT,
            original_price REAL,
            discounted_price REAL,
            currency TEXT,
            discount_percent TEXT,
            source_page_url TEXT,
            scraped_at TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_price_snapshots_run_date
            ON price_snapshots(run_date);
        CREATE INDEX IF NOT EXISTS idx_price_snapshots_product
            ON price_snapshots(product_id);
        """
    )


def upsert_product(conn: sqlite3.Connection, item: dict[str, object], now: str) -> int:
    dragongames_id = item["dragongames_product_id"]
    title = item["title"]
    url = item["url"]

    if dragongames_id:
        conn.execute(
            """
            INSERT INTO products (dragongames_product_id, title, url, first_seen_at, last_seen_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(dragongames_product_id) DO UPDATE SET
                title = excluded.title,
                url = excluded.url,
                last_seen_at = excluded.last_seen_at
            """,
            (dragongames_id, title, url, now, now),
        )
        row = conn.execute(
            "SELECT id FROM products WHERE dragongames_product_id = ?",
            (dragongames_id,),
        ).fetchone()
    else:
        conn.execute(
            """
            INSERT INTO products (dragongames_product_id, title, url, first_seen_at, last_seen_at)
            VALUES (NULL, ?, ?, ?, ?)
            """,
            (title, url, now, now),
        )
        row = conn.execute("SELECT last_insert_rowid()").fetchone()
    return int(row[0])


def save_snapshot(
    conn: sqlite3.Connection,
    run_id: int,
    run_date: str,
    item: dict[str, object],
    scraped_at: str,
) -> None:
    product_id = upsert_product(conn, item, scraped_at)
    conn.execute(
        """
        INSERT INTO price_snapshots (
            run_id, product_id, run_date, title, stock_status, stock_label,
            original_price, discounted_price, currency, discount_percent,
            source_page_url, scraped_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            run_id,
            product_id,
            run_date,
            item["title"],
            item["stock_status"],
            item["stock_label"],
            item["original_price"],
            item["discounted_price"],
            item["currency"],
            item["discount_percent"],
            item["source_page_url"],
            scraped_at,
        ),
    )


def scrape(args: argparse.Namespace) -> int:
    db_path = Path(args.db)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    run_started_at = utc_now()
    run_date = run_started_at[:10]

    with sqlite3.connect(str(db_path)) as conn:
        init_db(conn)
        cursor = conn.execute(
            "INSERT INTO runs (run_started_at, catalog_url) VALUES (?, ?)",
            (run_started_at, args.catalog_url),
        )
        run_id = int(cursor.lastrowid)

        first_url = page_url(args.catalog_url, 1)
        first_html = fetch(first_url, args.timeout, args.retries)
        total_pages = parse_total_pages(first_html)
        if args.max_pages:
            total_pages = min(total_pages, args.max_pages)

        pages_scraped = 0
        products_scraped = 0

        for page_number in range(1, total_pages + 1):
            current_url = page_url(args.catalog_url, page_number)
            html_text = first_html if page_number == 1 else fetch(current_url, args.timeout, args.retries)
            items = [
                item
                for item in (parse_product(block, current_url) for block in product_blocks(html_text))
                if item
            ]
            if page_number > 1 and not items:
                print(f"No products found on page {page_number}; stopping early.", file=sys.stderr)
                break

            scraped_at = utc_now()
            for item in items:
                save_snapshot(conn, run_id, run_date, item, scraped_at)

            conn.commit()
            pages_scraped += 1
            products_scraped += len(items)
            print(f"Page {page_number}/{total_pages}: saved {len(items)} products")

            if args.delay and page_number < total_pages:
                time.sleep(args.delay)

        conn.execute(
            """
            UPDATE runs
            SET pages_scraped = ?, products_scraped = ?, completed_at = ?
            WHERE id = ?
            """,
            (pages_scraped, products_scraped, utc_now(), run_id),
        )
        conn.commit()

    print(f"Done. Saved {products_scraped} product snapshots to {db_path}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Scrape DragonGames board-game catalog pages into a SQLite database."
    )
    parser.add_argument("--catalog-url", default=DEFAULT_CATALOG_URL)
    parser.add_argument("--db", default=DEFAULT_DB_PATH)
    parser.add_argument("--max-pages", type=int, help="Limit pages for a test run.")
    parser.add_argument("--delay", type=float, default=0.5, help="Seconds to wait between pages.")
    parser.add_argument("--timeout", type=int, default=30)
    parser.add_argument("--retries", type=int, default=3)
    return parser


def main() -> int:
    return scrape(build_parser().parse_args())

if __name__ == "__main__":
    raise SystemExit(main())
