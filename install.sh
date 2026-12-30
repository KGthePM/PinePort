#!/usr/bin/env bash
# PinePort installer. Safe to re-run: a second run updates the installed copy
# and restarts the service, keeping your PIN and labels.
#
#   ./install.sh              install or update
#   ./install.sh --reset-pin  install/update and choose a new PIN
#   ./install.sh --uninstall  remove everything this script installed
#   pineports-uninstall       same, from anywhere (installed copy of this script)
set -euo pipefail

BIN="$HOME/.local/bin"
CONF="$HOME/.config"
DATA="$HOME/.local/share/pineports"
VENV="$DATA/venv"
UNIT_DIR="$CONF/systemd/user"
PIN_FILE="$CONF/pineports-pin"
SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

say()  { printf '\033[1;32m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m!!\033[0m %s\n' "$*" >&2; }
die()  { printf '\033[1;31mxx\033[0m %s\n' "$*" >&2; exit 1; }

# prompts read from the terminal directly so they still work if stdin is piped
ask_yn() {  # ask_yn "question" -> 0 on yes (default no)
    local a
    read -r -p "$1 [y/N] " a </dev/tty || return 1
    [[ $a == [yY]* ]]
}

# ports-wrapper is ours if it execs pineports; never clobber some other `ports`
is_our_wrapper() { [[ ! -e $1 ]] || grep -q pineports "$1" 2>/dev/null; }

ensure_runtime() {
    python3 -c 'import sys; raise SystemExit(sys.version_info < (3, 11))' ||
        die "PinePort requires Python 3.11 or newer"

    if [[ ! -x $VENV/bin/python ]] ||
       ! "$VENV/bin/python" -c 'import sys; raise SystemExit(sys.version_info < (3, 11))' 2>/dev/null; then
        say "Creating PinePort Python environment"
        mkdir -p "$DATA"
        python3 -m venv --clear "$VENV" ||
            die "could not create a virtual environment (install python3-venv and retry)"
    fi

    if ! "$VENV/bin/python" -c 'import cryptography; from cryptography.hazmat.primitives.kdf.argon2 import Argon2id; Argon2id(salt=b"0"*16,length=16,iterations=1,lanes=1,memory_cost=8).derive(b"x"); ok=tuple(map(int, cryptography.__version__.split(".")[:3])) >= (50,0,2); raise SystemExit(not ok)' 2>/dev/null; then
        say "Installing the PinePort cryptography dependency"
        "$VENV/bin/python" -m pip install --upgrade 'cryptography>=50.0.2' ||
            die "could not install cryptography>=50.0.2"
    fi
}

set_pin() {
    "$VENV/bin/python" "$BIN/pineports" --set-pin </dev/tty
}

uninstall() {
    say "Stopping and removing the pineports service"
    systemctl --user disable --now pineports 2>/dev/null || true
    rm -f "$UNIT_DIR/pineports.service"
    systemctl --user daemon-reload

    rm -f "$BIN/pineports" "$BIN/pineports-docker" "$BIN/pineports-gpu" "$BIN/pineports-uninstall"
    rm -rf "$VENV"
    rmdir "$DATA" 2>/dev/null || true
    say "Removed pineports, pineports-docker, pineports-gpu and pineports-uninstall from $BIN"
    if is_our_wrapper "$BIN/ports"; then rm -f "$BIN/ports"
    else warn "Left $BIN/ports alone (not PinePort's wrapper)"; fi

    if ask_yn "Also delete your PIN, HTTPS identity, labels, port history, paired PCs and dashboard settings in $CONF?"; then
        rm -f "$PIN_FILE" "$CONF/pineports-labels.conf" \
              "$CONF/pineports-auto-update" "$CONF/pineports-ui.json" "$CONF/pineports-update-status.json" \
              "$CONF/pineports-seen.json" "$CONF/pineports-seen.json.tmp" \
              "$CONF/pineports-ca.key" "$CONF/pineports-ca.crt" \
              "$CONF/pineports-tls.key" "$CONF/pineports-tls.crt" \
              "$CONF/pineports-hubs.json" "$CONF/pineports-fleet.json" "$CONF/pineports-hub-log.json"
        say "Config deleted"
    else
        say "Kept config in $CONF/pineports-*"
    fi

    if [[ $(loginctl show-user "$USER" -p Linger --value 2>/dev/null) == yes ]] &&
       ask_yn "Turn off linger? (only if nothing else of yours needs to run while logged out)"; then
        loginctl disable-linger "$USER" && say "Linger off"
    fi
    say "PinePort uninstalled"
}

deploy_files() (
    local bin_stage unit_stage="" file status unit_replaced=0
    local files=(pineports-docker pineports-gpu pineports-uninstall pineports)
    local replaced=()
    bin_stage=$(mktemp -d "$BIN/.pineports.XXXXXX")
    restore_file() {
        if [[ -e $1 || -L $1 ]]; then mv -fT -- "$1" "$2"
        else rm -f -- "$2"; fi
    }
    cleanup() {
        status=$?
        set +e
        if (( status != 0 )); then
            for file in "${replaced[@]}"; do
                restore_file "$bin_stage/old/$file" "$BIN/$file"
            done
            if (( unit_replaced )); then
                restore_file "$unit_stage/old" "$UNIT_DIR/pineports.service"
                systemctl --user daemon-reload
            fi
        fi
        rm -rf -- "$bin_stage"
        if [[ -n $unit_stage ]]; then rm -rf -- "$unit_stage"; fi
        exit "$status"
    }
    trap cleanup EXIT
    unit_stage=$(mktemp -d "$UNIT_DIR/.pineports.XXXXXX")
    mkdir "$bin_stage/old"

    install -m 755 "$SRC/pineports-docker" "$SRC/pineports-gpu" "$bin_stage/"
    # Keep installed commands on the private environment with cryptography.
    { printf '#!%s\n' "$VENV/bin/python"; tail -n +2 "$SRC/pineports"; } > "$bin_stage/pineports"
    chmod 755 "$bin_stage/pineports"
    install -m 755 "$SRC/install.sh" "$bin_stage/pineports-uninstall"
    if is_our_wrapper "$BIN/ports"; then
        install -m 755 "$SRC/ports-wrapper" "$bin_stage/ports"
        files+=(ports)
    else warn "$BIN/ports already exists and isn't PinePort's — skipped the 'ports' alias"; fi
    install -m 644 "$SRC/systemd/pineports.service" "$unit_stage/"

    for file in "${files[@]}"; do
        if [[ -e $BIN/$file || -L $BIN/$file ]]; then
            cp -a -- "$BIN/$file" "$bin_stage/old/$file"
        fi
    done
    # Keep the previous main copy for the updater's auto-rollback.
    if [[ -s $BIN/pineports ]]; then cp -a -- "$BIN/pineports" "$BIN/.pineports.prev"; fi
    if [[ -e $UNIT_DIR/pineports.service || -L $UNIT_DIR/pineports.service ]]; then
        cp -a -- "$UNIT_DIR/pineports.service" "$unit_stage/old"
    fi
    for file in "${files[@]}"; do
        mv -fT -- "$bin_stage/$file" "$BIN/$file"
        replaced+=("$file")
    done
    mv -fT -- "$unit_stage/pineports.service" "$UNIT_DIR/pineports.service"
    unit_replaced=1
    systemctl --user daemon-reload
)

do_install() {
    local reset_pin=$1 mode=$2
    command -v python3   >/dev/null || die "python3 is required"
    command -v systemctl >/dev/null || die "systemd is required for the web dashboard"
    for f in pineports pineports-docker pineports-gpu ports-wrapper systemd/pineports.service config/pineports-labels.conf; do
        [[ -f $SRC/$f ]] || die "missing $f — run this from a PinePort checkout"
    done
    if [[ $mode == update && ! -s $PIN_FILE ]]; then
        die "the dashboard PIN is missing; run ./install.sh to set it"
    fi
    ensure_runtime

    mkdir -p "$BIN" "$UNIT_DIR" "$CONF"
    # Labels are yours to edit: seed the example once, never overwrite.
    [[ -f $CONF/pineports-labels.conf ]] || cp "$SRC/config/pineports-labels.conf" "$CONF/"

    say "Installing to $BIN"
    deploy_files

    # The dashboard queues its own restart once installation completes.
    if [[ $mode == update ]]; then return; fi
    if [[ ! -s $PIN_FILE || $reset_pin == 1 ]]; then set_pin
    else say "Keeping existing PIN (use --reset-pin to change it)"; fi

    say "Starting the web dashboard service"
    systemctl --user enable pineports >/dev/null 2>&1
    systemctl --user restart pineports   # restart, not start, so updates take effect

    # linger: start the service at boot and keep it up while you're logged out
    if [[ $(loginctl show-user "$USER" -p Linger --value 2>/dev/null) != yes ]]; then
        if loginctl enable-linger "$USER" 2>/dev/null; then
            say "Enabled linger: the dashboard now runs at boot, even when you're logged out"
        else
            warn "Couldn't enable linger; the dashboard will only run while you're logged in."
            warn "To fix: sudo loginctl enable-linger $USER"
        fi
    fi

    sleep 1
    systemctl --user is-active --quiet pineports ||
        die "service failed to start — see: journalctl --user -u pineports -n 30"

    case ":$PATH:" in *":$BIN:"*) ;; *)
        warn "$BIN is not on your PATH. Add this to ~/.bashrc (or your shell's rc):"
        warn "  export PATH=\"\$HOME/.local/bin:\$PATH\"" ;;
    esac

    if ! sudo -n /usr/bin/ss -tulpn >/dev/null 2>&1; then
        echo
        echo "Optional: to see and kill root-owned services, add this sudoers rule"
        echo "(sudo visudo -f /etc/sudoers.d/pineports):"
        echo "  $USER ALL=(root) NOPASSWD: /usr/bin/ss -tulpn, /usr/bin/kill"
    fi

    echo
    say "Done. Dashboard: https://$(hostname):6310"
    local ip; ip=$(hostname -I 2>/dev/null | awk '{print $1}')
    if [[ -n $ip ]]; then say "      or:        https://$ip:6310"; fi
    say "Local CA certificate: $CONF/pineports-ca.crt"
    say "CLI: pineports   |   kill: pineports kill <port>"
}

# the copy in ~/.local/bin only uninstalls; installing needs the repo files
if [[ $(basename "$0") == pineports-uninstall ]]; then
    case "${1:-}" in
        ""|--uninstall) uninstall; exit ;;
        -h|--help)      echo "pineports-uninstall: remove PinePort"; exit ;;
        *)              die "pineports-uninstall only uninstalls; run ./install.sh from a PinePort checkout to install" ;;
    esac
fi

case "${1:-}" in
    "")          do_install 0 interactive ;;
    --reset-pin) do_install 1 interactive ;;
    --update)    do_install 0 update ;;
    --uninstall) uninstall ;;
    -h|--help)   sed -n '2,7p' "$0" | sed 's/^# \{0,1\}//' ;;
    *)           die "unknown option: $1 (try --help)" ;;
esac
