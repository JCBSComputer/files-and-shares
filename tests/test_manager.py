import os
import contextlib
import io
import json
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import pop_share_manager as manager


class ManagerTests(unittest.TestCase):
    def test_server_info_uses_current_device(self):
        def network_result(arguments, **_kwargs):
            if "route" in arguments:
                value = [{"dev": "testlan", "metric": 1}]
            else:
                value = [{"ifname": "testlan", "addr_info": [
                    {"family": "inet", "scope": "global", "local": "192.0.2.7"}
                ]}]
            return SimpleNamespace(stdout=json.dumps(value))

        for username, hostname in (("first-user", "first-host"), ("second-user", "second-host")):
            with (
                patch.object(manager.shutil, "which", side_effect=lambda name: "/usr/bin/ip" if name == "ip" else None),
                patch.object(manager.subprocess, "run", side_effect=network_result),
                patch.object(manager.pwd, "getpwuid", return_value=SimpleNamespace(pw_name=username)),
                patch.object(manager.socket, "gethostname", return_value=hostname),
                patch.object(manager, "samba_user_sid") as lookup,
                patch.object(manager, "windows_discovery_info", return_value={}),
            ):
                info = manager.server_network_info()
            lookup.assert_not_called()
            self.assertEqual(info["username"], username)
            self.assertEqual(info["hostname"], hostname)
            self.assertEqual(info["addresses"], [{"address": "192.0.2.7", "interface": "testlan"}])

    def test_saved_locations_are_private_and_never_store_credentials(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            locations = base / "config" / "locations.json"
            cache = base / "cache" / "shares.json"
            with patch.object(manager, "LOCATIONS_FILE", locations), patch.object(manager, "CACHE_FILE", cache):
                manager.save_locations([{"name": "NAS", "uri": "smb://server/share"}])
                manager.save_cached_user_shares([{"name": "Photos", "path": "/example", "kind": "usershare"}])
                self.assertEqual(stat.S_IMODE(locations.parent.stat().st_mode), 0o700)
                self.assertEqual(stat.S_IMODE(locations.stat().st_mode), 0o600)
                self.assertEqual(stat.S_IMODE(cache.parent.stat().st_mode), 0o700)
                self.assertEqual(stat.S_IMODE(cache.stat().st_mode), 0o600)
                for uri in ("smb://user@server/share", "smb://user:password@server/share",
                            "smb://server/share?token=secret", "smb://server/share#secret"):
                    with self.assertRaises(ValueError):
                        manager.save_locations([{"name": "Invalid", "uri": uri}])
                self.assertEqual(manager.load_locations(), [{"name": "NAS", "uri": "smb://server/share"}])
                locations.write_text('[{"name":"Legacy","uri":"smb://user:password@server/share"}]')
                locations.chmod(0o644)
                self.assertEqual(manager.load_locations(), [])
                self.assertEqual(stat.S_IMODE(locations.stat().st_mode), 0o600)

    def test_private_storage_does_not_follow_symlinks(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            target = base / "target"
            target.write_text("{}")
            target.chmod(0o644)
            link = base / "link"
            link.symlink_to(target)
            with self.assertRaises(OSError):
                manager.read_private_json(link)
            self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o644)
            folder = base / "folder"
            folder.mkdir()
            linked_folder = base / "linked-folder"
            linked_folder.symlink_to(folder, target_is_directory=True)
            with self.assertRaises(OSError):
                manager.write_private_json(linked_folder / "data.json", {})
            self.assertFalse((folder / "data.json").exists())

    def test_discovery_install_uses_bundled_files_without_downloads(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            commands = base / "bin"
            commands.mkdir()
            for name in ("dirname", "install"):
                (commands / name).symlink_to(shutil.which(name))
            systemctl = commands / "systemctl"
            systemctl.write_text('#!/bin/sh\n[ "$1" != is-active ]\n')
            systemctl.chmod(0o755)
            home = base / "home"
            home.mkdir()
            env = dict(os.environ, HOME=str(home), XDG_CONFIG_HOME=str(base / "config"), PATH=str(commands))
            project = Path(__file__).resolve().parents[1]
            result = subprocess.run(["/bin/sh", str(project / "install-windows-discovery.sh")],
                                    env=env, capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, 0, result.stderr)
            installed = home / ".local/lib/pop-share-manager"
            self.assertEqual((installed / "wsdd").read_bytes(), (project / "wsdd").read_bytes())
            self.assertTrue((installed / "wsdd-copyright").is_file())
            self.assertTrue((base / "config/systemd/user/pop-share-windows-discovery.service").is_file())

    def test_samba_account_acl(self):
        sid = "S-1-5-21-1-2-3-1000"
        result = SimpleNamespace(returncode=0, stdout=f"{sid} 1 (User) WORKGROUP\\alice\n")
        with patch.object(manager.subprocess, "run", return_value=result):
            self.assertEqual(manager.samba_user_sid("alice"), sid)
        with patch.object(manager.subprocess, "run", return_value=SimpleNamespace(returncode=1, stdout="")):
            self.assertEqual(manager.samba_user_sid("alice"), "")
        self.assertEqual(manager.simple_share_acl(f"{sid}:F,"), (sid, "F"))
        self.assertIsNone(manager.simple_share_acl("Everyone:R,alice:F,"))
        server = {"hostname": "pop-os", "username": "alice", "username_sid": sid,
                  "addresses": [], "port": 445}
        details = manager.share_connection_details(
            {"name": "Photos", "kind": "usershare", "usershare_acl": f"{sid}:F,"}, server)
        self.assertEqual(details["access"], "Read/write")
        self.assertEqual(details["allowed_users"], "alice")

    def test_windows_discovery_states(self):
        def state(load, active):
            return SimpleNamespace(returncode=0, stdout=f"LoadState={load}\nActiveState={active}\n")

        missing = state("not-found", "inactive")
        stopped = state("loaded", "inactive")
        running = state("loaded", "active")
        for results, expected in (
            ([running], {"status": "running", "action": ""}),
            ([stopped, missing, missing], {"status": "stopped", "action": "start"}),
            ([missing, running, missing], {"status": "running", "action": ""}),
            ([missing, missing, missing], {"status": "not installed", "action": "setup"}),
        ):
            with patch.object(manager.subprocess, "run", side_effect=results):
                self.assertEqual(manager.windows_discovery_info(), expected)
        with patch.object(manager.subprocess, "run", side_effect=OSError()):
            self.assertEqual(manager.windows_discovery_info()["status"], "unavailable")

    def test_parse_user_and_configured_shares(self):
        shares = manager.parse_usershares("[Photos]\npath=/home/me/Photos\ncomment=Pictures\n")
        self.assertEqual(shares[0]["kind"], "usershare")
        self.assertEqual(shares[0]["path"], "/home/me/Photos")
        configured = manager.parse_smb_config(
            "[global]\nworkgroup=WORKGROUP\n[Public]\npath=/srv/public\n[printers]\npath=/tmp\n"
        )
        self.assertEqual([share["name"] for share in configured], ["Public"])
        inherited = manager.parse_smb_config(
            "[global]\nread only=No\nvalid users=alice\n[Public]\npath=/srv/public\n"
        )[0]
        self.assertEqual(inherited["read only"], "No")
        self.assertEqual(inherited["valid users"], "alice")

    def test_connection_details_for_every_address(self):
        server = {
            "hostname": "pop-os", "samba_name": "FILES", "workgroup": "WORKGROUP",
            "username": "alice", "port": 445,
            "addresses": [{"address": "192.168.1.4", "interface": "eth0"},
                          {"address": "10.0.0.4", "interface": "wlan0"}],
        }
        share = {"name": "Photo Archive", "path": "/srv/photos", "kind": "configured",
                 "read only": "No", "valid users": "alice", "cached": "yes"}
        details = manager.share_connection_details(share, server)
        self.assertEqual(details["connections"][0]["smb"], "smb://192.168.1.4/Photo%20Archive")
        self.assertEqual(details["connections"][1]["windows"], r"\\10.0.0.4\Photo Archive")
        self.assertEqual(len(details["connections"]), 4)
        self.assertEqual(details["allowed_users"], "alice")
        self.assertEqual(details["access"], "Read/write")
        self.assertIn("may be out of date", details["summary"])
        self.assertIn("Workgroup: WORKGROUP", details["summary"])
        server["port"] = 1445
        custom = manager.share_connection_details(share, server)
        self.assertEqual(custom["connections"][0]["smb"], "smb://192.168.1.4:1445/Photo%20Archive")
        self.assertEqual(custom["connections"][0]["windows"], "")
        homes = manager.share_connection_details({"name": "homes", "kind": "configured"}, server)
        self.assertEqual(homes["connections"], [])

    def test_smb_mount_matching(self):
        self.assertTrue(manager.smb_uri_contains("smb://user@NAS:445/My%20Share/", "smb://nas/My Share/sub"))
        self.assertFalse(manager.smb_uri_contains("smb://nas/share", "smb://nas/share-other"))
        self.assertFalse(manager.smb_uri_contains("smb://nas/share", "smb://other/share"))
        self.assertFalse(manager.smb_uri_contains("smb://nas/share", "smb://nas:invalid/share"))

    def test_authorization_command_runs_net_as_current_user(self):
        command = manager.usershare_command(["info", "--long"], 983)
        self.assertEqual(command[:4], ["/usr/bin/pkexec", "--disable-internal-agent", "/usr/bin/setpriv",
                                       f"--reuid={os.getuid()}"])
        self.assertIn("--no-new-privs", command)
        self.assertIn("--bounding-set=-all", command)
        self.assertEqual(command[-4:], ["/usr/bin/net", "usershare", "info", "--long"])
        self.assertEqual(manager.usershare_command(["info"]), ["/usr/bin/net", "usershare", "info"])
        checked = manager.usershare_command(["add", "Photos", "/tmp", "", "Everyone:R", "guest_ok=n"], 983, True)
        self.assertIn("--checked-add-share", checked)
        self.assertEqual(checked[checked.index("--checked-add-share") - 1], str(Path(manager.__file__).resolve()))

    def test_authorization_only_for_samba_group_directory(self):
        result = subprocess.CompletedProcess([], 0, "/test/usershares\n", "")
        info = SimpleNamespace(st_mode=stat.S_IFDIR | 0o1770, st_gid=983)
        with patch.object(manager.os, "geteuid", return_value=1000), \
             patch.object(manager.os.path, "isfile", return_value=True), \
             patch.object(manager.grp, "getgrnam", return_value=SimpleNamespace(gr_gid=983)), \
             patch.object(manager.subprocess, "run", return_value=result), \
             patch.object(manager.os, "stat", return_value=info), \
             patch.object(manager.os, "access", return_value=False):
            self.assertEqual(manager.usershare_authorization_group(), 983)
            info.st_gid = 0
            self.assertIsNone(manager.usershare_authorization_group())

    def test_cache_round_trip(self):
        with tempfile.TemporaryDirectory() as directory:
            cache = Path(directory) / "cache" / "shares.json"
            with patch.object(manager, "CACHE_FILE", cache):
                self.assertIsNone(manager.cached_user_shares())
                shares = [{"name": "Photos", "path": "/tmp/photos", "kind": "usershare"}]
                manager.save_cached_user_shares(shares)
                self.assertEqual(manager.cached_user_shares(), shares)
                self.assertEqual(stat.S_IMODE(cache.stat().st_mode), 0o600)

    @unittest.skipUnless(shutil.which("net"), "Samba net command is not installed")
    def test_real_samba_lifecycle_in_temporary_config(self):
        with tempfile.TemporaryDirectory(prefix="pop-share-test-") as directory:
            base = Path(directory)
            (base / "usershares").mkdir()
            (base / "folder").mkdir()
            config = base / "smb.conf"
            config.write_text(
                f"[global]\nusershare path = {base}/usershares\n"
                "usershare max shares = 100\nusershare owner only = yes\n",
                encoding="utf-8",
            )
            original = manager.usershare_command

            def isolated_command(arguments, group=None, check_new=False):
                command = original(arguments, None)
                return [command[0], "-s", str(config), *command[1:]]

            def run(arguments):
                results = []
                manager.run_usershare_async(arguments, None, results.append)
                context = manager.GLib.MainContext.default()
                deadline = time.monotonic() + 10
                while not results and time.monotonic() < deadline:
                    context.iteration(False)
                    time.sleep(0.01)
                self.assertTrue(results, "Samba command timed out")
                self.assertEqual(results[0].returncode, 0, results[0].stderr)
                return results[0].stdout

            with patch.object(manager, "usershare_command", side_effect=isolated_command):
                # The well-known SID avoids resolving "Everyone" through smbd.
                run(["add", "Photos", str(base / "folder"), "Pictures", "S-1-1-0:R", "guest_ok=n"])
                shares = manager.parse_usershares(run(["info", "--long"]))
                self.assertEqual(shares[0]["name"], "Photos")
                self.assertEqual(shares[0]["path"], str(base / "folder"))
                run(["add", "Photos", str(base / "folder"), "Updated", "S-1-1-0:F", "guest_ok=n"])
                updated = manager.parse_usershares(run(["info", "--long"]))[0]
                self.assertEqual(updated["comment"], "Updated")
                self.assertIn(updated["usershare_acl"], ("S-1-1-0:F,", "Everyone:F,"))
                run(["delete", "Photos"])
                self.assertEqual(manager.parse_usershares(run(["info", "--long"])), [])

            net = ("/usr/bin/net", "-s", str(config))
            arguments = ["Photos", str(base / "folder"), "Pictures", "S-1-1-0:R", "guest_ok=n"]
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                self.assertEqual(manager.checked_add_share(arguments, net), 0)
            self.assertEqual(json.loads(output.getvalue())[0]["name"], "Photos")
            errors = io.StringIO()
            with contextlib.redirect_stderr(errors):
                self.assertNotEqual(manager.checked_add_share(arguments, net), 0)
            self.assertIn("already exists", errors.getvalue())


if __name__ == "__main__":
    unittest.main()
