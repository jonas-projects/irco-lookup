"""Address lookup for the New appointment mirror: type, pick a real place, never a free-typed address.

Boostlingo's own form uses the Google Maps Places library in the browser. Here the
lookup runs on the server so no key reaches the page:

- With GOOGLE_MAPS_API_KEY in .env: Google Places API (New) autocomplete and place
  details, which gives the same place ids and coordinates Boostlingo stores.
- Without a key: the US Census Bureau geocoder, free and keyless. It matches complete
  US street addresses (no place names) and gives coordinates but no Google place id.

Both return the AppointmentLocationModel shape Boostlingo's form saves.
"""

import json
import re
import time
import threading
from urllib.parse import quote

import requests

TIMEOUT = 10
US_COUNTRY_ID = 185
GOOGLE_AUTOCOMPLETE = "https://places.googleapis.com/v1/places:autocomplete"
GOOGLE_DETAILS = "https://places.googleapis.com/v1/places/{place_id}"
CENSUS = "https://geocoding.geo.census.gov/geocoder/locations/onelineaddress"
SUGGEST_MAX_AGE = 10 * 60
DETAILS_MAX_AGE = 24 * 3600


class PlacesError(Exception):
    pass


DIRECTIONS = {"N", "S", "E", "W", "NE", "NW", "SE", "SW"}


def _title(text: str) -> str:
    """Title-case an all-caps Census address but keep N/NE/SW… and ordinals like 42ND as they are."""
    words = []
    for w in (text or "").split():
        if w in DIRECTIONS or (w[:1].isdigit() and w.upper() == w):
            words.append(w if not w[:1].isdigit() else w.lower() if len(w) > 2 and w[-2:].isalpha() else w)
        else:
            words.append(w.title())
    return " ".join(words)


class Places:
    def __init__(self, google_key: str = "", bias: tuple[float, float] = (45.5231, -122.6765), radius_m: float = 50000.0,  # Google allows at most 50 km
                 bias_city: str = "Portland, OR"):
        self.google_key = (google_key or "").strip()
        self.bias = bias
        self.radius_m = radius_m
        self.bias_city = bias_city  # appended to a street-only query for the Census geocoder, which needs a city or zip
        self._cache: dict[str, tuple[float, object]] = {}
        self._lock = threading.Lock()

    @property
    def provider(self) -> str:
        return "google" if self.google_key else "census"

    def _cached(self, key: str, fetch, max_age: float):
        with self._lock:
            hit = self._cache.get(key)
            if hit and time.time() - hit[0] < max_age:
                return hit[1]
        value = fetch()
        with self._lock:
            self._cache[key] = (time.time(), value)
            if len(self._cache) > 500:
                for k, _ in sorted(self._cache.items(), key=lambda kv: kv[1][0])[:100]:
                    self._cache.pop(k, None)
        return value

    # --- suggestions: what the user picks from ---------------------------------------------

    def suggest(self, text: str, limit: int = 6) -> list[dict]:
        """Places matching what was typed: [{key, label, detail}]. `key` is what the form keeps once
        one is picked; resolve(key) turns it into the location to save."""
        text = (text or "").strip()
        if len(text) < 3:
            return []
        fetch = (lambda: self._google_suggest(text, limit)) if self.google_key else (lambda: self._census_search(text, limit))
        return self._cached(f"suggest:{self.provider}:{text.lower()}", fetch, SUGGEST_MAX_AGE)

    def resolve(self, key: str) -> dict | None:
        """The full location for a picked suggestion, as Boostlingo's AppointmentLocationModel."""
        key = (key or "").strip()
        if not key:
            return None
        if key.startswith("census:"):
            matches = self._cached(f"census:{key[7:].lower()}", lambda: self._census_search(key[7:], 1, resolve=True), DETAILS_MAX_AGE)
            return matches[0]["location"] if matches else None
        if key.startswith("google:") and self.google_key:
            return self._cached(f"details:{key}", lambda: self._google_details(key[7:]), DETAILS_MAX_AGE)
        return None

    # --- Google Places API (New) ---------------------------------------------------------------

    def _google(self, method: str, url: str, **kw) -> dict:
        headers = {"X-Goog-Api-Key": self.google_key, "Content-Type": "application/json"}
        headers.update(kw.pop("headers", {}))
        try:
            resp = requests.request(method, url, headers=headers, timeout=TIMEOUT, **kw)
        except requests.RequestException as exc:
            raise PlacesError(f"Couldn't reach Google Places ({type(exc).__name__}).")
        if resp.status_code != 200:
            detail = ""
            try:
                detail = resp.json().get("error", {}).get("message", "")
            except ValueError:
                pass
            raise PlacesError(f"Google Places answered HTTP {resp.status_code}. {detail}".strip())
        return resp.json() if resp.content else {}

    def _google_suggest(self, text: str, limit: int) -> list[dict]:
        body = {"input": text, "includedRegionCodes": ["us"],
                "locationBias": {"circle": {"center": {"latitude": self.bias[0], "longitude": self.bias[1]}, "radius": self.radius_m}}}
        found = self._google("POST", GOOGLE_AUTOCOMPLETE, data=json.dumps(body))
        out = []
        for s in found.get("suggestions") or []:
            p = s.get("placePrediction") or {}
            if not p.get("placeId"):
                continue
            fmt = p.get("structuredFormat") or {}
            out.append({"key": f"google:{p['placeId']}",
                        "label": (fmt.get("mainText") or {}).get("text") or (p.get("text") or {}).get("text") or "",
                        "detail": (fmt.get("secondaryText") or {}).get("text") or ""})
            if len(out) >= limit:
                break
        return out

    def _google_details(self, place_id: str) -> dict | None:
        found = self._google("GET", GOOGLE_DETAILS.format(place_id=quote(place_id, safe="")),
                             headers={"X-Goog-FieldMask": "id,formattedAddress,shortFormattedAddress,location,addressComponents,displayName"})
        if not found.get("id"):
            return None
        comp = {}
        for c in found.get("addressComponents") or []:
            for t in c.get("types") or []:
                comp.setdefault(t, (c.get("longText") or "", c.get("shortText") or ""))
        # short forms ("NE Killingsworth St"), as Boostlingo's saved locations store them
        street = " ".join(p for p in [comp.get("street_number", ("", ""))[0], comp.get("route", ("", ""))[1]] if p)
        city = (comp.get("locality") or comp.get("postal_town") or comp.get("sublocality") or ("", ""))[0]
        state = comp.get("administrative_area_level_1", ("", ""))[1]
        zipcode = comp.get("postal_code", ("", ""))[0]
        country = comp.get("country", ("", "US"))[1]
        loc = found.get("location") or {}
        formatted = found.get("formattedAddress") or ""
        name = (found.get("displayName") or {}).get("text") or ""
        return self._location(name=f"{name}, {formatted}" if name and name not in formatted else formatted,
                              display=formatted, street=street, city=city, state=state, zipcode=zipcode,
                              lat=loc.get("latitude") or 0, lng=loc.get("longitude") or 0,
                              place_id=found["id"], is_us=country == "US")

    # --- US Census Bureau geocoder (keyless fallback) -------------------------------------------

    def _census_search(self, text: str, limit: int, resolve: bool = False) -> list[dict]:
        try:
            resp = requests.get(CENSUS, params={"address": text, "benchmark": "Public_AR_Current", "format": "json"}, timeout=TIMEOUT)
        except requests.RequestException as exc:
            raise PlacesError(f"Couldn't reach the Census geocoder ({type(exc).__name__}).")
        if resp.status_code != 200:
            raise PlacesError(f"The Census geocoder answered HTTP {resp.status_code}.")
        try:
            matches = resp.json().get("result", {}).get("addressMatches") or []
        except ValueError:
            matches = []
        # A street without a city or zip (what people type first) matches nothing: try it in the usual city.
        if not matches and not resolve and self.bias_city and not re.search(r"\b\d{5}\b|,\s*[A-Za-z]{2}\s*$|,", text):
            return self._census_search(f"{text}, {self.bias_city}", limit)
        out = []
        for m in matches[:limit]:
            address = m.get("matchedAddress") or ""
            comp = m.get("addressComponents") or {}
            coords = m.get("coordinates") or {}
            street = _title(address.split(", ")[0])
            city, state, zipcode = _title(comp.get("city") or ""), comp.get("state") or "", comp.get("zip") or ""
            display = ", ".join(p for p in [street, city, f"{state} {zipcode}".strip()] if p)
            location = self._location(name=display, display=display, street=street, city=city, state=state, zipcode=zipcode,
                                      lat=coords.get("y") or 0, lng=coords.get("x") or 0, place_id=None, is_us=True)
            out.append({"key": f"census:{address}", "label": street, "detail": f"{city}, {state} {zipcode}".strip(", "),
                        "location": location})
        return out

    # --- the shape Boostlingo saves ------------------------------------------------------------

    @staticmethod
    def _location(name, display, street, city, state, zipcode, lat, lng, place_id, is_us) -> dict:
        return {
            "name": name or display, "displayName": display or name, "streetAddress": display or name,
            "placeId": place_id, "latitude": lat, "longitude": lng,
            "addressLine1": street or None, "addressLine2": None, "city": city or None, "state": state or None,
            "zipCode": zipcode or None, "countryId": US_COUNTRY_ID if is_us else None, "isUsa": bool(is_us),
            "companyAccountLocationId": None, "companyAccountLocationName": None, "zoneId": None, "suite": None,
        }
