#!/usr/bin/env python3

import argparse
import gzip
import json
import re
import sys
from dataclasses import dataclass
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


API_BASE = "https://ca.jdw-apps.net/api/v0.1"
GLOBAL_VENUES_URL = "https://oandp-appmgr-prod.s3.eu-west-2.amazonaws.com/global.json"
AUTH_TOKEN = "Bearer 1|SFS9MMnn5deflq0BMcUTSijwSMBB4mc7NSG2rOhqb2765466"
USER_AGENT = "spoonsCompare/0.1"


@dataclass
class Drink:
    name: str
    price_gbp: float
    units: float
    ppu: float
    portion: str


def fetch_json(url: str, auth: bool = False) -> Any:
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "application/json",
        "Accept-Encoding": "identity",
    }
    if auth:
        headers["Authorization"] = AUTH_TOKEN

    request = Request(url, headers=headers)
    with urlopen(request) as response:
        body = response.read()
        if response.headers.get("Content-Encoding") == "gzip" or body[:2] == b"\x1f\x8b":
            body = gzip.decompress(body)
        return json.loads(body.decode("utf-8"))


def get_open_venue_ids() -> set[int]:
    payload = fetch_json(GLOBAL_VENUES_URL)
    return {venue["identifier"] for venue in payload["venues"]}


def get_venues() -> list[dict[str, Any]]:
    payload = fetch_json(f"{API_BASE}/venues", auth=True)
    open_ids = get_open_venue_ids()
    return [venue for venue in payload["data"] if venue["venueRef"] in open_ids]


def normalize_name(value: str) -> str:
    lowered = value.casefold()
    lowered = lowered.replace("’", "").replace("'", "")
    lowered = re.sub(r"[^a-z0-9]+", " ", lowered)
    return " ".join(lowered.split())


def find_matching_venues(name_query: str) -> list[dict[str, Any]]:
    normalized_query = normalize_name(name_query)
    matches = []
    for venue in get_venues():
        if normalized_query in normalize_name(venue["name"]):
            matches.append(venue)
    return matches


def get_venue_details(venue: dict[str, Any]) -> dict[str, Any]:
    payload = fetch_json(f"{API_BASE}/venues/{venue['venueRef']}", auth=True)
    return payload["data"]


def get_menus(venue: dict[str, Any], sales_area_id: int) -> list[dict[str, Any]]:
    url = (
        f"{API_BASE}/{venue['franchise']}/venues/{venue['venueRef']}"
        f"/sales-areas/{sales_area_id}/menus"
    )
    payload = fetch_json(url, auth=True)
    return payload["data"]


def get_menu(menu: dict[str, Any]) -> dict[str, Any]:
    url = (
        f"{API_BASE}/{menu['franchise']}/venues/{menu['venueRef']}"
        f"/sales-areas/{menu['salesAreaId']}/menus/{menu['id']}"
    )
    return fetch_json(url, auth=True)


def strength_and_volume_to_units(strength: float, volume_ml: float) -> float:
    return (strength * volume_ml) / 1000.0


def extract_strength(description: str) -> float | None:
    match = re.search(r"(\d?\d?\.?\d?\d)%\s?ABV", description)
    return float(match.group(1)) if match else None


def extract_volume(description: str) -> float | None:
    match = re.search(r"(\d?\d\d)ml", description)
    return float(match.group(1)) if match else None


def flatten_drink_products(menu_payload: dict[str, Any]) -> list[dict[str, Any]]:
    products_by_id: dict[int, dict[str, Any]] = {}
    for category in menu_payload["data"]["categories"]:
        for item_group in category["itemGroups"]:
            for item in item_group["items"]:
                if item.get("itemType") != "product":
                    continue
                if item.get("isOutOfStock"):
                    continue
                products_by_id[item["id"]] = item
    return list(products_by_id.values())


def best_drink_option(product: dict[str, Any]) -> Drink | None:
    description = product.get("description", "")
    strength = extract_strength(description)
    description_volume = extract_volume(description)

    best: Drink | None = None
    for portion in product["options"]["portion"]["options"]:
        label = portion["label"]
        units = None

        volume_match = re.search(r"(\d?\d\d)ml", label)
        units_match = re.search(r"(\d?\.?\d?\d) unit", label)

        volume = float(volume_match.group(1)) if volume_match else None
        if units_match:
            units = float(units_match.group(1))
        elif label == "Pint" and strength is not None:
            units = strength_and_volume_to_units(strength, 568)
        elif label in {"Half pint", "Half Pint", "Half"} and strength is not None:
            units = strength_and_volume_to_units(strength, 284)
        elif strength is not None and volume is not None:
            units = strength_and_volume_to_units(strength, volume)
        elif strength is not None and description_volume is not None:
            units = strength_and_volume_to_units(strength, description_volume)
        elif label == "Single" and strength is not None:
            units = strength_and_volume_to_units(strength, 25)
        elif label == "Double" and strength is not None:
            units = strength_and_volume_to_units(strength, 50)

        if units is None or units <= 0:
            continue

        price_gbp = float(portion["value"]["price"]["value"])
        ppu = price_gbp / units
        candidate = Drink(
            name=product["name"],
            price_gbp=price_gbp,
            units=units,
            ppu=ppu,
            portion=label,
        )
        if best is None or candidate.ppu < best.ppu:
            best = candidate

    return best


def get_drinks_for_venue(venue: dict[str, Any]) -> list[Drink]:
    detailed_venue = get_venue_details(venue)
    sales_areas = detailed_venue.get("salesAreas", [])
    if not sales_areas:
        return []

    menus = get_menus(detailed_venue, sales_areas[0]["id"])
    drinks_menu = next((menu for menu in menus if menu["name"] == "Drinks"), None)
    if drinks_menu is None:
        return []

    detailed_menu = get_menu(drinks_menu)
    drinks = []
    for product in flatten_drink_products(detailed_menu):
        best = best_drink_option(product)
        if best is not None:
            drinks.append(best)
    return sorted(drinks, key=lambda drink: drink.ppu)


def format_money(price_gbp: float) -> str:
    return f"GBP {price_gbp:.2f}"


def print_matches(matches: list[dict[str, Any]]) -> None:
    print("Multiple venues matched. Try a more specific name:")
    for venue in matches:
        address = venue.get("address", {})
        town = address.get("town") or "Unknown town"
        postcode = address.get("postcode") or "Unknown postcode"
        print(f"- {venue['name']} ({town}, {postcode})")


def print_drinks(venue: dict[str, Any], drinks: list[Drink], limit: int) -> None:
    address = venue.get("address", {})
    town = address.get("town") or "Unknown town"
    postcode = address.get("postcode") or "Unknown postcode"
    print(f"{venue['name']} - {town} {postcode}")
    print()
    print(f"{'Drink':40} {'Portion':12} {'Price':10} {'Units':>7} {'PPU':>10}")
    print("-" * 84)
    for drink in drinks[:limit]:
        print(
            f"{drink.name[:40]:40} "
            f"{drink.portion[:12]:12} "
            f"{format_money(drink.price_gbp):10} "
            f"{drink.units:7.2f} "
            f"{drink.ppu:10.2f}"
        )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Find drink prices for a Wetherspoons venue."
    )
    parser.add_argument(
        "venue_name",
        nargs="?",
        default="The Bishop's Mill",
        help="Venue name to search for. Defaults to The Bishop's Mill.",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=25,
        help="Number of drinks to show. Defaults to 25.",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    try:
        matches = find_matching_venues(args.venue_name)
        if not matches:
            print(f"No venue found matching: {args.venue_name}", file=sys.stderr)
            return 1
        if len(matches) > 1:
            exact_matches = [
                venue
                for venue in matches
                if normalize_name(venue["name"]) == normalize_name(args.venue_name)
            ]
            if len(exact_matches) == 1:
                matches = exact_matches
            else:
                print_matches(matches)
                return 2

        venue = matches[0]
        drinks = get_drinks_for_venue(venue)
        if not drinks:
            print(f"No drink prices found for {venue['name']}", file=sys.stderr)
            return 3

        print_drinks(venue, drinks, args.limit)
        return 0
    except HTTPError as exc:
        print(f"HTTP error: {exc.code} {exc.reason}", file=sys.stderr)
        return 4
    except URLError as exc:
        print(f"Network error: {exc.reason}", file=sys.stderr)
        return 5


if __name__ == "__main__":
    raise SystemExit(main())
