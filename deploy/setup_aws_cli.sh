#!/usr/bin/env bash
# SportSphere AWS Resource Provisioning Script (CLI)
# Run with an AWS CLI session authorized via IAM Role/SSO (never hardcode keys).

set -euo pipefail

REGION="${AWS_REGION:-us-east-1}"
SNS_TOPIC_NAME="${SNS_TOPIC_NAME:-SportSphereNotifications}"

echo "Creating SportSphere DynamoDB tables in region: ${REGION}"

create_table() {
  local table_name="$1"
  local pk_name="$2"
  echo " -> ${table_name} (PK: ${pk_name})"
  aws dynamodb create-table \
    --region "${REGION}" \
    --table-name "${table_name}" \
    --attribute-definitions AttributeName="${pk_name}",AttributeType=S \
    --key-schema AttributeName="${pk_name}",KeyType=HASH \
    --billing-mode PAY_PER_REQUEST \
    || echo "    Table ${table_name} may already exist, skipping."
}

create_table "SportSphere_Events" "event_id"
create_table "SportSphere_Bookings" "booking_id"
create_table "SportSphere_Registrations" "registration_id"
create_table "SportSphere_Users" "email"
create_table "SportSphere_Notifications" "notification_id"

echo "Creating Amazon SNS topic: ${SNS_TOPIC_NAME}"
SNS_TOPIC_ARN=$(aws sns create-topic \
  --region "${REGION}" \
  --name "${SNS_TOPIC_NAME}" \
  --query "TopicArn" \
  --output text)

echo "Done! Export this non-secret configuration on your EC2 instance:"
echo "  export APP_MODE=aws"
echo "  export AWS_REGION=${REGION}"
echo "  export SNS_TOPIC_ARN=${SNS_TOPIC_ARN}"
