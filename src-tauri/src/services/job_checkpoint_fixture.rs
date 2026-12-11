//! Desktop-only witness. No product encoder, sanitizer, limits or store reader.
use std::path::Path;

use rusqlite::{Connection, OpenFlags};
use serde_json::{json, Value};

pub(crate) fn isolated(run: impl FnOnce(&Path)) {
    const CHILD: &str = "ZNET_TEST_OFFLINE_JOB_CHECKPOINT_DIR";
    if let Some(dir) = std::env::var_os(CHILD) {
        let dir = Path::new(&dir);
        assert_eq!(crate::services::data_dir().unwrap(), dir);
        assert_eq!(dir.read_dir().unwrap().count(), 0);
        run(dir);
        std::fs::write(dir.join("fixture-passed"), b"ok").unwrap();
    } else {
        let dir = tempfile::tempdir().unwrap();
        let status = std::process::Command::new(std::env::current_exe().unwrap())
            .args([
                "--exact",
                std::thread::current().name().unwrap(),
                "--test-threads=1",
            ])
            .env(CHILD, dir.path())
            .env("ZNET_SINK_DATA_DIR", dir.path())
            .status()
            .unwrap();
        assert!(status.success() && dir.path().join("fixture-passed").is_file());
    }
}

pub(crate) fn raw(dir: &Path, owner: &str) -> (Vec<u8>, i64, i64) {
    let db = Connection::open_with_flags(
        dir.join("znet-sink-v2.db"),
        OpenFlags::SQLITE_OPEN_READ_ONLY,
    )
    .unwrap();
    db.query_row(
        "SELECT v.value,v.revision,c.revision FROM capability_values v
         CROSS JOIN capability_storage_clock c WHERE v.owner=?1 AND v.key='history' AND c.id=1",
        [owner],
        |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?)),
    )
    .unwrap()
}

pub(crate) fn envelope(rows: &[Value]) -> Vec<u8> {
    serde_json::to_vec(&json!({"schema_version":1,"jobs":rows})).unwrap()
}

pub(crate) fn expected(rows: &[Value]) -> Vec<u8> {
    (rows.len().saturating_sub(64)..=rows.len())
        .map(|i| envelope(&rows[i..]))
        .find(|bytes| bytes.len() <= 61_440)
        .unwrap()
}
