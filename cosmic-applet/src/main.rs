mod app;
mod backend;

fn main() -> cosmic::iced::Result {
    cosmic::applet::run::<app::App>(())
}
