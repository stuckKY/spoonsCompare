from app.models import Product, VenueProductPrice
from app.services.ranking import calculate_rankings, shared_product_names


def make_price(venue_id: int, product_id: int, normalized_name: str, price: float) -> VenueProductPrice:
    product = Product(id=product_id, normalized_name=normalized_name, display_name=normalized_name.title())
    return VenueProductPrice(
        venue_id=venue_id,
        product_id=product_id,
        product=product,
        ingestion_run_id=1,
        source_product_id=product_id,
        source_product_name=normalized_name.title(),
        price_gbp=price,
        units=2.0,
        portion="Pint",
    )


def test_shared_products_require_more_than_one_venue() -> None:
    observations = [
        make_price(1, 1, "ruddles best", 1.99),
        make_price(2, 1, "ruddles best", 2.09),
        make_price(1, 2, "guest ale", 2.49),
    ]

    shared = shared_product_names(observations)

    assert shared == {"ruddles best"}


def test_calculate_rankings_orders_by_average_price() -> None:
    observations = [
        make_price(1, 1, "ruddles best", 1.99),
        make_price(2, 1, "ruddles best", 2.19),
        make_price(1, 2, "doom bar", 2.49),
        make_price(2, 2, "doom bar", 2.79),
    ]

    rankings = calculate_rankings(observations)

    assert [ranking.venue_id for ranking in rankings] == [1, 2]
    assert rankings[0].average_price_gbp == 2.24
    assert rankings[0].comparable_pints_count == 2

