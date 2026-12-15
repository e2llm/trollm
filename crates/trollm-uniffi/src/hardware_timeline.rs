//! Worker-owned, bounded timeline storage independent of journal and checkpoints.

use crate::DiagnosticArchiveBudget;
use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::io::{BufRead, BufReader, Seek, SeekFrom};
use std::sync::Arc;

use std::fs::{self, File, OpenOptions};
use std::io::{self, Read, Write};
use std::path::{Path, PathBuf};
use std::sync::{
    mpsc::{self, Receiver, SyncSender},
    Mutex,
};
use std::thread::JoinHandle;
use trollm_core::hardware_timeline::{self, Boundary};

const FORMAT: &str = "trollm.hardware-timeline.v2";
const PART_BYTES: u64 = 4 * 1024 * 1024;
const MAX_PARTS: usize = 25;
const RECORD_BYTES: usize = 4096;
// The original byte-array API remains limited to the v1 maximum.
const FILE_BYTES: u64 = 6 * 1024 * 1024;

const WORKERS: usize = 8;
const QUEUE: usize = 512;

#[derive(uniffi::Record)]
pub struct HardwareReading {
    pub observed_at_ns: u64,
    pub read_started_ns: u64,
    pub metric: HardwareMetric,
    pub value: f64,
}

#[derive(Clone, Copy, uniffi::Enum, Deserialize, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum HardwareMetric {
    BatteryTemperature,
    BatteryVoltage,
    BatteryCurrent,
    BatteryCharge,
    BatteryEnergy,
    BatteryCharging,
    BatteryPlugged,
    ThermalStatus,
    ThermalHeadroom,
    ProcessPss,
    ProcessPeakRss,
    ProcessCpuTime,
    MemoryAvailable,
    LinuxProcessRss,
    LinuxProcessPeakRss,
    LinuxMemoryAvailable,
}

impl HardwareMetric {
    pub(crate) fn definition(self) -> (&'static str, &'static str) {
        match self {
            Self::LinuxProcessRss => ("KiB", "proc.self.status.VmRSS"),
            Self::LinuxProcessPeakRss => ("KiB", "proc.self.status.VmHWM"),
            Self::LinuxMemoryAvailable => ("KiB", "proc.meminfo.MemAvailable"),
            Self::BatteryTemperature => ("0.1 degC", "BatteryManager.EXTRA_TEMPERATURE"),
            Self::BatteryVoltage => ("mV", "BatteryManager.EXTRA_VOLTAGE"),
            Self::BatteryCurrent => ("uA", "BatteryManager.BATTERY_PROPERTY_CURRENT_NOW"),
            Self::BatteryCharge => ("uAh", "BatteryManager.BATTERY_PROPERTY_CHARGE_COUNTER"),
            Self::BatteryEnergy => ("nWh", "BatteryManager.BATTERY_PROPERTY_ENERGY_COUNTER"),
            Self::BatteryCharging => ("boolean", "BatteryManager.isCharging"),
            Self::BatteryPlugged => ("boolean", "BatteryManager.EXTRA_PLUGGED"),
            Self::ThermalStatus => ("ordinal", "PowerManager.currentThermalStatus"),
            Self::ThermalHeadroom => ("ratio", "PowerManager.getThermalHeadroom"),
            Self::ProcessPss => ("KiB", "Debug.getMemoryInfo.totalPss"),
            Self::ProcessPeakRss => ("KiB", "proc.self.status.VmHWM"),
            Self::ProcessCpuTime => ("ms", "Process.getElapsedCpuTime"),
            Self::MemoryAvailable => ("bytes", "ActivityManager.MemoryInfo.availMem"),
        }
    }
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
struct Reading {
    observed_at_ns: u64,
    read_started_ns: u64,
    metric: HardwareMetric,
    unit: &'static str,
    source: &'static str,
    value: f64,
}

impl From<HardwareReading> for Reading {
    fn from(reading: HardwareReading) -> Self {
        let (unit, source) = reading.metric.definition();
        Self {
            observed_at_ns: reading.observed_at_ns,
            read_started_ns: reading.read_started_ns,
            metric: reading.metric,
            unit,
            source,
            value: reading.value,
        }
    }
}

#[derive(Serialize)]
#[serde(
    tag = "type",
    rename_all = "camelCase",
    rename_all_fields = "camelCase"
)]
enum Record {
    Header {
        format: &'static str,
        run_id: String,
        worker_id: String,
        worker_index: usize,
        #[serde(skip_serializing_if = "Option::is_none")]
        flow_sha256: Option<String>,
        #[serde(skip_serializing_if = "Option::is_none")]
        pack_sha256: Option<String>,
        resumed: bool,
        #[serde(skip_serializing_if = "Option::is_none")]
        boot_id: Option<String>,
        #[serde(flatten)]
        clocks: ClockSample,
        clock: &'static str,
        resolution_ns: u64,
        capture_started_ns: u64,
        nominal_poll_ns: u64,
        headroom_poll_ns: u64,
        poll_limit: u64,
        boundary_limit: u64,
        byte_limit: u64,
    },
    Boundary(Box<Boundary>),
    Poll {
        started_ns: u64,
        readings: Vec<Reading>,
    },
    Gap {
        timestamp_ns: u64,
        dropped_polls: u64,
        dropped_boundaries: u64,
    },
    End {
        #[serde(flatten)]
        clocks: ClockSample,
        capture_ended_ns: u64,
        dropped_polls: u64,
        dropped_boundaries: u64,
    },
}

// These clock pairs annotate observations only. Scheduling and recovery use
// their own clocks. Bracket the coarser wall-clock read so its precision is clear.
#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
struct ClockSample {
    wall_time_ms: u64,
    clock_sample_ns: u64,
    clock_uncertainty_ns: u64,
}

fn now() -> io::Result<u64> {
    hardware_timeline::boottime_ns().ok_or_else(|| io::Error::other("boot clock unavailable"))
}

impl ClockSample {
    fn take() -> io::Result<Self> {
        let start = now()?;
        let wall_time_ms = trollm_core::events::now_ms();
        let bracket = now()?.saturating_sub(start);
        Ok(Self {
            wall_time_ms,
            clock_sample_ns: start + bracket / 2,
            clock_uncertainty_ns: bracket.saturating_add(1_000_000),
        })
    }
}

fn boot_id(run: &str) -> Option<String> {
    // Some Android builds restrict access. Never join workers by wall time
    // or emit the device's raw boot identifier.
    let raw = fs::read_to_string("/proc/sys/kernel/random/boot_id").ok()?;
    let boot = uuid::Uuid::parse_str(raw.trim()).ok()?;
    Some(trollm_core::plan::hex_sha256(
        format!("{run}:{boot}").as_bytes(),
    ))
}

#[derive(Clone, Copy)]
struct Limits {
    polls: u64,
    boundaries: u64,
    poll_bytes: u64,
    boundary_bytes: u64,
}

impl Limits {
    fn for_budget(budget: DiagnosticArchiveBudget) -> Self {
        let (polls, boundaries, poll_parts, event_parts) = match budget {
            DiagnosticArchiveBudget::Compact => (3_600, 32_768, 1, 2),
            DiagnosticArchiveBudget::Extended => (24_000, 262_144, 10, 14),
        };
        // Reserve space for metadata even when both independent quotas fill.
        Self {
            polls,
            boundaries,
            poll_bytes: poll_parts * PART_BYTES,
            boundary_bytes: event_parts * PART_BYTES - METADATA_BYTES,
        }
    }
}

const METADATA_BYTES: u64 = 64 * 1024;

#[derive(Default)]
struct Loss {
    polls: u64,
    boundaries: u64,
    first_ns: Option<u64>,
}

impl Loss {
    fn add(&mut self, poll: bool, at: u64) {
        self.first_ns.get_or_insert(at);
        if poll {
            self.polls = self.polls.saturating_add(1);
        } else {
            self.boundaries = self.boundaries.saturating_add(1);
        }
    }
}

struct Writer {
    thread: JoinHandle<()>,
    sender: SyncSender<Record>,
    polls: u64,
    boundaries: u64,
    dropped: Loss,
    pending: Loss,
}

impl Writer {
    fn drop_record(&mut self, poll: bool, at: u64) {
        self.dropped.add(poll, at);
        self.pending.add(poll, at);
    }

    fn send_gap(&mut self) {
        if let Some(timestamp_ns) = self.pending.first_ns {
            let gap = Record::Gap {
                timestamp_ns,
                dropped_polls: self.pending.polls,
                dropped_boundaries: self.pending.boundaries,
            };
            if self.sender.try_send(gap).is_ok() {
                self.pending = Loss::default();
            }
        }
    }
}

pub(crate) struct Timeline {
    writer: Mutex<Option<Writer>>,
    limits: Limits,
}

impl Timeline {
    pub(crate) fn create(
        run_dir: &Path,
        run: &str,
        worker: &str,
        flow_sha256: &str,
        resumed: bool,
        budget: DiagnosticArchiveBudget,
        started: Option<u64>,
    ) -> io::Result<Self> {
        Self::create_worker(
            run_dir,
            run,
            worker,
            Some(flow_sha256),
            None,
            resumed,
            budget,
            started,
        )
    }

    #[cfg(any(feature = "llama", test))]
    pub(crate) fn create_frozen(
        dir: &Path,
        id: &str,
        pack_sha256: &str,
        started: Option<u64>,
    ) -> io::Result<Self> {
        Self::create_worker(
            dir,
            id,
            id,
            None,
            Some(pack_sha256),
            false,
            DiagnosticArchiveBudget::Compact,
            started,
        )
    }

    #[allow(clippy::too_many_arguments)]
    fn create_worker(
        run_dir: &Path,
        run: &str,
        worker: &str,
        flow_sha256: Option<&str>,
        pack_sha256: Option<&str>,
        resumed: bool,
        budget: DiagnosticArchiveBudget,
        started: Option<u64>,
    ) -> io::Result<Self> {
        let capture_started_ns =
            started.ok_or_else(|| io::Error::other("boot clock unavailable"))?;
        let resolution_ns = hardware_timeline::clock_resolution_ns()
            .ok_or_else(|| io::Error::other("boot clock unavailable"))?;
        let worker_index = worker_ids(run_dir)?.len();
        if worker_index >= WORKERS {
            return Err(io::Error::other("hardware timeline worker limit reached"));
        }
        let root = directory(run_dir);
        fs::create_dir_all(&root)?;
        let path = root.join(worker);
        let limits = Limits::for_budget(budget);
        let header = Record::Header {
            format: FORMAT,
            run_id: run.into(),
            worker_id: worker.into(),
            worker_index,
            flow_sha256: flow_sha256.map(str::to_owned),
            pack_sha256: pack_sha256.map(str::to_owned),
            resumed,
            boot_id: boot_id(run),
            clocks: ClockSample::take()?,
            clock: "boottime_ns",
            resolution_ns,
            capture_started_ns,
            nominal_poll_ns: 1_000_000_000,
            headroom_poll_ns: 10_000_000_000,
            poll_limit: limits.polls,
            boundary_limit: limits.boundaries,
            byte_limit: limits.poll_bytes + limits.boundary_bytes + METADATA_BYTES,
        };
        // An interrupted header write must not hide older, readable workers.
        let staging = root.join(format!(".{worker}.creating"));
        fs::create_dir(&staging)?;
        let mut files = Parts::open(staging.clone(), limits)?;
        files.write(&header)?;
        fs::rename(staging, &path)?;
        files.directory = path;
        let (sender, receiver) = mpsc::sync_channel(QUEUE);
        let thread = std::thread::Builder::new()
            .name("trollm-hardware-timeline".into())
            .spawn(move || files.drain(receiver))?;
        Ok(Self {
            limits,
            writer: Mutex::new(Some(Writer {
                thread,
                sender,
                polls: 0,
                boundaries: 0,
                dropped: Loss::default(),
                pending: Loss::default(),
            })),
        })
    }

    pub(crate) fn sink(self: &Arc<Self>) -> hardware_timeline::Sink {
        let timeline = self.clone();
        Arc::new(move |boundary| timeline.boundary(boundary))
    }

    pub(crate) fn wants_poll(&self) -> bool {
        let Ok(mut guard) = self.writer.lock() else {
            return false;
        };
        let Some(writer) = guard.as_mut() else {
            return false;
        };
        if writer.polls < self.limits.polls {
            return true;
        }
        if let Some(timestamp) = hardware_timeline::boottime_ns() {
            writer.drop_record(true, timestamp);
        }
        false
    }

    pub(crate) fn poll(&self, started_ns: u64, mut readings: Vec<HardwareReading>) {
        let Some(now) = hardware_timeline::boottime_ns() else {
            return;
        };
        readings.truncate(13);
        readings.retain(|r| {
            r.value.is_finite()
                && started_ns <= r.read_started_ns
                && r.read_started_ns <= r.observed_at_ns
                && r.observed_at_ns <= now
        });
        if started_ns <= now {
            self.offer(
                Record::Poll {
                    started_ns,
                    readings: readings.into_iter().map(Reading::from).collect(),
                },
                true,
                started_ns,
            );
        }
    }

    fn boundary(&self, boundary: Boundary) {
        let timestamp = boundary.timestamp_ns;
        self.offer(Record::Boundary(Box::new(boundary)), false, timestamp);
    }

    fn offer(&self, record: Record, poll: bool, timestamp: u64) {
        let Ok(mut guard) = self.writer.lock() else {
            return;
        };
        let Some(writer) = guard.as_mut() else { return };
        let capped = if poll {
            writer.polls >= self.limits.polls
        } else {
            writer.boundaries >= self.limits.boundaries
        };
        if !capped {
            writer.send_gap();
        }
        if capped || writer.sender.try_send(record).is_err() {
            writer.drop_record(poll, timestamp);
        } else if poll {
            writer.polls += 1;
        } else {
            writer.boundaries += 1;
        }
    }

    pub(crate) fn close(&self, complete: bool) {
        let Some(mut writer) = self.writer.lock().ok().and_then(|mut writer| writer.take()) else {
            return;
        };
        if complete {
            writer.send_gap();
            if let (Ok(clocks), Ok(capture_ended_ns)) = (ClockSample::take(), now()) {
                let _ = writer.sender.send(Record::End {
                    clocks,
                    capture_ended_ns,
                    dropped_polls: writer.dropped.polls,
                    dropped_boundaries: writer.dropped.boundaries,
                });
            }
        }
        drop(writer.sender);
        let _ = writer.thread.join();
    }
}

// Only the writer thread serializes observations or rotates parts. Never
// split a logical row across files, and leave a damaged final row unfinished.
struct Parts {
    directory: PathBuf,
    file: File,
    index: usize,
    used: u64,
    remaining: Limits,
    metadata: u64,
    dropped: Loss,
}

fn create_part(dir: &Path, index: usize) -> io::Result<File> {
    OpenOptions::new()
        .write(true)
        .create_new(true)
        .open(dir.join(format!("{index:03}.jsonl")))
}

impl Parts {
    fn open(directory: PathBuf, limits: Limits) -> io::Result<Self> {
        Ok(Self {
            file: create_part(&directory, 0)?,
            directory,
            index: 0,
            used: 0,
            remaining: limits,
            metadata: METADATA_BYTES,
            dropped: Loss::default(),
        })
    }

    fn drain(mut self, receiver: Receiver<Record>) {
        for mut record in receiver {
            if let Record::End {
                dropped_polls,
                dropped_boundaries,
                ..
            } = &mut record
            {
                *dropped_polls += self.dropped.polls;
                *dropped_boundaries += self.dropped.boundaries;
            }
            if self.write(&record).is_err() {
                break;
            }
        }
    }

    fn write(&mut self, record: &Record) -> io::Result<()> {
        let mut row = serde_json::to_vec(record)?;
        row.push(b'\n');
        let n = row.len() as u64;
        let (remaining, timestamp, poll) = match record {
            Record::Poll { started_ns, .. } => (&mut self.remaining.poll_bytes, *started_ns, true),
            Record::Boundary(b) => (&mut self.remaining.boundary_bytes, b.timestamp_ns, false),
            Record::Gap { .. } if self.metadata < n + RECORD_BYTES as u64 => return Ok(()),
            _ => (&mut self.metadata, 0, false),
        };
        if row.len() > RECORD_BYTES || *remaining < n {
            let first_loss = if poll {
                self.dropped.polls == 0
            } else {
                self.dropped.boundaries == 0
            };
            self.dropped.add(poll, timestamp);
            if first_loss {
                self.write(&Record::Gap {
                    timestamp_ns: timestamp,
                    dropped_polls: u64::from(poll),
                    dropped_boundaries: u64::from(!poll),
                })?;
            }
            return Ok(());
        }
        *remaining -= n;
        if self.used + n > PART_BYTES {
            self.index += 1;
            self.file = create_part(&self.directory, self.index)?;
            self.used = 0;
        }
        self.file.write_all(&row)?;
        self.used += n;
        Ok(())
    }
}

fn directory(run_dir: &Path) -> PathBuf {
    run_dir.join("hardware-timeline")
}

fn worker_name(path: &Path) -> Option<String> {
    let name = path.file_name()?.to_str()?;
    let id = name.strip_suffix(".jsonl").unwrap_or(name);
    uuid::Uuid::parse_str(id)
        .ok()
        .filter(|u| u.to_string() == id)
        .map(|_| id.to_owned())
}

pub(crate) fn worker_ids(run_dir: &Path) -> io::Result<Vec<String>> {
    let root = directory(run_dir);
    match fs::symlink_metadata(&root) {
        Ok(meta) if meta.is_dir() => {}
        Ok(_) => return Err(io::Error::other("hardware timeline directory unavailable")),
        Err(e) if e.kind() == io::ErrorKind::NotFound => return Ok(Vec::new()),
        Err(e) => return Err(e),
    }
    let mut workers = Vec::new();
    for entry in fs::read_dir(root)? {
        let entry = entry?;
        let ty = entry.file_type()?;
        if let Some(id) = worker_name(&entry.path()) {
            if !ty.is_dir() && !ty.is_file() {
                return Err(io::Error::other("invalid timeline entry"));
            }
            if workers.len() == WORKERS || workers.contains(&id) {
                return Err(io::Error::other("invalid hardware timeline worker set"));
            }
            workers.push(id);
        }
    }
    workers.sort();
    Ok(workers)
}

// Linux can supply process counters independently of Android's service.
// Take a sample as soon as the worker starts, even for sub-second flows.
#[cfg(target_os = "linux")]
pub(crate) struct LinuxSampler {
    stop: mpsc::Sender<()>,
    thread: Option<JoinHandle<()>>,
}

#[cfg(target_os = "linux")]
impl LinuxSampler {
    pub(crate) fn start(timeline: Arc<Timeline>) -> Option<Self> {
        use std::time::Duration;
        let (stop, receiver) = mpsc::channel();
        let thread = std::thread::Builder::new()
            .name("trollm-proc-sampling".into())
            .spawn(move || loop {
                if timeline.wants_poll() {
                    let Ok(started) = now() else { break };
                    let mut readings = Vec::new();
                    read_linux_memory(
                        "/proc/self/status",
                        &[
                            ("VmRSS:", HardwareMetric::LinuxProcessRss),
                            ("VmHWM:", HardwareMetric::LinuxProcessPeakRss),
                        ],
                        &mut readings,
                    );
                    read_linux_memory(
                        "/proc/meminfo",
                        &[("MemAvailable:", HardwareMetric::LinuxMemoryAvailable)],
                        &mut readings,
                    );
                    timeline.poll(started, readings);
                }
                if !matches!(
                    receiver.recv_timeout(Duration::from_secs(1)),
                    Err(mpsc::RecvTimeoutError::Timeout)
                ) {
                    break;
                }
            })
            .ok()?;
        Some(Self {
            stop,
            thread: Some(thread),
        })
    }
}

#[cfg(target_os = "linux")]
impl Drop for LinuxSampler {
    fn drop(&mut self) {
        let _ = self.stop.send(());
        if let Some(thread) = self.thread.take() {
            let _ = thread.join();
        }
    }
}

#[cfg(target_os = "linux")]
fn read_linux_memory(
    path: &str,
    fields: &[(&str, HardwareMetric)],
    readings: &mut Vec<HardwareReading>,
) {
    let Ok(read_started_ns) = now() else { return };
    let Ok(body) = fs::read_to_string(path) else {
        return;
    };
    let Ok(observed_at_ns) = now() else { return };
    for (name, metric) in fields {
        let value = body
            .lines()
            .find_map(|line| line.strip_prefix(name))
            .and_then(|raw| raw.trim().strip_suffix(" kB"))
            .and_then(|number| number.parse::<u64>().ok());
        if let Some(value) = value {
            readings.push(HardwareReading {
                read_started_ns,
                observed_at_ns,
                metric: *metric,
                value: value as f64,
            });
        }
    }
}

pub(crate) struct WorkerSource {
    pub(crate) run_id: String,
    pub(crate) worker_id: String,
    pub(crate) lines: Box<dyn Iterator<Item = io::Result<String>> + Send>,
}

#[cfg(test)]
impl WorkerSource {
    pub(crate) fn fixture(run_id: &str, worker_id: &str, lines: Vec<String>) -> Self {
        Self {
            run_id: run_id.into(),
            worker_id: worker_id.into(),
            lines: Box::new(lines.into_iter().map(Ok)),
        }
    }
}

struct WorkerFiles {
    source: WorkerSource,
    index: u64,
    bytes: u64,
    footer: Option<Value>,
}

// A hard kill can leave a partial final row. Never manufacture an end marker.
fn rows(file: File, last: bool) -> impl Iterator<Item = io::Result<String>> {
    let mut reader = BufReader::new(file);
    std::iter::from_fn(move || {
        let mut row = Vec::new();
        match reader
            .by_ref()
            .take(RECORD_BYTES as u64 + 1)
            .read_until(b'\n', &mut row)
        {
            Ok(0) => None,
            Ok(n) if n > RECORD_BYTES => Some(Err(io::Error::other("oversized trace row"))),
            Ok(_) if row.last() == Some(&b'\n') => {
                row.pop();
                Some(String::from_utf8(row).map_err(io::Error::other))
            }
            Ok(_) if last => None,
            Ok(_) => Some(Err(io::Error::other("interrupted trace segment"))),
            Err(error) => Some(Err(error)),
        }
    })
}

fn open_file(path: &Path, max: u64) -> io::Result<File> {
    let meta = fs::symlink_metadata(path)?;
    if !meta.is_file() || meta.len() > max {
        return Err(io::Error::other("invalid hardware timeline file"));
    }
    File::open(path)
}

fn read_worker(run_dir: &Path, worker: &str) -> io::Result<WorkerFiles> {
    // Caller selected an existing, canonical UUID from worker_ids.
    let run = run_dir
        .file_name()
        .and_then(|s| s.to_str())
        .ok_or_else(|| io::Error::other("invalid run"))?;
    let root = directory(run_dir);
    let dir = root.join(worker);
    let mut files = Vec::new();
    match fs::symlink_metadata(&dir) {
        Ok(meta) if meta.is_dir() => {
            let n = fs::read_dir(&dir)?.take(MAX_PARTS + 1).count();
            if !(1..=MAX_PARTS).contains(&n) {
                return Err(io::Error::other("missing or oversized timeline"));
            }
            for i in 0..n {
                files.push(open_file(&dir.join(format!("{i:03}.jsonl")), PART_BYTES)?);
            }
        }
        Err(e) if e.kind() == io::ErrorKind::NotFound => {
            files.push(open_file(
                &root.join(format!("{worker}.jsonl")),
                FILE_BYTES,
            )?);
        }
        _ => return Err(io::Error::other("invalid timeline directory")),
    }
    let bytes = files
        .iter()
        .try_fold(0, |total, file| file.metadata().map(|m| total + m.len()))?;
    let mut first = Vec::new();
    BufReader::new(&files[0])
        .take(RECORD_BYTES as u64)
        .read_until(b'\n', &mut first)?;
    let header: Value = serde_json::from_slice(&first)?;
    if first.last() != Some(&b'\n')
        || header["type"] != "header"
        || header["workerId"] != worker
        || header["runId"] != run
        || !matches!(
            header["format"].as_str(),
            Some(FORMAT | "trollm.hardware-timeline.v1")
        )
    {
        return Err(io::Error::other("invalid timeline identity"));
    }
    files[0].rewind()?;
    let last = files.last_mut().unwrap();
    let length = last.metadata()?.len();
    last.seek(SeekFrom::Start(length.saturating_sub(RECORD_BYTES as u64)))?;
    let mut tail = Vec::new();
    last.take(RECORD_BYTES as u64).read_to_end(&mut tail)?;
    last.rewind()?;
    let footer = tail
        .strip_suffix(b"\n")
        .and_then(|data| data.rsplit(|b| *b == b'\n').next())
        .and_then(|line| serde_json::from_slice::<Value>(line).ok())
        .filter(|v| {
            v["type"] == "end"
                && v["captureEndedNs"].is_u64()
                && v["droppedPolls"].is_u64()
                && v["droppedBoundaries"].is_u64()
        });
    let count = files.len();
    let lines = files
        .into_iter()
        .enumerate()
        .flat_map(move |(i, f)| rows(f, i + 1 == count));
    Ok(WorkerFiles {
        source: WorkerSource {
            run_id: run.into(),
            worker_id: worker.into(),
            lines: Box::new(lines),
        },
        index: header["workerIndex"]
            .as_u64()
            .map_or(0, |i| i.saturating_add(1)),
        bytes,
        footer,
    })
}

pub(crate) fn source(run_dir: &Path, worker: &str) -> io::Result<WorkerSource> {
    if !worker_ids(run_dir)?.iter().any(|id| id == worker) {
        return Err(io::Error::new(
            io::ErrorKind::NotFound,
            "hardware timeline unavailable",
        ));
    }
    Ok(read_worker(run_dir, worker)?.source)
}

pub(crate) fn read(run_dir: &Path, worker: &str) -> io::Result<Vec<u8>> {
    let mut bytes = Vec::new();
    for line in source(run_dir, worker)?.lines {
        let row = line?;
        if bytes.len() + row.len() + 1 > FILE_BYTES as usize {
            return Err(io::Error::other("use streaming timeline export"));
        }
        bytes.extend_from_slice(row.as_bytes());
        bytes.push(b'\n');
    }
    Ok(bytes)
}

pub(crate) fn workers(run_dir: &Path) -> io::Result<Vec<WorkerSource>> {
    let mut sources: Vec<_> = worker_ids(run_dir)?
        .iter()
        .map(|id| read_worker(run_dir, id))
        .collect::<io::Result<_>>()?;
    sources.sort_by_key(|s| s.index);
    if sources.is_empty() {
        return Err(io::Error::other("no trace has been recorded"));
    }
    Ok(sources.into_iter().map(|w| w.source).collect())
}

#[derive(Default, Serialize)]
#[serde(rename_all = "camelCase")]
pub(crate) struct Info {
    workers: usize,
    bytes: u64,
    dropped_polls: u64,
    dropped_boundaries: u64,
    incomplete_workers: usize,
    active: bool,
    unavailable: bool,
}

pub(crate) fn info(run_dir: &Path, active: bool) -> io::Result<String> {
    let ids = worker_ids(run_dir)?;
    let mut info = Info {
        workers: ids.len(),
        active,
        unavailable: run_dir.join("trace-unavailable").is_file(),
        ..Info::default()
    };
    if !active {
        for id in ids {
            let worker = read_worker(run_dir, &id)?;
            info.bytes += worker.bytes;
            let Some(footer) = worker.footer else {
                info.incomplete_workers += 1;
                continue;
            };
            let polls = footer["droppedPolls"].as_u64().unwrap();
            let events = footer["droppedBoundaries"].as_u64().unwrap();
            info.dropped_polls = info.dropped_polls.saturating_add(polls);
            info.dropped_boundaries = info.dropped_boundaries.saturating_add(events);
            if polls != 0 || events != 0 {
                info.incomplete_workers += 1;
            }
        }
    }
    Ok(serde_json::to_string(&info)?)
}

pub(crate) fn delete(run_dir: &Path) -> io::Result<()> {
    for name in ["desktop-perfetto", "trace-unavailable"] {
        match fs::remove_file(run_dir.join(name)) {
            Err(e) if e.kind() != io::ErrorKind::NotFound => return Err(e),
            _ => {}
        }
    }
    match fs::remove_dir_all(directory(run_dir)) {
        Err(e) if e.kind() == io::ErrorKind::NotFound => Ok(()),
        result => result,
    }
}

#[cfg(all(test, target_os = "linux"))]
mod tests {
    use super::*;
    use serde_json::Value;

    fn create(directory: &Path, run: &str, worker: &str) -> io::Result<Timeline> {
        Timeline::create(
            directory,
            run,
            worker,
            &"a".repeat(64),
            false,
            DiagnosticArchiveBudget::Compact,
            hardware_timeline::boottime_ns(),
        )
    }

    #[test]
    fn capped_worker_keeps_footer_and_restart_has_distinct_clock_segment() {
        let run = uuid::Uuid::new_v4().to_string();
        let directory = std::env::temp_dir().join(&run);
        fs::create_dir(&directory).unwrap();
        let worker = uuid::Uuid::new_v4().to_string();
        let capture = create(&directory, &run, &worker).unwrap();
        {
            let mut guard = capture.writer.lock().unwrap();
            let writer = guard.as_mut().unwrap();
            writer.polls = capture.limits.polls - 1;
            writer.boundaries = capture.limits.boundaries;
        }

        let start = hardware_timeline::boottime_ns().unwrap();
        assert!(capture.wants_poll());
        capture.poll(
            start,
            vec![
                HardwareReading {
                    observed_at_ns: start,
                    read_started_ns: start,
                    metric: HardwareMetric::ThermalStatus,
                    value: 0.0,
                },
                HardwareReading {
                    observed_at_ns: start - 1,
                    read_started_ns: start - 1,
                    metric: HardwareMetric::BatteryTemperature,
                    value: 278.0,
                },
            ],
        );
        assert!(!capture.wants_poll());
        capture.boundary(Boundary {
            timestamp_ns: start,
            kind: hardware_timeline::Kind::Node,
            edge: "start",
            identity: Default::default(),
            details: Default::default(),
        });
        capture.close(true);

        let read_records = |worker: &str| -> Vec<Value> {
            String::from_utf8(read(&directory, worker).unwrap())
                .unwrap()
                .lines()
                .map(|line| serde_json::from_str(line).unwrap())
                .collect()
        };
        let first = read_records(&worker);
        assert_eq!(first.len(), 4);
        assert_eq!(first[1]["readings"].as_array().unwrap().len(), 1);
        assert_eq!(first[3]["droppedPolls"], 1);
        assert_eq!(first[3]["droppedBoundaries"], 1);
        let resumed = uuid::Uuid::new_v4().to_string();
        create(&directory, &run, &resumed).unwrap().close(false);
        fs::OpenOptions::new()
            .append(true)
            .open(
                directory
                    .join("hardware-timeline")
                    .join(&resumed)
                    .join("000.jsonl"),
            )
            .unwrap()
            .write_all(b"{\"type\":")
            .unwrap();
        let second = read_records(&resumed);
        assert_eq!(second.len(), 1);
        assert_eq!(second[0]["runId"], first[0]["runId"]);
        assert_eq!(second[0]["workerId"], resumed);
        assert_ne!(second[0]["workerId"], first[0]["workerId"]);
        fs::remove_dir_all(directory).unwrap();
    }
    #[test]
    fn sensor_exhaustion_preserves_execution_and_segmented_export() {
        let run = uuid::Uuid::new_v4().to_string();
        let dir = std::env::temp_dir().join(&run);
        let worker = uuid::Uuid::new_v4().to_string();
        let capture = create(&dir, &run, &worker).unwrap();
        let started = now().unwrap();
        capture.close(false);
        let parts = directory(&dir).join(&worker);
        let mut limits = Limits::for_budget(DiagnosticArchiveBudget::Extended);
        limits.poll_bytes = 0;
        let file = OpenOptions::new()
            .append(true)
            .open(parts.join("000.jsonl"))
            .unwrap();
        let mut writer = Parts {
            directory: parts.clone(),
            file,
            index: 0,
            used: PART_BYTES,
            remaining: limits,
            metadata: METADATA_BYTES,
            dropped: Loss::default(),
        };
        // Force rotation at a row boundary. Storage limits on sensor polls
        // must not consume the execution or footer quota.
        writer
            .write(&Record::Poll {
                started_ns: started,
                readings: Vec::new(),
            })
            .unwrap();
        assert_eq!(writer.dropped.polls, 1);
        let (end, ended) = mpsc::channel();
        let send = end.clone();
        let sink: hardware_timeline::Sink =
            Arc::new(move |b| send.send(Record::Boundary(Box::new(b))).unwrap());
        hardware_timeline::instant(
            &sink,
            "control",
            "Resume requested",
            Default::default(),
            Default::default(),
        );
        drop(sink);
        end.send(Record::End {
            clocks: ClockSample::take().unwrap(),
            capture_ended_ns: now().unwrap(),
            dropped_polls: 0,
            dropped_boundaries: 0,
        })
        .unwrap();
        drop(end);
        writer.drain(ended);
        assert!(parts.join("001.jsonl").is_file());
        let coverage: Value = serde_json::from_str(&info(&dir, false).unwrap()).unwrap();
        assert_eq!(coverage["incompleteWorkers"], 1);
        assert_eq!(coverage["droppedPolls"], 1);
        let mut trace = Vec::new();
        crate::perfetto::export(workers(&dir).unwrap(), &mut trace).unwrap();
        let trace = String::from_utf8_lossy(&trace);
        assert!(trace.contains("Capture loss"));
        assert!(trace.contains("Resume requested"));
        assert!(trace.contains("Incomplete coverage"));
        fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn previous_single_file_still_exports_with_a_new_worker() {
        let run = uuid::Uuid::new_v4().to_string();
        let dir = std::env::temp_dir().join(&run);
        let legacy = uuid::Uuid::new_v4().to_string();
        fs::create_dir_all(directory(&dir)).unwrap();
        let header = serde_json::json!({"type":"header", "format":"trollm.hardware-timeline.v1",
            "workerId":legacy, "runId":run, "clock":"boottime_ns", "captureStartedNs":100});
        let original = format!("{header}\n");
        fs::write(directory(&dir).join(format!("{legacy}.jsonl")), &original).unwrap();
        let resumed = uuid::Uuid::new_v4().to_string();
        create(&dir, &run, &resumed).unwrap().close(true);
        let mut trace = Vec::new();
        crate::perfetto::export(workers(&dir).unwrap(), &mut trace).unwrap();
        let text = String::from_utf8_lossy(&trace);
        assert!(text.contains("Interrupted capture"));
        assert!(text.contains("Separate boot clock"));
        assert_eq!(read(&dir, &legacy).unwrap(), original.as_bytes());
        assert!(read(&dir, "../").is_err());
        fs::remove_dir_all(dir).unwrap();
    }
}
