use super::*;
use znet_client_core::{
    ClientScope, ConfigRevision, CoreInstanceId, ProbeJobId, ProbeJobKind, ProbeJobState,
    ProbeObservationSource, ProbeTargetResult, ProfileId,
};

fn row(id: u64) -> ProbeJobSnapshot {
    ProbeJobSnapshot {
        id: ProbeJobId(id),
        scope: ClientScope {
            profile_id: Some(ProfileId("离线".into())),
            config_revision: ConfigRevision(u64::MAX),
            core_instance_id: CoreInstanceId(1),
        },
        kind: ProbeJobKind::Outbound,
        state: ProbeJobState::Failed,
        target_tags: vec![format!("node-{id}: \"https://redact.invalid/x\"")],
        results: vec![ProbeTargetResult {
            target_tag: "\nss://redact.invalid/x]".into(),
            reachable: false,
            latency_ms: None,
            message: Some("err\ntrojan://redact.invalid/r end".into()),
            source: ProbeObservationSource::ManualOutbound,
            observed_at_unix_ms: id,
        }],
        completed: 1,
        succeeded: 0,
        failed: 1,
        started_at_unix_ms: 0,
        updated_at_unix_ms: id,
        deadline_at_unix_ms: 100,
    }
}

// Legacy selection, with literal expected substitutions for this fixture.
// Any extra target tags in these cases contain padding only.
fn legacy(rows: &[ProbeJobSnapshot]) -> (Vec<u8>, usize) {
    let mut jobs = rows[rows.len().saturating_sub(64)..].to_vec();
    for job in &mut jobs {
        job.target_tags[0] = format!("node-{}: \"[redacted-url]\"", job.id.0);
        job.results[0].target_tag = "\n[redacted-url]]".into();
        job.results[0].message = Some("err\n[redacted-url] end".into());
    }
    let mut visits = 0;
    loop {
        visits += jobs.len();
        let v = serde_json::to_vec(&StoredJobs {
            schema_version: 1,
            jobs: jobs.clone(),
        })
        .unwrap();
        if v.len() <= 60 * 1024 {
            return (v, visits);
        }
        jobs.remove(0);
    }
}

fn compare(rows: &[ProbeJobSnapshot]) -> (Vec<u8>, usize, usize) {
    let (old, old_visits) = legacy(rows);
    let mut visits = 0;
    let new =
        job_checkpoint::encode(rows.iter().rev().inspect(|_| visits += 1).map(sanitized)).unwrap();
    assert!(old == new, "compact checkpoint bytes differ");
    (new, old_visits, visits)
}

#[test]
fn newest_suffix_matches_original_at_both_caps_byte_for_byte() {
    compare(&[]);
    let mut rows: Vec<_> = (1..=65).map(row).collect();
    let (bytes, old, new) = compare(&rows);
    assert_eq!((old, new), (64, 64));
    let ids: Vec<_> = serde_json::from_slice::<StoredJobs>(&bytes)
        .unwrap()
        .jobs
        .into_iter()
        .map(|j| j.id.0)
        .collect();
    assert_eq!(ids, (2..=65).collect::<Vec<_>>());
    rows[40].target_tags.push("x".repeat(62_000));
    let (_, _, new) = compare(&rows);
    assert_eq!(new, 25); // include the first non-fitting row, never skip it
    rows[64].target_tags.push("x".repeat(62_000));
    let (empty, old, new) = compare(&rows);
    assert_eq!((old, new), (2080, 1));
    assert!(serde_json::from_slice::<StoredJobs>(&empty)
        .unwrap()
        .jobs
        .is_empty());
}

#[test]
fn exact_byte_limit_includes_envelope_escaping_and_redaction() {
    let mut rows = [row(1), row(2)];
    rows[1].target_tags.push(String::new());
    let padding = 60 * 1024 - legacy(&rows).0.len();
    rows[1]
        .target_tags
        .last_mut()
        .unwrap()
        .push_str(&"a".repeat(padding));
    assert_eq!(compare(&rows).0.len(), 60 * 1024);
    rows[1].target_tags.last_mut().unwrap().push('a');
    let (v, _, _) = compare(&rows);
    assert_eq!(
        serde_json::from_slice::<StoredJobs>(&v).unwrap().jobs.len(),
        1
    );
}
