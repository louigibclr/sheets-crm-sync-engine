"""Multi-tab CRM Excel workbook generator and shielded row updater."""

from __future__ import annotations

from pathlib import Path

import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

from .audit import is_shielded_status
from .classifier import ALLOWED_STATUS_VOCABULARY


FOLLOWUP_CADENCE_DAYS = [
    ("Initial Outreach (No Reply)", 1),
    ("Statement Sent (Awaiting Reply)", 1),
    ("Proposal Sent (Awaiting Reply)", 2),
    ("Interested (No Follow-up Yet)", 3),
    ("Agreement Sent (1st Reminder)", 1),
    ("Requested Callback / Scheduled Date", 0),
    ("Agreement Closed", 0),
]


def build_crm_workbook(
    rows: list[dict],
    sync_results: dict[str, dict],
    output_path: Path,
) -> dict[str, int]:
    """Generate a 3-tab CRM workbook updating only non-shielded eligible rows."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    wb = openpyxl.Workbook()
    ws_dash = wb.active
    ws_dash.title = "Dashboard"
    ws_port = wb.create_sheet("Active Portfolio")
    ws_cfg = wb.create_sheet("FollowUp_Config")

    header_fill = PatternFill("solid", fgColor="0D3B2E")
    header_font = Font(color="FFFFFF", bold=True)

    # 1. Config tab (provides dropdown values & follow-up cadence)
    ws_cfg.append(["Allowed Status", "Follow-up Micro-Status", "Wait Days"])
    for col in range(1, 4):
        ws_cfg.cell(1, col).fill = header_fill
        ws_cfg.cell(1, col).font = header_font

    max_cfg_rows = max(len(ALLOWED_STATUS_VOCABULARY), len(FOLLOWUP_CADENCE_DAYS))
    for i in range(max_cfg_rows):
        status_val = ALLOWED_STATUS_VOCABULARY[i] if i < len(ALLOWED_STATUS_VOCABULARY) else ""
        micro_val, days_val = FOLLOWUP_CADENCE_DAYS[i] if i < len(FOLLOWUP_CADENCE_DAYS) else ("", "")
        ws_cfg.append([status_val, micro_val, days_val])

    # 2. Active Portfolio tab
    headers = [
        "Order", "Client Name", "Filing Date", "Case ID", "Source System",
        "Current Status", "Hearing Date", "Claim Amount (USD)", "Notes",
    ]
    ws_port.append(headers)
    ws_port.freeze_panes = "A2"
    for col in range(1, len(headers) + 1):
        c = ws_port.cell(1, col)
        c.fill = header_fill
        c.font = header_font
        c.alignment = Alignment(horizontal="center", vertical="center")

    updated_count = 0
    preserved_shielded = 0

    for idx, row in enumerate(rows, start=2):
        cid = row.get("case_id", "")
        orig_status = str(row.get("status", "")).strip().upper()
        orig_notes = str(row.get("notes", ""))
        hearing_date = str(row.get("hearing_date", ""))
        source_sys = str(row.get("source_system", "API_SYNC"))

        if is_shielded_status(orig_status):
            final_status = orig_status
            final_notes = orig_notes or "Shielded terminal status (preserved)."
            preserved_shielded += 1
        elif cid in sync_results:
            res = sync_results[cid]
            final_status = res["status"]
            hearing_date = res.get("hearing_date", "")
            final_notes = res["notes"]
            updated_count += 1
        else:
            final_status = orig_status or "NEW_FILING"
            final_notes = orig_notes

        ws_port.append([
            row.get("row_number", idx - 1),
            row.get("client_name", ""),
            row.get("filing_date", ""),
            cid,
            source_sys,
            final_status,
            hearing_date,
            float(row.get("claim_amount", 0.0)),
            final_notes,
        ])
        ws_port.cell(idx, 8).number_format = "$#,##0.00"

    last_row = max(len(rows) + 1, 2)
    dv = DataValidation(
        type="list",
        formula1=f"=FollowUp_Config!$A$2:$A${len(ALLOWED_STATUS_VOCABULARY) + 1}",
        allow_blank=True,
    )
    dv.errorStyle = "stop"
    ws_port.add_data_validation(dv)
    dv.add(f"F2:F{last_row}")

    for col in range(1, len(headers) + 1):
        letter = get_column_letter(col)
        ws_port.column_dimensions[letter].width = 24 if col in (2, 4, 6, 9) else 16

    # 3. Dashboard summary tab with dynamic formulas
    ws_dash.append(["Status", "Record Count", "Total Claim Amount (USD)"])
    for col in range(1, 4):
        ws_dash.cell(1, col).fill = header_fill
        ws_dash.cell(1, col).font = header_font

    for r_idx, st in enumerate(ALLOWED_STATUS_VOCABULARY, start=2):
        ws_dash.cell(r_idx, 1, st)
        ws_dash.cell(r_idx, 2, f"=COUNTIF('Active Portfolio'!$F$2:$F${last_row}, A{r_idx})")
        ws_dash.cell(r_idx, 3, f"=SUMIF('Active Portfolio'!$F$2:$F${last_row}, A{r_idx}, 'Active Portfolio'!$H$2:$H${last_row})")
        ws_dash.cell(r_idx, 3).number_format = "$#,##0.00"

    total_row = len(ALLOWED_STATUS_VOCABULARY) + 2
    ws_dash.cell(total_row, 1, "TOTAL").font = Font(bold=True)
    ws_dash.cell(total_row, 2, f"=SUM(B2:B{total_row - 1})").font = Font(bold=True)
    ws_dash.cell(total_row, 3, f"=SUM(C2:C{total_row - 1})").font = Font(bold=True)
    ws_dash.cell(total_row, 3).number_format = "$#,##0.00"
    ws_dash.column_dimensions["A"].width = 28
    ws_dash.column_dimensions["B"].width = 16
    ws_dash.column_dimensions["C"].width = 26

    wb.save(output_path)
    return {
        "total_rows": len(rows),
        "updated_rows": updated_count,
        "preserved_shielded": preserved_shielded,
    }
