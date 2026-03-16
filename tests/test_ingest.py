from datetime import datetime, timedelta, timezone
from urllib.error import HTTPError

import json
import app.services.ingest as ingest_service

from app.models import AppCache, IngestionRun, Product, Venue, VenueProductPrice
from app.schemas import PintObservation
from app.services.ingest import (
    dedupe_venue_pints,
    fetch_venues_with_retry,
    load_venues_for_refresh,
    mark_stale_runs_failed,
    maybe_schedule_follow_up_refresh,
    parse_run_summary,
    refresh_rankings,
)


class FakeClient:
    def get_venues(self):
        return [
            {
                "franchise": "jdw",
                "venueRef": 100,
                "name": "Working Venue",
                "isClosed": False,
                "address": {"town": "Leeds", "postcode": "LS1", "location": {}},
            },
            {
                "franchise": "jdw",
                "venueRef": 200,
                "name": "Blocked Venue",
                "isClosed": False,
                "address": {"town": "York", "postcode": "YO1", "location": {}},
            },
        ]

    def get_pints_for_venue(self, venue_payload):
        if venue_payload["venueRef"] == 200:
            raise HTTPError(
                url="https://example.com",
                code=403,
                msg="Forbidden",
                hdrs=None,
                fp=None,
            )
        return [
            PintObservation(
                source_product_id=1,
                source_product_name="Ruddles Best",
                normalized_product_name="ruddles best",
                display_product_name="Ruddles Best",
                price_gbp=1.99,
                units=2.1,
                portion="Pint",
            ),
            PintObservation(
                source_product_id=2,
                source_product_name="Doom Bar",
                normalized_product_name="doom bar",
                display_product_name="Doom Bar",
                price_gbp=2.49,
                units=2.3,
                portion="Pint",
            ),
        ]


def test_refresh_rankings_skips_forbidden_venues(session) -> None:
    run = refresh_rankings(session, client=FakeClient())

    summary = parse_run_summary(run.notes)

    assert run.status == "completed"
    assert summary["venues_total"] == 2
    assert summary["venues_succeeded"] == 1
    assert summary["venues_skipped"] == 1
    assert summary["rankings_count"] == 0
    assert summary["skipped_venues"][0]["name"] == "Blocked Venue"


def test_mark_stale_runs_failed(session) -> None:
    run = IngestionRun(status="running", total_venues=10, processed_venues=3)
    session.add(run)
    session.commit()

    updated = mark_stale_runs_failed(session)
    session.refresh(run)
    summary = parse_run_summary(run.notes)

    assert updated == 1
    assert run.status == "failed"
    assert run.last_error == "Refresh interrupted by app restart"
    assert summary["message"] == "Refresh interrupted"


def test_dedupe_venue_pints_keeps_cheapest_normalized_product() -> None:
    pints = [
        PintObservation(
            source_product_id=20,
            source_product_name="Mad Squirrel Sumo",
            normalized_product_name="mad squirrel sumo",
            display_product_name="Mad Squirrel Sumo",
            price_gbp=3.49,
            units=2.6,
            portion="Pint",
        ),
        PintObservation(
            source_product_id=10,
            source_product_name="Mad Squirrel $umo",
            normalized_product_name="mad squirrel sumo",
            display_product_name="Mad Squirrel $umo",
            price_gbp=3.19,
            units=2.6,
            portion="Pint",
        ),
    ]

    deduped = dedupe_venue_pints(pints)

    assert len(deduped) == 1
    assert deduped[0].source_product_id == 10
    assert deduped[0].price_gbp == 3.19


def test_refresh_rankings_inserts_one_row_per_normalized_product(session) -> None:
    class DuplicateNameClient(FakeClient):
        def get_venues(self):
            return [super().get_venues()[0]]

        def get_pints_for_venue(self, venue_payload):
            return [
                PintObservation(
                    source_product_id=100,
                    source_product_name="Mad Squirrel Sumo",
                    normalized_product_name="mad squirrel sumo",
                    display_product_name="Mad Squirrel Sumo",
                    price_gbp=3.49,
                    units=2.6,
                    portion="Pint",
                ),
                PintObservation(
                    source_product_id=101,
                    source_product_name="Mad Squirrel $umo",
                    normalized_product_name="mad squirrel sumo",
                    display_product_name="Mad Squirrel $umo",
                    price_gbp=3.19,
                    units=2.6,
                    portion="Pint",
                ),
            ]

    run = refresh_rankings(session, client=DuplicateNameClient())
    rows = session.query(VenueProductPrice).filter_by(ingestion_run_id=run.id).all()

    assert len(rows) == 1
    assert rows[0].source_product_id == 101
    assert rows[0].price_gbp == 3.19


def test_refresh_rankings_recovers_skipped_venue_on_retry(session) -> None:
    class FlakyClient(FakeClient):
        def __init__(self):
            self.attempts: dict[int, int] = {}

        def get_pints_for_venue(self, venue_payload):
            venue_ref = venue_payload["venueRef"]
            self.attempts[venue_ref] = self.attempts.get(venue_ref, 0) + 1
            if venue_ref == 200 and self.attempts[venue_ref] < 4:
                raise HTTPError(
                    url="https://example.com",
                    code=403,
                    msg="Forbidden",
                    hdrs=None,
                    fp=None,
                )
            return [
                PintObservation(
                    source_product_id=venue_ref,
                    source_product_name=f"Venue {venue_ref} Pint",
                    normalized_product_name=f"venue {venue_ref} pint",
                    display_product_name=f"Venue {venue_ref} Pint",
                    price_gbp=2.50,
                    units=2.1,
                    portion="Pint",
                )
            ]

    run = refresh_rankings(session, client=FlakyClient())
    summary = parse_run_summary(run.notes)

    assert run.status == "completed"
    assert summary["venues_succeeded"] == 2
    assert summary["venues_skipped"] == 0
    assert "recovered 1 venues on retry" in summary["error"].lower()


def test_refresh_rankings_uses_cached_venue_data_under_24_hours(session) -> None:
    venue = Venue(
        venue_ref=100,
        franchise="jdw",
        name="Working Venue",
        normalized_name="working venue",
        town="Leeds",
        postcode="LS1",
        is_closed=False,
        last_refresh_at=datetime.now(timezone.utc) - timedelta(hours=2),
        last_refresh_status="completed",
    )
    product = Product(normalized_name="ruddles best", display_name="Ruddles Best")
    previous_run = IngestionRun(status="completed", completed_at=datetime.now(timezone.utc))
    session.add_all([venue, product, previous_run])
    session.flush()
    session.add(
        VenueProductPrice(
            ingestion_run_id=previous_run.id,
            venue_id=venue.id,
            product_id=product.id,
            source_product_id=1,
            source_product_name="Ruddles Best",
            price_gbp=1.99,
            units=2.1,
            portion="Pint",
        )
    )
    session.commit()

    class CachedClient(FakeClient):
        def get_venues(self):
            return [super().get_venues()[0]]

        def get_pints_for_venue(self, venue_payload):
            raise AssertionError("fresh venue should have used cached data")

    run = refresh_rankings(session, client=CachedClient())
    summary = parse_run_summary(run.notes)
    rows = session.query(VenueProductPrice).filter_by(ingestion_run_id=run.id).all()

    assert run.status == "completed"
    assert len(rows) == 1
    assert rows[0].price_gbp == 1.99
    assert summary["venues_cached"] == 1


def test_fetch_venues_with_retry_recovers_from_transient_403() -> None:
    class VenueListClient:
        def __init__(self):
            self.calls = 0

        def get_venues(self):
            self.calls += 1
            if self.calls < 2:
                raise HTTPError(
                    url="https://example.com",
                    code=403,
                    msg="Forbidden",
                    hdrs=None,
                    fp=None,
                )
            return [{"venueRef": 1, "name": "Recovered Venue"}]

    venues = fetch_venues_with_retry(VenueListClient())

    assert venues == [{"venueRef": 1, "name": "Recovered Venue"}]


def test_load_venues_for_refresh_uses_fresh_cache(session) -> None:
    session.add(
        AppCache(
            key="venue_list_v1",
            payload=json.dumps([{"venueRef": 1, "name": "Cached Venue"}]),
        )
    )
    session.commit()

    class FailingClient:
        def get_venues(self):
            raise AssertionError("should not call live venue list when cache is fresh")

    venues, source = load_venues_for_refresh(session, FailingClient())

    assert source == "cached"
    assert venues == [{"venueRef": 1, "name": "Cached Venue"}]


def test_load_venues_for_refresh_falls_back_to_stale_cache_on_live_error(session) -> None:
    cache = AppCache(
        key="venue_list_v1",
        payload=json.dumps([{"venueRef": 2, "name": "Stale Cached Venue"}]),
    )
    session.add(cache)
    session.commit()
    cache.updated_at = datetime.now(timezone.utc) - timedelta(hours=1)
    session.add(cache)
    session.commit()

    class ForbiddenClient:
        def get_venues(self):
            raise HTTPError(
                url="https://example.com",
                code=403,
                msg="Forbidden",
                hdrs=None,
                fp=None,
            )

    venues, source = load_venues_for_refresh(session, ForbiddenClient())

    assert source == "stale-cache"
    assert venues == [{"venueRef": 2, "name": "Stale Cached Venue"}]


def test_refresh_rankings_keeps_cached_venues_outside_live_batch(session) -> None:
    stale_cached_venue = Venue(
        venue_ref=100,
        franchise="jdw",
        name="Stale Cached Venue",
        normalized_name="stale cached venue",
        town="Leeds",
        postcode="LS1",
        is_closed=False,
        last_refresh_at=datetime.now(timezone.utc) - timedelta(days=2),
        last_refresh_status="completed",
    )
    product = Product(normalized_name="ruddles best", display_name="Ruddles Best")
    previous_run = IngestionRun(status="completed", completed_at=datetime.now(timezone.utc))
    session.add_all([stale_cached_venue, product, previous_run])
    session.flush()
    session.add(
        VenueProductPrice(
            ingestion_run_id=previous_run.id,
            venue_id=stale_cached_venue.id,
            product_id=product.id,
            source_product_id=1,
            source_product_name="Ruddles Best",
            price_gbp=1.99,
            units=2.1,
            portion="Pint",
        )
    )
    session.commit()

    class BatchedClient:
        def __init__(self):
            self.calls: list[int] = []

        def get_venues(self):
            return [
                {
                    "franchise": "jdw",
                    "venueRef": 100,
                    "name": "Stale Cached Venue",
                    "isClosed": False,
                    "address": {"town": "Leeds", "postcode": "LS1", "location": {}},
                },
                {
                    "franchise": "jdw",
                    "venueRef": 200,
                    "name": "Uncached Venue",
                    "isClosed": False,
                    "address": {"town": "York", "postcode": "YO1", "location": {}},
                },
            ]

        def get_pints_for_venue(self, venue_payload):
            self.calls.append(venue_payload["venueRef"])
            return [
                PintObservation(
                    source_product_id=venue_payload["venueRef"],
                    source_product_name=f'Pint {venue_payload["venueRef"]}',
                    normalized_product_name=f'pint {venue_payload["venueRef"]}',
                    display_product_name=f'Pint {venue_payload["venueRef"]}',
                    price_gbp=2.50,
                    units=2.1,
                    portion="Pint",
                )
            ]

    original_batch_size = ingest_service.LIVE_REFRESH_BATCH_SIZE
    ingest_service.LIVE_REFRESH_BATCH_SIZE = 1
    try:
        client = BatchedClient()
        run = refresh_rankings(session, client=client)
    finally:
        ingest_service.LIVE_REFRESH_BATCH_SIZE = original_batch_size

    summary = parse_run_summary(run.notes)
    rows = session.query(VenueProductPrice).filter_by(ingestion_run_id=run.id).all()

    assert run.status == "completed"
    assert client.calls == [200]
    assert len(rows) == 2
    assert summary["venues_cached"] == 1
    assert summary["venues_live_attempted"] == 1


def test_maybe_schedule_follow_up_refresh_only_when_needed(monkeypatch) -> None:
    scheduled: list[int] = []
    cancelled: list[bool] = []

    class FakeSettings:
        auto_refresh_enabled = True
        auto_refresh_delay_minutes = 5

    monkeypatch.setattr(ingest_service, "get_settings", lambda: FakeSettings())
    monkeypatch.setattr(
        ingest_service,
        "schedule_follow_up_refresh",
        lambda delay_minutes: scheduled.append(delay_minutes) or datetime.now(timezone.utc),
    )
    monkeypatch.setattr(
        ingest_service,
        "cancel_scheduled_refresh",
        lambda: cancelled.append(True),
    )

    maybe_schedule_follow_up_refresh(rate_limit_mode=False, deferred_count=0)
    maybe_schedule_follow_up_refresh(rate_limit_mode=True, deferred_count=0)
    maybe_schedule_follow_up_refresh(rate_limit_mode=False, deferred_count=3)

    assert cancelled == [True]
    assert scheduled == [5, 5]
