#!/bin/bash
# Deploy cs-mcp and/or cs-agent to Cloud Run.
# Usage: PROJECT_ID=my-project REGION=us-central1 ./deploy.sh [mcp|agent|all]
# Secrets come from Secret Manager only; nothing secret is passed on the command line.
set -euo pipefail
cd "$(dirname "$0")"
: "${PROJECT_ID:?set PROJECT_ID}"
REGION=${REGION:-us-central1}
FIRESTORE_DATABASE=${FIRESTORE_DATABASE:-(default)}
TICKETS_COLLECTION=${TICKETS_COLLECTION:-cs_demo_tickets}
# Secret Manager secret names (create them first, see README)
SECRET_ANTHROPIC=${SECRET_ANTHROPIC:-anthropic-api-key}
SECRET_GEMINI=${SECRET_GEMINI:-gemini-api-key}
SECRET_MCP_TOKEN=${SECRET_MCP_TOKEN:-cs-mcp-token}
P=(--project "$PROJECT_ID" --region "$REGION" --quiet)
[[ -n ${DEPLOY_ACCOUNT:-} ]] && P+=(--account "$DEPLOY_ACCOUNT")
what=${1:-all}
if [[ $what == mcp || $what == all ]]; then
  gcloud run deploy cs-mcp --source cs-mcp "${P[@]}" --allow-unauthenticated \
    --max-instances 1 --memory 512Mi --cpu 1 --concurrency 40 \
    --set-env-vars "^@^GOOGLE_CLOUD_PROJECT=$PROJECT_ID@FIRESTORE_DATABASE=$FIRESTORE_DATABASE@TICKETS_COLLECTION=$TICKETS_COLLECTION" \
    --update-secrets CS_MCP_TOKEN=$SECRET_MCP_TOKEN:latest \
    --labels app=travel-agency-ai-agent
fi
if [[ $what == agent || $what == all ]]; then
  cp kb/policies.md cs-agent/policies.md
  MCP_URL=$(gcloud run services describe cs-mcp "${P[@]}" --format='value(status.url)')
  gcloud run deploy cs-agent --source cs-agent "${P[@]}" --allow-unauthenticated \
    --max-instances 1 --memory 1Gi --cpu 1 --concurrency 20 --timeout 120 \
    --set-env-vars MCP_URL=$MCP_URL/mcp \
    --update-secrets ANTHROPIC_API_KEY=$SECRET_ANTHROPIC:latest,GEMINI_API_KEY=$SECRET_GEMINI:latest,CS_MCP_TOKEN=$SECRET_MCP_TOKEN:latest \
    --labels app=travel-agency-ai-agent
fi
