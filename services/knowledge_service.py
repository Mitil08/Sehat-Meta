import html
import re
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from typing import Any, Optional


TRUSTED_SOURCES: list[dict[str, Any]] = [
    {
        "id": "who_health_topics",
        "name": "WHO Health Topics",
        "publisher": "World Health Organization (WHO)",
        "url": "https://www.who.int/health-topics",
        "topics": ["fever", "cough", "infection", "diabetes", "hypertension", "asthma", "malaria", "dengue", "headache", "health"],
        "country": "Global",
        "source_type": "International Public Health Authority",
    },
    {
        "id": "mohfw_india",
        "name": "Ministry of Health and Family Welfare",
        "publisher": "Government of India (MoHFW)",
        "url": "https://www.mohfw.gov.in/",
        "topics": ["india", "fever", "dengue", "malaria", "tuberculosis", "vaccination", "health", "hospital"],
        "country": "India",
        "source_type": "National Public Health Authority",
    },
    {
        "id": "icmr_india",
        "name": "Indian Council of Medical Research",
        "publisher": "ICMR",
        "url": "https://www.icmr.gov.in/",
        "topics": ["icmr", "nutrition", "diabetes", "anemia", "infection", "diet", "health"],
        "country": "India",
        "source_type": "National Medical Research Council",
    },
    {
        "id": "nhs_conditions",
        "name": "NHS Health A to Z",
        "publisher": "National Health Service (NHS)",
        "url": "https://www.nhs.uk/conditions/",
        "topics": ["fever", "headache", "cough", "cold", "throat", "stomach", "pain", "allergy", "asthma", "blood pressure"],
        "country": "UK / General Reference",
        "source_type": "National Health Service",
    },
    {
        "id": "medlineplus",
        "name": "MedlinePlus Health Topics",
        "publisher": "U.S. National Library of Medicine (NIH)",
        "url": "https://medlineplus.gov/healthtopics.html",
        "topics": ["fever", "headache", "diabetes", "cholesterol", "hemoglobin", "blood", "medicine", "symptom", "nutrition"],
        "country": "Global Reference",
        "source_type": "National Medical Library",
    },
    {
        "id": "cdc_diseases",
        "name": "CDC Diseases & Conditions",
        "publisher": "Centers for Disease Control and Prevention (CDC)",
        "url": "https://www.cdc.gov/health-topics.html",
        "topics": ["flu", "fever", "infection", "virus", "vaccine", "hygiene", "water", "heat"],
        "country": "US / Global Reference",
        "source_type": "Public Health Agency",
    },
]

MAX_RESPONSE_BYTES = 65536
REQUEST_TIMEOUT_SECONDS = 5
CACHE_TTL_SECONDS = 1800  # 30 minutes


class KnowledgeService:
    """Retrieves and caches public-health excerpts strictly from approved sources."""

    USER_AGENT = "MediAICareCompanion/1.0 (educational health companion)"

    def __init__(self, sources: Optional[list[dict[str, Any]]] = None, cache_ttl: int = CACHE_TTL_SECONDS) -> None:
        self.sources = [s for s in (sources if sources is not None else TRUSTED_SOURCES) if self._is_valid_source(s)]
        self.approved_urls = {s["url"] for s in self.sources}
        self.cache_ttl = cache_ttl
        self._cache: dict[str, dict[str, Any]] = {}

    def _is_valid_source(self, source: Any) -> bool:
        if not isinstance(source, dict):
            return False
        url = str(source.get("url") or "").strip()
        return bool(
            source.get("id")
            and source.get("name")
            and source.get("publisher")
            and url.startswith("https://")
        )

    def is_health_query(self, query: str) -> bool:
        text = (query or "").strip().lower()
        if len(text) < 4:
            return False
        non_health_greetings = {"hi", "hello", "hey", "thanks", "thank you", "ok", "bye"}
        if text in non_health_greetings:
            return False
        return True

    def select_candidate_sources(self, query: str, limit: int = 2) -> list[dict[str, Any]]:
        lowered = (query or "").lower()
        scored: list[tuple[int, dict[str, Any]]] = []
        for src in self.sources:
            topics = src.get("topics") or []
            score = sum(1 for topic in topics if str(topic).lower() in lowered)
            scored.append((score, src))
        scored.sort(key=lambda item: item[0], reverse=True)
        matched = [item[1] for item in scored if item[0] > 0]
        if matched:
            return matched[:limit]
        return self.sources[:limit]

    def retrieve_verified_knowledge(self, query: str) -> dict[str, Any]:
        if not self.is_health_query(query):
            return {"verified": False, "sources": [], "excerpts": [], "note": ""}

        candidates = self.select_candidate_sources(query, limit=2)
        retrieved_sources: list[dict[str, str]] = []
        excerpts: list[str] = []

        for src in candidates:
            url = src["url"]
            if url not in self.approved_urls:
                continue
            cached = self._get_cached(url)
            if cached:
                retrieved_sources.append(cached["meta"])
                excerpts.append(cached["excerpt"])
                continue

            excerpt = self._fetch_approved_url(url)
            if excerpt:
                retrieved_at = datetime.now(timezone.utc).strftime("%Y-%m-%d")
                meta = {
                    "publisher": src["publisher"],
                    "title": src["name"],
                    "url": url,
                    "retrieved_at": retrieved_at,
                    "country": src.get("country", ""),
                }
                self._cache[url] = {"meta": meta, "excerpt": excerpt, "ts": time.time()}
                retrieved_sources.append(meta)
                excerpts.append(f"[{src['publisher']} - {src['name']}]: {excerpt}")

        if not retrieved_sources:
            return {
                "verified": False,
                "sources": [],
                "excerpts": [],
                "note": "Could not verify from approved public-health sources right now.",
            }

        return {
            "verified": True,
            "sources": retrieved_sources,
            "excerpts": excerpts,
            "note": "",
        }

    def _get_cached(self, url: str) -> Optional[dict[str, Any]]:
        entry = self._cache.get(url)
        if not entry:
            return None
        if (time.time() - entry["ts"]) > self.cache_ttl:
            self._cache.pop(url, None)
            return None
        return entry

    def _fetch_approved_url(self, url: str) -> str:
        if url not in self.approved_urls or not url.startswith("https://"):
            return ""
        req = urllib.request.Request(url, headers={"User-Agent": self.USER_AGENT})
        try:
            with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT_SECONDS) as resp:
                raw = resp.read(MAX_RESPONSE_BYTES)
                if not raw:
                    return ""
                text = raw.decode("utf-8", errors="ignore")
                cleaned = self._strip_html(text)
                return cleaned[:800] if len(cleaned) >= 40 else ""
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, ValueError, OSError):
            return ""

    def _strip_html(self, raw_html: str) -> str:
        no_script = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", raw_html, flags=re.DOTALL | re.IGNORECASE)
        no_tags = re.sub(r"<[^>]+>", " ", no_script)
        unescaped = html.unescape(no_tags)
        return re.sub(r"\s+", " ", unescaped).strip()
