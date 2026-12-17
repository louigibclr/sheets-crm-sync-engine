"""Stdlib-only concurrent worker pool with Keep-Alive, backoff retries, MTOM parsing, and atomic checkpoints."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
import email
from email.policy import default as email_default_policy
import hashlib
import http.client
import json
import os
from pathlib import Path
import ssl
import threading
import time
from typing import Callable, Protocol
import xml.etree.ElementTree as ET

from .classifier import classify_event_payload


RETRYABLE_STATUS_CODES = frozenset({429, 502, 503, 504})


class StatusProvider(Protocol):
    def fetch_events(self, case_id: str) -> list[dict]: ...


class KeepAliveHttpClient:
    """Thread-local HTTPS Keep-Alive client using Python standard library only."""

    def __init__(self, host: str, port: int = 443, timeout: float = 15.0):
        self.host = host
        self.port = port
        self.timeout = timeout
        self._local = threading.local()
        self._ssl_ctx = ssl.create_default_context()

    def _get_conn(self) -> http.client.HTTPSConnection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = http.client.HTTPSConnection(
                self.host, self.port, timeout=self.timeout, context=self._ssl_ctx
            )
            self._local.conn = conn
        return conn

    def _reset_conn(self) -> None:
        conn = getattr(self._local, "conn", None)
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
            self._local.conn = None

    def post_with_retry(
        self,
        path: str,
        body: bytes,
        headers: dict[str, str],
        max_retries: int = 3,
        backoff_base: float = 0.4,
    ) -> tuple[int, dict[str, str], bytes]:
        for attempt in range(max_retries + 1):
            try:
                conn = self._get_conn()
                conn.request("POST", path, body=body, headers=headers)
                resp = conn.getresponse()
                raw = resp.read()
                resp_headers = {k.lower(): v for k, v in resp.getheaders()}
                if resp.status in RETRYABLE_STATUS_CODES and attempt < max_retries:
                    self._reset_conn()
                    time.sleep(backoff_base * (2 ** attempt))
                    continue
                return resp.status, resp_headers, raw
            except (http.client.HTTPException, OSError, TimeoutError):
                self._reset_conn()
                if attempt >= max_retries:
                    raise
                time.sleep(backoff_base * (2 ** attempt))
        raise RuntimeError("Exhausted retries unexpectedly.")


def parse_mtom_or_json_response(content_type: str, payload: bytes) -> dict:
    """Parse either JSON API responses or SOAP MTOM multipart/related payloads using stdlib."""
    ct_lower = (content_type or "").lower()
    if "application/json" in ct_lower:
        return json.loads(payload.decode("utf-8"))

    if "multipart/related" in ct_lower:
        synthetic_msg = (
            f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode("utf-8")
            + payload
        )
        msg = email.message_from_bytes(synthetic_msg, policy=email_default_policy)
        xml_body = None
        attachments: dict[str, bytes] = {}
        for part in msg.walk():
            if part.is_multipart():
                continue
            cid = (part.get("Content-ID") or "").strip("<>")
            part_bytes = part.get_payload(decode=True) or b""
            if "xml" in (part.get_content_type() or "").lower() and xml_body is None:
                xml_body = part_bytes.decode("utf-8", errors="replace")
            elif cid:
                attachments[cid] = part_bytes
        root = ET.fromstring(xml_body) if xml_body else None
        return {"xml_root": root, "attachments": attachments}

    return {"raw": payload.decode("utf-8", errors="replace")}


class MockStatusProvider:
    """Deterministic offline event provider for local demos and automated unit tests."""

    def fetch_events(self, case_id: str) -> list[dict]:
        digest = int(hashlib.md5(case_id.encode("utf-8")).hexdigest()[:4], 16)
        bucket = digest % 7
        if bucket == 0:
            return [
                {"code": 11009, "date": "2026-11-01"},
                {"code": 581, "date": "2026-11-12", "doc_title": "Address Lookup INFOJUD", "doc_body": "address verified"},
            ]
        if bucket == 1:
            return [
                {"code": 581, "date": "2026-11-18", "doc_title": "Freeze Order Receipt", "doc_body": "funds_frozen"},
            ]
        if bucket == 2:
            return [
                {"code": 970, "date": "2026-11-20", "hearing_date": "18/02/2027", "doc_body": "conciliation hearing"},
            ]
        if bucket == 3:
            return [
                {"code": 106, "date": "2026-11-25", "doc_body": "writ returned unserved"},
            ]
        if bucket == 4:
            return [
                {"code": 246, "date": "2026-11-28", "doc_body": "default_judgment 487, i"},
            ]
        if bucket == 5:
            return [
                {"code": 246, "date": "2026-12-01", "doc_body": "settlement_approved"},
            ]
        return [{"code": 12266, "date": "2026-12-03"}]


def save_atomic_checkpoint(path: Path, data: dict) -> None:
    """Atomically write checkpoint JSON via temp file + os.replace to prevent corruption."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    tmp_path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp_path, path)


def run_concurrent_sync(
    rows: list[dict],
    provider: StatusProvider,
    checkpoint_path: Path,
    workers: int = 4,
    checkpoint_every: int = 25,
    progress_callback: Callable[[int, int, float, float], None] | None = None,
) -> dict[str, dict]:
    """Process eligible rows concurrently with atomic checkpoint resume support."""
    completed: dict[str, dict] = {}
    if checkpoint_path.exists():
        completed = json.loads(checkpoint_path.read_text(encoding="utf-8"))

    pending = [r for r in rows if r["case_id"] not in completed]
    total = len(rows)
    start_ts = time.perf_counter()

    def _task(row: dict) -> tuple[str, dict]:
        cid = row["case_id"]
        events = provider.fetch_events(cid)
        classified = classify_event_payload(events)
        return cid, {
            "case_id": cid,
            "row_number": row.get("row_number"),
            "status": classified["status"],
            "hearing_date": classified["hearing_date"],
            "notes": classified["notes"],
            "error": None,
        }

    if pending:
        with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
            futures = {pool.submit(_task, row): row for row in pending}
            processed_since_save = 0
            for fut in as_completed(futures):
                cid, result = fut.result()
                completed[cid] = result
                processed_since_save += 1

                done_count = len(completed)
                elapsed = max(time.perf_counter() - start_ts, 1e-6)
                rate = processed_since_save / elapsed if processed_since_save else 0.0
                eta = (total - done_count) / rate if rate > 0 else 0.0

                if processed_since_save % checkpoint_every == 0:
                    save_atomic_checkpoint(checkpoint_path, completed)
                if progress_callback:
                    progress_callback(done_count, total, rate, eta)

    save_atomic_checkpoint(checkpoint_path, completed)
    return completed
