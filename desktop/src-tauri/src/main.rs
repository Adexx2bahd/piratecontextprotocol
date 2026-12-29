#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod language;
mod owner;
mod project_drop;
mod quick_share;

use language::{Labels, UiLanguage};
use owner::Owner;
use project_drop::NativeDrops;
use serde_json::{json, Value};
use std::sync::Mutex;
use std::time::{Duration, Instant};
use tauri::{DragDropEvent, Manager, RunEvent, State, WebviewWindow, WindowEvent};
use tauri_plugin_clipboard_manager::ClipboardExt;
use tauri_plugin_dialog::{DialogExt, FilePath};

const FOLDER_TTL: Duration = Duration::from_secs(60);

enum Pick {
    Batch(Vec<String>),
    TerminalFolder(String, Instant),
}

#[derive(Default)]
struct Selection(Mutex<Option<Pick>>);

impl Selection {
    fn record(&self, paths: &[String]) -> Result<(), String> {
        *self.0.lock().map_err(|_| "File picker unavailable.")? =
            (!paths.is_empty()).then(|| Pick::Batch(paths.to_vec()));
        Ok(())
    }

    fn record_folder(&self, path: Option<&String>) -> Result<(), String> {
        *self.0.lock().map_err(|_| "File picker unavailable.")? =
            path.map(|p| Pick::TerminalFolder(p.clone(), Instant::now()));
        Ok(())
    }

    fn authorize(&self, action: &str, request: &Value) -> Result<(), String> {
        let terminal_folder = request.get("folder").is_some();
        let import = matches!(action, "select_files" | "add_uploads");
        if !terminal_folder
            && !import
            && !matches!(
                action,
                "start"
                    | "stop"
                    | "create_project"
                    | "select_project"
                    | "files_drop"
                    | "project_drop"
            )
        {
            return Ok(());
        }
        // Consume before comparison. A mismatch, cancellation or project switch cannot
        // leave a reusable path in the renderer.
        let choice = self
            .0
            .lock()
            .map_err(|_| "File picker unavailable.")?
            .take();
        if terminal_folder {
            if let Some(Pick::TerminalFolder(path, issued)) = choice {
                if action == "start"
                    && issued.elapsed() < FOLDER_TTL
                    && owner::terminal_request(request)
                    && request["folder"].as_str() == Some(&path)
                {
                    return Ok(());
                }
            }
            return Err("Choose a folder for this terminal share again.".into());
        }
        if import {
            let Some(Pick::Batch(paths)) = choice else {
                return Err("Select the files or folders again.".into());
            };
            if request != &json!({"paths":paths}) {
                return Err("Select the files or folders again.".into());
            }
        }
        Ok(())
    }
}

fn local_path(item: FilePath) -> Result<String, String> {
    item.simplified()
        .into_path()
        .ok()
        .filter(|path| path.is_absolute())
        .and_then(|path| path.into_os_string().into_string().ok())
        .ok_or_else(|| "Choose a local path with a valid Unicode name.".into())
}

#[derive(Clone, Copy)]
enum BatchPicker {
    Files,
    Folders,
}

impl BatchPicker {
    fn title(self, quick_share: Option<bool>, labels: &Labels) -> Option<&'static str> {
        quick_share.unwrap_or(false).then_some(match self {
            Self::Files => labels.pick_files,
            Self::Folders => labels.pick_folders,
        })
    }
}

async fn pick_batch(
    window: WebviewWindow,
    selection: State<'_, Selection>,
    picker: BatchPicker,
    quick_share: Option<bool>,
) -> Result<Vec<String>, String> {
    selection.record(&[])?;
    let labels = window.state::<UiLanguage>().get();
    let paths = tauri::async_runtime::spawn_blocking(move || {
        let mut dialog = window.dialog().file().set_parent(&window);
        if let Some(title) = picker.title(quick_share, labels) {
            dialog = dialog.set_title(title);
        }
        match picker {
            BatchPicker::Files => dialog.blocking_pick_files(),
            BatchPicker::Folders => dialog.blocking_pick_folders(),
        }
    })
    .await
    .map_err(|_| "Could not open the selection dialog.")?
    .unwrap_or_default()
    .into_iter()
    .map(local_path)
    .collect::<Result<Vec<_>, _>>()?;
    selection.record(&paths)?;
    Ok(paths)
}

#[tauri::command]
async fn pick_files(
    window: WebviewWindow,
    selection: State<'_, Selection>,
    quick_share: Option<bool>,
) -> Result<Vec<String>, String> {
    pick_batch(window, selection, BatchPicker::Files, quick_share).await
}

#[tauri::command]
async fn pick_folders(
    window: WebviewWindow,
    selection: State<'_, Selection>,
    quick_share: Option<bool>,
) -> Result<Vec<String>, String> {
    pick_batch(window, selection, BatchPicker::Folders, quick_share).await
}

#[tauri::command]
async fn pick_folder(
    window: WebviewWindow,
    selection: State<'_, Selection>,
) -> Result<Option<String>, String> {
    selection.record(&[])?;
    let path = tauri::async_runtime::spawn_blocking(move || {
        window
            .dialog()
            .file()
            .set_parent(&window)
            .blocking_pick_folder()
    })
    .await
    .map_err(|_| "Could not open the folder picker.")?
    .map(local_path)
    .transpose()?;
    selection.record_folder(path.as_ref())?;
    Ok(path)
}

#[tauri::command]
fn copy_text(window: WebviewWindow, text: String) -> Result<(), String> {
    window
        .clipboard()
        .write_text(text)
        .map_err(|_| "Clipboard unavailable.".into())
}

#[tauri::command]
fn license_text() -> &'static str {
    include_str!("../../../LICENSE")
}

#[tauri::command]
fn relay_terms() -> Value {
    json!({
        "en": include_str!("../../legal/relay-terms.txt"),
        "de": include_str!("../../legal/relay-regeln.txt")
    })
}

#[tauri::command]
fn app_version(window: WebviewWindow) -> String {
    window.package_info().version.to_string()
}

#[tauri::command]
fn system_locale() -> String {
    language::system_locale()
}

#[tauri::command]
fn set_ui_language(app: tauri::AppHandle, language: String) -> Result<&'static str, &'static str> {
    let labels = app.state::<UiLanguage>().set(&language)?;
    quick_share::relabel(&app, labels);
    Ok(labels.code)
}

const GITHUB: &str = "https://github.com/thom-heinrich/piratecontextprotocol";

// No URL, program or extra arguments are accepted from JavaScript.
#[tauri::command]
fn open_github() -> Result<(), String> {
    open_link(GITHUB)
}

#[tauri::command]
fn open_policy(page: &str) -> Result<(), String> {
    open_link(policy_url(page)?)
}

fn policy_url(page: &str) -> Result<&'static str, String> {
    match page {
        "terms" => Ok("https://pcp.cx/relay-terms"),
        "regeln" => Ok("https://pcp.cx/relay-regeln"),
        "privacy" => Ok("https://pcp.cx/privacy"),
        _ => Err("Unknown policy page.".into()),
    }
}

fn open_link(url: &'static str) -> Result<(), String> {
    #[cfg(target_os = "linux")]
    let opened = gio::AppInfo::launch_default_for_uri(url, None::<&gio::AppLaunchContext>).is_ok();
    #[cfg(target_os = "macos")]
    let opened = std::process::Command::new("/usr/bin/open")
        .arg(url)
        .status()
        .is_ok_and(|status| status.success());
    #[cfg(windows)]
    let opened = {
        use std::ptr::{null, null_mut};
        use windows_sys::Win32::UI::{Shell::ShellExecuteW, WindowsAndMessaging::SW_SHOWNORMAL};

        let url: Vec<u16> = url.encode_utf16().chain([0]).collect();
        // SAFETY: The sole input is the fixed HTTPS URL, terminated and alive for this call.
        let result = unsafe {
            ShellExecuteW(
                null_mut(),
                null(),
                url.as_ptr(),
                null(),
                null(),
                SW_SHOWNORMAL,
            )
        };
        (result as isize) > 32
    };
    if opened {
        Ok(())
    } else {
        Err("Could not open the link in your default browser.".into())
    }
}

#[tauri::command]
fn project_drop_target(
    project_id: Option<String>,
    files: Option<bool>,
    drops: State<'_, NativeDrops>,
) -> Result<(), String> {
    drops.arm(project_id, files.unwrap_or_default())
}

#[tauri::command]
async fn set_quick_shortcut(app: tauri::AppHandle, enabled: bool) -> Result<bool, String> {
    quick_share::set_shortcut(app, enabled).await
}

#[tauri::command]
async fn desktop(
    window: WebviewWindow,
    action: String,
    payload: Option<Value>,
    owner: State<'_, Owner>,
    selection: State<'_, Selection>,
    drops: State<'_, NativeDrops>,
) -> Result<Value, String> {
    let mut payload = payload.unwrap_or_else(|| json!({}));
    if action == "acknowledge_safety" {
        if payload != json!({"accepted":true}) {
            return Err("Check the license acknowledgment first.".into());
        }
        payload["version"] = json!(window.package_info().version.to_string());
    }
    selection.authorize(&action, &payload)?;
    if matches!(
        action.as_str(),
        "create_project" | "select_project" | "start" | "stop"
    ) {
        drops.arm(None, false)?;
    }
    if matches!(action.as_str(), "project_drop" | "files_drop") {
        payload = drops.consume(&action, &payload)?;
    }
    // Only a native one-shot offer may substitute for a file picker. There
    // is no new filesystem API or "files_drop" command on the owner pipe.
    let action = if action == "files_drop" {
        "select_files"
    } else {
        action.as_str()
    };
    let result = owner.call(window.clone(), action, payload).await?;
    quick_share::sync(window.app_handle(), action, &result);
    Ok(result)
}

fn local_page(url: &tauri::Url) -> bool {
    #[cfg(windows)]
    let origin = ("http", Some("tauri.localhost"));
    #[cfg(not(windows))]
    let origin = ("tauri", Some("localhost"));
    (url.scheme(), url.host_str()) == origin && url.port().is_none()
}

fn main() {
    let app = tauri::Builder::default()
        .plugin(tauri_plugin_dialog::init())
        .plugin(tauri_plugin_clipboard_manager::init())
        .plugin(
            tauri::plugin::Builder::<tauri::Wry>::new("local-content")
                .on_navigation(|webview, url| {
                    if let Some(selection) = webview.try_state::<Selection>() {
                        let _ = selection.record(&[]);
                    }
                    if let Some(drops) = webview.try_state::<NativeDrops>() {
                        let _ = drops.arm(None, false);
                    }
                    local_page(url)
                })
                .build(),
        )
        .manage(UiLanguage::default())
        .manage(Selection::default())
        .manage(NativeDrops::default())
        .on_window_event(|window, event| {
            let WindowEvent::DragDrop(DragDropEvent::Drop { paths, .. }) = event else {
                return;
            };
            if window.label() != "main" {
                return;
            }
            let Some(view) = window.get_webview_window("main") else {
                return;
            };
            let drops = window.state::<NativeDrops>();
            if let Ok(Some((event, notice))) = drops.offer(paths) {
                // Emit just a random hex token and numeric count. The renderer does not
                // need permission to subscribe to native drag events containing paths.
                let script =
                    format!("window.dispatchEvent(new CustomEvent('{event}',{{detail:{notice}}}))");
                if view.eval(script).is_err() {
                    let _ = drops.arm(None, false);
                }
            }
        })
        .setup(|app| {
            let data = app.path().app_local_data_dir()?;
            app.manage(tauri::async_runtime::block_on(Owner::new(&data)));
            // Some window managers have no status notifier. Keep the main
            // window usable when the optional tray cannot be installed.
            if quick_share::install(app.handle()).is_err() {
                eprintln!("Freebotter tray unavailable. Use the main window.");
            }
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![
            desktop,
            pick_files,
            pick_folders,
            pick_folder,
            copy_text,
            project_drop_target,
            set_quick_shortcut,
            system_locale,
            set_ui_language,
            app_version,
            license_text,
            relay_terms,
            open_policy,
            open_github
        ])
        .build(tauri::generate_context!())
        .expect("Freebotter initialization failed");
    app.run(|app, event| match event {
        RunEvent::WindowEvent {
            event: WindowEvent::Destroyed,
            ..
        } => app.exit(0),
        RunEvent::Exit => tauri::async_runtime::block_on(app.state::<Owner>().shutdown()),
        _ => {}
    });
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn policy_addresses_are_fixed() {
        for (page, path) in [
            ("terms", "relay-terms"),
            ("regeln", "relay-regeln"),
            ("privacy", "privacy"),
        ] {
            assert_eq!(policy_url(page).unwrap(), format!("https://pcp.cx/{path}"));
        }
        assert!(policy_url("https://example.com").is_err());
    }

    #[test]
    fn github_destination_is_fixed_and_https() {
        let url = tauri::Url::parse(GITHUB).unwrap();
        assert_eq!(url.origin().ascii_serialization(), "https://github.com");
        assert_eq!(url.path(), "/thom-heinrich/piratecontextprotocol");
        assert!(!local_page(&url));
    }

    #[test]
    fn picker_retains_unicode_and_rejects_relative_paths() {
        let path = std::env::temp_dir().join("Überblick 路.md");
        let chosen = local_path(FilePath::Path(path)).unwrap();
        assert!(chosen.ends_with("Überblick 路.md"));
        assert!(local_path(FilePath::Path("../test.md".into())).is_err());
    }

    #[cfg(windows)]
    #[test]
    fn picker_simplifies_verbatim_drive_paths() {
        let item = FilePath::Path(r"\\?\C:\Fjord\Übersicht.md".into());
        assert_eq!(local_path(item).unwrap(), r"C:\Fjord\Übersicht.md");
    }

    #[test]
    fn native_paths_are_one_shot_exact_selections() {
        let selection = Selection::default();
        let data = json!({"paths":["test.md"]});
        assert!(selection.authorize("select_files", &data).is_err());
        selection.record(&["test.md".into()]).unwrap();
        assert!(selection
            .authorize("select_files", &json!({"paths":["other.md"]}))
            .is_err());
        selection.record(&["test.md".into()]).unwrap();
        assert!(selection.authorize("select_files", &data).is_ok());
        assert!(selection.authorize("select_files", &data).is_err());
    }

    #[test]
    fn quick_share_titles_are_specific_to_the_selection() {
        for (picker, title) in [
            (BatchPicker::Files, "Select files to share"),
            (BatchPicker::Folders, "Select folders to share"),
        ] {
            assert_eq!(picker.title(Some(true), &language::EN), Some(title));
            let locale = UiLanguage::default();
            for code in ["de", "hi", "id", "pt-BR"] {
                let labels = locale.set(code).unwrap();
                let translated = picker.title(Some(true), labels).unwrap();
                assert_ne!(translated, title);
                assert_eq!(picker.title(None, labels), None);
                assert_eq!(picker.title(Some(false), labels), None);
            }
        }
    }

    #[test]
    fn batch_grants_require_the_whole_selection_once_and_never_grant_terminal() {
        let selection = Selection::default();
        let paths = ["Fjord Å", "Reports 路"].map(|name| {
            std::env::temp_dir()
                .join(name)
                .to_string_lossy()
                .to_string()
        });
        let exact = json!({"paths":paths});
        for action in ["select_files", "add_uploads"] {
            for other in [
                json!({"paths":[paths[0]]}),
                json!({"paths":[paths[1],paths[0]]}),
                json!({"paths":[paths[0],paths[1],paths[1]]}),
                json!({"paths":paths,"write":true}),
            ] {
                selection.record(&paths).unwrap();
                assert!(selection.authorize(action, &other).is_err());
                assert!(selection.authorize(action, &exact).is_err());
            }
            selection.record(&paths).unwrap();
            selection.record(&[]).unwrap();
            assert!(selection.authorize(action, &exact).is_err());
            selection.record(&paths).unwrap();
            assert!(selection.authorize(action, &exact).is_ok());
            assert!(selection.authorize(action, &exact).is_err());
        }
        let terminal = json!({"terminal":true,"ttl":300,"folder":paths[0]});
        for batch in [&paths[..1], &paths[..]] {
            selection.record(batch).unwrap();
            assert!(selection.authorize("start", &terminal).is_err());
        }
    }

    #[test]
    fn terminal_only_consumes_a_fresh_matching_folder_once() {
        let selection = Selection::default();
        let path = std::env::temp_dir()
            .join("Synthetic Über")
            .to_string_lossy()
            .to_string();
        let mut start = json!({"terminal":true,"ttl":300,"folder":path});
        assert!(selection.authorize("start", &start).is_err());
        selection.record(std::slice::from_ref(&path)).unwrap();
        assert!(selection.authorize("start", &start).is_err());
        for _ in 0..2 {
            selection.record_folder(Some(&path)).unwrap();
            selection
                .authorize("state", &json!({"brief":true}))
                .unwrap();
            assert!(selection.authorize("start", &start).is_ok());
            assert!(selection.authorize("start", &start).is_err());
            start["write"] = json!(true);
        }
        selection.record_folder(Some(&path)).unwrap();
        let import = json!({"paths":[path]});
        assert!(selection.authorize("add_uploads", &import).is_err());
        assert!(selection.authorize("start", &start).is_err());
        selection.record_folder(Some(&path)).unwrap();
        assert!(selection.authorize("select_files", &import).is_err());
        selection.record_folder(Some(&path)).unwrap();
        if let Some(Pick::TerminalFolder(_, at)) = selection.0.lock().unwrap().as_mut() {
            *at -= FOLDER_TTL;
        }
        assert!(selection.authorize("start", &start).is_err());
    }

    #[test]
    fn folder_mismatch_cancel_or_workspace_change_invalidates_the_pick() {
        let selection = Selection::default();
        let path = std::env::temp_dir()
            .join("Example")
            .to_string_lossy()
            .to_string();
        let start = json!({"terminal":true,"ttl":300,"folder":path});
        for invalid in [
            json!({"terminal":true,"ttl":300,"folder":format!("{path}-other")}),
            json!({"terminal":true,"ttl":300,"folder":path,"extra":true}),
            json!({"write":true,"folder":path}),
        ] {
            selection.record_folder(Some(&path)).unwrap();
            assert!(selection.authorize("start", &invalid).is_err());
            assert!(selection.authorize("start", &start).is_err());
        }
        selection.record_folder(Some(&path)).unwrap();
        selection.record_folder(None).unwrap();
        assert!(selection.authorize("start", &start).is_err());
        for action in ["create_project", "select_project", "start", "stop"] {
            selection.record_folder(Some(&path)).unwrap();
            selection.authorize(action, &json!({})).unwrap();
            assert!(selection.authorize("start", &start).is_err());
        }
    }

    #[test]
    fn reject_external_navigation() {
        for url in [
            "https://example.com",
            "http://localhost:9000",
            "file:///test",
            "tauri://remote",
        ] {
            assert!(!local_page(&url.parse().unwrap()));
        }
    }
}
