//! End-to-end command, independent reader and byte-level starter comparisons.
use std::{
    fs,
    path::{Path, PathBuf},
    process::{Command, Output},
};
use trollm_flow::{archive, tar};
use trollm_uniffi::TrollmRuntime;

const FLOW: &str = "examples/minimal-summary.flow.yaml";
const TASKS: &str = "tasks/minimal-summary.tasks.yaml";
const PROMPT: &str = "tasks/prompts/minimal-summary.md";

struct Scratch(PathBuf);
impl Scratch {
    fn new() -> Self {
        let root = std::env::temp_dir().join(format!("trollm-pack-{}", uuid::Uuid::new_v4()));
        fs::create_dir(&root).unwrap();
        Self(root)
    }
    fn copy(&self, names: &[&str]) {
        for name in names {
            let target = self.0.join(name);
            fs::create_dir_all(target.parent().unwrap()).unwrap();
            fs::copy(repo().join("flows").join(name), target).unwrap();
        }
    }
    fn reject(&self, flow: &str, tasks: &str, error: &str) {
        let dest = self.0.join("out.tar");
        let result = pack(&self.0, flow, tasks, &dest);
        let message = String::from_utf8_lossy(&result.stderr);
        assert_eq!(result.status.code(), Some(2), "{message}");
        assert!(message.contains(error), "{message}");
        assert!(!dest.exists());
        assert!(fs::read_dir(&self.0).unwrap().all(|f| !f
            .unwrap()
            .file_name()
            .to_string_lossy()
            .starts_with(".trollm-pack-")));
    }
}
impl Drop for Scratch {
    fn drop(&mut self) {
        fs::remove_dir_all(&self.0).unwrap();
    }
}
fn repo() -> PathBuf {
    // Cargo starts an integration test in the package directory. Use the
    // checkout under test even if another build used the same target cache.
    std::env::current_dir().unwrap().join("../..")
}
fn pack(root: &Path, entry: &str, tasks: &str, dest: &Path) -> Output {
    Command::new(env!("CARGO_BIN_EXE_trollm-pack"))
        .arg("--source")
        .arg(root)
        .args(["--entry", entry, "--tasks", tasks, "--output"])
        .arg(dest)
        .output()
        .unwrap()
}
fn install_twice(source: &Path, entry: &str, tasks: &str, id: &str, count: usize) -> Vec<u8> {
    let work = Scratch::new();
    let runtime = TrollmRuntime::new(work.0.to_str().unwrap().into(), None).unwrap();
    let mut results = Vec::new();
    for name in ["a.tar", "b.tar"] {
        let target = work.0.join(name);
        let run = pack(source, entry, tasks, &target);
        assert!(
            run.status.success(),
            "{}",
            String::from_utf8_lossy(&run.stderr)
        );
        let bytes = fs::read(target).unwrap();
        let receipt = runtime.install_flow_bundle(bytes.clone()).unwrap();
        assert_eq!(receipt.flow_id, id);
        assert_eq!(receipt.files_verified as usize, count);
        assert!(String::from_utf8(run.stdout)
            .unwrap()
            .contains(&receipt.archive_sha256));
        let entries = tar::extract(&bytes).unwrap();
        let (manifest, members) = archive::verify(&entries).unwrap();
        assert_eq!(manifest.entry_flow, entry);
        assert_eq!(manifest.task_registry, tasks);
        assert_eq!(members.len(), count + 1);
        for item in manifest.files {
            assert_eq!(
                members[&item.path],
                fs::read(source.join(&item.path)).unwrap()
            );
        }
        results.push(bytes);
    }
    assert_eq!(results[0], results[1]);
    results.pop().unwrap()
}

#[test]
fn arbitrary_sources_keep_bytes_and_resolve_body_and_between() {
    let root = repo().join("flows");
    install_twice(&root, FLOW, TASKS, "minimal-summary", 3);
    let tickets = install_twice(
        &root,
        "examples/ticket-triage.flow.yaml",
        "tasks/tickets.tasks.yaml",
        "ticket-triage",
        11,
    );
    let files = tar::extract(&tickets).unwrap();
    for name in [
        "examples/process-item.flow.yaml",
        "examples/return-to-list.flow.yaml",
        "tasks/prompts/progress-checkpoint.md",
    ] {
        assert!(files.iter().any(|f| f.path == name));
    }
}
#[test]
fn named_starters_match_python_including_direct_tool_and_pinned_setup() {
    for (name, n) in [
        ("text-summary", 4),
        ("check-total", 6),
        ("browser-summary", 6),
    ] {
        let bytes = install_twice(
            &repo().join("flows/starters").join(name),
            &format!("{name}.flow.yaml"),
            &format!("{name}.tasks.yaml"),
            name,
            n,
        );
        let expected = repo()
            .join("apps/android/app/src/main/assets/flows")
            .join(format!("{name}.tar"));
        assert_eq!(bytes, fs::read(expected).unwrap());
    }
}
#[test]
fn preserves_unusual_text_and_ignores_unreferenced_files() {
    let tmp = Scratch::new();
    tmp.copy(&[FLOW, TASKS, PROMPT]);
    let body = fs::read_to_string(tmp.0.join(PROMPT))
        .unwrap()
        .replace('\n', "\r\n")
        + "\r\n日本語\r\n";
    fs::write(tmp.0.join("note.md"), body).unwrap();
    fs::write(tmp.0.join("unrelated.txt"), "personal details").unwrap();
    let registry = fs::read_to_string(tmp.0.join(TASKS))
        .unwrap()
        .replace("prompts/minimal-summary.md", "../note.md");
    fs::write(tmp.0.join(TASKS), registry).unwrap();
    let bytes = install_twice(&tmp.0, FLOW, TASKS, "minimal-summary", 3);
    let items = tar::extract(&bytes).unwrap();
    assert!(items.iter().any(|f| f.path == "note.md"));
    assert!(!items
        .iter()
        .any(|f| f.path == "unrelated.txt" || f.path == PROMPT));
}
#[test]
fn refusal_preserves_source_and_existing_output() {
    let tmp = Scratch::new();
    tmp.copy(&[FLOW, TASKS]);
    tmp.reject(FLOW, TASKS, PROMPT);
    let src = tmp.0.join(TASKS);
    let before = fs::read_to_string(&src).unwrap();
    for path in [
        "../../outside.md",
        "/tmp/abs",
        "C:/elsewhere",
        "../manifest.json",
        "../examples/minimal-summary.flow.yaml",
    ] {
        fs::write(&src, before.replace("prompts/minimal-summary.md", path)).unwrap();
        tmp.reject(FLOW, TASKS, "");
    }
    tmp.copy(&[TASKS, PROMPT]);
    tmp.reject("../minimal-summary.flow.yaml", TASKS, "unsafe");
    let bytes = fs::read(tmp.0.join(PROMPT)).unwrap();
    let out = pack(&tmp.0, FLOW, TASKS, &tmp.0.join(PROMPT));
    assert_eq!(out.status.code(), Some(2));
    assert_eq!(bytes, fs::read(tmp.0.join(PROMPT)).unwrap());
    fs::write(&src, format!("{before}\ntasks: {{}}\n")).unwrap();
    tmp.reject(FLOW, TASKS, "checking YAML keys");
}
#[test]
fn rejects_stale_setup_and_invalid_graph_before_publication() {
    let tmp = Scratch::new();
    let src = repo().join("flows/starters/text-summary");
    for name in [
        "text-summary.flow.yaml",
        "text-summary.tasks.yaml",
        "setup.json",
        "prompts/minimal-summary.md",
    ] {
        fs::create_dir_all(tmp.0.join(name).parent().unwrap()).unwrap();
        fs::copy(src.join(name), tmp.0.join(name)).unwrap();
    }
    let setup = tmp.0.join("setup.json");
    let changed = fs::read_to_string(&setup).unwrap() + "\n";
    fs::write(&setup, &changed).unwrap();
    tmp.reject(
        "text-summary.flow.yaml",
        "text-summary.tasks.yaml",
        "stale setup pin",
    );
    assert_eq!(changed, fs::read_to_string(setup).unwrap());
    tmp.copy(&[FLOW, TASKS, PROMPT]);
    let entry = tmp.0.join(FLOW);
    let changed = fs::read_to_string(&entry)
        .unwrap()
        .replace("taskRef: summarize-text", "taskRef: missing");
    fs::write(entry, changed).unwrap();
    tmp.reject(FLOW, TASKS, "bridge rejected");
}
#[test]
fn refuses_missing_or_cyclic_subflows() {
    let tmp = Scratch::new();
    let root = "examples/ticket-triage.flow.yaml";
    tmp.copy(&[root, "examples/process-item.flow.yaml"]);
    tmp.reject(root, TASKS, "return-to-list.flow.yaml");
    let s = fs::read_to_string(tmp.0.join(root)).unwrap();
    fs::write(
        tmp.0.join(root),
        s.replace("flowRef: return-to-list", "flowRef: ticket-triage"),
    )
    .unwrap();
    tmp.reject(root, TASKS, "cycle");
}
#[cfg(unix)]
#[test]
fn rejects_linked_members_and_linked_directories() {
    use std::os::unix::fs::symlink;
    let tmp = Scratch::new();
    tmp.copy(&[FLOW, TASKS]);
    let outside = repo().join("flows").join(PROMPT);
    let prompts = tmp.0.join("tasks/prompts");
    symlink(outside.parent().unwrap(), &prompts).unwrap();
    tmp.reject(FLOW, TASKS, PROMPT);
    fs::remove_file(&prompts).unwrap();
    fs::create_dir(&prompts).unwrap();
    symlink(outside, tmp.0.join(PROMPT)).unwrap();
    tmp.reject(FLOW, TASKS, PROMPT);
}

fn command() -> Command {
    let mut child = Command::new(env!("CARGO_BIN_EXE_trollm-pack"));
    child.env_clear();
    child
}

#[test]
fn offline_help_version_and_machine_receipt_have_separate_streams() {
    let tmp = Scratch::new();
    let version = command().arg("--version").output().unwrap();
    assert!(version.status.success());
    assert!(version.stderr.is_empty());
    assert_eq!(
        version.stdout,
        command().arg("version").output().unwrap().stdout
    );
    let version = String::from_utf8(version.stdout).unwrap();
    assert!(version.contains(env!("CARGO_PKG_VERSION")));
    assert!(version.contains(archive::BUNDLE_FORMAT));
    let help = command().arg("--help").output().unwrap();
    assert!(help.status.success());
    assert!(help.stderr.is_empty());
    assert!(String::from_utf8(help.stdout).unwrap().contains(FLOW));

    let dest = tmp.0.join("checked.tar");
    let result = command()
        .current_dir(repo())
        .args([
            "--format", "json", "--source", "flows", "--entry", FLOW, "--tasks", TASKS, "--output",
        ])
        .arg(&dest)
        .output()
        .unwrap();
    assert!(
        result.status.success(),
        "{}",
        String::from_utf8_lossy(&result.stderr)
    );
    assert!(result.stderr.is_empty());
    let receipt: serde_json::Value = serde_json::from_slice(&result.stdout).unwrap();
    let bytes = fs::read(dest).unwrap();
    assert_eq!(receipt["format"], "trollm.pack-receipt.v1");
    assert_eq!(receipt["bundleFormat"], archive::BUNDLE_FORMAT);
    assert_eq!(receipt["toolVersion"], env!("CARGO_PKG_VERSION"));
    assert_eq!(receipt["flowId"], "minimal-summary");
    assert_eq!(
        receipt["archiveSha256"],
        trollm_flow::plan::hex_sha256(&bytes)
    );
    assert_eq!(receipt["filesVerified"], 3);
    let reader = TrollmRuntime::new(tmp.0.to_str().unwrap().into(), None).unwrap();
    let installed = reader.install_flow_bundle(bytes).unwrap();
    assert_eq!(receipt["flowSha256"], installed.flow_sha256);
    assert_eq!(receipt["installationSha256"], installed.installation_sha256);
}

#[test]
fn invalid_options_and_sources_do_not_leak_payloads_or_publish_partial_output() {
    let tmp = Scratch::new();
    for args in [
        &[][..],
        &["--help", "--output"],
        &["--entry", "--tasks"],
        &["--format", "xml"],
        &["--format", "json", "--format", "json"],
        &["--source", "flows", "--source", "flows"],
        &["--PRIVATE-PAYLOAD"],
    ] {
        let result = command().args(args).output().unwrap();
        assert_eq!(result.status.code(), Some(2));
        assert!(result.stdout.is_empty());
        let message = String::from_utf8(result.stderr).unwrap();
        assert!(message.contains("Example"));
        assert!(!message.contains("PRIVATE-PAYLOAD"));
    }
    tmp.copy(&[FLOW, TASKS, PROMPT]);
    fs::write(tmp.0.join(FLOW), "version: PRIVATE-PAYLOAD\n").unwrap();
    let dest = tmp.0.join("failed.tar");
    let out = pack(&tmp.0, FLOW, TASKS, &dest);
    assert_eq!(out.status.code(), Some(2));
    assert!(!String::from_utf8_lossy(&out.stderr).contains("PRIVATE-PAYLOAD"));
    assert!(!dest.exists());
    tmp.copy(&[FLOW]);
    fs::OpenOptions::new()
        .write(true)
        .open(tmp.0.join(PROMPT))
        .unwrap()
        .set_len(tar::MAX_MEMBER_BYTES + 1)
        .unwrap();
    tmp.reject(FLOW, TASKS, "limit");
}

#[cfg(unix)]
#[test]
fn closed_receipt_pipe_does_not_corrupt_the_published_archive() {
    use std::{
        os::{fd::OwnedFd, unix::net::UnixStream},
        process::Stdio,
    };
    let tmp = Scratch::new();
    let target = tmp.0.join("checked.tar");
    let (reader, writer) = UnixStream::pair().unwrap();
    drop(reader);
    let result = command()
        .current_dir(repo())
        .args([
            "--source", "flows", "--entry", FLOW, "--tasks", TASKS, "--output",
        ])
        .arg(&target)
        .stdout(Stdio::from(OwnedFd::from(writer)))
        .output()
        .unwrap();
    assert_eq!(result.status.code(), Some(2));
    let error = String::from_utf8_lossy(&result.stderr);
    assert!(error.contains("archive was published"), "{error}");
    assert!(!error.contains("panicked"));
    archive::verify(&tar::extract(&fs::read(target).unwrap()).unwrap()).unwrap();
}
