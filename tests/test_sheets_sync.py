"""Unit and integration tests for Sheets CRM Sync Engine."""

import json
from pathlib import Path
import sys
import tempfile
import unittest

import openpyxl

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from sheets_sync.audit import audit_portfolio_rows, make_valid_cnj, validate_cnj_mod97  # noqa: E402
from sheets_sync.classifier import classify_event_payload, run_quality_gate  # noqa: E402
from sheets_sync.concurrent_worker import (  # noqa: E402
    MockStatusProvider,
    parse_mtom_or_json_response,
    run_concurrent_sync,
    save_atomic_checkpoint,
)
from sheets_sync.workbook_builder import build_crm_workbook  # noqa: E402


class TestSheetsSyncEngine(unittest.TestCase):
    def test_cnj_mod97_validation(self):
        cid = make_valid_cnj(42, year=2025)
        ok, formatted = validate_cnj_mod97(cid)
        self.assertTrue(ok)
        self.assertEqual(formatted, cid)

        bad_ok, _ = validate_cnj_mod97("0000042-00.2025.8.03.0001")
        self.assertFalse(bad_ok)

    def test_shielded_statuses_and_active_agreement_monitoring(self):
        rows = [
            {"row_number": 4, "case_id": make_valid_cnj(1), "filing_date": "10/01/2025", "status": "SETTLED"},
            {"row_number": 5, "case_id": make_valid_cnj(2), "filing_date": "10/01/2025", "status": "CANCELLED_OR_DECEASED"},
            {"row_number": 6, "case_id": make_valid_cnj(3), "filing_date": "10/01/2025", "status": "ACTIVE_AGREEMENT"},
            {"row_number": 7, "case_id": make_valid_cnj(3), "filing_date": "31/12/2029", "status": ""},
        ]
        report = audit_portfolio_rows(rows, reference_year=2026)
        self.assertEqual(len(report.shielded_rows), 2)
        self.assertEqual(len(report.eligible_rows), 2)  # ACTIVE_AGREEMENT stays monitored
        self.assertEqual(len(report.duplicates), 1)
        self.assertEqual(len(report.date_anomalies), 1)

    def test_classifier_prevents_address_vs_freeze_false_positive(self):
        res_addr = classify_event_payload([
            {"code": 581, "date": "2026-11-12", "doc_title": "Address Lookup INFOJUD", "doc_body": "address verified"},
        ])
        self.assertEqual(res_addr["status"], "ADDRESS_LOOKUP")

        res_default = classify_event_payload([
            {"code": 246, "date": "2026-11-28", "doc_body": "default_judgment 487, i"},
        ])
        self.assertEqual(res_default["status"], "DEFAULT_JUDGMENT")

    def test_mtom_and_json_parser(self):
        parsed_json = parse_mtom_or_json_response("application/json", b'{"status": "ok"}')
        self.assertEqual(parsed_json["status"], "ok")

        mtom_body = (
            b"--boundary42\r\n"
            b"Content-Type: application/xml\r\n\r\n"
            b"<Response><Status>OK</Status></Response>\r\n"
            b"--boundary42\r\n"
            b"Content-Type: text/plain\r\n"
            b"Content-ID: <doc1>\r\n\r\n"
            b"attachment-bytes\r\n"
            b"--boundary42--\r\n"
        )
        parsed_mtom = parse_mtom_or_json_response('multipart/related; boundary="boundary42"', mtom_body)
        self.assertIsNotNone(parsed_mtom["xml_root"])
        self.assertEqual(parsed_mtom["attachments"]["doc1"], b"attachment-bytes")

    def test_concurrent_sync_checkpoint_resume_and_workbook(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            ckpt = tmp_path / "ckpt.json"
            cid1 = make_valid_cnj(10)
            cid2 = make_valid_cnj(11)
            cid3 = make_valid_cnj(12)

            # Pre-seed checkpoint for cid1 to verify resume skips already-synced items
            save_atomic_checkpoint(ckpt, {
                cid1: {"case_id": cid1, "row_number": 4, "status": "SERVED", "hearing_date": "", "notes": "resumed", "error": None}
            })
            rows = [
                {"row_number": 4, "client_name": "A", "filing_date": "01/02/2025", "case_id": cid1, "status": "", "claim_amount": 500.0},
                {"row_number": 5, "client_name": "B", "filing_date": "02/02/2025", "case_id": cid2, "status": "", "claim_amount": 750.0},
                {"row_number": 6, "client_name": "C", "filing_date": "03/02/2025", "case_id": cid3, "status": "SETTLED", "claim_amount": 900.0, "notes": "kept"},
            ]
            audit = audit_portfolio_rows(rows, reference_year=2026)
            results = run_concurrent_sync(audit.eligible_rows, MockStatusProvider(), ckpt, workers=2, checkpoint_every=1)
            gate = run_quality_gate(list(results.values()))
            self.assertEqual(gate["errors"], 0)
            self.assertEqual(results[cid1]["notes"], "resumed")

            xlsx = tmp_path / "crm.xlsx"
            stats = build_crm_workbook(rows, results, xlsx)
            self.assertEqual(stats["preserved_shielded"], 1)
            self.assertEqual(stats["updated_rows"], 2)

            wb = openpyxl.load_workbook(xlsx, data_only=False)
            self.assertEqual(wb["Active Portfolio"]["F4"].value, "SETTLED")
            self.assertEqual(wb["Active Portfolio"]["I4"].value, "kept")


if __name__ == "__main__":
    unittest.main()
