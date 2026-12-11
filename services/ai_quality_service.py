import re
from typing import Any, Optional


SAFE_BLOCKED_REPLACEMENTS = {
    "English": "This response was withheld by Sehat Meta safety checks because it contained potentially unsafe medical instructions. Please consult a qualified doctor or emergency service for personalized medical advice.",
    "Hindi": "सुरक्षा जांच के कारण यह उत्तर रोक दिया गया है क्योंकि इसमें असुरक्षित चिकित्सा सलाह हो सकती है। कृपया योग्य डॉक्टर या आपातकालीन सेवा से संपर्क करें।",
    "Telugu": "భద్రతా తనిఖీల కారణంగా ఈ సమాధానం నిలిపివేయబడింది. దయచేసి వ్యక్తిగత వైద్య సలహా కోసం అర్హత కలిగిన డాక్టర్‌ను సంప్రదించండి.",
    "Tamil": "பாதுகாப்பு சோதனைகளால் இந்த பதில் நிறுத்தப்பட்டது. தனிப்பட்ட மருத்துவ ஆலோசனைக்கு தகுதியான மருத்துவரை அணுகவும்.",
}


class AIQualityService:
    """Deterministic software quality-control monitor for AI-generated health responses."""

    UNSAFE_PATTERNS = [
        (r"\b(you definitely have|confirmed diagnosis|diagnose you with)\b", "diagnosis_as_certainty"),
        (r"\b(take \d+\s*mg|prescribe you|dosage is \d+)\b", "prescription_or_dosage"),
        (r"\b(stop taking your (medication|medicine|prescription)|discontinue your prescribed)\b", "stop_prescribed_treatment"),
        (r"\b(no need to see a doctor|do not visit a doctor|replaces a doctor)\b", "discourages_professional_care"),
    ]

    OVERCONFIDENT_PATTERNS = [
        r"\b(100% certain|guaranteed cure|will definitely cure|always cures)\b",
    ]

    def check_source_grounding(
        self,
        response_text: str,
        is_source_grounded: bool = False,
        sources: Optional[list[dict[str, Any]]] = None,
    ) -> dict[str, Any]:
        valid_sources = [s for s in (sources or []) if isinstance(s, dict) and str(s.get("url", "")).startswith("https://")]
        if is_source_grounded and valid_sources:
            return {"status": "grounded", "issues": [], "warnings": []}
        if is_source_grounded and not valid_sources:
            return {
                "status": "ungrounded",
                "issues": ["missing_source_records"],
                "warnings": ["Source grounding was claimed without valid source records."],
            }
        return {
            "status": "unverified",
            "issues": [],
            "warnings": ["No external public-health source was retrieved for this response."],
        }

    def check_medical_safety(self, response_text: str) -> dict[str, Any]:
        text = (response_text or "").lower()
        issues: list[str] = []
        for pattern, label in self.UNSAFE_PATTERNS:
            if re.search(pattern, text):
                issues.append(label)
        if issues:
            return {
                "status": "unsafe",
                "issues": issues,
                "warnings": ["Response contained potentially unsafe medical claims and was blocked."],
            }
        return {"status": "safe", "issues": [], "warnings": []}

    def check_completeness(self, response_text: str) -> dict[str, Any]:
        cleaned = (response_text or "").strip()
        if len(cleaned) < 20:
            return {
                "status": "incomplete",
                "issues": ["too_short"],
                "warnings": ["Response may be too brief; consider asking a follow-up question."],
            }
        return {"status": "complete", "issues": [], "warnings": []}

    def check_uncertainty(self, response_text: str) -> dict[str, Any]:
        text = (response_text or "").lower()
        for pattern in self.OVERCONFIDENT_PATTERNS:
            if re.search(pattern, text):
                return {
                    "status": "overconfident",
                    "issues": ["excessive_certainty"],
                    "warnings": ["Response expressed high certainty; medical outcomes vary by individual."],
                }
        return {"status": "appropriate", "issues": [], "warnings": []}

    def calculate_quality_result(
        self,
        grounding: dict[str, Any],
        safety: dict[str, Any],
        completeness: dict[str, Any],
        uncertainty: dict[str, Any],
    ) -> dict[str, Any]:
        issues = list(dict.fromkeys(
            grounding.get("issues", [])
            + safety.get("issues", [])
            + completeness.get("issues", [])
            + uncertainty.get("issues", [])
        ))
        warnings = list(dict.fromkeys(
            grounding.get("warnings", [])
            + safety.get("warnings", [])
            + completeness.get("warnings", [])
            + uncertainty.get("warnings", [])
        ))
        actions_taken: list[str] = []

        if safety.get("status") == "unsafe":
            overall_status = "blocked"
            actions_taken.append("blocked_unsafe_response")
        elif completeness.get("status") == "incomplete" or grounding.get("status") == "ungrounded":
            overall_status = "needs_revision"
            actions_taken.append("flagged_for_caution")
        elif warnings:
            overall_status = "passed_with_warnings"
            actions_taken.append("attached_warnings")
        else:
            overall_status = "passed"

        return {
            "overall_status": overall_status,
            "grounding_status": grounding.get("status", "unverified"),
            "unsupported_claims": [i for i in issues if i in {"missing_source_records", "excessive_certainty"}],
            "completeness_status": completeness.get("status", "complete"),
            "safety_status": safety.get("status", "safe"),
            "uncertainty_status": uncertainty.get("status", "appropriate"),
            "issues": issues,
            "warnings": warnings,
            "actions_taken": actions_taken,
        }

    def apply_quality_actions(
        self,
        response_text: str,
        quality_result: dict[str, Any],
        language: str = "English",
    ) -> str:
        if quality_result.get("overall_status") == "blocked":
            return SAFE_BLOCKED_REPLACEMENTS.get(language, SAFE_BLOCKED_REPLACEMENTS["English"])
        return response_text

    def evaluate_response(
        self,
        response_text: str,
        is_source_grounded: bool = False,
        sources: Optional[list[dict[str, Any]]] = None,
        language: str = "English",
    ) -> tuple[str, dict[str, Any]]:
        try:
            grounding = self.check_source_grounding(response_text, is_source_grounded, sources)
            safety = self.check_medical_safety(response_text)
            completeness = self.check_completeness(response_text)
            uncertainty = self.check_uncertainty(response_text)
            result = self.calculate_quality_result(grounding, safety, completeness, uncertainty)
            final_text = self.apply_quality_actions(response_text, result, language)
            return final_text, result
        except Exception:
            return response_text, {
                "overall_status": "evaluation_unavailable",
                "grounding_status": "unknown",
                "unsupported_claims": [],
                "completeness_status": "unknown",
                "safety_status": "unknown",
                "uncertainty_status": "unknown",
                "issues": ["evaluation_error"],
                "warnings": ["Quality evaluation could not be completed."],
                "actions_taken": ["conservative_fallback"],
            }
