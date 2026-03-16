from datetime import datetime, timedelta, timezone
import json
import random
import threading
import time
from urllib.error import HTTPError, URLError

from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from app.api_client import WetherspoonsClient, normalize_name
from app.config import get_settings
from app.db import SessionLocal
from app.models import AppCache, IngestionRun, Product, Venue, VenueProductPrice, VenueRanking
from app.schemas import PintObservation
from app.services.ranking import calculate_rankings, shared_product_names


RETRYABLE_HTTP_CODES = {403, 408, 409, 425, 429, 500, 502, 503, 504}
MAX_VENUE_ATTEMPTS = 3
BACKOFF_BASE_SECONDS = 0.35
INTER_VENUE_DELAY_SECONDS = 0.08
ERROR_COOLDOWN_SECONDS = 0.75
FRESHNESS_WINDOW = timedelta(hours=24)
VENUE_LIST_CACHE_TTL = timedelta(minutes=15)
VENUE_LIST_CACHE_KEY = "venue_list_v1"
RATE_LIMIT_FAILURE_THRESHOLD = 8
LIVE_REFRESH_BATCH_SIZE = 24
AUTO_REFRESH_LOCK = threading.Lock()
AUTO_REFRESH_TIMER: threading.Timer | None = None
NEXT_AUTO_REFRESH_AT: datetime | None = None


def build_run_summary(
    *,
    message: str,
    venue_list_source: str | None = None,
    venues_total: int = 0,
    venues_succeeded: int = 0,
    venues_skipped: int = 0,
    venues_cached: int = 0,
    venues_recovered: int = 0,
    venues_live_attempted: int = 0,
    venues_deferred: int = 0,
    rankings_count: int = 0,
    skipped_venues: list[dict[str, str | int]] | None = None,
    error: str | None = None,
) -> str:
    return json.dumps(
        {
            "message": message,
            "venue_list_source": venue_list_source,
            "venues_total": venues_total,
            "venues_succeeded": venues_succeeded,
            "venues_skipped": venues_skipped,
            "venues_cached": venues_cached,
            "venues_recovered": venues_recovered,
            "venues_live_attempted": venues_live_attempted,
            "venues_deferred": venues_deferred,
            "rankings_count": rankings_count,
            "skipped_venues": skipped_venues or [],
            "error": error,
        }
    )


def parse_run_summary(notes: str | None) -> dict[str, object]:
    default = {
        "message": None,
        "venue_list_source": None,
        "venues_total": 0,
        "venues_succeeded": 0,
        "venues_skipped": 0,
        "venues_cached": 0,
        "venues_recovered": 0,
        "venues_live_attempted": 0,
        "venues_deferred": 0,
        "rankings_count": 0,
        "skipped_venues": [],
        "error": notes,
    }
    if not notes:
        return default
    try:
        payload = json.loads(notes)
    except json.JSONDecodeError:
        return default
    return {
        "message": payload.get("message"),
        "venue_list_source": payload.get("venue_list_source"),
        "venues_total": payload.get("venues_total", 0),
        "venues_succeeded": payload.get("venues_succeeded", 0),
        "venues_skipped": payload.get("venues_skipped", 0),
        "venues_cached": payload.get("venues_cached", 0),
        "venues_recovered": payload.get("venues_recovered", 0),
        "venues_live_attempted": payload.get("venues_live_attempted", 0),
        "venues_deferred": payload.get("venues_deferred", 0),
        "rankings_count": payload.get("rankings_count", 0),
        "skipped_venues": payload.get("skipped_venues", []),
        "error": payload.get("error"),
    }


def summarize_error(exc: Exception) -> str:
    return f"{type(exc).__name__}: {exc}"


def is_retryable_error(exc: Exception) -> bool:
    if isinstance(exc, HTTPError):
        return exc.code in RETRYABLE_HTTP_CODES
    return isinstance(exc, URLError)


def fetch_venue_pints_with_retry(
    api_client: WetherspoonsClient,
    venue_payload: dict,
    *,
    max_attempts: int = MAX_VENUE_ATTEMPTS,
) -> tuple[list[PintObservation] | None, dict[str, str | int | bool] | None]:
    last_error: Exception | None = None
    last_attempt = 0
    for attempt in range(1, max_attempts + 1):
        last_attempt = attempt
        try:
            return api_client.get_pints_for_venue(venue_payload), None
        except Exception as exc:
            last_error = exc
            if attempt == max_attempts or not is_retryable_error(exc):
                break
            sleep_seconds = BACKOFF_BASE_SECONDS * attempt + random.uniform(0.0, 0.15)
            time.sleep(sleep_seconds)

    assert last_error is not None
    return None, {
        "venue_ref": venue_payload["venueRef"],
        "name": venue_payload["name"],
        "reason": summarize_error(last_error),
        "attempts": last_attempt,
        "retryable": is_retryable_error(last_error),
    }


def fetch_venues_with_retry(
    api_client: WetherspoonsClient,
    *,
    max_attempts: int = MAX_VENUE_ATTEMPTS,
) -> list[dict]:
    last_error: Exception | None = None
    for attempt in range(1, max_attempts + 1):
        try:
            return api_client.get_venues()
        except Exception as exc:
            last_error = exc
            if attempt == max_attempts or not is_retryable_error(exc):
                break
            sleep_seconds = (BACKOFF_BASE_SECONDS * 2 * attempt) + random.uniform(0.1, 0.3)
            time.sleep(sleep_seconds)

    assert last_error is not None
    raise last_error


def get_cached_venue_list(session: Session, now: datetime | None = None) -> list[dict] | None:
    cache_row = session.get(AppCache, VENUE_LIST_CACHE_KEY)
    if cache_row is None:
        return None
    reference = now or datetime.now(timezone.utc)
    updated_at = cache_row.updated_at
    if updated_at.tzinfo is None:
        updated_at = updated_at.replace(tzinfo=timezone.utc)
    if updated_at < reference - VENUE_LIST_CACHE_TTL:
        return None
    return json.loads(cache_row.payload)


def save_cached_venue_list(session: Session, venues: list[dict]) -> None:
    cache_row = session.get(AppCache, VENUE_LIST_CACHE_KEY)
    payload = json.dumps(venues)
    if cache_row is None:
        cache_row = AppCache(key=VENUE_LIST_CACHE_KEY, payload=payload)
    else:
        cache_row.payload = payload
        cache_row.updated_at = datetime.now(timezone.utc)
    session.add(cache_row)
    session.commit()


def load_venues_for_refresh(
    session: Session,
    api_client: WetherspoonsClient,
) -> tuple[list[dict], str]:
    now = datetime.now(timezone.utc)
    cached = get_cached_venue_list(session, now=now)
    if cached is not None:
        return cached, "cached"

    try:
        venues = fetch_venues_with_retry(api_client)
        save_cached_venue_list(session, venues)
        return venues, "live"
    except Exception:
        stale_cache = session.get(AppCache, VENUE_LIST_CACHE_KEY)
        if stale_cache is not None:
            return json.loads(stale_cache.payload), "stale-cache"
        raise


def update_run_progress(
    session: Session,
    run: IngestionRun,
    *,
    status: str | None = None,
    current_venue_ref: int | None = None,
    current_venue_name: str | None = None,
    total_venues: int | None = None,
    processed_venues: int | None = None,
    succeeded_venues: int | None = None,
    skipped_venues: int | None = None,
    rankings_count: int | None = None,
    completed: bool = False,
    notes: str | None = None,
    last_error: str | None = None,
) -> None:
    if status is not None:
        run.status = status
    if total_venues is not None:
        run.total_venues = total_venues
    if processed_venues is not None:
        run.processed_venues = processed_venues
    if succeeded_venues is not None:
        run.succeeded_venues = succeeded_venues
    if skipped_venues is not None:
        run.skipped_venues = skipped_venues
    if rankings_count is not None:
        run.rankings_count = rankings_count
    run.current_venue_ref = current_venue_ref
    run.current_venue_name = current_venue_name
    if notes is not None:
        run.notes = notes
    if last_error is not None:
        run.last_error = last_error
    if completed:
        run.completed_at = datetime.now(timezone.utc)
    session.add(run)
    session.commit()
    session.refresh(run)


def upsert_venue(session: Session, payload: dict) -> Venue:
    venue = session.execute(
        select(Venue).where(Venue.venue_ref == payload["venueRef"])
    ).scalar_one_or_none()

    address = payload.get("address", {})
    location = address.get("location", {})
    if venue is None:
        venue = Venue(venue_ref=payload["venueRef"], franchise=payload["franchise"], name=payload["name"], normalized_name=normalize_name(payload["name"]))
        session.add(venue)

    venue.franchise = payload["franchise"]
    venue.name = payload["name"]
    venue.normalized_name = normalize_name(payload["name"])
    venue.town = address.get("town")
    venue.county = address.get("county")
    venue.postcode = address.get("postcode")
    venue.latitude = location.get("latitude")
    venue.longitude = location.get("longitude")
    venue.is_closed = bool(payload.get("isClosed", False))
    return venue


def get_or_create_product(session: Session, normalized_name_value: str, display_name: str) -> Product:
    product = session.execute(
        select(Product).where(Product.normalized_name == normalized_name_value)
    ).scalar_one_or_none()
    if product is None:
        product = Product(
            normalized_name=normalized_name_value,
            display_name=display_name,
        )
        session.add(product)
    return product


def dedupe_venue_pints(venue_pints: list[PintObservation]) -> list[PintObservation]:
    best_by_name: dict[str, PintObservation] = {}
    for pint in venue_pints:
        existing = best_by_name.get(pint.normalized_product_name)
        if existing is None:
            best_by_name[pint.normalized_product_name] = pint
            continue

        if pint.price_gbp < existing.price_gbp:
            best_by_name[pint.normalized_product_name] = pint
            continue

        if pint.price_gbp == existing.price_gbp and pint.source_product_id < existing.source_product_id:
            best_by_name[pint.normalized_product_name] = pint

    return list(best_by_name.values())


def is_venue_fresh(venue: Venue, now: datetime | None = None) -> bool:
    if venue.last_refresh_status != "completed" or venue.last_refresh_at is None:
        return False
    reference = now or datetime.now(timezone.utc)
    venue_refresh_at = venue.last_refresh_at
    if venue_refresh_at.tzinfo is None:
        venue_refresh_at = venue_refresh_at.replace(tzinfo=timezone.utc)
    return venue_refresh_at >= reference - FRESHNESS_WINDOW


def get_latest_cached_prices(session: Session, venue_id: int) -> list[VenueProductPrice]:
    latest_row = session.execute(
        select(VenueProductPrice)
        .join(IngestionRun, VenueProductPrice.ingestion_run_id == IngestionRun.id)
        .where(
            VenueProductPrice.venue_id == venue_id,
            IngestionRun.status == "completed",
        )
        .order_by(IngestionRun.completed_at.desc(), VenueProductPrice.id.desc())
    ).scalars().first()
    if latest_row is None:
        return []

    latest_run_id = latest_row.ingestion_run_id
    return list(
        session.execute(
            select(VenueProductPrice)
            .where(
                VenueProductPrice.venue_id == venue_id,
                VenueProductPrice.ingestion_run_id == latest_run_id,
            )
        ).scalars()
    )


def clone_cached_prices_into_run(
    session: Session,
    *,
    venue: Venue,
    target_run_id: int,
) -> int:
    cached_rows = get_latest_cached_prices(session, venue.id)
    for row in cached_rows:
        session.add(
            VenueProductPrice(
                ingestion_run_id=target_run_id,
                venue_id=venue.id,
                product_id=row.product_id,
                source_product_id=row.source_product_id,
                source_product_name=row.source_product_name,
                price_gbp=row.price_gbp,
                units=row.units,
                portion=row.portion,
                observed_at=row.observed_at,
            )
        )
    return len(cached_rows)


def choose_live_refresh_batch(
    venue_records: list[dict[str, object]],
    *,
    max_live_fetches: int | None = None,
) -> set[int]:
    if max_live_fetches is None:
        max_live_fetches = LIVE_REFRESH_BATCH_SIZE
    prioritized = sorted(
        (record for record in venue_records if not record["is_fresh"]),
        key=lambda record: (
            0 if not record["has_cached_prices"] else 1,
            record["last_refresh_at"] or datetime.min.replace(tzinfo=timezone.utc),
            record["position"],
        ),
    )
    return {
        int(record["venue_ref"])
        for record in prioritized[:max_live_fetches]
    }


def cancel_scheduled_refresh() -> None:
    global AUTO_REFRESH_TIMER, NEXT_AUTO_REFRESH_AT
    with AUTO_REFRESH_LOCK:
        if AUTO_REFRESH_TIMER is not None:
            AUTO_REFRESH_TIMER.cancel()
        AUTO_REFRESH_TIMER = None
        NEXT_AUTO_REFRESH_AT = None


def get_next_auto_refresh_at() -> datetime | None:
    with AUTO_REFRESH_LOCK:
        return NEXT_AUTO_REFRESH_AT


def schedule_follow_up_refresh(delay_minutes: int) -> datetime:
    global AUTO_REFRESH_TIMER, NEXT_AUTO_REFRESH_AT
    scheduled_for = datetime.now(timezone.utc) + timedelta(minutes=delay_minutes)

    def _run() -> None:
        global AUTO_REFRESH_TIMER, NEXT_AUTO_REFRESH_AT
        with AUTO_REFRESH_LOCK:
            AUTO_REFRESH_TIMER = None
            NEXT_AUTO_REFRESH_AT = None
        run_refresh_job()

    timer = threading.Timer(delay_minutes * 60, _run)
    timer.daemon = True
    with AUTO_REFRESH_LOCK:
        if AUTO_REFRESH_TIMER is not None:
            AUTO_REFRESH_TIMER.cancel()
        AUTO_REFRESH_TIMER = timer
        NEXT_AUTO_REFRESH_AT = scheduled_for
        AUTO_REFRESH_TIMER.start()
    return scheduled_for


def maybe_schedule_follow_up_refresh(*, rate_limit_mode: bool, deferred_count: int) -> datetime | None:
    settings = get_settings()
    if not settings.auto_refresh_enabled:
        cancel_scheduled_refresh()
        return None
    if not rate_limit_mode and deferred_count <= 0:
        cancel_scheduled_refresh()
        return None
    return schedule_follow_up_refresh(settings.auto_refresh_delay_minutes)


def refresh_rankings(session: Session, client: WetherspoonsClient | None = None) -> IngestionRun:
    api_client = client or WetherspoonsClient()
    cancel_scheduled_refresh()

    run = IngestionRun(status="running")
    session.add(run)
    session.commit()
    session.refresh(run)

    try:
        venues, venue_list_source = load_venues_for_refresh(session, api_client)
        skipped_venues: list[dict[str, str | int]] = []
        succeeded_count = 0
        processed_count = 0
        cached_count = 0
        retry_recovered_count = 0
        live_attempted_count = 0
        deferred_count = 0
        consecutive_retryable_failures = 0
        rate_limit_mode = False
        now = datetime.now(timezone.utc)
        venue_records: list[dict[str, object]] = []
        venues_by_ref: dict[int, Venue] = {}
        for position, venue_payload in enumerate(venues):
            venue = upsert_venue(session, venue_payload)
            session.flush()
            cached_rows = get_latest_cached_prices(session, venue.id)
            venue_records.append(
                {
                    "position": position,
                    "venue_ref": venue_payload["venueRef"],
                    "has_cached_prices": bool(cached_rows),
                    "is_fresh": is_venue_fresh(venue, now=now),
                    "last_refresh_at": venue.last_refresh_at,
                }
            )
            venues_by_ref[venue_payload["venueRef"]] = venue
        live_refresh_refs = choose_live_refresh_batch(venue_records)
        update_run_progress(
            session,
            run,
            total_venues=len(venues),
            notes=build_run_summary(
                message="Refresh started",
                venue_list_source=venue_list_source,
                venues_total=len(venues),
                venues_live_attempted=0,
                venues_deferred=max(len(venues) - len(live_refresh_refs), 0),
            ),
            last_error=None,
        )

        def process_venue(venue_payload: dict) -> tuple[bool, dict[str, str | int] | None]:
            nonlocal cached_count, live_attempted_count, deferred_count
            update_run_progress(
                session,
                run,
                status="running",
                current_venue_ref=venue_payload["venueRef"],
                current_venue_name=venue_payload["name"],
                total_venues=len(venues),
                processed_venues=processed_count,
                succeeded_venues=succeeded_count,
                skipped_venues=len(skipped_venues),
                notes=build_run_summary(
                    message="Refresh running",
                    venue_list_source=venue_list_source,
                    venues_total=len(venues),
                    venues_succeeded=succeeded_count,
                    venues_skipped=len(skipped_venues),
                    venues_cached=cached_count,
                    venues_recovered=retry_recovered_count,
                    venues_live_attempted=live_attempted_count,
                    venues_deferred=deferred_count,
                    rankings_count=run.rankings_count,
                    skipped_venues=skipped_venues[:20],
                ),
            )
            venue = venues_by_ref[venue_payload["venueRef"]]

            if is_venue_fresh(venue, now=now):
                cached_rows = clone_cached_prices_into_run(
                    session,
                    venue=venue,
                    target_run_id=run.id,
                )
                if cached_rows:
                    cached_count += 1
                    return True, None

            if venue_payload["venueRef"] not in live_refresh_refs:
                cached_rows = clone_cached_prices_into_run(
                    session,
                    venue=venue,
                    target_run_id=run.id,
                )
                if cached_rows:
                    cached_count += 1
                    return True, None
                deferred_count += 1
                return False, {
                    "venue_ref": venue_payload["venueRef"],
                    "name": venue_payload["name"],
                    "reason": "Deferred to a future refresh batch",
                    "attempts": 0,
                    "retryable": False,
                    "deferred": True,
                }

            if rate_limit_mode:
                cached_rows = clone_cached_prices_into_run(
                    session,
                    venue=venue,
                    target_run_id=run.id,
                )
                if cached_rows:
                    cached_count += 1
                    return True, None
                deferred_count += 1
                return False, {
                    "venue_ref": venue_payload["venueRef"],
                    "name": venue_payload["name"],
                    "reason": "Deferred after rate-limit protection triggered",
                    "attempts": 0,
                    "retryable": False,
                    "deferred": True,
                }

            live_attempted_count += 1
            venue_pints, skip_record = fetch_venue_pints_with_retry(api_client, venue_payload)
            if venue_pints is None:
                cached_rows = clone_cached_prices_into_run(
                    session,
                    venue=venue,
                    target_run_id=run.id,
                )
                if cached_rows:
                    cached_count += 1
                    return True, None
                time.sleep(ERROR_COOLDOWN_SECONDS)
                return False, skip_record

            for pint in dedupe_venue_pints(venue_pints):
                product = get_or_create_product(
                    session,
                    normalized_name_value=pint.normalized_product_name,
                    display_name=pint.display_product_name,
                )
                session.flush()
                session.add(
                    VenueProductPrice(
                        ingestion_run_id=run.id,
                        venue_id=venue.id,
                        product_id=product.id,
                        source_product_id=pint.source_product_id,
                        source_product_name=pint.source_product_name,
                        price_gbp=pint.price_gbp,
                        units=pint.units,
                        portion=pint.portion,
                    )
                )
            venue.last_refresh_at = datetime.now(timezone.utc)
            venue.last_refresh_status = "completed"
            session.add(venue)
            time.sleep(INTER_VENUE_DELAY_SECONDS)
            return True, None

        retry_candidates: list[dict] = []
        for venue_payload in venues:
            success, skip_record = process_venue(venue_payload)
            processed_count += 1
            if success:
                succeeded_count += 1
                consecutive_retryable_failures = 0
            else:
                assert skip_record is not None
                skipped_venues.append(skip_record)
                if not skip_record.get("deferred"):
                    retry_candidates.append(venue_payload)
                if skip_record.get("retryable"):
                    consecutive_retryable_failures += 1
                else:
                    consecutive_retryable_failures = 0
                if consecutive_retryable_failures >= RATE_LIMIT_FAILURE_THRESHOLD:
                    rate_limit_mode = True
                venue = session.execute(
                    select(Venue).where(Venue.venue_ref == venue_payload["venueRef"])
                ).scalar_one_or_none()
                if venue is not None:
                    venue.last_refresh_at = datetime.now(timezone.utc)
                    venue.last_refresh_status = "skipped"
                    session.add(venue)
            update_run_progress(
                session,
                run,
                processed_venues=processed_count,
                succeeded_venues=succeeded_count,
                skipped_venues=len(skipped_venues),
                notes=build_run_summary(
                    message="Refresh running",
                    venue_list_source=venue_list_source,
                    venues_total=len(venues),
                    venues_succeeded=succeeded_count,
                    venues_skipped=len(skipped_venues),
                    venues_cached=cached_count,
                    venues_recovered=retry_recovered_count,
                    venues_live_attempted=live_attempted_count,
                    venues_deferred=deferred_count,
                    rankings_count=run.rankings_count,
                    skipped_venues=skipped_venues[:20],
                    error=(
                        "Rate-limit protection active"
                        if rate_limit_mode
                        else None
                    ),
                ),
            )

        if retry_candidates:
            update_run_progress(
                session,
                run,
                status="running",
                current_venue_ref=None,
                current_venue_name="Retrying skipped venues",
                processed_venues=processed_count,
                succeeded_venues=succeeded_count,
                skipped_venues=len(skipped_venues),
                notes=build_run_summary(
                    message="Retrying skipped venues",
                    venue_list_source=venue_list_source,
                    venues_total=len(venues),
                    venues_succeeded=succeeded_count,
                    venues_skipped=len(skipped_venues),
                    venues_cached=cached_count,
                    venues_recovered=retry_recovered_count,
                    venues_live_attempted=live_attempted_count,
                    venues_deferred=deferred_count,
                    rankings_count=run.rankings_count,
                    skipped_venues=skipped_venues[:20],
                ),
            )

        final_skips: list[dict[str, str | int]] = []
        for venue_payload in retry_candidates:
            success, skip_record = process_venue(venue_payload)
            if success:
                succeeded_count += 1
                retry_recovered_count += 1
                venue = session.execute(
                    select(Venue).where(Venue.venue_ref == venue_payload["venueRef"])
                ).scalar_one_or_none()
                if venue is not None:
                    venue.last_refresh_at = datetime.now(timezone.utc)
                    venue.last_refresh_status = "completed"
                    session.add(venue)
            else:
                assert skip_record is not None
                final_skips.append(skip_record)
                venue = session.execute(
                    select(Venue).where(Venue.venue_ref == venue_payload["venueRef"])
                ).scalar_one_or_none()
                if venue is not None:
                    venue.last_refresh_at = datetime.now(timezone.utc)
                    venue.last_refresh_status = "skipped"
                    session.add(venue)

        if retry_candidates:
            skipped_venues = final_skips

        session.flush()
        observations = list(
            session.execute(
                select(VenueProductPrice)
                .where(VenueProductPrice.ingestion_run_id == run.id)
                .options(joinedload(VenueProductPrice.product))
            ).scalars()
        )
        rankings = calculate_rankings(observations)
        for ranking in rankings:
            session.add(
                VenueRanking(
                    ingestion_run_id=run.id,
                    venue_id=ranking.venue_id,
                    comparable_pints_count=ranking.comparable_pints_count,
                    average_price_gbp=ranking.average_price_gbp,
                    rank_position=ranking.rank_position,
                )
            )

        auto_refresh_at = maybe_schedule_follow_up_refresh(
            rate_limit_mode=rate_limit_mode,
            deferred_count=deferred_count,
        )
        update_run_progress(
            session,
            run,
            status="completed",
            current_venue_ref=None,
            current_venue_name=None,
            total_venues=len(venues),
            processed_venues=processed_count,
            succeeded_venues=succeeded_count,
            skipped_venues=len(skipped_venues),
            rankings_count=len(rankings),
            completed=True,
            notes=build_run_summary(
                message="Refresh completed",
                venue_list_source=venue_list_source,
                venues_total=len(venues),
                venues_succeeded=succeeded_count,
                venues_skipped=len(skipped_venues),
                venues_cached=cached_count,
                venues_recovered=retry_recovered_count,
                venues_live_attempted=live_attempted_count,
                venues_deferred=deferred_count,
                rankings_count=len(rankings),
                skipped_venues=skipped_venues[:20],
                error=(
                    "; ".join(
                        part
                        for part in [
                            f"Used cached data for {cached_count} venues" if cached_count else "",
                            (
                                f"Attempted live refresh for {live_attempted_count} venues"
                                if live_attempted_count
                                else ""
                            ),
                            f"Deferred {deferred_count} venues to later batches" if deferred_count else "",
                            f"Recovered {retry_recovered_count} venues on retry" if retry_recovered_count else "",
                            "Rate-limit protection activated" if rate_limit_mode else "",
                            (
                                f"Auto refresh scheduled for {auto_refresh_at.isoformat()}"
                                if auto_refresh_at is not None
                                else ""
                            ),
                        ]
                        if part
                    ) or None
                ),
            ),
            last_error=None,
        )
        return run
    except Exception as exc:
        session.rollback()
        update_run_progress(
            session,
            run,
            status="failed",
            current_venue_ref=None,
            current_venue_name=None,
            total_venues=run.total_venues,
            processed_venues=run.processed_venues,
            succeeded_venues=run.succeeded_venues,
            skipped_venues=run.skipped_venues,
            rankings_count=run.rankings_count,
            completed=True,
            notes=build_run_summary(
                message="Refresh failed",
                venue_list_source=None,
                venues_total=run.total_venues,
                venues_succeeded=run.succeeded_venues,
                venues_skipped=run.skipped_venues,
                rankings_count=run.rankings_count,
                error=summarize_error(exc),
            ),
            last_error=summarize_error(exc),
        )
        raise


def run_refresh_job() -> None:
    session = SessionLocal()
    try:
        cancel_scheduled_refresh()
        latest_run = get_latest_run(session)
        if latest_run is not None and latest_run.status == "running":
            return
        refresh_rankings(session)
    except Exception:
        return
    finally:
        session.close()


def mark_stale_runs_failed(session: Session) -> int:
    stale_runs = list(
        session.execute(
            select(IngestionRun).where(IngestionRun.status == "running")
        ).scalars()
    )
    if not stale_runs:
        return 0

    for run in stale_runs:
        run.status = "failed"
        run.completed_at = datetime.now(timezone.utc)
        run.current_venue_ref = None
        run.current_venue_name = None
        if not run.last_error:
            run.last_error = "Refresh interrupted by app restart"
        run.notes = build_run_summary(
            message="Refresh interrupted",
            venues_total=run.total_venues,
            venues_succeeded=run.succeeded_venues,
            venues_skipped=run.skipped_venues,
            rankings_count=run.rankings_count,
            error=run.last_error,
        )
        session.add(run)

    session.commit()
    return len(stale_runs)


def get_latest_run(session: Session) -> IngestionRun | None:
    return session.execute(
        select(IngestionRun).order_by(IngestionRun.started_at.desc())
    ).scalars().first()


def get_latest_completed_run(session: Session) -> IngestionRun | None:
    return session.execute(
        select(IngestionRun)
        .where(IngestionRun.status == "completed")
        .order_by(IngestionRun.completed_at.desc(), IngestionRun.id.desc())
    ).scalars().first()


def get_latest_rankings(session: Session) -> list[VenueRanking]:
    latest_run = get_latest_completed_run(session)
    if latest_run is None:
        return []
    return list(
        session.execute(
            select(VenueRanking)
            .where(VenueRanking.ingestion_run_id == latest_run.id)
            .order_by(VenueRanking.rank_position.asc())
            .options(joinedload(VenueRanking.venue))
        ).scalars()
    )


def latest_rankings_payload(session: Session) -> dict:
    latest_run = get_latest_run(session)
    latest_completed_run = get_latest_completed_run(session)
    rankings = get_latest_rankings(session)
    common_products_by_venue: dict[int, list[dict[str, str | float]]] = {}
    run_summary = parse_run_summary(latest_run.notes if latest_run else None)
    next_auto_refresh_at = get_next_auto_refresh_at()

    if latest_completed_run is not None:
        observations = list(
            session.execute(
                select(VenueProductPrice)
                .where(VenueProductPrice.ingestion_run_id == latest_completed_run.id)
                .options(joinedload(VenueProductPrice.product))
            ).scalars()
        )
        common_products = shared_product_names(observations)
        grouped: dict[int, list[VenueProductPrice]] = {}
        for observation in observations:
            if observation.product.normalized_name not in common_products:
                continue
            grouped.setdefault(observation.venue_id, []).append(observation)
        for venue_id, venue_observations in grouped.items():
            common_products_by_venue[venue_id] = [
                {
                    "name": observation.source_product_name,
                    "price_gbp": observation.price_gbp,
                }
                for observation in sorted(
                    venue_observations, key=lambda item: (item.price_gbp, item.source_product_name)
                )[:3]
            ]

    payload = []
    for ranking in rankings:
        venue = ranking.venue
        payload.append(
            {
                "rank": ranking.rank_position,
                "venue_ref": venue.venue_ref,
                "venue_name": venue.name,
                "town": venue.town,
                "postcode": venue.postcode,
                "latitude": venue.latitude,
                "longitude": venue.longitude,
                "comparable_pints_count": ranking.comparable_pints_count,
                "average_price_gbp": ranking.average_price_gbp,
                "sample_pints": common_products_by_venue.get(venue.id, []),
            }
        )
    return {
        "latest_run_id": latest_run.id if latest_run else None,
        "status": latest_run.status if latest_run else "idle",
        "last_refreshed_at": (
            latest_completed_run.completed_at.isoformat()
            if latest_completed_run and latest_completed_run.completed_at
            else None
        ),
        "next_auto_refresh_at": next_auto_refresh_at.isoformat() if next_auto_refresh_at else None,
        "progress": {
            "total_venues": latest_run.total_venues if latest_run else 0,
            "processed_venues": latest_run.processed_venues if latest_run else 0,
            "succeeded_venues": latest_run.succeeded_venues if latest_run else 0,
            "skipped_venues": latest_run.skipped_venues if latest_run else 0,
            "rankings_count": latest_run.rankings_count if latest_run else 0,
            "current_venue_ref": latest_run.current_venue_ref if latest_run else None,
            "current_venue_name": latest_run.current_venue_name if latest_run else None,
        },
        "summary": run_summary,
        "last_error": latest_run.last_error if latest_run else None,
        "rankings": payload,
    }


def latest_venue_prices_payload(session: Session, venue_ref: int) -> dict | None:
    latest_run = get_latest_completed_run(session)
    if latest_run is None:
        return None

    venue = session.execute(
        select(Venue).where(Venue.venue_ref == venue_ref)
    ).scalar_one_or_none()
    if venue is None:
        return None

    ranking = session.execute(
        select(VenueRanking)
        .where(
            VenueRanking.ingestion_run_id == latest_run.id,
            VenueRanking.venue_id == venue.id,
        )
    ).scalar_one_or_none()

    observations = list(
        session.execute(
            select(VenueProductPrice)
            .where(
                VenueProductPrice.ingestion_run_id == latest_run.id,
                VenueProductPrice.venue_id == venue.id,
            )
            .options(joinedload(VenueProductPrice.product))
            .order_by(VenueProductPrice.price_gbp.asc(), VenueProductPrice.source_product_name.asc())
        ).scalars()
    )
    if not observations:
        return None

    return {
        "latest_run_id": latest_run.id,
        "last_refreshed_at": latest_run.completed_at.isoformat() if latest_run.completed_at else None,
        "venue": {
            "venue_ref": venue.venue_ref,
            "name": venue.name,
            "town": venue.town,
            "postcode": venue.postcode,
            "latitude": venue.latitude,
            "longitude": venue.longitude,
        },
        "ranking": {
            "rank": ranking.rank_position if ranking else None,
            "average_price_gbp": ranking.average_price_gbp if ranking else None,
            "comparable_pints_count": ranking.comparable_pints_count if ranking else len(observations),
        },
        "prices": [
            {
                "name": observation.source_product_name,
                "price_gbp": observation.price_gbp,
                "portion": observation.portion,
                "units": observation.units,
            }
            for observation in observations
        ],
    }


def latest_run_payload(session: Session) -> dict:
    latest_run = get_latest_run(session)
    summary = parse_run_summary(latest_run.notes if latest_run else None)
    next_auto_refresh_at = get_next_auto_refresh_at()
    return {
        "latest_run_id": latest_run.id if latest_run else None,
        "status": latest_run.status if latest_run else "idle",
        "started_at": latest_run.started_at.isoformat() if latest_run else None,
        "completed_at": latest_run.completed_at.isoformat() if latest_run and latest_run.completed_at else None,
        "next_auto_refresh_at": next_auto_refresh_at.isoformat() if next_auto_refresh_at else None,
        "progress": {
            "total_venues": latest_run.total_venues if latest_run else 0,
            "processed_venues": latest_run.processed_venues if latest_run else 0,
            "succeeded_venues": latest_run.succeeded_venues if latest_run else 0,
            "skipped_venues": latest_run.skipped_venues if latest_run else 0,
            "rankings_count": latest_run.rankings_count if latest_run else 0,
            "current_venue_ref": latest_run.current_venue_ref if latest_run else None,
            "current_venue_name": latest_run.current_venue_name if latest_run else None,
        },
        "summary": summary,
        "last_error": latest_run.last_error if latest_run else None,
    }
