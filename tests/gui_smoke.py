"""Run with xvfb-run -a /usr/bin/python3 -B tests/gui_smoke.py."""

import subprocess
import json
import gc
import time
import sys
import tempfile
import traceback
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import pop_share_manager as manager

Gtk, Gio, GLib = manager.Gtk, manager.Gio, manager.GLib
errors = []
sys.excepthook = lambda *args: errors.append("".join(traceback.format_exception(*args)))


def pump():
    context = GLib.MainContext.default()
    for _ in range(200):
        if not context.pending():
            break
        context.iteration(False)
    if errors:
        raise AssertionError("\n".join(errors))


def dialog(title):
    pump()
    windows = Gtk.Window.get_toplevels()
    for index in range(windows.get_n_items()):
        item = windows.get_item(index)
        if isinstance(item, Gtk.Dialog) and (
            item.get_title() == title or isinstance(item, Gtk.MessageDialog) and item.get_property("text") == title
        ):
            return item
    raise AssertionError(f"Dialog not found: {title}")


def children(widget, cls):
    found = []
    child = widget.get_first_child()
    while child:
        if isinstance(child, cls):
            found.append(child)
        found.extend(children(child, cls))
        child = child.get_next_sibling()
    return found


def main():
    with tempfile.TemporaryDirectory(prefix="pop-share-gui-") as directory:
        base = Path(directory)
        calls = []

        def fake_usershare(arguments, group, callback, check_new=False):
            calls.append((arguments, group, check_new))
            output = ""
            if check_new:
                output = json.dumps([{"name": "Existing", "path": "/tmp/existing", "kind": "usershare",
                                      "usershare_acl": "Everyone:R,"}])
            elif arguments[0] == "info":
                output = "[Existing]\npath=/tmp/existing\nusershare_acl=Everyone:R,\n"
            GLib.idle_add(lambda: callback(subprocess.CompletedProcess([], 0, output, "")) or False)

        with patch.object(manager, "CONFIG_DIR", base / "config"), \
             patch.object(manager, "LOCATIONS_FILE", base / "config" / "locations.json"), \
             patch.object(manager, "CACHE_FILE", base / "cache" / "shares.json"), \
             patch.object(manager, "read_local_shares", return_value=([], [])), \
             patch.object(manager, "server_network_info", return_value={
                 "hostname": "pop-os", "samba_name": "POP-OS", "workgroup": "WORKGROUP", "port": 445,
                 "username": "alice", "addresses": [{"address": "192.168.1.4", "interface": "eth0"}],
             }), \
             patch.object(manager, "usershare_authorization_group", return_value=983), \
             patch.object(manager, "samba_bool_setting", return_value=True), \
             patch.object(manager, "samba_user_sid", return_value="S-1-5-21-1-2-3-1000"), \
             patch.object(manager, "run_usershare_async", side_effect=fake_usershare):
            app = Gtk.Application(application_id="org.popshare.Test", flags=Gio.ApplicationFlags.NON_UNIQUE)
            assert app.register(None)
            window = manager.ManagerWindow(app)
            window.present()
            pump()
            window.show_share_details({"name": "Photos", "path": str(base), "kind": "configured",
                                       "valid users": "alice", "read only": "No"})
            details = dialog("Connection details · Photos")
            assert children(details.get_content_area(), Gtk.Entry)[0].get_text() == "smb://192.168.1.4/Photos"
            details.response(Gtk.ResponseType.APPLY)
            copied = []
            clipboard = window.get_clipboard()
            def read_clipboard(clip, result, *_):
                copied.append(clip.read_text_finish(result))
            clipboard.read_text_async(None, read_clipboard, None)
            deadline = time.monotonic() + 3
            while not copied and time.monotonic() < deadline:
                pump()
                time.sleep(0.01)
            assert copied and "Allowed users: alice" in copied[0] and "Windows:" in copied[0]
            details.response(Gtk.ResponseType.CLOSE)
            window.shares = [
                {"name": "Photos", "path": str(base), "kind": "configured"},
                {"name": "Music", "path": str(base), "kind": "configured"},
            ]
            window.copy_all_share_details()
            copied.clear()
            clipboard.read_text_async(None, read_clipboard, None)
            deadline = time.monotonic() + 3
            while not copied and time.monotonic() < deadline:
                pump()
                time.sleep(0.01)
            assert copied and "Share: Photos" in copied[0] and "Share: Music" in copied[0]
            window.refresh_shares()
            window.go_to(base)
            window.show_new_folder_dialog(None)
            current = dialog("Create Folder")
            entry = children(current.get_content_area(), Gtk.Entry)[0]
            entry.set_text("../invalid")
            current.response(Gtk.ResponseType.ACCEPT)
            assert current.get_visible() and not (base.parent / "invalid").exists()
            entry.set_text("photos")
            current.response(Gtk.ResponseType.ACCEPT)
            pump()
            assert (base / "photos").is_dir()
            window.file_list.select_row(window.file_list.get_row_at_index(0))
            window.show_rename_dialog(None)
            current = dialog("Rename")
            children(current.get_content_area(), Gtk.Entry)[0].set_text("pictures")
            current.response(Gtk.ResponseType.ACCEPT)
            pump()
            assert (base / "pictures").is_dir()

            window.show_add_location_dialog(None)
            current = dialog("Add Network Location")
            name, uri = children(current.get_content_area(), Gtk.Entry)
            name.set_text("NAS")
            uri.set_text("invalid")
            current.response(Gtk.ResponseType.ACCEPT)
            assert current.get_visible()
            uri.set_text("smb://nas/photos")
            current.response(Gtk.ResponseType.ACCEPT)
            pump()
            assert manager.load_locations()[0]["uri"] == "smb://nas/photos"

            window.show_add_share_dialog(None, str(base / "pictures"))
            current = dialog("Share a Folder")
            read_only = next(button for button in children(current.get_content_area(), Gtk.CheckButton)
                             if button.get_label() == "Read-only access")
            assert not read_only.get_active()
            children(current.get_content_area(), Gtk.Entry)[0].set_text("Pictures")
            browse = next(button for button in children(current.get_content_area(), Gtk.Button)
                          if button.get_label() == "Browse…")
            browse.emit("clicked")
            chooser = dialog("Choose a folder to share")
            assert chooser.get_transient_for() == current
            gc.collect()
            assert chooser.set_file(Gio.File.new_for_path(str(base / "pictures")))
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                pump()
                selected = chooser.get_file()
                if selected and selected.get_path() == str(base / "pictures"):
                    break
                time.sleep(0.01)
            chooser.response(Gtk.ResponseType.ACCEPT)
            pump()
            assert children(current.get_content_area(), Gtk.Entry)[1].get_text() == str(base / "pictures")
            current.response(Gtk.ResponseType.ACCEPT)
            pump()
            assert calls[0][0][:3] == ["add", "Pictures", str(base / "pictures")]
            assert calls[0][0][4:] == ["S-1-5-21-1-2-3-1000:F", "guest_ok=n"]
            assert calls[0][1:] == (983, True)
            assert window.authorized_user_shares[0]["name"] == "Existing"
            assert window.authorized_user_shares[-1]["name"] == "Pictures"
            window.edit_user_share("Pictures")
            current = dialog("Edit Share")
            fields = children(current.get_content_area(), Gtk.Entry)
            fields[2].set_text("Updated")
            current.response(Gtk.ResponseType.ACCEPT)
            pump()
            assert calls[1][0] == ["add", "Pictures", str(base / "pictures"), "Updated",
                                   "S-1-5-21-1-2-3-1000:F", "guest_ok=n"]
            window.confirm_remove_share(window.authorized_user_shares[-1])
            current = dialog("Remove the ‘Pictures’ network share?")
            current.response(Gtk.ResponseType.ACCEPT)
            pump()
            assert calls[2] == (["delete", "Pictures"], 983, False)
            assert all(share["name"] != "Pictures" for share in window.authorized_user_shares)
            window.destroy()
            app.quit()
            pump()
    print("GTK dialogs, validation, authorization flow, and share actions passed.")


if __name__ == "__main__":
    main()
