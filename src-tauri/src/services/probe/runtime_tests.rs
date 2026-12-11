use super::*;
use crate::state::app_state::AppState;

#[test]
fn exhausted_probe_budget_does_not_block_another_client_instance() {
    let first = AppState::default();
    let second = AppState::default();
    let pool = first.probe_runtime().semaphore();
    let permits = pool
        .clone()
        .try_acquire_many_owned(MAX_CONCURRENT_PROBES as u32)
        .unwrap();
    assert!(pool.clone().try_acquire_owned().is_err());
    assert!(second
        .probe_runtime()
        .semaphore()
        .try_acquire_owned()
        .is_ok());
    drop(permits);
    assert_eq!(pool.available_permits(), MAX_CONCURRENT_PROBES);
}

#[test]
fn identical_job_ids_and_cleanup_are_isolated_between_instances() {
    let first = AppState::default();
    let second = AppState::default();
    let job = ProbeJobId(1);
    first.probe_runtime().remember(job, "auto", "first".into());
    second
        .probe_runtime()
        .remember(job, "auto", "second".into());
    first.probe_runtime().forget_job(job);
    assert_eq!(first.probe_runtime().expected(job, "auto"), None);
    assert_eq!(
        second.probe_runtime().expected(job, "auto").as_deref(),
        Some("second")
    );
}

use crate::client_core::{
    ClientScope, ConfigRevision, CoreInstanceId, ProbeJobKind, ProbeJobState, ProfileId,
    StartProbeRequest,
};
fn scope() -> ClientScope {
    ClientScope {
        profile_id: Some(ProfileId("test".into())),
        config_revision: ConfigRevision(1),
        core_instance_id: CoreInstanceId(1),
    }
}
fn request(tags: Vec<String>) -> StartProbeRequest {
    StartProbeRequest {
        kind: ProbeJobKind::Outbound,
        target_tags: tags,
        timeout_ms: Some(30_000),
    }
}
fn start(runtime: &ProbeRuntime, tags: &[&str]) -> ProbeJobId {
    runtime
        .start(
            &scope(),
            request(tags.iter().map(|s| s.to_string()).collect()),
            1,
        )
        .unwrap()
        .job
        .id
}

#[tokio::test]
async fn cancelling_queued_work_wakes_waiters_without_releasing_submitted_capacity() {
    let runtime = ProbeRuntime::default();
    let id = start(&runtime, &["sent", "queued"]);
    let running = runtime.acquire(id, "sent").await.unwrap();
    let occupied = runtime.semaphore().try_acquire_many_owned(7).unwrap();
    let waiting = runtime.acquire(id, "queued");
    tokio::pin!(waiting);
    assert!(
        tokio::time::timeout(std::time::Duration::from_millis(10), &mut waiting)
            .await
            .is_err()
    );
    runtime.cancel_execution(id);
    assert!(
        tokio::time::timeout(std::time::Duration::from_millis(100), &mut waiting)
            .await
            .unwrap()
            .is_none()
    );
    let snapshot = runtime.snapshot();
    assert_eq!(
        (snapshot.queued, snapshot.in_flight, snapshot.draining),
        (0, 1, 1)
    );
    assert_eq!(runtime.semaphore().available_permits(), 0);
    drop(running);
    assert_eq!(runtime.snapshot().jobs, 0);
    assert_eq!(runtime.semaphore().available_permits(), 1);
    drop(occupied);
}

#[test]
fn queue_admission_is_bounded_deduplicated_and_refilled_after_cancel() {
    let runtime = ProbeRuntime::default();
    let tags: Vec<_> = (0..MAX_PENDING_TARGETS)
        .map(|n| format!("node-{n}"))
        .collect();
    let first = runtime.start(&scope(), request(tags.clone()), 1).unwrap();
    let mut repeated = tags;
    repeated.push(" node-0 ".into());
    assert!(
        !runtime
            .start(&scope(), request(repeated), 2)
            .unwrap()
            .created
    );
    let error = runtime
        .start(&scope(), request(vec!["extra".into()]), 2)
        .unwrap_err();
    assert_eq!(error.code, "probe_queue_full");
    runtime.cancel_execution(first.job.id);
    runtime.jobs.lock().unwrap().cancel_probe(first.job.id, 3);
    assert!(
        runtime
            .start(&scope(), request(vec!["extra".into()]), 4)
            .unwrap()
            .created
    );
    assert_eq!(runtime.snapshot().queued, 1);
}

#[test]
fn near_capacity_uses_distinct_trimmed_tags_but_never_matches_terminal_jobs() {
    let runtime = ProbeRuntime::default();
    let earlier = start(&runtime, &["late", "second"]);
    runtime.cancel_execution(earlier);
    runtime.jobs.lock().unwrap().cancel_probe(earlier, 2);

    let bulk: Vec<_> = (1..MAX_PENDING_TARGETS)
        .map(|n| format!("node-{n}"))
        .collect();
    runtime.start(&scope(), request(bulk), 3).unwrap();
    let terminal = runtime
        .start(&scope(), request(vec!["late".into(), "second".into()]), 4)
        .unwrap_err();
    assert_eq!(terminal.code, "probe_queue_full");

    let tags = vec![" late ".into(), "\u{2003}".into(), "late".into()];
    let new = runtime.start(&scope(), request(tags.clone()), 5).unwrap();
    assert!(new.created);
    assert_eq!(new.job.target_tags, ["late"]);
    assert!(!runtime.start(&scope(), request(tags), 6).unwrap().created);
    assert_eq!(runtime.snapshot().queued, MAX_PENDING_TARGETS);
}

#[tokio::test]
async fn config_invalidation_stops_queue_but_preserves_inflight_operation_until_retired() {
    let runtime = ProbeRuntime::default();
    let id = start(&runtime, &["sent", "queued"]);
    let lease = runtime.acquire(id, "sent").await.unwrap();
    runtime.remember(id, "sent", "op".into());
    runtime.invalidate(ProbeJobState::InvalidatedByConfigChange, 10);
    assert!(runtime.acquire(id, "queued").await.is_none());
    assert_eq!(runtime.expected(id, "sent").as_deref(), Some("op"));
    assert_eq!(runtime.snapshot().draining, 1);
    drop(lease);
    assert_eq!(runtime.expected(id, "sent"), None);
    assert_eq!(runtime.snapshot().jobs, 0);
    assert_eq!(runtime.semaphore().available_permits(), 8);
}

#[tokio::test]
async fn dropping_waiter_reclaims_queue_and_core_loss_retires_policy_wait() {
    let runtime = ProbeRuntime::default();
    let id = start(&runtime, &["pending"]);
    let occupied = runtime.semaphore().try_acquire_many_owned(8).unwrap();
    assert!(tokio::time::timeout(
        std::time::Duration::from_millis(10),
        runtime.acquire(id, "pending")
    )
    .await
    .is_err());
    assert_eq!(runtime.snapshot().jobs, 0);
    drop(occupied);
    let id = start(&runtime, &["sent"]);
    let lease = runtime.acquire(id, "sent").await.unwrap();
    runtime.remember(id, "sent", "op".into());
    runtime.invalidate(ProbeJobState::InvalidatedByCoreRestart, 10);
    assert_eq!(runtime.expected(id, "sent"), None);
    assert_eq!(
        runtime
            .jobs
            .lock()
            .unwrap()
            .get_probe_job(id)
            .unwrap()
            .state,
        ProbeJobState::InvalidatedByCoreRestart
    );
    drop(lease);
    assert_eq!(runtime.snapshot().jobs, 0);
}

fn host() -> (tempfile::TempDir, AppState) {
    let dir = tempfile::tempdir().unwrap();
    let state = AppState::open_in_dir(dir.path()).unwrap();
    let mut profile = crate::models::proxy_config::ProxyConfig {
        id: "test".into(),
        name: "test".into(),
        position: 0,
        content: Some(serde_json::json!({})),
        subscription: None,
        selections: Default::default(),
        rule_sets: Vec::new(),
        endpoint_preferences: Default::default(),
        managed_source: None,
        revision: 1,
        created_at_unix_ms: 1,
        updated_at_unix_ms: 1,
        capabilities: Default::default(),
    };
    state
        .db()
        .upsert_proxy_config(&mut profile, None, true)
        .unwrap();
    state.sync_memory_from_db().unwrap();
    (dir, state)
}

#[cfg(not(any(target_os = "android", target_os = "ios")))]
#[test]
fn offline_direct_history() {
    // data_dir is process-wide. Do not race other lib tests or write to a
    // developer's profile. Only this test is run in the isolated child.
    const CHILD: &str = "ZNET_TEST_PROBE_DIRECT_CHECKPOINT";
    if std::env::var_os(CHILD).is_none() {
        let store = tempfile::tempdir().unwrap();
        let status = std::process::Command::new(std::env::current_exe().unwrap())
            .args([
                "--exact",
                std::thread::current().name().unwrap(),
                "--test-threads=1",
            ])
            .env(CHILD, store.path())
            .env("ZNET_SINK_DATA_DIR", store.path())
            .status()
            .unwrap();
        assert!(status.success() && store.path().join("probe-history.json").is_file());
        return;
    }
    let dir = crate::services::data_dir().unwrap();
    assert_eq!(
        dir,
        std::path::PathBuf::from(std::env::var_os(CHILD).unwrap())
    );
    let (_app, state) = host();
    let scope = state.client_core_snapshot().scope;
    let (_, revision) = crate::services::probe_job_store::load(state.capabilities()).unwrap();
    let row = |tag: &str, at| crate::client_core::ProbeObservation {
        scope: scope.clone(),
        job_kind: ProbeJobKind::ScheduledPolicyObservation,
        target_tag: tag.into(),
        reachable: true,
        latency_ms: Some(2),
        message: Some("\"line\n".into()),
        source: crate::client_core::ProbeObservationSource::ScheduledPolicy,
        observed_at_unix_ms: at,
        policy_tag: Some("policy".into()),
        selected_tag: None,
    };
    let mut expected = Vec::new();
    let path = dir.join("probe-history.json");
    for (tag, at) in [("é", 9), ("late", 8), ("equal", 9)] {
        let observation = row(tag, at);
        assert!(state.record_client_probe_observation(observation.clone()));
        expected.push(observation.clone());
        expected.sort_by_key(|o| o.observed_at_unix_ms);
        assert_eq!(
            std::fs::read(&path).unwrap(),
            serde_json::to_vec_pretty(&expected).unwrap()
        );
        // Removing the file makes an unwanted write observable even if it
        // would have produced the exact same bytes on disk.
        std::fs::remove_file(&path).unwrap();
        let mut duplicate = observation.clone();
        duplicate.message = None;
        assert!(!state.record_client_probe_observation(duplicate));
        let mut stale = observation;
        stale.scope.config_revision.0 ^= 1;
        assert!(!state.record_client_probe_observation(stale));
        assert!(!path.exists());
    }
    let last = row("final", 10);
    assert!(state.record_client_probe_observation(last.clone()));
    expected.push(last);
    assert_eq!(crate::services::probe_history::load().unwrap(), expected);
    assert_eq!(
        crate::services::probe_job_store::load(state.capabilities())
            .unwrap()
            .1,
        revision
    );
}
#[tokio::test]
async fn host_lifecycle_invalidates_owned_jobs_and_does_not_reuse_old_scope() {
    let (_dir, state) = host();
    state.client_core_instance_started();
    let first = state
        .start_client_probe(request(vec!["a".into(), "b".into()]))
        .unwrap()
        .job;
    let lease = state.probe_runtime().acquire(first.id, "a").await.unwrap();
    state.client_core_configuration_committed(None);
    assert_eq!(
        state.get_client_probe_job(first.id).unwrap().state,
        ProbeJobState::InvalidatedByConfigChange
    );
    assert!(state.client_core_snapshot().active_probe_jobs.is_empty());
    assert!(state.probe_runtime().acquire(first.id, "b").await.is_none());
    assert_eq!(state.probe_runtime().snapshot().draining, 1);
    let late = crate::client_core::ProbeTargetResult {
        target_tag: "a".into(),
        reachable: true,
        latency_ms: Some(1),
        message: None,
        source: crate::client_core::ProbeObservationSource::ManualOutbound,
        observed_at_unix_ms: crate::services::common::now_unix_ms(),
    };
    assert!(state
        .record_client_probe_result(first.id, &first.scope, late)
        .is_none());
    drop(lease);
    assert_eq!(state.probe_runtime().snapshot().jobs, 0);
}

#[cfg(not(any(target_os = "android", target_os = "ios")))]
#[test]
fn offline_probe_checkpoint_raw_bytes() {
    use crate::client_core::{ProbeObservationSource, ProbeTargetResult};
    use crate::services::{
        job_checkpoint::fixture::{envelope, expected, isolated, raw},
        probe_job_store,
    };
    use serde_json::json;

    isolated(|dir| {
        let (_app_dir, state) = host();
        let scope = state.client_core_snapshot().scope;
        let owner = "builtin.probe-jobs";
        let (_, _, mut clock) = raw(dir, owner);
        let mut rows = Vec::new();
        let schemes = [
            "http",
            "https",
            "hysteria2",
            "ss",
            "trojan",
            "vless",
            "vmess",
        ];
        for id in 1u64..=68 {
            let scheme = schemes[(id as usize - 1) % schemes.len()];
            let tag = format!("节点 {id} \"{scheme}://private.invalid/data\" keep");
            let clean_tag = format!("节点 {id} \"[redacted-url]\" keep");
            let mut message = format!("err\n{scheme}://private.invalid/data] custom://keep");
            let mut clean_message = String::from("err\n[redacted-url]] custom://keep");
            let make_row = |msg: &str| {
                json!({
                "id":id,"scope":{"profileId":"test","configRevision":scope.config_revision.0.to_string(),"coreInstanceId":scope.core_instance_id.0},
                "kind":"outbound","state":"failed","targetTags":[clean_tag],
                "results":[{"targetTag":clean_tag,"reachable":false,"latencyMs":null,"message":msg,"source":"manual_outbound","observedAtUnixMs":id}],
                "completed":1,"succeeded":0,"failed":1,"startedAtUnixMs":1,"updatedAtUnixMs":id,"deadlineAtUnixMs":30001})
            };
            if id == 66 || id == 67 {
                // Size the single-row v1 envelope, including escaped strings, independently of the writer.
                let limit = if id == 66 { 61_440 } else { 61_441 };
                let pad = "x".repeat(limit - envelope(&[make_row(&clean_message)]).len());
                message.push_str(&pad);
                clean_message.push_str(&pad);
            }
            rows.push(make_row(&clean_message));
            let job = state
                .probe_runtime()
                .start(&scope, request(vec![tag.clone()]), 1)
                .unwrap()
                .job;
            assert_eq!(job.id.0, id);
            let result = ProbeTargetResult {
                target_tag: tag,
                reachable: false,
                latency_ms: None,
                message: Some(message),
                source: ProbeObservationSource::ManualOutbound,
                observed_at_unix_ms: id,
            };
            assert!(state
                .record_client_probe_result(job.id, &scope, result)
                .is_some());
            let (blob, rev, next) = raw(dir, owner);
            assert!(blob == expected(&rows), "checkpoint differs at job {id}");
            assert_eq!((rev, next), (clock + 1, clock + 1));
            clock = next;
            if id == 66 {
                assert_eq!(blob.len(), 61_440);
            }
            if id == 67 {
                assert_eq!(blob.as_slice(), br#"{"schema_version":1,"jobs":[]}"#);
            }
        }
        let before = raw(dir, owner);
        let mut stale = None;
        assert!(probe_job_store::save(state.capabilities(), &[], &mut stale).is_err());
        assert!(stale.is_none() && raw(dir, owner) == before);
    });
}
#[tokio::test]
async fn host_cancel_advances_snapshot_and_core_loss_preserves_terminal_state() {
    let (_dir, state) = host();
    let job = state
        .start_client_probe(request(vec!["a".into()]))
        .unwrap()
        .job;
    let lease = state.probe_runtime().acquire(job.id, "a").await.unwrap();
    state.probe_runtime().remember(job.id, "a", "op".into());
    let before = state.client_core_snapshot().revision;
    assert_eq!(
        state.cancel_client_probe(job.id).unwrap().state,
        ProbeJobState::Cancelled
    );
    assert!(state.client_core_snapshot().revision > before);
    assert_eq!(
        state.probe_runtime().expected(job.id, "a").as_deref(),
        Some("op")
    );
    state.client_core_instance_lost();
    assert_eq!(
        state.get_client_probe_job(job.id).unwrap().state,
        ProbeJobState::Cancelled
    );
    assert_eq!(state.probe_runtime().expected(job.id, "a"), None);
    drop(lease);
    let second = state
        .start_client_probe(request(vec!["b".into()]))
        .unwrap()
        .job;
    let active = state.client_core_snapshot().active_probe_jobs;
    assert_eq!(active.len(), 1);
    assert_eq!(active[0].id, second.id);
    assert_eq!(state.list_client_probe_jobs(None).len(), 2);
    state.client_core_instance_started();
    assert_eq!(
        state.get_client_probe_job(second.id).unwrap().state,
        ProbeJobState::InvalidatedByCoreRestart
    );
    assert_eq!(state.probe_runtime().snapshot().jobs, 0);
}

#[test]
fn delayed_acknowledgement_cannot_resurrect_completed_or_disconnected_policy_work() {
    let runtime = ProbeRuntime::default();
    let id = start(&runtime, &["auto"]);
    runtime.remember(id, "auto", "request-id".into());
    runtime.acknowledge(id, "auto", "kernel-id".into());
    assert_eq!(runtime.expected(id, "auto").as_deref(), Some("kernel-id"));
    runtime.forget(id, "auto");
    runtime.acknowledge(id, "auto", "late-id".into());
    assert_eq!(runtime.expected(id, "auto"), None);
    runtime.remember(id, "auto", "request-id".into());
    runtime.invalidate(ProbeJobState::InvalidatedByCoreRestart, 10);
    runtime.acknowledge(id, "auto", "late-id".into());
    assert_eq!(runtime.expected(id, "auto"), None);
}
