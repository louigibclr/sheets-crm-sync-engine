"""Deterministic precedence classifier and post-batch quality gate."""

from __future__ import annotations

ALLOWED_STATUS_VOCABULARY = (
    "NEW_FILING",
    "SERVED",
    "DEFAULT_JUDGMENT",
    "HEARING_SCHEDULED",
    "ADDRESS_LOOKUP",
    "ACCOUNT_FREEZE_ORDER",
    "FUNDS_FROZEN",
    "PENDING_DECISION",
    "ACTIVE_AGREEMENT",
    "AGREEMENT_BREACHED",
    "WRIT_UNSERVED",
    "DISMISSED_NOT_FOUND",
    "DISMISSED_NO_SHOW",
    "SETTLED",
    "CANCELLED_OR_DECEASED",
    "ARCHIVED",
)

NOISE_EVENT_CODES = frozenset({
    92,     # Routine publication notice
    98,     # File received
    123,    # File forwarded
    1051,   # Deadline elapsed
    1061,   # Electronic gazette dispatch
    11009,  # Clerical minute
    11010,  # Clerical order
    11383,  # Administrative act
    12266,  # Acknowledgment / notice read
})


def classify_event_payload(events: list[dict]) -> dict:
    """Classify filtered timeline events using strict business precedence rules."""
    meaningful = [ev for ev in events if ev.get("code") not in NOISE_EVENT_CODES]
    if not meaningful:
        return {
            "status": "NEW_FILING",
            "hearing_date": "",
            "notes": "Only routine clerical events found.",
        }

    # Inspect newest meaningful event first
    top = meaningful[0]
    code = top.get("code")
    title = str(top.get("doc_title", "")).lower()
    body = str(top.get("doc_body", "")).lower()
    event_date = str(top.get("date", ""))

    # 1. Attachment/certificate events (code 581) - prevent false positives between address lookup and freeze
    if code == 581:
        is_address_lookup = (
            ("address" in title or "endereco" in title or "infojud" in title)
            and "freeze" not in title
            and "bloqueio" not in title
        )
        if is_address_lookup:
            return {
                "status": "ADDRESS_LOOKUP",
                "hearing_date": "",
                "notes": f"[{event_date}] Address lookup report filed ({top.get('doc_title', '')}).",
            }
        if ("funds_frozen" in body or "valor bloqueado" in body) and "zero" not in body and "0.00" not in body:
            return {
                "status": "FUNDS_FROZEN",
                "hearing_date": "",
                "notes": f"[{event_date}] Positive balance freeze confirmed.",
            }
        return {
            "status": "ACCOUNT_FREEZE_ORDER",
            "hearing_date": "",
            "notes": f"[{event_date}] Electronic freeze order dispatched.",
        }

    # 2. Hearing scheduling
    if code == 970:
        cancelled = "cancel" in body
        return {
            "status": "HEARING_SCHEDULED",
            "hearing_date": "" if cancelled else str(top.get("hearing_date", "")),
            "notes": f"[{event_date}] Hearing event ({'cancelled' if cancelled else 'active'}).",
        }

    # 3. Writ / service return (code 106)
    if code == 106:
        if "unserved" in body or "not found" in body:
            return {
                "status": "WRIT_UNSERVED",
                "hearing_date": "",
                "notes": f"[{event_date}] Service writ returned unserved at last address.",
            }
        return {
            "status": "SERVED",
            "hearing_date": "",
            "notes": f"[{event_date}] Party successfully served.",
        }

    # 4. Archival / judgment outcomes (precedence order prevents false positives)
    if code in (246, 196, 219, 11374):
        if code == 11374 or "not located" in body:
            return {
                "status": "DISMISSED_NOT_FOUND",
                "hearing_date": "",
                "notes": f"[{event_date}] Dismissed due to unlocated debtor.",
            }
        if "settlement_approved" in body or "homologacao de acordo" in body:
            return {
                "status": "ACTIVE_AGREEMENT",
                "hearing_date": "",
                "notes": f"[{event_date}] Settlement agreement approved.",
            }
        if "agreement_breach" in body:
            return {
                "status": "AGREEMENT_BREACHED",
                "hearing_date": "",
                "notes": f"[{event_date}] Execution resumed after settlement breach.",
            }
        if "default_judgment" in body or "487, i" in body:
            return {
                "status": "DEFAULT_JUDGMENT",
                "hearing_date": "",
                "notes": f"[{event_date}] Judgment entered on merits / default.",
            }
        if "plaintiff_absent" in body or "51, i " in body:
            return {
                "status": "DISMISSED_NO_SHOW",
                "hearing_date": "",
                "notes": f"[{event_date}] Dismissed due to plaintiff absence at hearing.",
            }
        if "satisfied" in body or "924, ii" in body:
            return {
                "status": "SETTLED",
                "hearing_date": "",
                "notes": f"[{event_date}] Obligation satisfied and closed.",
            }
        return {
            "status": "ARCHIVED",
            "hearing_date": "",
            "notes": f"[{event_date}] Case archived ({top.get('doc_title', 'order')}).",
        }

    return {
        "status": "PENDING_DECISION",
        "hearing_date": "",
        "notes": f"[{event_date}] Awaiting judicial review.",
    }


def run_quality_gate(synced_results: list[dict]) -> dict[str, int]:
    """Enforce zero errors, strict vocabulary compliance, and zero known false positives."""
    errors = 0
    invalid_vocab = 0
    false_positive_freeze = 0
    false_positive_absent = 0

    allowed = set(ALLOWED_STATUS_VOCABULARY)
    for item in synced_results:
        if item.get("error"):
            errors += 1
        status = item.get("status", "")
        notes_lower = str(item.get("notes", "")).lower()

        if status not in allowed:
            invalid_vocab += 1
        if status == "ACCOUNT_FREEZE_ORDER" and ("address" in notes_lower or "infojud" in notes_lower):
            false_positive_freeze += 1
        if status == "DISMISSED_NO_SHOW" and ("487, i" in notes_lower or "default" in notes_lower):
            false_positive_absent += 1

    assert errors == 0, f"Quality Gate failed: {errors} sync errors detected."
    assert invalid_vocab == 0, f"Quality Gate failed: {invalid_vocab} out-of-vocabulary statuses."
    assert false_positive_freeze == 0, "Quality Gate failed: address lookup misclassified as freeze."
    assert false_positive_absent == 0, "Quality Gate failed: default judgment misclassified as no-show."

    return {
        "checked": len(synced_results),
        "errors": errors,
        "invalid_vocab": invalid_vocab,
        "false_positive_freeze": false_positive_freeze,
        "false_positive_absent": false_positive_absent,
    }
