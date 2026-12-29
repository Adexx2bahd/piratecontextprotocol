//! Native paths never enter the webview. A drop is bound to the visible
//! destination, either a temporary selection or a specific project's copies.

use super::local_path;
use serde_json::{json, Value};
use std::path::PathBuf;
use std::sync::Mutex;
use std::time::{Duration, Instant};
use tauri_plugin_dialog::FilePath;

const INVALID: &str = "Open the destination and drop the files again.";
const TTL: Duration = Duration::from_secs(60);

struct Pending {
    token: String,
    paths: Vec<String>,
    issued: Instant,
}

#[derive(PartialEq)]
enum Target {
    Files,
    Project(String),
}

#[derive(Default)]
struct PendingDrop {
    target: Option<Target>,
    pending: Option<Pending>,
}

#[derive(Default)]
pub struct NativeDrops(Mutex<PendingDrop>);

impl NativeDrops {
    pub fn arm(&self, project: Option<String>, files: bool) -> Result<(), String> {
        let mut state = self.0.lock().map_err(|_| INVALID)?;
        let target = match (project, files) {
            (None, false) => None,
            (None, true) => Some(Target::Files),
            (Some(id), false) if id.len() == 32 && id.bytes().all(|b| b.is_ascii_hexdigit()) => {
                Some(Target::Project(id))
            }
            _ => {
                *state = PendingDrop::default();
                return Err(INVALID.into());
            }
        };
        if target.is_none() || target != state.target {
            state.pending = None;
        }
        state.target = target;
        Ok(())
    }

    pub fn offer(&self, paths: &[PathBuf]) -> Result<Option<(&'static str, Value)>, String> {
        let mut state = self.0.lock().map_err(|_| INVALID)?;
        state.pending = None;
        if paths.is_empty() {
            return Ok(None);
        }
        let event = match &state.target {
            Some(Target::Project(_)) => "project-drop",
            Some(Target::Files) => "files-drop",
            None => return Ok(None),
        };
        let paths = paths
            .iter()
            .map(|path| local_path(FilePath::Path(path.clone())))
            .collect::<Result<Vec<_>, _>>()?;
        let mut bytes = [0; 16];
        getrandom::fill(&mut bytes).map_err(|_| INVALID)?;
        let token = format!("{:032x}", u128::from_be_bytes(bytes));
        let notice = json!({"token":token, "count":paths.len()});
        state.pending = Some(Pending {
            token,
            paths,
            issued: Instant::now(),
        });
        Ok(Some((event, notice)))
    }

    pub fn consume(&self, action: &str, request: &Value) -> Result<Value, String> {
        let mut state = self.0.lock().map_err(|_| INVALID)?;
        if request["token"].as_str() != Some(state.pending.as_ref().ok_or(INVALID)?.token.as_str())
        {
            return Err(INVALID.into());
        }
        let pending = state.pending.take().ok_or(INVALID)?;
        if pending.issued.elapsed() >= TTL {
            return Err(INVALID.into());
        }
        match (&state.target, action) {
            (Some(Target::Project(id)), "project_drop")
                if request == &json!({"token":pending.token,"project_id":id}) =>
            {
                Ok(json!({"project_id":id, "paths":pending.paths}))
            }
            (Some(Target::Files), "files_drop") if request == &json!({"token":pending.token}) => {
                Ok(json!({"paths":pending.paths}))
            }
            _ => Err(INVALID.into()),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const PROJECT: &str = "1234567890abcdef1234567890abcdef";
    const OTHER: &str = "abc1234567890defabc1234567890def";

    fn dropped() -> Vec<PathBuf> {
        // Only names are needed. Do not open anything.
        let root = std::env::temp_dir();
        vec![root.join("Private name 路.txt"), root.join("Fjord")]
    }

    fn request(notice: &Value) -> Value {
        json!({"token":notice["token"],"project_id":PROJECT})
    }

    #[test]
    fn only_a_native_drop_authorizes_private_paths_once() {
        let drops = NativeDrops::default();
        let paths = dropped();
        assert_eq!(drops.offer(&paths).unwrap(), None);
        assert!(drops.arm(Some("invalid".into()), false).is_err());
        drops.arm(Some(PROJECT.into()), false).unwrap();
        assert!(drops.offer(&[PathBuf::from("relative")]).is_err());
        assert_eq!(drops.offer(&[]).unwrap(), None);
        let (event, notice) = drops.offer(&paths).unwrap().unwrap();
        assert_eq!(event, "project-drop");
        let token = notice["token"].as_str().unwrap();
        assert_eq!(token.len(), 32);
        assert!(token.bytes().all(|b| b.is_ascii_hexdigit()));
        assert_eq!(notice, json!({"count":2,"token":token}));
        let body = request(&notice);
        let result = drops.consume("project_drop", &body).unwrap();
        assert_eq!(result["project_id"], PROJECT);
        assert!(result["paths"][0]
            .as_str()
            .unwrap()
            .ends_with("Private name 路.txt"));
        assert!(result["paths"][1].as_str().unwrap().ends_with("Fjord"));
        assert!(result.get("token").is_none());
        assert!(drops.consume("project_drop", &body).is_err());
    }

    #[test]
    fn disarming_switching_replacing_and_expiry_revoke_the_offer() {
        let drops = NativeDrops::default();
        let issue = || {
            drops.arm(Some(PROJECT.into()), false).unwrap();
            request(&drops.offer(&dropped()).unwrap().unwrap().1)
        };
        let request = issue();
        drops.arm(None, false).unwrap();
        assert!(drops.consume("project_drop", &request).is_err());
        let request = issue();
        drops.arm(Some(OTHER.into()), false).unwrap();
        drops.arm(Some(PROJECT.into()), false).unwrap();
        assert!(drops.consume("project_drop", &request).is_err());
        let first = issue();
        let second = issue();
        assert_ne!(first, second);
        assert!(drops.consume("project_drop", &first).is_err());
        assert!(drops.consume("project_drop", &second).is_ok());
        let request = issue();
        drops.0.lock().unwrap().pending.as_mut().unwrap().issued -= TTL;
        assert!(drops.consume("project_drop", &request).is_err());
    }

    #[test]
    fn reject_other_projects_and_injected_paths() {
        let drops = NativeDrops::default();
        drops.arm(Some(PROJECT.into()), false).unwrap();
        for (field, value) in [
            ("project_id", json!(OTHER)),
            ("token", json!("invented")),
            ("paths", json!(["alternate.txt"])),
        ] {
            let mut payload = request(&drops.offer(&dropped()).unwrap().unwrap().1);
            payload[field] = value;
            assert!(drops.consume("project_drop", &payload).is_err());
        }
    }

    #[test]
    fn temporary_files_require_an_exact_one_time_drop_without_a_project() {
        let drops = NativeDrops::default();
        let offer = || {
            drops.arm(None, true).unwrap();
            let (event, notice) = drops.offer(&dropped()).unwrap().unwrap();
            assert_eq!(event, "files-drop");
            assert_eq!(notice, json!({"count":2, "token":notice["token"]}));
            json!({"token":notice["token"]})
        };
        let payload = offer();
        let paths = drops.consume("files_drop", &payload).unwrap();
        assert_eq!(paths["paths"].as_array().unwrap().len(), 2);
        assert!(paths.get("project_id").is_none());
        assert!(drops.consume("files_drop", &payload).is_err());
        for field in ["project_id", "paths", "write", "folder"] {
            let mut payload = offer();
            payload[field] = json!("anything");
            assert!(drops.consume("files_drop", &payload).is_err());
        }
        for action in ["project_drop", "add_uploads", "start"] {
            assert!(drops.consume(action, &offer()).is_err());
        }
        let stale = offer();
        drops.arm(Some(PROJECT.into()), false).unwrap();
        drops.arm(None, true).unwrap();
        assert!(drops.consume("files_drop", &stale).is_err());
        let invalid = offer();
        assert!(drops.arm(Some(PROJECT.into()), true).is_err());
        assert!(drops.consume("files_drop", &invalid).is_err());
        assert_eq!(drops.offer(&dropped()).unwrap(), None);
        let expired = offer();
        drops.0.lock().unwrap().pending.as_mut().unwrap().issued -= TTL;
        assert!(drops.consume("files_drop", &expired).is_err());
    }
}
