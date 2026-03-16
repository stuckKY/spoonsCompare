# spoonsCompare

Dockerized Python app for ranking Wetherspoons venues by the average price of pint products that are shared across multiple venues.

## What It Does

- Fetches live venue and menu data from the JD Wetherspoon endpoints used by `wetherspoons-api`
- Extracts only exact `Pint` products
- Normalizes product names across venues
- Stores venue, product, price, and ranking snapshots in Postgres
- Shows the latest rankings in a browser
- Exposes the latest rankings as JSON at `/api/rankings`

## Run With Docker

```bash
docker compose up --build
```

Then open [http://localhost:8000](http://localhost:8000) and click `Refresh Rankings`.

## Local Python Setup

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
uvicorn app.main:app --reload
```

The app uses SQLite by default outside Docker. Inside Docker it uses Postgres with `pgvector` enabled.

## Tests

```bash
pytest
```

## Legacy CLI

The original prototype script is still available:

```bash
python3 spoons_prices.py "The Bishop's Mill" --limit 10
```
