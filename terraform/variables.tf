variable "aws_region"           { default = "eu-west-1" }
variable "name_prefix"          { default = "llm-spend-alerter" }
variable "openai_api_key"       { sensitive = true; default = "" }
variable "anthropic_api_key"    { sensitive = true; default = "" }
variable "hard_limit_usd"       { type = number; default = 500 }
variable "alert_threshold_pct"  { type = number; default = 80 }
variable "slack_webhook_url"    { sensitive = true; default = "" }
variable "alert_email"          { default = "" }
variable "sendgrid_api_key"     { sensitive = true; default = "" }
variable "from_email"           { default = "alerts@example.com" }
variable "schedule_expression"  { default = "rate(1 hour)" }
