"""GTK controls for Samba accounts, network rules and share permissions."""

import json
from pathlib import Path
import re
import subprocess
import threading

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk

ADMIN = Path("/usr/local/libexec/pop-share-manager-admin")
SOURCE = Path(__file__).with_name("samba_access_admin.py")
PERMISSIONS = ["No access", "Read only", "Read/write"]


def installed():
    try:
        info = ADMIN.stat()
        return info.st_uid == 0 and not info.st_mode & 0o022 and ADMIN.read_bytes() == SOURCE.read_bytes()
    except OSError:
        return False


def install_admin():
    result = subprocess.run(
        ["/usr/bin/pkexec", "/usr/bin/install", "-D", "-o", "root", "-g", "root", "-m", "0755",
         str(SOURCE), str(ADMIN)], capture_output=True, text=True, timeout=180,
    )
    if result.returncode:
        raise ValueError(result.stderr.strip() or "Administrator authorization was cancelled.")


def admin_request(request):
    result = subprocess.run(
        ["/usr/bin/pkexec", str(ADMIN)], input=json.dumps(request), capture_output=True,
        text=True, timeout=180,
    )
    try:
        response = json.loads(result.stdout)
    except ValueError:
        raise ValueError(result.stderr.strip() or "Administrator authorization was cancelled.") from None
    if result.returncode or "error" in response:
        raise ValueError(response.get("error") or "The operation failed.")
    return response


def text_area(value):
    view = Gtk.TextView()
    view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
    view.get_buffer().set_text(value)
    scroll = Gtk.ScrolledWindow()
    scroll.set_min_content_height(65)
    scroll.set_child(view)
    return scroll, view


def area_value(view):
    buf = view.get_buffer()
    return buf.get_text(buf.get_start_iter(), buf.get_end_iter(), True)


def label(text):
    return Gtk.Label(label=text, xalign=0, wrap=True)


def button(text, callback):
    item = Gtk.Button(label=text)
    item.connect("clicked", lambda _item: callback())
    return item


def column():
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=9)
    for side in ("top", "bottom", "start", "end"):
        getattr(box, f"set_margin_{side}")(12)
    return box


class AccessControls:
    def __init__(self, parent):
        self.window = Gtk.Window(title="Samba access controls", transient_for=parent, modal=True)
        self.window.set_default_size(650, 540)
        self.root = column()
        self.window.set_child(self.root)
        self.status = label("")
        self.busy = False
        self.closed = False
        self.state = None
        self.page = 0
        self.selected_share = ""
        self.window.connect("close-request", self.close)
        self.window.present()
        if installed():
            self.root.append(label("Loading access controls…"))
            self.root.append(self.status)
            self.request({"action": "state"})
        else:
            self.setup_view()

    def close(self, *_):
        self.closed = True
        return False

    def clear(self):
        child = self.root.get_first_child()
        while child:
            next_child = child.get_next_sibling()
            self.root.remove(child)
            child = next_child

    def setup_view(self):
        self.clear()
        self.root.append(label("Install the administrator helper to manage Samba access. "
                               "Your administrator password is requested by the system."))
        self.root.append(button("Set up access controls", lambda: self.work(self.setup)))
        self.root.append(self.status)

    @staticmethod
    def setup():
        install_admin()
        return admin_request({"action": "state"})

    def work(self, function):
        if self.busy:
            return
        self.busy = True
        self.root.set_sensitive(False)
        self.status.set_text("Waiting for administrator authorization…")

        def worker():
            try:
                result, error = function(), ""
            except Exception as exc:
                result, error = {}, str(exc)
            GLib.idle_add(self.finished, result, error)

        threading.Thread(target=worker, daemon=True).start()

    def finished(self, result, error):
        self.busy = False
        if self.closed:
            return False
        self.root.set_sensitive(True)
        if error:
            if self.state is None and installed():
                self.clear()
                self.root.append(button("Retry loading settings", lambda: self.request({"action": "state"})))
                self.root.append(self.status)
            self.status.set_text(error)
            return False
        new_state = result.get("state") or (result if "users" in result else None)
        if new_state:
            self.state = new_state
            self.render()
        self.status.set_text(result.get("warning") or ("Settings saved." if result.get("ok") else "Access settings loaded."))
        return False

    def request(self, data):
        self.work(lambda: admin_request(data))

    def confirm(self, message, callback):
        dialog = Gtk.MessageDialog(transient_for=self.window, modal=True,
                                   message_type=Gtk.MessageType.WARNING,
                                   buttons=Gtk.ButtonsType.CANCEL, text=message)
        dialog.add_button("Apply", Gtk.ResponseType.ACCEPT)
        def response(item, result):
            item.destroy()
            if result == Gtk.ResponseType.ACCEPT:
                callback()
        dialog.connect("response", response)
        dialog.present()

    def render(self):
        self.clear()
        notebook = Gtk.Notebook()
        notebook.set_vexpand(True)
        self.notebook = notebook
        notebook.append_page(self.network_page(), Gtk.Label(label="IP rules"))
        notebook.append_page(self.users_page(), Gtk.Label(label="Samba users"))
        notebook.append_page(self.shares_page(), Gtk.Label(label="Share permissions"))
        notebook.set_current_page(self.page)
        notebook.connect("switch-page", self.page_changed)
        self.root.append(notebook)
        self.root.append(button("Refresh settings", lambda: self.request({"action": "state"})))
        self.root.append(self.status)

    def page_changed(self, _notebook, _page, index):
        self.page = index

    def network_page(self):
        box = column()
        box.append(label("These IP rules apply to every Samba share. A blocked address takes priority. "
                         "An empty whitelist permits any address that is not blocked."))
        managed = self.state["managed"]["network"]
        current = self.state["current_network"]
        allow = managed["allow"] if managed is not None else current["allow"].split()
        deny = managed["deny"] if managed is not None else current["deny"].split()
        if managed is None:
            allow = [item for item in allow if item not in {"127.0.0.1", "::1"}]
            if allow:
                deny = [item for item in deny if item.upper() != "ALL"]
        box.append(label("Whitelisted IPs or CIDR ranges"))
        scroll, self.allow_view = text_area("\n".join(allow))
        box.append(scroll)
        box.append(label("Blocked IPs or CIDR ranges"))
        scroll, self.deny_view = text_area("\n".join(deny))
        box.append(scroll)
        box.append(label("Separate entries with spaces, commas or new lines. Saving replaces the global IP rules. "
                         "Existing connections may need to reconnect."))
        box.append(button("Save IP rules", self.save_network))
        if managed is not None:
            box.append(button("Restore original IP rules", lambda: self.confirm(
                "Restore the previous global IP rules?", lambda: self.request({"action": "reset_network"}))))
        return box

    def save_network(self):
        split = lambda view: [part for part in re.split(r"[\s,]+", area_value(view).strip()) if part]
        request = {"action": "network", "allow": split(self.allow_view), "deny": split(self.deny_view)}
        self.confirm("Apply IP rules to all Samba shares? Blocked connections will be closed and active transfers may be interrupted.",
                     lambda: self.request(request))

    def users_page(self):
        box = column()
        box.append(label("Create a Samba login with its own password. New Linux accounts have no interactive shell."))
        box.append(label("Username"))
        self.user_entry = Gtk.Entry(placeholder_text="e.g. alex")
        box.append(self.user_entry)
        box.append(label("Password"))
        self.password = Gtk.PasswordEntry()
        self.password.set_show_peek_icon(True)
        box.append(self.password)
        box.append(label("Confirm password"))
        self.confirm_password = Gtk.PasswordEntry()
        box.append(self.confirm_password)
        box.append(button("Create Samba user", lambda: self.save_user(False)))
        box.append(button("Change existing user's password", lambda: self.save_user(True)))
        box.append(label("Existing Samba users · " + (", ".join(self.state["users"]) or "None")))
        return box

    def save_user(self, change):
        name = self.user_entry.get_text().strip()
        password = self.password.get_text()
        if not name or not password or password != self.confirm_password.get_text():
            self.status.set_text("Enter a username and matching passwords.")
            return
        request = {"action": "change_password" if change else "create_user", "username": name, "password": password}
        self.password.set_text("")
        self.confirm_password.set_text("")
        if change:
            self.confirm(f"Change the Samba password for {name}? Existing devices will need the new password.",
                         lambda: self.request(request))
        else:
            self.request(request)

    def shares_page(self):
        box = column()
        box.append(label("Choose a folder and set each Samba user's access. File operations use your Linux account "
                         "for this share. Saving replaces its Samba access lists."))
        self.share_rows = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        shares = self.state["shares"]
        if not shares:
            box.append(label("No shares owned by your Linux account are available."))
            return box
        self.share_selector = Gtk.DropDown.new_from_strings([share["name"] for share in shares])
        index = next((i for i, share in enumerate(shares) if share["name"] == self.selected_share), 0)
        self.share_selector.set_selected(index)
        box.append(self.share_selector)
        scroll = Gtk.ScrolledWindow()
        scroll.set_min_content_height(180)
        scroll.set_vexpand(True)
        scroll.set_child(self.share_rows)
        box.append(scroll)
        self.share_selector.connect("notify::selected", lambda *_: self.fill_permissions())
        self.fill_permissions()
        box.append(button("Save permissions", self.save_permissions))
        box.append(button("Restore original share permissions", self.reset_permissions))
        return box

    def fill_permissions(self):
        child = self.share_rows.get_first_child()
        while child:
            next_child = child.get_next_sibling()
            self.share_rows.remove(child)
            child = next_child
        index = self.share_selector.get_selected()
        if index >= len(self.state["shares"]):
            return
        share = self.state["shares"][index]
        self.selected_share = share["name"]
        policy = self.state["managed"]["shares"].get(share["name"], {})
        permissions = policy.get("users", share["permissions"])
        self.choices = {}
        for user in self.state["users"]:
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            name = label(user)
            name.set_hexpand(True)
            row.append(name)
            choice = Gtk.DropDown.new_from_strings(PERMISSIONS)
            choice.set_selected({"read": 1, "write": 2}.get(permissions.get(user), 0))
            row.append(choice)
            self.share_rows.append(row)
            self.choices[user] = choice

    def save_permissions(self):
        users = {user: ("read" if choice.get_selected() == 1 else "write")
                 for user, choice in self.choices.items() if choice.get_selected() in (1, 2)}
        if not users:
            self.status.set_text("Select at least one account with access.")
            return
        name = self.selected_share
        self.confirm(f"Replace access permissions for {name}? Selected users access files as your Linux account. "
                     "Connections to this share will close and active transfers may be interrupted.",
                     lambda: self.request({"action": "share", "share": name, "users": users}))

    def reset_permissions(self):
        name = self.selected_share
        if name not in self.state["managed"]["shares"]:
            self.status.set_text("This share has no managed permissions to restore.")
            return
        self.confirm(f"Restore the original permissions for {name}? Connections to this share will close.",
                     lambda: self.request({"action": "reset_share", "share": name}))


def show_access_controls(parent):
    return AccessControls(parent)
