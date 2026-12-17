"""Pre-batch auditing: ISO 7064 Mod 97-10 validation, anomaly checks, and terminal status shielding."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
import re


SHIELDED_TERMINAL_STATUSES = frozenset({
    "SETTLED",
    "CANCELLED_OR_DECEASED",
})

MONITORED_STATUSES = frozenset({
    "ACTIVE_AGREEMENT",
})


def validate_cnj_mod97(raw_id: str) -> tuple[bool, str]:
    """Validate a 20-digit standardized docket/case number using ISO 7064 Mod 97-10.

    Standard CNJ format: NNNNNNN-DD.AAAA.J.TR.OOOO
    Rearranged for Mod-97 check: NNNNNNN + AAAA + J + TR + OOOO + DD -> int % 97 == 1
    """
    digits = re.sub(r"\D", "", raw_id or "")
    if len(digits) != 20:
        return False, digits

    seq = digits[0:7]
    dd = digits[7:9]
    year = digits[9:13]
    segment = digits[13:14]
    court = digits[14:16]
    origin = digits[16:20]

    rearranged = f"{seq}{year}{segment}{court}{origin}{dd}"
    is_valid = (int(rearranged) % 97) == 1
    formatted = f"{seq}-{dd}.{year}.{segment}.{court}.{origin}"
    return is_valid, formatted


def make_valid_cnj(seq_num: int, year: int = 2024, segment: str = "8", court: str = "03", origin: str = "0001") -> str:
    """Generate a valid 20-digit CNJ identifier for synthetic datasets and tests."""
    seq = f"{seq_num:07d}"
    base = int(f"{seq}{year}{segment}{court}{origin}00")
    dd = 98 - (base % 97)
    return f"{seq}-{dd:02d}.{year}.{segment}.{court}.{origin}"


@dataclass
class AuditReport:
    total_rows: int
    eligible_rows: list[dict]
    shielded_rows: list[dict]
    duplicates: list[dict]
    invalid_ids: list[dict]
    date_anomalies: list[dict]


def is_shielded_status(status: str) -> bool:
    """Return True if the record has a terminal status that must never be overwritten."""
    normalized = (status or "").strip().upper()
    return normalized in SHIELDED_TERMINAL_STATUSES


def audit_portfolio_rows(rows: list[dict], reference_year: int | None = None) -> AuditReport:
    """Audit portfolio rows prior to API synchronization.

    Detects duplicates, invalid Mod-97 identifiers, date anomalies, and isolates
    terminal statuses (SETTLED, CANCELLED_OR_DECEASED) while keeping ACTIVE_AGREEMENT
    in the active sync queue.
    """
    max_year = reference_year or date.today().year
    seen_ids: dict[str, int] = {}
    eligible: list[dict] = []
    shielded: list[dict] = []
    duplicates: list[dict] = []
    invalid_ids: list[dict] = []
    date_anomalies: list[dict] = []

    for row in rows:
        row_num = row.get("row_number")
        raw_id = row.get("case_id", "")
        raw_date = str(row.get("filing_date", "")).strip()
        current_status = str(row.get("status", "")).strip().upper()

        # Check date format and impossible future years
        if raw_date:
            try:
                parsed_dt = datetime.strptime(raw_date, "%d/%m/%Y").date()
                if parsed_dt.year > max_year or parsed_dt.year < 1990:
                    date_anomalies.append({"row_number": row_num, "case_id": raw_id, "filing_date": raw_date})
            except ValueError:
                date_anomalies.append({"row_number": row_num, "case_id": raw_id, "filing_date": raw_date})

        valid_id, formatted_id = validate_cnj_mod97(raw_id)
        if not valid_id:
            invalid_ids.append({"row_number": row_num, "case_id": raw_id})
            continue

        if formatted_id in seen_ids:
            duplicates.append({
                "row_number": row_num,
                "case_id": formatted_id,
                "first_seen_row": seen_ids[formatted_id],
            })
        else:
            seen_ids[formatted_id] = row_num

        if is_shielded_status(current_status):
            shielded.append(row)
        else:
            eligible.append({**row, "case_id": formatted_id})

    return AuditReport(
        total_rows=len(rows),
        eligible_rows=eligible,
        shielded_rows=shielded,
        duplicates=duplicates,
        invalid_ids=invalid_ids,
        date_anomalies=date_anomalies,
    )
