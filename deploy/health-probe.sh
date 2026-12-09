#!/usr/bin/env bash
# Readiness probe for overseas-retrieval-hub with Feishu (Lark) card alerting.
#
# Behaviour:
#   - probe /readyz every run; stay silent while healthy and while the state
#     does not change (so cron does not send mail every five minutes);
#   - first failure sends one red card;
#   - a continuous failure sends one reminder every ORH_PROBE_REMIND_SECONDS;
#   - recovery sends one green card;
#   - --test sends one blue verification card and exits without touching state.
#
# Configuration (source: ORH_PROBE_ENV, default ~/.config/orh/health-probe.env,
# mode 600). Set FEISHU_WEBHOOK_URL and, if the bot uses signing,
# FEISHU_SIGNING_SECRET. Keep this file out of Git.
set -u

MODE="probe"
case "${1:-}" in
	--test) MODE="test" ;;
	"") ;;
	*)
		echo "usage: $0 [--test]" >&2
		exit 2
		;;
esac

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

if [ -z "$FEISHU_WEBHOOK_URL" ]; then
	if [ "$MODE" = "test" ]; then
		echo "FEISHU_WEBHOOK_URL is not configured" >&2
		exit 1
	fi
	# Without a webhook there is nowhere to alert; leave the state untouched so
	# configuring the webhook later starts from a clean transition.
	exit 0
fi

now="$(date +%s)"
utc_time() { date -u +"%Y-%m-%d %H:%M UTC"; }

notify_card() {
	local title="$1" template="$2" body="$3" note="$4"
	local card payload sign key
	card="$(cat <<EOF
{
  "config": {"wide_screen_mode": true},
  "header": {
    "title": {"tag": "plain_text", "content": "$title"},
    "template": "$template"
  },
  "elements": [
    {"tag": "markdown", "content": "$body"},
    {"tag": "note", "elements": [{"tag": "plain_text", "content": "$note"}]}
  ]
}
EOF
)"
	if [ -n "$FEISHU_SIGNING_SECRET" ]; then
		key="$(printf '%s\n%s' "$now" "$FEISHU_SIGNING_SECRET")"
		sign="$(printf '' | openssl dgst -sha256 -hmac "$key" -binary | openssl base64 -A)"
		payload="{\"timestamp\":\"$now\",\"sign\":\"$sign\",\"msg_type\":\"interactive\",\"card\":$card}"
	else
		payload="{\"msg_type\":\"interactive\",\"card\":$card}"
	fi
	curl -fsS --max-time 10 -H 'Content-Type: application/json' \
		-d "$payload" "$FEISHU_WEBHOOK_URL" >/dev/null 2>&1 || true
}

duration_text() {
	if [ "${prev_failure:-0}" -gt 0 ] 2>/dev/null; then
		printf '%s 分钟' "$(( (now - prev_failure) / 60 ))"
	else
		printf '未知'
	fi
}

remind_text() {
	printf '每 %s 分钟提醒一次' "$((REMIND_SECONDS / 60))"
}

if [ "$MODE" = "test" ]; then
	notify_card "健康告警接入验证" "blue" \
		"**overseas-retrieval-hub** 健康告警通道验证\n\n**状态** <font color='green'>OK</font>\n**端点** /readyz\n**时间** $(utc_time)" \
		"收到此卡片说明 webhook 与签名配置正常"
	exit 0
fi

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

if [ "$status" = "fail" ]; then
	if [ "$prev_status" != "fail" ]; then
		notify_card "服务告警 · readyz 失败" "red" \
			"**overseas-retrieval-hub** 就绪探针失败\n<font color='grey'>数据库不可读或服务未就绪</font>\n\n**状态** <font color='red'>FAILED</font>\n**端点** /readyz\n**时间** $(utc_time)" \
			"状态翻转才通知；持续失败$(remind_text)"
		printf 'fail %s %s\n' "$now" "$now" >"$STATE_FILE"
	elif [ "$prev_notified" -eq 0 ] || [ $((now - prev_notified)) -ge "$REMIND_SECONDS" ]; then
		notify_card "服务告警 · readyz 仍失败" "red" \
			"**overseas-retrieval-hub** 仍未就绪\n\n**状态** <font color='red'>FAILED</font>\n**已持续** $(duration_text)\n**端点** /readyz\n**最近检查** $(utc_time)" \
			"$(remind_text)；恢复后自动通知"
		printf 'fail %s %s\n' "$now" "$prev_failure" >"$STATE_FILE"
	fi
elif [ "$prev_status" = "fail" ]; then
	notify_card "服务恢复 · readyz 已恢复" "green" \
		"**overseas-retrieval-hub** 已恢复就绪\n\n**状态** <font color='green'>RECOVERED</font>\n**故障时长** $(duration_text)\n**端点** /readyz\n**恢复时间** $(utc_time)" \
		"本次告警已闭环；后续异常会重新通知"
	printf 'ok %s 0\n' "$now" >"$STATE_FILE"
elif [ ! -f "$STATE_FILE" ]; then
	printf 'ok 0 0\n' >"$STATE_FILE"
fi
