# Files & Shares for Pop!_OS

A GTK desktop app for browsing local files, saving and connecting to SMB network locations, and viewing Samba folders shared from this computer.

## Install from the bundled Flatpak repository

Download or clone this project on an x86_64 Pop!_OS system with COSMIC. From
the project directory, generate the import file with:

```sh
/usr/bin/python3 flatpak/prepare-import.py
```

In **COSMIC Store → Applets → Software repositories → Import**, select
`dist/files-and-shares.flatpakrepo`. Install **Files & Shares**, then add it
to the panel. Keep the project directory in place while using this local
repository.

The applet needs the Freedesktop 25.08 runtime. If it is unavailable, add
[Flathub](https://flathub.org/) to your user Flatpak installation first.
The host needs Python GTK 4 bindings and Samba for share management.

On Pop!_OS, install the host packages if they are missing.

```sh
sudo apt update
sudo apt install python3-gi gir1.2-gtk-4.0 gvfs-backends samba pkexec iproute2
```

If you need Flathub for the runtime, add it to your user installation.

```sh
flatpak remote-add --user --if-not-exists flathub https://dl.flathub.org/repo/flathub.flatpakrepo
```

The repository was re-signed for this release. To update an existing
installation, import the new public key into its existing remote first.
Find the remote name with `flatpak remotes --user`, then run
`flatpak remote-modify --user --gpg-import=flatpak/files-and-shares.gpg REMOTE_NAME`
from the project directory. Replace `REMOTE_NAME` with that remote's name.
Then update Files & Shares through the store or with Flatpak.

The applet requests permission to run host commands through
`org.freedesktop.Flatpak` so it can browse host files and manage Samba.
Administrator actions still use the system authentication prompt. It reads
the current device's account, hostname, addresses and shares at runtime.
There is no telemetry or upload service. Saved locations and share caches
are stored in the current user's private configuration and cache directories.
The app connects to SMB locations or creates shares only when requested.
Existing Samba services follow their system configuration. The desktop app
disables GTK's recent-file history for its file chooser.

## Build a local Flatpak repository

From a source checkout, make the shell scripts executable first:

```sh
chmod +x ./*.sh flatpak/build-local.sh
./flatpak/build-local.sh /path/to/new-output-directory
```

Building requires Rust, cached Cargo dependencies, GnuPG, Flatpak and the
`org.freedesktop.Sdk//25.08` runtime. Builds run offline. Import the generated
`files-and-shares.flatpakrepo` in COSMIC Store and keep its adjacent `repo`
directory in place. Each build creates a new signing key and discards the
private key afterward. For ongoing updates, use a retained release signing
key when building and signing subsequent versions.

To prepare a build for HTTPS hosting, run
`/usr/bin/python3 flatpak/prepare-public-repo.py BUILD_DIR NEW_DIR REPO_URL`,
where `REPO_URL` ends in `/flatpak-repo/`. The helper copies the signed
repository and creates its import file.

## COSMIC panel applet

Install the panel applet and its desktop manager with:

```sh
./install-applet.sh
```

Open **COSMIC Settings → Desktop → Panel → Configure panel applets → Add applet** and select **Files & Shares**. The same applet can be added to the dock from its settings.

Click the panel icon to browse folders, view shares, and connect to saved network locations. The popup also opens the desktop manager for file actions, sharing, and network settings.

The included applet binary is built for x86_64 Linux. To build it from source,
run `./build-applet.sh`. Building requires Rust and cached libcosmic build
dependencies. The build runs offline and stores its cache under
`~/.cache/pop-share-manager` by default.

After rebuilding, run `./install-applet.sh` again. Remove and re-add the applet in COSMIC Settings to load the updated executable.

## Run

```sh
./run.sh
```

The app uses the system file associations to open files and folders. In **My Files**, use the path field to browse folders, create folders, rename items, move items to Trash, or open the current folder in Pop!_OS Files. Turn on **Show hidden files** to include dotfiles.

In **Network Locations**, save an address such as `smb://nas.local/photos`, then choose **Connect**. GVfs prompts for credentials when needed. Saved addresses are stored in `~/.config/pop-share-manager/locations.json`.

In **Shared Folders**, configured Samba shares are listed from `/etc/samba/smb.conf`. Use **Share a Folder**, **Edit Share**, and **Remove Share** to manage user shares. System-configured shares are view-only in this app. New shares default to read/write access for your Samba account, with guest access disabled. Select **Read-only access** to restrict writes.

The app checks folder ownership and permissions before saving. When Samba requires
ownership, select a folder owned by your Linux account. Existing files retain
their filesystem permissions, which also control access.

## Connect a phone to a shared folder

1. On the Pop!_OS computer, start the Samba server if it is not running.

   ```sh
   sudo systemctl enable --now smbd
   ```

2. Open **Files & Shares → Shared → Access controls**. If prompted, select
   **Set up access controls** and authorize the system prompt. Under
   **Samba users**, create a Samba login matching your Linux account if it
   does not already exist. You can also create a separate login for your phone.
3. Open **Shared → Share a Folder**. Choose a folder owned by your Linux
   account and give the share a name.
4. Under **Share permissions**, select the share and grant that account read or
   read/write access. Save the permissions. Existing connections to the share
   may close when you save.
5. In **Shared**, choose **Mobile access** if available. Otherwise choose
   **Details** in the panel or **Connection details** in the desktop app.
   Use the SMB address with the LAN IP reachable from your phone. For example,
   `smb://192.168.1.10/Photos` has server `192.168.1.10`, port `445`, and share
   `Photos`. Use the values shown on your own computer.

Connect the phone to the same local network. On the phone, use the Samba
username and password permitted for the share.

- **iPhone or iPad** — Open **Files → Browse → More → Connect to Server**.
  Enter the server address, choose **Registered User**, sign in, then select
  the shared folder. See [Apple's instructions](https://support.apple.com/guide/iphone/iphe9aff429a/ios).
- **Samsung Android** — Open **My Files → Network storage → Add**, then choose
  **Network drive (SMB)** where available. Enter the server, port and account
  details. Select the share when prompted. See the
  [Samsung community guide](https://community.samsung.com/in/conversations/tech-talk/Network-Storage/r2_20469486).
- **Other Android devices** — Use a file manager that supports SMB 2/3 and add
  the displayed SMB address and account.

For an existing NAS, use its address and credentials in **Network Locations**.
The phone must also be able to reach that NAS directly.

### If the phone cannot connect

- Check that the phone is on the same Wi-Fi network and that guest Wi-Fi is
  not isolating it from the computer.
- Check **Access controls → IP rules**. If a whitelist is set, include the
  phone's current Wi-Fi IP or its subnet. A block rule takes priority.
- Check **Share permissions**, the Samba password and the folder's file
  permissions. The Linux login password and Samba password can differ.
- If a host firewall is enabled, allow TCP port 445 only from your trusted
  local subnet. For example, if your network is `192.168.1.0/24` and you use
  UFW, run the following command with your actual subnet instead.

  ```sh
  sudo ufw allow from 192.168.1.0/24 to any port 445 proto tcp
  ```

  Avoid exposing SMB to the public internet.

## Access controls

Open **Files & Shares → Shared → Access controls**. The first use installs a
root-owned administrator helper after system authentication.

- **IP rules** apply to all Samba shares. Enter addresses or CIDR ranges in the
  whitelist and block list. Blocks take priority. An empty whitelist allows
  any unblocked address. Saving may interrupt blocked connections.
- **Samba users** creates a login with a custom password. New Linux accounts
  have no interactive shell. Passwords are sent to Samba through standard input
  and are not saved by the app.
- **Share permissions** sets no access, read-only, or read/write for each
  Samba user. The selected share must be owned by your Linux account. File
  operations use that account, so the selected users receive its access within
  the share. Saving closes connections to that share.

The helper validates the configuration before reloading Samba and keeps an
original backup at `/etc/samba/smb.conf.pop-share-manager-backup`. Use the
restore buttons to remove managed rules. See the
[Samba access-control documentation](https://www.samba.org/samba/docs/current/man-html/smb.conf.5.html)
for details.

The panel’s **Shared** tab and the desktop manager show the server name, LAN IPv4 addresses, workgroup, SMB port and local login. Each share has copyable SMB and Windows addresses. **Connection details** shows the folder path, access settings, allowed users and every detected address. Copy all details to send them to another device. The Samba password is entered on the other device and is never displayed.

If the account cannot access the Samba user-share directory, choose **Refresh all shares** to authorize reading the current list. An administrator prompt grants access to the individual Samba command without changing account membership. Adding, editing, and removing shares also require authorization in this case. The panel can display the last authorized list, which is marked as potentially out of date.

## Windows network discovery

The applet’s **Shared** tab shows discovery status and provides **Copy Windows
server path**. Each share also has **Copy Windows**. Use **Set up discovery**
or **Start discovery** when offered.

To advertise the Samba server in Windows File Explorer’s **Network** view, run
`./install-windows-discovery.sh`. It installs a user service using the system
`wsdd` or the bundled copy without downloading anything. The service runs
while the user is logged in and advertises the device's name and address on
physical local network interfaces. Discovery is enabled only when requested.

For direct access, enter the share’s Windows path in File Explorer’s address
bar or in **Map network drive**. For example, `\\server\Photos`.
Sign in with the permitted Samba username and its Samba password. Windows
network discovery must also be enabled on the Windows PC’s private network
for the server to appear in **Network**.

Check the discovery service with
`systemctl --user status pop-share-windows-discovery.service`. Disable it with
`systemctl --user disable --now pop-share-windows-discovery.service`.

## Install into the Pop!_OS app launcher

```sh
./install.sh
```

The installer places the app in `~/.local/lib/pop-share-manager`, adds a launcher command in `~/.local/bin`, and creates a desktop entry under `~/.local/share/applications`.

## Requirements

- Pop!_OS 24.04 or another Linux desktop with GTK 4 and Python GObject bindings
- GVfs backends for SMB network locations
- Samba (`net` and `testparm`) to list or manage local Samba shares

Temporary authorization requires `pkexec`, `setpriv`, and a desktop authentication agent. The Samba user-share directory must belong to the `sambashare` group. Samba server policy in `/etc/samba/smb.conf` must also allow user shares. The app displays Samba's error when a share cannot be saved or removed.

Run the automated checks with:

```sh
/usr/bin/python3 -B -m unittest discover -s tests -v
xvfb-run -a env GDK_BACKEND=x11 /usr/bin/python3 -B tests/gui_smoke.py
```

The optional SMB smoke test starts a temporary loopback-only Samba server and mounts its test share through GVfs.

```sh
xvfb-run -a env GDK_BACKEND=x11 /usr/bin/python3 -B tests/smb_smoke.py
```
