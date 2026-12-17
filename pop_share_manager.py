#!/usr/bin/python3
"""A small GTK file browser and SMB share manager for Pop!_OS."""

from __future__ import annotations

import json
import grp
import ipaddress
import os
import pwd
import posixpath
import re
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gio, GLib, Gtk


APP_ID = "com.popos.FileShareManager"
APP_NAME = "Files & Shares"
CONFIG_DIR = Path(GLib.get_user_config_dir()) / "pop-share-manager"
LOCATIONS_FILE = CONFIG_DIR / "locations.json"
CACHE_FILE = Path(GLib.get_user_cache_dir()) / "pop-share-manager" / "user-shares.json"
AUTH_NOTE = "User shares require authorization. Choose Refresh all shares to view the current list."
AGENT = "/usr/lib/policykit-1-gnome/polkit-gnome-authentication-agent-1"
SPECIAL_SHARES = {"global", "printers", "print$", "ipc$"}


def human_size(value: int) -> str:
    units = ("B", "KB", "MB", "GB", "TB")
    size = float(value)
    for unit in units:
        if size < 1024 or unit == units[-1]:
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} TB"


def parse_usershares(text: str) -> list[dict[str, str]]:
    shares: list[dict[str, str]] = []
    current: dict[str, str] | None = None
    for raw_line in text.splitlines():
        line = raw_line.strip()
        match = re.fullmatch(r"\[([^\]]+)\]", line)
        if match:
            if current and current.get("path"):
                shares.append(current)
            current = {"name": match.group(1), "kind": "usershare"}
            continue
        if current and "=" in line:
            key, value = (part.strip() for part in line.split("=", 1))
            current[key.lower()] = value
    if current and current.get("path"):
        shares.append(current)
    return shares


def parse_smb_config(text: str) -> list[dict[str, str]]:
    shares: list[dict[str, str]] = []
    current: dict[str, str] | None = None
    defaults: dict[str, str] = {}
    inherited = {"read only", "guest ok", "guest only", "valid users", "invalid users", "read list", "write list"}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        match = re.fullmatch(r"\[([^\]]+)\]", line)
        if match:
            if current and current["name"].casefold() == "global":
                defaults = {key: value for key, value in current.items() if key in inherited}
            if current and current.get("name", "").casefold() not in SPECIAL_SHARES:
                if current.get("path") or current["name"].casefold() == "homes":
                    shares.append({**defaults, **current})
            current = {"name": match.group(1), "kind": "configured"}
            continue
        if current and "=" in line:
            key, value = (part.strip() for part in line.split("=", 1))
            current[key.lower()] = value
    if current and current.get("name", "").casefold() not in SPECIAL_SHARES:
        if current.get("path") or current["name"].casefold() == "homes":
            shares.append({**defaults, **current})
    return shares


def windows_discovery_info() -> dict:
    """Report discovery state and actions available without administrator access."""
    def unit_state(unit: str, user: bool = False) -> dict:
        command = ["systemctl", *(["--user"] if user else []), "show",
                   "--property=LoadState", "--property=ActiveState", unit]
        result = subprocess.run(command, capture_output=True, text=True, timeout=3)
        if result.returncode:
            return {}
        return dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)

    try:
        user = unit_state("pop-share-windows-discovery.service", True)
        if user.get("ActiveState") == "active":
            return {"status": "running", "action": ""}
        system = [unit_state("wsdd.service"), unit_state("wsdd2.service")]
        if any(unit.get("ActiveState") == "active" for unit in system):
            return {"status": "running", "action": ""}
        if user.get("LoadState") == "loaded":
            return {"status": "stopped", "action": "start"}
        if any(unit.get("LoadState") == "loaded" for unit in system):
            return {"status": "stopped", "action": ""}
        if not user:
            return {"status": "unavailable", "action": ""}
        return {"status": "not installed", "action": "setup"}
    except (OSError, subprocess.SubprocessError):
        return {"status": "unavailable", "action": ""}


def server_network_info() -> dict:
    """Find LAN IPv4 addresses without advertising container and tunnel interfaces."""
    addresses = []
    ip = shutil.which("ip")
    if ip:
        try:
            def ip_json(*args: str) -> list:
                result = subprocess.run([ip, "-j", "-4", *args], capture_output=True, text=True,
                                        timeout=3, check=True)
                value = json.loads(result.stdout)
                return value if isinstance(value, list) else []

            routes = ip_json("route", "show", "default")
            metrics = {}
            for route in routes:
                if route.get("dev"):
                    metrics[route["dev"]] = min(metrics.get(route["dev"], 2**31), int(route.get("metric", 0)))
            excluded = ("lo", "docker", "veth", "br-", "virbr", "lxc", "cni", "podman",
                        "tun", "tap", "wg", "tailscale", "zt")
            for interface in ip_json("address", "show", "up"):
                name = interface.get("ifname", "")
                physical = os.path.exists(f"/sys/class/net/{name}/device")
                if not name or name.startswith(excluded) or not (physical or name in metrics):
                    continue
                for item in interface.get("addr_info", []):
                    if item.get("family") != "inet" or item.get("scope") != "global":
                        continue
                    try:
                        address = ipaddress.IPv4Address(item["local"])
                    except (KeyError, ipaddress.AddressValueError):
                        continue
                    if not address.is_loopback and not address.is_link_local and not address.is_multicast:
                        addresses.append({"address": str(address), "interface": name})
            addresses.sort(key=lambda item: (metrics.get(item["interface"], 2**31), item["interface"], item["address"]))
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
    samba_name, workgroup, ports = "", "", "445 139"
    testparm = shutil.which("testparm")
    if testparm:
        try:
            result = subprocess.run([testparm, "-s", "-v", "--suppress-prompt", "/etc/samba/smb.conf"],
                                    capture_output=True, text=True, timeout=3, check=True)
            global_section = result.stdout.partition("[global]")[2].split("[", 1)[0]
            settings = {}
            for line in global_section.splitlines():
                if "=" in line:
                    key, value = (part.strip() for part in line.split("=", 1))
                    settings[key.casefold()] = value
            samba_name = settings.get("netbios name", "")
            workgroup = settings.get("workgroup", "")
            ports = settings.get("smb ports", ports)
        except (OSError, subprocess.SubprocessError):
            pass
    port_numbers = [int(port) for port in ports.split() if port.isdigit() and 0 < int(port) <= 65535]
    port = 445 if 445 in port_numbers else next(iter(port_numbers), 445)
    try:
        username = pwd.getpwuid(os.getuid()).pw_name
    except KeyError:
        username = ""
    return {"hostname": socket.gethostname(), "samba_name": samba_name, "workgroup": workgroup,
            "port": port, "username": username, "addresses": addresses,
            "windows_discovery": windows_discovery_info()}


def simple_share_acl(acl: str) -> tuple[str, str] | None:
    """Return a single principal and its permissions, including qualified names."""
    match = re.fullmatch(r"([^,:]+):([RF]),?", acl.strip(), re.IGNORECASE)
    return (match.group(1), match.group(2).upper()) if match else None


def samba_user_sid(username: str) -> str:
    """Resolve the Samba SID used by authenticated sessions for this account."""
    try:
        result = subprocess.run(["/usr/bin/net", "lookup", "name", username],
                                capture_output=True, text=True, timeout=5)
        match = re.match(r"^(S-1-5-21(?:-\d+){4})\s+1\s+\(User\)", result.stdout.strip())
        return match.group(1) if result.returncode == 0 and match else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def samba_bool_setting(name: str) -> bool | None:
    try:
        result = subprocess.run(
            ["/usr/bin/testparm", "-s", f"--parameter-name={name}", "/etc/samba/smb.conf"],
            capture_output=True, text=True, timeout=3, check=True,
        )
        value = result.stdout.strip().casefold()
        return {"yes": True, "true": True, "no": False, "false": False}.get(value)
    except (OSError, subprocess.SubprocessError):
        return None


def share_connection_details(share: dict[str, str], server: dict) -> dict:
    name = share["name"]
    hosts = list(server["addresses"])
    hostname = server["hostname"]
    if hostname:
        hosts.append({"address": hostname, "interface": "Hostname"})
    samba_name = server.get("samba_name", "")
    if samba_name and samba_name.casefold() != hostname.casefold():
        hosts.append({"address": samba_name, "interface": "Samba name"})
    port = server.get("port", 445)
    port_suffix = "" if port == 445 else f":{port}"
    connections = [] if name.casefold() == "homes" and share.get("kind") == "configured" else [
        {**host, "smb": f"smb://{host['address']}{port_suffix}/{quote(name, safe='')}",
         "windows": f"\\\\{host['address']}\\{name}" if port == 445 else ""}
        for host in hosts
    ]
    yes = lambda value: value.strip().casefold() in {"yes", "y", "true", "1"}
    acl = share.get("usershare_acl", "")
    simple = None
    if share.get("kind") == "usershare":
        simple = simple_share_acl(acl)
        access = ("Read-only" if simple[1] == "R" else "Read/write") if simple else "Controlled by share ACL"
    else:
        access = "Read-only" if yes(share.get("read only", "yes")) else "Read/write"
    guest = yes(share.get("guest_ok", share.get("guest ok", "no")))
    guest_only = yes(share.get("guest only", "no"))
    details = {
        "connections": connections,
        "access": access,
        "allowed_users": share.get("valid users", "") or (
            server.get("username", "") if simple and simple[0] == server.get("username_sid") else
            simple[0] if simple and simple[0].casefold() not in {"everyone", "s-1-1-0"} else
            "Any permitted Samba account"
        ),
        "invalid_users": share.get("invalid users", ""),
        "read_list": share.get("read list", ""),
        "write_list": share.get("write list", ""),
        "guest": "Guest only" if guest_only else "Allowed" if guest else "Disabled",
        "acl": acl,
    }
    lines = [
        f"Share: {name}", f"Folder: {share.get('path') or 'Dynamic home folder'}",
        f"Server: {server.get('samba_name') or hostname}", f"SMB port: {port}",
        f"Access: {access} (file permissions also apply)",
        f"Allowed users: {details['allowed_users']}", f"Guest access: {details['guest']}",
        f"Local login: {server.get('username') or 'Unknown'}",
        "Password: Use the permitted Samba account's password, unless connecting as a guest.",
    ]
    if server.get("workgroup"):
        lines.insert(4, f"Workgroup: {server['workgroup']}")
    if details["invalid_users"]:
        lines.append(f"Denied users: {details['invalid_users']}")
    if details["read_list"]:
        lines.append(f"Read-only users: {details['read_list']}")
    if details["write_list"]:
        lines.append(f"Write users: {details['write_list']}")
    if acl:
        lines.append(f"Share ACL: {acl}")
    if not connections:
        lines.append("Home shares use the connecting Samba username as the share name.")
    for connection in connections:
        lines.append(f"{connection['interface']}: {connection['address']}")
        lines.append(f"SMB: {connection['smb']}")
        if connection["windows"]:
            lines.append(f"Windows: {connection['windows']}")
    if port != 445:
        lines.append("Windows UNC paths cannot specify this nonstandard SMB port.")
    if share.get("cached") == "yes":
        lines.append("This share is from the last authorized list and may be out of date.")
    details["summary"] = "\n".join(lines)
    return details


def usershare_authorization_group() -> int | None:
    """Return the Samba group only when it can grant access to the usershare directory."""
    if os.geteuid() == 0 or not os.path.isfile("/usr/bin/pkexec") or not os.path.isfile("/usr/bin/setpriv"):
        return None
    try:
        group = grp.getgrnam("sambashare").gr_gid
        result = subprocess.run(
            ["/usr/bin/testparm", "-s", "--parameter-name=usershare path", "/etc/samba/smb.conf"],
            capture_output=True, text=True, timeout=8, check=False,
        )
        if result.returncode or not result.stdout.strip():
            return None
        directory = result.stdout.strip()
        info = os.stat(directory)
        group_permissions = stat.S_IRGRP | stat.S_IWGRP | stat.S_IXGRP
        if (
            group != 0 and stat.S_ISDIR(info.st_mode) and info.st_gid == group
            and info.st_mode & group_permissions == group_permissions
            and not os.access(directory, os.R_OK | os.W_OK | os.X_OK)
        ):
            return group
    except (KeyError, OSError, subprocess.TimeoutExpired):
        pass
    return None


def cached_user_shares() -> list[dict[str, str]] | None:
    try:
        data = read_private_json(CACHE_FILE)
        if not isinstance(data, list):
            return None
        return [
            item for item in data
            if isinstance(item, dict) and item.get("kind") == "usershare"
            and isinstance(item.get("name"), str) and isinstance(item.get("path"), str)
        ]
    except (OSError, ValueError):
        return None


def save_cached_user_shares(shares: list[dict[str, str]]) -> None:
    try:
        write_private_json(CACHE_FILE, shares)
    except OSError:
        pass


def private_directory(directory: Path) -> None:
    """Keep app-owned data private even if the process has a permissive umask."""
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    descriptor = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        if os.fstat(descriptor).st_uid != os.getuid():
            raise PermissionError("The app data directory is owned by another account.")
        os.fchmod(descriptor, 0o700)
    finally:
        os.close(descriptor)


def read_private_json(path: Path):
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(descriptor, encoding="utf-8") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
            raise PermissionError("The app data file is not owned by this account.")
        os.fchmod(stream.fileno(), 0o600)
        return json.load(stream)


def write_private_json(path: Path, value) -> None:
    private_directory(path.parent)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(value, stream, indent=2)
            stream.write("\n")
        temporary.replace(path)
    finally:
        if temporary:
            temporary.unlink(missing_ok=True)


def usershare_command(arguments: list[str], group: int | None = None, check_new: bool = False) -> list[str]:
    net = "/usr/bin/net"
    if group is None:
        return [net, "usershare", *arguments]
    groups = sorted(set(os.getgroups()) | {os.getgid(), group})
    command = [
        "/usr/bin/pkexec", "--disable-internal-agent", "/usr/bin/setpriv",
        f"--reuid={os.getuid()}", f"--regid={os.getgid()}",
        "--groups=" + ",".join(map(str, groups)), "--inh-caps=-all",
        "--ambient-caps=-all", "--bounding-set=-all", "--no-new-privs", "--reset-env",
        "--",
    ]
    if check_new:
        command.extend(["/usr/bin/python3", "-I", str(Path(__file__).resolve()),
                        "--checked-add-share", json.dumps(arguments[1:])])
    else:
        command.extend([net, "usershare", *arguments])
    return command


def checked_add_share(arguments: list[str], net_command: tuple[str, ...] = ("/usr/bin/net",)) -> int:
    """Run as the user after authorization, checking names before Samba can replace a share."""
    if len(arguments) != 5 or not all(isinstance(value, str) for value in arguments):
        print("Invalid share arguments.", file=sys.stderr)
        return 1
    name, path, description, acl, guest = arguments
    try:
        listing = subprocess.run([*net_command, "usershare", "info", "--long"],
                                 capture_output=True, text=True, timeout=15, check=False)
        if listing.returncode:
            print(listing.stderr or "Could not check existing shares.", file=sys.stderr)
            return 1
        shares = parse_usershares(listing.stdout)
        if any(share["name"].casefold() == name.casefold() for share in shares):
            print("A Samba share with that name already exists.", file=sys.stderr)
            return 1
        result = subprocess.run([*net_command, "usershare", "add", *arguments],
                                capture_output=True, text=True, timeout=15, check=False)
        if result.returncode:
            print(result.stderr or result.stdout or "Could not create the share.", file=sys.stderr)
            return result.returncode
        shares.append({"name": name, "path": path, "kind": "usershare", "comment": description,
                       "usershare_acl": acl + ",", "guest_ok": guest.rsplit("=", 1)[-1]})
        print(json.dumps(shares))
        return 0
    except (OSError, subprocess.TimeoutExpired) as exc:
        print(str(exc), file=sys.stderr)
        return 1


def run_usershare_async(arguments: list[str], group: int | None, callback, check_new: bool = False) -> None:
    def work() -> None:
        agent = None
        try:
            if group is not None and os.path.isfile(AGENT):
                try:
                    agent = subprocess.Popen(
                        [AGENT], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    )
                    time.sleep(0.5)
                except OSError:
                    agent = None
            result = subprocess.run(
                usershare_command(arguments, group, check_new), capture_output=True, text=True,
                timeout=None if group is not None else 15, check=False,
            )
        except Exception as exc:
            result = subprocess.CompletedProcess([], 1, "", str(exc))
        finally:
            if agent is not None and agent.poll() is None:
                try:
                    agent.terminate()
                    agent.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    agent.kill()
                    agent.wait()
                except ProcessLookupError:
                    pass

        def deliver() -> bool:
            callback(result)
            return GLib.SOURCE_REMOVE

        GLib.idle_add(deliver)

    threading.Thread(target=work, daemon=True).start()


def read_local_shares() -> tuple[list[dict[str, str]], list[str]]:
    shares: list[dict[str, str]] = []
    notes: list[str] = []
    testparm = shutil.which("testparm")
    if testparm:
        try:
            result = subprocess.run(
                [testparm, "-s", "--suppress-prompt", "/etc/samba/smb.conf"],
                capture_output=True,
                text=True,
                timeout=8,
                check=False,
            )
            if result.returncode == 0:
                shares.extend(parse_smb_config(result.stdout))
            else:
                notes.append(result.stderr.strip() or "Could not read Samba configuration.")
        except (OSError, subprocess.TimeoutExpired) as exc:
            notes.append(f"Could not read Samba configuration: {exc}")
    else:
        notes.append("Samba is not installed; configured shares cannot be listed.")

    net = shutil.which("net")
    if net:
        try:
            result = subprocess.run(
                [net, "usershare", "info", "--long"],
                capture_output=True,
                text=True,
                timeout=8,
                check=False,
            )
            shares.extend(parse_usershares(result.stdout))
            if result.returncode != 0:
                if usershare_authorization_group() is not None:
                    cached = cached_user_shares()
                    if cached is not None:
                        shares.extend({**share, "cached": "yes"} for share in cached)
                        notes.append("The saved user-share list may be out of date.")
                    notes.append(AUTH_NOTE)
                else:
                    notes.append(result.stderr.strip() or "Could not read user shares.")
        except (OSError, subprocess.TimeoutExpired) as exc:
            notes.append(f"Could not read user shares: {exc}")
    else:
        notes.append("Samba's net command is missing; user shares cannot be managed.")

    unique: dict[str, dict[str, str]] = {}
    for share in shares:
        unique[share["name"].casefold()] = share
    return sorted(unique.values(), key=lambda share: share["name"].casefold()), notes


def load_locations() -> list[dict[str, str]]:
    try:
        value = read_private_json(LOCATIONS_FILE)
        if not isinstance(value, list):
            return []
        return [
            {"name": str(item["name"]), "uri": str(item["uri"])}
            for item in value
            if isinstance(item, dict) and item.get("name") and valid_saved_location(item.get("uri"))
        ]
    except (OSError, ValueError, KeyError, TypeError):
        return []


def save_locations(locations: list[dict[str, str]]) -> None:
    if not all(valid_saved_location(item.get("uri")) for item in locations):
        raise ValueError("Saved SMB addresses cannot contain credentials or query parameters.")
    write_private_json(LOCATIONS_FILE, locations)


def valid_saved_location(uri) -> bool:
    if not isinstance(uri, str):
        return False
    try:
        parsed = urlsplit(uri)
        return (parsed.scheme.lower() == "smb" and bool(parsed.hostname)
                and parsed.path not in ("", "/") and parsed.username is None
                and parsed.password is None and not parsed.query and not parsed.fragment
                and (parsed.port is None or 0 < parsed.port <= 65535))
    except ValueError:
        return False


def path_uri(path: str) -> str:
    return GLib.filename_to_uri(os.path.abspath(path), None)


def smb_uri_key(uri: str) -> tuple[str | None, int, str]:
    parsed = urlsplit(uri)
    if parsed.scheme.lower() != "smb" or not parsed.hostname:
        raise ValueError("Invalid SMB address")
    return parsed.hostname, parsed.port or 445, posixpath.normpath(unquote(parsed.path) or "/").casefold()


def smb_uri_contains(root: str, uri: str) -> bool:
    try:
        root_host, root_port, root_path = smb_uri_key(root)
        host, port, path = smb_uri_key(uri)
        return (host, port) == (root_host, root_port) and (
            path == root_path or path.startswith(root_path.rstrip("/") + "/")
        )
    except ValueError:
        return False


class ManagerWindow(Gtk.ApplicationWindow):
    def __init__(self, app: Gtk.Application):
        super().__init__(application=app)
        settings = Gtk.Settings.get_for_display(self.get_display())
        if settings:
            settings.set_property("gtk-recent-files-enabled", False)
        self.set_title(APP_NAME)
        self.set_default_size(1120, 720)
        self.current_dir = Path.home()
        self.show_hidden = False
        self.locations = load_locations()
        self.shares: list[dict[str, str]] = []
        self.authorized_user_shares: list[dict[str, str]] | None = None
        self.authorizing = False

        self.stack = Gtk.Stack()
        self.stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self.stack.add_titled(self.build_files_page(), "files", "My Files")
        self.stack.add_titled(self.build_network_page(), "network", "Network Locations")
        self.stack.add_titled(self.build_shares_page(), "shares", "Shared Folders")

        self.sidebar = Gtk.ListBox()
        self.sidebar.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self.sidebar.set_size_request(205, -1)
        self.nav_rows = {}
        for page, title in (("files", "My Files"), ("network", "Network Locations"), ("shares", "Shared Folders")):
            row = Gtk.ListBoxRow()
            label = Gtk.Label(label=title, xalign=0)
            label.set_margin_top(10)
            label.set_margin_bottom(10)
            label.set_margin_start(12)
            label.set_margin_end(12)
            row.set_child(label)
            self.nav_rows[page] = row
            self.sidebar.append(row)
        self.sidebar.connect("row-selected", self.on_sidebar_selected)
        self.sidebar.select_row(self.nav_rows["files"])
        sidebar_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        sidebar_box.set_margin_top(14)
        sidebar_box.set_margin_bottom(14)
        sidebar_box.set_margin_start(8)
        sidebar_box.set_margin_end(8)
        sidebar_box.append(self.sidebar)

        paned = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL)
        paned.set_start_child(sidebar_box)
        paned.set_end_child(self.stack)
        paned.set_position(220)
        paned.set_resize_start_child(False)
        paned.set_shrink_start_child(False)

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        header = Gtk.HeaderBar()
        header.set_title_widget(Gtk.Label(label=APP_NAME))
        self.set_titlebar(header)
        root.append(paned)
        self.set_child(root)

        self.stack.connect("notify::visible-child-name", self.on_page_changed)
        self.refresh_files()
        self.refresh_network()
        self.refresh_shares()

    def build_files_page(self) -> Gtk.Widget:
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        page.set_margin_top(14)
        page.set_margin_bottom(10)
        page.set_margin_start(14)
        page.set_margin_end(14)

        path_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        home_button = Gtk.Button(label="Home")
        home_button.connect("clicked", lambda _button: self.go_to(Path.home()))
        root_button = Gtk.Button(label="Computer")
        root_button.connect("clicked", lambda _button: self.go_to(Path("/")))
        up_button = Gtk.Button.new_from_icon_name("go-up-symbolic")
        up_button.set_tooltip_text("Go to parent folder")
        up_button.connect("clicked", self.go_up)
        self.path_entry = Gtk.Entry()
        self.path_entry.set_hexpand(True)
        self.path_entry.connect("activate", self.go_to_entry)
        refresh_button = Gtk.Button.new_from_icon_name("view-refresh-symbolic")
        refresh_button.set_tooltip_text("Refresh folder")
        refresh_button.connect("clicked", lambda _button: self.refresh_files())
        path_row.append(home_button)
        path_row.append(root_button)
        path_row.append(up_button)
        path_row.append(self.path_entry)
        path_row.append(refresh_button)
        page.append(path_row)

        action_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        new_folder = Gtk.Button(label="New Folder")
        new_folder.connect("clicked", self.show_new_folder_dialog)
        self.rename_button = Gtk.Button(label="Rename")
        self.rename_button.set_sensitive(False)
        self.rename_button.connect("clicked", self.show_rename_dialog)
        self.trash_button = Gtk.Button(label="Move to Trash")
        self.trash_button.set_sensitive(False)
        self.trash_button.connect("clicked", self.trash_selected)
        open_button = Gtk.Button(label="Open in Files")
        open_button.connect("clicked", self.open_current_in_file_manager)
        self.hidden_check = Gtk.CheckButton(label="Show hidden files")
        self.hidden_check.connect("toggled", self.on_hidden_toggled)
        action_row.append(new_folder)
        action_row.append(self.rename_button)
        action_row.append(self.trash_button)
        action_row.append(open_button)
        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        action_row.append(spacer)
        action_row.append(self.hidden_check)
        page.append(action_row)

        self.file_list = Gtk.ListBox()
        self.file_list.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self.file_list.set_activate_on_single_click(False)
        self.file_list.connect("row-activated", self.on_file_activated)
        self.file_list.connect("selected-rows-changed", self.on_file_selection_changed)
        scroller = Gtk.ScrolledWindow()
        scroller.set_vexpand(True)
        scroller.set_child(self.file_list)
        page.append(scroller)
        self.files_status = Gtk.Label(xalign=0)
        page.append(self.files_status)
        return page

    def build_network_page(self) -> Gtk.Widget:
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        page.set_margin_top(14)
        page.set_margin_bottom(10)
        page.set_margin_start(14)
        page.set_margin_end(14)
        heading = Gtk.Label(label="Connect to shared folders on your network", xalign=0)
        heading.add_css_class("title-3")
        page.append(heading)
        page.append(Gtk.Label(
            label="Add an SMB address such as smb://server/share. Credentials are requested by the system when needed.",
            xalign=0,
            wrap=True,
        ))
        controls = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        add_button = Gtk.Button(label="Add Network Location")
        add_button.add_css_class("suggested-action")
        add_button.connect("clicked", self.show_add_location_dialog)
        refresh_button = Gtk.Button.new_from_icon_name("view-refresh-symbolic")
        refresh_button.set_tooltip_text("Refresh network locations")
        refresh_button.connect("clicked", lambda _button: self.refresh_network())
        controls.append(add_button)
        controls.append(refresh_button)
        page.append(controls)
        self.network_list = Gtk.ListBox()
        self.network_list.set_selection_mode(Gtk.SelectionMode.NONE)
        scroller = Gtk.ScrolledWindow()
        scroller.set_vexpand(True)
        scroller.set_child(self.network_list)
        page.append(scroller)
        self.network_status = Gtk.Label(xalign=0, wrap=True)
        page.append(self.network_status)
        return page

    def build_shares_page(self) -> Gtk.Widget:
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        page.set_margin_top(14)
        page.set_margin_bottom(10)
        page.set_margin_start(14)
        page.set_margin_end(14)
        heading = Gtk.Label(label="Folders shared from this computer", xalign=0)
        heading.add_css_class("title-3")
        page.append(heading)
        page.append(Gtk.Label(
            label="Connection details below can be used from another device on your network.",
            xalign=0,
            wrap=True,
        ))
        self.server_label = Gtk.Label(xalign=0, wrap=True, selectable=True)
        page.append(self.server_label)
        controls = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        add_button = Gtk.Button(label="Share a Folder")
        add_button.add_css_class("suggested-action")
        add_button.connect("clicked", self.show_add_share_dialog)
        refresh_button = Gtk.Button.new_from_icon_name("view-refresh-symbolic")
        refresh_button.set_tooltip_text("Refresh shared folders")
        refresh_button.connect("clicked", lambda _button: self.refresh_shares())
        controls.append(add_button)
        controls.append(refresh_button)
        self.authorize_button = Gtk.Button(label="Refresh all shares")
        self.authorize_button.set_tooltip_text("Requires administrator authorization to read Samba user shares.")
        self.authorize_button.connect("clicked", lambda _button: self.authorize_user_shares())
        controls.append(self.authorize_button)
        self.copy_all_button = Gtk.Button(label="Copy listed details")
        self.copy_all_button.connect("clicked", lambda _button: self.copy_all_share_details())
        controls.append(self.copy_all_button)
        page.append(controls)
        page.append(button := Gtk.Button(label="Access controls"))
        button.set_halign(Gtk.Align.START)
        button.connect("clicked", lambda _button: self.show_access_controls())
        self.share_list = Gtk.ListBox()
        self.share_list.set_selection_mode(Gtk.SelectionMode.NONE)
        scroller = Gtk.ScrolledWindow()
        scroller.set_vexpand(True)
        scroller.set_child(self.share_list)
        page.append(scroller)
        self.share_status = Gtk.Label(xalign=0, wrap=True)
        page.append(self.share_status)
        return page

    def show_access_controls(self) -> None:
        from access_controls import show_access_controls
        self.access_controls = show_access_controls(self)

    def on_page_changed(self, _stack: Gtk.Stack, _spec: object) -> None:
        name = self.stack.get_visible_child_name()
        row = self.nav_rows.get(name)
        if row and self.sidebar.get_selected_row() != row:
            self.sidebar.select_row(row)
        if name == "shares":
            self.refresh_shares()
        elif name == "network":
            self.refresh_network()
        elif name == "files":
            self.refresh_files()

    def on_sidebar_selected(self, _sidebar: Gtk.ListBox, selected: Gtk.ListBoxRow | None) -> None:
        for name, row in self.nav_rows.items():
            if selected == row:
                self.stack.set_visible_child_name(name)
                return

    def go_to_entry(self, _entry: Gtk.Entry) -> None:
        self.go_to(Path(self.path_entry.get_text()).expanduser())

    def go_to(self, target: Path) -> None:
        try:
            target = target.resolve(strict=True)
            if not target.is_dir():
                raise NotADirectoryError(f"{target} is not a folder")
            self.current_dir = target
            self.refresh_files()
        except (OSError, RuntimeError) as exc:
            self.files_status.set_text(f"Cannot open folder: {exc}")

    def go_up(self, _button: Gtk.Button) -> None:
        parent = self.current_dir.parent
        if parent != self.current_dir:
            self.go_to(parent)

    def refresh_files(self) -> None:
        if not hasattr(self, "file_list"):
            return
        self.path_entry.set_text(str(self.current_dir))
        self.clear_list(self.file_list)
        try:
            entries = list(os.scandir(self.current_dir))
            if not self.show_hidden:
                entries = [entry for entry in entries if not entry.name.startswith(".")]
            entries.sort(key=lambda entry: (not entry.is_dir(follow_symlinks=True), entry.name.casefold()))
            for entry in entries:
                try:
                    info = entry.stat(follow_symlinks=False)
                    is_dir = entry.is_dir(follow_symlinks=True)
                    modified = datetime.fromtimestamp(info.st_mtime).strftime("%Y-%m-%d %H:%M")
                    kind = "Folder" if is_dir else ("Link" if entry.is_symlink() else "File")
                    details = f"{kind}  ·  {modified}" if is_dir else f"{human_size(info.st_size)}  ·  {modified}"
                except OSError:
                    is_dir = False
                    details = "Unavailable"
                row = Gtk.ListBoxRow()
                row.file_path = Path(entry.path)
                row.file_is_dir = is_dir
                line = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
                line.set_margin_top(6)
                line.set_margin_bottom(6)
                line.set_margin_start(10)
                line.set_margin_end(10)
                image = Gtk.Image.new_from_icon_name("folder-symbolic" if is_dir else "text-x-generic-symbolic")
                image.set_pixel_size(20)
                name = Gtk.Label(label=entry.name, xalign=0)
                name.set_hexpand(True)
                name.set_ellipsize(3)
                info_label = Gtk.Label(label=details, xalign=1)
                info_label.add_css_class("dim-label")
                line.append(image)
                line.append(name)
                line.append(info_label)
                row.set_child(line)
                self.file_list.append(row)
            self.files_status.set_text(f"{len(entries)} items")
        except OSError as exc:
            self.files_status.set_text(f"Cannot read folder: {exc}")
        self.on_file_selection_changed(self.file_list)

    @staticmethod
    def clear_list(widget: Gtk.ListBox) -> None:
        child = widget.get_first_child()
        while child:
            next_child = child.get_next_sibling()
            widget.remove(child)
            child = next_child

    def on_hidden_toggled(self, check: Gtk.CheckButton) -> None:
        self.show_hidden = check.get_active()
        self.refresh_files()

    def on_file_selection_changed(self, _list: Gtk.ListBox) -> None:
        row = self.file_list.get_selected_row()
        selected = row is not None
        self.rename_button.set_sensitive(selected)
        self.trash_button.set_sensitive(selected)

    def on_file_activated(self, _list: Gtk.ListBox, row: Gtk.ListBoxRow) -> None:
        path: Path = row.file_path
        if row.file_is_dir:
            self.go_to(path)
        else:
            try:
                Gio.AppInfo.launch_default_for_uri(path_uri(str(path)), None)
            except GLib.Error as exc:
                self.files_status.set_text(f"Could not open file: {exc.message}")

    def selected_file(self) -> Path | None:
        row = self.file_list.get_selected_row()
        return row.file_path if row else None

    def show_new_folder_dialog(self, _button: Gtk.Button) -> None:
        dialog, entry = self.entry_dialog("Create Folder", "Folder name", "Create")
        error = Gtk.Label(xalign=0, wrap=True)
        dialog.get_content_area().append(error)

        def response(_dialog: Gtk.Dialog, result: int) -> None:
            name = entry.get_text().strip()
            if result != Gtk.ResponseType.ACCEPT:
                dialog.destroy()
                return
            if not name or name in {".", ".."} or Path(name).name != name:
                error.set_text("Enter a folder name without a path.")
                return
            try:
                (self.current_dir / name).mkdir()
                dialog.destroy()
                self.refresh_files()
            except OSError as exc:
                error.set_text(f"Could not create folder: {exc}")

        dialog.connect("response", response)
        dialog.present()

    def show_rename_dialog(self, _button: Gtk.Button) -> None:
        selected = self.selected_file()
        if selected is None:
            return
        dialog, entry = self.entry_dialog("Rename", "New name", "Rename", selected.name)
        error = Gtk.Label(xalign=0, wrap=True)
        dialog.get_content_area().append(error)

        def response(_dialog: Gtk.Dialog, result: int) -> None:
            name = entry.get_text().strip()
            if result != Gtk.ResponseType.ACCEPT:
                dialog.destroy()
                return
            if not name or name in {".", ".."} or Path(name).name != name:
                error.set_text("Enter a name without a path.")
                return
            try:
                Gio.File.new_for_path(str(selected)).set_display_name(name, None)
                dialog.destroy()
                self.refresh_files()
            except GLib.Error as exc:
                error.set_text(f"Could not rename item: {exc.message}")

        dialog.connect("response", response)
        dialog.present()

    def entry_dialog(self, title: str, label: str, accept: str, initial: str = "") -> tuple[Gtk.Dialog, Gtk.Entry]:
        dialog = Gtk.Dialog(transient_for=self, modal=True, title=title)
        dialog.add_button("Cancel", Gtk.ResponseType.CANCEL)
        dialog.add_button(accept, Gtk.ResponseType.ACCEPT)
        content = dialog.get_content_area()
        content.set_spacing(8)
        content.set_margin_top(14)
        content.set_margin_bottom(14)
        content.set_margin_start(14)
        content.set_margin_end(14)
        content.append(Gtk.Label(label=label, xalign=0))
        entry = Gtk.Entry()
        entry.set_text(initial)
        entry.set_activates_default(True)
        content.append(entry)
        dialog.set_default_response(Gtk.ResponseType.ACCEPT)
        return dialog, entry

    def trash_selected(self, _button: Gtk.Button) -> None:
        selected = self.selected_file()
        if selected is None:
            return
        dialog = Gtk.MessageDialog(
            transient_for=self,
            modal=True,
            message_type=Gtk.MessageType.WARNING,
            buttons=Gtk.ButtonsType.CANCEL,
            text=f"Move ‘{selected.name}’ to Trash?",
        )
        dialog.add_button("Move to Trash", Gtk.ResponseType.ACCEPT)

        def response(_dialog: Gtk.Dialog, result: int) -> None:
            dialog.destroy()
            if result != Gtk.ResponseType.ACCEPT:
                return
            try:
                Gio.File.new_for_path(str(selected)).trash(None)
                self.refresh_files()
            except GLib.Error as exc:
                self.files_status.set_text(f"Could not move item to Trash: {exc.message}")

        dialog.connect("response", response)
        dialog.present()

    def open_current_in_file_manager(self, _button: Gtk.Button) -> None:
        try:
            Gio.AppInfo.launch_default_for_uri(path_uri(str(self.current_dir)), None)
        except GLib.Error as exc:
            self.files_status.set_text(f"Could not open Files: {exc.message}")

    def show_add_location_dialog(self, _button: Gtk.Button) -> None:
        dialog = Gtk.Dialog(transient_for=self, modal=True, title="Add Network Location")
        dialog.add_button("Cancel", Gtk.ResponseType.CANCEL)
        dialog.add_button("Add", Gtk.ResponseType.ACCEPT)
        content = dialog.get_content_area()
        content.set_spacing(8)
        content.set_margin_top(14)
        content.set_margin_bottom(14)
        content.set_margin_start(14)
        content.set_margin_end(14)
        name = Gtk.Entry(placeholder_text="e.g. Office NAS")
        uri = Gtk.Entry(placeholder_text="smb://server/share")
        content.append(Gtk.Label(label="Location name", xalign=0))
        content.append(name)
        content.append(Gtk.Label(label="SMB address", xalign=0))
        content.append(uri)
        error = Gtk.Label(xalign=0, wrap=True)
        content.append(error)

        def response(_dialog: Gtk.Dialog, result: int) -> None:
            label = name.get_text().strip()
            address = uri.get_text().strip().rstrip("/")
            if result != Gtk.ResponseType.ACCEPT:
                dialog.destroy()
                return
            valid_address = valid_saved_location(address)
            if not label or not valid_address:
                error.set_text("Enter a name and a valid smb://server/share address.")
                return
            if any(saved["uri"].rstrip("/").casefold() == address.casefold() for saved in self.locations):
                error.set_text("That SMB address is already saved.")
                return
            self.locations.append({"name": label, "uri": address})
            self.locations.sort(key=lambda item: item["name"].casefold())
            try:
                save_locations(self.locations)
            except OSError as exc:
                self.locations.remove({"name": label, "uri": address})
                error.set_text(f"Could not save location: {exc}")
                return
            dialog.destroy()
            self.refresh_network()

        dialog.connect("response", response)
        dialog.present()

    def current_mounts(self) -> list[Gio.Mount]:
        try:
            return Gio.VolumeMonitor.get().get_mounts()
        except GLib.Error:
            return []

    @staticmethod
    def uri_match(first: str, second: str) -> bool:
        try:
            return smb_uri_key(first) == smb_uri_key(second)
        except ValueError:
            return first.rstrip("/").casefold() == second.rstrip("/").casefold()

    def mount_for_uri(self, uri: str) -> Gio.Mount | None:
        for mount in self.current_mounts():
            root = mount.get_root()
            if root and smb_uri_contains(root.get_uri(), uri):
                return mount
        return None

    def refresh_network(self) -> None:
        if not hasattr(self, "network_list"):
            return
        self.clear_list(self.network_list)
        known_uris: set[str] = set()
        for location in self.locations:
            known_uris.add(location["uri"].rstrip("/").casefold())
            self.add_network_row(location["name"], location["uri"], saved=True)
        for mount in self.current_mounts():
            root = mount.get_root()
            if not root:
                continue
            uri = root.get_uri()
            if uri.lower().startswith("smb://") and not any(
                smb_uri_contains(uri, item["uri"]) for item in self.locations
            ) and uri.rstrip("/").casefold() not in known_uris:
                self.add_network_row(mount.get_name(), uri, saved=False)
                known_uris.add(uri.rstrip("/").casefold())
        if not self.locations and not known_uris:
            self.network_status.set_text("No network locations saved or mounted yet.")
        else:
            self.network_status.set_text("Saved SMB locations are stored in your user configuration.")

    def add_network_row(self, name: str, uri: str, saved: bool) -> None:
        row = Gtk.ListBoxRow()
        line = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        line.set_margin_top(8)
        line.set_margin_bottom(8)
        line.set_margin_start(10)
        line.set_margin_end(10)
        image = Gtk.Image.new_from_icon_name("folder-remote-symbolic")
        title_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        title = Gtk.Label(label=name, xalign=0)
        title.set_ellipsize(3)
        subtitle = Gtk.Label(label=uri, xalign=0)
        subtitle.add_css_class("dim-label")
        subtitle.set_ellipsize(3)
        title_box.append(title)
        title_box.append(subtitle)
        title_box.set_hexpand(True)
        line.append(image)
        line.append(title_box)
        mount = self.mount_for_uri(uri)
        if mount:
            action = Gtk.Button(label="Disconnect")
            action.connect("clicked", lambda _button, item=mount: self.disconnect_mount(item))
        else:
            action = Gtk.Button(label="Connect")
            action.add_css_class("suggested-action")
            action.connect("clicked", lambda _button, address=uri: self.connect_location(address))
        open_button = Gtk.Button(label="Open")
        open_button.connect("clicked", lambda _button, address=uri: self.open_network_location(address))
        line.append(action)
        line.append(open_button)
        if saved:
            remove_button = Gtk.Button.new_from_icon_name("user-trash-symbolic")
            remove_button.set_tooltip_text("Forget saved location")
            remove_button.connect("clicked", lambda _button, address=uri: self.forget_location(address))
            line.append(remove_button)
        row.set_child(line)
        self.network_list.append(row)

    def connect_location(self, uri: str, open_after: bool = False) -> None:
        target = Gio.File.new_for_uri(uri)
        operation = Gtk.MountOperation.new(self)

        def completed(file: Gio.File, result: Gio.AsyncResult, _data: object) -> None:
            try:
                file.mount_enclosing_volume_finish(result)
                message = f"Connected to {uri}."
            except GLib.Error as exc:
                if exc.matches(Gio.io_error_quark(), Gio.IOErrorEnum.ALREADY_MOUNTED):
                    message = f"Connected to {uri}."
                else:
                    self.refresh_network()
                    self.network_status.set_text(f"Could not connect: {exc.message}")
                    return
            self.refresh_network()
            self.network_status.set_text(message)
            if open_after:
                self.launch_network_folder(uri)

        target.mount_enclosing_volume(Gio.MountMountFlags.NONE, operation, None, completed, None)

    def disconnect_mount(self, mount: Gio.Mount) -> None:
        operation = Gtk.MountOperation.new(self)

        def completed(item: Gio.Mount, result: Gio.AsyncResult, _data: object) -> None:
            try:
                item.unmount_with_operation_finish(result)
                message = "Network location disconnected."
            except GLib.Error as exc:
                message = f"Could not disconnect: {exc.message}"
            self.refresh_network()
            self.network_status.set_text(message)

        mount.unmount_with_operation(Gio.MountUnmountFlags.NONE, operation, None, completed, None)

    def open_uri(self, uri: str) -> None:
        try:
            Gio.AppInfo.launch_default_for_uri(uri, None)
        except GLib.Error as exc:
            status = self.share_status if self.stack.get_visible_child_name() == "shares" else self.files_status
            status.set_text(f"Could not open location: {exc.message}")

    def open_network_location(self, uri: str) -> None:
        if self.mount_for_uri(uri):
            self.launch_network_folder(uri)
        else:
            self.connect_location(uri, open_after=True)

    def launch_network_folder(self, uri: str) -> None:
        try:
            local_path = Gio.File.new_for_uri(uri).get_path()
            if local_path:
                Gio.AppInfo.launch_default_for_uri(path_uri(local_path), None)
                return
            app = Gio.AppInfo.get_default_for_type("inode/directory", False)
            if not app or not app.supports_uris():
                self.network_status.set_text("The default file manager cannot open network locations.")
                return
            app.launch_uris([uri], None)
        except GLib.Error as exc:
            self.network_status.set_text(f"Could not open network location: {exc.message}")

    def forget_location(self, uri: str) -> None:
        self.locations = [item for item in self.locations if not self.uri_match(item["uri"], uri)]
        save_locations(self.locations)
        self.refresh_network()

    def refresh_shares(self) -> None:
        if not hasattr(self, "share_list"):
            return
        self.clear_list(self.share_list)
        self.server_info = server_network_info()
        addresses = self.server_info["addresses"]
        address_text = ", ".join(f"{item['address']} ({item['interface']})" for item in addresses)
        self.server_label.set_text(
            f"Server: {self.server_info['hostname']}  ·  LAN IP: {address_text or 'No LAN IPv4 address found'}"
            f"  ·  Local login: {self.server_info['username'] or 'Unknown'}"
        )
        self.shares, notes = read_local_shares()
        if self.authorized_user_shares is not None:
            self.shares = [share for share in self.shares if share.get("kind") != "usershare"]
            self.shares.extend(self.authorized_user_shares)
            notes = [note for note in notes if note not in (AUTH_NOTE, "The saved user-share list may be out of date.")]
        self.authorize_button.set_visible(usershare_authorization_group() is not None)
        self.copy_all_button.set_sensitive(bool(self.shares))
        for share in self.shares:
            self.add_share_row(share)
        if not self.shares:
            notes.insert(0, "No shared folders were found.")
        self.share_status.set_text("\n".join(notes) if notes else f"{len(self.shares)} shared folder(s) found.")

    def authorize_user_shares(self, parent: Gtk.Window | None = None, completed=None) -> None:
        group = usershare_authorization_group()
        if group is None or self.authorizing:
            return
        dialog = Gtk.MessageDialog(
            transient_for=parent or self, modal=True, message_type=Gtk.MessageType.QUESTION,
            buttons=Gtk.ButtonsType.CANCEL, text="Authorize access to Samba user shares?",
        )
        dialog.set_property(
            "secondary-text",
            "An administrator prompt grants the Samba group to the share command only. "
            "Your account settings will remain unchanged.",
        )
        dialog.add_button("Authorize", Gtk.ResponseType.ACCEPT)

        def response(_dialog: Gtk.Dialog, result: int) -> None:
            dialog.destroy()
            if result != Gtk.ResponseType.ACCEPT:
                return
            self.authorizing = True
            self.share_status.set_text("Waiting for authorization…")

            def finished(result: subprocess.CompletedProcess) -> None:
                self.authorizing = False
                if result.returncode:
                    message = result.stderr.strip() or "Authorization was cancelled or failed."
                    self.share_status.set_text(message)
                    self.show_error("Could not authorize user shares", message, parent)
                    if completed:
                        completed(False)
                    return
                self.authorized_user_shares = parse_usershares(result.stdout)
                save_cached_user_shares(self.authorized_user_shares)
                self.refresh_shares()
                if completed:
                    completed(True)

            run_usershare_async(["info", "--long"], group, finished)

        dialog.connect("response", response)
        dialog.present()

    def show_error(self, title: str, message: str, parent: Gtk.Window | None = None) -> None:
        dialog = Gtk.MessageDialog(
            transient_for=parent or self, modal=True, message_type=Gtk.MessageType.ERROR,
            buttons=Gtk.ButtonsType.CLOSE, text=title,
        )
        dialog.set_property("secondary-text", message)
        dialog.connect("response", lambda item, _result: item.destroy())
        dialog.present()

    def update_authorized_shares(self, name: str, share: dict[str, str] | None) -> None:
        if self.authorized_user_shares is None:
            return
        self.authorized_user_shares = [
            item for item in self.authorized_user_shares if item["name"].casefold() != name.casefold()
        ]
        if share:
            self.authorized_user_shares.append(share)
        save_cached_user_shares(self.authorized_user_shares)

    def with_live_user_share(self, name: str, action) -> None:
        def find_share(success: bool = True) -> None:
            if not success:
                return
            self.refresh_shares()
            share = next((item for item in self.shares
                          if item.get("kind") == "usershare" and item["name"].casefold() == name.casefold()), None)
            if share:
                action(share)
            else:
                self.share_status.set_text("That user share is no longer available.")

        if usershare_authorization_group() is not None and self.authorized_user_shares is None:
            self.authorize_user_shares(completed=find_share)
        else:
            find_share()

    def edit_user_share(self, name: str) -> None:
        self.with_live_user_share(name, lambda share: self.show_add_share_dialog(None, existing_share=share))

    def add_share_row(self, share: dict[str, str]) -> None:
        row = Gtk.ListBoxRow()
        line = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        line.set_margin_top(8)
        line.set_margin_bottom(8)
        line.set_margin_start(10)
        line.set_margin_end(10)
        image = Gtk.Image.new_from_icon_name("folder-publicshare-symbolic")
        info = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        title = Gtk.Label(label=share["name"], xalign=0)
        title.set_ellipsize(3)
        path = share.get("path", "Dynamic home folders")
        comment = share.get("comment", "")
        subtitle_text = path + (f"  ·  {comment}" if comment else "")
        subtitle = Gtk.Label(label=subtitle_text, xalign=0)
        subtitle.set_ellipsize(3)
        subtitle.add_css_class("dim-label")
        info.append(title)
        info.append(subtitle)
        if share.get("cached") == "yes":
            info.append(Gtk.Label(label="Last authorized list · may be out of date", xalign=0))
        info.set_hexpand(True)
        heading = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        heading.append(image)
        heading.append(info)
        line.append(heading)
        details = share_connection_details(share, self.server_info)
        if details["connections"]:
            address = Gtk.Label(label=details["connections"][0]["smb"], xalign=0, selectable=True)
            address.add_css_class("dim-label")
            info.append(address)
        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        if details["connections"]:
            copy = Gtk.Button(label="Copy SMB address")
            copy.connect("clicked", lambda _button, value=details["connections"][0]["smb"]: self.copy_address(value))
            buttons.append(copy)
        show = Gtk.Button(label="Connection details")
        show.connect("clicked", lambda _button, item=share: self.show_share_details(item))
        buttons.append(show)
        if share.get("kind") == "usershare":
            folder_button = Gtk.Button(label="Open Folder")
            folder_button.connect("clicked", lambda _button, folder=path: self.open_shared_folder(folder))
            buttons.append(folder_button)
            edit_button = Gtk.Button(label="Edit Share")
            edit_button.connect("clicked", lambda _button, item=share: self.edit_user_share(item["name"]))
            buttons.append(edit_button)
            remove_button = Gtk.Button(label="Remove Share")
            remove_button.connect("clicked", lambda _button, item=share: self.with_live_user_share(
                item["name"], self.confirm_remove_share,
            ))
            buttons.append(remove_button)
        else:
            if path and os.path.isabs(path) and "%" not in path:
                folder_button = Gtk.Button(label="Open Folder")
                folder_button.connect("clicked", lambda _button, folder=path: self.open_shared_folder(folder))
                buttons.append(folder_button)
            kind = Gtk.Label(label="Samba config · view only")
            kind.add_css_class("dim-label")
            buttons.append(kind)
        line.append(buttons)
        row.set_child(line)
        self.share_list.append(row)

    def copy_address(self, value: str, button: Gtk.Button | None = None) -> None:
        self.get_clipboard().set(value)
        self.share_status.set_text("Connection information copied.")
        if button:
            button.set_label("Copied")

    def copy_all_share_details(self) -> None:
        summaries = [share_connection_details(share, self.server_info)["summary"] for share in self.shares]
        if not summaries:
            return
        if self.authorize_button.get_visible() and self.authorized_user_shares is None:
            summaries.insert(0, "User shares may be incomplete or out of date. Refresh all shares to verify.")
        self.copy_address("\n\n".join(summaries), self.copy_all_button)
        self.copy_all_button.set_label("Copied listed details")

    def show_share_details(self, share: dict[str, str]) -> None:
        server = server_network_info()
        details = share_connection_details(share, server)
        dialog = Gtk.Dialog(title=f"Connection details · {share['name']}", transient_for=self, modal=True)
        dialog.add_button("Copy all details", Gtk.ResponseType.APPLY)
        dialog.add_button("Close", Gtk.ResponseType.CLOSE)
        dialog.set_default_size(650, 420)
        content = dialog.get_content_area()
        content.set_spacing(8)
        for side in ("top", "bottom", "start", "end"):
            getattr(content, f"set_margin_{side}")(14)
        scroll = Gtk.ScrolledWindow()
        scroll.set_vexpand(True)
        content.append(scroll)
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        scroll.set_child(body)
        lines = [
            f"Share: {share['name']}",
            f"Folder: {share.get('path') or 'Dynamic home folder'}",
            f"Server: {server['samba_name'] or server['hostname']}",
            f"SMB port: {server['port']}  ·  Workgroup: {server['workgroup'] or 'Unknown'}",
            f"Access: {details['access']} (file permissions also apply)",
            f"Allowed users: {details['allowed_users']}",
            f"Guest access: {details['guest']}",
            f"Local login: {server['username'] or 'Unknown'}",
            "Use your Samba account and its Samba password on the other device.",
        ]
        if details["invalid_users"]:
            lines.append(f"Denied users: {details['invalid_users']}")
        if details["read_list"]:
            lines.append(f"Read-only users: {details['read_list']}")
        if details["write_list"]:
            lines.append(f"Write users: {details['write_list']}")
        if details["acl"]:
            lines.append(f"Share ACL: {details['acl']}")
        if share.get("cached") == "yes":
            lines.append("This share is from the last authorized list and may be out of date.")
        for line in lines:
            body.append(Gtk.Label(label=line, xalign=0, wrap=True, selectable=True))
        if not details["connections"]:
            body.append(Gtk.Label(label="Home shares use the connecting Samba username as the share name.",
                                  xalign=0, wrap=True))
        for connection in details["connections"]:
            heading = Gtk.Label(label=f"{connection['address']} · {connection['interface']}", xalign=0)
            heading.add_css_class("heading")
            body.append(heading)
            for label, key in (("SMB", "smb"), ("Windows", "windows")):
                if not connection[key]:
                    continue
                row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
                entry = Gtk.Entry(text=connection[key], editable=False)
                entry.set_hexpand(True)
                row.append(entry)
                copy = Gtk.Button(label=f"Copy {label}")
                copy.connect("clicked", lambda button, value=connection[key]: self.copy_address(value, button))
                row.append(copy)
                body.append(row)
        if server["port"] != 445:
            body.append(Gtk.Label(label="Windows UNC paths cannot specify a nonstandard SMB port.",
                                  xalign=0, wrap=True))

        def response(item: Gtk.Dialog, result: int) -> None:
            if result == Gtk.ResponseType.APPLY:
                self.copy_address(details["summary"], item.get_widget_for_response(Gtk.ResponseType.APPLY))
            else:
                item.destroy()

        dialog.connect("response", response)
        dialog.present()

    def open_shared_folder(self, folder: str) -> None:
        if folder.startswith("~"):
            folder = os.path.expanduser(folder)
        if not os.path.isabs(folder) or not os.path.isdir(folder):
            self.share_status.set_text(f"Shared path is not available: {folder}")
            return
        self.open_uri(path_uri(folder))

    def show_add_share_dialog(
        self, _button: Gtk.Button | None, initial_folder: str = "", existing_share: dict[str, str] | None = None,
    ) -> None:
        dialog = Gtk.Dialog(transient_for=self, modal=True, title="Edit Share" if existing_share else "Share a Folder")
        dialog.add_button("Cancel", Gtk.ResponseType.CANCEL)
        share_button = dialog.add_button("Save Changes" if existing_share else "Share", Gtk.ResponseType.ACCEPT)
        content = dialog.get_content_area()
        content.set_spacing(8)
        content.set_margin_top(14)
        content.set_margin_bottom(14)
        content.set_margin_start(14)
        content.set_margin_end(14)

        name = Gtk.Entry(placeholder_text="e.g. Photos")
        folder = Gtk.Entry(placeholder_text="Choose a folder")
        comment = Gtk.Entry(placeholder_text="Optional description")
        guest = Gtk.CheckButton(label="Allow guest access")
        read_only = Gtk.CheckButton(label="Read-only access")
        read_only.set_active(False)
        original_acl = existing_share.get("usershare_acl", "") if existing_share else ""
        simple_acl = simple_share_acl(original_acl)
        if existing_share:
            name.set_text(existing_share["name"])
            name.set_sensitive(False)
            folder.set_text(existing_share.get("path", ""))
            comment.set_text(existing_share.get("comment", ""))
            guest.set_active(existing_share.get("guest_ok", "n").lower() == "y")
            if simple_acl:
                read_only.set_active(simple_acl[1] == "R")
        else:
            folder.set_text(initial_folder)
        content.append(Gtk.Label(label="Share name", xalign=0))
        content.append(name)
        content.append(Gtk.Label(label="Folder", xalign=0))
        folder_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        folder_row.append(folder)
        folder.set_hexpand(True)
        browse = Gtk.Button(label="Browse…")
        folder_row.append(browse)
        content.append(folder_row)
        browse.connect("clicked", lambda _button: self.choose_share_folder(folder, dialog))
        content.append(Gtk.Label(label="Description", xalign=0))
        content.append(comment)
        content.append(guest)
        if not existing_share:
            content.append(Gtk.Label(
                label="By default, your Samba account can read and write this folder.",
                xalign=0, wrap=True,
            ))
        if existing_share and not simple_acl:
            content.append(Gtk.Label(label="Existing access permissions will be preserved.", xalign=0, wrap=True))
        else:
            content.append(read_only)
        error = Gtk.Label(xalign=0, wrap=True)
        content.append(error)
        group = usershare_authorization_group()
        if group is not None and self.authorized_user_shares is None:
            error.set_text("Administrator authorization is required to save this share.")

        pending = False

        def response(_dialog: Gtk.Dialog, result: int) -> None:
            nonlocal pending
            if pending or self.authorizing:
                return
            share_name = name.get_text().strip()
            path = folder.get_text().strip()
            description = comment.get_text().strip()
            guest_access = guest.get_active()
            readonly_access = read_only.get_active()
            if result != Gtk.ResponseType.ACCEPT:
                dialog.destroy()
                return
            if not re.fullmatch(r"[A-Za-z0-9_. -]{1,80}", share_name):
                error.set_text("Use a share name with letters, numbers, spaces, dots, underscores, or hyphens.")
                return
            if not path:
                error.set_text("Choose an existing folder to share.")
                return
            path = os.path.realpath(os.path.expanduser(path))
            if not os.path.isdir(path):
                error.set_text("Choose an existing folder to share.")
                return
            try:
                owner = os.stat(path).st_uid
            except OSError as exc:
                error.set_text(f"Cannot access the folder: {exc}")
                return
            if samba_bool_setting("usershare owner only") is not False and owner != os.getuid():
                error.set_text("Samba requires a folder owned by your Linux account. Choose a folder you own.")
                return
            required = os.R_OK | os.X_OK | (0 if readonly_access or (existing_share and not simple_acl) else os.W_OK)
            if not os.access(path, required):
                error.set_text("Your account cannot access this folder with the requested permissions.")
                return
            if guest_access and samba_bool_setting("usershare allow guests") is not True:
                error.set_text("Samba does not allow guest user shares. Use your Samba login instead.")
                return
            check_new = group is not None and existing_share is None
            if not existing_share and any(
                existing["name"].casefold() == share_name.casefold()
                and (not check_new or existing.get("kind") != "usershare") for existing in self.shares
            ):
                error.set_text("A Samba share with that name already exists.")
                return
            if not os.path.isfile("/usr/bin/net"):
                error.set_text("Samba is not installed. Install Samba to create a network share.")
                return
            permission = "R" if readonly_access else "F"
            if existing_share:
                if not original_acl:
                    error.set_text("Samba did not return the existing access permissions. This share cannot be edited safely.")
                    return
                if simple_acl and guest_access == (existing_share.get("guest_ok", "n").lower() == "y"):
                    acl = f"{simple_acl[0]}:{permission}"
                elif not simple_acl:
                    acl = original_acl.rstrip(",")
                elif readonly_access == (simple_acl[1] == "R") and not guest_access:
                    acl = original_acl.rstrip(",")
                elif guest_access:
                    acl = f"Everyone:{permission}"
                else:
                    acl = ""
            else:
                acl = f"Everyone:{permission}" if guest_access else ""
            if not acl:
                try:
                    username = pwd.getpwuid(os.getuid()).pw_name
                except KeyError:
                    error.set_text("Your Linux account name could not be determined.")
                    return
                sid = samba_user_sid(username)
                if not sid:
                    error.set_text("Your Samba account could not be resolved. Check that your Samba login works first.")
                    return
                acl = f"{sid}:{permission}"
            guest_arg = "guest_ok=y" if guest_access else "guest_ok=n"
            pending = True
            dialog.set_deletable(False)
            share_button.set_sensitive(False)
            error.set_text("Saving share. An administrator prompt may appear." if group is not None else "Saving share…")

            def finished(result: subprocess.CompletedProcess) -> None:
                nonlocal pending
                pending = False
                dialog.set_deletable(True)
                share_button.set_sensitive(True)
                if result.returncode != 0:
                    error.set_text(result.stderr.strip() or result.stdout.strip() or "Samba could not create this share.")
                    return
                if check_new:
                    try:
                        self.authorized_user_shares = json.loads(result.stdout)
                    except ValueError:
                        self.authorized_user_shares = None
                self.update_authorized_shares(
                    share_name, {"name": share_name, "path": path, "kind": "usershare", "comment": description,
                                 "usershare_acl": acl + ",", "guest_ok": "y" if guest_access else "n"},
                )
                dialog.destroy()
                self.refresh_shares()
                self.share_status.set_text(f"Updated share ‘{share_name}’." if existing_share else
                                           f"Shared ‘{share_name}’ from {path}.")

            run_usershare_async(["add", share_name, path, description, acl, guest_arg], group, finished, check_new)

        dialog.connect("response", response)
        dialog.present()

    def choose_share_folder(self, entry: Gtk.Entry, parent: Gtk.Window) -> None:
        if getattr(parent, "_folder_chooser", None):
            parent._folder_chooser.present()
            return
        chooser = Gtk.FileChooserDialog(
            title="Choose a folder to share",
            transient_for=parent,
            modal=True,
            action=Gtk.FileChooserAction.SELECT_FOLDER,
        )
        chooser.add_button("Cancel", Gtk.ResponseType.CANCEL)
        chooser.add_button("Select Folder", Gtk.ResponseType.ACCEPT)
        initial = Path(entry.get_text()).expanduser() if entry.get_text() else self.current_dir
        if initial.is_dir():
            try:
                chooser.set_current_folder(Gio.File.new_for_path(str(initial)))
            except GLib.Error:
                pass
        parent._folder_chooser = chooser

        def response(dialog: Gtk.FileChooserDialog, result: int) -> None:
            if result == Gtk.ResponseType.ACCEPT:
                selected = dialog.get_file()
                if selected and selected.get_path():
                    entry.set_text(selected.get_path())
            dialog.destroy()
            parent._folder_chooser = None

        chooser.connect("response", response)
        chooser.present()

    def confirm_remove_share(self, share: dict[str, str]) -> None:
        dialog = Gtk.MessageDialog(
            transient_for=self,
            modal=True,
            message_type=Gtk.MessageType.WARNING,
            buttons=Gtk.ButtonsType.CANCEL,
            text=f"Remove the ‘{share['name']}’ network share?",
        )
        dialog.add_button("Remove Share", Gtk.ResponseType.ACCEPT)
        group = usershare_authorization_group()
        if group is not None:
            dialog.set_property(
                "secondary-text",
                "An administrator prompt will authorize the Samba group for this removal only.",
            )

        def response(_dialog: Gtk.Dialog, result: int) -> None:
            dialog.destroy()
            if result != Gtk.ResponseType.ACCEPT:
                return
            if not os.path.isfile("/usr/bin/net"):
                self.share_status.set_text("Samba's net command is not available.")
                return
            self.share_status.set_text("Removing share…")

            def finished(result: subprocess.CompletedProcess) -> None:
                if result.returncode != 0:
                    message = result.stderr.strip() or "Could not remove share."
                    self.share_status.set_text(message)
                    self.show_error("Could not remove share", message)
                    return
                self.update_authorized_shares(share["name"], None)
                self.refresh_shares()
                self.share_status.set_text(f"Removed share ‘{share['name']}’.")

            run_usershare_async(["delete", share["name"]], group, finished)

        dialog.connect("response", response)
        dialog.present()


class FileShareApplication(Gtk.Application):
    def __init__(self) -> None:
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE)

    def do_command_line(self, command_line: Gio.ApplicationCommandLine) -> int:
        try:
            return self.handle_command_line(command_line)
        except Exception as exc:
            window = next((item for item in self.get_windows() if isinstance(item, ManagerWindow)), None)
            if window:
                window.show_error("Could not open Files & Shares", str(exc))
            return 1

    def handle_command_line(self, command_line: Gio.ApplicationCommandLine) -> int:
        arguments = command_line.get_arguments()[1:]
        self.activate()
        window = next((item for item in self.get_windows() if isinstance(item, ManagerWindow)), None)
        if window is None:
            return 1
        options = dict(arg[2:].split("=", 1) for arg in arguments if arg.startswith("--") and "=" in arg)
        flags = {arg for arg in arguments if arg.startswith("--") and "=" not in arg}
        page = options.get("page")
        if page in {"files", "network", "shares"}:
            window.stack.set_visible_child_name(page)
        if "directory" in options:
            window.stack.set_visible_child_name("files")
            window.go_to(Path(options["directory"]).expanduser())
        if "--add-share" in flags:
            window.stack.set_visible_child_name("shares")
            window.show_add_share_dialog(None, options.get("directory", ""))
        elif "edit-share" in options:
            window.stack.set_visible_child_name("shares")
            window.edit_user_share(options["edit-share"])
        elif "remove-share" in options:
            window.stack.set_visible_child_name("shares")
            window.with_live_user_share(options["remove-share"], window.confirm_remove_share)
        elif "--add-location" in flags:
            window.stack.set_visible_child_name("network")
            window.show_add_location_dialog(None)
        elif "--authorize-shares" in flags:
            window.stack.set_visible_child_name("shares")
            window.authorize_user_shares()
        elif "--access-controls" in flags:
            window.stack.set_visible_child_name("shares")
            window.show_access_controls()
        elif "share-details" in options:
            window.stack.set_visible_child_name("shares")
            share = next((item for item in window.shares
                          if item["name"].casefold() == options["share-details"].casefold()), None)
            if share:
                window.show_share_details(share)
            else:
                window.share_status.set_text("That share is no longer available. Refresh the share list.")
        elif options.get("open-location", "").lower().startswith("smb://"):
            window.stack.set_visible_child_name("network")
            window.open_network_location(options["open-location"])
        elif options.get("disconnect", "").lower().startswith("smb://"):
            window.stack.set_visible_child_name("network")
            mount = window.mount_for_uri(options["disconnect"])
            if mount:
                window.disconnect_mount(mount)
            else:
                window.network_status.set_text("That network location is no longer connected.")
        elif options.get("connect", "").lower().startswith("smb://"):
            window.stack.set_visible_child_name("network")
            window.connect_location(options["connect"])
        return 0

    def do_activate(self) -> None:
        window = self.props.active_window
        if window is None:
            window = ManagerWindow(self)
        window.present()


def main() -> int:
    if len(sys.argv) == 3 and sys.argv[1] == "--checked-add-share":
        try:
            arguments = json.loads(sys.argv[2])
        except ValueError:
            print("Invalid share arguments.", file=sys.stderr)
            return 1
        if not isinstance(arguments, list):
            return 1
        return checked_add_share(arguments)
    if "--version" in sys.argv:
        print("Files & Shares 1.0.0")
        return 0
    if "--applet-data" in sys.argv:
        shares, notes = read_local_shares()
        server = server_network_info()
        shares = [{**share, "details": share_connection_details(share, server)} for share in shares]
        locations = load_locations()
        mounts = []
        for mount in Gio.VolumeMonitor.get().get_mounts():
            root = mount.get_root()
            if root and root.get_uri().lower().startswith("smb://"):
                matched = [item for item in locations if smb_uri_contains(root.get_uri(), item["uri"])]
                mounts.extend(matched or [{"name": mount.get_name(), "uri": root.get_uri()}])
        print(json.dumps({"shares": shares, "server": server, "notes": notes,
                          "locations": locations, "mounts": mounts}))
        return 0
    app = FileShareApplication()
    return app.run(sys.argv)


if __name__ == "__main__":
    raise SystemExit(main())
