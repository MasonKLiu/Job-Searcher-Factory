"""AuditorAgent: Anti-Hallucination fact-checker and regional compliance gate."""

from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, Field

from job_factory.agents.tailor import TailoredPackage

FORBIDDEN_UNVERIFIED_JLPT_PATTERNS = [
    r"jlpt\s*n2\s*(取得|合格|certified|passed|holder)",
    r"日本語能力試験\s*n2\s*(取得|合格)",
    r"passed\s+jlpt\s*n2",
    r"certified\s+jlpt\s*n2",
]


class AuditFinding(BaseModel):
    severity: Literal["error", "warning"]
    code: str
    message: str


class AuditReport(BaseModel):
    passed: bool
    findings: list[AuditFinding] = Field(default_factory=list)


class AuditorAgent:
    """Validates tailored content & rendered documents against SSOT and regional rules."""

    def audit(
        self,
        package: TailoredPackage,
        rendered_texts: dict[str, str],
        profile: dict[str, Any],
        region_rules: dict[str, Any],
    ) -> AuditReport:
        findings: list[AuditFinding] = []
        checks = region_rules.get("compliance_checks", {})

        # 1. SSOT traceability check: every highlight & project ID must exist in Master Profile
        valid_highlight_ids = {
            str(h["id"])
            for exp in profile.get("experiences", [])
            for h in exp.get("highlights", [])
            if "id" in h
        }
        for hl in package.selected_highlights:
            if hl.source_id not in valid_highlight_ids:
                findings.append(
                    AuditFinding(
                        severity="error",
                        code="UNGROUNDED_HIGHLIGHT",
                        message=f"Highlight '{hl.source_id}' does not exist in master_profile.yaml.",
                    )
                )

        valid_project_ids = {str(p["id"]) for p in profile.get("projects", []) if "id" in p}
        for proj in package.selected_projects:
            if proj.source_id not in valid_project_ids:
                findings.append(
                    AuditFinding(
                        severity="error",
                        code="UNGROUNDED_PROJECT",
                        message=f"Project '{proj.source_id}' does not exist in master_profile.yaml.",
                    )
                )

        combined_text = "\n".join(
            [
                package.headline,
                package.summary,
                package.motivation_text,
                package.cover_letter_body,
                *rendered_texts.values(),
            ]
        )

        # 2. Anti-hallucination JLPT certification check
        ja_certified = any(
            lang.get("name") == "Japanese" and bool(lang.get("certified"))
            for lang in profile.get("languages", [])
        )
        if checks.get("forbid_unverified_jlpt_cert", True) and not ja_certified:
            for pat in FORBIDDEN_UNVERIFIED_JLPT_PATTERNS:
                if re.search(pat, combined_text, flags=re.IGNORECASE):
                    findings.append(
                        AuditFinding(
                            severity="error",
                            code="UNVERIFIED_JLPT_CLAIM",
                            message=f"Forbidden JLPT N2 certification claim matched pattern '{pat}'.",
                        )
                    )

        # 3. Anti-discrimination PII guard (UK / TW)
        allow_photo = bool(checks.get("allow_photo", False))
        allow_dob = bool(checks.get("allow_dob", False))
        dob_value = str(profile.get("identity", {}).get("date_of_birth", "")).strip()

        for doc_name, html_or_text in rendered_texts.items():
            if not allow_photo and "<img" in html_or_text.lower():
                findings.append(
                    AuditFinding(
                        severity="error",
                        code="FORBIDDEN_PHOTO_PII",
                        message=f"Document '{doc_name}' contains an <img> tag forbidden for region '{package.market}'.",
                    )
                )
            if (
                not allow_dob
                and dob_value
                and not dob_value.startswith("TODO_FILL")
                and dob_value in html_or_text
            ):
                findings.append(
                    AuditFinding(
                        severity="error",
                        code="FORBIDDEN_DOB_PII",
                        message=f"Document '{doc_name}' exposes date_of_birth forbidden for region '{package.market}'.",
                    )
                )

        # 4. Japanese Keigo check on Japanese cover letter
        if (
            package.language == "ja"
            and checks.get("require_keigo_in_ja_comms", True)
            and "よろしくお願い申し上げます" not in package.cover_letter_body
        ):
            findings.append(
                AuditFinding(
                    severity="warning",
                    code="MISSING_JA_KEIGO",
                    message="Japanese cover letter should include formal business closing keigo.",
                )
            )

        # 5. Unfilled TODO warning
        if "TODO_FILL" in combined_text:
            findings.append(
                AuditFinding(
                    severity="warning",
                    code="UNFILLED_PROFILE_TODO",
                    message="Profile contains TODO_FILL placeholder(s) (e.g. DOB/address for JP Rirekisho).",
                )
            )

        has_error = any(f.severity == "error" for f in findings)
        return AuditReport(passed=not has_error, findings=findings)
