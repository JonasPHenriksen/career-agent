#!/bin/bash
# Load or offload Career Agent on the home server, keeping every file.
#
#   ./load-offload.sh status         what is on right now; changes nothing
#   ./load-offload.sh offload        switch it off: the app, its login page and its login container
#                                    stop and stay off after a reboot, and port 8484 is closed
#   ./load-offload.sh offload --now  the same while a task is running (it goes back in the queue)
#   ./load-offload.sh load           switch it back on, as it was: https://dietpi-laptop:8484
#
# Offloaded, the app only sits on disk. Nothing is deleted: the checkout, the data folder
# (database, files, notes, the app's own Claude token) and the units in /etc/systemd/system
# stay, and the server's weekly backup keeps taking them. service-watch expects the login
# container only while career-agent.service is enabled, so neither direction sets off a push.
# How the pieces are made and why: host-maintenance's README, "Career Agent".
#
# Uses sudo (systemctl, docker, ufw). Safe to run twice: a step already done is left alone.
#
# Environment (tests): CAREER_AGENT_DATA, CAREER_AGENT_COMPOSE, WAIT_SECONDS, and PATH for
# fake sudo, systemctl, docker, ufw and curl.

set -euo pipefail

APP=career-agent.service
LOGIN_PAGE=career-agent-login-page.service
CONTAINER=career-agent-login
CHECKOUT=$(cd "$(dirname "$0")" && pwd)
DATA="${CAREER_AGENT_DATA:-/home/dietpi/career-agent-data}"
COMPOSE="${CAREER_AGENT_COMPOSE:-/home/dietpi/host-maintenance/career-agent/compose.yaml}"
PORT=8484
RULE=(from 192.168.0.0/24 to any port "$PORT" proto tcp)
# Open for checks without the proxy's secret, and it does not count as someone using the app.
QUEUE=http://127.0.0.1:8765/api/queue
URL="https://dietpi-laptop:$PORT"
WAIT_SECONDS="${WAIT_SECONDS:-90}"

die() { echo "load-offload: $*" >&2; exit 1; }

rule_present() {
    local out
    out=$(sudo ufw status)
    grep -qE "^$PORT/tcp[[:space:]]+ALLOW[[:space:]]+192\.168\.0\.0/24" <<< "$out"
}

container_status() {
    local s
    s=$(sudo docker ps -a --filter "name=^${CONTAINER}\$" --format '{{.Status}}')
    echo "${s:-removed}"
}

unit_state() {
    echo "$(systemctl is-enabled "$1" 2>/dev/null || true), $(systemctl is-active "$1" 2>/dev/null || true)"
}

status() {
    local app login container port
    app=$(unit_state "$APP")
    login=$(unit_state "$LOGIN_PAGE")
    container=$(container_status)
    if rule_present; then port="open to the home network"; else port="closed"; fi
    printf '  %-50s %s\n' "the app ($APP)" "$app" \
        "its login page ($LOGIN_PAGE)" "$login" \
        "its login container ($CONTAINER)" "$container" \
        "port $PORT in the firewall" "$port"
    if [ "$app" = "enabled, active" ] && [ "$login" = "enabled, active" ] && [[ $container == Up* ]] \
        && [ "$port" != closed ]; then
        echo "Career Agent is loaded: $URL"
    elif [[ $app == disabled* ]] && [[ $login == disabled* ]] && [ "$container" = removed ] \
        && [ "$port" = closed ]; then
        echo "Career Agent is offloaded: it only sits on disk."
    else
        echo "Career Agent is partly loaded: run $0 load or $0 offload to finish."
    fi
}

offload() {
    local now=${1:-} running
    [ -z "$now" ] || [ "$now" = --now ] || die "unknown option $now (only --now)"
    if systemctl is-active --quiet "$APP"; then
        running=$(curl -s --max-time 10 "$QUEUE" | grep -o '"running": *[0-9]*' | grep -o '[0-9]*$' || true)
        if [ "${running:-0}" != 0 ] && [ "$now" != --now ]; then
            die "a task is running. Wait for it, or: $0 offload --now (it goes back in the queue for the next load)"
        fi
    fi
    # The units first: from the moment the app's unit is disabled, service-watch no longer
    # expects the container.
    sudo systemctl disable --now "$APP" "$LOGIN_PAGE"
    # Removed, not only stopped: the weekly job pulls and starts every project that
    # `docker compose ls -a` lists, stopped ones included.
    sudo docker compose -f "$COMPOSE" down
    if rule_present; then sudo ufw delete allow "${RULE[@]}"; fi
    echo
    status
}

load() {
    [ -x "$CHECKOUT/.venv/bin/python" ] || die "no virtualenv in $CHECKOUT: run ~/.local/bin/uv sync --frozen there first"
    # Started on an empty folder, the app would make a new, empty database there.
    [ -f "$DATA/career.db" ] || die "no database in $DATA: put the data back (or restore it) before loading"
    [ -f "$COMPOSE" ] || die "no $COMPOSE: the login's setup is in host-maintenance"
    [ -e "$(dirname "$COMPOSE")/proxy.env" ] || die "no proxy.env next to $COMPOSE: neither the app nor its login starts without it"
    if ! rule_present; then sudo ufw allow "${RULE[@]}" comment 'Career Agent'; fi
    # The container before the units: service-watch expects it from the moment the app's unit
    # is enabled.
    sudo docker compose -f "$COMPOSE" up -d
    sudo systemctl enable --now "$LOGIN_PAGE" "$APP"
    local i
    for ((i = 0; i < WAIT_SECONDS; i++)); do
        curl -sf --max-time 2 "$QUEUE" > /dev/null && break
        sleep 1
    done
    echo
    status
    curl -sf --max-time 2 "$QUEUE" > /dev/null \
        || die "the app has not answered on 127.0.0.1:8765 within $WAIT_SECONDS s. Look: journalctl -u $APP"
}

case "${1:-}" in
    status) status ;;
    offload) offload "${2:-}" ;;
    load) load ;;
    *) sed -n '2,8p' "$0" | sed 's/^# \{0,1\}//'; exit 2 ;;
esac
