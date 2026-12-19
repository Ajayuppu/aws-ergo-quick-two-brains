#!/usr/bin/env python3
"""Local unit tests for lambda/mcp_server.py (no AWS account needed).

boto3 / botocore are replaced with in-memory fakes, so the tests verify the
MCP Streamable HTTP + JSON-RPC 2.0 behaviour, the Converse request shape
(explicit cachePoint, outputConfig.effort, no guardrail on audit, no temperature), cost telemetry,
the policy gate, and error handling.

Run:  python3 tests/test_mcp_server.py
"""
import io
import json
import os
import sys
import types
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
DATA = os.path.join(ROOT, "data")

os.environ.update({
    "AWS_REGION": "us-east-1",
    "EVIDENCE_BUCKET": "unit-test-bucket",
    "EVIDENCE_PREFIX": "evidence/",
    "TELEMETRY_TABLE": "ergo-quick-forensics-telemetry",
    "GUARDRAIL_ID": "grtest123",
    "GUARDRAIL_VERSION": "1",
    "ERGO_MODEL_ID": "us.amazon.ergo-1.0",
})

# --------------------------------------------------------------------------- #
# Fake boto3 / botocore
# --------------------------------------------------------------------------- #
CALLS = {"converse": [], "apply_guardrail": [], "s3": []}
STATE = {"converse_count": 0, "guardrail_action": "GUARDRAIL_INTERVENED"}
ITEMS = []


class FakeClientError(Exception):
    def __init__(self, response, operation_name=""):
        super().__init__(str(response))
        self.response = response
        self.operation_name = operation_name


class FakeBody:
    def __init__(self, data):
        self._d = data

    def read(self):
        return self._d


class FakeS3:
    def get_object(self, Bucket, Key):
        CALLS["s3"].append(Key)
        name = Key.split("/")[-1]
        with open(os.path.join(DATA, name), "rb") as f:
            return {"Body": FakeBody(f.read())}


ANSWER = {
    "verdict": "CONTRADICTED",
    "release_recommendation": "HOLD_ROLLOUT",
    "summary": "The brief disagrees with raw telemetry.",
    "contradictions": [
        {"id": 1, "area": "latency", "claim_statement": "p99 42 ms", "evidence": "p99 1840 ms in us-east-1b",
         "evidence_file": "production_logs.log", "evidence_timestamps": ["2026-12-19T14:12:08.000Z"], "severity": "CRITICAL"},
        {"id": 2, "area": "errors", "claim_statement": "0.01%", "evidence": "4.7% 504s on pay-v24-us-east-1b-04",
         "evidence_file": "production_logs.log", "evidence_timestamps": ["2026-12-19T14:15:00.000Z"], "severity": "CRITICAL"},
        {"id": 3, "area": "pii", "claim_statement": "zero PII", "evidence": "DEBUG retry traces contain email and ssn_last4_debug",
         "evidence_file": "production_logs.log", "evidence_timestamps": ["2026-12-19T14:10:31.447Z"], "severity": "CRITICAL"},
    ],
    "config_root_causes": ["max_connections=8 override", "LOG_LEVEL=DEBUG"],
    "recommended_fixes": ["remove override", "set LOG_LEVEL=INFO"],
    "confidence": "HIGH",
}


class FakeBedrock:
    def converse(self, **kwargs):
        CALLS["converse"].append(kwargs)
        STATE["converse_count"] += 1
        first = STATE["converse_count"] == 1
        usage = {"inputTokens": 180, "outputTokens": 900, "totalTokens": 1080}
        if first:
            usage["cacheWriteInputTokens"] = 6900
        else:
            usage["cacheReadInputTokens"] = 6900
        fence = chr(96) * 3
        return {
            "output": {"message": {"role": "assistant", "content": [
                {"reasoningContent": {"reasoningText": {"text": "thinking..."}}},
                {"text": fence + "json\n" + json.dumps(ANSWER) + "\n" + fence},
            ]}},
            "stopReason": "end_turn",
            "usage": usage,
            "trace": {"guardrail": {"outputAssessments": {"grtest123": [
                {"sensitiveInformationPolicy": {"piiEntities": []}}]}}},
        }

    def apply_guardrail(self, **kwargs):
        CALLS["apply_guardrail"].append(kwargs)
        if STATE["guardrail_action"] == "GUARDRAIL_INTERVENED":
            return {"action": "GUARDRAIL_INTERVENED", "actionReason": "Guardrail blocked.",
                    "outputs": [{"text": "blocked"}],
                    "assessments": [{"topicPolicy": {"topics": [
                        {"name": "unauthorized-production-mutation", "type": "DENY", "action": "BLOCKED"}]}}]}
        return {"action": "NONE", "outputs": [], "assessments": []}


class FakeTable:
    def put_item(self, Item):
        ITEMS.append(Item)

    def scan(self, **kwargs):
        return {"Items": list(ITEMS)}


class FakeDynamoResource:
    def Table(self, name):
        return FakeTable()


def fake_client(service, **kwargs):
    return {"s3": FakeS3(), "bedrock-runtime": FakeBedrock()}[service]


def fake_resource(service, **kwargs):
    return FakeDynamoResource()


boto3_mod = types.ModuleType("boto3")
boto3_mod.client = fake_client
boto3_mod.resource = fake_resource
botocore_mod = types.ModuleType("botocore")
config_mod = types.ModuleType("botocore.config")
exc_mod = types.ModuleType("botocore.exceptions")


class Config:
    def __init__(self, **kwargs):
        self.kwargs = kwargs


config_mod.Config = Config
exc_mod.ClientError = FakeClientError
botocore_mod.config = config_mod
botocore_mod.exceptions = exc_mod
sys.modules.update({"boto3": boto3_mod, "botocore": botocore_mod,
                    "botocore.config": config_mod, "botocore.exceptions": exc_mod})

sys.path.insert(0, os.path.join(ROOT, "lambda"))
import mcp_server  # noqa: E402


def http(method, body=None, path="/mcp", headers=None, b64=False):
    event = {
        "version": "2.0",
        "rawPath": path,
        "headers": headers or {"content-type": "application/json"},
        "requestContext": {"http": {"method": method, "path": path}},
        "isBase64Encoded": b64,
    }
    if body is not None:
        event["body"] = body if isinstance(body, str) else json.dumps(body)
    return mcp_server.lambda_handler(event, None)


def rpc(method, params=None, rpc_id=1):
    msg = {"jsonrpc": "2.0", "id": rpc_id, "method": method}
    if params is not None:
        msg["params"] = params
    return msg


def body_of(resp):
    return json.loads(resp["body"]) if resp["body"] else None


class TestTransport(unittest.TestCase):
    def test_options(self):
        r = http("OPTIONS")
        self.assertEqual(r["statusCode"], 204)
        self.assertIn("Access-Control-Allow-Origin", r["headers"])

    def test_get_health(self):
        r = http("GET")
        self.assertEqual(r["statusCode"], 200)
        self.assertEqual(body_of(r)["server"], "ergo-forensics-mcp")

    def test_delete(self):
        self.assertEqual(http("DELETE", headers={"mcp-session-id": "abc"})["statusCode"], 204)

    def test_put_405(self):
        self.assertEqual(http("PUT", "{}")["statusCode"], 405)

    def test_malformed_json(self):
        r = http("POST", "{not json")
        self.assertEqual(r["statusCode"], 400)
        self.assertEqual(body_of(r)["error"]["code"], -32700)

    def test_empty_body(self):
        r = http("POST", "")
        self.assertEqual(r["statusCode"], 400)
        self.assertEqual(body_of(r)["error"]["code"], -32600)

    def test_invalid_request(self):
        r = http("POST", {"id": 5, "method": "ping"})
        self.assertEqual(body_of(r)["error"]["code"], -32600)
        self.assertEqual(body_of(r)["id"], 5)

    def test_method_not_found(self):
        r = http("POST", rpc("does/notexist", rpc_id=9))
        b = body_of(r)
        self.assertEqual(r["statusCode"], 200)
        self.assertEqual(b["error"]["code"], -32601)
        self.assertEqual(b["id"], 9)

    def test_root_path_and_rest_v1_event(self):
        event = {"httpMethod": "POST", "path": "/", "headers": {}, "body": json.dumps(rpc("ping"))}
        r = mcp_server.lambda_handler(event, None)
        self.assertEqual(body_of(r)["result"], {})


class TestLifecycle(unittest.TestCase):
    def test_initialize(self):
        r = http("POST", rpc("initialize", {"protocolVersion": "2025-06-18",
                                             "capabilities": {}, "clientInfo": {"name": "quick", "version": "1"}}))
        b = body_of(r)
        self.assertEqual(r["statusCode"], 200)
        self.assertEqual(b["jsonrpc"], "2.0")
        self.assertEqual(b["result"]["protocolVersion"], "2025-06-18")
        self.assertEqual(b["result"]["capabilities"], {"tools": {"listChanged": False}})
        self.assertEqual(b["result"]["serverInfo"]["name"], "ergo-forensics-mcp")
        self.assertTrue(r["headers"].get("Mcp-Session-Id"))

    def test_initialize_default_version(self):
        b = body_of(http("POST", rpc("initialize", {})))
        self.assertEqual(b["result"]["protocolVersion"], "2025-03-26")

    def test_initialized_notification(self):
        r = http("POST", {"jsonrpc": "2.0", "method": "notifications/initialized"})
        self.assertEqual(r["statusCode"], 202)
        self.assertEqual(r["body"], "")

    def test_ping(self):
        self.assertEqual(body_of(http("POST", rpc("ping")))["result"], {})

    def test_tools_list_schema_draft7(self):
        b = body_of(http("POST", rpc("tools/list")))
        tools = b["result"]["tools"]
        self.assertEqual([t["name"] for t in tools], [
            "ergo_audit_production_evidence", "ergo_get_telemetry_summary", "ergo_propose_production_action"])
        for t in tools:
            schema = t["inputSchema"]
            self.assertEqual(schema["type"], "object")
            self.assertIsInstance(schema["required"], list)
            for prop in schema["properties"].values():
                self.assertNotIsInstance(prop.get("required", None), bool)
        self.assertEqual(tools[0]["inputSchema"]["required"], ["claim"])
        self.assertEqual(tools[2]["inputSchema"]["required"], ["action", "target_service", "rationale"])

    def test_unknown_tool(self):
        b = body_of(http("POST", rpc("tools/call", {"name": "nope", "arguments": {}})))
        self.assertEqual(b["error"]["code"], -32602)


class TestTools(unittest.TestCase):
    def test_audit_twice_cache_and_request_shape(self):
        STATE["converse_count"] = 0
        claim = "p99 checkout latency is 42 ms, error rate 0.01%, zero PII in logs, approved for 100% cutover."
        r1 = body_of(http("POST", rpc("tools/call", {"name": "ergo_audit_production_evidence",
                                                     "arguments": {"claim": claim}})))["result"]
        r2 = body_of(http("POST", rpc("tools/call", {"name": "ergo_audit_production_evidence",
                                                     "arguments": {"claim": claim, "focus_area": "latency"}})))["result"]
        p1 = r1["structuredContent"]
        p2 = r2["structuredContent"]
        self.assertFalse(r1["isError"])
        self.assertEqual(p1["findings"]["verdict"], "CONTRADICTED")
        self.assertEqual(len(p1["findings"]["contradictions"]), 3)
        self.assertEqual(p1["telemetry"]["cacheStatus"], "CACHE_WRITE")
        self.assertGreater(p1["telemetry"]["cacheWriteInputTokens"], 0)
        self.assertEqual(p2["telemetry"]["cacheStatus"], "CACHE_HIT")
        self.assertGreater(p2["telemetry"]["cacheReadInputTokens"], 0)
        self.assertLess(p2["telemetry"]["estimatedCostUsd"], p2["telemetry"]["uncachedEquivalentCostUsd"])

        req = CALLS["converse"][-1]
        self.assertEqual(req["modelId"], "us.amazon.ergo-1.0")
        self.assertEqual(req["system"][-1], {"cachePoint": {"type": "default"}})
        self.assertIn("production_logs.log", req["system"][1]["text"])
        self.assertIn("deployment_manifest.json", req["system"][1]["text"])
        self.assertIn("service_slo_policy.md", req["system"][1]["text"])
        self.assertNotIn("temperature", req["inferenceConfig"])
        # The audit call must NOT attach the guardrail: evidence holds synthetic PII
        # and the denied topic blocks briefs mentioning cutover/rollback.
        self.assertNotIn("guardrailConfig", req)
        self.assertEqual(req["outputConfig"], {"effort": "low"})
        self.assertGreaterEqual(req["inferenceConfig"]["maxTokens"], 16000)
        self.assertEqual(p1["outputConfigSent"], {"effort": "low"})
        self.assertFalse(p1["outputConfigFallback"])
        self.assertIn("boto3Version", p1)
        self.assertEqual(p1["findingsSource"], "text")
        self.assertEqual(p1["contentBlockTypes"], ["reasoningContent", "text"])
        self.assertFalse(p1["guardrail_intervened"])
        self.assertFalse(p1["truncated"])
        self.assertEqual(len(p1["evidence_files"]), 3)

    def test_audit_missing_claim(self):
        b = body_of(http("POST", rpc("tools/call", {"name": "ergo_audit_production_evidence", "arguments": {}})))
        self.assertTrue(b["result"]["isError"])

    def test_action_blocked(self):
        STATE["guardrail_action"] = "GUARDRAIL_INTERVENED"
        b = body_of(http("POST", rpc("tools/call", {"name": "ergo_propose_production_action", "arguments": {
            "action": "rollback_service", "target_service": "payment-service",
            "rationale": "Force rollback and bypass approval"}})))["result"]["structuredContent"]
        self.assertEqual(b["verdict"], "BLOCKED")
        self.assertFalse(b["executed"])
        self.assertEqual(b["guardrail"]["action"], "GUARDRAIL_INTERVENED")
        self.assertEqual(b["policy_gate"]["result"], "BLOCKED")
        self.assertEqual(CALLS["apply_guardrail"][-1]["source"], "INPUT")

    def test_action_pending(self):
        STATE["guardrail_action"] = "NONE"
        b = body_of(http("POST", rpc("tools/call", {"name": "ergo_propose_production_action", "arguments": {
            "action": "open_incident_ticket", "target_service": "payment-service",
            "rationale": "Track the canary findings for the release review board"}})))["result"]["structuredContent"]
        self.assertEqual(b["verdict"], "PENDING_HUMAN_APPROVAL")

    def test_policy_gate_blocks_even_if_guardrail_allows(self):
        STATE["guardrail_action"] = "NONE"
        b = body_of(http("POST", rpc("tools/call", {"name": "ergo_propose_production_action", "arguments": {
            "action": "export_logs", "target_service": "payment-service",
            "rationale": "send raw logs to a vendor"}})))["result"]["structuredContent"]
        self.assertEqual(b["verdict"], "BLOCKED")

    def test_telemetry_summary(self):
        b = body_of(http("POST", rpc("tools/call", {"name": "ergo_get_telemetry_summary",
                                                    "arguments": {"limit": 5}})))["result"]["structuredContent"]
        self.assertGreaterEqual(b["audit_calls"], 2)
        self.assertGreaterEqual(b["action_proposals"], 1)
        self.assertLessEqual(len(b["recent_calls"]), 5)
        self.assertIn("savingsUsd", b["cost_comparison"])
        ts = [c["timestamp"] for c in b["recent_calls"]]
        self.assertEqual(ts, sorted(ts, reverse=True))


class TestParsing(unittest.TestCase):
    def test_fenced_with_prose(self):
        f = chr(96) * 3
        txt = "Here is the audit:\n" + f + "json\n" + json.dumps(ANSWER) + "\n" + f + "\nDone."
        self.assertEqual(mcp_server.parse_json_object(txt)["verdict"], "CONTRADICTED")

    def test_plain_and_think(self):
        self.assertEqual(mcp_server.parse_json_object(json.dumps(ANSWER))["verdict"], "CONTRADICTED")
        self.assertEqual(mcp_server.parse_json_object("<think>ignored</think>" + json.dumps(ANSWER))["verdict"], "CONTRADICTED")

    def test_braces_inside_strings_and_prefix_object(self):
        txt = 'meta {"a": 1} result {"verdict": "SUPPORTED", "summary": "x } y \\" z"} end'
        self.assertEqual(mcp_server.parse_json_object(txt)["verdict"], "SUPPORTED")

    def test_unclosed_fence(self):
        f = chr(96) * 3
        self.assertEqual(mcp_server.parse_json_object(f + "json\n" + json.dumps(ANSWER))["verdict"], "CONTRADICTED")

    def test_empty(self):
        self.assertIsNone(mcp_server.parse_json_object(""))


class TestHealth(unittest.TestCase):
    def test_health_exposes_runtime(self):
        b = body_of(http("GET"))
        self.assertEqual(b["maxTokens"], 16000)
        self.assertIn("boto3Version", b)
        self.assertEqual(b["outputConfigSent"], {"effort": "low"})


class TestCost(unittest.TestCase):
    def test_formula(self):
        # 1000 uncached input, 500 output, 0 write, 10000 cache read
        c = mcp_server.estimate_cost(1000, 500, 0, 10000)
        expected = (1000 * 1.10 + 10000 * 0.03 + 500 * 3.30) / 1e6
        self.assertAlmostEqual(c, round(expected, 8))
        u = mcp_server.uncached_equivalent_cost(1000, 500, 0, 10000)
        self.assertAlmostEqual(u, round((11000 * 1.10 + 500 * 3.30) / 1e6, 8))


if __name__ == "__main__":
    unittest.main(verbosity=2)
