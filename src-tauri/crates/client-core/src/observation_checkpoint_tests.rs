use super::*;
use crate::{ProbeJobKind, ProbeObservationSource};

fn observation(scope: &ClientScope, tag: String, at: u64) -> ProbeObservation {
    ProbeObservation {
        scope: scope.clone(),
        job_kind: ProbeJobKind::Outbound,
        target_tag: tag,
        reachable: true,
        latency_ms: Some(1),
        message: None,
        source: ProbeObservationSource::ManualOutbound,
        observed_at_unix_ms: at,
        policy_tag: None,
        selected_tag: None,
    }
}

// Independent full rebuild used before incremental inserts. Apply the global
// cap first even when that and a target eviction remove different rows.
fn legacy_prune(rows: &mut Vec<ProbeObservation>) {
    rows.sort_by_key(|o| o.observed_at_unix_ms);
    rows.drain(..rows.len().saturating_sub(10_000));
    let mut counts = HashMap::new();
    rows.reverse();
    rows.retain(|o| {
        let n = counts
            .entry((
                o.scope.profile_id.clone(),
                o.scope.config_revision,
                o.target_tag.clone(),
            ))
            .or_insert(0);
        *n += 1;
        *n <= 20
    });
    rows.reverse();
}

#[test]
fn incremental_history_matches_restore_and_full_prune_including_ties() {
    let mut core = ClientCore::new(Some(ProfileId("local".into())), ConfigRevision(1));
    let scope = core.snapshot().scope;
    let mut rows: Vec<_> = (1..=10_001)
        .rev()
        .map(|i| {
            let tag = if i % 500 == 0 {
                "hot".into()
            } else {
                format!("node-{i}")
            };
            let mut o = observation(&scope, tag, i / 3);
            if i % 2 == 0 {
                o.scope.core_instance_id = CoreInstanceId(7);
            }
            o
        })
        .collect();
    core.restore_observations(rows.clone());
    legacy_prune(&mut rows);
    assert!(rows.as_slice() == core.observation_checkpoint().as_slice());
    for (i, at) in [0, 10_002, 2, 3, 1_600, 1_600, 1_599, 10_003, 0]
        .into_iter()
        .enumerate()
    {
        let mut o = observation(&scope, "hot".into(), at);
        o.latency_ms = Some(i as u64 + 8);
        let pinned = core.observation_checkpoint();
        assert!(core.record_observation(o.clone()));
        assert!(rows.as_slice() == pinned.as_slice());
        rows.push(o.clone());
        legacy_prune(&mut rows);
        assert!(rows.as_slice() == core.observation_checkpoint().as_slice());
        if rows.contains(&o) {
            let current = core.observation_checkpoint();
            o.message = Some("duplicate ignores metadata".into());
            o.selected_tag = Some("other".into());
            assert!(!core.record_observation(o));
            assert!(Arc::ptr_eq(&current, &core.observation_checkpoint()));
        }
    }
}

#[test]
fn checkpoint_is_shared_without_a_mutation_and_detached_before_next_insert() {
    let mut core = ClientCore::new(None, ConfigRevision(0));
    let scope = core.snapshot().scope;
    let first = observation(&scope, "first".into(), 7);
    core.record_observation(first.clone());
    let pinned = core.observation_checkpoint();
    assert!(Arc::ptr_eq(&pinned, &core.observation_checkpoint()));
    core.record_observation(observation(&scope, "second".into(), 7));
    assert_eq!(pinned.as_slice(), &[first]);
    assert_eq!(core.observation_checkpoint()[1].target_tag, "second");
}
