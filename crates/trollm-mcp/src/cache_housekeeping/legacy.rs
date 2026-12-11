//! Explicit adoption for an offline host that owns its private cache.
use super::*;
use crate::cache::{safe_path_component, CacheMeta};
use std::collections::{BTreeMap, BTreeSet};
use std::ffi::CString;
use std::os::unix::ffi::OsStrExt;
use std::os::unix::fs::MetadataExt;

const MAX_GENERATIONS: usize = 16;
const MAX_ENTRIES: usize = 256;
const MAX_META_FILE: u64 = 64 * 1024;
const MAX_META_BYTES: u64 = 2 * 1024 * 1024;

#[derive(Debug, Default, Serialize, PartialEq, Eq)]
pub struct CacheAdoption {
    pub adopted: usize,
    pub skipped: usize,
}

/// Register named legacy generations under the ordinary cleanup lease scheme.
/// The caller must have exclusive access, including against older processes
/// that wrote cache files before registry locks existed. No files are removed.
pub fn adopt_legacy_offline(
    private_base: &Path,
    cache_relative: &Path,
    names: &[String],
) -> io::Result<CacheAdoption> {
    if names.is_empty()
        || names.len() > MAX_GENERATIONS
        || !names.iter().all(|name| valid_name(name))
        || names.iter().collect::<BTreeSet<_>>().len() != names.len()
    {
        return Err(io::Error::new(
            io::ErrorKind::InvalidInput,
            "select 1 through 16 distinct gateway generations",
        ));
    }
    let base = CacheDirectory::open(private_base, false)?;
    let mut components = cache_relative.components();
    if !(1..=4).contains(&components.clone().count())
        || !components
            .clone()
            .all(|part| matches!(part, std::path::Component::Normal(_)))
    {
        return Err(invalid());
    }
    let root = components.try_fold(base, |parent, part| parent.child(part.as_os_str(), false));
    let anchor = match root {
        Ok(anchor) => anchor,
        Err(error) if error.kind() == io::ErrorKind::NotFound => {
            return Ok(CacheAdoption {
                adopted: 0,
                skipped: names.len(),
            });
        }
        Err(error) => return Err(error),
    };
    let mut registry = Registry::at_root(anchor, true)?;
    let mut report = CacheAdoption::default();
    for name in names {
        let generation = registry
            .root
            .child(OsStr::new(name), false)
            .and_then(|directory| {
                validate(&directory)?;
                Ok(directory)
            });
        let Ok(generation) = generation else {
            report.skipped += 1;
            continue;
        };
        let id = registry.register(name)?;
        publish_marker(&registry, &generation, id)?;
        report.adopted += 1;
    }
    Ok(report)
}

fn publish_marker(registry: &Registry, generation: &CacheDirectory, id: u64) -> io::Result<()> {
    // Publish the lease marker only after its ticket is durable. A crash
    // before this rename leaves the nonempty legacy generation unmarked.
    let stage = registry.dir.path.join("control.new");
    let mut output = regular(&stage, false, true)?;
    output.write_all(&id.to_le_bytes())?;
    output.sync_all()?;
    drop(output);
    let from = CString::new(stage.as_os_str().as_bytes())?;
    let to = CString::new(generation.path.join(OWNER).as_os_str().as_bytes())?;
    // SAFETY: both C strings remain valid through the non-replacing rename.
    let renamed = unsafe {
        libc::renameat2(
            libc::AT_FDCWD,
            from.as_ptr(),
            libc::AT_FDCWD,
            to.as_ptr(),
            libc::RENAME_NOREPLACE,
        )
    };
    if renamed != 0 {
        return Err(io::Error::last_os_error());
    }
    sync_directory(&generation.path)?;
    sync_directory(&registry.dir.path)
}

struct Budget {
    entries: usize,
    metadata: u64,
}

impl Budget {
    fn visit(&mut self) -> io::Result<()> {
        self.entries = self.entries.checked_sub(1).ok_or_else(invalid)?;
        Ok(())
    }

    fn metadata(&mut self, file: &File) -> io::Result<Vec<u8>> {
        let bytes = small(file, self.metadata.min(MAX_META_FILE))?;
        self.metadata -= bytes.len() as u64;
        Ok(bytes)
    }
}

fn validate(generation: &CacheDirectory) -> io::Result<()> {
    let mut budget = Budget {
        entries: MAX_ENTRIES,
        metadata: MAX_META_BYTES,
    };
    let mut servers = 0;
    for server in fs::read_dir(&generation.path)? {
        budget.visit()?;
        let server = server?;
        if !legacy_component(&server.file_name()) {
            return Err(invalid());
        }
        let server = generation.child(&server.file_name(), false)?;
        let mut tools = 0;
        for tool in fs::read_dir(&server.path)? {
            budget.visit()?;
            let tool = tool?;
            if !legacy_component(&tool.file_name()) {
                return Err(invalid());
            }
            let tool = server.child(&tool.file_name(), false)?;
            validate_tool(&tool, &mut budget)?;
            tools += 1;
        }
        if tools == 0 {
            return Err(invalid());
        }
        servers += 1;
    }
    if servers == 0 {
        return Err(invalid());
    }
    Ok(())
}

fn hash(name: &str) -> bool {
    name.len() == 64
        && name
            .bytes()
            .all(|c| c.is_ascii_hexdigit() && !c.is_ascii_uppercase())
}

fn legacy_component(name: &OsStr) -> bool {
    name.to_str().is_some_and(|name| {
        name.strip_prefix('~').is_some_and(hash) || safe_path_component(name) == name
    })
}

#[derive(Default)]
struct EntryEvidence {
    metadata: bool,
    result: bool,
}

fn validate_tool(tool: &CacheDirectory, budget: &mut Budget) -> io::Result<()> {
    let mut evidence = BTreeMap::<String, EntryEvidence>::new();
    for file in fs::read_dir(&tool.path)? {
        budget.visit()?;
        let file = file?;
        let name = file.file_name();
        let (key, suffix) = name
            .to_str()
            .and_then(|name| name.split_once('.'))
            .ok_or_else(invalid)?;
        if !hash(key)
            || !matches!(
                suffix,
                "meta.json" | "meta.tmp" | "jsonl" | "jsonl.tmp" | "pages.json" | "pages.tmp"
            )
        {
            return Err(invalid());
        }
        let file = regular(&file.path(), false, false)?;
        if file.metadata()?.dev() != tool.device || file_mount_id(&file) != tool.mount_id {
            return Err(invalid());
        }
        let entry = evidence.entry(key.to_owned()).or_default();
        match suffix {
            "meta.json" => {
                let bytes = budget.metadata(&file)?;
                let parsed: CacheMeta = serde_json::from_slice(&bytes).map_err(|_| invalid())?;
                if parsed.pages == 0 {
                    return Err(invalid());
                }
                entry.metadata = true;
            }
            "jsonl" => entry.result = true,
            _ => {}
        }
    }
    if evidence.is_empty()
        || evidence
            .values()
            .any(|entry| !entry.metadata || !entry.result)
    {
        return Err(invalid());
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn actual_proc_mount_cannot_be_a_cache_child() {
        let root = CacheDirectory::open(Path::new("/"), false).unwrap();
        assert!(root.child(OsStr::new("proc"), false).is_err());
    }

    #[test]
    fn crash_before_marker_publication_keeps_nonempty_old_generation_available_for_retry() {
        let name = "gateway-202-203-1";
        let suffix = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let base =
            std::env::temp_dir().join(format!("trollm-legacy-{}-{suffix}", std::process::id()));
        let cache = base.join("cache/mcp");
        let data = crate::CacheStore::new(cache.join(name));
        data.write_single(
            "server",
            "tool",
            &"a".repeat(64),
            &serde_json::json!(1),
            50,
            &serde_json::json!({}),
        )
        .unwrap();
        // Simulate power loss after the registry ticket was published and
        // before the marker rename. The sweeper may retire the ticket alone.
        let mut registry = Registry::open(&cache, true).unwrap();
        registry.register(name).unwrap();
        drop(registry);
        assert_eq!(before_run(&cache).generations_removed, 0);
        assert!(cache.join(name).is_dir());
        let report =
            adopt_legacy_offline(&base, Path::new("cache/mcp"), &[name.to_owned()]).unwrap();
        assert_eq!(report.adopted, 1);
        assert_eq!(before_run(&cache).generations_removed, 1);
        fs::remove_dir_all(base).unwrap();
    }
}
