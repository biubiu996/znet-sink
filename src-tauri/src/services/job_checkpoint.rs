//! Compact schema-v1 envelope shared by the two bounded tool ledgers.
use serde::Serialize;

#[cfg(all(test, not(any(target_os = "android", target_os = "ios"))))]
#[path = "job_checkpoint_fixture.rs"]
pub(super) mod fixture;

pub(super) const MAX_JOBS: usize = 64;
const MAX_BYTES: usize = 60 * 1024;

/// Keep the longest contiguous suffix that fits. A non-fitting newest row
/// yields an empty array, not an older row. Inspect at most one rejected row.
pub(super) fn encode<T: Serialize>(
    newest_first: impl Iterator<Item = T>,
) -> serde_json::Result<Vec<u8>> {
    const PREFIX: &[u8] = br#"{"schema_version":1,"jobs":["#;
    const SUFFIX: &[u8] = b"]}";
    // Stage contiguous JSON fragments in one growable buffer, not a fresh
    // serde_json::to_vec for each row. Offsets also account for each comma.
    let mut staging = Vec::with_capacity(128);
    staging.extend_from_slice(PREFIX);
    let mut ends = [0; MAX_JOBS];
    let mut count = 0;
    for row in newest_first.take(MAX_JOBS) {
        let previous = staging.len();
        if count > 0 {
            staging.push(b',');
        }
        serde_json::to_writer(&mut staging, &row)?;
        if staging.len() > MAX_BYTES - SUFFIX.len() {
            staging.truncate(previous);
            break;
        }
        ends[count] = staging.len();
        count += 1;
    }
    // Avoid a second allocation for the usual single active job. Don't
    // transfer a large rejected row's backing allocation across the DB call.
    if count <= 1 && staging.capacity() <= 2 * MAX_BYTES {
        staging.extend_from_slice(SUFFIX);
        return Ok(staging);
    }
    let mut value = Vec::with_capacity(staging.len() + SUFFIX.len());
    value.extend_from_slice(PREFIX);
    for i in (0..count).rev() {
        let start = if i == 0 {
            PREFIX.len()
        } else {
            ends[i - 1] + 1
        };
        value.extend_from_slice(&staging[start..ends[i]]);
        if i > 0 {
            value.push(b',');
        }
    }
    value.extend_from_slice(SUFFIX);
    Ok(value)
}
