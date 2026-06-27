# LexShop Board-Game Scraper

Local Python scraper for `https://www.lexshop.ro/board-games-3`. Each run stores a dated product snapshot in SQLite, so repeated runs build a price and stock history.

## Run

```powershell
py .\scrape_lexshop_boardgames.py
```

Useful options:

```powershell
py .\scrape_lexshop_boardgames.py --max-pages 2
py .\scrape_lexshop_boardgames.py --db .\data\lexshop_boardgames.sqlite3
py .\scrape_lexshop_boardgames.py --delay 1.0
```

The script uses only the Python standard library. No `pip install` step is required.

## Database

Default database file: `lexshop_boardgames.sqlite3`.

Tables:

- `runs`: one row per script run, with start/completion time and scrape counts.
- `products`: stable product identity by LexShop product id.
- `price_snapshots`: one row per product per run, including `run_date`, title, `stock_status`, raw `stock_label`, original price, discounted price when applicable, currency, discount percent, and source page URL.

`stock_status` is normalized to `available`, `not_available`, or `unknown`. `stock_label` keeps the store label seen during scraping, such as `Adauga in cos`, `Vezi Variante`, or `Stoc epuizat`.
