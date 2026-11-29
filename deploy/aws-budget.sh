#!/usr/bin/env bash
# The backstop behind the app's own $30/day cap: an AWS Budgets alarm on Bedrock spend.
# Creates a daily cost budget filtered to Amazon Bedrock that emails ALERT_EMAIL at 80% and 100%.
# AWS Budgets itself is free for the first two budgets. Run once, with the account's admin credentials:
#   ALERT_EMAIL=you@example.com ./aws-budget.sh
set -euo pipefail
: "${ALERT_EMAIL:?set ALERT_EMAIL}"
ACCOUNT=$(aws sts get-caller-identity --query Account --output text)
aws budgets create-budget --account-id "$ACCOUNT" \
  --budget '{"BudgetName":"osbench-bedrock-daily","BudgetLimit":{"Amount":"30","Unit":"USD"},"TimeUnit":"DAILY","BudgetType":"COST","CostFilters":{"Service":["Amazon Bedrock"]}}' \
  --notifications-with-subscribers "[
    {\"Notification\":{\"NotificationType\":\"ACTUAL\",\"ComparisonOperator\":\"GREATER_THAN\",\"Threshold\":80,\"ThresholdType\":\"PERCENTAGE\"},\"Subscribers\":[{\"SubscriptionType\":\"EMAIL\",\"Address\":\"$ALERT_EMAIL\"}]},
    {\"Notification\":{\"NotificationType\":\"ACTUAL\",\"ComparisonOperator\":\"GREATER_THAN\",\"Threshold\":100,\"ThresholdType\":\"PERCENTAGE\"},\"Subscribers\":[{\"SubscriptionType\":\"EMAIL\",\"Address\":\"$ALERT_EMAIL\"}]}]"
echo "budget osbench-bedrock-daily created for account $ACCOUNT"
