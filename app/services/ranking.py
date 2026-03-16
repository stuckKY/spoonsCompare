from collections import defaultdict

from app.models import VenueProductPrice
from app.schemas import VenueRankingResult


def shared_product_names(observations: list[VenueProductPrice]) -> set[str]:
    venues_by_product: dict[str, set[int]] = defaultdict(set)
    for observation in observations:
        venues_by_product[observation.product.normalized_name].add(observation.venue_id)
    return {
        product_name
        for product_name, venue_ids in venues_by_product.items()
        if len(venue_ids) > 1
    }


def calculate_rankings(observations: list[VenueProductPrice]) -> list[VenueRankingResult]:
    common_products = shared_product_names(observations)
    if not common_products:
        return []

    prices_by_venue: dict[int, list[float]] = defaultdict(list)
    for observation in observations:
        if observation.product.normalized_name not in common_products:
            continue
        prices_by_venue[observation.venue_id].append(observation.price_gbp)

    ranked = sorted(
        (
            (
                venue_id,
                len(prices),
                sum(prices) / len(prices),
            )
            for venue_id, prices in prices_by_venue.items()
            if prices
        ),
        key=lambda item: (item[2], -item[1], item[0]),
    )

    return [
        VenueRankingResult(
            venue_id=venue_id,
            comparable_pints_count=comparable_count,
            average_price_gbp=average_price,
            rank_position=index + 1,
        )
        for index, (venue_id, comparable_count, average_price) in enumerate(ranked)
    ]

