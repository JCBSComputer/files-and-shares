#!/bin/sh
set -eu
APP_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
TARGET_DIR=${CARGO_TARGET_DIR:-${XDG_CACHE_HOME:-$HOME/.cache}/pop-share-manager/cosmic-target}
REMAP_CONFIG=$(/usr/bin/python3 - "$APP_DIR" "$HOME" "$TARGET_DIR" <<'PY'
import json
import sys
project, home, target = sys.argv[1:]
flags = [f"--remap-path-prefix={project}=/src/files-and-shares",
         f"--remap-path-prefix={home}=/home/build",
         f"--remap-path-prefix={target}=/build"]
print("build.rustflags=" + json.dumps(flags))
PY
)
CARGO_TARGET_DIR="$TARGET_DIR" cargo --config "$REMAP_CONFIG" build --manifest-path "$APP_DIR/cosmic-applet/Cargo.toml" --release --locked --offline
install -Dm755 "$TARGET_DIR/release/pop-share-applet" "$APP_DIR/cosmic-applet/bin/pop-share-applet"
printf 'Built cosmic-applet/bin/pop-share-applet\n'
