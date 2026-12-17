use crate::backend::{self, FileEntry, Snapshot};
use cosmic::app::{Core, Task};
use cosmic::iced::platform_specific::shell::wayland::commands::popup::{destroy_popup, get_popup};
use cosmic::iced::window::Id;
use cosmic::iced::{Alignment, Length, Limits};
use cosmic::widget::{self, button};
use cosmic::Element;
use std::path::PathBuf;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Page {
    Files,
    Shared,
    Network,
}

#[derive(Clone, Debug)]
pub enum Message {
    TogglePopup,
    PopupClosed(Id),
    Page(Page),
    Refresh,
    Navigate(PathBuf),
    Up,
    Home,
    ToggleHidden,
    More,
    FilesLoaded(u64, Result<Vec<FileEntry>, String>),
    DataLoaded(u64, Result<Snapshot, String>),
    Manager(Vec<String>),
    ManagerLaunched(Result<(), String>),
    CopyAddress(String),
    ConfigureDiscovery(bool),
    DiscoveryConfigured(Result<(), String>),
    Open(String),
}

pub struct App {
    core: Core,
    popup: Option<Id>,
    page: Page,
    directory: PathBuf,
    entries: Vec<FileEntry>,
    snapshot: Snapshot,
    show_hidden: bool,
    visible: usize,
    file_request: u64,
    data_request: u64,
    loading_files: bool,
    loading_data: bool,
    file_error: Option<String>,
    data_error: Option<String>,
    notice: Option<String>,
    manager_launching: bool,
    discovery_configuring: bool,
}

impl Default for App {
    fn default() -> Self {
        Self {
            core: Core::default(),
            popup: None,
            page: Page::Files,
            directory: backend::home(),
            entries: Vec::new(),
            snapshot: Snapshot::default(),
            show_hidden: false,
            visible: 80,
            file_request: 0,
            data_request: 0,
            loading_files: false,
            loading_data: false,
            file_error: None,
            data_error: None,
            notice: None,
            manager_launching: false,
            discovery_configuring: false,
        }
    }
}

impl App {
    fn load_files(&mut self) -> Task<Message> {
        self.file_request += 1;
        let request = self.file_request;
        let path = self.directory.clone();
        let hidden = self.show_hidden;
        self.loading_files = true;
        self.file_error = None;
        Task::perform(
            async move {
                tokio::task::spawn_blocking(move || backend::read_files(&path, hidden))
                    .await
                    .unwrap_or_else(|error| Err(error.to_string()))
            },
            move |result| cosmic::Action::App(Message::FilesLoaded(request, result)),
        )
    }

    fn load_data(&mut self) -> Task<Message> {
        self.data_request += 1;
        let request = self.data_request;
        self.loading_data = true;
        self.data_error = None;
        Task::perform(
            async move {
                tokio::task::spawn_blocking(backend::read_snapshot)
                    .await
                    .unwrap_or_else(|error| Err(error.to_string()))
            },
            move |result| cosmic::Action::App(Message::DataLoaded(request, result)),
        )
    }

    fn refresh(&mut self) -> Task<Message> {
        self.notice = None;
        Task::batch([self.load_files(), self.load_data()])
    }

    fn close_popup(&mut self) -> Task<Message> {
        self.popup.take().map(destroy_popup).unwrap_or_else(Task::none)
    }

    fn navigate(&mut self, path: PathBuf) -> Task<Message> {
        self.directory = path;
        self.entries.clear();
        self.visible = 80;
        self.notice = None;
        self.load_files()
    }

    fn manager_for_directory(&self, share: bool) -> Message {
        let mut args = vec![format!("--directory={}", self.directory.display())];
        if share {
            args.push("--add-share".into());
        }
        Message::Manager(args)
    }

    fn tab(&self, label: &'static str, page: Page) -> widget::button::TextButton<'static, Message> {
        if self.page == page {
            button::suggested(label).on_press(Message::Page(page))
        } else {
            button::standard(label).on_press(Message::Page(page))
        }
    }

    fn files_view(&self) -> Element<'_, Message> {
        let controls = widget::Row::new()
            .spacing(5)
            .push(button::standard("Home").on_press(Message::Home))
            .push(button::standard("Up").on_press(Message::Up))
            .push(widget::space().width(Length::Fill))
            .push(
                button::text(if self.show_hidden { "Hide hidden" } else { "Show hidden" })
                    .on_press(Message::ToggleHidden),
            );
        let actions = widget::Row::new()
            .spacing(5)
            .push(button::standard("Browse files").on_press(self.manager_for_directory(false)))
            .push(button::standard("Share folder").on_press(self.manager_for_directory(true)));
        let mut list = widget::Column::new().spacing(2).width(Length::Fill);
        if self.loading_files {
            list = list.push(widget::text::caption("Loading folders…"));
        } else if let Some(error) = &self.file_error {
            list = list.push(widget::text::body(format!("Cannot read folder: {error}")));
        } else if self.entries.is_empty() {
            list = list.push(widget::text::caption("This folder is empty."));
        } else {
            for entry in self.entries.iter().take(self.visible) {
                let icon = widget::icon::from_name(if entry.is_dir {
                    "folder-symbolic"
                } else {
                    "text-x-generic-symbolic"
                })
                .icon()
                .size(16);
                let action = if entry.is_dir {
                    Message::Navigate(entry.path.clone())
                } else {
                    Message::Open(entry.path.to_string_lossy().into_owned())
                };
                list = list.push(
                    widget::Row::new()
                        .spacing(5)
                        .align_y(Alignment::Center)
                        .push(icon)
                        .push(button::text(backend::shorten(&entry.name, 36)).on_press(action)),
                );
            }
            if self.entries.len() > self.visible {
                list = list.push(button::standard("Show more").on_press(Message::More));
            }
        }
        let height = ((self.entries.len().min(self.visible) + 1) as f32 * 34.0).clamp(56.0, 350.0);
        widget::Column::new()
            .spacing(8)
            .push(controls)
            .push(widget::text::caption(backend::shorten(&self.directory.display().to_string(), 49)))
            .push(actions)
            .push(widget::scrollable(list).height(Length::Fixed(height)))
            .into()
    }

    fn shares_view(&self) -> Element<'_, Message> {
        let mut actions = widget::Row::new()
            .spacing(5)
            .push(button::standard("Share a folder").on_press(Message::Manager(vec![
                "--add-share".into(),
            ])))
            .push(button::standard("Manage").on_press(Message::Manager(vec![
                "--page=shares".into(),
            ])))
            .push(button::standard("Access controls").on_press(Message::Manager(vec![
                "--access-controls".into(),
            ])));
        if self.snapshot.notes.iter().any(|note| note.contains("Choose Refresh all shares")) {
            actions = actions.push(button::standard("Refresh all").on_press(Message::Manager(vec![
                "--authorize-shares".into(),
            ])));
        }
        let copy_listed = if !self.snapshot.shares.is_empty() {
            let mut summaries: Vec<&str> = self.snapshot.shares.iter()
                .map(|share| share.details.summary.as_str())
                .collect();
            if self.snapshot.notes.iter().any(|note| note.contains("Choose Refresh all shares")) {
                summaries.insert(0, "User shares may be incomplete or out of date. Refresh all shares to verify.");
            }
            Some(summaries.join("\n\n"))
        } else {
            None
        };
        let mut list = widget::Column::new().spacing(8).width(Length::Fill);
        if self.loading_data {
            list = list.push(widget::text::caption("Loading shares…"));
        } else if self.snapshot.shares.is_empty() {
            list = list.push(widget::text::caption("No shared folders found."));
        } else {
            for share in &self.snapshot.shares {
                let mut row = widget::Column::new()
                    .spacing(2)
                    .push(widget::text::heading(backend::shorten(&share.name, 36)))
                    .push(widget::text::caption(backend::shorten(&share.path, 48)));
                let kind = if share.kind == "usershare" { "User share" } else { "Samba config" };
                let description = if share.comment.is_empty() {
                    kind.to_owned()
                } else {
                    format!("{kind} · {}", share.comment)
                };
                row = row.push(widget::text::caption(backend::shorten(&description, 48)));
                if share.cached == "yes" {
                    row = row.push(widget::text::caption("Last authorized list · may be out of date"));
                }
                if let Some(connection) = share.details.connections.first() {
                    row = row
                        .push(widget::text::caption(backend::shorten(&connection.smb, 49)))
                        .push(widget::text::caption(format!(
                            "{} · Guest: {}", share.details.access, share.details.guest
                        )));
                    if !connection.windows.is_empty() {
                        row = row.push(widget::text::caption(backend::shorten(&connection.windows, 49)));
                    }
                }
                row = row.push(widget::text::caption(backend::shorten(
                    &format!("Allowed users: {}", share.details.allowed_users), 49
                )));
                let mut copies = widget::Row::new().spacing(4)
                    .push(button::text("Copy details").on_press(Message::CopyAddress(share.details.summary.clone())));
                if let Some(connection) = share.details.connections.first() {
                    copies = copies.push(button::text("Copy SMB").on_press(Message::CopyAddress(connection.smb.clone())));
                    if !connection.windows.is_empty() {
                        copies = copies.push(button::text("Copy Windows").on_press(Message::CopyAddress(connection.windows.clone())));
                    }
                }
                let mut buttons = widget::Row::new().spacing(4);
                buttons = buttons.push(button::text("Details").on_press(Message::Manager(vec![
                    format!("--share-details={}", share.name),
                ])));
                if share.path.starts_with('/') && !share.path.contains('%') {
                    buttons = buttons.push(
                        button::text("Open folder").on_press(Message::Open(share.path.clone())),
                    );
                }
                if share.kind == "usershare" {
                    buttons = buttons.push(button::text("Edit").on_press(Message::Manager(vec![
                        format!("--edit-share={}", share.name),
                    ])));
                    buttons = buttons.push(button::text("Remove").on_press(Message::Manager(vec![
                        format!("--remove-share={}", share.name),
                    ])));
                }
                row = row.push(copies).push(buttons);
                list = list
                    .push(row)
                    .push(widget::divider::horizontal::default());
            }
        }
        let height = ((self.snapshot.shares.len() + 1) as f32 * 205.0).clamp(65.0, 350.0);
        let mut content = widget::Column::new()
            .spacing(8)
            .push(widget::text::caption(format!(
                "Server: {} · Local login: {}",
                if self.snapshot.server.samba_name.is_empty() { &self.snapshot.server.hostname } else { &self.snapshot.server.samba_name },
                self.snapshot.server.username
            )));
        content = content.push(widget::text::caption(format!(
            "SMB port: {} · Workgroup: {}", self.snapshot.server.port,
            if self.snapshot.server.workgroup.is_empty() { "Unknown" } else { &self.snapshot.server.workgroup }
        )));
        for address in &self.snapshot.server.addresses {
            content = content.push(widget::text::caption(format!("LAN IP: {} ({})", address.address, address.interface)));
        }
        let discovery = &self.snapshot.server.windows_discovery;
        let discovery_status = if discovery.status.is_empty() { "unknown" } else { &discovery.status };
        content = content.push(widget::text::caption(format!("Windows discovery: {discovery_status}")));
        if !discovery.action.is_empty() {
            content = content.push(widget::text::caption(
                "Enabling discovery advertises this device's name and address on the local network."
            ));
        }
        let mut windows_actions = widget::Row::new().spacing(5);
        if self.snapshot.server.port == 445 {
            if let Some(address) = self.snapshot.server.addresses.first() {
                windows_actions = windows_actions.push(
                    button::standard("Copy Windows server path")
                        .on_press(Message::CopyAddress(format!(r"\\{}", address.address))),
                );
            }
        }
        if !self.discovery_configuring {
            match discovery.action.as_str() {
                "start" => windows_actions = windows_actions.push(
                    button::standard("Start discovery").on_press(Message::ConfigureDiscovery(false)),
                ),
                "setup" => windows_actions = windows_actions.push(
                    button::standard("Set up discovery").on_press(Message::ConfigureDiscovery(true)),
                ),
                _ => {}
            }
        }
        content = content.push(windows_actions);
        content = content.push(actions);
        if let Some(details) = copy_listed {
            content = content.push(button::text("Copy listed details").on_press(Message::CopyAddress(details)));
        }
        content = content.push(widget::scrollable(list).height(Length::Fixed(height)));
        if let Some(note) = self.snapshot.notes.first() {
            content = content.push(widget::text::caption(backend::shorten(note, 100)));
        }
        content.into()
    }

    fn network_view(&self) -> Element<'_, Message> {
        let actions = widget::Row::new()
            .spacing(5)
            .push(button::standard("Add location").on_press(Message::Manager(vec![
                "--add-location".into(),
            ])))
            .push(button::standard("Manage").on_press(Message::Manager(vec![
                "--page=network".into(),
            ])));
        let mut list = widget::Column::new().spacing(8).width(Length::Fill);
        let mut locations = self.snapshot.locations.clone();
        for mount in &self.snapshot.mounts {
            if !locations.iter().any(|location| {
                location.uri.trim_end_matches('/').eq_ignore_ascii_case(mount.uri.trim_end_matches('/'))
            }) {
                locations.push(mount.clone());
            }
        }
        if self.loading_data {
            list = list.push(widget::text::caption("Loading locations…"));
        } else if locations.is_empty() {
            list = list.push(widget::text::caption("No saved or connected SMB locations."));
        } else {
            for location in &locations {
                let connected = self.snapshot.mounts.iter().any(|mount| {
                    mount.uri.trim_end_matches('/').eq_ignore_ascii_case(location.uri.trim_end_matches('/'))
                });
                let mut buttons = widget::Row::new().spacing(4);
                if connected {
                    buttons = buttons.push(
                        button::text("Open").on_press(Message::Manager(vec![
                            format!("--open-location={}", location.uri),
                        ])),
                    );
                    buttons = buttons.push(button::text("Disconnect").on_press(Message::Manager(vec![
                        format!("--disconnect={}", location.uri),
                    ])));
                } else {
                    buttons = buttons.push(button::text("Connect").on_press(Message::Manager(vec![
                        format!("--connect={}", location.uri),
                    ])));
                }
                list = list
                    .push(
                        widget::Column::new()
                            .spacing(2)
                            .push(widget::text::heading(backend::shorten(&location.name, 36)))
                            .push(widget::text::caption(backend::shorten(&location.uri, 48)))
                            .push(buttons),
                    )
                    .push(widget::divider::horizontal::default());
            }
        }
        let height = ((locations.len() + 1) as f32 * 95.0).clamp(65.0, 350.0);
        widget::Column::new()
            .spacing(8)
            .push(actions)
            .push(widget::scrollable(list).height(Length::Fixed(height)))
            .into()
    }
}

impl cosmic::Application for App {
    type Executor = cosmic::executor::Default;
    type Flags = ();
    type Message = Message;
    #[cfg(not(feature = "flatpak"))]
    const APP_ID: &'static str = "org.popshare.FilesShares";
    #[cfg(feature = "flatpak")]
    const APP_ID: &'static str = "org.popshare.FilesSharesFlatpak";

    fn core(&self) -> &Core {
        &self.core
    }

    fn core_mut(&mut self) -> &mut Core {
        &mut self.core
    }

    fn init(core: Core, _: ()) -> (Self, Task<Message>) {
        (Self { core, ..Self::default() }, Task::none())
    }

    fn on_close_requested(&self, id: Id) -> Option<Message> {
        Some(Message::PopupClosed(id))
    }

    fn view(&self) -> Element<'_, Message> {
        #[cfg(not(feature = "flatpak"))]
        const ICON: &str = "org.popshare.FilesShares-symbolic";
        #[cfg(feature = "flatpak")]
        const ICON: &str = "org.popshare.FilesSharesFlatpak-symbolic";
        self.core
            .applet
            .icon_button(ICON)
            .on_press(Message::TogglePopup)
            .into()
    }

    fn view_window(&self, _: Id) -> Element<'_, Message> {
        let header = widget::Row::new()
            .spacing(8)
            .align_y(Alignment::Center)
            .push(widget::text::title4("Files & Shares"))
            .push(widget::space().width(Length::Fill))
            .push(button::text("Refresh").on_press(Message::Refresh));
        let tabs = widget::Row::new()
            .spacing(5)
            .push(self.tab("Files", Page::Files))
            .push(self.tab("Shared", Page::Shared))
            .push(self.tab("Network", Page::Network));
        let body = match self.page {
            Page::Files => self.files_view(),
            Page::Shared => self.shares_view(),
            Page::Network => self.network_view(),
        };
        let mut content = widget::Column::new().spacing(9).padding(12).push(header).push(tabs).push(body);
        if let Some(error) = &self.data_error {
            content = content.push(widget::text::caption(backend::shorten(error, 120)));
        }
        if let Some(notice) = &self.notice {
            content = content.push(widget::text::caption(notice.clone()));
        }
        self.core.applet.popup_container(content).into()
    }

    fn update(&mut self, message: Message) -> Task<Message> {
        match message {
            Message::TogglePopup => {
                if self.popup.is_some() {
                    return self.close_popup();
                }
                let id = Id::unique();
                self.popup = Some(id);
                let Some(main_id) = self.core.main_window_id() else {
                    self.popup = None;
                    return Task::none();
                };
                let mut settings = self.core.applet.get_popup_settings(main_id, id, None, None, None);
                settings.positioner.size_limits = Limits::NONE
                    .max_width(372.0)
                    .min_width(300.0)
                    .min_height(200.0)
                    .max_height(700.0);
                return Task::batch([get_popup(settings), self.refresh()]);
            }
            Message::PopupClosed(id) => {
                if self.popup == Some(id) {
                    self.popup = None;
                }
            }
            Message::Page(page) => {
                self.page = page;
                self.notice = None;
                return if page == Page::Files { self.load_files() } else { self.load_data() };
            }
            Message::Refresh => return self.refresh(),
            Message::Navigate(path) => return self.navigate(path),
            Message::Up => {
                if let Some(parent) = self.directory.parent() {
                    return self.navigate(parent.to_owned());
                }
            }
            Message::Home => return self.navigate(backend::home()),
            Message::ToggleHidden => {
                self.show_hidden = !self.show_hidden;
                self.visible = 80;
                return self.load_files();
            }
            Message::More => self.visible = self.visible.saturating_add(80),
            Message::FilesLoaded(request, result) if request == self.file_request => {
                self.loading_files = false;
                match result {
                    Ok(entries) => self.entries = entries,
                    Err(error) => {
                        self.entries.clear();
                        self.file_error = Some(error);
                    }
                }
            }
            Message::DataLoaded(request, result) if request == self.data_request => {
                self.loading_data = false;
                match result {
                    Ok(snapshot) => self.snapshot = snapshot,
                    Err(error) => self.data_error = Some(error),
                }
            }
            Message::FilesLoaded(_, _) | Message::DataLoaded(_, _) => {}
            Message::Manager(arguments) => {
                if self.manager_launching {
                    return Task::none();
                }
                self.manager_launching = true;
                self.notice = Some("Opening Files & Shares…".into());
                return Task::perform(
                    async move {
                        tokio::task::spawn_blocking(move || backend::launch_manager(&arguments))
                            .await
                            .unwrap_or_else(|error| Err(error.to_string()))
                    },
                    |result| cosmic::Action::App(Message::ManagerLaunched(result)),
                );
            }
            Message::ManagerLaunched(result) => {
                self.manager_launching = false;
                match result {
                    Ok(()) => {
                        self.notice = None;
                        return self.close_popup();
                    }
                    Err(error) => self.notice = Some(format!("Could not open manager: {error}")),
                }
            }
            Message::CopyAddress(address) => {
                self.notice = Some("Connection information copied.".into());
                return cosmic::iced::clipboard::write(address);
            }
            Message::ConfigureDiscovery(setup) => {
                if self.discovery_configuring {
                    return Task::none();
                }
                self.discovery_configuring = true;
                self.notice = Some("Configuring Windows discovery…".into());
                return Task::perform(
                    async move {
                        tokio::task::spawn_blocking(move || backend::configure_discovery(setup))
                            .await
                            .unwrap_or_else(|error| Err(error.to_string()))
                    },
                    |result| cosmic::Action::App(Message::DiscoveryConfigured(result)),
                );
            }
            Message::DiscoveryConfigured(result) => {
                self.discovery_configuring = false;
                self.notice = Some(match result {
                    Ok(()) => "Windows discovery configured. Check its status in Shared.".into(),
                    Err(error) => format!("Could not configure Windows discovery: {error}"),
                });
                return self.load_data();
            }
            Message::Open(target) => match backend::open_target(&target) {
                Ok(()) => return self.close_popup(),
                Err(error) => self.notice = Some(format!("Could not open: {error}")),
            },
        }
        Task::none()
    }

    fn style(&self) -> Option<cosmic::iced::theme::Style> {
        Some(cosmic::applet::style())
    }
}
