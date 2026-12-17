#!/usr/bin/python3 -I
"""Privileged, narrowly scoped Samba access management. Input is JSON on stdin."""

import ipaddress
import fcntl
import json
import os
from pathlib import Path
import pwd
import re
import subprocess
import sys
import tempfile

CONFIG = Path("/etc/samba/smb.conf")
INCLUDE = Path("/etc/samba/pop-share-manager-access.conf")
STATE = Path("/etc/samba/pop-share-manager-access.json")
MARKER = "# Files & Shares managed access controls"
USERNAME = re.compile(r"[a-z_][a-z0-9_-]{0,31}\Z")
SHARE = re.compile(r"[A-Za-z0-9_ .-]{1,80}\Z")
ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C", "HOME": "/root"}


def run(args, input_text=None):
    return subprocess.run(args, input=input_text, text=True, capture_output=True,
                          timeout=30, env=ENV)


def checked(args, input_text=None):
    result = run(args, input_text)
    if result.returncode:
        raise ValueError((result.stderr or result.stdout or "Command failed.").strip()[-800:])
    return result.stdout


def username(value):
    if not isinstance(value, str) or not USERNAME.fullmatch(value):
        raise ValueError("Use a lowercase Linux username containing letters, digits, underscores or hyphens.")
    return value


def regular_user(name):
    try:
        entry = pwd.getpwnam(username(name))
    except KeyError:
        raise ValueError("The Linux account does not exist.") from None
    if entry.pw_uid < 1000 or entry.pw_uid == 65534:
        raise ValueError("System accounts cannot be managed here.")
    return entry


def samba_users():
    users = {}
    for line in checked(["/usr/bin/pdbedit", "-L"]).splitlines():
        name = line.split(":", 1)[0]
        try:
            regular_user(name)
        except ValueError:
            continue
        users[name] = True
    return sorted(users)


def create_user(name, password, change=False):
    name = username(name)
    if not isinstance(password, str) or not password or any(c in password for c in "\r\n\0"):
        raise ValueError("Enter a nonempty password without line breaks.")
    existing = samba_users()
    if change and name not in existing:
        raise ValueError("This Samba account does not exist.")
    if not change and name in existing:
        raise ValueError("This Samba account already exists. Use Change password.")
    created = False
    try:
        try:
            regular_user(name)
        except ValueError:
            if change:
                raise
            try:
                pwd.getpwnam(name)
            except KeyError:
                checked(["/usr/sbin/useradd", "-M", "-s", "/usr/sbin/nologin", "--", name])
                created = True
            else:
                raise ValueError("This is a system account.") from None
        result = run(["/usr/bin/smbpasswd", "-s", *([] if change else ["-a"]), name],
                     password + "\n" + password + "\n")
        if result.returncode:
            raise ValueError("Samba rejected the password or account change.")
    except Exception:
        if created:
            run(["/usr/sbin/userdel", "--", name])
        raise


def parse_sections(text):
    sections, current = {}, None
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("[") and line.endswith("]"):
            current = sections.setdefault(line[1:-1], {})
        elif current is not None and "=" in line:
            key, value = line.split("=", 1)
            current[key.strip().casefold()] = value.strip()
    return sections


def safe_path(path):
    return (isinstance(path, str) and path.startswith("/")
            and not any(ord(char) < 32 or char in '%#;[]\\"' for char in path))


def share_inventory():
    sections = parse_sections(checked(["/usr/bin/testparm", "-s", str(CONFIG)]))
    sections.pop("global", None)
    for name, values in parse_sections(checked(["/usr/bin/net", "usershare", "info", "--long"])).items():
        if not any(key.casefold() == name.casefold() for key in sections):
            sections[name] = values
    return sections


def share_info(name, caller_uid, inventory=None):
    if not isinstance(name, str) or not SHARE.fullmatch(name) or name.casefold() in {
        "global", "homes", "printers", "print$", "ipc$",
    }:
        raise ValueError("This share cannot be managed.")
    inventory = share_inventory() if inventory is None else inventory
    found = next(((key, data) for key, data in inventory.items() if key.casefold() == name.casefold()), None)
    if not found:
        raise ValueError("The share no longer exists.")
    name, data = found
    path = data.get("path", "")
    if not safe_path(path):
        raise ValueError("The share needs a fixed, safe absolute folder path.")
    path = os.path.realpath(path)
    if not safe_path(path):
        raise ValueError("The resolved folder path cannot be used in Samba configuration.")
    info = os.stat(path)
    if not os.path.isdir(path) or info.st_uid != caller_uid:
        raise ValueError("Only folders owned by your Linux account can use these controls.")
    return name, path


def networks(values):
    if not isinstance(values, list) or len(values) > 64:
        raise ValueError("Enter up to 64 IP addresses or CIDR ranges per list.")
    result = []
    for value in values:
        if not isinstance(value, str):
            raise ValueError("Invalid IP address.")
        try:
            net = ipaddress.ip_network(value.strip(), strict=False)
        except ValueError:
            raise ValueError(f"Invalid IP address or CIDR range: {value}") from None
        if net.is_loopback or net.is_unspecified or net.is_multicast:
            raise ValueError("Loopback, unspecified and multicast addresses cannot be entered.")
        if net not in result:
            result.append(net)
    return result


def network_rules(allow, deny):
    allowed, denied = networks(allow), networks(deny)
    if not allowed:
        return [], [str(net) for net in denied]
    effective = list(allowed)
    for blocked in denied:
        remaining = []
        for net in effective:
            if net.version != blocked.version or not net.overlaps(blocked):
                remaining.append(net)
            elif blocked.subnet_of(net) and blocked != net:
                remaining.extend(net.address_exclude(blocked))
        effective = remaining
        if len(effective) > 512:
            raise ValueError("These ranges produce too many exceptions. Use smaller ranges.")
    return ["127.0.0.1", "::1", *map(str, ipaddress.collapse_addresses(
        [net for net in effective if net.version == 4])) ,
        *map(str, ipaddress.collapse_addresses([net for net in effective if net.version == 6]))], ["ALL"]


def disconnect_blocked(allow, deny):
    allowed, denied = networks(allow), networks(deny)
    ports = checked(["/usr/bin/testparm", "-s", "--parameter-name=smb ports", str(CONFIG)]).split()
    ports = {int(port) for port in ports if port.isdigit() and 0 < int(port) < 65536}
    if not ports:
        raise ValueError("Could not determine the Samba listening ports.")
    connections = checked(["/usr/bin/ss", "-Htn", "state", "established"])
    blocked = set()
    for line in connections.splitlines():
        fields = line.split()
        if len(fields) < 4:
            continue
        try:
            local_port = int(fields[-2].rsplit(":", 1)[1])
            peer = ipaddress.ip_address(fields[-1].rsplit(":", 1)[0].strip("[]").split("%")[0])
            peer = getattr(peer, "ipv4_mapped", None) or peer
        except (ValueError, IndexError):
            continue
        if local_port not in ports or peer.is_loopback:
            continue
        if any(peer in net for net in denied) or (allowed and not any(peer in net for net in allowed)):
            blocked.add(str(peer))
    for address in sorted(blocked):
        checked(["/usr/bin/smbcontrol", "smbd", "kill-client-ip", address])


def load_state():
    if not STATE.exists():
        return {"network": None, "shares": {}}
    if STATE.is_symlink():
        raise ValueError("The managed state must be a regular file.")
    STATE.chmod(0o600)
    return json.loads(STATE.read_text())


def render(state):
    lines = ["# Generated by Files & Shares. Edit through Access controls.", "[global]"]
    network = state.get("network")
    if network is not None:
        allow, deny = network_rules(network["allow"], network["deny"])
        lines.extend([f"hosts allow = {' '.join(allow)}", f"hosts deny = {' '.join(deny)}"])
    for name, policy in sorted(state["shares"].items()):
        owner = regular_user(policy["owner"]).pw_name
        path = policy["path"]
        if not SHARE.fullmatch(name) or not safe_path(path):
            raise ValueError("Invalid saved share policy.")
        users = policy["users"]
        if not users:
            raise ValueError("At least one account must have access to each managed share.")
        for user, permission in users.items():
            regular_user(user)
            if permission not in {"read", "write"}:
                raise ValueError("Invalid permission.")
        writers = [user for user, permission in users.items() if permission == "write"]
        lines.extend(["", f"[{name}]", f"path = {path}", f"force user = {owner}",
                      f"valid users = {' '.join(sorted(users))}", "guest ok = no", "guest only = no",
                      "admin users =", "force group =",
                      "read only = yes", "read list =", f"write list = {' '.join(sorted(writers))}"])
    return "\n".join(lines) + "\n"


def atomic_write(path, content, mode=0o644):
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as stream:
        tmp = Path(stream.name)
        try:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
            os.fchmod(stream.fileno(), mode)
        except Exception:
            tmp.unlink(missing_ok=True)
            raise
    try:
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def commit(state):
    if CONFIG.is_symlink() or not CONFIG.is_file():
        raise ValueError("The Samba configuration must be a regular file.")
    original = CONFIG.read_text()
    addition = f"\n{MARKER}\n[global]\ninclude = {INCLUDE}\n"
    if MARKER in original and addition.strip() not in original:
        raise ValueError("The managed include was changed manually. Restore it before continuing.")
    main = original if MARKER in original else original.rstrip() + addition
    generated = render(state)
    # Validate the exact candidate before changing any live configuration.
    with tempfile.TemporaryDirectory(prefix="pop-share-check-") as directory:
        base = Path(directory)
        candidate_include = base / "access.conf"
        candidate_main = base / "smb.conf"
        candidate_include.write_text(generated)
        candidate_main.write_text(main.replace(f"include = {INCLUDE}", f"include = {candidate_include}"))
        effective = parse_sections(checked(["/usr/bin/testparm", "-s", str(candidate_main)]))
        for name, policy in state["shares"].items():
            section = next((value for key, value in effective.items() if key.casefold() == name.casefold()), {})
            words = lambda key: set(section.get(key, "").split())
            writers = {user for user, access in policy["users"].items() if access == "write"}
            if (section.get("force user") != policy["owner"] or section.get("path") != policy["path"]
                    or words("valid users") != set(policy["users"]) or words("write list") != writers
                    or words("read list") or words("admin users")
                    or section.get("read only", "yes").casefold() not in {"yes", "true", "1"}):
                raise ValueError("Samba did not accept the share configuration.")
        if state.get("network") is not None:
            allow, deny = network_rules(state["network"]["allow"], state["network"]["deny"])
            global_section = effective.get("global", {})
            if (set(global_section.get("hosts allow", "").split()) != set(allow)
                    or set(global_section.get("hosts deny", "").split()) != set(deny)):
                raise ValueError("Samba did not accept the global IP rules.")
    previous = {path: path.read_text() if path.exists() else None for path in (CONFIG, INCLUDE, STATE)}
    mode = CONFIG.stat().st_mode & 0o777
    # Retain an original configuration backup when first installing the include.
    if MARKER not in original:
        backup = CONFIG.with_name("smb.conf.pop-share-manager-backup")
        if backup.exists() and backup.read_text() != original:
            raise ValueError("The original backup already exists. Review it before enabling controls.")
        if not backup.exists():
            atomic_write(backup, original, mode)
    try:
        atomic_write(INCLUDE, generated)
        atomic_write(CONFIG, main, mode)
        atomic_write(STATE, json.dumps(state, indent=2) + "\n", 0o600)
        checked(["/usr/bin/systemctl", "reload", "smbd"])
    except Exception:
        for path, content in previous.items():
            if content is None:
                path.unlink(missing_ok=True)
            else:
                atomic_write(path, content, mode if path == CONFIG else 0o600 if path == STATE else 0o644)
        run(["/usr/bin/systemctl", "reload", "smbd"])
        raise


def account_sids():
    output = checked(["/usr/bin/pdbedit", "-L", "-v"])
    result = {}
    for block in output.split("Unix username:")[1:]:
        name = block.splitlines()[0].strip()
        match = re.search(r"^User SID:\s*(S-[\d-]+)", block, re.MULTILINE)
        if match:
            result[match.group(1)] = name
    return result


def initial_permissions(data, users, sids):
    permissions = {}
    acl = data.get("usershare_acl", "")
    if acl:
        entries = {}
        for entry in acl.split(","):
            if ":" in entry:
                principal, mode = entry.rsplit(":", 1)
                entries[sids.get(principal, principal).casefold()] = mode.upper()
        for user in users:
            mode = entries.get(user.casefold(), entries.get("everyone", entries.get("s-1-1-0", "")))
            if mode in {"R", "F"}:
                permissions[user] = "write" if mode == "F" else "read"
        return permissions
    def names(key):
        return {part.strip('"').casefold() for part in re.split(r"[\s,]+", data.get(key, "")) if part}
    valid, invalid = names("valid users"), names("invalid users")
    readers, writers = names("read list"), names("write list")
    readonly = data.get("read only", "yes").casefold() not in {"no", "false", "0"}
    for user in users:
        key = user.casefold()
        if (not valid or key in valid) and key not in invalid:
            permissions[user] = "write" if key in writers or (not readonly and key not in readers) else "read"
    return permissions


def state_for(caller):
    state = load_state()
    sections = parse_sections(checked(["/usr/bin/testparm", "-s", "-v", str(CONFIG)]))
    global_settings = sections.get("global", {})
    users, sids = samba_users(), account_sids()
    shares = share_inventory()
    inventory = []
    for name, data in shares.items():
        try:
            valid_name, path = share_info(name, caller.pw_uid, shares)
        except (ValueError, OSError):
            continue
        inventory.append({"name": valid_name, "path": path,
                          "permissions": initial_permissions(data, users, sids)})
    return {"users": users, "shares": inventory, "managed": state,
            "current_network": {"allow": global_settings.get("hosts allow", ""),
                                "deny": global_settings.get("hosts deny", "")}}


def main():
    if os.geteuid() != 0:
        raise ValueError("Administrator authorization is required.")
    try:
        caller = regular_user(pwd.getpwuid(int(os.environ["PKEXEC_UID"])).pw_name)
    except (KeyError, ValueError):
        raise ValueError("A regular user must authorize this operation.") from None
    raw = sys.stdin.read(65537)
    if len(raw) > 65536:
        raise ValueError("Request is too large.")
    request = json.loads(raw)
    if not isinstance(request, dict):
        raise ValueError("Invalid request.")
    action = request.get("action")
    with open(CONFIG.parent / ".pop-share-manager-access.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if action == "state":
            return state_for(caller)
        return change_state(action, request, caller)


def change_state(action, request, caller):
    warning = ""
    if action in {"create_user", "change_password"}:
        create_user(request.get("username"), request.get("password"), action == "change_password")
    elif action == "network":
        state = load_state()
        allow, deny = request.get("allow"), request.get("deny")
        network_rules(allow, deny)
        state["network"] = {"allow": allow, "deny": deny}
        commit(state)
        try:
            disconnect_blocked(allow, deny)
        except (ValueError, OSError, subprocess.SubprocessError):
            warning = "IP rules saved. Some existing connections may need to reconnect."
    elif action == "reset_network":
        state = load_state()
        state["network"] = None
        commit(state)
    elif action == "share":
        name, path = share_info(request.get("share"), caller.pw_uid)
        users = request.get("users")
        if (not isinstance(users, dict) or not users or not set(users).issubset(samba_users())
                or any(permission not in {"read", "write"} for permission in users.values())):
            raise ValueError("Select at least one existing Samba account.")
        flags = ["-r", "-x"] + (["-w"] if "write" in users.values() else [])
        for flag in flags:
            result = run(["/usr/sbin/runuser", "-u", caller.pw_name, "--", "/usr/bin/test", flag, path])
            if result.returncode:
                raise ValueError("Your Linux account lacks the requested folder permissions.")
        state = load_state()
        state["shares"][name] = {"path": path, "owner": caller.pw_name, "users": users}
        commit(state)
        try:
            checked(["/usr/bin/smbcontrol", "smbd", "close-share", name])
        except (ValueError, OSError, subprocess.SubprocessError):
            warning = "Permissions saved. Existing connections may need to reconnect."
    elif action == "reset_share":
        name = request.get("share")
        state = load_state()
        policy = state["shares"].get(name)
        if not policy or policy["owner"] != caller.pw_name:
            raise ValueError("This share has no access rules owned by your account.")
        del state["shares"][name]
        commit(state)
        try:
            checked(["/usr/bin/smbcontrol", "smbd", "close-share", name])
        except (ValueError, OSError, subprocess.SubprocessError):
            warning = "Permissions restored. Existing connections may need to reconnect."
    else:
        raise ValueError("Unknown operation.")
    try:
        return {"ok": True, "state": state_for(caller), **({"warning": warning} if warning else {})}
    except (ValueError, OSError, subprocess.SubprocessError):
        return {"ok": True, "warning": "Saved. Refresh to reload access settings."}


if __name__ == "__main__":
    try:
        print(json.dumps(main()))
    except (ValueError, KeyError, OSError, subprocess.SubprocessError) as error:
        print(json.dumps({"error": str(error)}))
        sys.exit(1)
