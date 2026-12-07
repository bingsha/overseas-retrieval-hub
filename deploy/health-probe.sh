#!/usr/bin/env bash
# Readiness probe for overseas-retrieval-hub with Feishu (Lark) alerting.
#
# Behaviour:
#   - probe /readyz every run; stay silent while healthy and while the state
#     does not change (so cron does not send mail every five minutes);
#   - first failure sends one red alert;
#   - a continuous failure sends one reminder every ORH_PROBE_REMIND_SECONDS;
#   - recovery sends one green alert.
#
# Configuration (source: ORH_PROBE_ENV, default ~/.config/orh/health-probe.env,
# mode 600). Set FEISHU_WEBHOOK_URL and, if the bot uses signing,
# FEISHU_SIGNING_SECRET. Keep this file out of Git.
set -u

BASE_URL="${ORH_PROBE_URL:-http://127.0.0.1:8000/readyz}"
STATE_FILE="${ORH_PROBE_STATE:-$HOME/.local/state/orh-health-probe.state}"
ENV_FILE="${ORH_PROBE_ENV:-$HOME/.config/orh/health-probe.env}"
REMIND_SECONDS="${ORH_PROBE_REMIND_SECONDS:-1800}"

if [ -f "$ENV_FILE" ]; then
	# shellcheck disable=SC1090
	. "$ENV_FILE"
fi

FEISHU_WEBHOOK_URL="${FEISHU_WEBHOOK_URL:-}"
FEISHU_SIGNING_SECRET="${FEISHU_SIGNING_SECRET:-}"

# Without a webhook there is nowhere to alert; leave the state untouched so
# configuring the webhook later starts from a clean transition.
if [ -z "$FEISHU_WEBHOOK_URL" ]; then
	exit 0
fi

now="$(date +%s)"

mkdir -p "$(dirname "$STATE_FILE")"

prev_status="ok"
prev_notified=0
prev_failure=0
if [ -f "$STATE_FILE" ]; then
	read -r prev_status prev_notified prev_failure <"$STATE_FILE" || true
fi
case "$prev_notified" in '' | *[!0-9]*) prev_notified=0 ;; esac
case "$prev_failure" in '' | *[!0-9]*) prev_failure=0 ;; esac

status="ok"
if ! curl -fsS --max-time 10 "$BASE_URL" >/dev/null 2>&1; then
	status="fail"
fi

notify() {
	local text="$1"
	[ -n "$FEISHU_WEBHOOK_URL" ] || return 0
	local payload
	if [ -n "$FEISHU_SIGNING_SECRET" ]; then
		local key sign
		key="$(printf '%s\n%s' "$now" "$FEISHU_SIGNING_SECRET")"
		sign="$(printf '' | openssl dgst -sha256 -hmac "$key" -binary | openssl base64 -A)"
		payload="{\"timestamp\":\"$now\",\"sign\":\"$sign\",\"msg_type\":\"text\",\"content\":{\"text\":\"$text\"}}"
	else
		payload="{\"msg_type\":\"text\",\"content\":{\"text\":\"$text\"}}"
	fi
	curl -fsS --max-time 10 -H 'Content-Type: application/json' \
		-d "$payload" "$FEISHU_WEBHOOK_URL" >/dev/null 2>&1 || true
}

if [ "$status" = "fail" ]; then
	if [ "$prev_status" != "fail" ]; then
		notify "overseas-retrieval-hub readyz FAILED"
		printf 'fail %s %s\n' "$now" "$now" >"$STATE_FILE"
	elif [ "$prev_notified" -eq 0 ] || [ $((now - prev_notified)) -ge "$REMIND_SECONDS" ]; then
		notify "overseas-retrieval-hub readyz still FAILED for $(( (now - prev_failure) / 60 )) minutes"
		printf 'fail %s %s\n' "$now" "$prev_failure" >"$STATE_FILE"
	fi
elif [ "$prev_status" = "fail" ]; then
	notify "overseas-retrieval-hub readyz recovered"
	printf 'ok %s 0\n' "$now" >"$STATE_FILE"
elif [ ! -f "$STATE_FILE" ]; then
	printf 'ok 0 0\n' >"$STATE_FILE"
fi
