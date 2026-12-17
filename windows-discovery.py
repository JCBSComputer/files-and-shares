#!/usr/bin/python3
"""Advertise the Samba host to Windows on physical LAN interfaces."""

import os
from pathlib import Path
import shutil
import subprocess
import sys


def samba_setting(name):
    return subprocess.check_output(
        ["testparm", "-s", f"--parameter-name={name}"],
        stderr=subprocess.DEVNULL,
        text=True,
    ).strip()


def lan_interfaces():
    net = Path("/sys/class/net")
    return sorted(
        interface.name
        for interface in net.iterdir()
        if (interface / "device").exists()
    )


def main():
    if subprocess.run(["systemctl", "is-active", "--quiet", "smbd"]).returncode:
        sys.exit("Samba is not running yet.")
    interfaces = lan_interfaces()
    if not interfaces:
        sys.exit("No physical network interface is available.")
    wsdd = shutil.which("wsdd") or str(Path(__file__).with_name("wsdd"))
    if not os.path.isfile(wsdd):
        sys.exit("wsdd is not installed.")
    command = [
        "/usr/bin/python3", wsdd,
        "--hostname", samba_setting("netbios name"),
        "--workgroup", samba_setting("workgroup"),
        "--preserve-case", "--shortlog",
    ]
    for interface in interfaces:
        command.extend(["--interface", interface])
    os.execv(command[0], command)


if __name__ == "__main__":
    main()
