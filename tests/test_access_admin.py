import ipaddress
import os
from pathlib import Path
import pwd
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import samba_access_admin as admin


class AccessAdminTests(unittest.TestCase):
    def test_password_is_only_sent_on_stdin(self):
        with patch.object(admin, "samba_users", return_value=[]), \
             patch.object(admin, "regular_user"), \
             patch.object(admin, "run", return_value=SimpleNamespace(returncode=0)) as run:
            admin.create_user("alice", "private-password")
            args, password = run.call_args.args
            self.assertEqual(args, ["/usr/bin/smbpasswd", "-s", "-a", "alice"])
            self.assertEqual(password, "private-password\nprivate-password\n")
        with self.assertRaises(ValueError):
            admin.create_user("alice", "bad\npassword")

    def test_disconnects_only_blocked_clients(self):
        calls = []
        def checked(args, input_text=None):
            calls.append(args)
            if args[0].endswith("testparm"):
                return "445 139"
            if args[0].endswith("ss"):
                return ("0 0 192.168.1.2:445 192.168.1.9:50000\n"
                        "0 0 192.168.1.2:445 192.168.1.10:50001\n"
                        "0 0 192.168.1.2:445 10.0.0.1:50002\n"
                        "0 0 192.168.1.2:22 10.0.0.2:50003\n")
            return ""
        with patch.object(admin, "checked", side_effect=checked):
            admin.disconnect_blocked(["192.168.1.0/24"], ["192.168.1.10"])
        killed = [args[-1] for args in calls if "kill-client-ip" in args]
        self.assertEqual(killed, ["10.0.0.1", "192.168.1.10"])

    def test_ip_rules_exclude_blocks_from_whitelist(self):
        allow, deny = admin.network_rules(["192.168.1.0/24", "2001:db8::/126"],
                                          ["192.168.1.10", "2001:db8::2"])
        networks = [ipaddress.ip_network(value, strict=False) for value in allow]
        for address, expected in (("192.168.1.9", True), ("192.168.1.10", False),
                                  ("2001:db8::1", True), ("2001:db8::2", False)):
            self.assertEqual(any(ipaddress.ip_address(address) in net for net in networks), expected)
        self.assertEqual(deny, ["ALL"])
        self.assertEqual(admin.network_rules([], ["10.0.0.5"]), ([], ["10.0.0.5/32"]))
        for value in ("not-an-ip", "127.0.0.1", "224.0.0.1"):
            with self.assertRaises(ValueError):
                admin.network_rules([value], [])

    def test_initial_permissions(self):
        users = ["alice", "bob", "carol"]
        self.assertEqual(admin.initial_permissions(
            {"valid users": "alice bob", "read only": "yes", "write list": "bob"}, users, {}),
            {"alice": "read", "bob": "write"})
        self.assertEqual(admin.initial_permissions(
            {"usershare_acl": "S-1-5-21-1-2-3-1000:F,Everyone:R,"}, users,
            {"S-1-5-21-1-2-3-1000": "alice"}),
            {"alice": "write", "bob": "read", "carol": "read"})

    def test_real_testparm_and_rollback(self):
        user = pwd.getpwuid(os.getuid()).pw_name
        if os.getuid() < 1000:
            self.skipTest("A regular Linux account is required.")
        with tempfile.TemporaryDirectory(prefix="pop-share-policy-") as directory:
            base = Path(directory)
            config, include, state_file = base / "smb.conf", base / "access.conf", base / "state.json"
            original = f"[global]\n[Photos]\npath = {base}\nread only = no\n"
            config.write_text(original)
            state = {"network": {"allow": ["192.168.1.0/24"], "deny": ["192.168.1.10"]},
                     "shares": {"Photos": {"path": str(base), "owner": user, "users": {user: "write"}}}}
            real_checked = admin.checked
            def checked(args, input_text=None):
                if args[0].endswith("systemctl"):
                    return ""
                return real_checked(args, input_text)
            with patch.multiple(admin, CONFIG=config, INCLUDE=include, STATE=state_file), \
                 patch.object(admin, "checked", side_effect=checked):
                admin.commit(state)
                self.assertTrue(state_file.exists())
                for address, expected in (("192.168.1.9", "Allow"), ("192.168.1.10", "Deny"),
                                          ("10.0.0.1", "Deny")):
                    result = subprocess.run(["testparm", "-s", str(config), "client", address],
                                            capture_output=True, text=True, check=True)
                    self.assertIn(f"{expected} connection from client", result.stderr)
                before = (config.read_text(), include.read_text(), state_file.read_text())
                def fail_reload(args, input_text=None):
                    if args[0].endswith("systemctl"):
                        raise ValueError("reload failed")
                    return real_checked(args, input_text)
                real_run = admin.run
                def run(args, input_text=None):
                    return None if args[0].endswith("systemctl") else real_run(args, input_text)
                with patch.object(admin, "checked", side_effect=fail_reload), \
                     patch.object(admin, "run", side_effect=run):
                    with self.assertRaisesRegex(ValueError, "reload failed"):
                        admin.commit({"network": None, "shares": {}})
                self.assertEqual(before, (config.read_text(), include.read_text(), state_file.read_text()))


if __name__ == "__main__":
    unittest.main()
