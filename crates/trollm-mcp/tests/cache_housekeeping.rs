#[allow(dead_code, unused_imports)]
mod common;

use common::TempDir;
use serde_json::json;
use std::fs;
use std::io::Read;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::time::{Duration, Instant};
use trollm_mcp::{cache_housekeeping::before_run, McpGateway, PolicySet};

fn gateway(root: &Path) -> McpGateway {
    McpGateway::new(
        vec![],
        PolicySet::default(),
        root.join("cache"),
        root.join("artifacts"),
        None,
    )
    .unwrap()
}

fn fill(gateway: &McpGateway) -> PathBuf {
    gateway
        .cache()
        .write_single("server", "tool", &"0".repeat(64), &json!(1), 0, &json!({}))
        .unwrap();
    gateway.cache().root().to_owned()
}

#[test]
fn next_run_preserves_live_readers_and_durable_evidence() {
    let temp = TempDir::new("next-run-cache");
    let root = temp.path().join("cache");
    assert_eq!(before_run(&root), Default::default());
    assert!(!root.exists());
    let first = gateway(temp.path());
    let copy = first.cache().clone();
    let retired = fill(&first);
    let second = gateway(temp.path());
    let live = fill(&second);
    fs::create_dir_all(temp.path().join("artifacts")).unwrap();
    let journal = temp.path().join("artifacts/mutation-intent.json");
    fs::write(&journal, b"owner evidence").unwrap();
    let unknown = root.join("gateway-1-2-3");
    fs::create_dir(&unknown).unwrap();
    fs::write(unknown.join("unknown"), b"legacy owner").unwrap();
    drop(first);
    assert_eq!(before_run(&root).active, 2);
    drop(copy);
    assert!(retired.exists()); // Destructor only releases the lease.
    let report = before_run(&root);
    assert_eq!(
        (report.generations_removed, report.active, report.errors),
        (1, 1, 0)
    );
    assert!(!retired.exists() && live.exists() && unknown.join("unknown").exists());
    assert_eq!(fs::read(journal).unwrap(), b"owner evidence");
    assert_eq!(before_run(&root).generations_removed, 0);
}

#[test]
fn partially_cleaned_generations_finish_without_starving_newer_ones() {
    let temp = TempDir::new("next-run-cache-budgets");
    let root = temp.path().join("cache");
    let active = gateway(temp.path());
    let live = fill(&active);
    let expired = fill(&gateway(temp.path()));
    for i in 0..240 {
        fs::write(expired.join("server/tool").join(format!("{i}.tmp")), b"x").unwrap();
    }
    let small = fill(&gateway(temp.path()));
    let first = before_run(&root);
    assert!(first.deferred > 0 && first.errors == 0);
    assert!(expired.exists() && !small.exists());
    for _ in 0..12 {
        before_run(&root);
    }
    assert!(!expired.exists() && live.exists());
}

#[cfg(unix)]
#[test]
fn cleanup_does_not_follow_links_out_of_scratch() {
    use std::os::unix::fs::symlink;
    let temp = TempDir::new("next-run-cache-link");
    let root = temp.path().join("cache");
    let external = temp.path().join("permanent");
    fs::create_dir(&external).unwrap();
    fs::write(external.join("result"), b"keep").unwrap();
    let target = fill(&gateway(temp.path()));
    symlink(&external, target.join("other")).unwrap();
    assert_eq!(before_run(&root).generations_removed, 1);
    assert_eq!(fs::read(external.join("result")).unwrap(), b"keep");
    let target = fill(&gateway(temp.path()));
    fs::remove_file(target.join(".trollm-cache-owner-v1")).unwrap();
    symlink(
        external.join("result"),
        target.join(".trollm-cache-owner-v1"),
    )
    .unwrap();
    assert!(before_run(&root).errors > 0);
    assert!(target.is_dir());
}

#[test]
fn cache_child_holds_lease() {
    let Some(path) = std::env::var_os("TROLLM_TEST_CACHE_OWNER") else {
        return;
    };
    let root = PathBuf::from(path);
    let owner = gateway(&root);
    let path = fill(&owner);
    fs::write(
        root.join("ready"),
        path.file_name().unwrap().as_encoded_bytes(),
    )
    .unwrap();
    let _ = std::io::stdin().read(&mut [0_u8; 1]);
    drop(owner);
}

#[test]
fn process_loss_leaves_a_collectible_generation() {
    let temp = TempDir::new("next-run-process-loss");
    let mut child = Command::new(std::env::current_exe().unwrap())
        .args(["--exact", "cache_child_holds_lease"])
        .env("TROLLM_TEST_CACHE_OWNER", temp.path())
        .stdin(Stdio::piped())
        .stdout(Stdio::null())
        .spawn()
        .unwrap();
    let limit = Instant::now() + Duration::from_secs(10);
    let ready = temp.path().join("ready");
    while !ready.exists() {
        assert!(Instant::now() < limit && child.try_wait().unwrap().is_none());
        std::thread::sleep(Duration::from_millis(5));
    }
    let root = temp.path().join("cache");
    assert_eq!(before_run(&root).active, 1);
    child.kill().unwrap();
    child.wait().unwrap();
    let path = root.join(fs::read_to_string(ready).unwrap());
    assert!(path.exists());
    let r = before_run(&root);
    assert_eq!((r.generations_removed, r.errors), (1, 0));
    assert!(!path.exists());
}

#[cfg(target_os = "linux")]
#[test]
fn offline_adoption_admits_proven_scratch_and_preserves_unknown_entries() {
    use std::os::unix::fs::symlink;
    use trollm_mcp::{cache_housekeeping::adopt_legacy_offline, CacheStore};

    let temp = TempDir::new("legacy-eligible");
    let root = temp.path().join("cache/mcp");
    let kept = temp.path().join("durable-evidence");
    fs::write(&kept, b"owner evidence").unwrap();
    let make_legacy = |suffix| {
        let name = format!("gateway-101-102-{suffix}");
        let store = CacheStore::new(root.join(&name));
        let hash = "a".repeat(64);
        store
            .write_single("server", "tool", &hash, &json!([1, 2]), 86400, &json!({}))
            .unwrap();
        (
            name,
            store
                .root()
                .join("server/tool")
                .join(format!("{hash}.jsonl")),
        )
    };
    let (known, known_result) = make_legacy(1);
    let (unknown, unknown_result) = make_legacy(2);
    fs::write(root.join(&unknown).join("notes"), b"unknown").unwrap();
    let (linked, linked_result) = make_legacy(3);
    fs::remove_file(&linked_result).unwrap();
    symlink(&kept, &linked_result).unwrap();
    let (hardlink, hardlink_result) = make_legacy(4);
    fs::remove_file(&hardlink_result).unwrap();
    fs::hard_link(&kept, &hardlink_result).unwrap();
    let (orphan, orphan_result) = make_legacy(5);
    fs::remove_file(orphan_result.with_extension("meta.json")).unwrap();
    let (unlisted, unlisted_result) = make_legacy(6);
    let (unbounded, unbounded_result) = make_legacy(7);
    for index in 0..256 {
        fs::write(
            unbounded_result
                .parent()
                .unwrap()
                .join(format!("{index:064x}.jsonl")),
            b"1\n",
        )
        .unwrap();
    }
    let names = [known.clone(), unknown, linked, hardlink, orphan, unbounded];
    assert_eq!(before_run(&root).generations_removed, 0);
    let report = adopt_legacy_offline(temp.path(), Path::new("cache/mcp"), &names).unwrap();
    assert_eq!((report.adopted, report.skipped), (1, 5));
    assert!(known_result.exists());
    let again = adopt_legacy_offline(temp.path(), Path::new("cache/mcp"), &[known]).unwrap();
    assert_eq!((again.adopted, again.skipped), (0, 1));
    assert_eq!(before_run(&root).generations_removed, 1);
    assert!(!known_result.exists());
    assert!(
        unknown_result.exists()
            && orphan_result.exists()
            && unlisted_result.exists()
            && unbounded_result.exists()
    );
    assert!(fs::symlink_metadata(linked_result).unwrap().is_symlink());
    assert_eq!(fs::read(hardlink_result).unwrap(), b"owner evidence");
    assert_eq!(fs::read(kept).unwrap(), b"owner evidence");
    assert!(root.join(unlisted).is_dir());
}

#[cfg(target_os = "linux")]
#[test]
fn cache_parent_alias_cannot_redirect_creation_adoption_or_collection() {
    use std::os::unix::fs::symlink;
    use trollm_mcp::cache_housekeeping::adopt_legacy_offline;

    let temp = TempDir::new("cache-parent-alias");
    let outside = temp.path().join("different");
    let normal = outside.join("cache");
    let owner = gateway(&outside);
    let cached = fill(&owner);
    let name = cached.file_name().unwrap().to_string_lossy().into_owned();
    drop(owner);
    let private = temp.path().join("app");
    fs::create_dir(&private).unwrap();
    symlink(&outside, private.join("cache")).unwrap();
    let redirected = private.join("cache/cache");
    let attempt = adopt_legacy_offline(&private, Path::new("cache/cache"), &[name]);
    assert!(attempt.is_err());
    assert!(before_run(&redirected).errors > 0);
    assert!(cached.is_dir());
    let writer = McpGateway::new(
        vec![],
        PolicySet::default(),
        redirected,
        private.join("artifacts"),
        None,
    )
    .unwrap();
    assert!(writer
        .cache()
        .write_single("server", "tool", &"b".repeat(64), &json!(1), 0, &json!({}))
        .is_err());
    assert!(cached.exists());
    assert_eq!(before_run(&normal).generations_removed, 1);
}
