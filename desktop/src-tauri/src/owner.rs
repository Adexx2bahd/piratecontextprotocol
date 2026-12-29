//! One private child and one in-flight request. No owner listener or shell.
use crate::language::UiLanguage;
use serde_json::{json, Value};
use std::io;
use std::path::Path;
use std::process::Stdio;
use std::time::Duration;
use tauri::{Manager, WebviewWindow};
use tauri_plugin_dialog::{DialogExt, MessageDialogButtons, MessageDialogKind};
use tokio::io::{AsyncBufReadExt, AsyncReadExt, AsyncWriteExt, BufReader};
use tokio::process::{Child, ChildStdin, ChildStdout, Command};
use tokio::sync::{watch, Mutex};
use tokio::time::timeout;

const REQUEST_LIMIT: usize = 1024 * 1024;
const REPLY_LIMIT: u64 = 20 * 1024 * 1024;
const UNAVAILABLE: &str = "Local service stopped. Reopen Freebotter.";
const INVALID: &str = "Invalid request.";

pub struct Owner {
    process: Mutex<Option<Worker>>,
    stopping: watch::Sender<bool>,
}

struct Worker {
    child: Child,
    input: ChildStdin,
    output: BufReader<ChildStdout>,
    consent: Consent,
}

// Only the notice acknowledgment persists. Permission lasts until one share starts.
#[derive(Default)]
struct Consent {
    acknowledged: bool,
    write: bool,
}

impl Consent {
    fn allow_write(&mut self, payload: &Value) -> Result<Value, String> {
        if !self.acknowledged
            || (payload != &json!({"allowed":true}) && payload != &json!({"allowed":false}))
        {
            return Err(INVALID.into());
        }
        self.write = payload["allowed"] == true;
        Ok(Value::Bool(self.write))
    }

    fn permits(&self, payload: &Value) -> bool {
        self.acknowledged
            && (self.write || (payload["write"] != true && payload["allow_note"] != true))
    }

    fn update(&mut self, action: &str, result: &Value) {
        match action {
            "state" => self.acknowledged = result["safety_acknowledged"] == true,
            "acknowledge_safety" => self.acknowledged = result == true,
            "start" | "stop" | "create_project" | "select_project" => self.write = false,
            _ => {}
        }
    }
}

#[cfg(target_os = "macos")]
mod capture {
    use std::io;
    use std::os::fd::{AsRawFd, IntoRawFd};
    use std::os::unix::net::UnixStream;
    use tokio::process::{Child, Command};

    unsafe extern "C" {
        fn fb_capture_bridge(fd: i32);
    }

    fn attach(stream: UnixStream) {
        // SAFETY: Swift takes sole ownership of a connected socket, starts a
        // reader and returns. No picker is presented by attaching the bridge.
        unsafe { fb_capture_bridge(stream.into_raw_fd()) };
    }

    pub(super) fn spawn(mut command: Command) -> io::Result<Child> {
        let (host, worker) = UnixStream::pair()?;
        let fd = worker.as_raw_fd();
        if fd < 3 {
            return Err(io::Error::other("Missing standard descriptors"));
        }
        command.env("FREEBOTTER_CAPTURE_FD", fd.to_string());
        // SAFETY: worker stays alive through spawn. Only the child changes
        // its descriptor flags, using async-signal-safe fcntl after fork.
        unsafe {
            command.pre_exec(move || {
                if libc::fcntl(fd, libc::F_SETFD, 0) == -1 {
                    return Err(io::Error::last_os_error());
                }
                Ok(())
            });
        }
        let child = command.spawn()?;
        drop(worker);
        attach(host);
        Ok(child)
    }

    #[test]
    fn linked_bridge_answers_ping_without_app_or_picker() {
        use std::io::{Read, Write};
        use std::time::Duration;

        let (host, mut client) = UnixStream::pair().unwrap();
        client
            .set_read_timeout(Some(Duration::from_secs(5)))
            .unwrap();
        attach(host);
        client.write_all(b"1 ping\n").unwrap();
        let mut reply = [0; b"1 ready 0\n".len()];
        client.read_exact(&mut reply).unwrap();
        assert_eq!(&reply, b"1 ready 0\n");
    }
}

impl Worker {
    fn start(data: &Path) -> io::Result<Self> {
        let path = std::env::current_exe()?
            .with_file_name(format!("pcp-owner{}", std::env::consts::EXE_SUFFIX));
        if !path.symlink_metadata()?.file_type().is_file() {
            return Err(io::Error::other("Missing local service"));
        }
        let mut command = Command::new(path);
        #[cfg(windows)]
        command.creation_flags(0x08000000); // CREATE_NO_WINDOW, with real pipes.
        command
            .env("PCP_DESKTOP_DATA_DIR", data)
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .kill_on_drop(true);
        #[cfg(target_os = "macos")]
        let mut child = capture::spawn(command)?;
        #[cfg(not(target_os = "macos"))]
        let mut child = command.spawn()?;
        Ok(Self {
            consent: Consent::default(),
            input: child.stdin.take().expect("piped stdin"),
            output: BufReader::new(child.stdout.take().expect("piped stdout")),
            child,
        })
    }

    async fn exchange(&mut self, data: &[u8]) -> io::Result<Result<Value, String>> {
        self.input.write_all(data).await?;
        self.input.flush().await?;
        let mut reply = Vec::new();
        (&mut self.output)
            .take(REPLY_LIMIT)
            .read_until(b'\n', &mut reply)
            .await?;
        decode(&reply)
    }

    async fn close(mut self) {
        drop(self.input);
        drop(self.output);
        if timeout(Duration::from_secs(3), self.child.wait())
            .await
            .is_err()
        {
            let _ = self.child.kill().await;
        }
    }
}

fn decode(reply: &[u8]) -> io::Result<Result<Value, String>> {
    let invalid = || io::Error::new(io::ErrorKind::InvalidData, "Invalid local response");
    if reply.last() != Some(&b'\n') {
        return Err(invalid());
    }
    let mut frame: Value = serde_json::from_slice(reply).map_err(|_| invalid())?;
    match frame.get("ok").and_then(Value::as_bool) {
        Some(true) => Ok(Ok(frame.get_mut("result").ok_or_else(invalid)?.take())),
        Some(false) => Ok(Err(frame
            .get("error")
            .and_then(Value::as_str)
            .ok_or_else(invalid)?
            .to_owned())),
        None => Err(invalid()),
    }
}

pub(super) fn terminal_request(payload: &Value) -> bool {
    if payload == &json!({"terminal":true,"ttl":300}) {
        return true;
    }
    let Some(folder) = payload["folder"].as_str() else {
        return false;
    };
    let path = Path::new(folder);
    path.is_absolute()
        && !folder.starts_with("\\\\")
        && !folder.starts_with("//")
        && !folder.chars().any(char::is_control)
        && !path
            .components()
            .any(|part| matches!(part, std::path::Component::ParentDir))
        && (payload == &json!({"terminal":true,"ttl":300,"folder":folder})
            || payload == &json!({"terminal":true,"ttl":300,"folder":folder,"write":true}))
}

fn packet(action: &str, payload: &Value) -> Result<Vec<u8>, String> {
    if !matches!(
        action,
        "state"
            | "acknowledge_safety"
            | "accept_relay_terms"
            | "about"
            | "create_project"
            | "select_project"
            | "rename_project"
            | "project_drop"
            | "review_note"
            | "save_note"
            | "add_memory"
            | "update_memory"
            | "remove_memory"
            | "organize_memory"
            | "memory_history"
            | "restore_memory"
            | "find_memories"
            | "add_uploads"
            | "remove_upload"
            | "select_files"
            | "forget_files"
            | "screens"
            | "screen_preview"
            | "computer_info"
            | "start"
            | "stop"
            | "preview"
            | "set_relay"
    ) || !payload.is_object()
    {
        return Err(INVALID.into());
    }
    // Neither special mode can inherit arbitrary paths or additional sources.
    if (matches!(action, "about" | "computer_info") && payload != &json!({}))
        || (payload.get("sample").is_some()
            && (action != "start" || payload != &json!({"sample":true,"ttl":300})))
        || (payload.get("personal_memory").is_some()
            && (action != "start"
                || !matches!(payload["ttl"].as_u64(), Some(300 | 900 | 1800 | 3600))
                || payload != &json!({"personal_memory":true,"ttl":payload["ttl"],"write":true})))
        || ((payload.get("terminal").is_some() || payload.get("folder").is_some())
            && (action != "start" || !terminal_request(payload)))
        || payload.get("collaborate").is_some_and(|flag| {
            !matches!(action, "start" | "preview")
                || !flag.is_boolean()
                || (flag == &Value::Bool(true) && payload.get("write") != Some(&Value::Bool(true)))
        })
        || (payload.get("computer").is_some()
            && (action != "start"
                || (payload != &json!({"computer":true,"ttl":300})
                    && payload != &json!({"computer":true,"ttl":300,"write":true}))))
    {
        return Err(INVALID.into());
    }
    let mut data =
        serde_json::to_vec(&json!({"action":action,"payload":payload})).map_err(|_| INVALID)?;
    data.push(b'\n');
    if data.len() > REQUEST_LIMIT {
        return Err("Selection too large.".into());
    }
    Ok(data)
}

fn check_drop_project(state: &Value, request: &Value) -> Result<(), String> {
    let active = state["project"]["id"].as_str().ok_or(INVALID)?;
    if state.get("session") != Some(&Value::Null) || request["project_id"].as_str() != Some(active)
    {
        return Err("The current project changed. Drop the files again.".into());
    }
    Ok(())
}

fn computer_locations(info: &Value) -> Result<String, String> {
    let labels = info["roots"].as_array().ok_or(INVALID)?;
    if labels.is_empty() {
        return Err("No locations are available to share.".into());
    }
    let names = labels
        .iter()
        .map(|value| {
            let name = value.as_str().ok_or(INVALID)?;
            if name.trim().is_empty() || name.chars().any(char::is_control) {
                return Err(INVALID);
            }
            Ok(name)
        })
        .collect::<Result<Vec<_>, _>>()?;
    Ok(names.join(", "))
}

async fn confirm_computer(
    window: WebviewWindow,
    locations: String,
    write: bool,
) -> Result<bool, String> {
    let labels = window.state::<UiLanguage>().get();
    let message = labels.computer_message(&locations, write);
    let button = if write { labels.write } else { labels.read };
    tauri::async_runtime::spawn_blocking(move || {
        window
            .dialog()
            .message(message)
            .parent(&window)
            .title(labels.computer)
            .kind(MessageDialogKind::Info)
            .buttons(MessageDialogButtons::OkCancelCustom(
                button.into(),
                labels.cancel.into(),
            ))
            .blocking_show()
    })
    .await
    .map_err(|_| "Could not show the computer access confirmation.".to_string())
}

async fn exchange(
    process: &mut Option<Worker>,
    stop: &mut watch::Receiver<bool>,
    data: &[u8],
    seconds: u64,
) -> Result<Value, String> {
    let worker = process.as_mut().ok_or(UNAVAILABLE)?;
    let outcome = tokio::select! {
        _ = stop.changed() => return Err(UNAVAILABLE.into()),
        outcome = timeout(Duration::from_secs(seconds), worker.exchange(data)) => outcome,
    };
    if let Ok(Ok(answer)) = outcome {
        return answer;
    }
    // Never reuse a desynchronized stream or retry a mutation after an uncertain result.
    if let Some(worker) = process.take() {
        worker.close().await;
    }
    Err(UNAVAILABLE.into())
}

impl Owner {
    pub async fn new(data: &Path) -> Self {
        Self {
            process: Mutex::new(Worker::start(data).ok()),
            stopping: watch::channel(false).0,
        }
    }

    pub async fn call(
        &self,
        window: WebviewWindow,
        action: &str,
        payload: Value,
    ) -> Result<Value, String> {
        let mut stop = self.stopping.subscribe();
        let mut process = self.process.lock().await;
        if *stop.borrow() {
            return Err(UNAVAILABLE.into());
        }
        let consent = &mut process.as_mut().ok_or(UNAVAILABLE)?.consent;
        if action == "set_write_consent" {
            return consent.allow_write(&payload);
        }
        if action == "start" && !consent.permits(&payload) {
            return Err("Review the sharing risks and confirm any write access first.".into());
        }
        let data = packet(action, &payload)?;
        // A drop is authorized against the service's live project, not the renderer's label.
        // Keep the worker locked through the import so a project switch cannot interleave.
        if action == "project_drop" {
            let request = packet("state", &json!({"brief":true}))?;
            let state = exchange(&mut process, &mut stop, &request, 30).await?;
            check_drop_project(&state, &payload)?;
        }
        // Read the actual roots from the service while reserving the owner pipe.
        // Only a new native confirmation can release a computer share.
        if action == "start" && payload.get("computer").is_some() {
            let request = packet("computer_info", &json!({}))?;
            let info = exchange(&mut process, &mut stop, &request, 30).await?;
            let roots = computer_locations(&info)?;
            let write = payload.get("write") == Some(&Value::Bool(true));
            let confirmed = tokio::select! {
                _ = stop.changed() => return Err(UNAVAILABLE.into()),
                result = confirm_computer(window, roots, write) => result?,
            };
            if !confirmed {
                return Ok(Value::Null);
            }
        }
        let seconds = if action == "screen_preview" { 60 } else { 30 };
        let result = exchange(&mut process, &mut stop, &data, seconds).await?;
        process
            .as_mut()
            .ok_or(UNAVAILABLE)?
            .consent
            .update(action, &result);
        Ok(result)
    }

    pub async fn shutdown(&self) {
        self.stopping.send_replace(true);
        if let Some(worker) = self.process.lock().await.take() {
            worker.close().await;
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn sample_is_a_short_isolated_read_only_grant() {
        let valid = json!({"sample":true, "ttl":300});
        assert!(packet("start", &valid).is_ok());
        assert!(packet("preview", &valid).is_err());
        for invalid in [
            json!({"sample":false,"ttl":300}),
            json!({"sample":true,"ttl":1800}),
            json!({"sample":true,"ttl":300,"write":true}),
            json!({"sample":true,"ttl":300,"memories":["1"]}),
            json!({"sample":true,"ttl":300,"project_id":"anything"}),
        ] {
            assert!(packet("start", &invalid).is_err());
        }
    }

    #[cfg(target_os = "macos")]
    #[tokio::test(flavor = "current_thread")]
    #[ignore = "Requires a packaged Freebotter.app in the release bundle"]
    async fn packaged_owner_pings_capture_bridge() -> io::Result<()> {
        use std::fs;
        use std::os::unix::fs::DirBuilderExt;
        use std::path::PathBuf;

        struct Workspace(PathBuf);
        impl Drop for Workspace {
            fn drop(&mut self) {
                let _ = fs::remove_dir_all(&self.0);
            }
        }

        let binary = Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("target/release/bundle/macos/Freebotter.app/Contents/MacOS/pcp-owner");
        assert!(binary.symlink_metadata()?.file_type().is_file());
        let mut bytes = [0; 16];
        getrandom::fill(&mut bytes).expect("workspace randomness");
        let name = format!("freebotter-ping-{:032x}", u128::from_be_bytes(bytes));
        let path = std::env::temp_dir().canonicalize()?.join(name);
        fs::DirBuilder::new().mode(0o700).create(&path)?;
        let workspace = Workspace(path);
        let mut command = Command::new(binary);
        command
            .current_dir(&workspace.0)
            .env_clear()
            .env("PATH", "/usr/bin:/bin:/usr/sbin:/sbin")
            .env("HOME", &workspace.0)
            .env("TMPDIR", &workspace.0)
            .env("PCP_DESKTOP_DATA_DIR", workspace.0.join("data"))
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .kill_on_drop(true);
        let mut child = capture::spawn(command)?;
        let mut worker = Worker {
            consent: Consent::default(),
            input: child.stdin.take().expect("piped stdin"),
            output: BufReader::new(child.stdout.take().expect("piped stdout")),
            child,
        };
        // This probe is private to the packaged service, never a renderer action.
        assert!(packet("capture_status", &json!({})).is_err());
        let request = b"{\"action\":\"capture_status\",\"payload\":{}}\n";
        let reply = timeout(Duration::from_secs(60), worker.exchange(request)).await;
        worker.close().await;
        assert_eq!(
            reply.expect("capture status timed out")?,
            Ok(json!({"bridge": true}))
        );
        Ok(())
    }

    #[test]
    fn personal_memory_requires_confirmed_standalone_access() {
        let payload = json!({"personal_memory":true, "write":true, "ttl":300});
        let mut consent = Consent::default();
        consent.update("state", &json!({"safety_acknowledged":true}));
        assert!(!consent.permits(&payload));
        consent.allow_write(&json!({"allowed":true})).unwrap();
        assert!(consent.permits(&payload));
        assert!(packet("start", &payload).is_ok());
        assert!(packet("preview", &payload).is_err());
        for field in [
            json!({"files":[]}),
            json!({"project_id":"x"}),
            json!({"memories":[]}),
            json!({"personal_memory":false}),
            json!({"screen":true}),
            json!({"ttl":60}),
            json!({"write":false}),
            json!({"computer":true}),
        ] {
            let mut mixed = payload.clone();
            mixed
                .as_object_mut()
                .unwrap()
                .extend(field.as_object().unwrap().clone());
            assert!(packet("start", &mixed).is_err());
        }
        consent.update("start", &Value::Null);
        assert!(!consent.permits(&payload));
    }

    #[test]
    fn risk_notice_and_write_consent_are_distinct() {
        let mut consent = Consent::default();
        let reader = json!({"files":["abc"]});
        let confirm = json!({"allowed":true});
        assert!(!consent.permits(&reader));
        assert!(consent.allow_write(&confirm).is_err());
        consent.update("acknowledge_safety", &json!(true));
        assert!(consent.permits(&reader));
        assert!(consent.allow_write(&json!({"allowed":"yes"})).is_err());
        for request in [
            json!({"write":true}),
            json!({"allow_note":true}),
            json!({"write":true,"computer":true}),
            json!({"write":true,"collaborate":true}),
            json!({"write":true,"terminal":true,"folder":"/sample"}),
        ] {
            for reset in ["start", "stop", "create_project", "select_project"] {
                assert!(!consent.permits(&request));
                consent.allow_write(&confirm).unwrap();
                assert!(consent.permits(&request));
                consent.update(reset, &Value::Null);
                assert!(!consent.permits(&request));
            }
        }
    }

    #[test]
    fn computer_sharing_is_a_separate_bounded_request() {
        assert!(packet("computer_info", &json!({})).is_ok());
        assert!(packet("computer_info", &json!({"path":"/"})).is_err());
        assert!(packet("start", &json!({"computer":true,"ttl":300})).is_ok());
        assert!(packet("start", &json!({"computer":true,"ttl":300,"write":true})).is_ok());
        assert!(packet("preview", &json!({"computer":true,"ttl":300})).is_err());
        for invalid in [
            json!({"computer":true}),
            json!({"computer":true,"ttl":301}),
            json!({"computer":1,"ttl":300}),
            json!({"computer":true,"ttl":300,"write":1}),
            json!({"computer":true,"ttl":300,"write":true,"roots":["/"]}),
            json!({"computer":true,"ttl":300,"files":[]}),
            json!({"computer":true,"ttl":300,"paths":["/"]}),
            json!({"computer":true,"ttl":300,"confirmed":true}),
        ] {
            assert!(packet("start", &invalid).is_err());
        }
    }

    #[test]
    fn terminal_is_read_only_without_a_folder() {
        for (write, permission) in [(false, "Read only"), (true, "Read and write")] {
            let message = crate::language::EN.computer_message("Demo", write);
            assert_eq!(message, format!("Files in Demo · {permission} · 5 minutes"));
        }
        assert!(packet("start", &json!({"terminal":true,"ttl":300})).is_ok());
        let folder = std::env::temp_dir()
            .join("Demo")
            .to_string_lossy()
            .to_string();
        assert!(packet("start", &json!({"terminal":true,"ttl":300,"folder":folder})).is_ok());
        assert!(packet(
            "start",
            &json!({"terminal":true,"ttl":300,"folder":folder,"write":true})
        )
        .is_ok());
        assert!(packet("preview", &json!({"terminal":true,"ttl":300})).is_err());
        for invalid in [
            json!({"terminal":true}),
            json!({"terminal":true,"ttl":301}),
            json!({"terminal":true,"ttl":300,"computer":true}),
            json!({"terminal":true,"ttl":300,"write":true}),
            json!({"terminal":true,"ttl":300,"files":[]}),
            json!({"terminal":true,"ttl":300,"allow_note":true}),
            json!({"terminal":true,"ttl":300,"folder":folder,"write":false}),
            json!({"terminal":true,"ttl":300,"folder":folder,"write":true,"extra":false}),
            json!({"terminal":true,"ttl":300,"folder":"relative"}),
            json!({"terminal":true,"ttl":300,"folder":null}),
            json!({"terminal":true,"ttl":300,"folder":format!("{folder}/../another")}),
            json!({"terminal":true,"ttl":300,"folder":folder,"collaborate":false}),
            json!({"folder":folder}),
        ] {
            assert!(packet("start", &invalid).is_err());
        }
    }

    #[test]
    fn collaboration_is_an_explicit_option_for_ordinary_shares_only() {
        let valid = json!({"ttl":300,"write":true,"collaborate":true});
        assert!(packet("start", &valid).is_ok());
        assert!(packet("preview", &valid).is_ok());
        assert!(packet("start", &json!({"ttl":300,"collaborate":false})).is_ok());
        assert!(packet("state", &valid).is_err());
        for invalid in [
            json!({"ttl":300,"collaborate":true}),
            json!({"ttl":300,"write":true,"collaborate":"true"}),
            json!({"ttl":300,"write":true,"collaborate":1}),
            json!({"ttl":300,"write":true,"terminal":true,"collaborate":true}),
            json!({"ttl":300,"write":true,"computer":true,"collaborate":true}),
        ] {
            assert!(packet("start", &invalid).is_err());
        }
    }

    #[test]
    fn project_operations_and_active_project_must_match() {
        let id = "1234567890abcdef1234567890abcdef";
        assert!(packet("create_project", &json!({"name":"Fjord"})).is_ok());
        assert!(packet("rename_project", &json!({"id":id,"name":"Fjord"})).is_ok());
        assert!(packet("select_project", &json!({"id":id})).is_ok());
        let request = json!({"project_id":id,"paths":["test.md"]});
        assert!(packet("project_drop", &request).is_ok());
        let mut state = json!({"project":{"id":id,"name":"Fjord"},"session":null});
        assert!(check_drop_project(&state, &request).is_ok());
        state["session"] = json!({"write":true});
        assert!(check_drop_project(&state, &request).is_err());
        state["session"] = Value::Null;
        state["project"]["id"] = json!("abc1234567890defabc1234567890def");
        assert!(check_drop_project(&state, &request).is_err());
        state["project"] = Value::Null;
        assert!(check_drop_project(&state, &request).is_err());
    }

    #[test]
    fn native_consent_uses_only_valid_owner_labels() {
        assert_eq!(
            computer_locations(&json!({"roots":["Demo", "Drive D"]})).unwrap(),
            "Demo, Drive D"
        );
        for info in [
            json!({}),
            json!({"roots":[]}),
            json!({"roots":["Bad\nName"]}),
            json!({"roots":[1]}),
        ] {
            assert!(computer_locations(&info).is_err());
        }
    }

    #[test]
    fn restrict_commands_and_frame_boundaries() {
        assert!(packet("shell", &json!({})).is_err());
        assert!(packet("state", &json!([])).is_err());
        assert!(packet("add_memory", &json!({"text":"x".repeat(REQUEST_LIMIT)})).is_err());
        let frame = packet("update_memory", &json!({"text":"a\nb"})).unwrap();
        assert_eq!(frame.iter().filter(|&&b| b == b'\n').count(), 1);
    }

    #[test]
    fn reject_malformed_or_incomplete_responses() {
        for frame in [
            "",
            "{}",
            "{}\n",
            "{\"ok\":true}\n",
            "{\"ok\":true,\"result\":42}",
        ] {
            assert!(decode(frame.as_bytes()).is_err());
        }
        assert_eq!(
            decode(b"{\"ok\":true,\"result\":null}\n").unwrap(),
            Ok(Value::Null)
        );
        assert_eq!(
            decode(b"{\"ok\":false,\"error\":\"denied\"}\n").unwrap(),
            Err("denied".into())
        );
    }
}
