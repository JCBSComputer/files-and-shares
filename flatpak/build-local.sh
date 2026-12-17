#!/bin/sh
set -eu
PROJECT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
VERSION=1.0.0
APP_ID=org.popshare.FilesSharesFlatpak
DEST=${1:-"$PROJECT/dist/files-and-shares-$VERSION"}
if [ -e "$DEST" ]; then
    printf 'Output already exists: %s\nChoose a new output directory.\n' "$DEST" >&2
    exit 1
fi
DEST=$(/usr/bin/python3 -c 'import pathlib,sys; print(pathlib.Path(sys.argv[1]).resolve())' "$DEST")
WORK=$(mktemp -d)
cleanup() {
    if [ -d "$WORK/gnupg" ]; then
        gpgconf --homedir "$WORK/gnupg" --kill gpg-agent >/dev/null 2>&1 || true
    fi
    rm -rf -- "$WORK"
}
trap cleanup EXIT
trap 'exit 1' HUP INT TERM

TARGET_DIR=${CARGO_TARGET_DIR:-${XDG_CACHE_HOME:-$HOME/.cache}/pop-share-manager/cosmic-target}
REMAP_CONFIG=$(/usr/bin/python3 - "$PROJECT" "$HOME" "$TARGET_DIR" <<'PY'
import json
import sys
project, home, target = sys.argv[1:]
flags = [f"--remap-path-prefix={project}=/src/files-and-shares",
         f"--remap-path-prefix={home}=/home/build",
         f"--remap-path-prefix={target}=/build"]
print("build.rustflags=" + json.dumps(flags))
PY
)
CARGO_TARGET_DIR="$TARGET_DIR" cargo --config "$REMAP_CONFIG" build --manifest-path "$PROJECT/cosmic-applet/Cargo.toml" \
    --release --locked --offline --features flatpak
flatpak build-init --arch=x86_64 "$WORK/build" "$APP_ID" org.freedesktop.Sdk org.freedesktop.Platform 25.08
install -Dm755 "$TARGET_DIR/release/pop-share-applet" "$WORK/build/files/libexec/pop-share-applet"
install -Dm755 "$PROJECT/flatpak/pop-share-applet" "$WORK/build/files/bin/pop-share-applet"
/usr/bin/python3 -B "$PROJECT/flatpak/prepare-data.py" "$PROJECT" "$WORK/build" "$APP_ID" "$VERSION" "$(date -u +%F)"
flatpak build-finish --command=pop-share-applet --share=ipc --socket=wayland --device=dri \
    --talk-name=org.freedesktop.Flatpak --filesystem=xdg-config/cosmic:ro "$WORK/build"

flatpak run --filesystem="$WORK" --command=appstreamcli org.freedesktop.Sdk//25.08 \
    compose --no-net --prefix=/ --origin=flatpak --result-root="$WORK/compose" "$WORK/build/files"
CATALOG="$WORK/build/files/share/app-info"
install -Dm644 "$WORK/compose/share/swcatalog/xml/flatpak.xml.gz" "$CATALOG/xmls/$APP_ID.xml.gz"
for size in 64x64 128x128; do
    install -Dm644 "$WORK/compose/share/swcatalog/icons/flatpak/$size/$APP_ID.png" \
        "$CATALOG/icons/flatpak/$size/$APP_ID.png"
done

mkdir -m 700 "$WORK/gnupg"
gpg --homedir "$WORK/gnupg" --batch --passphrase '' --quick-generate-key \
    'Files & Shares local repository <files-shares@localhost>' rsa3072 sign 0
KEY=$(gpg --homedir "$WORK/gnupg" --batch --with-colons --list-secret-keys | awk -F: '$1 == "fpr" {print $10; exit}')
mkdir -p "$WORK/output"
gpg --homedir "$WORK/gnupg" --batch --export "$KEY" > "$WORK/public.gpg"
flatpak build-export --arch=x86_64 --gpg-sign="$KEY" --gpg-homedir="$WORK/gnupg" \
    --update-appstream \
    "$WORK/output/repo" "$WORK/build" stable
flatpak build-update-repo --gpg-sign="$KEY" --gpg-homedir="$WORK/gnupg" \
    --title='Files & Shares (local)' --default-branch=stable "$WORK/output/repo"
REPO_URL=$(/usr/bin/python3 -c 'import pathlib,sys; print((pathlib.Path(sys.argv[1])/"repo").as_uri())' "$DEST")
/usr/bin/python3 - "$WORK/public.gpg" "$REPO_URL" "$WORK/output/files-and-shares.flatpakrepo" <<'PY'
import base64
from pathlib import Path
import sys
key, url, output = sys.argv[1:]
Path(output).write_text(
    "[Flatpak Repo]\nTitle=Files & Shares (local)\n"
    f"Url={url}\nGPGKey={base64.b64encode(Path(key).read_bytes()).decode()}\n"
)
PY
flatpak build-bundle --arch=x86_64 --repo-url="$REPO_URL" --gpg-keys="$WORK/public.gpg" \
    "$WORK/output/repo" "$WORK/output/files-and-shares-$VERSION-x86_64.flatpak" "$APP_ID" stable
mkdir -p "$(dirname -- "$DEST")"
mv -- "$WORK/output" "$DEST"
printf 'Import file: %s/files-and-shares.flatpakrepo\n' "$DEST"
