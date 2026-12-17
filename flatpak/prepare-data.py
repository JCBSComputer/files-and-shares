"""Prepare the manager payload and COSMIC desktop metadata for Flatpak."""

import base64
import io
from pathlib import Path
import shutil
import sys
import xml.etree.ElementTree as ET
import zipfile

from bootstrap import FILES


def main():
    project, build, app_id, version, date = sys.argv[1:]
    project, build = Path(project), Path(build)
    files = build / "files"
    share = files / "share"
    data = share / "pop-share-manager"
    data.mkdir(parents=True, exist_ok=True)
    payload = io.BytesIO()
    with zipfile.ZipFile(payload, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for name in FILES:
            archive.writestr(name, (project / name).read_bytes())
    (data / "manager.b64").write_bytes(base64.b64encode(payload.getvalue()))
    shutil.copy(project / "flatpak/bootstrap.py", data / "bootstrap.py")

    resources = project / "cosmic-applet/resources"
    native_id = "org.popshare.FilesShares"
    applications = share / "applications"
    metainfo = share / "metainfo"
    icons = share / "icons/hicolor/scalable/apps"
    for directory in (applications, metainfo, icons):
        directory.mkdir(parents=True, exist_ok=True)
    desktop = (resources / f"{native_id}.desktop").read_text()
    (applications / f"{app_id}.desktop").write_text(desktop.replace(native_id, app_id))
    for suffix in (".svg", "-symbolic.svg"):
        shutil.copy(resources / f"{native_id}{suffix}", icons / f"{app_id}{suffix}")
    tree = ET.parse(resources / f"{native_id}.metainfo.xml")
    component = tree.getroot()
    component.find("id").text = app_id
    component.find("launchable").text = f"{app_id}.desktop"
    releases = ET.SubElement(component, "releases")
    ET.SubElement(releases, "release", version=version, date=date)
    tree.write(metainfo / f"{app_id}.metainfo.xml", encoding="utf-8", xml_declaration=True)


if __name__ == "__main__":
    main()
