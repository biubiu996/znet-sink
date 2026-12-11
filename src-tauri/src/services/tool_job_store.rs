//! Durable metadata for client-owned diagnostic jobs.
//!
//! Running work is never replayed after a crash. The restored record is marked
//! failed by `ToolRuntime`, so users can see what was interrupted and retry it
//! explicitly. Results are intentionally omitted and inputs are redacted before
//! persistence to keep diagnostic history out of the secrets boundary.

use std::{
    collections::BTreeSet,
    sync::{atomic::AtomicBool, Arc},
    time::Duration,
};

use serde::{Deserialize, Serialize};
use znet_client_core::capability::{Budget, Lease, Manager, Permission};

use super::app_database::storage::{self, Change};
use super::job_checkpoint;
use crate::{
    errors::{AppError, AppResult},
    kernel::redaction,
    models::tool_job::ToolJobSnapshot,
};

const KEY: &str = "history";

#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct StoredJobs {
    schema_version: u32,
    jobs: Vec<ToolJobSnapshot>,
}

fn failure() -> AppError {
    AppError::internal("诊断任务状态无法保存或恢复，请检查客户端本地存储")
}

fn lease(manager: &Manager) -> AppResult<Lease> {
    let grants = BTreeSet::from([
        Permission::new("storage.read", "self"),
        Permission::new("storage.write", "self"),
    ]);
    let policy = manager
        .admit(
            "builtin.tool-jobs".to_owned(),
            grants.clone(),
            grants.clone(),
            &grants,
        )
        .map_err(|_| failure())?;
    policy
        .authorize(grants, Duration::from_secs(30))
        .map_err(|_| failure())?;
    policy
        .begin(
            Budget {
                calls: 1,
                resource_bytes: 65_544,
                timeout: Duration::from_secs(10),
            },
            Arc::new(AtomicBool::new(false)),
        )
        .map_err(|_| failure())
}

pub(crate) fn load(manager: &Manager) -> AppResult<(Vec<ToolJobSnapshot>, Option<i64>)> {
    let lease = lease(manager)?;
    let entry = storage::get(&super::data_dir()?, &lease, KEY)
        .and_then(|value| value.take(&lease))
        .map_err(|_| failure())?;
    let Some(entry) = entry else {
        return Ok((Vec::new(), None));
    };
    let stored: StoredJobs = serde_json::from_slice(&entry.value).map_err(|_| failure())?;
    if stored.schema_version != 1 || stored.jobs.len() > job_checkpoint::MAX_JOBS {
        return Err(failure());
    }
    Ok((stored.jobs, Some(entry.revision)))
}

pub(crate) fn save(
    manager: &Manager,
    newest_first: Vec<ToolJobSnapshot>,
    revision: &mut Option<i64>,
) -> AppResult<()> {
    let value =
        job_checkpoint::encode(newest_first.into_iter().map(sanitized)).map_err(|_| failure())?;

    let lease = lease(manager)?;
    let revisions = storage::change(
        &super::data_dir()?,
        &lease,
        &[Change::Put {
            key: KEY.into(),
            expected: *revision,
            value,
        }],
    )
    .and_then(|value| value.take(&lease))
    .map_err(|_| failure())?;
    *revision = revisions.last().copied();
    Ok(())
}

fn sanitized(mut job: ToolJobSnapshot) -> ToolJobSnapshot {
    job.subject = redaction::text(&job.subject);
    job.params = redaction::sensitive(&job.params);
    job.result = None;
    if let Some(error) = &mut job.error {
        error.message = redaction::text(&error.message);
        error.details = error.details.as_ref().map(redaction::sensitive);
    }
    job
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::{
        client_core::{ClientScope, ConfigRevision, CoreInstanceId, ProfileId},
        models::tool_job::{ToolJobId, ToolJobKind, ToolJobState},
    };

    fn fixture() -> ToolJobSnapshot {
        ToolJobSnapshot {
            id: ToolJobId(1),
            scope: ClientScope {
                profile_id: Some(ProfileId("profile".into())),
                config_revision: ConfigRevision(1),
                core_instance_id: CoreInstanceId(1),
            },
            kind: ToolJobKind::DnsLookup,
            state: ToolJobState::Completed,
            subject: "https://secret.example/path".into(),
            params: serde_json::json!({"hostname":"example.test", "token":"secret"}),
            result: Some(serde_json::json!({"answer":"192.0.2.1"})),
            error: None,
            created_at_unix_ms: 1,
            started_at_unix_ms: Some(2),
            updated_at_unix_ms: 3,
            deadline_at_unix_ms: 4,
        }
    }

    #[test]
    fn persisted_job_metadata_redacts_inputs_and_omits_results() {
        let stored = sanitized(fixture());
        assert_eq!(stored.subject, "[redacted-url]");
        assert_eq!(stored.params["token"], "[redacted]");
        assert!(stored.result.is_none());
    }

    #[cfg(not(any(target_os = "android", target_os = "ios")))]
    #[test]
    fn tool_runtime_checkpoint_matches_legacy_raw_storage_value() {
        use job_checkpoint::fixture::{envelope, expected, isolated, raw};
        use serde_json::json;
        isolated(|dir| {
            let state = crate::state::app_state::AppState::default();
            let owner = state.tool_runtime();
            let manager = state.capabilities();
            let mut revision = None;
            for width in [0, 1800, 61_440, 61_441] {
                let mut gold = Vec::new();
                let mut rows = Vec::new();
                for id in 0..65 {
                    let mut job = fixture();
                    job.id = ToolJobId(id + 1);
                    let tail = if width <= 1800 {
                        format!(" {}", "x".repeat(width))
                    } else {
                        " ".into()
                    };
                    job.subject.push_str(&tail);
                    job.params = json!({"hostname":"example.test","token":"secret","items":[{"apiKey":"hidden","safe":"é"}]});
                    job.error = Some(crate::models::tool_job::ToolJobError {
                        code: "offline".into(),
                        message: "error ss://private.invalid/x".into(),
                        details: Some(
                            json!({"other":[{"secret":"private","note":"ok"},"https://private.invalid/x"]}),
                        ),
                    });
                    // Independent v1 wire fixture, including field order and result omission.
                    let mut row = json!({"id":id+1,"scope":{"profileId":"profile","configRevision":"1","coreInstanceId":1},
                        "kind":"dns_lookup","state":"completed","subject":format!("[redacted-url]{tail}"),
                        "params":{"hostname":"example.test","token":"[redacted]","items":[{"apiKey":"[redacted]","safe":"é"}]},
                        "error":{"code":"offline","message":"error [redacted-url]","details":{"other":[{"secret":"[redacted]","note":"ok"},"[redacted-url]"]}},
                        "createdAtUnixMs":1,"startedAtUnixMs":2,"updatedAtUnixMs":3,"deadlineAtUnixMs":4});
                    if id == 64 && width > 1800 {
                        let pad = "x".repeat(width - envelope(std::slice::from_ref(&row)).len());
                        job.subject.push_str(&pad);
                        row["subject"] = format!("[redacted-url]{tail}{pad}").into();
                    }
                    gold.push(row);
                    rows.push(job);
                }
                owner.restore(rows, revision, 4);
                owner.checkpoint(manager).unwrap();
                let (blob, row_revision, clock) = raw(dir, "builtin.tool-jobs");
                assert!(blob == expected(&gold));
                if width == 61_440 {
                    assert_eq!(blob.len(), 61_440);
                }
                if width == 61_441 {
                    assert_eq!(blob.as_slice(), br#"{"schema_version":1,"jobs":[]}"#);
                }
                assert_eq!(clock, row_revision);
                if let Some(previous) = revision {
                    assert_eq!(row_revision, previous + 1);
                }
                revision = Some(row_revision);
            }
            // Attempt to replace the empty envelope with a distinguishable nonempty one.
            let before = raw(dir, "builtin.tool-jobs");
            let mut stale = None;
            assert!(save(manager, vec![fixture()], &mut stale).is_err());
            assert!(stale.is_none());
            assert!(raw(dir, "builtin.tool-jobs") == before);
            assert_eq!(load(manager).unwrap().1, revision);
        });
    }
}
