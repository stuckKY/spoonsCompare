from datetime import datetime, timezone

from fastapi.testclient import TestClient

from app.db import get_session
from app.main import app
from app.models import IngestionRun, Product, Venue, VenueProductPrice, VenueRanking
from app.services.ingest import build_run_summary


def test_index_page_renders_rankings(monkeypatch, session) -> None:
    run = IngestionRun(
        status="completed",
        completed_at=datetime.now(timezone.utc),
        total_venues=10,
        processed_venues=10,
        succeeded_venues=9,
        skipped_venues=1,
        rankings_count=1,
        notes=build_run_summary(
            message="Refresh completed",
            venues_total=10,
            venues_succeeded=9,
            venues_skipped=1,
            rankings_count=1,
            skipped_venues=[{"name": "The Test Venue", "reason": "HTTP Error 403: Forbidden"}],
        ),
    )
    session.add(run)
    session.flush()

    venue = Venue(
        venue_ref=7618,
        franchise="jdw",
        name="The Captain Flinders",
        normalized_name="the captain flinders",
        town="Euston",
        postcode="NW1 1DA",
        is_closed=False,
    )
    session.add(venue)
    session.flush()
    session.add(
        VenueRanking(
            ingestion_run_id=run.id,
            venue_id=venue.id,
            comparable_pints_count=3,
            average_price_gbp=2.14,
            rank_position=1,
        )
    )
    session.commit()

    def override_session():
        yield session

    app.dependency_overrides = {get_session: override_session}

    client = TestClient(app)
    response = client.get("/")

    assert response.status_code == 200
    assert "The Captain Flinders" in response.text
    assert "GBP 2.14" in response.text
    assert "Venues processed: 10/10" in response.text
    assert "Skipped: 1" in response.text
    app.dependency_overrides = {}


def test_index_page_shows_failed_status(monkeypatch, session) -> None:
    run = IngestionRun(
        status="failed",
        completed_at=datetime.now(timezone.utc),
        total_venues=30,
        processed_venues=12,
        succeeded_venues=11,
        skipped_venues=1,
        last_error="HTTPError: HTTP Error 403: Forbidden",
        notes=build_run_summary(message="Refresh failed", error="HTTP Error 403: Forbidden"),
    )
    session.add(run)
    session.commit()

    def override_session():
        yield session

    app.dependency_overrides = {get_session: override_session}

    client = TestClient(app)
    response = client.get("/")

    assert response.status_code == 200
    assert "Refresh failed" in response.text
    assert "HTTPError: HTTP Error 403: Forbidden" in response.text
    app.dependency_overrides = {}


def test_status_endpoint_returns_progress(session) -> None:
    run = IngestionRun(
        status="running",
        total_venues=50,
        processed_venues=12,
        succeeded_venues=10,
        skipped_venues=2,
        current_venue_ref=1234,
        current_venue_name="The Test Mill",
        notes=build_run_summary(
            message="Refresh running",
            venues_total=50,
            venues_succeeded=10,
            venues_skipped=2,
        ),
    )
    session.add(run)
    session.commit()

    def override_session():
        yield session

    app.dependency_overrides = {get_session: override_session}
    client = TestClient(app)

    response = client.get("/api/status")

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "running"
    assert payload["progress"]["processed_venues"] == 12
    assert payload["progress"]["current_venue_name"] == "The Test Mill"
    app.dependency_overrides = {}


def test_map_page_renders_ranked_venues_with_coordinates(session) -> None:
    run = IngestionRun(
        status="completed",
        completed_at=datetime.now(timezone.utc),
        total_venues=5,
        processed_venues=5,
        succeeded_venues=5,
        skipped_venues=0,
        rankings_count=1,
        notes=build_run_summary(
            message="Refresh completed",
            venues_total=5,
            venues_succeeded=5,
            rankings_count=1,
        ),
    )
    session.add(run)
    session.flush()

    venue = Venue(
        venue_ref=6391,
        franchise="jdw",
        name="The Port Jackson",
        normalized_name="the port jackson",
        town="Bishopsgate",
        postcode="EC2M 4TP",
        latitude=51.5176,
        longitude=-0.0797,
        is_closed=False,
    )
    session.add(venue)
    session.flush()
    session.add(
        VenueRanking(
            ingestion_run_id=run.id,
            venue_id=venue.id,
            comparable_pints_count=4,
            average_price_gbp=2.44,
            rank_position=2,
        )
    )
    session.commit()

    def override_session():
        yield session

    app.dependency_overrides = {get_session: override_session}
    client = TestClient(app)

    response = client.get("/map")

    assert response.status_code == 200
    assert "Browse venue rankings across the map." in response.text
    assert "The Port Jackson" in response.text
    assert "ranking-map" in response.text
    assert "Filter Map" in response.text
    assert "Highest rank to show" in response.text
    app.dependency_overrides = {}


def test_venue_detail_page_shows_full_price_list(session) -> None:
    run = IngestionRun(
        status="completed",
        completed_at=datetime.now(timezone.utc),
        total_venues=5,
        processed_venues=5,
        succeeded_venues=5,
        skipped_venues=0,
        rankings_count=1,
        notes=build_run_summary(message="Refresh completed", venues_total=5, venues_succeeded=5),
    )
    session.add(run)
    session.flush()

    venue = Venue(
        venue_ref=6391,
        franchise="jdw",
        name="The Port Jackson",
        normalized_name="the port jackson",
        town="Bishopsgate",
        postcode="EC2M 4TP",
        latitude=51.5176,
        longitude=-0.0797,
        is_closed=False,
    )
    product = Product(normalized_name="doom bar", display_name="Doom Bar")
    session.add_all([venue, product])
    session.flush()
    session.add(
        VenueRanking(
            ingestion_run_id=run.id,
            venue_id=venue.id,
            comparable_pints_count=1,
            average_price_gbp=2.44,
            rank_position=2,
        )
    )
    session.add(
        VenueProductPrice(
            ingestion_run_id=run.id,
            venue_id=venue.id,
            product_id=product.id,
            source_product_id=10,
            source_product_name="Sharp’s Doom Bar",
            price_gbp=2.44,
            units=4.0,
            portion="Pint",
        )
    )
    session.commit()

    def override_session():
        yield session

    app.dependency_overrides = {get_session: override_session}
    client = TestClient(app)

    response = client.get("/venues/6391")

    assert response.status_code == 200
    assert "The Port Jackson" in response.text
    assert "Sharp’s Doom Bar" in response.text
    assert "GBP 2.44" in response.text
    app.dependency_overrides = {}


def test_venue_prices_api_returns_full_price_list(session) -> None:
    run = IngestionRun(
        status="completed",
        completed_at=datetime.now(timezone.utc),
        notes=build_run_summary(message="Refresh completed"),
    )
    session.add(run)
    session.flush()

    venue = Venue(
        venue_ref=7618,
        franchise="jdw",
        name="The Captain Flinders",
        normalized_name="the captain flinders",
        is_closed=False,
    )
    product = Product(normalized_name="ruddles best", display_name="Ruddles Best")
    session.add_all([venue, product])
    session.flush()
    session.add(
        VenueProductPrice(
            ingestion_run_id=run.id,
            venue_id=venue.id,
            product_id=product.id,
            source_product_id=1,
            source_product_name="Greene King Ruddles Best",
            price_gbp=1.99,
            units=3.7,
            portion="Pint",
        )
    )
    session.commit()

    def override_session():
        yield session

    app.dependency_overrides = {get_session: override_session}
    client = TestClient(app)

    response = client.get("/api/venues/7618")

    assert response.status_code == 200
    payload = response.json()
    assert payload["venue"]["name"] == "The Captain Flinders"
    assert payload["prices"][0]["name"] == "Greene King Ruddles Best"
    app.dependency_overrides = {}
