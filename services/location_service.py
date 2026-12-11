import json
import math
import socket
import time
import urllib.error
import urllib.parse
import urllib.request


class LocationInsightService:
    USER_AGENT = "MediAICareCompanion/1.0 (health assistant demo)"

    SYMPTOM_SPECIALTY_MAP = [
        (("bone", "fracture", "joint", "back pain", "knee", "leg pain"), ("orthopedic doctor", "Orthopedic / bone specialist")),
        (("chest pain", "heart", "bp", "pressure"), ("cardiologist", "Cardiology / heart care")),
        (("pregnancy", "period", "women", "delivery"), ("gynecologist", "Gynecology / maternity care")),
        (("child", "baby", "pediatric", "kid"), ("child specialist", "Pediatrics / child care")),
        (("cough", "breathing", "asthma", "lung"), ("lung specialist", "Pulmonology / breathing care")),
        (("skin", "itching", "rash"), ("dermatologist", "Dermatology / skin care")),
        (("stomach", "vomit", "gas", "loose motion"), ("gastroenterologist", "Gastro / digestive care")),
    ]

    @staticmethod
    def sanitize_external_url(raw_url: object) -> str:
        if not isinstance(raw_url, str):
            return ""
        candidate = raw_url.strip()
        if not candidate:
            return ""
        parsed = urllib.parse.urlsplit(candidate)
        if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
            return ""
        if parsed.username or parsed.password:
            return ""
        return candidate

    def search_healthcare(self, location: str, symptoms: str) -> dict[str, object]:
        geocoded = self._geocode(location)
        specialty_query, consultation_reason = self._detect_specialty(symptoms)
        if not geocoded:
            return {
                "center": None,
                "specialty_query": specialty_query,
                "consultation_reason": consultation_reason,
                "places": [],
                "map_query": f"{specialty_query} near {location}".strip(),
            }

        places = self._search_overpass_healthcare(
            geocoded["lat"],
            geocoded["lon"],
            specialty_query,
            location,
        )
        ranked_places = self._rank_places(places, geocoded["lat"], geocoded["lon"])
        return {
            "center": geocoded,
            "specialty_query": specialty_query,
            "consultation_reason": consultation_reason,
            "places": ranked_places[:10],
            "map_query": f"{specialty_query} near {location}".strip(),
        }

    def search_local_risks(self, location: str) -> dict[str, object]:
        geocoded = self._geocode(location)
        if not geocoded:
            return {"center": None, "risks": []}

        query = f"""
        [out:json][timeout:25];
        (
          node(around:7000,{geocoded['lat']},{geocoded['lon']})["landuse"="industrial"];
          way(around:7000,{geocoded['lat']},{geocoded['lon']})["landuse"="industrial"];
          node(around:7000,{geocoded['lat']},{geocoded['lon']})["man_made"="works"];
          way(around:7000,{geocoded['lat']},{geocoded['lon']})["man_made"="works"];
          node(around:7000,{geocoded['lat']},{geocoded['lon']})["amenity"="waste_transfer_station"];
          way(around:7000,{geocoded['lat']},{geocoded['lon']})["amenity"="waste_transfer_station"];
        );
        out center tags;
        """
        data = self._http_json(
            "https://overpass-api.de/api/interpreter",
            data=query.encode("utf-8"),
            default={"elements": []},
        )
        risks: list[dict[str, object]] = []
        for element in data.get("elements", []):
            tags = element.get("tags", {})
            lat = element.get("lat") or element.get("center", {}).get("lat")
            lon = element.get("lon") or element.get("center", {}).get("lon")
            if lat is None or lon is None:
                continue
            name = tags.get("name") or tags.get("operator") or tags.get("industrial") or "Industrial or waste site"
            risk_type = tags.get("landuse") or tags.get("man_made") or tags.get("amenity") or "risk"
            risks.append(
                {
                    "name": name,
                    "type": risk_type,
                    "lat": float(lat),
                    "lon": float(lon),
                    "distance_km": round(self._distance_km(geocoded["lat"], geocoded["lon"], float(lat), float(lon)), 1),
                }
            )

        risks.sort(key=lambda item: item["distance_km"])
        return {"center": geocoded, "risks": risks[:10]}

    def get_weather(self, location: str) -> dict[str, object]:
        geocoded = self._geocode(location)
        if not geocoded:
            return {}

        url = (
            "https://api.open-meteo.com/v1/forecast?"
            f"latitude={geocoded['lat']}&longitude={geocoded['lon']}"
            "&current=temperature_2m,apparent_temperature,relative_humidity_2m,weather_code,wind_speed_10m"
            "&daily=temperature_2m_max,temperature_2m_min,precipitation_probability_max"
            "&timezone=auto"
        )
        data = self._http_json(url)
        current = data.get("current", {})
        daily = data.get("daily", {})
        return {
            "location": geocoded["display_name"],
            "current": current,
            "today": {
                "max_temp": self._safe_index(daily.get("temperature_2m_max"), 0),
                "min_temp": self._safe_index(daily.get("temperature_2m_min"), 0),
                "rain_chance": self._safe_index(daily.get("precipitation_probability_max"), 0),
            },
        }

    def build_weather_precautions(self, weather: dict[str, object]) -> list[str]:
        if not weather:
            return ["Weather information is unavailable right now. Keep hydration and sun/rain protection in mind."]

        current = weather.get("current", {})
        today = weather.get("today", {})
        precautions = []
        temp = current.get("temperature_2m")
        rain_chance = today.get("rain_chance")
        wind_speed = current.get("wind_speed_10m")

        if isinstance(temp, (int, float)) and temp >= 34:
            precautions.append("It is hot today. Drink more water, avoid direct afternoon sun, and watch for dizziness or dehydration.")
        elif isinstance(temp, (int, float)) and temp <= 18:
            precautions.append("It may feel cool today. Keep children and older adults protected from cold exposure.")

        if isinstance(rain_chance, (int, float)) and rain_chance >= 55:
            precautions.append("Rain possibility is high. Keep drinking water safe, avoid stagnant water, and use mosquito protection.")

        if isinstance(wind_speed, (int, float)) and wind_speed >= 25:
            precautions.append("Wind is stronger today. Dust exposure may rise, so a mask can help in polluted or industrial streets.")

        if not precautions:
            precautions.append("Today's weather looks moderate. Maintain hydration, clean food and water habits, and protect yourself from dust if nearby pollution exists.")

        return precautions

    def _detect_specialty(self, symptoms: str) -> tuple[str, str]:
        lowered = (symptoms or "").lower()
        for keywords, result in self.SYMPTOM_SPECIALTY_MAP:
            if any(keyword in lowered for keyword in keywords):
                return result
        return "general hospital", "General medicine / physician consultation is a reasonable first step for the described symptoms."

    def _search_overpass_healthcare(self, lat: float, lon: float, specialty_query: str, location: str) -> list[dict[str, object]]:
        query = f"""
        [out:json][timeout:25];
        (
          node(around:8000,{lat},{lon})["amenity"~"hospital|clinic|doctors"];
          way(around:8000,{lat},{lon})["amenity"~"hospital|clinic|doctors"];
          node(around:8000,{lat},{lon})["healthcare"];
          way(around:8000,{lat},{lon})["healthcare"];
        );
        out center tags;
        """
        data = self._http_json(
            "https://overpass-api.de/api/interpreter",
            data=query.encode("utf-8"),
            default={"elements": []},
        )
        places: list[dict[str, object]] = []
        specialty_terms = specialty_query.lower().split()
        for element in data.get("elements", []):
            tags = element.get("tags", {})
            element_lat = element.get("lat") or element.get("center", {}).get("lat")
            element_lon = element.get("lon") or element.get("center", {}).get("lon")
            if element_lat is None or element_lon is None:
                continue

            searchable = " ".join(str(value) for value in tags.values()).lower()
            score = 0
            if tags.get("amenity") == "hospital":
                score += 4
            elif tags.get("amenity") == "clinic":
                score += 3
            elif tags.get("amenity") == "doctors":
                score += 2
            if any(term in searchable for term in specialty_terms if len(term) > 2):
                score += 5

            places.append(
                {
                    "name": tags.get("name") or "Unnamed healthcare place",
                    "type": tags.get("amenity") or tags.get("healthcare") or "healthcare",
                    "specialty": tags.get("healthcare:speciality") or tags.get("healthcare:specialty") or specialty_query,
                    "opening_hours": tags.get("opening_hours") or "Check live map for timings",
                    "phone": tags.get("phone") or tags.get("contact:phone") or "Not listed",
                    "website": self.sanitize_external_url(
                        tags.get("website") or tags.get("contact:website") or ""
                    ),
                    "address": self._build_address(tags, location),
                    "lat": float(element_lat),
                    "lon": float(element_lon),
                    "score": score,
                    "reason": self._consult_reason_for_type(tags.get("amenity") or tags.get("healthcare") or "", specialty_query),
                }
            )
        return places

    def _rank_places(self, places: list[dict[str, object]], origin_lat: float, origin_lon: float) -> list[dict[str, object]]:
        for item in places:
            item["distance_km"] = round(self._distance_km(origin_lat, origin_lon, item["lat"], item["lon"]), 1)
            item["rank"] = item["score"] - item["distance_km"] * 0.15
        return sorted(places, key=lambda item: item["rank"], reverse=True)

    def _consult_reason_for_type(self, place_type: str, specialty_query: str) -> str:
        place_type = place_type.lower()
        if "hospital" in place_type:
            return f"Suitable if symptoms need full hospital support, tests, scans, or emergency review. Specialty focus: {specialty_query}."
        if "clinic" in place_type:
            return f"Useful for first consultation and follow-up care related to {specialty_query}."
        return f"May help for outpatient review related to {specialty_query}."

    def _build_address(self, tags: dict[str, object], fallback_location: str) -> str:
        parts = [
            tags.get("addr:housename"),
            tags.get("addr:street"),
            tags.get("addr:suburb"),
            tags.get("addr:city"),
        ]
        address = ", ".join(str(part) for part in parts if part)
        return address or fallback_location or "Address not listed"

    def _geocode(self, location: str):
        if not location:
            return None
        url = (
            "https://nominatim.openstreetmap.org/search?"
            + urllib.parse.urlencode({"q": location, "format": "jsonv2", "limit": 1})
        )
        data = self._http_json(url, default=[])
        if not data:
            return None
        first = data[0]
        return {
            "lat": float(first["lat"]),
            "lon": float(first["lon"]),
            "display_name": first.get("display_name", location),
        }

    def _http_json(self, url: str, data: bytes = None, default=None):
        request = urllib.request.Request(
            url,
            data=data,
            headers={"User-Agent": self.USER_AGENT},
        )
        for attempt in range(2):
            try:
                with urllib.request.urlopen(request, timeout=20) as response:
                    return json.loads(response.read().decode("utf-8"))
            except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, socket.timeout, json.JSONDecodeError):
                if attempt == 0:
                    time.sleep(0.35)
                    continue
                return default if default is not None else {}
        return default if default is not None else {}

    def _distance_km(self, lat1: float, lon1: float, lat2: float, lon2: float) -> float:
        radius = 6371
        d_lat = math.radians(lat2 - lat1)
        d_lon = math.radians(lon2 - lon1)
        a = (
            math.sin(d_lat / 2) ** 2
            + math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) * math.sin(d_lon / 2) ** 2
        )
        return 2 * radius * math.atan2(math.sqrt(a), math.sqrt(1 - a))

    def _safe_index(self, values: list, index: int):
        if isinstance(values, list) and len(values) > index:
            return values[index]
        return None
