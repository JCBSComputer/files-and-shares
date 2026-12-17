use serde::Deserialize;
use std::fs;
use std::io::Read;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::time::Duration;

#[derive(Clone, Debug, Deserialize)]
pub struct FileEntry {
    pub name: String,
    pub path: PathBuf,
    pub is_dir: bool,
}

#[derive(Clone, Debug, Default, Deserialize)]
pub struct Share {
    pub name: String,
    #[serde(default)]
    pub path: String,
    #[serde(default)]
    pub kind: String,
    #[serde(default)]
    pub comment: String,
    #[serde(default)]
    pub cached: String,
    #[serde(default)]
    pub details: ShareDetails,
}

#[derive(Clone, Debug, Default, Deserialize)]
pub struct ShareDetails {
    #[serde(default)]
    pub connections: Vec<ShareConnection>,
    #[serde(default)]
    pub access: String,
    #[serde(default)]
    pub allowed_users: String,
    #[serde(default)]
    pub guest: String,
    #[serde(default)]
    pub summary: String,
}

#[derive(Clone, Debug, Default, Deserialize)]
pub struct ShareConnection {
    pub smb: String,
    pub windows: String,
}

#[derive(Clone, Debug, Default, Deserialize)]
pub struct ServerInfo {
    #[serde(default)]
    pub hostname: String,
    #[serde(default)]
    pub username: String,
    #[serde(default)]
    pub samba_name: String,
    #[serde(default)]
    pub workgroup: String,
    #[serde(default)]
    pub port: u16,
    #[serde(default)]
    pub addresses: Vec<NetworkAddress>,
    #[serde(default)]
    pub windows_discovery: WindowsDiscovery,
}

#[derive(Clone, Debug, Default, Deserialize)]
pub struct WindowsDiscovery {
    #[serde(default)]
    pub status: String,
    #[serde(default)]
    pub action: String,
}

#[derive(Clone, Debug, Default, Deserialize)]
pub struct NetworkAddress {
    pub address: String,
    pub interface: String,
}

#[derive(Clone, Debug, Deserialize)]
pub struct Location {
    pub name: String,
    pub uri: String,
}

#[derive(Clone, Debug, Default, Deserialize)]
pub struct Snapshot {
    #[serde(default)]
    pub shares: Vec<Share>,
    #[serde(default)]
    pub locations: Vec<Location>,
    #[serde(default)]
    pub mounts: Vec<Location>,
    #[serde(default)]
    pub notes: Vec<String>,
    #[serde(default)]
    pub server: ServerInfo,
}

pub fn home() -> PathBuf {
    std::env::var_os("HOME")
        .map(PathBuf::from)
        .unwrap_or_else(|| PathBuf::from("/"))
}

pub fn manager_script() -> PathBuf {
    if let Some(script) = std::env::var_os("POP_SHARE_MANAGER_SCRIPT") {
        return PathBuf::from(script);
    }
    let installed = home().join(".local/lib/pop-share-manager/pop_share_manager.py");
    if installed.is_file() {
        installed
    } else {
        #[cfg(not(feature = "flatpak"))]
        {
            Path::new(env!("CARGO_MANIFEST_DIR")).join("../pop_share_manager.py")
        }
        #[cfg(feature = "flatpak")]
        {
            installed
        }
    }
}

fn in_flatpak() -> bool {
    Path::new("/.flatpak-info").exists()
}

fn host_command(program: &str) -> Command {
    if in_flatpak() {
        let mut command = Command::new("flatpak-spawn");
        command.args(["--host", program]);
        command
    } else {
        Command::new(program)
    }
}

pub fn read_files(path: &Path, show_hidden: bool) -> Result<Vec<FileEntry>, String> {
    let mut entries: Vec<FileEntry> = if in_flatpak() {
        const LIST_FILES: &str = r#"import json, os, sys
with os.scandir(sys.argv[1]) as entries:
    print(json.dumps([dict(name=e.name, path=e.path, is_dir=os.path.isdir(e.path)) for e in entries]))
"#;
        let result = host_command("/usr/bin/python3")
            .args(["-c", LIST_FILES])
            .arg(path)
            .output()
            .map_err(|error| error.to_string())?;
        if !result.status.success() {
            return Err(String::from_utf8_lossy(&result.stderr).trim().to_owned());
        }
        serde_json::from_slice(&result.stdout).map_err(|error| error.to_string())?
    } else {
        fs::read_dir(path)
            .map_err(|error| error.to_string())?
            .flatten()
            .map(|entry| FileEntry {
                name: entry.file_name().to_string_lossy().into_owned(),
                is_dir: entry.path().is_dir(),
                path: entry.path(),
            })
            .collect()
    };
    entries.retain(|entry| show_hidden || !entry.name.starts_with('.'));
    entries.sort_by(|a, b| {
        b.is_dir
            .cmp(&a.is_dir)
            .then_with(|| a.name.to_lowercase().cmp(&b.name.to_lowercase()))
    });
    Ok(entries)
}

pub fn read_snapshot() -> Result<Snapshot, String> {
    let result = host_command("/usr/bin/python3")
        .arg(manager_script())
        .arg("--applet-data")
        .output()
        .map_err(|error| format!("Could not read share information: {error}"))?;
    if !result.status.success() {
        return Err(format!(
            "Could not read share information: {}",
            String::from_utf8_lossy(&result.stderr).trim()
        ));
    }
    serde_json::from_slice(&result.stdout)
        .map_err(|error| format!("Invalid share information: {error}"))
}

pub fn launch_manager(arguments: &[String]) -> Result<(), String> {
    let mut command = host_command("/usr/bin/python3");
    command
        .env_remove("WAYLAND_SOCKET")
        .env_remove("X_PRIVILEGED_WAYLAND_SOCKET");
    command.arg(manager_script()).args(arguments);
    launch_checked(command)
}

pub fn configure_discovery(setup: bool) -> Result<(), String> {
    let output = if setup {
        let installer = if in_flatpak() {
            manager_script().with_file_name("install-windows-discovery.sh")
        } else {
            home().join(".local/lib/pop-share-manager/discovery-setup/install-windows-discovery.sh")
        };
        host_command("/bin/sh").arg(installer).output()
    } else {
        host_command("systemctl")
            .args(["--user", "start", "pop-share-windows-discovery.service"])
            .output()
    }
    .map_err(|error| error.to_string())?;
    if output.status.success() {
        Ok(())
    } else {
        let detail = String::from_utf8_lossy(&output.stderr).trim().to_owned();
        Err(if detail.is_empty() {
            format!("Discovery setup failed with {}", output.status)
        } else {
            detail
        })
    }
}

fn launch_checked(mut command: Command) -> Result<(), String> {
    command.stdin(Stdio::null()).stdout(Stdio::null()).stderr(Stdio::piped());
    let mut child = command.spawn().map_err(|error| error.to_string())?;
    let mut stderr = child.stderr.take().ok_or("Could not capture manager errors.")?;
    let (sender, receiver) = std::sync::mpsc::channel();
    std::thread::spawn(move || {
        let mut message = Vec::new();
        let mut buffer = [0_u8; 4096];
        while let Ok(count) = stderr.read(&mut buffer) {
            if count == 0 {
                break;
            }
            let remaining = 8192_usize.saturating_sub(message.len());
            message.extend_from_slice(&buffer[..count.min(remaining)]);
        }
        let _ = sender.send(String::from_utf8_lossy(&message).trim().to_owned());
    });
    for _ in 0..10 {
        match child.try_wait().map_err(|error| error.to_string())? {
            Some(status) if status.success() => return Ok(()),
            Some(status) => {
                let detail = receiver.recv_timeout(Duration::from_millis(200)).unwrap_or_default();
                return Err(if detail.is_empty() { format!("Manager exited with {status}") } else { detail });
            }
            None => std::thread::sleep(Duration::from_millis(100)),
        }
    }
    std::thread::spawn(move || {
        if let Ok(status) = child.wait() {
            if !status.success() {
                let detail = receiver.recv_timeout(Duration::from_millis(200)).unwrap_or_default();
                eprintln!("Files & Shares exited with {status}: {detail}");
            }
        }
    });
    Ok(())
}

pub fn open_target(target: &str) -> Result<(), String> {
    let mut command = host_command("xdg-open");
    command.arg(target);
    spawn(command)
}

fn spawn(mut command: Command) -> Result<(), String> {
    let mut child = command
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .spawn()
        .map_err(|error| error.to_string())?;
    std::thread::spawn(move || {
        let _ = child.wait();
    });
    Ok(())
}

pub fn shorten(value: &str, max_chars: usize) -> String {
    if value.chars().count() <= max_chars {
        value.to_owned()
    } else {
        format!("{}…", value.chars().take(max_chars.saturating_sub(1)).collect::<String>())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn reports_manager_startup_errors() {
        let mut command = Command::new("/bin/sh");
        command.args(["-c", "echo startup-failed >&2; exit 2"]);
        assert_eq!(launch_checked(command).unwrap_err(), "startup-failed");
    }

    #[test]
    fn accepts_successful_command_forwarding() {
        let mut command = Command::new("/bin/sh");
        command.args(["-c", "exit 0"]);
        assert!(launch_checked(command).is_ok());
    }

    #[test]
    fn shortens_unicode_at_character_boundaries() {
        assert_eq!(shorten("café", 4), "café");
        assert_eq!(shorten("café folder", 5), "café…");
    }

    #[test]
    fn reads_manager_snapshot() {
        let snapshot: Snapshot = serde_json::from_str(
            r#"{"shares":[{"name":"Photos","path":"/home/user/Photos","kind":"usershare","details":{"connections":[{"smb":"smb://192.168.1.2/Photos","windows":"\\\\192.168.1.2\\Photos"}],"summary":"Share: Photos"}}],"server":{"hostname":"test","port":445,"addresses":[{"address":"192.168.1.2","interface":"eth0"}]},"locations":[{"name":"NAS","uri":"smb://nas/photos"}],"mounts":[],"notes":[]}"#,
        )
        .unwrap();
        assert_eq!(snapshot.shares[0].name, "Photos");
        assert_eq!(snapshot.locations[0].uri, "smb://nas/photos");
        assert_eq!(snapshot.server.addresses[0].address, "192.168.1.2");
        assert_eq!(snapshot.shares[0].details.connections[0].smb, "smb://192.168.1.2/Photos");
    }

    #[test]
    fn lists_folders_before_files_and_filters_hidden() {
        let directory = std::env::temp_dir().join(format!("pop-share-applet-test-{}", std::process::id()));
        fs::create_dir(&directory).unwrap();
        fs::create_dir(directory.join("folder")).unwrap();
        fs::write(directory.join("file"), b"").unwrap();
        fs::write(directory.join(".hidden"), b"").unwrap();
        let visible = read_files(&directory, false).unwrap();
        assert_eq!(visible.len(), 2);
        assert!(visible[0].is_dir);
        assert_eq!(visible[1].name, "file");
        assert_eq!(read_files(&directory, true).unwrap().len(), 3);
        fs::remove_dir_all(directory).unwrap();
    }
}
