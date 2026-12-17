"""Install the bundled manager in a versioned host directory."""

import base64
import hashlib
import io
import os
from pathlib import Path
import shutil
import sys
import tempfile
import zipfile


FILES = (
    "pop_share_manager.py",
    "access_controls.py",
    "samba_access_admin.py",
    "windows-discovery.py",
    "windows-discovery.service",
    "install-windows-discovery.sh",
    "wsdd",
    "wsdd-copyright",
)


def main():
    payload = base64.b64decode(sys.argv[1], validate=True)
    parent = Path.home() / ".local/share/pop-share-manager-flatpak"
    parent.mkdir(parents=True, exist_ok=True)
    destination = parent / hashlib.sha256(payload).hexdigest()
    if not destination.is_dir():
        temporary = Path(tempfile.mkdtemp(dir=parent))
        try:
            with zipfile.ZipFile(io.BytesIO(payload)) as archive:
                for name in FILES:
                    target = temporary / name
                    target.write_bytes(archive.read(name))
                    target.chmod(0o700 if name.endswith((".sh", ".py")) else 0o600)
            try:
                os.rename(temporary, destination)
            except OSError:
                if not destination.is_dir():
                    raise
        finally:
            if temporary.exists():
                shutil.rmtree(temporary)
    print(destination / "pop_share_manager.py")


if __name__ == "__main__":
    main()
