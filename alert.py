#!/usr/bin/env python3
"""
alert.py — LLM spend alerter
CtrlGarage · https://ctrlgarage.dev

Polls OpenAI and Anthropic spend APIs, fires a Slack/email alert when
you're approaching or have exceeded a budget threshold.

Usage:
  python alert.py                         # run once (for cron / Lambda)
  python alert.py --watch --interval 3600 # watch mode: run every hour

Deploy options:
  - Cron:    Add to crontab (e.g., every hour)
  - Lambda:  Use handler() as the Lambda entry point (Terraform in ./terraform/)
  - Docker:  Run as a sidecar container
  - Local:   python alert.py --watch
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

import httpx

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger(__name__)

# ── Config ────────────────────────────────────────────────────────────────────
OPENAI_API_KEY      = os.getenv("OPENAI_API_KEY", "")
ANTHROPIC_API_KEY   = os.getenv("ANTHROPIC_API_KEY", "")
ALERT_THRESHOLD_PCT = float(os.getenv("ALERT_THRESHOLD_PCT", "80"))   # alert at 80% of budget
HARD_LIMIT_USD      = float(os.getenv("HARD_LIMIT_USD", "500"))       # monthly budget in USD
SLACK_WEBHOOK_URL   = os.getenv("SLACK_WEBHOOK_URL", "")
ALERT_EMAIL         = os.getenv("ALERT_EMAIL", "")
SENDGRID_API_KEY    = os.getenv("SENDGRID_API_KEY", "")
FROM_EMAIL          = os.getenv("FROM_EMAIL", "alerts@ctrlgarage.dev")
STATE_FILE          = os.getenv("STATE_FILE", "/tmp/llm-spend-alerter-state.json")


@dataclass
class SpendReport:
    provider:    str
    period:      str       # "month" or custom
    amount_usd:  float
    currency:    str = "usd"
    raw:         dict = None

    @property
    def pct_of_limit(self) -> float:
        return (self.amount_usd / HARD_LIMIT_USD) * 100 if HARD_LIMIT_USD else 0


# ── Provider clients ──────────────────────────────────────────────────────────
async def fetch_openai_spend(client: httpx.AsyncClient) -> SpendReport | None:
    """
    Fetch current month's OpenAI usage via the Usage API.
    Docs: https://platform.openai.com/docs/api-reference/usage
    """
    if not OPENAI_API_KEY:
        return None

    now   = datetime.now(timezone.utc)
    start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    end   = now

    try:
        resp = await client.get(
            "https://api.openai.com/v1/usage",
            headers={"Authorization": f"Bearer {OPENAI_API_KEY}"},
            params={
                "start_time": int(start.timestamp()),
                "end_time":   int(end.timestamp()),
            },
            timeout=15,
        )
        resp.raise_for_status()
        data = resp.json()

        # Sum all cost entries
        total = sum(
            item.get("total_cost", 0) or 0
            for item in data.get("data", [])
        )
        return SpendReport(
            provider="openai",
            period=f"{start.strftime('%Y-%m-%d')} → {end.strftime('%Y-%m-%d')}",
            amount_usd=total / 100,  # API returns cents
            raw=data,
        )
    except httpx.HTTPStatusError as e:
        if e.response.status_code == 429:
            logger.warning("OpenAI Usage API rate limited — try again later")
        else:
            logger.error("OpenAI Usage API error %d: %s", e.response.status_code, e.response.text[:200])
        return None
    except Exception as e:
        logger.error("Failed to fetch OpenAI spend: %s", e)
        return None


async def fetch_anthropic_spend(client: httpx.AsyncClient) -> SpendReport | None:
    """
    Fetch current month's Anthropic usage.
    Docs: https://docs.anthropic.com/en/api/usage
    Note: Anthropic's usage API requires the anthropic-beta: usage-2023-11-06 header.
    """
    if not ANTHROPIC_API_KEY:
        return None

    now   = datetime.now(timezone.utc)
    start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)

    try:
        resp = await client.get(
            "https://api.anthropic.com/v1/usage",
            headers={
                "x-api-key": ANTHROPIC_API_KEY,
                "anthropic-version": "2023-06-01",
                "anthropic-beta": "usage-2023-11-06",
            },
            params={
                "start_time": start.isoformat(),
                "end_time":   now.isoformat(),
            },
            timeout=15,
        )
        resp.raise_for_status()
        data = resp.json()

        total = sum(
            item.get("cost_usd", 0) or 0
            for item in data.get("data", [])
        )
        return SpendReport(
            provider="anthropic",
            period=f"{start.strftime('%Y-%m-%d')} → {now.strftime('%Y-%m-%d')}",
            amount_usd=total,
            raw=data,
        )
    except httpx.HTTPStatusError as e:
        logger.error("Anthropic Usage API error %d: %s", e.response.status_code, e.response.text[:200])
        return None
    except Exception as e:
        logger.error("Failed to fetch Anthropic spend: %s", e)
        return None


# ── Alert delivery ─────────────────────────────────────────────────────────────
async def send_slack_alert(message: str, client: httpx.AsyncClient):
    if not SLACK_WEBHOOK_URL:
        return
    try:
        resp = await client.post(SLACK_WEBHOOK_URL, json={"text": message}, timeout=10)
        resp.raise_for_status()
        logger.info("Slack alert sent")
    except Exception as e:
        logger.error("Slack alert failed: %s", e)


async def send_email_alert(subject: str, body: str, client: httpx.AsyncClient):
    if not SENDGRID_API_KEY or not ALERT_EMAIL:
        return
    try:
        resp = await client.post(
            "https://api.sendgrid.com/v3/mail/send",
            headers={"Authorization": f"Bearer {SENDGRID_API_KEY}"},
            json={
                "personalizations": [{"to": [{"email": ALERT_EMAIL}]}],
                "from":    {"email": FROM_EMAIL},
                "subject": subject,
                "content": [{"type": "text/plain", "value": body}],
            },
            timeout=10,
        )
        resp.raise_for_status()
        logger.info("Email alert sent to %s", ALERT_EMAIL)
    except Exception as e:
        logger.error("Email alert failed: %s", e)


# ── State — avoid duplicate alerts ────────────────────────────────────────────
def load_state() -> dict:
    try:
        with open(STATE_FILE) as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def save_state(state: dict):
    try:
        with open(STATE_FILE, "w") as f:
            json.dump(state, f, indent=2)
    except Exception as e:
        logger.warning("Could not save state: %s", e)


def already_alerted(state: dict, provider: str, level: str) -> bool:
    """Return True if we already sent this level of alert this calendar month."""
    key = f"{provider}:{level}:{datetime.now().strftime('%Y-%m')}"
    return state.get(key, False)


def mark_alerted(state: dict, provider: str, level: str):
    key = f"{provider}:{level}:{datetime.now().strftime('%Y-%m')}"
    state[key] = True


# ── Main check ─────────────────────────────────────────────────────────────────
async def check_and_alert() -> list[dict]:
    """Fetch spend data, evaluate thresholds, send alerts. Returns a summary."""
    results = []
    state   = load_state()

    async with httpx.AsyncClient() as client:
        reports = await asyncio.gather(
            fetch_openai_spend(client),
            fetch_anthropic_spend(client),
        )

        total_usd = sum(r.amount_usd for r in reports if r)

        for report in reports:
            if not report:
                continue

            pct = report.pct_of_limit
            logger.info("%s spend: $%.2f / $%.2f (%.0f%%)", report.provider.title(), report.amount_usd, HARD_LIMIT_USD, pct)

            results.append({
                "provider":   report.provider,
                "amount_usd": round(report.amount_usd, 4),
                "limit_usd":  HARD_LIMIT_USD,
                "pct":        round(pct, 1),
                "period":     report.period,
            })

            # ── Hard limit exceeded ──────────────────────────────────────────
            if pct >= 100 and not already_alerted(state, report.provider, "hard"):
                msg = (
                    f"🚨 *LLM Budget EXCEEDED* — {report.provider.title()}\n"
                    f"Spent: *${report.amount_usd:.2f}* / Limit: ${HARD_LIMIT_USD:.2f} ({pct:.0f}%)\n"
                    f"Period: {report.period}\n"
                    f"Action needed: review and suspend keys if necessary."
                )
                await send_slack_alert(msg, client)
                await send_email_alert(f"🚨 LLM Budget EXCEEDED — {report.provider.title()}", msg, client)
                mark_alerted(state, report.provider, "hard")

            # ── Threshold warning ─────────────────────────────────────────────
            elif pct >= ALERT_THRESHOLD_PCT and not already_alerted(state, report.provider, "warn"):
                remaining = HARD_LIMIT_USD - report.amount_usd
                days_left = (datetime.now().replace(day=1).__class__(
                    datetime.now().year + (1 if datetime.now().month == 12 else 0),
                    (datetime.now().month % 12) + 1, 1
                ) - datetime.now()).days
                msg = (
                    f"⚠️ *LLM Budget Warning* — {report.provider.title()}\n"
                    f"Spent: *${report.amount_usd:.2f}* / Limit: ${HARD_LIMIT_USD:.2f} ({pct:.0f}%)\n"
                    f"Remaining: ${remaining:.2f} | ~{days_left} days left in month\n"
                    f"Period: {report.period}\n"
                    f"Consider: reviewing heavy features, enabling semantic caching, or adjusting limits."
                )
                await send_slack_alert(msg, client)
                await send_email_alert(f"⚠️ LLM Budget Warning — {report.provider.title()}", msg, client)
                mark_alerted(state, report.provider, "warn")
            else:
                logger.info("%s: no alert needed (%.0f%%)", report.provider, pct)

        # ── Combined total alert ──────────────────────────────────────────────
        if len([r for r in reports if r]) > 1:
            total_pct = (total_usd / HARD_LIMIT_USD) * 100
            logger.info("Total combined LLM spend: $%.2f (%.0f%% of limit)", total_usd, total_pct)

    save_state(state)
    return results


# ── Lambda handler (AWS) ───────────────────────────────────────────────────────
def handler(event: dict = None, context: Any = None) -> dict:
    """AWS Lambda entry point."""
    results = asyncio.run(check_and_alert())
    return {"statusCode": 200, "body": json.dumps(results)}


# ── CLI ────────────────────────────────────────────────────────────────────────
async def main():
    parser = argparse.ArgumentParser(description="LLM spend alerter")
    parser.add_argument("--watch", action="store_true", help="Run continuously")
    parser.add_argument("--interval", type=int, default=3600, help="Watch interval in seconds (default: 3600)")
    args = parser.parse_args()

    if args.watch:
        logger.info("Watch mode: checking every %ds", args.interval)
        while True:
            await check_and_alert()
            logger.info("Next check in %ds", args.interval)
            await asyncio.sleep(args.interval)
    else:
        results = await check_and_alert()
        print(json.dumps(results, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
