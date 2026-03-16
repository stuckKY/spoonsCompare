# Wetherspoons Pint Ranking App

## Goal

Turn the current prototype into a Dockerized Python web application that ranks Wetherspoons venues by pint value. The first release should persist venue/menu/ranking data in Postgres, expose a simple web UI, and provide a manual refresh action for data ingestion.

## Product Rules

- Compare only products that have an exact `Pint` portion.
- Exclude half pints, bottles, cans, cocktails, spirits, and any non-pint serving sizes.
- Treat pint products as comparable across venues by normalized product name.
- Only rank using products that appear in more than one venue.
- Persist raw pint prices plus derived rankings so rankings can be recalculated from stored data.
- Use average pint price across shared pint products as the v1 venue score.
- Use rank position derived from lowest average price first; show comparable pint count alongside the score.

## Technical Direction

- Use Python end to end.
- Use FastAPI with server-rendered Jinja templates for the internal UI.
- Use SQLAlchemy for persistence.
- Run the app and Postgres via Docker Compose.
- Enable the `vector` extension in Postgres now, but do not depend on embeddings or vector search for v1 behavior.
- Keep ingestion/ranking logic isolated from HTTP routes so it can later support automation, APIs, and an iOS client.

## Required Features

- Browser page showing the latest venue rankings.
- Manual refresh/import action in the UI.
- JSON endpoint exposing the latest rankings.
- Storage for:
  - venues
  - normalized pint products
  - venue-product pint prices
  - ingestion runs
  - derived venue rankings
- Store venue coordinates now for future map work.

## Suggested Structure

- `app/api_client.py`: JDW API access and payload parsing
- `app/models.py`: database models
- `app/services/ingest.py`: ingest and persistence workflow
- `app/services/ranking.py`: shared-pint identification and ranking calculation
- `app/main.py`: FastAPI app and routes
- `app/templates/`: server-rendered HTML
- `tests/`: unit and integration coverage

## Delivery Expectations

- `docker compose up --build` should start the full app locally.
- Opening the app in a browser should show rankings after a refresh.
- Tests should cover normalization, pint filtering, shared-product matching, ranking calculation, and the main web view.
- Keep the implementation small, readable, and easy to extend with map views and historical analysis later.

