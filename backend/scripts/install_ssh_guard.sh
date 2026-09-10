#!/usr/bin/env bash
set -euo pipefail

# Per-source-IP SSH connection guard for the production host.  It deliberately
# leaves authentication policy unchanged, so installing it cannot strand an
# operator who currently relies on password login.  Existing connections are
# not affected; only NEW TCP connections to SSH_PORT enter the guard chain.

CHAIN="MAP_SSH_GUARD"
SERVICE="map-ssh-guard.service"
TARGET="/usr/local/sbin/map-ssh-guard"
SSH_PORT="${SSH_PORT:-22}"
SSH_RATE="${SSH_RATE:-6/minute}"
SSH_BURST="${SSH_BURST:-6}"

require_root() {
  [[ "${EUID:-$(id -u)}" -eq 0 ]] || {
    echo "map ssh guard: root is required" >&2
    exit 1
  }
}

apply_rules() {
  require_root
  iptables -nL "$CHAIN" >/dev/null 2>&1 || iptables -N "$CHAIN"
  iptables -F "$CHAIN"
  iptables -A "$CHAIN" -m hashlimit \
    --hashlimit-name map_ssh_new \
    --hashlimit-mode srcip --hashlimit-srcmask 32 \
    --hashlimit-upto "$SSH_RATE" --hashlimit-burst "$SSH_BURST" \
    -j RETURN
  iptables -A "$CHAIN" -j DROP
  iptables -C INPUT -p tcp --dport "$SSH_PORT" \
    -m conntrack --ctstate NEW -j "$CHAIN" >/dev/null 2>&1 || \
    iptables -I INPUT 1 -p tcp --dport "$SSH_PORT" \
      -m conntrack --ctstate NEW -j "$CHAIN"
}

install_guard() {
  require_root
  install -m 0755 "$0" "$TARGET"
  install -d -m 0755 /etc/systemd/system
  printf '%s\n' \
    '[Unit]' \
    'Description=MAP per-IP SSH new-connection guard' \
    'After=network-online.target docker.service' \
    'Wants=network-online.target' \
    '' \
    '[Service]' \
    'Type=oneshot' \
    "ExecStart=$TARGET apply" \
    'RemainAfterExit=yes' \
    '' \
    '[Install]' \
    'WantedBy=multi-user.target' \
    >"/etc/systemd/system/$SERVICE"
  systemctl daemon-reload
  systemctl enable --now "$SERVICE"
}

remove_guard() {
  require_root
  systemctl disable --now "$SERVICE" >/dev/null 2>&1 || true
  iptables -D INPUT -p tcp --dport "$SSH_PORT" \
    -m conntrack --ctstate NEW -j "$CHAIN" >/dev/null 2>&1 || true
  iptables -F "$CHAIN" >/dev/null 2>&1 || true
  iptables -X "$CHAIN" >/dev/null 2>&1 || true
  rm -f "/etc/systemd/system/$SERVICE" "$TARGET"
  systemctl daemon-reload
}

case "${1:-}" in
  apply) apply_rules ;;
  install) install_guard ;;
  remove) remove_guard ;;
  status)
    systemctl is-enabled "$SERVICE"
    systemctl is-active "$SERVICE"
    iptables -nL "$CHAIN" --line-numbers
    ;;
  *)
    echo "usage: $0 {install|apply|status|remove}" >&2
    exit 2
    ;;
esac
