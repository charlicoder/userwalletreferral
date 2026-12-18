#!/bin/bash
# Creates the SQS queues (each with a DLQ after 5 receives) and the avatar bucket for a
# dev environment. Uses the AWS CLI with your current credentials; set AWS_ENDPOINT_URL to
# target an SQS/S3-compatible endpoint instead of AWS. Production uses Terraform instead.
set -euo pipefail
aws_cmd() { aws ${AWS_ENDPOINT_URL:+--endpoint-url "$AWS_ENDPOINT_URL"} "$@"; }
REGION="${AWS_REGION:-${AWS_DEFAULT_REGION:-ap-southeast-1}}"
PREFIX="${SQS_QUEUE_PREFIX:-uwr}"

declare -A VISIBILITY=( [user]=30 [wallet]=30 [payment]=60 [referral]=30 [game]=30 [notification]=30 )

for area in "${!VISIBILITY[@]}"; do
  dlq="${PREFIX}-${area}-events-dlq"
  aws_cmd sqs create-queue --region "$REGION" --queue-name "$dlq" \
    --attributes MessageRetentionPeriod=1209600 >/dev/null
  dlq_arn=$(aws_cmd sqs get-queue-attributes --region "$REGION" \
    --queue-url "$(aws_cmd sqs get-queue-url --region "$REGION" --queue-name "$dlq" --output text)" \
    --attribute-names QueueArn --query Attributes.QueueArn --output text)
  aws_cmd sqs create-queue --region "$REGION" --queue-name "${PREFIX}-${area}-events" \
    --attributes "{\"VisibilityTimeout\":\"${VISIBILITY[$area]}\",\"RedrivePolicy\":\"{\\\"deadLetterTargetArn\\\":\\\"${dlq_arn}\\\",\\\"maxReceiveCount\\\":\\\"5\\\"}\"}" >/dev/null
  echo "queue ready: ${PREFIX}-${area}-events (+dlq)"
done

aws_cmd s3 mb "s3://${AWS_S3_BUCKET:-uwr-avatars-local}" --region "$REGION" >/dev/null || true
echo "bucket ready: ${AWS_S3_BUCKET:-uwr-avatars-local}"
