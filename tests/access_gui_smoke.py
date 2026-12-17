"""Run under xvfb-run to check access controls without administrator changes."""

from pathlib import Path
import sys
import time
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import access_controls as controls
from gi.repository import GLib, Gtk


def main():
    state = {
        "users": ["alice", "bob"],
        "shares": [{"name": "Photos", "path": "/home/alice/Photos", "permissions": {"alice": "write"}}],
        "managed": {"network": None, "shares": {}},
        "current_network": {"allow": "", "deny": ""},
    }
    calls = []
    def request(data):
        calls.append(data)
        return state if data["action"] == "state" else {"ok": True, "state": state}
    def wait(window):
        context = GLib.MainContext.default()
        deadline = time.monotonic() + 5
        while window.busy and time.monotonic() < deadline:
            while context.pending():
                context.iteration(False)
            time.sleep(0.01)
        assert not window.busy

    with patch.object(controls, "installed", return_value=True), \
         patch.object(controls, "admin_request", side_effect=request):
        parent = Gtk.Window()
        window = controls.AccessControls(parent)
        wait(window)
        assert window.state == state
        with patch.object(window, "confirm", side_effect=lambda _message, callback: callback()):
            window.allow_view.get_buffer().set_text("192.168.1.0/24")
            window.deny_view.get_buffer().set_text("192.168.1.10")
            window.save_network()
            wait(window)
            assert calls[-1] == {"action": "network", "allow": ["192.168.1.0/24"], "deny": ["192.168.1.10"]}
            window.user_entry.set_text("bob")
            window.password.set_text("test-password")
            window.confirm_password.set_text("test-password")
            window.save_user(False)
            wait(window)
            assert calls[-1]["action"] == "create_user" and calls[-1]["username"] == "bob"
            window.choices["bob"].set_selected(1)
            window.save_permissions()
            wait(window)
            assert calls[-1] == {"action": "share", "share": "Photos",
                                 "users": {"alice": "write", "bob": "read"}}
        window.window.destroy()
        parent.destroy()
    print("Access controls GUI actions passed.")


if __name__ == "__main__":
    main()
