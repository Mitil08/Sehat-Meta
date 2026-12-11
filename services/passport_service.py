from datetime import datetime, timezone
from html import escape
from typing import Any, Optional

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle


PASSPORT_DISCLAIMER = (
    "User-prepared health-information summary for appointment communication only. "
    "Not a medical diagnosis, prescription, or clinical validation. "
    "AI-generated report summaries must be reviewed by the user and a qualified doctor."
)


class PassportService:
    """Builds editable Doctor Visit Passports and renders A4 PDFs via ReportLab."""

    def build_passport_preview(
        self,
        user_profile: dict[str, Any],
        selected_events: list[dict[str, Any]],
        selected_reports: list[dict[str, Any]],
        appointment_info: dict[str, str],
        patient_notes: str = "",
        questions: Optional[list[str]] = None,
    ) -> dict[str, Any]:
        generated_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        title = (appointment_info.get("title") or "Doctor Visit Passport").strip()[:160]
        reason = (appointment_info.get("reason_for_visit") or "").strip()[:500]
        doctor_name = (appointment_info.get("doctor_name") or "").strip()[:120]
        appointment_date = (appointment_info.get("appointment_date") or "").strip()[:30]

        clean_questions = [str(q).strip()[:300] for q in (questions or []) if str(q).strip()]
        if not clean_questions:
            clean_questions = [
                "Which findings or symptoms should we prioritize today?",
                "Are any follow-up tests or lifestyle adjustments recommended?",
            ]

        return {
            "title": title,
            "generated_at": generated_at,
            "disclaimer": PASSPORT_DISCLAIMER,
            "patient": {
                "name": user_profile.get("full_name") or "Not specified",
                "location": user_profile.get("location") or "Not specified",
            },
            "appointment": {
                "appointment_date": appointment_date or "Not specified",
                "doctor_name": doctor_name or "Not specified",
                "reason_for_visit": reason or "Not specified",
            },
            "timeline_events": [
                {
                    "id": ev["id"],
                    "event_date": ev["event_date"],
                    "event_type": ev["event_type"],
                    "title": ev["title"],
                    "summary": ev.get("summary", ""),
                    "origin": "User-recorded Health Timeline",
                }
                for ev in selected_events
            ],
            "medical_reports": [
                {
                    "id": rep["id"],
                    "original_filename": rep["original_filename"],
                    "file_type": rep["file_type"],
                    "created_at": rep["created_at"],
                    "ai_summary": rep.get("ai_summary") or "No AI summary generated.",
                    "origin": "Uploaded Report + AI Educational Summary",
                }
                for rep in selected_reports
            ],
            "patient_notes": (patient_notes or "").strip()[:2000],
            "questions_for_doctor": clean_questions,
        }

    def render_passport_pdf(self, passport_data: dict[str, Any], output_path: str) -> None:
        doc = SimpleDocTemplate(
            output_path,
            pagesize=A4,
            leftMargin=18 * mm,
            rightMargin=18 * mm,
            topMargin=18 * mm,
            bottomMargin=20 * mm,
            title=str(passport_data.get("title") or "Doctor Visit Passport"),
        )
        styles = getSampleStyleSheet()
        h1 = ParagraphStyle("MediH1", parent=styles["Heading1"], fontSize=16, spaceAfter=6, textColor=colors.HexColor("#0f4c5c"))
        h2 = ParagraphStyle("MediH2", parent=styles["Heading2"], fontSize=12, spaceBefore=10, spaceAfter=4, textColor=colors.HexColor("#1b4332"))
        body = ParagraphStyle("MediBody", parent=styles["BodyText"], fontSize=10, leading=14, spaceAfter=4)
        note_style = ParagraphStyle("MediNote", parent=styles["BodyText"], fontSize=9, leading=12, textColor=colors.HexColor("#444444"))

        story: list[Any] = []
        story.append(Paragraph(escape(str(passport_data.get("title") or "Doctor Visit Passport")), h1))
        story.append(Paragraph(f"Generated: {escape(str(passport_data.get('generated_at') or ''))}", note_style))
        story.append(Spacer(1, 4 * mm))
        story.append(Paragraph(escape(str(passport_data.get("disclaimer") or PASSPORT_DISCLAIMER)), note_style))
        story.append(Spacer(1, 5 * mm))

        patient = passport_data.get("patient") or {}
        appt = passport_data.get("appointment") or {}
        info_rows = [
            ["Patient Name", str(patient.get("name") or "Not specified")],
            ["Location", str(patient.get("location") or "Not specified")],
            ["Appointment Date", str(appt.get("appointment_date") or "Not specified")],
            ["Doctor / Clinic", str(appt.get("doctor_name") or "Not specified")],
            ["Reason for Visit", str(appt.get("reason_for_visit") or "Not specified")],
        ]
        table = Table(info_rows, colWidths=[45 * mm, 125 * mm])
        table.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (0, -1), colors.HexColor("#f1f5f9")),
                    ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#cbd5e1")),
                    ("FONTNAME", (0, 0), (0, -1), "Helvetica-Bold"),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("PADDING", (0, 0), (-1, -1), 5),
                ]
            )
        )
        story.append(table)

        events = passport_data.get("timeline_events") or []
        story.append(Paragraph("Selected Health Timeline Events (User-Recorded)", h2))
        if not events:
            story.append(Paragraph("No timeline events selected.", note_style))
        else:
            for ev in events:
                line = f"<b>{escape(str(ev.get('event_date', '')))} [{escape(str(ev.get('event_type', '')))}]</b>: {escape(str(ev.get('title', '')))}"
                if ev.get("summary"):
                    line += f" — {escape(str(ev.get('summary', '')))}"
                story.append(Paragraph(line, body))

        reports = passport_data.get("medical_reports") or []
        story.append(Paragraph("Selected Medical Reports & AI Educational Summaries", h2))
        if not reports:
            story.append(Paragraph("No medical reports selected.", note_style))
        else:
            for rep in reports:
                story.append(
                    Paragraph(
                        f"<b>{escape(str(rep.get('original_filename', '')))}</b> ({escape(str(rep.get('file_type', '')).upper())}) — <i>{escape(str(rep.get('origin', '')))}</i>",
                        body,
                    )
                )
                story.append(Paragraph(escape(str(rep.get("ai_summary") or "")), note_style))

        notes = str(passport_data.get("patient_notes") or "").strip()
        if notes:
            story.append(Paragraph("Additional User Notes", h2))
            story.append(Paragraph(escape(notes), body))

        questions = passport_data.get("questions_for_doctor") or []
        if questions:
            story.append(Paragraph("Questions for the Doctor", h2))
            for q in questions:
                story.append(Paragraph(f"• {escape(str(q))}", body))

        def _draw_page_number(canvas_obj, _doc):
            canvas_obj.saveState()
            canvas_obj.setFont("Helvetica", 8)
            canvas_obj.drawRightString(A4[0] - 18 * mm, 12 * mm, f"Page {canvas_obj.getPageNumber()}")
            canvas_obj.restoreState()

        doc.build(story, onFirstPage=_draw_page_number, onLaterPages=_draw_page_number)
