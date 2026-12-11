import json
import uuid
from datetime import datetime, timezone
from typing import Any


MAX_FHIR_IMPORT_BYTES = 2 * 1024 * 1024  # 2 MB
SUPPORTED_FHIR_RESOURCES = {
    "Patient",
    "Condition",
    "Observation",
    "DocumentReference",
    "MedicationStatement",
}


class FhirValidationError(ValueError):
    """Raised when an incoming FHIR R4 Bundle fails validation."""


class FhirService:
    """Pure-Python HL7 FHIR R4 (4.0.1) Bundle exporter and import validator."""

    def build_fhir_bundle(
        self,
        user_profile: dict[str, Any],
        events: list[dict[str, Any]],
        reports: list[dict[str, Any]],
    ) -> dict[str, Any]:
        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        patient_id = f"user-{user_profile['id']}"
        patient_ref = f"Patient/{patient_id}"

        entries: list[dict[str, Any]] = [
            {
                "fullUrl": f"urn:uuid:{uuid.uuid4()}",
                "resource": {
                    "resourceType": "Patient",
                    "id": patient_id,
                    "name": [{"text": str(user_profile.get("full_name") or "Patient")}],
                    "meta": {"tag": [{"system": "https://sehatmeta.local/provenance", "code": "user-entered"}]},
                },
            }
        ]

        included: list[dict[str, Any]] = []
        excluded: list[dict[str, Any]] = []

        for ev in events:
            etype = ev.get("event_type", "")
            ev_id = ev["id"]
            if etype == "Symptom":
                entries.append(
                    {
                        "fullUrl": f"urn:uuid:{uuid.uuid4()}",
                        "resource": {
                            "resourceType": "Condition",
                            "id": f"cond-{ev_id}",
                            "subject": {"reference": patient_ref},
                            "code": {"text": ev["title"]},
                            "onsetDateTime": ev["event_date"],
                            "note": [{"text": ev.get("summary") or ""}] if ev.get("summary") else [],
                            "meta": {"tag": [{"system": "https://sehatmeta.local/provenance", "code": "user-entered"}]},
                        },
                    }
                )
                included.append({"type": "Condition", "local_id": ev_id, "provenance": "user-entered"})
            elif etype == "Medication":
                entries.append(
                    {
                        "fullUrl": f"urn:uuid:{uuid.uuid4()}",
                        "resource": {
                            "resourceType": "MedicationStatement",
                            "id": f"med-{ev_id}",
                            "status": "unknown",
                            "subject": {"reference": patient_ref},
                            "medicationCodeableConcept": {"text": ev["title"]},
                            "effectiveDateTime": ev["event_date"],
                            "note": [{"text": ev.get("summary") or ""}] if ev.get("summary") else [],
                            "meta": {"tag": [{"system": "https://sehatmeta.local/provenance", "code": "user-entered"}]},
                        },
                    }
                )
                included.append({"type": "MedicationStatement", "local_id": ev_id, "provenance": "user-entered"})
            else:
                excluded.append(
                    {
                        "local_id": ev_id,
                        "event_type": etype,
                        "reason": "Generic notes and appointments are excluded to avoid misrepresenting them as clinical diagnoses or measurements.",
                    }
                )

        for rep in reports:
            rep_id = rep["id"]
            entries.append(
                {
                    "fullUrl": f"urn:uuid:{uuid.uuid4()}",
                    "resource": {
                        "resourceType": "DocumentReference",
                        "id": f"doc-{rep_id}",
                        "status": "current",
                        "subject": {"reference": patient_ref},
                        "date": rep.get("created_at") or now_iso,
                        "description": rep.get("original_filename") or "Medical Report",
                        "content": [
                            {
                                "attachment": {
                                    "contentType": "application/pdf" if rep.get("file_type") == "pdf" else "text/plain",
                                    "title": rep.get("original_filename") or "report",
                                }
                            }
                        ],
                        "meta": {"tag": [{"system": "https://sehatmeta.local/provenance", "code": "extracted-report"}]},
                    },
                }
            )
            included.append({"type": "DocumentReference", "local_id": rep_id, "provenance": "extracted-report"})

        bundle = {
            "resourceType": "Bundle",
            "id": f"sehat-meta-export-{uuid.uuid4()}",
            "type": "collection",
            "timestamp": now_iso,
            "entry": entries,
        }
        return {
            "bundle": bundle,
            "summary": {
                "fhir_version": "4.0.1",
                "included_count": len(included),
                "excluded_count": len(excluded),
                "included": included,
                "excluded": excluded,
            },
        }

    def validate_and_preview_bundle(
        self,
        raw_bytes: bytes,
        existing_events: list[dict[str, Any]],
        existing_external_keys: set[tuple[str, str]],
    ) -> dict[str, Any]:
        if not raw_bytes:
            raise FhirValidationError("Uploaded FHIR file is empty.")
        if len(raw_bytes) > MAX_FHIR_IMPORT_BYTES:
            raise FhirValidationError("FHIR file exceeds the 2 MB maximum size.")

        try:
            payload = json.loads(raw_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise FhirValidationError("Malformed JSON in FHIR Bundle.") from exc

        if not isinstance(payload, dict) or payload.get("resourceType") != "Bundle":
            raise FhirValidationError("Root resourceType must be 'Bundle'.")
        if payload.get("type") not in {"collection", "document", "searchset", "transaction"}:
            raise FhirValidationError("Unsupported or missing Bundle type.")

        entries = payload.get("entry")
        if not isinstance(entries, list):
            raise FhirValidationError("Bundle 'entry' must be a list.")

        existing_signatures = {(e["title"].strip().lower(), e["event_date"]) for e in existing_events}
        importable: list[dict[str, Any]] = []
        unsupported: list[dict[str, Any]] = []
        invalid: list[dict[str, Any]] = []
        duplicates: list[dict[str, Any]] = []

        for idx, entry in enumerate(entries):
            if not isinstance(entry, dict) or not isinstance(entry.get("resource"), dict):
                invalid.append({"index": idx, "reason": "Missing resource object."})
                continue
            res = entry["resource"]
            rtype = res.get("resourceType")
            ext_id = str(res.get("id") or f"entry-{idx}")

            if rtype not in SUPPORTED_FHIR_RESOURCES:
                unsupported.append({"index": idx, "resourceType": str(rtype), "reason": "Unsupported FHIR resource type."})
                continue

            if rtype == "Patient":
                unsupported.append({"index": idx, "resourceType": "Patient", "reason": "External Patient resources do not overwrite your account profile."})
                continue

            # Validate attachment URLs if DocumentReference
            if rtype == "DocumentReference":
                for c in res.get("content") or []:
                    att = (c or {}).get("attachment") or {}
                    url = str(att.get("url") or "").strip()
                    if url and not url.startswith("https://"):
                        raise FhirValidationError("Unsafe or non-HTTPS attachment URL rejected.")

            mapped = self._map_incoming_resource(rtype, res, ext_id)
            if not mapped:
                invalid.append({"index": idx, "resourceType": rtype, "reason": "Missing required title/code or date."})
                continue

            if (rtype, ext_id) in existing_external_keys:
                duplicates.append({"resourceType": rtype, "external_id": ext_id, "title": mapped["title"], "reason": "Previously imported external ID."})
                continue

            if (mapped["title"].strip().lower(), mapped["event_date"]) in existing_signatures:
                duplicates.append({"resourceType": rtype, "external_id": ext_id, "title": mapped["title"], "reason": "Possible duplicate matching existing record."})
                continue

            importable.append(mapped)

        return {
            "importable": importable,
            "unsupported": unsupported,
            "invalid": invalid,
            "duplicates": duplicates,
            "counts": {
                "importable": len(importable),
                "unsupported": len(unsupported),
                "invalid": len(invalid),
                "duplicates": len(duplicates),
            },
        }

    def _map_incoming_resource(self, rtype: str, res: dict[str, Any], ext_id: str) -> dict[str, Any]:
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        if rtype == "Condition":
            title = str(((res.get("code") or {}).get("text")) or "").strip()[:160]
            date_str = str(res.get("onsetDateTime") or today)[:10]
            if not title:
                return {}
            return {"resourceType": rtype, "external_id": ext_id, "event_type": "Symptom", "title": title, "summary": f"[Imported FHIR Condition] {title}", "event_date": date_str, "provenance": "imported-external"}
        if rtype == "Observation":
            title = str(((res.get("code") or {}).get("text")) or "").strip()[:160]
            val_qty = res.get("valueQuantity") or {}
            val_str = f"{val_qty.get('value', '')} {val_qty.get('unit', '')}".strip()
            date_str = str(res.get("effectiveDateTime") or today)[:10]
            if not title:
                return {}
            return {"resourceType": rtype, "external_id": ext_id, "event_type": "Health Note", "title": title, "summary": f"[Imported FHIR Observation] {val_str}".strip(), "event_date": date_str, "provenance": "imported-external"}
        if rtype == "MedicationStatement":
            title = str(((res.get("medicationCodeableConcept") or {}).get("text")) or "").strip()[:160]
            date_str = str(res.get("effectiveDateTime") or today)[:10]
            if not title:
                return {}
            return {"resourceType": rtype, "external_id": ext_id, "event_type": "Medication", "title": title, "summary": f"[Imported FHIR Medication] {title}", "event_date": date_str, "provenance": "imported-external"}
        if rtype == "DocumentReference":
            title = str(res.get("description") or "Imported Document").strip()[:160]
            date_str = str(res.get("date") or today)[:10]
            return {"resourceType": rtype, "external_id": ext_id, "event_type": "Health Note", "title": title, "summary": "[Imported FHIR DocumentReference metadata]", "event_date": date_str, "provenance": "imported-external"}
        return {}
