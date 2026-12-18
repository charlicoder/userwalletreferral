#!/bin/bash
# Runs inside LocalStack once it is ready. Mirrors the AWS layout from Terraform:
# one SQS queue per business area, each with a DLQ after 5 receives, plus the avatar bucket.
set -euo pipefail
REGION="${AWS_DEFAULT_REGION:-ap-southeast-1}"
PREFIX="${SQS_QUEUE_PREFIX:-uwr}"

declare -A VISIBILITY=( [user]=30 [wallet]=30 [payment]=60 [referral]=30 [game]=30 [notification]=30 )

for area in "${!VISIBILITY[@]}"; do
  dlq="${PREFIX}-${area}-events-dlq"
  awslocal sqs create-queue --region "$REGION" --queue-name "$dlq" \
    --attributes MessageRetentionPeriod=1209600 >/dev/null
  dlq_arn=$(awslocal sqs get-queue-attributes --region "$REGION" \
    --queue-url "$(awslocal sqs get-queue-url --region "$REGION" --queue-name "$dlq" --output text)" \
    --attribute-names QueueArn --query Attributes.QueueArn --output text)
  awslocal sqs create-queue --region "$REGION" --queue-name "${PREFIX}-${area}-events" \
    --attributes "{\"VisibilityTimeout\":\"${VISIBILITY[$area]}\",\"RedrivePolicy\":\"{\\\"deadLetterTargetArn\\\":\\\"${dlq_arn}\\\",\\\"maxReceiveCount\\\":\\\"5\\\"}\"}" >/dev/null
  echo "queue ready: ${PREFIX}-${area}-events (+dlq)"
done

awslocal s3 mb "s3://${AWS_S3_BUCKET:-uwr-avatars-local}" --region "$REGION" >/dev/null || true
echo "bucket ready: ${AWS_S3_BUCKET:-uwr-avatars-local}"
