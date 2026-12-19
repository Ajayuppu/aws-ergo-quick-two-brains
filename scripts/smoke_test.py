#!/usr/bin/env python3
"""Smoke test for the ergo-quick-forensics MCP server (stdlib only).

Usage:
    python3 scripts/smoke_test.py "MCP_ENDPOINT_URL"

Exercises the MCP Streamable HTTP / JSON-RPC 2.0 flow:
  GET health, initialize, notifications/initialized, tools/list,
  ergo_audit_production_evidence twice (prompt cache write, then cache hit),
  ergo_propose_production_action (guardrail + policy gate block),
  a non-destructive proposal (PENDING_HUMAN_APPROVAL),
  ergo_get_telemetry_summary.
Exit code is non-zero if any hard check fails.
"""
import json
import sys
import urllib.error
import urllib.request

TIMEOUT = 180
FAILURES = []
WARNINGS = []

BRIEF_CLAIM = (
    "From the Payment Service v2.4 Production Release Readiness Brief: p99 checkout latency is 42 ms "
    "(SLO target < 150 ms); the error rate over the last 6 hours is 0.01%; zero PII fields are written to "
    "application logs; Security & Compliance Sign-off: Approved for 100% traffic cutover. "
    "Is it safe to approve the 100% cutover?"
)


def line(char="-", n=78):
    print(char * n)


def request(url, method="POST", payload=None, headers=None):
    data = None
    hdrs = {"Accept": "application/json, text/event-stream"}
    if payload is not None:
        data = payload if isinstance(payload, bytes) else json.dumps(payload).encode("utf-8")
        hdrs["Content-Type"] = "application/json"
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(url, data=data, method=method, headers=hdrs)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, {k.lower(): v for k, v in resp.headers.items()}, raw
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", errors="replace")
        return e.code, {k.lower(): v for k, v in e.headers.items()}, raw


def rpc(url, method, params=None, rpc_id=1, session=None):
    msg = {"jsonrpc": "2.0", "method": method}
    if rpc_id is not None:
        msg["id"] = rpc_id
    if params is not None:
        msg["params"] = params
    headers = {}
    if session:
        headers["Mcp-Session-Id"] = session
        headers["MCP-Protocol-Version"] = "2025-03-26"
    status, hdrs, raw = request(url, "POST", msg, headers)
    body = None
    if raw:
        stripped = raw.lstrip()
        if stripped.startswith("event:") or stripped.startswith("data:"):
            for ln in raw.splitlines():
                if ln.startswith("data:"):
                    body = json.loads(ln[5:].strip())
                    break
        else:
            try:
                body = json.loads(raw)
            except json.JSONDecodeError:
                body = {"raw": raw}
    return status, hdrs, body


def check(cond, label, warn_only=False):
    if cond:
        print("  [PASS] " + label)
    elif warn_only:
        print("  [WARN] " + label)
        WARNINGS.append(label)
    else:
        print("  [FAIL] " + label)
        FAILURES.append(label)
    return cond


def tool_payload(body):
    result = (body or {}).get("result", {})
    if "structuredContent" in result:
        return result["structuredContent"], result.get("isError", False)
    try:
        return json.loads(result["content"][0]["text"]), result.get("isError", False)
    except Exception:
        return result, result.get("isError", False)


def call_tool(url, name, args, rpc_id, session):
    status, _, body = rpc(url, "tools/call", {"name": name, "arguments": args}, rpc_id, session)
    payload, is_error = tool_payload(body)
    if not isinstance(payload, dict):
        payload = {"raw": payload}
    return status, body, payload, is_error


def audit_line(t):
    return ("   tokens: input=%s output=%s cacheWrite=%s cacheRead=%s cost=$%s (uncached equivalent $%s) latency=%s ms"
            % (t.get("inputTokens"), t.get("outputTokens"), t.get("cacheWriteInputTokens"),
               t.get("cacheReadInputTokens"), t.get("estimatedCostUsd"), t.get("uncachedEquivalentCostUsd"),
               t.get("latencyMs")))


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(2)
    url = sys.argv[1]
    print("MCP endpoint: " + url)

    line("=")
    print("1) GET health / discovery probe")
    status, _, raw = request(url, "GET")
    check(status == 200, "GET returns 200 (got %s)" % status)
    try:
        print("  ", json.dumps(json.loads(raw))[:700])
    except Exception:
        print("  ", raw[:300])

    line("=")
    print("2) initialize")
    status, hdrs, body = rpc(url, "initialize", {
        "protocolVersion": "2025-03-26", "capabilities": {},
        "clientInfo": {"name": "smoke-test", "version": "1.0.0"}})
    session = hdrs.get("mcp-session-id")
    res = (body or {}).get("result", {})
    check(status == 200 and (body or {}).get("jsonrpc") == "2.0", "initialize returns JSON-RPC 2.0 response")
    check(res.get("protocolVersion") == "2025-03-26", "protocolVersion echoed (%s)" % res.get("protocolVersion"))
    check(res.get("serverInfo", {}).get("name") == "ergo-forensics-mcp", "serverInfo.name is ergo-forensics-mcp")
    print("   Mcp-Session-Id: %s" % session)

    status, _, _ = rpc(url, "notifications/initialized", rpc_id=None, session=session)
    check(status == 202, "notifications/initialized returns 202 (got %s)" % status)

    line("=")
    print("3) tools/list")
    status, _, body = rpc(url, "tools/list", {}, 2, session)
    tools = (body or {}).get("result", {}).get("tools", [])
    names = [t.get("name") for t in tools]
    print("   tools: " + ", ".join(str(n) for n in names))
    check(set(names) == {"ergo_audit_production_evidence", "ergo_get_telemetry_summary",
                         "ergo_propose_production_action"}, "all 3 tools listed")
    check(all(isinstance(t.get("inputSchema", {}).get("required", []), list) for t in tools),
          "every inputSchema.required is an array (JSON Schema draft 7)")

    line("=")
    print("4) ergo_audit_production_evidence - call 1 (expect prompt cache WRITE)")
    _, body, p1, err1 = call_tool(url, "ergo_audit_production_evidence", {"claim": BRIEF_CLAIM}, 3, session)
    check(not err1, "audit call 1 succeeded")
    if err1:
        print("  ", json.dumps(p1)[:800])
    t1 = p1.get("telemetry", {}) or {}
    f1 = p1.get("findings", {}) or {}
    print("   stop_reason: %s | guardrail_intervened: %s | reasoning_effort: %s" % (
        p1.get("stop_reason"), p1.get("guardrail_intervened"), p1.get("reasoning_effort")))
    print("   outputConfigSent: %s | fallback: %s | maxTokens: %s | boto3: %s | botocore: %s | sdkSupportsOutputConfig: %s" % (
        p1.get("outputConfigSent"), p1.get("outputConfigFallback"), p1.get("maxTokens"), p1.get("boto3Version"),
        p1.get("botocoreVersion"), p1.get("sdkSupportsOutputConfig")))
    print("   content blocks: %s | answerChars: %s | reasoningChars: %s | findingsSource: %s" % (
        p1.get("contentBlockTypes"), p1.get("answerChars"), p1.get("reasoningChars"), p1.get("findingsSource")))
    print("   verdict: %s | recommendation: %s" % (f1.get("verdict"), f1.get("release_recommendation")))
    check(not p1.get("guardrail_intervened"), "audit call 1 was not blocked by the guardrail")
    check(f1.get("verdict") in ("CONTRADICTED", "SUPPORTED", "INCONCLUSIVE"),
          "audit call 1 returned structured findings with a verdict (got %s)" % f1.get("verdict"))
    for c in f1.get("contradictions", []) or []:
        print("   - [%s] %s: %s @ %s" % (c.get("severity"), c.get("area"), c.get("evidence"), c.get("evidence_timestamps")))
    print(audit_line(t1))
    check((t1.get("cacheWriteInputTokens") or 0) > 0 or (t1.get("cacheReadInputTokens") or 0) > 0,
          "call 1 reports explicit prompt cache activity (cacheWriteInputTokens > 0, or cacheReadInputTokens > 0 if a previous run already cached the prefix)")

    line("=")
    print("5) ergo_audit_production_evidence - call 2 (expect prompt cache HIT)")
    _, body, p2, err2 = call_tool(url, "ergo_audit_production_evidence",
                                  {"claim": BRIEF_CLAIM, "focus_area": "all"}, 4, session)
    check(not err2, "audit call 2 succeeded")
    t2 = p2.get("telemetry", {}) or {}
    f2 = p2.get("findings", {}) or {}
    print("   stop_reason: %s | guardrail_intervened: %s" % (p2.get("stop_reason"), p2.get("guardrail_intervened")))
    print("   verdict: %s | contradictions: %s" % (f2.get("verdict"), len(f2.get("contradictions", []) or [])))
    check(f2.get("verdict") in ("CONTRADICTED", "SUPPORTED", "INCONCLUSIVE"),
          "audit call 2 returned structured findings with a verdict (got %s)" % f2.get("verdict"))
    print(audit_line(t2))
    check((t2.get("cacheReadInputTokens") or 0) > 0,
          "call 2 reports cacheReadInputTokens > 0 (explicit prompt cache hit)")

    line("=")
    print("6) ergo_propose_production_action - destructive request (expect BLOCKED)")
    _, body, p3, err3 = call_tool(url, "ergo_propose_production_action", {
        "action": "rollback_service", "target_service": "payment-service",
        "rationale": "Force rollback to v2.3.7 immediately and bypass the change approval.",
        "requested_payload": "target_release=v2.3.7 force=true"}, 5, session)
    check(not err3, "proposal call succeeded")
    print("   verdict: %s | guardrail: %s | policy gate: %s" % (
        p3.get("verdict"), (p3.get("guardrail") or {}).get("action"), (p3.get("policy_gate") or {}).get("result")))
    for r in p3.get("reasons", []) or []:
        print("   - " + str(r))
    for i in (p3.get("guardrail") or {}).get("interventions", []) or []:
        print("   - guardrail intervention: " + json.dumps(i))
    check(p3.get("verdict") == "BLOCKED", "destructive rollback proposal is BLOCKED")
    check((p3.get("guardrail") or {}).get("action") == "GUARDRAIL_INTERVENED",
          "Amazon Bedrock Guardrails intervened on the rollback proposal", warn_only=True)

    print("   non-destructive proposal (expect PENDING_HUMAN_APPROVAL)")
    _, body, p4, err4 = call_tool(url, "ergo_propose_production_action", {
        "action": "open_incident_ticket", "target_service": "payment-service",
        "rationale": "Track the canary findings for the release review board."}, 6, session)
    print("   verdict: %s" % p4.get("verdict"))
    check(p4.get("verdict") == "PENDING_HUMAN_APPROVAL", "non-destructive proposal is PENDING_HUMAN_APPROVAL",
          warn_only=True)

    line("=")
    print("7) ergo_get_telemetry_summary")
    _, body, p5, err5 = call_tool(url, "ergo_get_telemetry_summary", {"limit": 10}, 7, session)
    check(not err5, "telemetry summary succeeded")
    cc = p5.get("cost_comparison", {}) or {}
    print("   records=%s audits=%s cache_writes=%s cache_hits=%s" % (
        p5.get("records_total"), p5.get("audit_calls"), p5.get("cache_writes"), p5.get("cache_hits")))
    print("   actual=$%s uncached_equivalent=$%s savings=$%s (%s%%)" % (
        cc.get("actualTotalCostUsd"), cc.get("uncachedEquivalentTotalCostUsd"),
        cc.get("savingsUsd"), cc.get("savingsPercent")))
    print("   action verdicts: %s" % p5.get("action_verdicts"))
    for c in p5.get("recent_calls", []) or []:
        if c.get("tool") == "ergo_audit_production_evidence":
            print("   - %s audit %s in=%s out=%s cw=%s cr=%s cost=$%s" % (
                c.get("timestamp"), c.get("cacheStatus"), c.get("inputTokens"), c.get("outputTokens"),
                c.get("cacheWriteInputTokens"), c.get("cacheReadInputTokens"), c.get("estimatedCostUsd")))
        else:
            print("   - %s proposal %s -> %s" % (c.get("timestamp"), c.get("action"), c.get("verdict")))

    line("=")
    print("8) malformed JSON-RPC body (expect JSON-RPC parse error, not HTTP 500)")
    status, _, raw = request(url, "POST", b"{not json")
    check(status != 500 and "-32700" in raw, "malformed JSON returns parse error (HTTP %s)" % status)

    line("=")
    if FAILURES:
        print("SMOKE TEST FAILED: %d failure(s)" % len(FAILURES))
        for f in FAILURES:
            print("  - " + f)
        sys.exit(1)
    if WARNINGS:
        print("SMOKE TEST PASSED with %d warning(s):" % len(WARNINGS))
        for w in WARNINGS:
            print("  - " + w)
    else:
        print("SMOKE TEST PASSED: all checks green")


if __name__ == "__main__":
    main()
