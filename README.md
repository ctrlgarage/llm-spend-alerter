# llm-spend-alerter

**Get a Slack/email alert before your LLM API bill surprises you.**

Polls OpenAI and Anthropic spend APIs hourly. Fires an alert when you hit a configured % of your monthly budget. Runs as a cron job, Lambda (Terraform included), or Docker container.

Built by [CtrlGarage](https://ctrlgarage.dev) — independent AI/DevOps consultancy.

---

## The problem

LLM API costs compound silently. A new feature ships, usage spikes, the month-end invoice lands — and it's triple what you expected. By the time you see it, the money is gone.

This script checks your actual spend every hour and tells you before it's too late.

---

## Quick start (local / cron)

```bash
# Install
pip install httpx

# Configure
cp .env.example .env
# Edit .env — add your provider keys and Slack webhook

# Run once
python alert.py

# Run every hour via cron
echo "0 * * * * cd /path/to/llm-spend-alerter && python alert.py >> /var/log/llm-alerter.log 2>&1" | crontab -
```

Sample output:
```
2026-06-25 10:00:01 INFO openai spend: $342.18 / $500.00 (68%)
2026-06-25 10:00:02 INFO anthropic spend: $87.44 / $500.00 (17%)
2026-06-25 10:00:02 INFO Total combined LLM spend: $429.62 (86% of limit)
2026-06-25 10:00:02 INFO Slack alert sent
```

---

## Alert levels

| Threshold | Alert |
|---|---|
| ≥ `ALERT_THRESHOLD_PCT` (default 80%) | ⚠️ Warning — shows remaining budget and days left |
| ≥ 100% | 🚨 Hard limit exceeded — urgent action needed |

Alerts are **deduplicated by calendar month** — you get one warning and one hard alert per provider per month, not one per hour.

---

## Deploy as AWS Lambda

Runs hourly via EventBridge — zero ongoing maintenance.

```bash
# 1. Build the dependency layer
mkdir -p terraform/layer/python
pip install httpx -t terraform/layer/python
cd terraform/layer && zip -r ../layer.zip . && cd ../..

# 2. Deploy
cd terraform
terraform init
terraform apply \
  -var="openai_api_key=$OPENAI_API_KEY" \
  -var="slack_webhook_url=$SLACK_WEBHOOK_URL" \
  -var="hard_limit_usd=500" \
  -var="alert_threshold_pct=80"
```

---

## Deploy as Docker container (watch mode)

```dockerfile
# Add to your docker-compose.yml
llm-alerter:
  image: python:3.12-slim
  command: sh -c "pip install httpx -q && python /app/alert.py --watch --interval 3600"
  volumes:
    - ./alert.py:/app/alert.py:ro
  env_file: .env
  restart: unless-stopped
```

---

## Alert delivery

**Slack** (recommended): Set `SLACK_WEBHOOK_URL`. Create a webhook at api.slack.com/apps → Incoming Webhooks.

**Email via SendGrid**: Set `SENDGRID_API_KEY`, `ALERT_EMAIL`, and `FROM_EMAIL`.

**Custom**: The `check_and_alert()` function returns a list of spend reports — plug in any notification system in the `send_*` functions.

---

## Going further

This covers the alerting layer. To actually reduce spend — semantic caching, intelligent routing, per-team budget enforcement — see [llm-cost-guard](../llm-cost-guard/) or [book a free LLM FinOps review](https://ctrlgarage.dev/book.html).

---

MIT License · [ctrlgarage.dev](https://ctrlgarage.dev)
