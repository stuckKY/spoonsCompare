#!/usr/bin/env python3

import gzip
import json
import re
from typing import Any
from urllib.request import Request, urlopen

from app.schemas import PintObservation


API_BASE = "https://ca.jdw-apps.net/api/v0.1"
GLOBAL_VENUES_URL = "https://oandp-appmgr-prod.s3.eu-west-2.amazonaws.com/global.json"
AUTH_TOKEN = "Bearer 1|SFS9MMnn5deflq0BMcUTSijwSMBB4mc7NSG2rOhqb2765466"
USER_AGENT = "spoonsCompare/0.2"


def normalize_name(value: str) -> str:
    lowered = value.casefold()
    lowered = lowered.replace("’", "").replace("'", "")
    lowered = re.sub(r"[^a-z0-9]+", " ", lowered)
    return " ".join(lowered.split())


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


def extract_strength(description: str) -> float | None:
    match = re.search(r"(\d?\d?\.?\d?\d)%\s?ABV", description)
    return float(match.group(1)) if match else None


def strength_and_volume_to_units(strength: float, volume_ml: float) -> float:
    return (strength * volume_ml) / 1000.0


def best_pint_option(product: dict[str, Any]) -> PintObservation | None:
    description = product.get("description", "")
    strength = extract_strength(description)

    pint_portion = next(
        (
            portion
            for portion in product["options"]["portion"]["options"]
            if portion["label"] == "Pint"
        ),
        None,
    )
    if pint_portion is None:
        return None

    units = strength_and_volume_to_units(strength, 568) if strength is not None else None
    return PintObservation(
        source_product_id=product["id"],
        source_product_name=product["name"],
        normalized_product_name=normalize_name(product["name"]),
        display_product_name=product["name"],
        price_gbp=float(pint_portion["value"]["price"]["value"]),
        units=units,
        portion="Pint",
    )


class WetherspoonsClient:
    def get_open_venue_ids(self) -> set[int]:
        payload = fetch_json(GLOBAL_VENUES_URL)
        return {venue["identifier"] for venue in payload["venues"]}

    def get_venues(self) -> list[dict[str, Any]]:
        payload = fetch_json(f"{API_BASE}/venues", auth=True)
        open_ids = self.get_open_venue_ids()
        return [venue for venue in payload["data"] if venue["venueRef"] in open_ids]

    def get_venue_details(self, venue: dict[str, Any]) -> dict[str, Any]:
        payload = fetch_json(f"{API_BASE}/venues/{venue['venueRef']}", auth=True)
        return payload["data"]

    def get_menus(self, venue: dict[str, Any], sales_area_id: int) -> list[dict[str, Any]]:
        url = (
            f"{API_BASE}/{venue['franchise']}/venues/{venue['venueRef']}"
            f"/sales-areas/{sales_area_id}/menus"
        )
        payload = fetch_json(url, auth=True)
        return payload["data"]

    def get_menu(self, menu: dict[str, Any]) -> dict[str, Any]:
        url = (
            f"{API_BASE}/{menu['franchise']}/venues/{menu['venueRef']}"
            f"/sales-areas/{menu['salesAreaId']}/menus/{menu['id']}"
        )
        return fetch_json(url, auth=True)

    def flatten_menu_products(self, menu_payload: dict[str, Any]) -> list[dict[str, Any]]:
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

    def get_pints_for_venue(self, venue: dict[str, Any]) -> list[PintObservation]:
        detailed_venue = self.get_venue_details(venue)
        sales_areas = detailed_venue.get("salesAreas", [])
        if not sales_areas:
            return []

        menus = self.get_menus(detailed_venue, sales_areas[0]["id"])
        drinks_menu = next((menu for menu in menus if menu["name"] == "Drinks"), None)
        if drinks_menu is None:
            return []

        detailed_menu = self.get_menu(drinks_menu)
        observations = []
        for product in self.flatten_menu_products(detailed_menu):
            pint = best_pint_option(product)
            if pint is not None:
                observations.append(pint)
        return observations

