"""Command-line interface for Sheets CRM Sync Engine."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from .audit import audit_portfolio_rows, make_valid_cnj
from .classifier import run_quality_gate
from .concurrent_worker import MockStatusProvider, run_concurrent_sync
from .workbook_builder import build_crm_workbook


def generate_synthetic_portfolio(count: int = 120) -> list[dict]:
    """Build a synthetic multi-case portfolio including duplicates and terminal statuses."""
    rows: list[dict] = []
    for i in range(1, count + 1):
        # Intentionally include 1 duplicate and shielded terminal rows
        seq = 1 if i == 2 else i
        status = ""
        if i % 15 == 0:
            status = "SETTLED"
        elif i % 25 == 0:
            status = "CANCELLED_OR_DECEASED"
        elif i % 10 == 0:
            status = "ACTIVE_AGREEMENT"

        rows.append({
            "row_number": i + 3,
            "client_name": f"Client Account {i:03d}",
            "filing_date": f"{(i % 28) + 1:02d}/0{(i % 9) + 1}/2025",
            "case_id": make_valid_cnj(seq, year=2025),
            "status": status,
            "claim_amount": round(250.0 + (i * 17.5), 2),
            "notes": "",
        })
    return rows


def run_demo(records_count: int, workers: int, out_dir: Path) -> int:
    out_dir.mkdir(parents=True, exist_ok=True)
    rows = generate_synthetic_portfolio(records_count)
    audit = audit_portfolio_rows(rows)

    checkpoint_path = out_dir / "sync_checkpoint.json"
    provider = MockStatusProvider()
    results = run_concurrent_sync(
        audit.eligible_rows,
        provider=provider,
        checkpoint_path=checkpoint_path,
        workers=workers,
        checkpoint_every=25,
    )
    gate_stats = run_quality_gate(list(results.values()))
    xlsx_path = out_dir / "CRM_Synced_Portfolio.xlsx"
    wb_stats = build_crm_workbook(rows, results, xlsx_path)

    summary = {
        "audit": {
            "total_rows": audit.total_rows,
            "eligible": len(audit.eligible_rows),
            "shielded": len(audit.shielded_rows),
            "duplicates": len(audit.duplicates),
            "invalid_ids": len(audit.invalid_ids),
            "date_anomalies": len(audit.date_anomalies),
        },
        "quality_gate": gate_stats,
        "workbook": wb_stats,
    }
    summary_path = out_dir / "audit_and_sync_summary.json"
    summary_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")

    print("=== Sheets CRM Sync Demo Completed ===")
    print(json.dumps(summary, indent=2))
    print(f"Workbook saved to: {xlsx_path}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="sheets_sync",
        description="High-volume spreadsheet audit, concurrent API sync, and CRM builder.",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    p_demo = sub.add_parser("demo", help="Run full audit + concurrent sync + CRM build on synthetic rows.")
    p_demo.add_argument("--records", type=int, default=120, help="Number of synthetic rows")
    p_demo.add_argument("--workers", type=int, default=4, help="Concurrent worker count")
    p_demo.add_argument("--out", type=Path, default=Path("./demo_output"), help="Output directory")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "demo":
        return run_demo(args.records, args.workers, args.out)
    return 0
