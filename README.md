# Durable Procurement & Restock Agent

**Phase 3** — a production-minded Python 3.11+ multi-agent procurement system that anyone can clone, install, and demo with **zero external services or paid API keys**, plus optional live Diagrid / Nasiko / 1Password adapters, swappable approval notifications (local / webhook / Slack / email), an authenticated HTTP approval callback server for Grok Bot loops, GitHub Actions CI, and a Streamlit Approval & Recovery dashboard.

When a warehouse SKU hits reorder point (or a primary supplier reports stockout / delayed shipment), three agents collaborate to draft a graph-cited purchase order, pause for human approval, then retrieve a **scoped** vendor credential and submit the PO — with durable checkpoints so a mid-run crash resumes without re-executing completed work.

---

## Why each stack component earns its place

| Component | Role in this system |
|---|---|
| **CrewAI** | Separates Inventory Analyst, Sourcing Agent, and PO Drafter into distinct roles with clear tool boundaries. Phase 1 runs deterministic local agents; Phase 2 swaps in real `Agent` / `Task` / `Crew`. |
| **Relate by Neo4j** | Supplier options, lead times, MOQs, reliability, and approved substitutes are **graph relationships**, not flat rows — citations on every PO point at exact `SKU-*`, `SUP-*`, and `REL-*` nodes/edges. |
| **Diagrid** | Durable workflow runtime: per-`run_id` checkpoints, crash recovery, and human-in-the-loop `WAITING_APPROVAL` without losing completed steps. |
| **Nasiko** | Structured execution traces (`completed`, `skipped_from_checkpoint`, `crashed`, `paused`, `rejected`) that **prove** resume did not re-bill tokens or re-run finished steps. |
| **1Password** | Vendor API tokens exist only behind scoped retrieval: `scope="execute_po"` + approved PO context. Analyst/sourcing/drafter scopes cannot touch secrets. |

---

## Architecture

```mermaid
flowchart TB
    subgraph Trigger
        T[Low stock / delayed shipment]
    end

    subgraph Crew["CrewAI Multi-Agent Workflow"]
        A1[Inventory Analyst<br/>ROP · safety stock · urgency]
        A2[Sourcing Agent<br/>GraphStore suppliers · substitutes]
        A3[PO Drafter<br/>PurchaseOrderDraft + citations]
        A1 --> A2 --> A3
    end

    subgraph Graph["Neo4j / Relate Graph Layer"]
        G[(SKU · Supplier · REL · SUB · DecisionRecord)]
    end

    subgraph Durable["Diagrid Durable Workflow"]
        S1[detect_low_stock]
        S2[graph_sourcing]
        S3[draft_po]
        S4[await_approval]
        S5[execute_po]
        S1 --> S2 --> S3 --> S4 --> S5
        CP[(Checkpoints per run_id)]
        S1 -.-> CP
        S2 -.-> CP
        S3 -.-> CP
        S5 -.-> CP
    end

    subgraph HITL["Human-in-the-loop"]
        H{Approve / Reject}
        S4 --> H
        H -->|approve| S5
        H -->|reject| X[Stop — no secrets, no vendor call]
    end

    subgraph Secrets["1Password Scoped Credentials"]
        OP[get_vendor_token<br/>scope=execute_po only]
    end

    subgraph Observe["Nasiko Tracing"]
        N[(JSONL spans + recovery summary)]
    end

    T --> S1
    S1 --> A1
    S2 --> A2
    A2 --> G
    S3 --> A3
    A3 --> G
    S5 --> OP
    OP --> V[Mock Vendor API]
    V --> G
    Durable --> N
    CP -.->|crash → resume| S3
```

**Crash recovery path:** checkpoint completed steps → simulate crash → `resume <run_id>` emits `skipped_from_checkpoint` (0 tokens) for finished work → continue from the next step → human approval → scoped secret retrieval → vendor confirmation.

---

## Quickstart

Requires **Python 3.11+**.

```bash
# Create and activate a virtual environment (recommended)
python3 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate

# Install (editable) with test extras
pip install -e ".[dev]"

# Run the test suite
pytest

# End-to-end crash → resume → approve → execute demo
procurement-agent demo-crash-recovery

# Optional: Approval & Recovery dashboard (Streamlit)
pip install -e ".[ui]" && streamlit run src/procurement_agent/ui/dashboard.py
```

Optional: copy `.env.example` → `.env` (defaults are already local-first).

### CLI commands

```bash
procurement-agent run --sku SKU-WIDGET-100
procurement-agent run --sku SKU-BEARING-220 --crash-after graph_sourcing
procurement-agent resume <run_id>
# Human approval requires an explicit --approver name:
procurement-agent approve <run_id> --approver "Ops Manager"
procurement-agent reject <run_id> --reason "Price too high"
procurement-agent trace <run_id>
procurement-agent demo-crash-recovery

# Authenticated approval callbacks (Grok Bot / webhooks) — requires APPROVAL_API_TOKEN
# unless you pass --allow-insecure-dev for local demos only:
procurement-agent serve-approvals --host 127.0.0.1 --port 8080

# Healthy-stock SKUs terminate as NO_RESTOCK (no PO / no approval pause):
procurement-agent run --sku SKU-SEAL-Kit-A
```

Grok Bot webhook wiring (signature verification + approve/reject callbacks) is documented in
[`docs/grok-bot-integration.md`](docs/grok-bot-integration.md).

`--crash-after` accepts execution steps only: `detect_low_stock`, `graph_sourcing`, `draft_po`, `execute_po`.  
`await_approval` is a human pause point and is rejected with a clear validation error.

---

## Kill it mid-run and watch it recover

This is the portfolio demo. It proves durable checkpointing and zero re-execution.

### One-shot demo

```bash
procurement-agent demo-crash-recovery --sku SKU-WIDGET-100 --crash-after graph_sourcing
```

You should see:

1. Steps `detect_low_stock` and `graph_sourcing` complete and checkpoint  
2. A simulated crash  
3. Resume skipping those two steps (`skipped_from_checkpoint`, **0 tokens**)  
4. `draft_po` → pause at `WAITING_APPROVAL`  
5. Approval → scoped 1Password token → vendor receipt  
6. Nasiko recovery summary: **duplicate step executions = 0**, **duplicate tokens on skipped steps = 0**

### Manual step-by-step

```bash
# 1) Start and crash after sourcing
procurement-agent run --sku SKU-GASKET-R12 --crash-after graph_sourcing
# Note the Run ID from the crash panel

# 2) Resume — completed steps are skipped, not re-run
procurement-agent resume <run_id>

# 3) Inspect the Nasiko trace (look for skipped_from_checkpoint)
procurement-agent trace <run_id>

# 4) Approve → scoped credential execution
procurement-agent approve <run_id> --approver "Ops Manager"

# 5) Trace again — execute_po completed; secrets redacted
procurement-agent trace <run_id>
```

**What the Nasiko trace proves**

| Span status | Meaning |
|---|---|
| `completed` | Step ran and checkpointed (tokens may be > 0) |
| `crashed` | Simulated failure *after* checkpoint |
| `skipped_from_checkpoint` | Resume saw durable state — **not re-executed**, `tokens_used=0` |
| `paused` | Waiting for human approval |
| `rejected` | Human rejected — workflow stops cleanly |

---

## Approval & Recovery Dashboard (Streamlit)

```bash
pip install -e ".[ui]" && streamlit run src/procurement_agent/ui/dashboard.py
```

The dashboard lets you trigger restock runs (with optional `--crash-after` simulation), inspect graph-grounded supplier evidence and PO citations, resume crashed runs from the last Diagrid checkpoint, review Nasiko spans + recovery proof (`0` duplicate steps / tokens), inspect notification / alert delivery status per run, and approve or reject pending POs with a 1Password credential-scope audit panel (also scans persisted notification payloads for accidental secret leakage). Core tests do **not** require Streamlit — helpers in `src/procurement_agent/ui/helpers.py` are pure and pytest-covered.

---

## Approval notifications & Grok Bot loop (Phase 3)

On `WAITING_APPROVAL`, `COMPLETED`, and `REJECTED`, the orchestrator emits a structured `NotificationEvent` through a swappable adapter:

| `NOTIFICATION_BACKEND` | Behavior | Required env |
|---|---|---|
| `local` (default) | Persist JSONL/JSON under `.runs/notifications/` | none |
| `webhook` | POST JSON to Grok Bot–compatible URL; optional HMAC `X-Procurement-Signature: sha256=<hex>` | `NOTIFICATION_WEBHOOK_URL` (+ optional `NOTIFICATION_WEBHOOK_SECRET`) |
| `slack` | Concise Block Kit / Markdown Incoming Webhook | `SLACK_WEBHOOK_URL` |
| `email` | Plain-text SMTP via stdlib `smtplib` | `SMTP_HOST`, `SMTP_FROM`, `SMTP_TO` (+ optional `SMTP_USERNAME` / `SMTP_PASSWORD` / `SMTP_USE_TLS` / `SMTP_PORT`) |

Unrecognized backends and live modes missing required env vars **fail closed** with `AdapterConfigurationError`. Exception paths never echo webhook URLs with embedded tokens, SMTP passwords, or raw HTTP response bodies.

### `serve-approvals` HTTP API

```bash
export APPROVAL_API_TOKEN=replace-me
procurement-agent serve-approvals --host 127.0.0.1 --port 8080
```

| Method | Path | Body | Result |
|---|---|---|---|
| `GET` | `/approvals/pending` | — | Runs in `WAITING_APPROVAL` (draft summary, cost, citations; no secrets) |
| `POST` | `/approvals/{run_id}/approve` | `{"approver": "<name>"}` | Resume durable workflow → scoped `execute_po` → `COMPLETED` |
| `POST` | `/approvals/{run_id}/reject` | `{"reason": "<reason>", "approver": "<optional>"}` | `REJECTED` (no 1Password / vendor call) |

All endpoints require `Authorization: Bearer <APPROVAL_API_TOKEN>` (constant-time compare). Startup fails closed if the token is unset unless `--allow-insecure-dev` is passed. Errors: `401` auth, `400` bad JSON/fields, `404` unknown run, `409` not waiting for approval.

Full Grok Bot routine (verify signature → call approve/reject): [`docs/grok-bot-integration.md`](docs/grok-bot-integration.md).

---

## Live adapter wiring (optional)

Local backends remain the default when env vars are unset — `pytest` and the CLI work with zero keys. Flip any backend independently:

| Concern | Default (local) | Live switch |
|---|---|---|
| Graph | `GRAPH_BACKEND=local` | `GRAPH_BACKEND=neo4j` + Bolt URI (`pip install .[neo4j]`) |
| LLM / agents | `LLM_MODE=local` | `LLM_MODE=crewai` + API key (`pip install .[crewai]`) |
| Durable workflow | `DIAGRID_BACKEND=local` → SQLite under `.runs/` | `DIAGRID_BACKEND=diagrid` or `live` + `DIAGRID_API_URL` (or `DAPR_HTTP_ENDPOINT`) + `DIAGRID_API_TOKEN` |
| Tracing | `NASIKO_BACKEND=local` → JSONL under `.traces/` | `NASIKO_BACKEND=nasiko` or `live` + `NASIKO_API_URL` + `NASIKO_API_KEY` |
| Secrets | `ONEPASSWORD_BACKEND=local` → `data/local_secrets.json` | `ONEPASSWORD_BACKEND=1password` or `live` + `OP_SERVICE_ACCOUNT_TOKEN` (CLI `op read`) and/or `OP_CONNECT_HOST` + `OP_CONNECT_TOKEN` |
| Notifications | `NOTIFICATION_BACKEND=local` → `.runs/notifications/` | `webhook` / `slack` / `email` (see table above) |
| Approval API | `procurement-agent serve-approvals` | `APPROVAL_API_TOKEN` (required unless `--allow-insecure-dev`) |

Live adapters **fail closed** with clear `AdapterConfigurationError` messages when required env vars (or the `op` CLI) are missing. The 1Password live adapter enforces the same `execute_po` + approved-PO `CredentialScopeError` boundary *before* calling `op` or Connect — zero secret leakage into checkpoints, traces, or notification events.

All knobs are documented in `.env.example`.

### CI

GitHub Actions (`.github/workflows/ci.yml`) runs on pushes and PRs to `main`: `ruff check`, `pytest`, and `procurement-agent demo-crash-recovery` on Python 3.11 with `pip install -e ".[dev]"`.

---

## Project layout

```
src/procurement_agent/
  adapters/          # Diagrid, Nasiko, 1Password, Notifications, VendorClient
  crew/              # Inventory Analyst, Sourcing Agent, PO Drafter
  graph/             # GraphStore + Local / Neo4j adapters
  ui/                # Streamlit dashboard + pure helpers
  approval_server.py # Authenticated HTTP approval callbacks (stdlib)
  cli.py             # procurement-agent console script
  orchestrator.py    # Durable 5-step workflow
  models.py          # Pydantic models (PurchaseOrderDraft, TraceSpan, …)
data/
  seed_graph.json    # 8 SKUs, suppliers, MOQs, substitutes, prior decisions
  local_secrets.json # File-backed op:// references for local demos
docs/
  grok-bot-integration.md  # Webhook signature + approve/reject loop
tests/               # Graph, PO, crash/resume, HITL, notifications, approval server, UI
.github/workflows/   # CI: ruff + pytest + crash-recovery smoke
```

---

## Seed scenarios worth trying

| SKU | Story |
|---|---|
| `SKU-WIDGET-100` | Classic low-stock → primary Acme available |
| `SKU-BEARING-220` | Primary Acme **delayed shipment** → approved Pacific substitute |
| `SKU-GASKET-R12` | Primary Acme **stockout** → approved Nordic substitute (Budget path exists but unapproved alternate SKU is rejected by policy) |
| `SKU-MOTOR-3HP` | Low stock with RapidSource express secondary option |
| `SKU-SEAL-Kit-A` / `SKU-BELT-V45` / `SKU-COUPLING-FLEX` | Healthy stock → terminal `NO_RESTOCK` (no PO / no approval) |

---

## License

MIT — built as a portfolio project by Kaustubh Singh.
