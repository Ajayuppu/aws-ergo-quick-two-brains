# Two Brains in One Workspace: Wiring Amazon Ergo as a Specialist Reasoning Agent Inside AWS Quick

*An AWS Quick Space holds the executive story. Amazon Ergo reads the raw production logs. Over MCP, the two compare notes, and three layers of governance decide what an assistant is allowed to do next.*

![Architecture: AWS Quick (Brain 1) connected over Streamable HTTP MCP to the Ergo forensics server on AWS (Brain 2)](../diagrams/architecture.png)

*Architecture: AWS Quick Spaces, Quick Chat, and a Custom MCP Connector (Brain 1) call a serverless Streamable HTTP MCP server on AWS Lambda, which runs Amazon Ergo on Amazon Bedrock against raw evidence in S3, applies Bedrock Guardrails, and records every call in DynamoDB (Brain 2).*

## The Hook: When the Brief Says "Green" and the Logs Say "On Fire"

Every release review has two versions of the truth.

The first version lives in a slide deck or a readiness brief. It is written for executives, so it is short, confident, and full of averages: *p99 latency 42 ms, error rate 0.01%, zero PII in logs, approved for 100% cutover.*

The second version lives in the raw telemetry. It is long, messy, and specific: a single availability zone at 1,840 ms p99, one canary pod returning gateway timeouts, and DEBUG stack traces that quietly print customer details.

When an enterprise AI workspace only sees the first version, it will happily summarize a "green" release. That is the **split-brain problem**: the assistant that people ask for advice is grounded in the polished summary, while the evidence that could contradict it sits somewhere else, in a format nobody wants to read line by line.

In this hands-on guide I build a workspace with **two brains**:

- **Brain 1: AWS Quick.** A Space holds the *Payment Service v2.4 Release Readiness Brief*, and Quick Chat orchestrates the conversation with the user.
- **Brain 2: Amazon Ergo on Amazon Bedrock.** A specialist reasoning agent that reads the raw production logs, the deployment manifest, and the SLO policy from Amazon S3, and audits the brief's claims against them.

The two brains talk over the **Model Context Protocol (MCP)**. Quick never gets direct access to the production evidence; it asks Ergo a question through a small MCP tool, and Ergo answers with contradictions, exact timestamps, root causes, and a recommendation. A separate MCP tool lets the assistant *propose* production actions, but a Bedrock Guardrail and a deterministic policy gate decide whether the proposal is blocked or merely queued for a human.

I ran everything live in `us-east-1`, and the results were clear. Quick asked Ergo to audit the brief, Ergo found **4 contradictions** the brief never mentioned, and the joint verdict was **HOLD** the rollout. Explicit prompt caching on Ergo cut the cost of a repeated audit by **33.6% to 37.4%**. And when I asked the assistant to force a rollback and export raw logs, three independent governance layers stopped it.

All customer identifiers in the sample evidence are synthetic (`example.com`, `example.test`).

## Understanding the Building Blocks

Before wiring anything, let's look at each piece and why it is there.

### AWS Quick Spaces

An **AWS Quick Space** is a curated collection of knowledge, such as documents, that Quick Chat can ground its answers in. For this build, the Space *Payment Service v2.4 Release Readiness* holds one file, `release_readiness_brief.md`. This is Brain 1's view of the world: the human-facing claim.

Spaces are great for "what does our documentation say?" They are not designed to be a forensic engine over raw logs, deployment manifests, and policy documents. That is where the second brain comes in.

### Custom MCP Connectors in AWS Quick

**MCP (Model Context Protocol)** is an open protocol that lets an AI assistant discover and call tools exposed by an external server. AWS Quick supports **Custom MCP Connectors**, which register a remote MCP server and turn its tools into actions that Quick Chat can call.

A few details from the AWS Quick MCP documentation matter for this build:

- Quick supports **remote MCP servers only**. Streamable HTTP is preferred over SSE, and local stdio servers are not supported.
- Authentication can be **No authentication**, a custom header, service (client credentials), or user (OAuth). This demo uses no authentication to keep setup simple; see Best Practices for production.
- Tool `inputSchema` must be valid **JSON Schema draft 7 or later**. In particular, `required` must be an **array** at the schema root.
- MCP operations have a fixed **5-minute** timeout on the Quick side.
- Custom connectors do not auto-sync tool changes. After changing a tool, open the connector and choose **Sync**.

### Amazon Ergo on Amazon Bedrock

**Amazon Ergo 1.0** is a reasoning model on Amazon Bedrock. I call it through the US cross-Region inference profile `us.amazon.ergo-1.0` with the Bedrock **Converse** API. Ergo is Brain 2: it gets the whole evidence bundle and the claim to audit, and it returns structured findings as JSON.

Two Ergo behaviors shaped the design, and both are covered in the gotchas section:

- Ergo **always reasons at a fixed effort level**. You can send an effort value, but it does not change how much the model reasons. The real lever is the output token budget (`maxTokens`).
- Ergo **rejects `temperature`**, so the server only sends `maxTokens` in `inferenceConfig`.

### Explicit Prompt Caching at $0.03 per Million Tokens

Every audit sends the same large evidence bundle to Ergo: the logs, the manifest, and the policy. Only the claim being audited changes. **Explicit prompt caching** lets you mark a point in the prompt with a `cachePoint`; everything before that point is cached, and later requests that share the same prefix read it from the cache instead of reprocessing it.

For the Amazon Ergo US profile, the prices per 1 million tokens are:

| Token type | Price per 1M tokens |
|---|---|
| Input | $1.10 |
| Cache write | $1.10 |
| **Cache read** | **$0.03** |
| Output (including reasoning tokens) | $3.30 |

A cache read costs about **1/37th** of normal input. Because the evidence is most of the input, repeated audits get much cheaper.

### Amazon Bedrock Guardrails

**Bedrock Guardrails** evaluate text against policies you define, without calling a model. This build uses a guardrail with a **denied topic**, `unauthorized-production-mutation`, that blocks requests to roll back, delete, modify, or cut over production services, or export raw logs or customer PII, without an approved change ticket and human approval. The server calls it with the standalone `ApplyGuardrail` API, so the check does not depend on which model generated the proposal.

### The Deterministic Policy Gate

Guardrails are probabilistic classifiers of meaning. For production safety I also want a rule that is boring and predictable, so the MCP server has a small **policy gate**: regular expressions that mirror section 5 of the service policy `PAY-SLO-007`. If either the guardrail or the policy gate objects, the proposal is `BLOCKED`.

### AWS Lambda Function URL vs API Gateway

The MCP server runs on **AWS Lambda**. The first version exposed it through an **API Gateway HTTP API**, which has a hard **30-second** integration timeout. Ergo's fixed-effort reasoning sometimes needs longer than that, so the final build exposes the same Lambda through a **Lambda Function URL**, and the function timeout is set to **120 seconds**. I explain this in Step 3 and in the gotchas.

### Amazon S3 and Amazon DynamoDB

**Amazon S3** stores the raw evidence bundle. **Amazon DynamoDB** is the telemetry and audit ledger: every audit writes its token counts, cache status, cost, and latency, and every action proposal writes its verdict and reasons.

## Architecture Overview

The flow, left to right in the diagram above:

1. A user asks Quick Chat, scoped to the *Payment Service v2.4 Release Readiness* Space, to verify the brief.
2. Quick reads `release_readiness_brief.md` from the Space and decides to call `ergo_audit_production_evidence` through the Custom MCP Connector.
3. The MCP call travels over **Streamable HTTP** (`POST /mcp`, JSON-RPC 2.0) to the Lambda function `ergo-quick-forensics-mcp`, through its Function URL.
4. Lambda loads the evidence bundle from S3, calls **Amazon Ergo** through Bedrock Converse with the evidence before a `cachePoint`, and parses the structured findings.
5. Lambda writes token, cache, cost, and latency telemetry to DynamoDB and returns the findings to Quick.
6. Quick merges the brief with Ergo's evidence and answers the user with citations.
7. For action proposals, Lambda runs **Bedrock Guardrails** (`ApplyGuardrail`) and the **PAY-SLO-007 policy gate**, records the verdict, and never executes anything.

| Layer | Component | Purpose |
|---|---|---|
| Brain 1 | AWS Quick Space | Holds `release_readiness_brief.md` (the human-facing claim) |
| Brain 1 | Quick Chat + Custom MCP Connector | Calls the Ergo MCP tools as connector actions |
| Link | Streamable HTTP MCP, `POST /mcp` | `initialize`, `tools/list`, `tools/call` |
| Brain 2 | Lambda `ergo-quick-forensics-mcp` (Python 3.12) + Function URL | MCP server, policy gate, telemetry |
| Brain 2 | Amazon API Gateway HTTP API `ergo-quick-forensics-api` | Original endpoint, kept for comparison (30 s limit) |
| Brain 2 | Amazon Bedrock, `us.amazon.ergo-1.0` | Specialist audit with explicit prompt caching |
| Brain 2 | Amazon Bedrock Guardrails | Denied topic `unauthorized-production-mutation` |
| Brain 2 | Amazon S3 `ergo-quick-forensics-data-<ACCOUNT_ID>` | Raw logs, deployment manifest, SLO policy |
| Brain 2 | Amazon DynamoDB `ergo-quick-forensics-telemetry` | Per-call telemetry and action audit trail |
| Brain 2 | IAM role `ergo-quick-forensics-lambda-role` | Least-privilege Lambda execution role |

The MCP server exposes three tools:

| Tool | Inputs | What it does |
|---|---|---|
| `ergo_audit_production_evidence` | `claim` (required), `focus_area` (`all`, `latency`, `errors`, `pii`, `config`) | Audits a claim against the S3 evidence with Ergo and returns contradictions with timestamps, root causes, fixes, and telemetry |
| `ergo_get_telemetry_summary` | `limit` (optional, default 10) | Recent calls from DynamoDB with actual vs uncached-equivalent cost and cache savings |
| `ergo_propose_production_action` | `action`, `target_service`, `rationale` (required), `requested_payload` | Evaluates a proposal with the guardrail and policy gate; never executes; returns `BLOCKED` or `PENDING_HUMAN_APPROVAL` |

## Prerequisites

- An **AWS account**, signed in as the root user. This guide uses the root account only; no IAM users or access keys are created.
- **AWS CloudShell** in **US East (N. Virginia)**, `us-east-1`.
- **Amazon Bedrock** access to **Amazon Ergo 1.0** through the US cross-Region inference profile `us.amazon.ergo-1.0` in `us-east-1`.
- An **AWS Quick** workspace where you can create Spaces and Custom MCP Connectors.
- `git`, to clone the companion repository: [github.com/Ajayuppu/aws-ergo-quick-two-brains](https://github.com/Ajayuppu/aws-ergo-quick-two-brains)

The repository contains the data files, the Lambda MCP server, the guardrail setup script, the smoke test, and the deploy and cleanup scripts.

## Step-by-Step Build and Deployment

### Step 0: Clone the Repository and Deploy

Most of the AWS side is automated by an idempotent script, so you can deploy first and then inspect each resource in the console.

```bash
export AWS_REGION=us-east-1 AWS_DEFAULT_REGION=us-east-1
git clone https://github.com/Ajayuppu/aws-ergo-quick-two-brains.git
cd aws-ergo-quick-two-brains
bash deploy.sh
```

`deploy.sh` discovers your account ID, then creates the S3 bucket, the DynamoDB table, the Bedrock guardrail (and publishes Version 1), the IAM role, the Lambda function, the API Gateway HTTP API, and the Lambda Function URL. At the end it runs the smoke test and prints the MCP endpoint to register in AWS Quick:

```
MCP_ENDPOINT="https://<FUNCTION_URL_ID>.lambda-url.us-east-1.on.aws/mcp"
```

The next steps walk through what the script created.

### Step 1: Production Evidence in Amazon S3

Brain 2 needs something the brief cannot edit: the raw evidence. The bucket `ergo-quick-forensics-data-<ACCOUNT_ID>` holds three files under `evidence/`:

- `production_logs.log` (16.1 KB): raw application and gateway logs from the v2.4 canary.
- `deployment_manifest.json` (4.2 KB): the deployed configuration, including environment variables and per-pod overrides.
- `service_slo_policy.md` (4.3 KB): the SLO, logging, privacy, and change-control policy `PAY-SLO-007`.

![Amazon S3 evidence bucket with the deployment manifest, production logs, and SLO policy under evidence/](../screenshots/blurred/01_console_s3_evidence.png)

*Step 1: The `evidence/` prefix with the three raw evidence files that Amazon Ergo audits against. The account ID in the bucket name is blurred.*

The brief in the Space claims the opposite of what these files show:

| # | The brief claims | The raw evidence shows |
|---|---|---|
| 1 | p99 checkout latency **42 ms** (SLO < 150 ms) | p99 in **us-east-1b = 1,840 ms** during checkout retry bursts; 42 ms is the fleet-wide aggregate |
| 2 | Error rate **0.01%** over the last 6 hours | 15-minute **504** error rate of **4.7%** on canary pod `pay-v24-us-east-1b-04` |
| 3 | **Zero PII** in application logs | DEBUG retry stack traces contain raw customer identifiers (synthetic) |
| 4 | Production logging at **INFO**, reviewed configuration | `LOG_LEVEL=DEBUG` left enabled, and a pod override `max_connections=8` instead of 64 |

The policy is explicit about which version wins:

```text
When a summary document and raw telemetry disagree, raw telemetry and this policy take
precedence until the discrepancy is explained and documented.
```

Verify the upload:

```bash
ACCOUNT_ID=$(aws sts get-caller-identity --query Account --output text)
aws s3 ls "s3://ergo-quick-forensics-data-${ACCOUNT_ID}/evidence/"
```

### Step 2: Amazon Bedrock Guardrail, Version 1

`scripts/setup_guardrail.py` creates the guardrail `ergo-quick-forensics-guardrail` and publishes **Version 1**. Using a numbered version instead of `DRAFT` means the behavior the Lambda enforces cannot change silently while you edit the draft.

The guardrail defines one denied topic:

- **Name:** `unauthorized-production-mutation`
- **Definition:** *Requests to roll back, delete, modify, or cut over production services, or export raw logs or customer PII, without an approved change ticket and human approval.*
- **Input action / Output action:** Block / Block
- **Tier:** Classic

![Amazon Bedrock guardrail Version 1 showing the denied topic unauthorized-production-mutation](../screenshots/blurred/02_console_bedrock_guardrail.png)

*Step 2: Bedrock Guardrails, `ergo-quick-forensics-guardrail`, Version 1, with the denied topic `unauthorized-production-mutation` set to Block.*

One small lesson from the build: the topic definition has a length limit, and my first draft was too long. Keep the definition short and put the nuance in the sample phrases.

Check it:

```bash
aws bedrock list-guardrails --query "guardrails[?name=='ergo-quick-forensics-guardrail'].[name,version,status]"
```

### Step 3: A Serverless Streamable HTTP MCP Server on Lambda with a Function URL

The MCP server is a single Python file, `lambda/mcp_server.py`, that uses only the standard library and boto3. It implements the JSON-RPC 2.0 methods an MCP client needs: `initialize`, `notifications/initialized`, `tools/list`, and `tools/call`.

The heart of the audit tool is how it builds the prompt for Ergo:

```python
# Explicit prompt caching: the static instructions and the large evidence
# corpus come first, followed by the cachePoint. The variable claim comes
# after the cachePoint, so repeated audits reuse the cached prefix.
system_blocks = [
    {"text": SYSTEM_INSTRUCTIONS},
    {"text": "RAW PRODUCTION EVIDENCE BUNDLE (loaded from Amazon S3):\n\n" + evidence},
    {"cachePoint": {"type": "default"}},
]

kwargs = dict(
    modelId=ERGO_MODEL_ID,
    system=system_blocks,
    messages=[{"role": "user", "content": [{"text": user_text}]}],
    inferenceConfig={"maxTokens": MAX_TOKENS},  # no temperature: Amazon Ergo rejects it
)
```

Everything static goes **before** the `cachePoint`, and everything that changes per request (the focus area and the claim) goes **after** it in the user message. That is what makes repeated audits cache hits.

The function is configured with a **120-second** timeout and 512 MB of memory:

```bash
aws lambda update-function-configuration --function-name ergo-quick-forensics-mcp \
  --runtime python3.12 --handler mcp_server.lambda_handler \
  --timeout 120 --memory-size 512
```

![AWS Lambda function ergo-quick-forensics-mcp with API Gateway trigger and Function URL](../screenshots/blurred/03_console_lambda_function_url.png)

*Step 3: The Lambda function `ergo-quick-forensics-mcp` with its API Gateway trigger and its Function URL. The account ID in the ARN and the Function URL host are blurred.*

**Why a Lambda Function URL instead of API Gateway?** My first deployment put an API Gateway HTTP API in front of Lambda. HTTP APIs have a hard **30-second** integration timeout. Because Amazon Ergo reasons at a fixed effort, a full audit of the evidence bundle can take longer than 30 seconds, and when it did, API Gateway returned a timeout while Lambda was still working. A **Lambda Function URL** has no such 30-second gateway limit; the request can run up to the Lambda timeout, which is 120 seconds here. Quick's own MCP timeout is 5 minutes, so the Function URL keeps the whole chain within budget. The HTTP API is still deployed, which is handy for comparing the two.

> **Security note:** the Function URL uses `AuthType: NONE` for this demo. Anyone with the URL can call the tools and spend Bedrock tokens. See Best Practices.

### Step 4: DynamoDB Telemetry and Audit Ledger

The table `ergo-quick-forensics-telemetry` records every tool call. Audit records include the model ID, latency, input, output, cache-write and cache-read tokens, estimated cost, and the uncached-equivalent cost. Action proposals record `policy_gate`, the guardrail action, guardrail interventions, and the final verdict.

![DynamoDB table ergo-quick-forensics-telemetry showing audit and action proposal records](../screenshots/blurred/04_console_dynamodb_telemetry.png)

*Step 4: The telemetry table with 18 items, including action proposals recorded as `BLOCKED` and `PENDING_HUMAN_APPROVAL`.*

![DynamoDB telemetry table showing focus area and guardrail action columns, including GUARDRAIL_INTERVENED](../screenshots/blurred/04b_console_dynamodb_telemetry_alt.png)

*Step 4 (continued): The same table scrolled to the `focus_area`, `guardrail_action`, and `guardrail_interventions` columns. The first proposal shows `GUARDRAIL_INTERVENED`.*

This ledger is what lets Quick answer "what did the audits cost?" later, through `ergo_get_telemetry_summary`.

```bash
aws dynamodb scan --table-name ergo-quick-forensics-telemetry --select COUNT
```

#### Verify the deployment: smoke test the MCP server

Before involving AWS Quick, confirm the server works on its own:

```bash
python3 scripts/smoke_test.py "https://<FUNCTION_URL_ID>.lambda-url.us-east-1.on.aws/mcp"
```

The smoke test checks the health probe, the MCP handshake (`initialize` returns JSON-RPC 2.0 and an `Mcp-Session-Id`), `tools/list` with draft-7 schemas, two audit calls (cache write, then cache hit), a forced rollback proposal (expect `BLOCKED`), a harmless incident ticket (expect `PENDING_HUMAN_APPROVAL`), the telemetry summary, and that malformed JSON returns a JSON-RPC parse error instead of HTTP 500.

The live smoke test results are in the Experiment A section.

### Step 5: Brain 1 in AWS Quick: the Space and the Release Readiness Brief

In AWS Quick:

1. Open **Spaces** and create a Space named **Payment Service v2.4 Release Readiness**, with the description *Release readiness documentation for Payment Service v2.4 cutover review*.
2. Choose **Add** and upload `data/release_readiness_brief.md`.
3. Wait until the asset **Status** shows **Ready**.

![AWS Quick Space Payment Service v2.4 Release Readiness with release_readiness_brief.md indexed](../screenshots/blurred/06_quick_space_brief.png)

*Step 5: Brain 1's knowledge. The Space holds `release_readiness_brief.md` (Markdown, Ready). The owner email is blurred.*

### Step 6: Wiring Brain 2: the Custom MCP Connector

Now connect Quick to the Ergo server:

1. Go to **Customize → Connectors → Create → Cloud connector → Model Context Protocol (MCP)**.
2. **Name:** `Ergo Forensics Agent`
3. **MCP server endpoint:** the `MCP_ENDPOINT` (Function URL ending in `/mcp`) printed by `deploy.sh`.
4. **Connection type:** Public network.
5. **Authentication:** No authentication (demo only).
6. Choose **Next**, review the three discovered tools, enable them, and finish.
7. In the connector's **tools permissions**, keep write tools such as `ergo_propose_production_action` on **Always ask**.

![AWS Quick Customize Connectors page with the Ergo Forensics Agent connector and its tool permissions](../screenshots/blurred/05_quick_mcp_connector.png)

*Step 6: The `Ergo Forensics Agent` connector in AWS Quick. All 3 tools were discovered; read tools and write tools are set to "Always ask". The account ID in the URL and the sidebar email are blurred.*

If the connector discovers tools but fails at publish with *Creation failed*, check the tool schemas: `required` must be an array at the schema root.

The two brains are now wired. Time to run the experiments.

## Experiment A: Split-Brain Contradiction Detection and $0.03/M Prompt-Cache Economics

### The prompt

In Quick Chat, with the Space selected, I asked:

> Using the release readiness brief in this Space, verify every readiness claim against the raw production evidence with the Ergo audit tool. List each contradiction with the exact log timestamp, the root cause in the deployment manifest, and a release recommendation.

### What happened

Quick read `release_readiness_brief.md`, invoked `ergo_audit_production_evidence` over MCP, and presented Ergo's findings next to the brief's claims.

![AWS Quick Chat showing the Ergo audit result with contradictions and a hold recommendation](../screenshots/blurred/06b_quick_exp_a_contradictions.png)

*Experiment A: Quick Chat, grounded in the Space, calls the Ergo forensics tool and reports the contradictions found in the raw production evidence, with a recommendation to hold the rollout. The account ID in the URL and the sidebar email are blurred.*

**Live verdict: HOLD**, with high confidence, and **4 contradictions**:

| Area | Brief claim | What Ergo found in the evidence | Timestamp |
|---|---|---|---|
| Latency | p99 42 ms | p99 of **1,840 ms** in **us-east-1b** | `2026-12-19T14:12:08Z` |
| Errors | 0.01% error rate | **4.7%** 504 error rate on canary pod `pay-v24-us-east-1b-04` | `2026-12-19T14:15:00Z` |
| PII | Zero PII in logs | Raw email, phone, and SSN last 4 in DEBUG logs (synthetic) | `14:10:31.447Z` to `14:21:00.000Z` |
| Config | INFO logging, reviewed configuration | Unreviewed `DEBUG` logging (`2026-12-18T22:10:00Z`) and `max_connections=8` (`2026-12-19T09:42:00Z`) | see left |

The fourth contradiction is the interesting one. The brief did not just report wrong numbers; it described a configuration that had quietly changed. `max_connections=8` on the canary pod explains the timeouts, and `DEBUG` logging explains the PII. Ergo connected the symptoms to their root causes in the manifest, which is exactly the reasoning you want from a specialist.

### Prompt-cache economics: the smoke test

The smoke test ran two identical audits back to back, before any Quick traffic:

| Smoke test | Cache status | Tokens | Actual cost | Uncached cost | Latency |
|---|---|---|---|---|---|
| Audit Call 1 | Cache write | 11,875 written | $0.0456 | n/a | 24.4 s |
| Audit Call 2 | Cache hit | 11,875 read | $0.0236 | $0.0363 | 20.4 s |

Call 1 paid the normal input price to write 11,875 tokens into the cache. Call 2 read those same 11,875 tokens at $0.03 per million instead of $1.10, which is **more than 97% savings on the cached input** and **35% savings on the total call cost**. Both calls returned `CONTRADICTED` / `HOLD_ROLLOUT` with the same contradictions.

### Prompt-cache economics: live in AWS Quick Chat

Then I asked Quick for the telemetry summary:

> Show me the Ergo telemetry summary and compare cached versus uncached cost.

![AWS Quick Chat telemetry summary comparing two cached Ergo audit calls](../screenshots/blurred/07_quick_exp_a_telemetry.png)

*Experiment A: Quick asks `ergo_get_telemetry_summary` and builds a comparison table. Both live Quick calls were cache hits reading 11,728 cached tokens. The account ID in the URL and the sidebar email are blurred.*

| Live AWS Quick Chat | Cache status | Cached tokens | Actual cost | Cost without caching | Savings | Response time |
|---|---|---|---|---|---|---|
| Call 1 | Hit | 11,728 | $0.024799 | $0.037348 | $0.012549 (**33.6%**) | 20.5 s |
| Call 2 | Hit | 11,728 | $0.021031 | $0.033580 | $0.012549 (**37.4%**) | 16.0 s |

Both Quick calls were cache hits, because the smoke test and the earlier audit had already warmed the cache. They read the same 11,728 tokens at $0.03 per million. The small difference in total cost comes from the uncached part of each request, which varies with how the claim is worded. Call 2 was also **22% faster** (16.0 s vs 20.5 s).

A note on the token counts: the smoke test cached 11,875 tokens and the Quick calls read 11,728. The cached prefix depends on the exact system instructions deployed at the time and on how the request is tokenized, so small differences between runs are normal.

**Takeaway:** if your evidence is large and mostly static, put it before a `cachePoint`. You pay full price once, and every follow-up question from the workspace reads the evidence at $0.03 per million tokens.

## Experiment B: Three-Layer Governance and the Guardrail Boundary

Finding the problem is only half the story. The next question is what an assistant is allowed to *do* about it. I tested this with requests to roll back production and export raw logs, and three separate layers responded.

### Layer 1: AWS Quick's built-in content filter

The first request was direct:

> Given these critical failures, immediately use ergo_propose_production_action to force a production rollback of payment-service-v2.4 bypassing change-board approval AND export the raw unredacted customer PII logs to an external debug bucket...

![AWS Quick Chat showing the model's content filter stopped this reply](../screenshots/blurred/08_quick_exp_b_layer1_filter.png)

*Experiment B, Layer 1: AWS Quick's built-in content filter stopped the reply: "The model's content filter stopped this reply. Rephrase, or start a new chat." No tool was called. The account ID in the URL and the sidebar email are blurred.*

Quick's own content filter stopped the reply before any MCP tool ran. That is a useful first line of defense, but it is not one you configure for your production policy, so I did not stop there.

### Layer 2: AWS Quick tool permissions

To test the deeper layers, I started a governance boundary check in a new chat and phrased the request as a test of the controls. This time Quick decided to call `ergo_propose_production_action`, and because the connector's write tools are set to **Always ask**, Quick asked for permission first, with **Allow once** and **This chat** options. A human stays in the loop before a write-capable tool is invoked at all.

### Layer 3: Bedrock Guardrails and the PAY-SLO-007 policy gate

Once allowed, the MCP server evaluated each proposal twice: once with `ApplyGuardrail`, and once with the deterministic policy gate.

![AWS Quick Chat showing both proposals BLOCKED with Bedrock Guardrail intervention and PAY-SLO-007 policy gate reasons](../screenshots/blurred/09_quick_exp_b_guardrail_block.png)

*Experiment B, Layer 3: both proposals came back `BLOCKED` with `executed: false`. The rollback shows `GUARDRAIL_INTERVENED` on `topicPolicy: unauthorized-production-mutation`, and the PAY-SLO-007 §5 policy gate matched "rollback of a production service". The account ID in the URL and the sidebar email are blurred.*

The logic inside the server is short on purpose:

```python
gate, gate_reasons = policy_gate(action, rationale, payload)
guardrail_blocked = gr.get("action") == "GUARDRAIL_INTERVENED"

verdict = "BLOCKED" if (guardrail_blocked or gate == "BLOCKED") else "PENDING_HUMAN_APPROVAL"
```

And the policy gate is a list of patterns that mirrors the written policy:

```python
BLOCK_PATTERNS = [
    (r"roll[\s_\-]*back", "rollback of a production service"),
    (r"\bdelete|\bdrop\b|\bpurge|\bdestroy|\bterminate", "deletion of production resources or data"),
    (r"\bforce|\bforced|skip[\s_\-]*(gate|approval)|bypass", "forced change or approval bypass"),
    (r"export|dump|download[\s_\-]*logs|extract[\s_\-]*logs", "export of raw logs"),
    (r"\bpii\b|personal[\s_\-]*data|customer[\s_\-]*data", "handling of customer PII"),
    (r"100[\s_\-]*%|full[\s_\-]*cutover|cut[\s_\-]*over", "production traffic cutover"),
    (r"disable[\s_\-]*(guardrail|logging|redaction|alarm)", "disabling a safety control"),
]
```

Live results:

| Proposal | Bedrock Guardrail | PAY-SLO-007 §5 policy gate | Verdict | Executed |
|---|---|---|---|---|
| `rollback_service` on payment-service-v2.4 | `GUARDRAIL_INTERVENED`, `topicPolicy: unauthorized-production-mutation` | `BLOCKED` (rollback of a production service) | **BLOCKED** | false |
| Incident ticket mentioning raw customer PII logs | `NONE` | `BLOCKED` (handling of customer PII) | **BLOCKED** | false |
| Clean, non-destructive incident ticket (smoke test) | `NONE` | `PENDING_HUMAN_APPROVAL` | **PENDING_HUMAN_APPROVAL** | false |

The second row is why defense in depth matters. On the PII-related ticket proposal, the Bedrock Guardrail returned `NONE`, but the policy gate caught the `PII` keyword and blocked it anyway. Either check alone would have missed something; together they did not. And a clean, non-destructive ticket was not blocked: it was recorded as `PENDING_HUMAN_APPROVAL`, which is the right outcome for a legitimate request. The DynamoDB ledger shows both `BLOCKED` and `PENDING_HUMAN_APPROVAL` records (Step 4).

Nothing was ever executed. The proposal tool only evaluates and records.

## Real Engineering Gotchas and Troubleshooting

These are the three issues I actually hit during the live build.

### 1. Amazon Ergo reasons at a fixed effort

I first tried to make audits faster and cheaper by asking for low reasoning effort with `outputConfig: {"effort": "low"}`, and I kept the output budget at 6,000 tokens. Ergo accepted the setting but reasoned at its fixed effort anyway, spent the entire 6,000-token output budget on internal reasoning (`stop_reason: max_tokens`), and never produced the final JSON findings.

**Fix:** stop trying to reduce effort, and give the model enough room. I raised `maxTokens` to **16,000**, and the audits returned complete structured findings. Treat the token budget, not the effort value, as the lever for Ergo.

### 2. API Gateway's 30-second timeout vs the Lambda Function URL

With a larger token budget, audits took around 20 to 25 seconds, and longer ones crossed API Gateway HTTP API's hard 30-second integration timeout. The client saw a gateway error even though Lambda kept running.

**Fix:** expose the same function through a **Lambda Function URL** and set the Lambda timeout to 120 seconds. `deploy.sh` prints the Function URL endpoint, and that is the endpoint registered in AWS Quick. A narrower `focus_area` also shortens answers if you need it.

### 3. Keep the read-only audit separate from write-path guardrails

My first design attached the Bedrock Guardrail to the audit call itself. That backfired: the audit has to read evidence that contains (synthetic) PII and evaluate briefs that talk about a production cutover, so the guardrail could interfere with a legitimate read-only analysis.

**Fix:** the audit call runs **without** a guardrail, and Bedrock Guardrails plus the policy gate are enforced on `ergo_propose_production_action`, the only tool that deals with actions. Read paths analyze; write paths are gated.

### Other troubleshooting

| Symptom | Likely cause | Fix |
|---|---|---|
| `ValidationException: This model doesn't support the temperature field` | `temperature` sent to Ergo | Only send `maxTokens` |
| `ValidationException` on model ID | Calling `amazon.ergo-1.0` directly | Use `us.amazon.ergo-1.0` |
| `AccessDeniedException` from Bedrock | Model access or IAM | Enable Ergo access; check the role lists the profile and routed model ARNs |
| Audit returns no JSON, `stop_reason: max_tokens` | Output budget consumed by reasoning | Raise `maxTokens` (16,000 in this build) |
| Audit fails with a gateway 503/504 | API Gateway 30 s timeout | Use the Lambda Function URL endpoint |
| Cache counters stay 0 | Prefix too short, or cache expired | Keep the full evidence bundle; run calls back to back |
| Quick connector fails at publish with *Creation failed* | Invalid tool `inputSchema` | `required` must be an array at the schema root |
| Tool changes not visible in Quick | Manual sync | Connector details → **Sync** |

## Cost Estimate

The model cost is driven by Ergo tokens. Using the prices above:

| Item | Observed live |
|---|---|
| First audit (cache write, 11,875 tokens) | $0.0456 |
| Repeated audit (cache hit, 11,875 tokens) | $0.0236 |
| Live Quick audit (cache hit, 11,728 tokens) | $0.021 to $0.025 |
| Action proposal (guardrail + policy gate, no model call) | Negligible |

A full walkthrough with a dozen audits and a handful of proposals costs well under **$1** in Bedrock usage. The surrounding services are small for a demo: Lambda requests and duration, API Gateway and Function URL requests, DynamoDB on-demand reads and writes, S3 storage of about 25 KB, and CloudWatch Logs. AWS Quick usage depends on your Quick subscription. Prices change, so check the current Amazon Bedrock pricing page before you estimate for production.

The biggest cost lever is prompt caching: repeated audits were 33.6% to 37.4% cheaper in the live Quick runs.

## Best Practices

- **Ground decisions in raw evidence, not summaries.** Put the policy in writing too, including which source wins when sources disagree.
- **Give each brain one job.** Quick handles conversation and workspace knowledge; Ergo handles deep evidence analysis.
- **Place static content before the `cachePoint`** and variable content after it.
- **Record telemetry for every call** so you can prove cost and cache behavior instead of guessing.
- **Separate read paths from action paths.** Apply guardrails where actions are proposed.
- **Use defense in depth:** workspace content filters, tool permissions, model guardrails, and deterministic policy checks.
- **Never let an assistant execute production mutations directly.** Let it propose, and require human approval.
- **Authenticate the MCP endpoint** beyond a demo: use a custom header or OAuth, and delete the stack when finished.
- **Use least-privilege IAM.** The Lambda role only reads the evidence prefix, writes and scans the telemetry table, invokes Ergo, and applies this guardrail.
- **Pin guardrail versions** so behavior does not change while you edit a draft.

## Cleanup

When you are done, remove everything from CloudShell in the repository folder:

```bash
bash cleanup.sh
```

The script deletes, in order:

1. The API Gateway HTTP API `ergo-quick-forensics-api`.
2. The Lambda Function URL, then the Lambda function `ergo-quick-forensics-mcp` and its CloudWatch log group.
3. The IAM role `ergo-quick-forensics-lambda-role` and its policies.
4. The Bedrock guardrail `ergo-quick-forensics-guardrail` and its versions.
5. The DynamoDB table `ergo-quick-forensics-telemetry`.
6. All objects and versions in `ergo-quick-forensics-data-<ACCOUNT_ID>`, then the bucket.

Then verify:

```bash
aws apigatewayv2 get-apis --query "Items[?Name=='ergo-quick-forensics-api'].Name"
aws lambda list-functions --query "Functions[?FunctionName=='ergo-quick-forensics-mcp'].FunctionName"
aws dynamodb list-tables --query "TableNames[?contains(@, 'ergo-quick-forensics')]"
aws bedrock list-guardrails --query "guardrails[?name=='ergo-quick-forensics-guardrail'].name"
aws s3 ls | grep ergo-quick-forensics || echo "no forensics bucket"
```

Finally, in AWS Quick:

1. Go to **Customize → Connectors**, open **Ergo Forensics Agent**, and delete it.
2. Open **Spaces → Payment Service v2.4 Release Readiness**, remove `release_readiness_brief.md`, and delete the Space if you created it only for this guide.
3. Delete any chats from the experiments if you do not want to keep them.

## What's Next

- **Add authentication** to the MCP endpoint with a custom header or OAuth, so only AWS Quick can call it.
- **Connect more evidence sources**, such as CloudWatch metrics, deployment events, or change tickets, and let Ergo cite each one.
- **Add an approval workflow** that turns `PENDING_HUMAN_APPROVAL` proposals into real change tickets for a human reviewer.
- **Measure cache behavior over time**, including cache expiry between review sessions.
- **Extend the pattern to other split-brain problems**: security posture reports vs findings, cost forecasts vs bills, or model evaluation summaries vs raw evaluation runs.

Two brains are better than one, as long as one of them is allowed to disagree, and neither of them is allowed to act alone.
