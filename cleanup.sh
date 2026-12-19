#!/usr/bin/env bash
# -----------------------------------------------------------------------------
# cleanup.sh - remove every resource created by deploy.sh
#
# Run in AWS CloudShell (us-east-1) with root-account credentials:
#     bash cleanup.sh
#
# Deletes: API Gateway HTTP API, Lambda function (+ its log group), IAM role and
# policies, Bedrock Guardrail, DynamoDB table, and empties + deletes the S3 bucket.
# Safe to re-run: missing resources are skipped.
# -----------------------------------------------------------------------------
set -uo pipefail

REGION="us-east-1"
export AWS_DEFAULT_REGION="${REGION}"
export AWS_PAGER=""

PREFIX="ergo-quick-forensics"
TABLE_NAME="${PREFIX}-telemetry"
GUARDRAIL_NAME="${PREFIX}-guardrail"
ROLE_NAME="${PREFIX}-lambda-role"
FUNCTION_NAME="${PREFIX}-mcp"
API_NAME="${PREFIX}-api"

info() { printf '    %s\n' "$*"; }
log()  { printf '\n\033[1;34m==> %s\033[0m\n' "$*"; }

ACCOUNT_ID="$(aws sts get-caller-identity --query Account --output text)" || { echo "Unable to resolve AWS identity"; exit 1; }
BUCKET_NAME="${PREFIX}-data-${ACCOUNT_ID}"

log "Cleaning up ${PREFIX} resources in ${REGION}"

# 1. API Gateway HTTP API
log "1/6 API Gateway HTTP API ${API_NAME}"
API_IDS="$(aws apigatewayv2 get-apis --query "Items[?Name=='${API_NAME}'].ApiId" --output text 2>/dev/null)"
if [[ -n "${API_IDS}" && "${API_IDS}" != "None" ]]; then
  for API_ID in ${API_IDS}; do
    aws apigatewayv2 delete-api --api-id "${API_ID}" && info "Deleted API ${API_ID}"
  done
else
  info "No HTTP API named ${API_NAME}."
fi

# 1b. Lambda function URL (also removed when the function is deleted)
if aws lambda get-function-url-config --function-name "${FUNCTION_NAME}" >/dev/null 2>&1; then
  aws lambda delete-function-url-config --function-name "${FUNCTION_NAME}" && info "Deleted Lambda function URL"
fi

# 2. Lambda function and its log group
log "2/6 Lambda function ${FUNCTION_NAME}"
if aws lambda get-function --function-name "${FUNCTION_NAME}" >/dev/null 2>&1; then
  aws lambda delete-function --function-name "${FUNCTION_NAME}" && info "Deleted Lambda ${FUNCTION_NAME}"
else
  info "Lambda ${FUNCTION_NAME} not found."
fi
if aws logs describe-log-groups --log-group-name-prefix "/aws/lambda/${FUNCTION_NAME}" \
     --query "logGroups[?logGroupName=='/aws/lambda/${FUNCTION_NAME}'].logGroupName" --output text | grep -q "${FUNCTION_NAME}"; then
  aws logs delete-log-group --log-group-name "/aws/lambda/${FUNCTION_NAME}" && info "Deleted log group /aws/lambda/${FUNCTION_NAME}"
else
  info "Log group /aws/lambda/${FUNCTION_NAME} not found."
fi

# 3. IAM role
log "3/6 IAM role ${ROLE_NAME}"
if aws iam get-role --role-name "${ROLE_NAME}" >/dev/null 2>&1; then
  for p in $(aws iam list-attached-role-policies --role-name "${ROLE_NAME}" --query 'AttachedPolicies[].PolicyArn' --output text); do
    aws iam detach-role-policy --role-name "${ROLE_NAME}" --policy-arn "${p}" && info "Detached ${p}"
  done
  for p in $(aws iam list-role-policies --role-name "${ROLE_NAME}" --query 'PolicyNames[]' --output text); do
    aws iam delete-role-policy --role-name "${ROLE_NAME}" --policy-name "${p}" && info "Deleted inline policy ${p}"
  done
  aws iam delete-role --role-name "${ROLE_NAME}" && info "Deleted role ${ROLE_NAME}"
else
  info "Role ${ROLE_NAME} not found."
fi

# 4. Bedrock Guardrail (deleting the guardrail deletes all of its versions)
log "4/6 Bedrock Guardrail ${GUARDRAIL_NAME}"
GUARDRAIL_IDS="$(aws bedrock list-guardrails --query "guardrails[?name=='${GUARDRAIL_NAME}'].id" --output text 2>/dev/null | tr '\t' '\n' | sort -u)"
if [[ -n "${GUARDRAIL_IDS}" && "${GUARDRAIL_IDS}" != "None" ]]; then
  for gid in ${GUARDRAIL_IDS}; do
    aws bedrock delete-guardrail --guardrail-identifier "${gid}" && info "Deleted guardrail ${gid}"
  done
else
  info "Guardrail ${GUARDRAIL_NAME} not found."
fi

# 5. DynamoDB table
log "5/6 DynamoDB table ${TABLE_NAME}"
if aws dynamodb describe-table --table-name "${TABLE_NAME}" >/dev/null 2>&1; then
  aws dynamodb delete-table --table-name "${TABLE_NAME}" >/dev/null && info "Deleted table ${TABLE_NAME}"
  aws dynamodb wait table-not-exists --table-name "${TABLE_NAME}" || true
else
  info "Table ${TABLE_NAME} not found."
fi

# 6. S3 bucket (empty all object versions, then delete)
log "6/6 S3 bucket ${BUCKET_NAME}"
if aws s3api head-bucket --bucket "${BUCKET_NAME}" >/dev/null 2>&1; then
  aws s3 rm "s3://${BUCKET_NAME}" --recursive --only-show-errors
  # remove any noncurrent versions / delete markers if versioning was enabled
  aws s3api list-object-versions --bucket "${BUCKET_NAME}" --output json \
    --query '{Objects: [Versions[].{Key:Key,VersionId:VersionId}, DeleteMarkers[].{Key:Key,VersionId:VersionId}][]}' \
    > /tmp/${PREFIX}-versions.json 2>/dev/null || echo '{"Objects": null}' > /tmp/${PREFIX}-versions.json
  if python3 -c "import json,sys; d=json.load(open('/tmp/${PREFIX}-versions.json')); sys.exit(0 if d.get('Objects') else 1)"; then
    python3 - <<'PY' > /tmp/${PREFIX}-versions-flat.json
import json, glob, os
p = [f for f in glob.glob('/tmp/ergo-quick-forensics-versions.json')][0]
d = json.load(open(p))
objs = []
for group in d.get('Objects') or []:
    if isinstance(group, list):
        objs.extend(group)
    elif isinstance(group, dict):
        objs.append(group)
json.dump({'Objects': objs, 'Quiet': True}, open('/tmp/ergo-quick-forensics-versions-flat.json', 'w'))
PY
    aws s3api delete-objects --bucket "${BUCKET_NAME}" --delete "file:///tmp/${PREFIX}-versions-flat.json" >/dev/null || true
  fi
  aws s3api delete-bucket --bucket "${BUCKET_NAME}" && info "Deleted bucket ${BUCKET_NAME}"
else
  info "Bucket ${BUCKET_NAME} not found."
fi

rm -f lambda_package.zip /tmp/${PREFIX}-versions.json /tmp/${PREFIX}-versions-flat.json

cat <<'SUMMARY'

==========================================================================
 Cleanup finished. Verify nothing is left:
   aws apigatewayv2 get-apis --query "Items[?Name=='ergo-quick-forensics-api'].Name"
   aws lambda list-functions --query "Functions[?FunctionName=='ergo-quick-forensics-mcp'].FunctionName"
   aws dynamodb list-tables --query "TableNames[?contains(@, 'ergo-quick-forensics')]"
   aws bedrock list-guardrails --query "guardrails[?name=='ergo-quick-forensics-guardrail'].name"
   aws s3 ls | grep ergo-quick-forensics || echo "no forensics bucket"
 If you registered the MCP connector in AWS Quick, delete it there too
 (Customize > Connectors > the Ergo connector > Delete), and remove the
 release readiness brief from the AWS Quick Space if you created one.
==========================================================================
SUMMARY
