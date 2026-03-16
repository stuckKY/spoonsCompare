from dataclasses import dataclass


@dataclass
class PintObservation:
    source_product_id: int
    source_product_name: str
    normalized_product_name: str
    display_product_name: str
    price_gbp: float
    units: float | None
    portion: str


@dataclass
class VenueRankingResult:
    venue_id: int
    comparable_pints_count: int
    average_price_gbp: float
    rank_position: int

