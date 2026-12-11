use super::domain::{
    ClientCoreSnapshot, ClientScope, ConfigRevision, CoreInstanceId, ProbeObservation, ProfileId,
    SnapshotRevision, SourceStatus,
};
use std::{collections::HashMap, sync::Arc};

const MAX_RETAINED_OBSERVATIONS: usize = 10_000;
const MAX_OBSERVATIONS_PER_TARGET: usize = 20;

// Retention groups intentionally span core restarts and observation sources.
type RetentionKey = (Option<ProfileId>, ConfigRevision, String);

fn retention_key(o: &ProbeObservation) -> RetentionKey {
    (
        o.scope.profile_id.clone(),
        o.scope.config_revision,
        o.target_tag.clone(),
    )
}

/// Revisioned state container for authoritative client workflows.
///
/// Mutations are intentionally expressed as lifecycle facts. Platform code
/// calls these only after a configuration transition or kernel start commits.
#[derive(Debug)]
pub struct ClientCore {
    snapshot: ClientCoreSnapshot,
    observations: Arc<Vec<ProbeObservation>>,
    retained_counts: HashMap<RetentionKey, usize>,
}

impl ClientCore {
    pub fn new(active_profile_id: Option<ProfileId>, config_revision: ConfigRevision) -> Self {
        let has_profile = active_profile_id.is_some();
        Self {
            snapshot: ClientCoreSnapshot {
                revision: SnapshotRevision(1),
                scope_generation: SnapshotRevision(1),
                scope: ClientScope {
                    profile_id: active_profile_id,
                    config_revision: if has_profile {
                        config_revision
                    } else {
                        ConfigRevision(0)
                    },
                    core_instance_id: CoreInstanceId(0),
                },
                source_status: SourceStatus::Initializing,
                active_probe_jobs: Vec::new(),
            },
            observations: Arc::default(),
            retained_counts: HashMap::new(),
        }
    }

    pub fn snapshot(&self) -> ClientCoreSnapshot {
        self.snapshot.clone()
    }

    /// Pin this exact history for persistence without moving encoding or IO
    /// under the state lock. Only overlapping writers require a private copy.
    pub fn observation_checkpoint(&self) -> Arc<Vec<ProbeObservation>> {
        Arc::clone(&self.observations)
    }

    pub fn observations(&self, scope: Option<&ClientScope>) -> Vec<ProbeObservation> {
        self.observations
            .iter()
            .filter(|observation| scope.is_none() || Some(&observation.scope) == scope)
            .cloned()
            .collect()
    }

    pub fn observations_for_config(&self, scope: &ClientScope) -> Vec<ProbeObservation> {
        self.observations
            .iter()
            .filter(|observation| {
                observation.scope.profile_id == scope.profile_id
                    && observation.scope.config_revision == scope.config_revision
            })
            .cloned()
            .collect()
    }

    pub fn restore_observations(&mut self, observations: Vec<ProbeObservation>) {
        let mut retained: Vec<_> = observations
            .into_iter()
            .filter(|observation| observation.source == observation.job_kind.observation_source())
            .collect();
        retained.sort_by_key(|o| o.observed_at_unix_ms);
        retained.drain(..retained.len().saturating_sub(MAX_RETAINED_OBSERVATIONS));
        self.retained_counts.clear();
        retained.reverse();
        retained.retain(|o| {
            let count = self.retained_counts.entry(retention_key(o)).or_default();
            if *count == MAX_OBSERVATIONS_PER_TARGET {
                return false;
            }
            *count += 1;
            true
        });
        retained.reverse();
        self.observations = Arc::new(retained);
    }

    /// Records at most one result for each requested target. Results from an
    /// older scope or a terminal job are deterministically ignored.
    pub fn record_observation(&mut self, observation: ProbeObservation) -> bool {
        if observation.scope != self.snapshot.scope
            || observation.source != observation.job_kind.observation_source()
        {
            return false;
        }
        // Equal timestamps retain arrival order. The duplicate predicate only
        // needs the equal-time run, including entries restored from disk.
        let end = self
            .observations
            .partition_point(|o| o.observed_at_unix_ms <= observation.observed_at_unix_ms);
        if self.observations[..end]
            .iter()
            .rev()
            .take_while(|o| o.observed_at_unix_ms == observation.observed_at_unix_ms)
            .any(|existing| {
                existing.scope == observation.scope
                    && existing.target_tag == observation.target_tag
                    && existing.source == observation.source
                    && existing.latency_ms == observation.latency_ms
                    && existing.reachable == observation.reachable
            })
        {
            return false;
        }
        self.insert_retained(end, observation);
        self.advance_snapshot();
        true
    }

    /// Commit a new active configuration generation. This is also used when
    /// the active profile remains the same but its content changes.
    pub fn configuration_committed(
        &mut self,
        active_profile_id: Option<ProfileId>,
        config_revision: ConfigRevision,
        _now_unix_ms: u64,
    ) {
        self.snapshot.scope.profile_id = active_profile_id;
        self.snapshot.scope.config_revision = config_revision;
        self.advance_scope_generation();
        self.advance_snapshot();
    }

    /// Commit a newly running kernel instance. Restarts and watchdog recovery
    /// both create a new generation, making old asynchronous results stale.
    pub fn core_instance_started(&mut self, _now_unix_ms: u64) {
        self.snapshot.scope.core_instance_id.0 =
            self.snapshot.scope.core_instance_id.0.saturating_add(1);
        self.snapshot.source_status = SourceStatus::Ready;
        self.advance_scope_generation();
        self.advance_snapshot();
    }

    /// Mark the current kernel generation unavailable immediately. A later
    /// successful start creates the next generation, but jobs are invalidated
    /// at disconnect time rather than drifting into an unrelated timeout.
    pub fn core_instance_lost(&mut self, _now_unix_ms: u64) {
        let status_changed = self.snapshot.source_status != SourceStatus::Offline;
        self.snapshot.source_status = SourceStatus::Offline;
        if status_changed {
            self.advance_scope_generation();
            self.advance_snapshot();
        }
    }

    pub fn set_source_status(&mut self, status: SourceStatus) {
        if self.snapshot.source_status != status {
            self.snapshot.source_status = status;
            self.advance_snapshot();
        }
    }

    fn insert_retained(&mut self, mut index: usize, observation: ProbeObservation) {
        // Global eviction comes first even when target eviction subsequently
        // leaves the history below its global cap.
        if self.observations.len() == MAX_RETAINED_OBSERVATIONS && index == 0 {
            return;
        }
        let retained = Arc::make_mut(&mut self.observations);
        if retained.len() == MAX_RETAINED_OBSERVATIONS {
            let key = retention_key(&retained.remove(0));
            let count = self.retained_counts.get_mut(&key).expect("retained target");
            *count -= 1;
            if *count == 0 {
                self.retained_counts.remove(&key);
            }
            index -= 1;
        }
        let count = self
            .retained_counts
            .entry(retention_key(&observation))
            .or_default();
        if *count == MAX_OBSERVATIONS_PER_TARGET {
            let oldest = retained
                .iter()
                .position(|o| {
                    o.target_tag == observation.target_tag
                        && o.scope.config_revision == observation.scope.config_revision
                        && o.scope.profile_id == observation.scope.profile_id
                })
                .expect("retained target");
            if index <= oldest {
                return;
            }
            retained.remove(oldest);
            index -= 1;
        } else {
            *count += 1;
        }
        retained.insert(index, observation);
    }

    pub fn advance_snapshot(&mut self) {
        self.snapshot.revision.0 = self.snapshot.revision.0.saturating_add(1);
    }

    fn advance_scope_generation(&mut self) {
        self.snapshot.scope_generation.0 = self.snapshot.scope_generation.0.saturating_add(1);
    }
}

#[cfg(test)]
#[path = "observation_checkpoint_tests.rs"]
mod checkpoint_tests;
