"""Opt-in real SMB test. Requires xvfb-run, smbd and a working GVfs FUSE session."""

import os
import pwd
import signal
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import pop_share_manager as manager

Gio, GLib, Gtk = manager.Gio, manager.GLib, manager.Gtk


def unmount_test_share(port):
    for mount in Gio.VolumeMonitor.get().get_mounts():
        root = mount.get_root()
        if not root or not root.get_uri().startswith(f"smb://127.0.0.1:{port}/smoke/"):
            continue
        loop = GLib.MainLoop()

        def unmounted(item, result, *_):
            try:
                item.unmount_with_operation_finish(result)
            except GLib.Error:
                pass
            loop.quit()

        mount.unmount_with_operation(Gio.MountUnmountFlags.FORCE, None, None, unmounted, None)
        timer = GLib.timeout_add_seconds(5, lambda: (loop.quit(), False)[-1])
        loop.run()
        if GLib.MainContext.default().find_source_by_id(timer):
            GLib.source_remove(timer)


def main():
    with tempfile.TemporaryDirectory(prefix="pop-share-smb-gui-") as directory:
        base = Path(directory)
        for name in ("private", "state", "lock", "cache", "pid", "ncalrpc", "share"):
            (base / name).mkdir()
        (base / "share" / "example.txt").write_text("test")
        (base / "share" / "subfolder").mkdir()
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        config = base / "smb.conf"
        config.write_text(f"""[global]
server role = standalone server
interfaces = 127.0.0.1
bind interfaces only = yes
smb ports = {port}
private dir = {base}/private
state directory = {base}/state
lock directory = {base}/lock
cache directory = {base}/cache
pid directory = {base}/pid
ncalrpc dir = {base}/ncalrpc
log file = {base}/log
map to guest = Bad User
guest account = {pwd.getpwuid(os.getuid()).pw_name}
[Smoke]
path = {base}/share
guest ok = yes
read only = yes
""")
        with (base / "output").open("w") as output:
            server = subprocess.Popen(
                ["/usr/sbin/smbd", "-F", "--no-process-group", "-s", str(config)],
                stdout=output, stderr=output, start_new_session=True,
            )
            try:
                for _ in range(70):
                    if server.poll() is not None:
                        raise RuntimeError("smbd exited")
                    try:
                        with socket.create_connection(("127.0.0.1", port), timeout=0.1):
                            break
                    except OSError:
                        time.sleep(0.1)
                else:
                    raise RuntimeError("smbd failed to listen")

                app = Gtk.Application(application_id="org.popshare.SmbSmoke", flags=Gio.ApplicationFlags.NON_UNIQUE)
                assert app.register(None)
                window = manager.ManagerWindow(app)
                operation = Gio.MountOperation()

                def password(op, *_):
                    op.set_anonymous(True)
                    op.reply(Gio.MountOperationResult.HANDLED)

                operation.connect("ask-password", password)
                opened = []
                uri = f"smb://127.0.0.1:{port}/Smoke/subfolder"
                context = GLib.MainContext.default()

                def wait_until(predicate):
                    deadline = time.monotonic() + 15
                    while not predicate() and time.monotonic() < deadline:
                        while context.pending():
                            context.iteration(False)
                        time.sleep(0.01)
                    assert predicate(), window.network_status.get_text()

                with patch.object(Gtk.MountOperation, "new", return_value=operation), patch.object(
                    Gio.AppInfo, "launch_default_for_uri", side_effect=lambda uri, _: opened.append(uri) or True,
                ):
                    window.open_network_location(uri)
                    wait_until(lambda: bool(opened))
                assert opened[0].startswith("file:///run/user/"), opened
                assert opened[0].endswith("/subfolder"), opened
                assert Gio.File.new_for_uri(opened[0]).query_exists(None)
                mount = window.mount_for_uri(uri)
                assert mount
                window.disconnect_mount(mount)
                wait_until(lambda: "disconnected" in window.network_status.get_text())
                window.destroy()
                app.quit()
                print("Real SMB mount, subfolder opening, and disconnect through GTK passed.")
            finally:
                try:
                    unmount_test_share(port)
                finally:
                    if server.poll() is None:
                        os.killpg(server.pid, signal.SIGTERM)
                        try:
                            server.wait(timeout=5)
                        except subprocess.TimeoutExpired:
                            os.killpg(server.pid, signal.SIGKILL)
                            server.wait()


if __name__ == "__main__":
    main()
