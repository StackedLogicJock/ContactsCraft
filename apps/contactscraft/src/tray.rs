//! Optional OS menu bar / system tray integration with quick sync actions.

use tray_icon::menu::{Menu, MenuEvent, MenuId, MenuItem};
use tray_icon::{Icon, TrayIcon, TrayIconBuilder};

/// Menu action selected from the system tray icon.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum TrayAction {
    ShowWindow,
    SyncNow,
    Quit,
}

/// Active desktop tray handle (gracefully absent in headless environments).
pub struct DesktopTray {
    _tray: TrayIcon,
    open_id: MenuId,
    sync_id: MenuId,
    quit_id: MenuId,
}

impl DesktopTray {
    /// Attempt to initialize the system tray icon on the main thread.
    #[must_use]
    pub fn try_new() -> Option<Self> {
        let menu = Menu::new();
        let open_item = MenuItem::new("Open ContactsCraft", true, None);
        let sync_item = MenuItem::new("Sync Now", true, None);
        let quit_item = MenuItem::new("Quit", true, None);

        let open_id = open_item.id().clone();
        let sync_id = sync_item.id().clone();
        let quit_id = quit_item.id().clone();

        menu.append(&open_item).ok()?;
        menu.append(&sync_item).ok()?;
        menu.append(&quit_item).ok()?;

        let icon = build_icon()?;
        let tray = TrayIconBuilder::new()
            .with_menu(Box::new(menu))
            .with_tooltip("ContactsCraft")
            .with_icon(icon)
            .build()
            .ok()?;

        Some(Self {
            _tray: tray,
            open_id,
            sync_id,
            quit_id,
        })
    }

    /// Poll menu events without blocking.
    #[must_use]
    pub fn poll_actions(&self) -> Vec<TrayAction> {
        let mut actions = Vec::new();
        while let Ok(evt) = MenuEvent::receiver().try_recv() {
            if evt.id == self.open_id {
                actions.push(TrayAction::ShowWindow);
            } else if evt.id == self.sync_id {
                actions.push(TrayAction::SyncNow);
            } else if evt.id == self.quit_id {
                actions.push(TrayAction::Quit);
            }
        }
        actions
    }
}

fn build_icon() -> Option<Icon> {
    const SIZE: u32 = 16;
    let mut rgba = Vec::with_capacity((SIZE * SIZE * 4) as usize);
    for y in 0..SIZE {
        for x in 0..SIZE {
            let border = x == 0 || y == 0 || x == SIZE - 1 || y == SIZE - 1;
            let (r, g, b) = if border {
                (47, 74, 184)
            } else {
                (76, 110, 245)
            };
            rgba.extend_from_slice(&[r, g, b, 255]);
        }
    }
    Icon::from_rgba(rgba, SIZE, SIZE).ok()
}
