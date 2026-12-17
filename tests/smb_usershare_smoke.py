"""Exercise authenticated usershare reads and writes in an isolated Samba instance."""

import os
import pwd
import secrets
import shutil
import signal
import socket
import subprocess
import tempfile
import time
from pathlib import Path


def main():
    client = shutil.which("smbclient")
    if not client:
        raise SystemExit("smbclient is required for this smoke test.")
    with tempfile.TemporaryDirectory(prefix="pop-share-auth-") as directory:
        base = Path(directory)
        for name in ("private", "state", "lock", "cache", "pid", "ncalrpc", "shares", "folder"):
            (base / name).mkdir()
        (base / "shares").chmod(0o1770)
        (base / "folder/example.txt").write_text("hello")
        (base / "upload.txt").write_text("uploaded")
        user = pwd.getpwuid(os.getuid()).pw_name
        guest = "nobody" if os.getuid() == 0 else user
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
log file = {base}/log.%m
log level = 1
passdb backend = tdbsam:{base}/private/passdb.tdb
usershare path = {base}/shares
usershare max shares = 100
usershare owner only = yes
guest account = {guest}
unix password sync = no
""")
        password = secrets.token_urlsafe(24)
        account = subprocess.run(["pdbedit", "-s", str(config), "-a", "-t", "-u", user],
                                 input=f"{password}\n{password}\n", text=True, capture_output=True, check=True)
        lookup = subprocess.run(["net", "-s", str(config), "lookup", "name", user],
                                capture_output=True, text=True, check=True)
        sid = lookup.stdout.split()[0]
        actual = next(line.split(":", 1)[1].strip() for line in account.stdout.splitlines()
                      if line.startswith("User SID:"))
        assert sid == actual, f"Samba lookup returned {sid}, expected {actual}"
        acl = f"{sid}:F"
        subprocess.run(["net", "-s", str(config), "usershare", "add", "Photos",
                        str(base / "folder"), "", acl, "guest_ok=n"], check=True)
        auth = base / "auth"
        auth.write_text(f"username = {user}\npassword = {password}\ndomain = WORKGROUP\n")
        auth.chmod(0o600)
        with (base / "output").open("w") as output:
            server = subprocess.Popen(
                ["/usr/sbin/smbd", "-F", "--no-process-group", "-l", str(base), "-s", str(config)],
                stdin=subprocess.PIPE, stdout=output, stderr=output, start_new_session=True,
            )
            try:
                for _ in range(70):
                    if server.poll() is not None:
                        logs = "\n".join(path.read_text(errors="replace")[-2500:]
                                         for path in base.glob("log*") if path.is_file())
                        raise RuntimeError((base / "output").read_text() + "\n" + logs)
                    try:
                        socket.create_connection(("127.0.0.1", port), 0.1).close()
                        break
                    except OSError:
                        time.sleep(0.1)
                else:
                    raise RuntimeError("Samba did not start.")
                for command in ("ls", f"put {base}/upload.txt new.txt", "ls"):
                    result = subprocess.run(
                        [client, "//127.0.0.1/Photos", "-p", str(port), "-A", str(auth),
                         "-m", "SMB3", "-c", command], capture_output=True, text=True,
                    )
                    if result.returncode or "NT_STATUS_" in result.stdout + result.stderr:
                        logs = "\n".join(path.read_text(errors="replace")[-2500:]
                                         for path in base.glob("log*") if path.is_file())
                        raise RuntimeError(result.stdout + result.stderr + "\n" + logs)
                assert (base / "folder/new.txt").read_text() == "uploaded"
                print("Authenticated usershare listing and writing passed.")
            finally:
                if server.poll() is None:
                    os.killpg(server.pid, signal.SIGTERM)
                    server.wait(timeout=5)


if __name__ == "__main__":
    main()
