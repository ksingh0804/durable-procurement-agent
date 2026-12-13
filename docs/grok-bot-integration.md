# Grok Bot webhook integration — approval loop

This guide wires a **Grok Bot** (or any HTTP webhook consumer) to receive
`WAITING_APPROVAL` alerts from the procurement agent and call the authenticated
approval callback API to approve or reject draft POs.

## Overview

```text
procurement-agent run …
        │
        ▼
WAITING_APPROVAL ──notify──► NOTIFICATION_WEBHOOK_URL (Grok Bot)
        │                              │
        │                              ▼
        │                    verify X-Procurement-Signature
        │                              │
        │                              ▼
        ◄──── POST /approvals/{run_id}/approve|reject ────┘
              Authorization: Bearer APPROVAL_API_TOKEN
```

## 1. Environment

```bash
# Notification delivery (Grok Bot compatible)
NOTIFICATION_BACKEND=webhook
NOTIFICATION_WEBHOOK_URL=https://your-grok-bot.example/hooks/procurement
NOTIFICATION_WEBHOOK_SECRET=replace-with-long-random-secret

# Approval callback API (required unless --allow-insecure-dev)
APPROVAL_API_TOKEN=replace-with-long-random-token
```

Start the approval server (separate process from the restock CLI):

```bash
procurement-agent serve-approvals --host 127.0.0.1 --port 8080
```

Expose it behind your preferred tunnel / reverse proxy so the Grok Bot can reach
`https://approvals.example/approvals/...`.

## 2. Alert payload shape

When a run pauses at `WAITING_APPROVAL` (also on `COMPLETED` / `REJECTED`), the
webhook adapter POSTs JSON similar to:

```json
{
  "event_id": "evt-ab12cd34ef56",
  "run_id": "run-9f3c2a1b0e44",
  "sku_id": "SKU-WIDGET-100",
  "status": "WAITING_APPROVAL",
  "title": "PO awaiting approval",
  "message": "Run run-9f3c2a1b0e44 for SKU SKU-WIDGET-100 is waiting for human approval.",
  "created_at": "2026-12-13T06:00:00+00:00",
  "po_id": "PO-…",
  "supplier_id": "SUP-ACME-PARTS",
  "supplier_name": "Acme Parts",
  "total_cost": 425.0,
  "quantity": 100,
  "citations": ["SKU-WIDGET-100", "SUP-ACME-PARTS", "REL-WIDGET-ACME"],
  "approver": null,
  "rejection_reason": null,
  "metadata": {"current_step": "await_approval", "completed_steps": ["detect_low_stock", "graph_sourcing", "draft_po"]}
}
```

Payloads never include vendor API tokens, 1Password secrets, or bearer tokens.

## 3. Verify `X-Procurement-Signature`

When `NOTIFICATION_WEBHOOK_SECRET` is set, every webhook request includes:

```http
X-Procurement-Signature: sha256=<hex>
```

Compute the expected value over the **raw request body** bytes:

```python
import hashlib
import hmac

def verify_signature(body: bytes, secret: str, header: str) -> bool:
    expected = "sha256=" + hmac.new(
        secret.encode("utf-8"), body, hashlib.sha256
    ).hexdigest()
    return hmac.compare_digest(expected, header.strip())
```

Reject the request if the header is missing or the digest does not match.

## 4. Call approve / reject

All approval endpoints require:

```http
Authorization: Bearer <APPROVAL_API_TOKEN>
Content-Type: application/json
```

### List pending approvals

```http
GET /approvals/pending
```

### Approve (resumes durable workflow → scoped `execute_po`)

```http
POST /approvals/{run_id}/approve
{"approver": "Ops Manager"}
```

### Reject (no 1Password / vendor call)

```http
POST /approvals/{run_id}/reject
{"reason": "Price too high", "approver": "Ops Manager"}
```

### Status codes

| Code | Meaning |
|------|---------|
| `200` | Success — body includes secret-free run result |
| `400` | Malformed JSON or missing required fields |
| `401` | Missing / invalid bearer token |
| `404` | Unknown `run_id` |
| `409` | Run is not in `WAITING_APPROVAL` (already completed, rejected, crashed, `NO_RESTOCK`, …) |

## 5. Minimal Grok Bot routine sketch

1. Receive POST at your bot webhook.
2. Verify `X-Procurement-Signature` with `NOTIFICATION_WEBHOOK_SECRET`.
3. Parse JSON; if `status == "WAITING_APPROVAL"`, present approve/reject actions.
4. On approve: `POST {APPROVAL_BASE}/approvals/{run_id}/approve` with bearer token.
5. On reject: `POST {APPROVAL_BASE}/approvals/{run_id}/reject` with reason.

See also the root [README](../README.md) for notification backends (`local`,
`webhook`, `slack`, `email`) and CLI details.
