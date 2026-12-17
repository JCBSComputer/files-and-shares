#!/bin/sh
set -eu
APP_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
TARGET_DIR=${CARGO_TARGET_DIR:-${XDG_CACHE_HOME:-$HOME/.cache}/pop-share-manager/cosmic-target}
CARGO_TARGET_DIR="$TARGET_DIR" cargo build --manifest-path "$APP_DIR/cosmic-applet/Cargo.toml" --release --locked
install -Dm755 "$TARGET_DIR/release/pop-share-applet" "$APP_DIR/cosmic-applet/bin/pop-share-applet"
printf 'Built %s\n' "$APP_DIR/cosmic-applet/bin/pop-share-applet"
