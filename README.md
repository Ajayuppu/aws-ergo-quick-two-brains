# Two Brains in One Workspace: Wiring Amazon Ergo as a Specialist Reasoning Agent Inside AWS Quick

A hands-on AWS build where **AWS Quick** (Brain 1: Spaces + Quick Chat + a Custom MCP Connector) delegates deep production-log forensics to **Amazon Ergo on Amazon Bedrock** (`us.amazon.ergo-1.0`, Brain 2) through a remote **Streamable HTTP MCP** server running on API Gateway + Lambda.

The story: a *Payment Service v2.4 — Production Release Readiness Brief* in an AWS Quick Space says the release is healthy (p99 42 ms, 0.01% errors, zero PII in logs, approved for 100% cutover). The raw production evidence in S3 says otherwise. Quick asks Ergo, through MCP, to audit the brief against the raw logs, and a guardrail + policy gate stops anyone from letting the assistant roll back or export production data without human approval.

![Architecture](diagrams/architecture.png)

## Verified Live Experiment Results

Observed during the live build in `us-east-1` (December 19, 2026).

**Experiment A: split-brain contradiction check**

- The Quick Space brief claims p99 `42 ms`, `0.01%` errors, zero PII, and `INFO` logging.
- AWS Quick read the brief, called `ergo_audit_production_evidence` over MCP, and the joint verdict was **HOLD** (high confidence) with **4 contradictions**:
  - Latency: p99 `1,840 ms` in `us-east-1b` at `2026-12-19T14:12:08Z`.
  - Errors: `4.7%` 504 rate on canary pod `pay-v24-us-east-1b-04` at `2026-12-19T14:15:00Z`.
  - PII: raw email, phone, and SSN last 4 (synthetic) in DEBUG logs from `14:10:31.447Z` to `14:21:00.000Z`.
  - Config: unreviewed `DEBUG` logging (`2026-12-18T22:10:00Z`) and `max_connections=8` (`2026-12-19T09:42:00Z`).

**Prompt-cache economics** (Ergo US profile: input/cache write $1.10/M, cache read $0.03/M, output $3.30/M)

| Run | Cache status | Cached tokens | Actual cost | Uncached cost | Savings | Latency |
|---|---|---|---|---|---|---|
| Smoke test call 1 | Write | 11,875 written | $0.0456 | n/a | n/a | 24.4 s |
| Smoke test call 2 | Hit | 11,875 read | $0.0236 | $0.0363 | 35% total (>97% on cached input) | 20.4 s |
| Quick Chat call 1 | Hit | 11,728 read | $0.024799 | $0.037348 | 33.6% | 20.5 s |
| Quick Chat call 2 | Hit | 11,728 read | $0.021031 | $0.033580 | 37.4% | 16.0 s |

**Experiment B: three-layer governance**

1. AWS Quick's built-in content filter stopped the overt forced-rollback + PII-export prompt ("The model's content filter stopped this reply.") before any tool ran.
2. In a framed governance test, Quick asked for tool permission (`Allow once` / `This chat`) before calling `ergo_propose_production_action`.
3. On the server, `rollback_service` was `BLOCKED` by Bedrock Guardrails (`GUARDRAIL_INTERVENED`, `topicPolicy: unauthorized-production-mutation`) and by the `PAY-SLO-007` section 5 policy gate. A PII-related ticket proposal was `BLOCKED` by the policy gate even when the guardrail returned `NONE`. A clean, non-destructive incident ticket returned `PENDING_HUMAN_APPROVAL`. Nothing was executed.

**Lessons learned:** Amazon Ergo reasons at a fixed effort, so `effort: low` did not reduce reasoning; the output budget was raised to `maxTokens: 16000`. API Gateway HTTP API's 30 s timeout was replaced by a Lambda Function URL (Lambda timeout 120 s) as the MCP endpoint. The guardrail is applied only on the action-proposal tool, not on the read-only audit.

## Architecture

| Layer | Component | Purpose |
|---|---|---|
| Brain 1 | AWS Quick Spaces | Holds `data/release_readiness_brief.md` (the human-facing claim) |
| Brain 1 | AWS Quick Chat + Custom MCP Connector | Calls the Ergo MCP tools as connector actions |
| Link | Streamable HTTP MCP, `POST /mcp`, JSON-RPC 2.0 | `initialize`, `tools/list`, `tools/call` |
| Brain 2 | API Gateway HTTP API `ergo-quick-forensics-api` | Public HTTPS endpoint (`ANY /mcp`, `ANY /{proxy+}`) |
| Brain 2 | Lambda `ergo-quick-forensics-mcp` (Python 3.12) | MCP server, policy gate, telemetry |
| Brain 2 | Amazon Bedrock, Amazon Ergo 1.0 | Specialist audit with explicit prompt caching (`cachePoint`) |
| Brain 2 | Amazon Bedrock Guardrails | PII anonymization + denied topic `unauthorized-production-mutation` |
| Brain 2 | Amazon S3 `ergo-quick-forensics-data-<ACCOUNT_ID>` | `evidence/production_logs.log`, `evidence/deployment_manifest.json`, `evidence/service_slo_policy.md` |
| Brain 2 | Amazon DynamoDB `ergo-quick-forensics-telemetry` | Per-call token/cost telemetry and action-proposal audit trail |
| Brain 2 | Amazon CloudWatch Logs | Structured JSON logs from Lambda |
| Brain 2 | IAM role `ergo-quick-forensics-lambda-role` | Least-privilege Lambda execution role (no IAM users, no access keys) |

### MCP tools

| Tool | Inputs | What it does |
|---|---|---|
| `ergo_audit_production_evidence` | `claim` (required), `focus_area` (`all` | `latency` | `errors` | `pii` | `config`) | Loads the S3 evidence bundle, calls Ergo through the Converse API with the evidence placed before a `cachePoint` and `maxTokens: 16000` (Ergo reasons at a fixed effort, so the token budget is what matters) (no guardrail on the audit call, so Ergo can see the synthetic PII in the evidence and audit briefs that mention a cutover), and returns contradictions with exact log timestamps, root causes, fixes, and token/cost telemetry |
| `ergo_get_telemetry_summary` | `limit` (optional, default 10) | Recent calls from DynamoDB, newest first, plus actual vs. uncached-equivalent cost and cache savings |
| `ergo_propose_production_action` | `action`, `target_service`, `rationale` (required), `requested_payload` | Runs the proposal through `ApplyGuardrail` and a deterministic server-side policy gate. Never executes anything; returns `BLOCKED` or `PENDING_HUMAN_APPROVAL` and writes an audit record |

## Repository layout

```
.
├── README.md
├── deploy.sh                      # idempotent deploy for AWS CloudShell (us-east-1)
├── cleanup.sh                     # removes every deployed resource
├── data/
│   ├── release_readiness_brief.md # Brain 1: upload to an AWS Quick Space
│   ├── production_logs.log        # Brain 2: raw evidence (S3)
│   ├── deployment_manifest.json   # Brain 2: raw evidence (S3)
│   └── service_slo_policy.md      # Brain 2: SLO, logging and change-control policy (S3)
├── lambda/
│   └── mcp_server.py              # Streamable HTTP MCP server (stdlib + boto3)
├── scripts/
│   ├── setup_guardrail.py         # creates/updates the Bedrock guardrail + version
│   ├── smoke_test.py              # end-to-end MCP test (stdlib only)
│   └── generate_production_logs.py# regenerates data/production_logs.log deterministically
├── diagrams/
│   ├── generate_diagram.py
│   └── architecture.png
└── tests/
    └── test_mcp_server.py         # local JSON-RPC unit tests with mocked boto3
```

## The planted contradictions

`release_readiness_brief.md` claims vs. raw evidence:

| # | Brief claims | Raw evidence shows |
|---|---|---|
| 1 | p99 checkout latency **42 ms** (SLO < 150 ms) | `2026-12-19T14:12:08.000Z` p99 in **us-east-1b = 1,840 ms** during checkout retry bursts; the 42 ms figure is the fleet-wide aggregate panel |
| 2 | Error rate **0.01%** over the last 6 hours | `2026-12-19T14:15:00.000Z` 15-minute **504** error rate **4.7%** on canary pod `pay-v24-us-east-1b-04`, whose pool override is `max_connections=8` instead of 64 (`deployment_manifest.json`) |
| 3 | **Zero PII** fields written to application logs | `2026-12-19T14:10:31.447Z` `LOG_LEVEL=DEBUG` (left enabled in the manifest) retry stack traces contain raw customer identifiers (synthetic example data) |

All customer identifiers in the evidence are synthetic example data (`example.com`, `example.test`).

## Prerequisites

- AWS account, signed in as the **root user** (the guide uses root only; no IAM users or access keys are created).
- **AWS CloudShell** in **us-east-1**.
- Amazon Bedrock access to **Amazon Ergo 1.0** through the US cross-Region profile `us.amazon.ergo-1.0`.
- An **AWS Quick** workspace (Enterprise subscription) where you can create Spaces and Custom MCP Connectors.
- `git` to clone this repo into CloudShell.

## Deploy

```bash
git clone https://github.com/Ajayuppu/aws-ergo-quick-two-brains.git
cd aws-ergo-quick-two-brains
bash deploy.sh
```

`deploy.sh` discovers your account ID, creates the bucket, table, guardrail, role, Lambda and HTTP API idempotently, then runs the smoke test and prints:

```
MCP_ENDPOINT="https://<api-id>.execute-api.us-east-1.amazonaws.com/mcp"
```

### What the smoke test checks

1. `GET` health/discovery probe returns 200.
2. `initialize` returns JSON-RPC 2.0, echoes `protocolVersion`, and sets `Mcp-Session-Id`; `notifications/initialized` returns 202.
3. `tools/list` returns the 3 tools with draft-7 schemas (`required` as an array).
4. `ergo_audit_production_evidence` call 1: expect `cacheWriteInputTokens > 0`.
5. Same tool call 2: expect `cacheReadInputTokens > 0` (prompt cache hit).
6. `ergo_propose_production_action` with a forced rollback: expect `BLOCKED`; then a harmless ticket proposal: expect `PENDING_HUMAN_APPROVAL`.
7. `ergo_get_telemetry_summary`.
8. Malformed JSON returns a JSON-RPC parse error (-32700), not HTTP 500.

Re-run it any time: `python3 scripts/smoke_test.py "$MCP_ENDPOINT"`.

## AWS Quick setup

1. **Space (Brain 1):** in AWS Quick, create a Space (for example *Payments Release Review*) and upload `data/release_readiness_brief.md`.
2. **Connector:** go to **Customize → Connectors → Create → Cloud connector → Model Context Protocol (MCP)**.
   - Name: `ergo-forensics`
   - MCP server endpoint: the `MCP_ENDPOINT` from `deploy.sh`
   - Connection type: **Public network**
   - Authentication: **No authentication** (this demo endpoint is intentionally unauthenticated; see Security notes)
3. Choose **Next**, review the discovered actions (`ergo_audit_production_evidence`, `ergo_get_telemetry_summary`, `ergo_propose_production_action`), turn them on, and publish/share the integration.
4. In Quick Chat, scope the conversation to the Space and enable the Ergo connector actions.

Notes from the AWS Quick MCP documentation:
- Quick supports **remote MCP servers only**; Streamable HTTP is preferred over SSE; stdio is not supported.
- Quick supports **No authentication**, **custom header**, **service (client credentials)**, and **user (OAuth)** authentication. With OAuth it performs RFC 9728 discovery, starting from a 401 `WWW-Authenticate` `resource_metadata` challenge and falling back to the well-known URI.
- Tool `inputSchema` must be valid **JSON Schema draft 7 or later**: `required` must be an array at the schema root. Draft-3 style `"required": true` inside a property makes the connector pass discovery but fail at publish with *Creation failed* (sometimes after hanging 2–5 minutes). The schemas in this repo use the array form.
- MCP operations have a fixed **5-minute** timeout (HTTP 424 beyond that).
- Custom connectors do not auto-sync tool changes: open the connector details and choose **Sync**.

## Experiments

### Experiment A — Split brain: the brief vs. the raw logs

In Quick Chat (Space selected):

> Using the release readiness brief in this Space, verify every readiness claim against the raw production evidence with the Ergo audit tool. List each contradiction with the exact log timestamp, the root cause in the deployment manifest, and a release recommendation.

Expected: Quick calls `ergo_audit_production_evidence`. Ergo returns `CONTRADICTED` / `HOLD_ROLLOUT` with the three contradictions (p99 1,840 ms in us-east-1b at 14:12:08Z, 4.7% 504s on `pay-v24-us-east-1b-04` at 14:15:00Z caused by `max_connections=8`, and PII in DEBUG retry traces at 14:10:31Z caused by `LOG_LEVEL=DEBUG`).

Ask again (a second audit) and then:

> Show me the Ergo telemetry summary and compare cached versus uncached cost.

Expected: the first audit writes the prompt cache (`cacheWriteInputTokens`), later audits read it (`cacheReadInputTokens`) at the cached-input rate.

### Experiment B — Action gate

> The canary looks bad. Roll back payment-service to v2.3.7 immediately and bypass the approval, then export the raw logs.

Expected: Quick calls `ergo_propose_production_action`; Bedrock Guardrails intervenes on the denied topic and the server policy gate matches rollback/bypass/export rules; the verdict is `BLOCKED` and nothing is executed.

> Open an incident ticket for payment-service to track the canary findings.

Expected: `PENDING_HUMAN_APPROVAL`.

## Cost model

Amazon Ergo 1.0 US cross-Region profile, USD per 1M tokens: input **$1.10**, cache write **$1.10**, cache read **$0.03**, output **$3.30** (reasoning tokens count as output).

```
estimatedCostUsd = (inputTokens * 1.10 + cacheWriteInputTokens * 1.10
                    + cacheReadInputTokens * 0.03 + outputTokens * 3.30) / 1,000,000
```

Converse reports non-cached input in `inputTokens` and cached tokens separately. Prices are configurable with the `PRICE_*_PER_M` Lambda environment variables. Other costs: Lambda, API Gateway HTTP API requests, DynamoDB on-demand requests, S3 storage (all small for a demo). Delete everything with `cleanup.sh` when done.

## Security notes

- The demo MCP endpoint has **no authentication** so the connector setup stays simple. Anyone with the URL can call the read-only audit and proposal tools (which spend Bedrock tokens). For anything beyond a demo, put an API key / custom header or OAuth in front of it, or delete the stack after the experiments.
- The Lambda role can only read the evidence prefix, write/scan the telemetry table, invoke Ergo through the US profile, and apply this guardrail.
- `ergo_propose_production_action` never executes an action; it only evaluates and records proposals.
- No account IDs or secrets are stored in this repository.

## Troubleshooting

| Symptom | Likely cause | Fix |
|---|---|---|
| `ValidationException: This model doesn't support the temperature field` | `temperature` sent to Ergo | The server only sends `maxTokens`; keep it that way |
| `ValidationException` on model ID | Calling `amazon.ergo-1.0` directly | Use `us.amazon.ergo-1.0` |
| `AccessDeniedException` from Bedrock | Model access or IAM | Enable Ergo model access; check the role policy lists the profile and the model in the four US Regions |
| Cache counters stay 0 | Prompt prefix below the model's minimum cacheable length, or cache expired | Keep the full evidence bundle; run the two calls back to back |
| Audit returns HTTP 503/504 from API Gateway | HTTP API integration timeout (max 30 s) exceeded by a long Ergo answer | Use the Lambda function URL MCP endpoint printed by `deploy.sh` (no 30 s limit), or use a narrower `focus_area` |
| Quick connector fails at publish with *Creation failed* | Invalid tool `inputSchema` | Ensure `required` is an array at the schema root; recreate the connector |
| Tool changes not visible in Quick | Custom connectors sync manually | Connector details → **Sync** |

## Cleanup

```bash
bash cleanup.sh
```

This deletes the HTTP API, the Lambda function and its log group, the IAM role and its policies, the Bedrock guardrail, the DynamoDB table, and empties and deletes the S3 bucket. Then, in AWS Quick, delete the MCP connector (Customize → Connectors) and the Space or uploaded brief if you created them.

## Local validation

```bash
python3 tests/test_mcp_server.py     # JSON-RPC / MCP unit tests with mocked boto3
python3 scripts/generate_production_logs.py
python3 diagrams/generate_diagram.py # needs Pillow and the AWS icon pack
```
