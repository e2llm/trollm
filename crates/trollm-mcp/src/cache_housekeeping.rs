//! Run-owned MCP scratch. A live file lock protects every clone of a gateway
//! cache. An explicit subsequent run, rather than a destructor, does collection.
use serde::{Deserialize, Serialize};
use std::ffi::OsStr;
use std::fs::{self, File, OpenOptions};
use std::io::{self, Read, Write};
use std::path::{Path, PathBuf};

const REGISTRY: &str = ".gateway-registry-v1";
const OWNER: &str = ".trollm-cache-owner-v1";
const MAX_VISITS: u64 = 32;
const ENTRIES_PER_PASS: usize = 192;
const ENTRIES_PER_GENERATION: usize = 48;

#[derive(Debug, Default, Serialize, PartialEq, Eq)]
#[serde(rename_all = "camelCase")]
pub struct CacheCleanup {
    pub generations_removed: u64,
    pub files_removed: u64,
    pub bytes_unlinked: u64,
    pub active: u64,
    pub deferred: u64,
    pub errors: u64,
}

// Only these bounded, generated indices are ever visited. Track the sweep
// position independently of the oldest owner so one long run cannot starve
// all newer ones. Holes are safe after a crash while creating an owner.
#[derive(Default, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Cursors {
    first: u64,
    visit: u64,
    next: u64,
}

fn invalid() -> io::Error {
    io::Error::new(io::ErrorKind::InvalidData, "invalid MCP cache ownership")
}

fn regular(path: &Path, create: bool, exclusive: bool) -> io::Result<File> {
    let mut options = OpenOptions::new();
    options
        .read(true)
        .write(true)
        .create(create)
        .create_new(exclusive);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        options
            .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
            .mode(0o600);
    }
    let file = options.open(path)?;
    let meta = file.metadata()?;
    if !meta.is_file() {
        return Err(invalid());
    }
    #[cfg(unix)]
    if std::os::unix::fs::MetadataExt::nlink(&meta) != 1 {
        return Err(invalid());
    }
    Ok(file)
}

fn directory(path: &Path, create: bool) -> io::Result<()> {
    if create {
        let mut builder = fs::DirBuilder::new();
        #[cfg(unix)]
        std::os::unix::fs::DirBuilderExt::mode(&mut builder, 0o700);
        match builder.create(path) {
            Err(e) if e.kind() == io::ErrorKind::AlreadyExists => {}
            result => result?,
        }
    }
    if !fs::symlink_metadata(path)?.is_dir() {
        return Err(invalid());
    }
    Ok(())
}

// The caller supplies the app's private base. Pin its cache children to open
// directories so a replaced parent or mount cannot redirect a cleanup walk.
struct CacheDirectory {
    path: PathBuf,
    #[cfg(any(target_os = "android", target_os = "linux"))]
    _anchor: File,
    #[cfg(unix)]
    device: u64,
    #[cfg(any(target_os = "android", target_os = "linux"))]
    mount_id: Option<u64>,
}

impl CacheDirectory {
    fn open(path: &Path, create: bool) -> io::Result<Self> {
        directory(path, create)?;
        #[cfg(any(target_os = "android", target_os = "linux"))]
        {
            use std::os::fd::AsRawFd;
            use std::os::unix::fs::{MetadataExt, OpenOptionsExt};

            let anchor = OpenOptions::new()
                .read(true)
                .custom_flags(libc::O_DIRECTORY | libc::O_NOFOLLOW)
                .open(path)?;
            let device = anchor.metadata()?.dev();
            let fd = anchor.as_raw_fd();
            let mount_id = file_mount_id(&anchor);
            if cfg!(target_os = "linux") && mount_id.is_none() {
                return Err(invalid());
            }
            Ok(Self {
                path: PathBuf::from(format!("/proc/self/fd/{fd}/.")),
                _anchor: anchor,
                device,
                mount_id,
            })
        }
        #[cfg(not(any(target_os = "android", target_os = "linux")))]
        Ok(Self {
            path: path.to_path_buf(),
            #[cfg(unix)]
            device: std::os::unix::fs::MetadataExt::dev(&fs::symlink_metadata(path)?),
        })
    }

    fn child(&self, name: &OsStr, create: bool) -> io::Result<Self> {
        let child = Self::open(&self.path.join(name), create)?;
        #[cfg(unix)]
        if child.device != self.device {
            return Err(invalid());
        }
        #[cfg(any(target_os = "android", target_os = "linux"))]
        if self
            .mount_id
            .zip(child.mount_id)
            .is_some_and(|(parent, child)| parent != child)
        {
            return Err(invalid());
        }
        Ok(child)
    }

    fn root(path: &Path, create: bool) -> io::Result<Self> {
        let name = path.file_name().ok_or_else(invalid)?;
        let parent = path.parent().ok_or_else(invalid)?;
        match (parent.parent(), parent.file_name()) {
            (Some(base), Some(parent_name)) => {
                let base = if base.as_os_str().is_empty() {
                    Path::new(".")
                } else {
                    base
                };
                if create && !base.exists() {
                    fs::create_dir_all(base)?;
                }
                let base = Self::open(base, false)?;
                base.child(parent_name, create)?.child(name, create)
            }
            _ => {
                let parent = if parent.as_os_str().is_empty() {
                    Path::new(".")
                } else {
                    parent
                };
                Self::open(parent, false)?.child(name, create)
            }
        }
    }
}

#[cfg(any(target_os = "android", target_os = "linux"))]
fn file_mount_id(file: &File) -> Option<u64> {
    use std::os::fd::AsRawFd;
    // fdinfo identifies bind mounts even when st_dev is unchanged.
    // Android may restrict fdinfo reads, so callers always check st_dev.
    let info = File::open(format!("/proc/self/fdinfo/{}", file.as_raw_fd())).ok()?;
    let bytes = small(&info, 4096).ok()?;
    std::str::from_utf8(&bytes)
        .ok()?
        .lines()
        .find_map(|line| line.strip_prefix("mnt_id:")?.trim().parse::<u64>().ok())
}

fn sync_directory(path: &Path) -> io::Result<()> {
    #[cfg(unix)]
    File::open(path)?.sync_all()?;
    Ok(())
}

fn small(file: &File, limit: u64) -> io::Result<Vec<u8>> {
    let mut bytes = Vec::new();
    file.take(limit + 1).read_to_end(&mut bytes)?;
    if bytes.len() as u64 > limit {
        return Err(invalid());
    }
    Ok(bytes)
}

fn remove_stage(path: &Path) -> io::Result<()> {
    match fs::remove_file(path) {
        Err(e) if e.kind() == io::ErrorKind::NotFound => Ok(()),
        result => result,
    }
}

struct Registry {
    root: CacheDirectory,
    dir: CacheDirectory,
    state: Cursors,
    _lock: File,
}

impl Registry {
    fn open(root: &Path, create: bool) -> io::Result<Self> {
        Self::at_root(CacheDirectory::root(root, create)?, create)
    }

    fn at_root(root: CacheDirectory, create: bool) -> io::Result<Self> {
        let dir = root.child(OsStr::new(REGISTRY), create)?;
        let lock = regular(&dir.path.join("lock"), create, false)?;
        if create {
            lock.lock()?;
        } else {
            lock.try_lock().map_err(io::Error::from)?;
        }
        // A previous process may have died after writing the private staging
        // file. Its registry lock has been released, and this operation owns it.
        remove_stage(&dir.path.join("control.new"))?;
        let state = match regular(&dir.path.join("cursor.json"), false, false) {
            Ok(f) => serde_json::from_slice::<Cursors>(&small(&f, 256)?).map_err(|_| invalid())?,
            Err(e) if e.kind() == io::ErrorKind::NotFound => Cursors::default(),
            Err(e) => return Err(e),
        };
        if state.first > state.visit || state.visit > state.next {
            return Err(invalid());
        }
        Ok(Self {
            root,
            dir,
            state,
            _lock: lock,
        })
    }

    fn publish(&self, destination: &Path, data: &[u8]) -> io::Result<()> {
        let tmp = self.dir.path.join("control.new");
        let mut output = regular(&tmp, false, true)?;
        output.write_all(data)?;
        output.sync_all()?;
        drop(output);
        fs::rename(tmp, destination)?;
        sync_directory(&self.dir.path)
    }

    fn persist(&self) -> io::Result<()> {
        self.publish(
            &self.dir.path.join("cursor.json"),
            &serde_json::to_vec(&self.state)?,
        )
    }

    fn register(&mut self, name: &str) -> io::Result<u64> {
        let id = self.state.next;
        self.state.next = id.checked_add(1).ok_or_else(invalid)?;
        self.persist()?;
        let ticket = self.ticket(id);
        match fs::symlink_metadata(&ticket) {
            Err(e) if e.kind() == io::ErrorKind::NotFound => {}
            Ok(_) => return Err(invalid()),
            Err(e) => return Err(e),
        }
        self.publish(&ticket, name.as_bytes())?;
        Ok(id)
    }

    fn ticket(&self, id: u64) -> PathBuf {
        self.dir.path.join(format!("owner-{id:016x}"))
    }
}

fn valid_name(name: &str) -> bool {
    let Some(tail) = name.strip_prefix("gateway-") else {
        return false;
    };
    let mut parts = tail.split('-');
    (0..3).all(|_| {
        parts.next().is_some_and(|p| {
            !p.is_empty() && p.len() <= 39 && p.bytes().all(|c| c.is_ascii_digit())
        })
    }) && parts.next().is_none()
}

/// Called on the first actual cache operation, never just for a model-only
/// run. Namespace creation and owner registration are serialized with sweeping.
pub(crate) fn claim(path: &Path) -> io::Result<File> {
    let root = path.parent().ok_or_else(invalid)?;
    let name = path
        .file_name()
        .and_then(|n| n.to_str())
        .filter(|n| valid_name(n))
        .ok_or_else(invalid)?;
    let mut registry = Registry::open(root, true)?;
    let path = registry.root.path.join(name);
    match fs::symlink_metadata(&path) {
        Err(e) if e.kind() == io::ErrorKind::NotFound => {}
        Ok(_) => return Err(invalid()),
        Err(e) => return Err(e),
    }
    let id = registry.register(name)?;
    let mut builder = fs::DirBuilder::new();
    #[cfg(unix)]
    std::os::unix::fs::DirBuilderExt::mode(&mut builder, 0o700);
    builder.create(&path)?;
    let generation = registry.root.child(OsStr::new(name), false)?;
    let mut lease = regular(&generation.path.join(OWNER), false, true)?;
    lease.lock()?;
    lease.write_all(&id.to_le_bytes())?;
    lease.sync_all()?;
    sync_directory(&generation.path)?;
    Ok(lease)
}

// The only directory layers in a generation are server and tool. Limit
// visits as well as unlinks; partial progress stays discoverable next time.
fn clear(
    dir: &CacheDirectory,
    depth: u8,
    remaining: &mut usize,
    report: &mut CacheCleanup,
) -> io::Result<bool> {
    for entry in fs::read_dir(&dir.path)? {
        let entry = entry?;
        if depth == 0 && entry.file_name() == OWNER {
            continue;
        }
        if *remaining == 0 {
            return Ok(false);
        }
        *remaining -= 1;
        let path = entry.path();
        let meta = fs::symlink_metadata(&path)?;
        if meta.is_dir() && depth < 2 {
            let child = dir.child(&entry.file_name(), false)?;
            if !clear(&child, depth + 1, remaining, report)? {
                return Ok(false);
            }
            fs::remove_dir(path)?;
        } else if meta.is_file() || meta.is_symlink() {
            fs::remove_file(path)?;
            report.files_removed += 1;
            report.bytes_unlinked = report.bytes_unlinked.saturating_add(meta.len());
        } else {
            return Err(invalid());
        }
    }
    Ok(true)
}

fn retire(
    registry: &Registry,
    id: u64,
    budget: &mut usize,
    report: &mut CacheCleanup,
) -> io::Result<bool> {
    let ticket = registry.ticket(id);
    let name = match regular(&ticket, false, false) {
        Err(e) if e.kind() == io::ErrorKind::NotFound => return Ok(true),
        file => small(&file?, 110)?,
    };
    let name = std::str::from_utf8(&name).map_err(|_| invalid())?;
    if !valid_name(name) {
        return Err(invalid());
    }
    let path = registry.root.path.join(name);
    let generation = match registry.root.child(OsStr::new(name), false) {
        Err(e) if e.kind() == io::ErrorKind::NotFound => {
            fs::remove_file(ticket)?;
            return Ok(true);
        }
        result => result?,
    };
    let marker = generation.path.join(OWNER);
    match regular(&marker, false, false) {
        Ok(lease) => {
            match lease.try_lock() {
                Ok(()) => {}
                Err(std::fs::TryLockError::WouldBlock) => {
                    report.active += 1;
                    return Ok(false);
                }
                Err(std::fs::TryLockError::Error(e)) => return Err(e),
            }
            let identity = small(&lease, 8)?;
            if identity != id.to_le_bytes() {
                // Creation crashed before the marker was finished. Only
                // remove a prefix of this exact ID from an otherwise empty dir.
                if !id.to_le_bytes().starts_with(&identity)
                    || fs::read_dir(&generation.path)?
                        .any(|e| e.is_err() || e.is_ok_and(|e| e.file_name() != OWNER))
                {
                    return Err(invalid());
                }
            } else {
                let allotment = (*budget).min(ENTRIES_PER_GENERATION);
                let mut remaining = allotment;
                let result = clear(&generation, 0, &mut remaining, report);
                *budget -= allotment - remaining;
                if !result? {
                    report.deferred += 1;
                    return Ok(false);
                }
            }
            // No new reader can acquire this generation: creation always
            // requires a fresh path and the registry lock remains held.
            drop(lease);
            fs::remove_file(marker)?;
        }
        Err(e) if e.kind() == io::ErrorKind::NotFound => {
            match fs::remove_dir(&path) {
                Err(error) if error.kind() == io::ErrorKind::DirectoryNotEmpty => {
                    fs::remove_file(ticket)?;
                    return Ok(true);
                }
                result => result?,
            }
            fs::remove_file(ticket)?;
            report.generations_removed += 1;
            return Ok(true);
        }
        Err(e) => return Err(e),
    }
    fs::remove_dir(path)?;
    fs::remove_file(ticket)?;
    report.generations_removed += 1;
    Ok(true)
}

#[cfg(target_os = "linux")]
mod legacy;
#[cfg(target_os = "linux")]
pub use legacy::{adopt_legacy_offline, CacheAdoption};

/// Collect disposable cache of prior owners only. No deletion is attempted
/// by suffix, PID or age in an older, unmarked cache. A missing registry is a no-op.
pub fn before_run(root: &Path) -> CacheCleanup {
    let mut report = CacheCleanup::default();
    let mut registry = match Registry::open(root, false) {
        Ok(r) => r,
        Err(e) => {
            match e.kind() {
                io::ErrorKind::NotFound => {}
                io::ErrorKind::WouldBlock => report.deferred += 1,
                _ => report.errors += 1,
            }
            return report;
        }
    };
    let visits = (registry.state.next - registry.state.first).min(MAX_VISITS);
    let mut budget = ENTRIES_PER_PASS;
    for _ in 0..visits {
        if budget == 0 || registry.state.first == registry.state.next {
            break;
        }
        if registry.state.visit == registry.state.next {
            registry.state.visit = registry.state.first;
        }
        let id = registry.state.visit;
        registry.state.visit += 1;
        match retire(&registry, id, &mut budget, &mut report) {
            Ok(true) if id == registry.state.first => registry.state.first += 1,
            Err(_) => report.errors += 1,
            _ => {}
        }
    }
    if visits > 0 && registry.persist().is_err() {
        report.errors += 1;
    }
    report
}
