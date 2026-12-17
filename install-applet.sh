#!/bin/sh
set -eu
APP_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
RES_DIR="$APP_DIR/cosmic-applet/resources"
BIN_DIR="$HOME/.local/bin"
DATA_DIR=${XDG_DATA_HOME:-$HOME/.local/share}
APP_ID=org.popshare.FilesShares
APPLET="$APP_DIR/cosmic-applet/bin/pop-share-applet"

if [ "$(uname -m)" != x86_64 ] || [ ! -x "$APPLET" ]; then
    if ! "$APP_DIR/build-applet.sh"; then
        printf 'The offline build failed. Ensure Rust and the cached build dependencies are available.\n' >&2
        exit 1
    fi
fi

"$APP_DIR/install.sh"
temporary=$(mktemp "$BIN_DIR/.pop-share-applet.XXXXXX")
install -m755 "$APPLET" "$temporary"
mv -f "$temporary" "$BIN_DIR/pop-share-applet"
install -Dm644 "$RES_DIR/$APP_ID.svg" "$DATA_DIR/icons/hicolor/scalable/apps/$APP_ID.svg"
install -Dm644 "$RES_DIR/$APP_ID-symbolic.svg" "$DATA_DIR/icons/hicolor/scalable/apps/$APP_ID-symbolic.svg"
install -Dm644 "$RES_DIR/$APP_ID.metainfo.xml" "$DATA_DIR/metainfo/$APP_ID.metainfo.xml"
install -d "$DATA_DIR/applications"
/usr/bin/python3 - "$RES_DIR/$APP_ID.desktop" "$DATA_DIR/applications/$APP_ID.desktop" "$BIN_DIR/pop-share-applet" <<'PY'
import sys
from pathlib import Path
source, destination, executable = sys.argv[1:]
escaped = executable.replace("\\", "\\\\").replace('"', '\\"').replace("`", "\\`").replace("$", "\\$")
desktop = Path(source).read_text(encoding="utf-8")
Path(destination).write_text(desktop.replace("Exec=pop-share-applet", f'Exec="{escaped}"'), encoding="utf-8")
PY
if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database "$DATA_DIR/applications" >/dev/null 2>&1 || true
fi
printf 'Installed Files & Shares. Add it in COSMIC Settings > Desktop > Panel > Configure panel applets > Add applet.\n'
