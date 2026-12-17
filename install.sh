#!/bin/sh
set -eu
APP_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
BIN_DIR="$HOME/.local/bin"
LIB_DIR="$HOME/.local/lib/pop-share-manager"
DESKTOP_DIR="$HOME/.local/share/applications"

install -d "$BIN_DIR" "$LIB_DIR" "$DESKTOP_DIR"
install -m 755 "$APP_DIR/pop_share_manager.py" "$LIB_DIR/pop_share_manager.py"
install -m 644 "$APP_DIR/access_controls.py" "$LIB_DIR/access_controls.py"
install -m 755 "$APP_DIR/samba_access_admin.py" "$LIB_DIR/samba_access_admin.py"
install -d "$LIB_DIR/discovery-setup"
install -m 755 "$APP_DIR/install-windows-discovery.sh" "$LIB_DIR/discovery-setup/install-windows-discovery.sh"
install -m 755 "$APP_DIR/windows-discovery.py" "$LIB_DIR/discovery-setup/windows-discovery.py"
install -m 644 "$APP_DIR/windows-discovery.service" "$LIB_DIR/discovery-setup/windows-discovery.service"
install -m 644 "$APP_DIR/wsdd" "$LIB_DIR/discovery-setup/wsdd"
install -m 644 "$APP_DIR/wsdd-copyright" "$LIB_DIR/discovery-setup/wsdd-copyright"
cat > "$BIN_DIR/pop-share-manager" <<EOF
#!/bin/sh
exec /usr/bin/python3 "$LIB_DIR/pop_share_manager.py" "\$@"
EOF
chmod 755 "$BIN_DIR/pop-share-manager"
cat > "$DESKTOP_DIR/com.popos.FileShareManager.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=Files & Shares
Comment=Browse files and manage network shares
Exec=$BIN_DIR/pop-share-manager
Icon=system-file-manager
Terminal=false
Categories=System;Utility;FileTools;
StartupNotify=true
EOF

if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database "$DESKTOP_DIR" >/dev/null 2>&1 || true
fi
printf 'Installed Files & Shares. Find it in the app launcher.\n'
