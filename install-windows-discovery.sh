#!/bin/sh
set -eu
APP_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
LIB_DIR="$HOME/.local/lib/pop-share-manager"
UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"

if systemctl is-active --quiet wsdd || systemctl is-active --quiet wsdd2; then
    printf 'A system Windows discovery service is already running.\n'
    exit 0
fi

install -d "$LIB_DIR" "$UNIT_DIR"
if ! command -v wsdd >/dev/null 2>&1 && [ ! -f "$LIB_DIR/wsdd" ]; then
    temporary=$(mktemp -d)
    trap 'rm -rf "$temporary"' EXIT HUP INT TERM
    (cd "$temporary" && apt-get download wsdd)
    dpkg-deb -x "$temporary"/*.deb "$temporary/unpacked"
    install -m 755 "$temporary/unpacked/usr/bin/wsdd" "$LIB_DIR/wsdd"
    install -m 644 "$temporary/unpacked/usr/share/doc/wsdd/copyright" "$LIB_DIR/wsdd-copyright"
fi
install -m 755 "$APP_DIR/windows-discovery.py" "$LIB_DIR/windows-discovery.py"
install -m 644 "$APP_DIR/windows-discovery.service" "$UNIT_DIR/pop-share-windows-discovery.service"
systemctl --user daemon-reload
systemctl --user enable --now pop-share-windows-discovery.service
systemctl --user restart pop-share-windows-discovery.service
systemctl --user --no-pager --full status pop-share-windows-discovery.service
