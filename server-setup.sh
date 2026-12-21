#!/usr/bin/env bash
set -euo pipefail

app_dir=/opt/translatebot
data_dir=/var/lib/translatebot
config_dir=/etc/translatebot
source_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"

if [[ "$EUID" -ne 0 ]]; then
    echo "Run this script with sudo."
    exit 1
fi

prepare() {
    apt-get update
    DEBIAN_FRONTEND=noninteractive apt-get install -y ca-certificates curl python3 python3-venv
    getent passwd translatebot >/dev/null || useradd --system --user-group --home-dir "$data_dir" --shell /usr/sbin/nologin translatebot
    install -d -m 0755 "$app_dir"
    install -d -m 0750 -o translatebot -g translatebot "$data_dir"
    install -d -m 0700 "$config_dir"
    install -m 0644 "$source_dir"/{bot.py,speech.py,cloud_ai.py,voice-models.json,requirements.txt} "$app_dir/"
    python3 -m venv "$app_dir/.venv"
    "$app_dir/.venv/bin/python" -m pip install -r "$app_dir/requirements.txt"

    if ! command -v ollama >/dev/null; then
        local installer
        installer="$(mktemp)"
        curl --fail --silent --show-error --location https://ollama.com/install.sh -o "$installer"
        OLLAMA_VERSION=0.40.23 sh "$installer"
        rm -f -- "$installer"
    fi
    install -d /etc/systemd/system/ollama.service.d
    cat >/etc/systemd/system/ollama.service.d/translatebot.conf <<'EOF'
[Service]
Environment="OLLAMA_HOST=127.0.0.1:11434"
Environment="OLLAMA_NO_CLOUD=1"
Environment="OLLAMA_NUM_PARALLEL=1"
EOF
    systemctl daemon-reload
    systemctl enable --now ollama
    systemctl restart ollama
    for _ in {1..60}; do
        if curl --fail --silent http://127.0.0.1:11434/api/version >/dev/null; then
            break
        fi
        sleep 1
    done
    curl --fail --silent --show-error http://127.0.0.1:11434/api/version >/dev/null
    ollama pull qwen3.5:4b

    cat >/etc/systemd/system/translatebot.service <<'EOF'
[Unit]
Description=TranslateBot for Telegram
After=network-online.target ollama.service
Wants=network-online.target
Requires=ollama.service

[Service]
Type=simple
User=translatebot
Group=translatebot
WorkingDirectory=/opt/translatebot
EnvironmentFile=/etc/translatebot/token.env
Environment=TRANSLATEBOT_VOICE_DIR=/var/lib/translatebot/voices
Environment=TRANSLATEBOT_STATE_FILE=/var/lib/translatebot/running.json
Environment=PYTHONUTF8=1
Environment=PYTHONDONTWRITEBYTECODE=1
ExecStart=/opt/translatebot/.venv/bin/python -u /opt/translatebot/bot.py
Restart=on-failure
RestartSec=10
NoNewPrivileges=true
PrivateTmp=true
ProtectHome=true
ProtectSystem=strict
ReadWritePaths=/var/lib/translatebot
UMask=0077

[Install]
WantedBy=multi-user.target
EOF
    systemctl daemon-reload
    runuser -u translatebot -- "$app_dir/.venv/bin/python" -c "import sys;sys.path.insert(0, '/opt/translatebot');import bot;from speech import CATALOG;print('Installed',len(CATALOG),'voices')"
    echo "Server dependencies and model are ready. Start the bot only after stopping the laptop copy."
}

activate() {
    test -f /etc/systemd/system/translatebot.service
    local token
    read -r -s -p "Telegram BotFather token: " token
    echo
    if [[ ! "$token" =~ ^[0-9]+:[A-Za-z0-9_-]+$ ]]; then
        echo "Invalid token format."
        exit 1
    fi
    if ! TELEGRAM_BOT_TOKEN="$token" "$app_dir/.venv/bin/python" - <<'PY'
import os
import httpx
try:
    response = httpx.get("https://api.telegram.org/bot" + os.environ["TELEGRAM_BOT_TOKEN"] + "/getMe", timeout=15)
    response.raise_for_status()
    user = response.json()["result"]["username"]
    print("Telegram confirmed bot:", user)
except (httpx.HTTPError, KeyError, ValueError):
    raise SystemExit(1)
PY
    then
        echo "Telegram did not confirm the token."
        exit 1
    fi
    umask 077
    printf 'TELEGRAM_BOT_TOKEN=%s\n' "$token" >"$config_dir/token.env"
    unset token
    systemctl stop translatebot
    rm -f -- "$data_dir/running.json"
    systemctl enable --now translatebot
    for _ in {1..30}; do
        if test -s "$data_dir/running.json" && systemctl is-active --quiet translatebot; then
            echo "TranslateBot is active."
            return
        fi
        sleep 1
    done
    echo "Startup has not been confirmed. Check journalctl -u translatebot."
    exit 1
}

case "${1:-}" in
    prepare) prepare ;;
    activate) activate ;;
    *) echo "Usage: sudo bash server-setup.sh prepare|activate"; exit 2 ;;
esac
