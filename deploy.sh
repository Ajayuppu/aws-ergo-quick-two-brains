#!/usr/bin/env bash
# -----------------------------------------------------------------------------
# deploy.sh - Two Brains in One Workspace (Amazon Ergo + AWS Quick)
#
# Run in AWS CloudShell (us-east-1) with root-account credentials:
#     bash deploy.sh
#
# Creates (idempotently):
#   1. S3 bucket         ergo-quick-forensics-data-<ACCOUNT_ID>  (+ evidence upload)
#   2. DynamoDB table    ergo-quick-forensics-telemetry
#   3. Bedrock Guardrail ergo-quick-forensics-guardrail (+ numbered version)
#   4. IAM role          ergo-quick-forensics-lambda-role (Lambda execution only)
#   5. Lambda function   ergo-quick-forensics-mcp (python3.12)
#   6. API Gateway HTTP API ergo-quick-forensics-api (ANY /mcp, ANY /{proxy+})
#   6b. Lambda function URL (auth NONE) - recommended MCP endpoint, no 30 s limit
#   7. Smoke test of the live MCP endpoint
#
# No IAM users and no long-term access keys are created.
# -----------------------------------------------------------------------------
set -euo pipefail

REGION="us-east-1"
export AWS_DEFAULT_REGION="${REGION}"
export AWS_PAGER=""

PREFIX="ergo-quick-forensics"
TABLE_NAME="${PREFIX}-telemetry"
GUARDRAIL_NAME="${PREFIX}-guardrail"
ROLE_NAME="${PREFIX}-lambda-role"
FUNCTION_NAME="${PREFIX}-mcp"
API_NAME="${PREFIX}-api"
EVIDENCE_PREFIX="evidence/"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "${SCRIPT_DIR}"

log()  { printf '\n\033[1;34m==> %s\033[0m\n' "$*"; }
info() { printf '    %s\n' "$*"; }
die()  { printf '\n\033[1;31mERROR: %s\033[0m\n' "$*" >&2; exit 1; }

for cmd in aws python3 zip; do
  command -v "${cmd}" >/dev/null 2>&1 || die "'${cmd}' is required but not installed."
done

ACCOUNT_ID="$(aws sts get-caller-identity --query Account --output text)"
BUCKET_NAME="${PREFIX}-data-${ACCOUNT_ID}"

log "Deploying ${PREFIX} in ${REGION} (account ending ...${ACCOUNT_ID: -4})"

# -----------------------------------------------------------------------------
# 1. S3 evidence bucket
# -----------------------------------------------------------------------------
log "1/7 S3 bucket ${BUCKET_NAME}"
if aws s3api head-bucket --bucket "${BUCKET_NAME}" >/dev/null 2>&1; then
  info "Bucket already exists."
else
  aws s3api create-bucket --bucket "${BUCKET_NAME}" --region "${REGION}" >/dev/null
  info "Bucket created."
fi
aws s3api put-public-access-block --bucket "${BUCKET_NAME}" \
  --public-access-block-configuration BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,RestrictPublicBuckets=true
aws s3api put-bucket-encryption --bucket "${BUCKET_NAME}" \
  --server-side-encryption-configuration '{"Rules":[{"ApplyServerSideEncryptionByDefault":{"SSEAlgorithm":"AES256"}}]}'
aws s3api put-bucket-ownership-controls --bucket "${BUCKET_NAME}" \
  --ownership-controls 'Rules=[{ObjectOwnership=BucketOwnerEnforced}]' >/dev/null || true

for f in production_logs.log deployment_manifest.json service_slo_policy.md; do
  aws s3 cp "data/${f}" "s3://${BUCKET_NAME}/${EVIDENCE_PREFIX}${f}" --only-show-errors
  info "Uploaded ${EVIDENCE_PREFIX}${f}"
done
aws s3 ls "s3://${BUCKET_NAME}/${EVIDENCE_PREFIX}"

# -----------------------------------------------------------------------------
# 2. DynamoDB telemetry table
# -----------------------------------------------------------------------------
log "2/7 DynamoDB table ${TABLE_NAME}"
if aws dynamodb describe-table --table-name "${TABLE_NAME}" >/dev/null 2>&1; then
  info "Table already exists."
else
  aws dynamodb create-table \
    --table-name "${TABLE_NAME}" \
    --attribute-definitions AttributeName=call_id,AttributeType=S \
    --key-schema AttributeName=call_id,KeyType=HASH \
    --billing-mode PAY_PER_REQUEST >/dev/null
  info "Table creation started."
fi
aws dynamodb wait table-exists --table-name "${TABLE_NAME}"
info "Table ACTIVE."

# -----------------------------------------------------------------------------
# 3. Bedrock Guardrail
# -----------------------------------------------------------------------------
log "3/7 Bedrock Guardrail ${GUARDRAIL_NAME}"
GUARDRAIL_OUT="$(python3 scripts/setup_guardrail.py --name "${GUARDRAIL_NAME}" --region "${REGION}")"
GUARDRAIL_ID="$(printf '%s\n' "${GUARDRAIL_OUT}" | awk -F= '/^GUARDRAIL_ID=/{print $2}')"
GUARDRAIL_VERSION="$(printf '%s\n' "${GUARDRAIL_OUT}" | awk -F= '/^GUARDRAIL_VERSION=/{print $2}')"
[[ -n "${GUARDRAIL_ID}" && -n "${GUARDRAIL_VERSION}" ]] || die "Guardrail setup did not return an ID/version."
info "Guardrail ID: ${GUARDRAIL_ID}  version: ${GUARDRAIL_VERSION}"

# -----------------------------------------------------------------------------
# 4. IAM execution role for Lambda (least privilege; no users, no keys)
# -----------------------------------------------------------------------------
log "4/7 IAM role ${ROLE_NAME}"
TRUST_POLICY='{"Version":"2012-10-17","Statement":[{"Effect":"Allow","Principal":{"Service":"lambda.amazonaws.com"},"Action":"sts:AssumeRole"}]}'
if aws iam get-role --role-name "${ROLE_NAME}" >/dev/null 2>&1; then
  info "Role already exists."
else
  aws iam create-role --role-name "${ROLE_NAME}" \
    --assume-role-policy-document "${TRUST_POLICY}" \
    --description "Execution role for the Ergo forensics MCP Lambda" >/dev/null
  info "Role created."
fi
aws iam attach-role-policy --role-name "${ROLE_NAME}" \
  --policy-arn arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole

INLINE_POLICY="$(cat <<JSON
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "ReadEvidenceFromS3",
      "Effect": "Allow",
      "Action": ["s3:GetObject"],
      "Resource": "arn:aws:s3:::${BUCKET_NAME}/${EVIDENCE_PREFIX}*"
    },
    {
      "Sid": "ListEvidenceBucket",
      "Effect": "Allow",
      "Action": ["s3:ListBucket"],
      "Resource": "arn:aws:s3:::${BUCKET_NAME}"
    },
    {
      "Sid": "WriteAndReadTelemetry",
      "Effect": "Allow",
      "Action": ["dynamodb:PutItem", "dynamodb:Scan", "dynamodb:GetItem"],
      "Resource": "arn:aws:dynamodb:${REGION}:${ACCOUNT_ID}:table/${TABLE_NAME}"
    },
    {
      "Sid": "InvokeErgoThroughUsProfile",
      "Effect": "Allow",
      "Action": ["bedrock:InvokeModel"],
      "Resource": [
        "arn:aws:bedrock:${REGION}:${ACCOUNT_ID}:inference-profile/us.amazon.ergo-1.0",
        "arn:aws:bedrock:us-east-1::foundation-model/amazon.ergo-1.0",
        "arn:aws:bedrock:us-east-2::foundation-model/amazon.ergo-1.0",
        "arn:aws:bedrock:us-west-1::foundation-model/amazon.ergo-1.0",
        "arn:aws:bedrock:us-west-2::foundation-model/amazon.ergo-1.0"
      ]
    },
    {
      "Sid": "ApplyForensicsGuardrail",
      "Effect": "Allow",
      "Action": ["bedrock:ApplyGuardrail"],
      "Resource": "arn:aws:bedrock:${REGION}:${ACCOUNT_ID}:guardrail/${GUARDRAIL_ID}"
    }
  ]
}
JSON
)"
aws iam put-role-policy --role-name "${ROLE_NAME}" \
  --policy-name "${PREFIX}-lambda-policy" \
  --policy-document "${INLINE_POLICY}"
ROLE_ARN="$(aws iam get-role --role-name "${ROLE_NAME}" --query Role.Arn --output text)"
info "Role ready."

# -----------------------------------------------------------------------------
# 5. Lambda function
# -----------------------------------------------------------------------------
log "5/7 Lambda function ${FUNCTION_NAME}"
rm -f lambda_package.zip
( cd lambda && zip -q -X ../lambda_package.zip mcp_server.py )
info "Packaged lambda/mcp_server.py -> lambda_package.zip"

ENV_VARS="Variables={EVIDENCE_BUCKET=${BUCKET_NAME},EVIDENCE_PREFIX=${EVIDENCE_PREFIX},TELEMETRY_TABLE=${TABLE_NAME},GUARDRAIL_ID=${GUARDRAIL_ID},GUARDRAIL_VERSION=${GUARDRAIL_VERSION},ERGO_MODEL_ID=us.amazon.ergo-1.0}"

if aws lambda get-function --function-name "${FUNCTION_NAME}" >/dev/null 2>&1; then
  info "Function exists; updating code and configuration."
  aws lambda update-function-code --function-name "${FUNCTION_NAME}" \
    --zip-file fileb://lambda_package.zip >/dev/null
  aws lambda wait function-updated-v2 --function-name "${FUNCTION_NAME}"
  aws lambda update-function-configuration --function-name "${FUNCTION_NAME}" \
    --runtime python3.12 --handler mcp_server.lambda_handler --role "${ROLE_ARN}" \
    --timeout 120 --memory-size 512 --environment "${ENV_VARS}" >/dev/null
  aws lambda wait function-updated-v2 --function-name "${FUNCTION_NAME}"
else
  info "Creating function (retrying while the new IAM role propagates)."
  created=0
  for attempt in 1 2 3 4 5 6 7 8; do
    if aws lambda create-function --function-name "${FUNCTION_NAME}" \
        --runtime python3.12 --handler mcp_server.lambda_handler --role "${ROLE_ARN}" \
        --timeout 120 --memory-size 512 --environment "${ENV_VARS}" \
        --zip-file fileb://lambda_package.zip >/dev/null 2>/tmp/lambda_create_err.txt; then
      created=1
      break
    fi
    if grep -q "cannot be assumed" /tmp/lambda_create_err.txt && [[ "${attempt}" -lt 8 ]]; then
      sleep 10
    else
      cat /tmp/lambda_create_err.txt >&2
      die "Lambda creation failed."
    fi
  done
  [[ "${created}" -eq 1 ]] || die "Lambda creation failed after retries."
fi
aws lambda wait function-active-v2 --function-name "${FUNCTION_NAME}"
FUNCTION_ARN="$(aws lambda get-function --function-name "${FUNCTION_NAME}" --query Configuration.FunctionArn --output text)"
info "Lambda ACTIVE."

# -----------------------------------------------------------------------------
# 6. API Gateway HTTP API
# -----------------------------------------------------------------------------
log "6/7 API Gateway HTTP API ${API_NAME}"
API_ID="$(aws apigatewayv2 get-apis --query "Items[?Name=='${API_NAME}'].ApiId | [0]" --output text)"
if [[ -z "${API_ID}" || "${API_ID}" == "None" ]]; then
  API_ID="$(aws apigatewayv2 create-api --name "${API_NAME}" --protocol-type HTTP \
    --description "Streamable HTTP MCP endpoint for the Ergo forensics server" \
    --query ApiId --output text)"
  info "HTTP API created."
else
  info "HTTP API already exists."
fi

INTEGRATION_ID="$(aws apigatewayv2 get-integrations --api-id "${API_ID}" \
  --query "Items[?IntegrationUri=='${FUNCTION_ARN}'].IntegrationId | [0]" --output text)"
if [[ -z "${INTEGRATION_ID}" || "${INTEGRATION_ID}" == "None" ]]; then
  INTEGRATION_ID="$(aws apigatewayv2 create-integration --api-id "${API_ID}" \
    --integration-type AWS_PROXY --integration-uri "${FUNCTION_ARN}" \
    --payload-format-version 2.0 --timeout-in-millis 30000 \
    --query IntegrationId --output text)"
  info "Lambda integration created."
fi

for ROUTE_KEY in "ANY /mcp" 'ANY /{proxy+}'; do
  EXISTING="$(aws apigatewayv2 get-routes --api-id "${API_ID}" \
    --query "Items[?RouteKey=='${ROUTE_KEY}'].RouteId | [0]" --output text)"
  if [[ -z "${EXISTING}" || "${EXISTING}" == "None" ]]; then
    aws apigatewayv2 create-route --api-id "${API_ID}" --route-key "${ROUTE_KEY}" \
      --target "integrations/${INTEGRATION_ID}" >/dev/null
    info "Route created: ${ROUTE_KEY}"
  else
    aws apigatewayv2 update-route --api-id "${API_ID}" --route-id "${EXISTING}" \
      --target "integrations/${INTEGRATION_ID}" >/dev/null
    info "Route exists: ${ROUTE_KEY}"
  fi
done

if ! aws apigatewayv2 get-stage --api-id "${API_ID}" --stage-name '$default' >/dev/null 2>&1; then
  aws apigatewayv2 create-stage --api-id "${API_ID}" --stage-name '$default' --auto-deploy >/dev/null
  info "Stage \$default created."
fi

if aws lambda add-permission --function-name "${FUNCTION_NAME}" \
  --statement-id "${PREFIX}-apigw-invoke" \
  --action lambda:InvokeFunction --principal apigateway.amazonaws.com \
  --source-arn "arn:aws:execute-api:${REGION}:${ACCOUNT_ID}:${API_ID}/*" >/dev/null 2>&1; then
  info "Invoke permission granted to API Gateway."
else
  info "Invoke permission already present."
fi

MCP_ENDPOINT="https://${API_ID}.execute-api.${REGION}.amazonaws.com/mcp"

# -----------------------------------------------------------------------------
# 6b. Lambda function URL (no 30 s API Gateway HTTP API integration limit)
# -----------------------------------------------------------------------------
# Amazon Ergo always reasons, and a full evidence audit can generate more output
# tokens than fit in API Gateway's 30 s maximum integration timeout. A Lambda
# function URL has no such limit (bounded only by the 120 s function timeout),
# uses the same payload format 2.0, and is public HTTPS, so it works as the
# Streamable HTTP MCP endpoint for AWS Quick.
log "6b/7 Lambda function URL ${FUNCTION_NAME}"
if aws lambda get-function-url-config --function-name "${FUNCTION_NAME}" >/dev/null 2>&1; then
  aws lambda update-function-url-config --function-name "${FUNCTION_NAME}" --auth-type NONE >/dev/null
  info "Function URL already exists."
else
  aws lambda create-function-url-config --function-name "${FUNCTION_NAME}" --auth-type NONE >/dev/null
  info "Function URL created."
fi
aws lambda add-permission --function-name "${FUNCTION_NAME}" \
  --statement-id "${PREFIX}-furl-public" \
  --action lambda:InvokeFunctionUrl --principal "*" \
  --function-url-auth-type NONE >/dev/null 2>&1 || info "Function URL invoke permission already present."
# Since October 2025 new function URLs also require lambda:InvokeFunction for public access.
aws lambda add-permission --function-name "${FUNCTION_NAME}" \
  --statement-id "${PREFIX}-furl-public-invoke" \
  --action lambda:InvokeFunction --principal "*" \
  --invoked-via-function-url >/dev/null 2>&1 \
|| aws lambda add-permission --function-name "${FUNCTION_NAME}" \
  --statement-id "${PREFIX}-furl-public-invoke" \
  --action lambda:InvokeFunction --principal "*" >/dev/null 2>&1 \
|| info "Function URL InvokeFunction permission already present."
FUNCTION_URL="$(aws lambda get-function-url-config --function-name "${FUNCTION_NAME}" --query FunctionUrl --output text)"
MCP_FUNCTION_URL="${FUNCTION_URL%/}/mcp"

# -----------------------------------------------------------------------------
# 7. Smoke test
# -----------------------------------------------------------------------------
log "7/7 Smoke test ${MCP_FUNCTION_URL} (Lambda function URL)"
info "Waiting for the routes and function URL to propagate..."
sleep 15
info "Health probe:"
curl -s "${MCP_FUNCTION_URL}" || true
echo
set +e
python3 scripts/smoke_test.py "${MCP_FUNCTION_URL}"
SMOKE_RC=$?
set -e

cat <<SUMMARY

==========================================================================
 Deployment complete
==========================================================================
 Region:            ${REGION}
 Evidence bucket:   s3://${BUCKET_NAME}/${EVIDENCE_PREFIX}
 Telemetry table:   ${TABLE_NAME}
 Guardrail:         ${GUARDRAIL_NAME} (id ${GUARDRAIL_ID}, version ${GUARDRAIL_VERSION})
 Lambda role:       ${ROLE_NAME}
 Lambda function:   ${FUNCTION_NAME}
 HTTP API:          ${API_NAME} (${API_ID})

 MCP_ENDPOINT="${MCP_FUNCTION_URL}"
   (Lambda function URL: no 30 s API Gateway limit; use this one in AWS Quick)

 API Gateway URL (30 s max integration timeout, audits may hit 504):
   ${MCP_ENDPOINT}

 Register this URL in AWS Quick as a Custom MCP Connector
 (Customize > Connectors > Create > Cloud connector > Model Context Protocol (MCP)),
 connection type "Public network", authentication "No authentication".

 Brain 1 document for the AWS Quick Space: data/release_readiness_brief.md
 Clean up everything with:  bash cleanup.sh
==========================================================================
SUMMARY

exit "${SMOKE_RC}"
