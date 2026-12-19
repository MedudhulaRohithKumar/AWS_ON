#!/usr/bin/env bash
# Xenon one-command AWS deploy (Lambda + HTTP API + DynamoDB free tier)
# Requires: aws CLI (configured), sam CLI, docker
set -euo pipefail
REGION="${AWS_REGION:-ap-south-1}"
STACK="${STACK_NAME:-xenon}"
REPO="xenon-backend"
ACCOUNT=$(aws sts get-caller-identity --query Account --output text)
ECR="$ACCOUNT.dkr.ecr.$REGION.amazonaws.com"
TAG=$(date +%Y%m%d%H%M%S)

: "${JWT_SECRET:=$(openssl rand -hex 32)}"
: "${PIPELINE_CHECKIN_SECRET:=$(openssl rand -hex 32)}"

aws ecr describe-repositories --repository-names "$REPO" --region "$REGION" >/dev/null 2>&1 \
  || aws ecr create-repository --repository-name "$REPO" --region "$REGION" >/dev/null
# Keep only 2 images so ECR storage stays well under the 500 MB free tier
aws ecr put-lifecycle-policy --repository-name "$REPO" --region "$REGION" --lifecycle-policy-text \
  '{"rules":[{"rulePriority":1,"selection":{"tagStatus":"any","countType":"imageCountMoreThan","countNumber":2},"action":{"type":"expire"}}]}' >/dev/null

aws ecr get-login-password --region "$REGION" | docker login --username AWS --password-stdin "$ECR"
docker build --platform linux/amd64 --provenance=false -t "$ECR/$REPO:$TAG" backend
docker push "$ECR/$REPO:$TAG"

EXISTING_TABLE="${DYNAMODB_TABLE_NAME:-xenon-production}"
CREATE_TABLE="${CREATE_DYNAMODB_TABLE:-false}"

sam deploy --template-file infra/template.yaml --stack-name "$STACK" --region "$REGION" \
  --capabilities CAPABILITY_IAM --no-fail-on-empty-changeset \
  --image-repository "$ECR/$REPO" \
  --parameter-overrides ImageUri="$ECR/$REPO:$TAG" \
    ExistingDynamoTableName="$EXISTING_TABLE" \
    CreateDynamoTable="$CREATE_TABLE" \
    JwtSecret="$JWT_SECRET" \
    PipelineCheckinSecret="$PIPELINE_CHECKIN_SECRET" \
    CorsOrigin="${CORS_ORIGIN:-*}" \
    JenkinsUrl="${JENKINS_URL:-}" JenkinsUser="${JENKINS_USER:-}" JenkinsApiToken="${JENKINS_API_TOKEN:-}"

aws cloudformation describe-stacks --stack-name "$STACK" --region "$REGION" \
  --query "Stacks[0].Outputs" --output table
echo "Active DynamoDB table: $EXISTING_TABLE (CreateDynamoTable=$CREATE_TABLE)"
echo "Save these secrets: JWT_SECRET=$JWT_SECRET PIPELINE_CHECKIN_SECRET=$PIPELINE_CHECKIN_SECRET"
