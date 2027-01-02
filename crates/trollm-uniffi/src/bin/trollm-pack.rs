//! Workstation packaging for the current v1 format. No model or tool execution.
use anyhow::{bail, ensure, Context, Result};
use std::{
    fs::{self, File},
    io::Write,
    path::{Path, PathBuf},
};
use trollm_flow::{archive::BUNDLE_FORMAT, review::pack_source};
use trollm_uniffi::TrollmRuntime;

const VERSION: &str = env!("CARGO_PKG_VERSION");
const RECEIPT: &str = "trollm.pack-receipt.v1";
const EXAMPLE: &str = "trollm-pack --source flows --entry examples/minimal-summary.flow.yaml --tasks tasks/minimal-summary.tasks.yaml --output summary.tar";
const USAGE: &str = "\
trollm-pack --source DIR --entry NAME.flow.yaml --tasks REGISTRY --output NEW.tar [--format human|json]

Read entry and registry relative to DIR. Collect referenced subflows, prompts
and pinned setup, preserve bytes and check a temporary bridge installation.
Publish a new deterministic uncompressed v1 bundle beside the temporary files.
The output directory must exist and support hard links. Never replace an archive.
No credentials, network, tool calls, model execution or settings from the environment.

Print one receipt to stdout (human by default, or --format json).
Exit 0 on success, 2 for options, source, installation, publication or receipt errors.
Use --help or --version offline.";

fn print_line(line: &str) -> std::io::Result<()> {
    let mut out = std::io::stdout().lock();
    writeln!(out, "{line}")?;
    out.flush()
}

// All names are normalized *before* this boundary. On the supported Linux
// workstation keep the root descriptor open and never follow links at any level.
#[cfg(any(target_os = "linux", target_os = "android"))]
fn opener(root: &Path) -> Result<impl FnMut(&str) -> Result<File>> {
    use rustix::fs::{open, openat, Mode, OFlags};
    let flags = OFlags::RDONLY | OFlags::CLOEXEC | OFlags::NONBLOCK | OFlags::NOFOLLOW;
    let directory = flags | OFlags::DIRECTORY;
    let root = open(root, directory, Mode::empty()).context("opening source directory")?;
    Ok(move |name: &str| {
        let mut parent = None;
        let mut parts = name.split('/').peekable();
        while let Some(part) = parts.next() {
            let last = parts.peek().is_none();
            let file = openat(
                parent.as_ref().unwrap_or(&root),
                part,
                if last { flags } else { directory },
                Mode::empty(),
            )?;
            if last {
                let f = File::from(file);
                ensure!(f.metadata()?.is_file(), "expected a regular file");
                return Ok(f);
            }
            parent = Some(file);
        }
        bail!("empty path")
    })
}

#[cfg(not(any(target_os = "linux", target_os = "android")))]
fn opener(root: &Path) -> Result<impl FnMut(&str) -> Result<File>> {
    ensure!(
        fs::symlink_metadata(root)?.is_dir(),
        "expected a source directory"
    );
    let root = root.canonicalize()?;
    Ok(move |name: &str| {
        let mut path = root.clone();
        let mut parts = name.split('/').peekable();
        while let Some(part) = parts.next() {
            path.push(part);
            let metadata = fs::symlink_metadata(&path)?;
            ensure!(
                if parts.peek().is_none() {
                    metadata.is_file()
                } else {
                    metadata.is_dir()
                },
                "invalid source file or directory"
            );
        }
        ensure!(
            path.canonicalize()?.starts_with(&root),
            "file outside source directory"
        );
        Ok(File::open(path)?)
    })
}

struct Stage(PathBuf);
impl Drop for Stage {
    fn drop(&mut self) {
        if fs::remove_dir_all(&self.0).is_err() {
            let _ = writeln!(std::io::stderr(), "Check for a private .trollm-pack-* directory beside the output and remove stale files.");
        }
    }
}

fn run() -> Result<()> {
    let mut args = std::env::args_os().skip(1).peekable();
    if args.len() == 1 {
        match args.peek().and_then(|a| a.to_str()) {
            Some("--help" | "-h") => {
                return print_line(&format!(
                    "{USAGE}\n\nExample from the repository root\n  {EXAMPLE}"
                ))
                .context("cannot write help")
            }
            Some("--version" | "version") => {
                return print_line(&format!(
                    "trollm-pack {VERSION}\nbundle {BUNDLE_FORMAT}\nreceipt {RECEIPT}"
                ))
                .context("cannot write version")
            }
            _ => (),
        }
    }
    let mut format = None;
    let (mut root, mut entry, mut tasks, mut output) = (None, None, None, None);
    while let Some(key) = args.next() {
        let pair = match key.to_str() {
            Some("--source") => &mut root,
            Some("--entry") => &mut entry,
            Some("--tasks") => &mut tasks,
            Some("--output") => &mut output,
            Some("--format") => &mut format,
            _ => bail!("unknown option. Check --help"),
        };
        ensure!(pair.is_none(), "repeated option. Supply each flag once");
        *pair = Some(
            args.next()
                .filter(|v| !v.is_empty() && !v.to_string_lossy().starts_with("--"))
                .context("missing option value")?,
        );
    }
    let json = match format.as_deref() {
        None => false,
        Some(value) if value == "human" => false,
        Some(value) if value == "json" => true,
        _ => bail!("choose --format human or --format json"),
    };
    let root = PathBuf::from(root.context("missing --source")?);
    let entry = entry
        .as_deref()
        .and_then(|a| a.to_str())
        .context("expected a UTF-8 --entry path")?;
    let tasks = tasks
        .as_deref()
        .and_then(|a| a.to_str())
        .context("expected a UTF-8 --tasks path")?;
    let output = PathBuf::from(output.context("missing --output")?);
    ensure!(output.file_name().is_some(), "expected an output file");
    ensure!(
        !output.try_exists()?,
        "choose a new destination. The output already exists"
    );
    let bytes = pack_source(entry, tasks, opener(&root)?)?;
    let parent = output.parent().context("missing output directory")?;
    let dir = parent.join(format!(".trollm-pack-{}", uuid::Uuid::new_v4()));
    let mut builder = fs::DirBuilder::new();
    #[cfg(unix)]
    {
        use std::os::unix::fs::DirBuilderExt;
        builder.mode(0o700);
    }
    builder
        .create(&dir)
        .context("creating temporary installation beside output")?;
    let stage = Stage(dir);
    let archive = stage.0.join("checked.tar");
    let mut options = File::options();
    options.write(true).create_new(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        options.mode(0o600);
    }
    let mut file = options.open(&archive)?;
    file.write_all(&bytes)?;
    file.sync_all()?;
    drop(file);
    let runtime = TrollmRuntime::new(
        stage
            .0
            .to_str()
            .context("expected UTF-8 output directory")?
            .to_owned(),
        None,
    )
    .context("creating a temporary bridge installation")?;
    let info = runtime
        .install_flow_bundle(bytes)
        .context("bridge rejected the bundle")?;
    drop(runtime);
    // Publish the complete checked inode in one step, without replacing a
    // file created after the initial existence check.
    fs::hard_link(&archive, &output)
        .context("publishing the verified archive at a new destination")?;
    let receipt = if json {
        serde_json::json!({
            "format": RECEIPT, "toolVersion": VERSION, "bundleFormat": BUNDLE_FORMAT,
            "flowId": info.flow_id, "flowVersion": info.flow_version,
            "filesVerified": info.files_verified, "archiveSha256": info.archive_sha256,
            "flowSha256": info.flow_sha256, "installationSha256": info.installation_sha256,
        })
        .to_string()
    } else {
        format!(
            "{} · {} files · SHA-256 {}",
            info.flow_id, info.files_verified, info.archive_sha256
        )
    };
    print_line(&receipt).context(
        "the archive was published, but stdout failed. Check the destination before retrying",
    )
}

fn main() {
    if let Err(error) = run() {
        // The cause chain may include parser excerpts from private sources.
        let _ = writeln!(
            std::io::stderr(),
            "trollm-pack: {error}\nExample: {EXAMPLE}"
        );
        std::process::exit(2);
    }
}
