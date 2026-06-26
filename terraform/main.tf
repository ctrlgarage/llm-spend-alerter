# ──────────────────────────────────────────────────────────────────────────────
# llm-spend-alerter — AWS Lambda + EventBridge deployment
# CtrlGarage · https://ctrlgarage.dev
#
# Creates:
#   - Lambda function (Python 3.12) that runs alert.py
#   - EventBridge rule: run every hour
#   - IAM role + policy for the Lambda
#   - CloudWatch log group
#
# Usage:
#   terraform init
#   terraform apply -var="openai_api_key=sk-..." -var="slack_webhook_url=https://..."
# ──────────────────────────────────────────────────────────────────────────────

terraform {
  required_version = ">= 1.5"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 5.0"
    }
    archive = {
      source  = "hashicorp/archive"
      version = "~> 2.0"
    }
  }
}

provider "aws" {
  region = var.aws_region
}

# ── Lambda package ─────────────────────────────────────────────────────────────
data "archive_file" "lambda_zip" {
  type        = "zip"
  source_dir  = "${path.module}/../"
  output_path = "${path.module}/lambda.zip"
  excludes    = ["terraform", ".env", ".env.example", "*.md", "__pycache__", "*.pyc"]
}

# ── IAM ────────────────────────────────────────────────────────────────────────
resource "aws_iam_role" "lambda_role" {
  name = "${var.name_prefix}-role"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Action    = "sts:AssumeRole"
      Effect    = "Allow"
      Principal = { Service = "lambda.amazonaws.com" }
    }]
  })
}

resource "aws_iam_role_policy_attachment" "basic_execution" {
  role       = aws_iam_role.lambda_role.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
}

# ── Lambda function ─────────────────────────────────────────────────────────────
resource "aws_lambda_function" "alerter" {
  function_name    = var.name_prefix
  role             = aws_iam_role.lambda_role.arn
  runtime          = "python3.12"
  handler          = "alert.handler"
  filename         = data.archive_file.lambda_zip.output_path
  source_code_hash = data.archive_file.lambda_zip.output_base64sha256
  timeout          = 60
  memory_size      = 128

  environment {
    variables = {
      OPENAI_API_KEY      = var.openai_api_key
      ANTHROPIC_API_KEY   = var.anthropic_api_key
      HARD_LIMIT_USD      = tostring(var.hard_limit_usd)
      ALERT_THRESHOLD_PCT = tostring(var.alert_threshold_pct)
      SLACK_WEBHOOK_URL   = var.slack_webhook_url
      ALERT_EMAIL         = var.alert_email
      SENDGRID_API_KEY    = var.sendgrid_api_key
      FROM_EMAIL          = var.from_email
      STATE_FILE          = "/tmp/llm-spend-alerter-state.json"
    }
  }

  layers = [aws_lambda_layer_version.httpx.arn]
}

# ── Lambda layer: httpx dependency ─────────────────────────────────────────────
# In production, build this layer with: pip install httpx -t layer/python
# For now, this is a placeholder — see README for how to build the layer.
resource "aws_lambda_layer_version" "httpx" {
  layer_name          = "${var.name_prefix}-deps"
  compatible_runtimes = ["python3.12"]
  filename            = "${path.module}/layer.zip"  # build with: make layer

  lifecycle {
    ignore_changes = [filename]
  }
}

# ── CloudWatch log group ────────────────────────────────────────────────────────
resource "aws_cloudwatch_log_group" "lambda_logs" {
  name              = "/aws/lambda/${var.name_prefix}"
  retention_in_days = 30
}

# ── EventBridge: run every hour ────────────────────────────────────────────────
resource "aws_cloudwatch_event_rule" "hourly" {
  name                = "${var.name_prefix}-schedule"
  description         = "Run LLM spend alerter every hour"
  schedule_expression = var.schedule_expression
}

resource "aws_cloudwatch_event_target" "lambda_target" {
  rule      = aws_cloudwatch_event_rule.hourly.name
  target_id = "LLMSpendAlerter"
  arn       = aws_lambda_function.alerter.arn
}

resource "aws_lambda_permission" "allow_eventbridge" {
  statement_id  = "AllowEventBridgeInvoke"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.alerter.function_name
  principal     = "events.amazonaws.com"
  source_arn    = aws_cloudwatch_event_rule.hourly.arn
}

# ── Outputs ────────────────────────────────────────────────────────────────────
output "lambda_function_name" { value = aws_lambda_function.alerter.function_name }
output "lambda_function_arn"  { value = aws_lambda_function.alerter.arn }
output "log_group"            { value = aws_cloudwatch_log_group.lambda_logs.name }
