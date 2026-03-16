from app.api_client import best_pint_option, normalize_name


def test_normalize_name_handles_apostrophes() -> None:
    assert normalize_name("The Bishop's Mill") == "the bishops mill"
    assert normalize_name("The Bishops’ Mill") == "the bishops mill"


def test_best_pint_option_filters_to_exact_pint() -> None:
    product = {
        "id": 123,
        "name": "Ruddles Best",
        "description": "3.7% ABV amber ale",
        "options": {
            "portion": {
                "options": [
                    {"label": "Half pint", "value": {"price": {"value": 1.09}}},
                    {"label": "Pint", "value": {"price": {"value": 1.99}}},
                ]
            }
        },
    }

    observation = best_pint_option(product)

    assert observation is not None
    assert observation.portion == "Pint"
    assert observation.price_gbp == 1.99
    assert observation.normalized_product_name == "ruddles best"

