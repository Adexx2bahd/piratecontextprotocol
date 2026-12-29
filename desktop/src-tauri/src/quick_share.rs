//! Native shortcuts raise the main window. The same UI flow as a manual click
//! still owns picker cancellation, connection terms, access and the final share.

use crate::language::{Labels, UiLanguage};
use serde_json::Value;
use std::sync::atomic::{AtomicU8, Ordering};
use tauri::{
    menu::{MenuBuilder, MenuItem},
    tray::TrayIconBuilder,
    AppHandle, Manager, Wry,
};
use tauri_plugin_global_shortcut::{
    Code, GlobalShortcut, GlobalShortcutExt, Modifiers, Shortcut, ShortcutState,
};

const SHOW: &str = "freebotter.show";
const FILES: &str = "freebotter.files";
const FOLDERS: &str = "freebotter.folders";
const STOP: &str = "freebotter.stop";
const QUIT: &str = "freebotter.quit";

fn reveal(app: &AppHandle, action: Option<&'static str>) {
    let Some(window) = app.get_webview_window("main") else {
        return;
    };
    #[cfg(target_os = "macos")]
    let _ = app.show();
    let _ = window.show();
    let _ = window.unminimize();
    let _ = window.set_focus();
    if let Some(action) = action {
        // Only fixed action names cross the boundary. No access to Tauri's
        // general event, menu, or global-shortcut plugin APIs is granted.
        let _ = window.eval(format!(
            "window.dispatchEvent(new CustomEvent('freebotter-action',{{detail:'{action}'}}))"
        ));
    }
}

struct TrayActions {
    show: MenuItem<Wry>,
    files: MenuItem<Wry>,
    folders: MenuItem<Wry>,
    stop: MenuItem<Wry>,
    quit: MenuItem<Wry>,
    mode: AtomicU8,
}

pub fn install(app: &AppHandle) -> tauri::Result<()> {
    let Some(icon) = app.default_window_icon() else {
        return Ok(());
    };
    let labels = app.state::<UiLanguage>().get();
    let show = MenuItem::with_id(app, SHOW, labels.show, true, None::<&str>)?;
    let files = MenuItem::with_id(app, FILES, labels.quick_files, false, None::<&str>)?;
    let folders = MenuItem::with_id(app, FOLDERS, labels.quick_folders, false, None::<&str>)?;
    let stop = MenuItem::with_id(app, STOP, labels.stop, false, None::<&str>)?;
    let quit = MenuItem::with_id(app, QUIT, labels.quit, true, None::<&str>)?;
    let menu = MenuBuilder::new(app)
        .item(&show)
        .separator()
        .item(&files)
        .item(&folders)
        .item(&stop)
        .separator()
        .item(&quit)
        .build()?;
    TrayIconBuilder::with_id("freebotter")
        .icon(icon.clone())
        .tooltip("Freebotter")
        .menu(&menu)
        .show_menu_on_left_click(true)
        .on_menu_event(|app, event| match event.id().as_ref() {
            SHOW => reveal(app, None),
            FILES => reveal(app, Some("quick-files")),
            FOLDERS => reveal(app, Some("quick-folders")),
            STOP => reveal(app, Some("stop")),
            QUIT => app.exit(0),
            _ => {}
        })
        .build(app)?;
    app.manage(TrayActions {
        show,
        files,
        folders,
        stop,
        quit,
        mode: AtomicU8::new(0),
    });
    Ok(())
}

pub fn relabel(app: &AppHandle, labels: &Labels) {
    if let Some(tray) = app.try_state::<TrayActions>() {
        // Change just the labels. Do not rebuild the menu, reset action state
        // or disturb an active share if the language preference changes.
        let _ = tray.show.set_text(labels.show);
        let _ = tray.files.set_text(labels.quick_files);
        let _ = tray.folders.set_text(labels.quick_folders);
        let _ = tray.stop.set_text(labels.stop);
        let _ = tray.quit.set_text(labels.quit);
    }
}

#[derive(Clone, Copy, PartialEq, Debug)]
enum Mode {
    Locked,
    Ready,
    Sharing,
}

fn mode(action: &str, result: &Value) -> Option<Mode> {
    match action {
        "state" if result["session"].is_object() => Some(Mode::Sharing),
        "state" if result["safety_acknowledged"] == true => Some(Mode::Ready),
        "state" => Some(Mode::Locked),
        "acknowledge_safety" | "stop" if result == true => Some(Mode::Ready),
        "start" if result.is_object() => Some(Mode::Sharing),
        _ => None,
    }
}

pub fn sync(app: &AppHandle, action: &str, result: &Value) {
    let (Some(mode), Some(tray)) = (mode(action, result), app.try_state::<TrayActions>()) else {
        return;
    };
    // Session polling shouldn't rebuild the native menu every second.
    if tray.mode.swap(mode as u8, Ordering::Relaxed) != mode as u8 {
        let _ = tray.files.set_enabled(mode == Mode::Ready);
        let _ = tray.folders.set_enabled(mode == Mode::Ready);
        let _ = tray.stop.set_enabled(mode == Mode::Sharing);
    }
}

const UNAVAILABLE: &str = "The Quick Share shortcut is unavailable on this desktop.";

fn chord() -> Shortcut {
    let modifier = if cfg!(target_os = "macos") {
        Modifiers::SUPER
    } else {
        Modifiers::CONTROL
    };
    Shortcut::new(
        Some(modifier | Modifiers::SHIFT | Modifiers::ALT),
        Code::KeyF,
    )
}

fn configure(app: &AppHandle, enabled: bool) -> Result<bool, String> {
    // The global hotkey service is created only after opt-in. Failure never
    // prevents Freebotter from launching or sharing through its window.
    if app.try_state::<GlobalShortcut<Wry>>().is_none() {
        if !enabled {
            return Ok(false);
        }
        #[cfg(target_os = "linux")]
        if std::env::var_os("DISPLAY").is_none()
            || std::env::var_os("WAYLAND_DISPLAY").is_some()
            || std::env::var("XDG_SESSION_TYPE").is_ok_and(|s| s.eq_ignore_ascii_case("wayland"))
        {
            return Err(
                "The global shortcut requires X11 on Linux. Use Quick Share in the app instead."
                    .into(),
            );
        }
        app.plugin(tauri_plugin_global_shortcut::Builder::new().build())
            .map_err(|_| UNAVAILABLE)?;
    }
    let service = app.global_shortcut();
    let key = chord();
    if enabled == service.is_registered(key) {
        return Ok(enabled);
    }
    if enabled {
        service
            .on_shortcut(key, |app, _, event| {
                if event.state == ShortcutState::Pressed {
                    reveal(app, Some("quick-share"));
                }
            })
            .map_err(|_| "The Quick Share shortcut is unavailable or already in use.")?;
    } else {
        service
            .unregister(key)
            .map_err(|_| "Could not disable the shortcut. Quit Freebotter to release it.")?;
    }
    Ok(enabled)
}

pub async fn set_shortcut(app: AppHandle, enabled: bool) -> Result<bool, String> {
    // Serialize the entire check/register sequence on the native UI thread.
    let (tx, rx) = tokio::sync::oneshot::channel();
    let handle = app.clone();
    app.run_on_main_thread(move || {
        let _ = tx.send(configure(&handle, enabled));
    })
    .map_err(|_| UNAVAILABLE)?;
    rx.await.map_err(|_| UNAVAILABLE)?
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn quick_share_only_exposes_the_advertised_chord() {
        let expected = "CmdOrCtrl+Alt+Shift+F".parse::<Shortcut>().unwrap();
        assert_eq!(chord(), expected);
    }

    #[test]
    fn tray_follows_owner_and_treats_cancel_as_no_change() {
        assert_eq!(mode("state", &json!({})), Some(Mode::Locked));
        assert_eq!(mode("acknowledge_safety", &json!(true)), Some(Mode::Ready));
        assert_eq!(mode("start", &Value::Null), None);
        assert_eq!(mode("start", &json!({"sample":true})), Some(Mode::Sharing));
        assert_eq!(mode("state", &json!({"session":{}})), Some(Mode::Sharing));
        assert_eq!(mode("stop", &json!(true)), Some(Mode::Ready));
        assert_eq!(
            mode("state", &json!({"safety_acknowledged":true,"session":null})),
            Some(Mode::Ready)
        );
    }
}
