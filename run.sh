#!/usr/bin/with-contenv bashio
# Start the Med Tracker. Settings come from the add-on Configuration tab.
export TZ_NAME="$(bashio::config 'timezone')"
export NOTIFY_DETAIL="$(bashio::config 'notify_detail')"
export NAG_MINUTES="$(bashio::config 'nag_minutes')"
export NAG_MAX="$(bashio::config 'nag_max')"
export LOW_STOCK_HOUR="$(bashio::config 'low_stock_hour')"
export NOTIFY_SERVICES="$(jq -r '.notify_services // [] | join(",")' /data/options.json)"
export TELEGRAM_CHAT_ID="$(jq -r '.telegram_chat_id // empty' /data/options.json)"
# /data survives restarts and updates and is included in Home Assistant backups.
export MED_DB=/data/meds.db
bashio::log.info "Starting Med Tracker (timezone ${TZ_NAME}, alerts: ${NOTIFY_DETAIL})"
cd /srv
exec /opt/venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8099
