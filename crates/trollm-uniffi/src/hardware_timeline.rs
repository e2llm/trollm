//! Worker-owned, bounded timeline storage independent of journal and checkpoints.

use serde::Serialize;
use std::fs::{self, File, OpenOptions};
use std::io::{self, Read, Write};
use std::path::{Path, PathBuf};
use std::sync::{
    mpsc::{self, Receiver, SyncSender},
    Mutex,
};
use std::thread::JoinHandle;
use trollm_core::hardware_timeline::{self, Boundary};

const FORMAT: &str = "trollm.hardware-timeline.v1";
const RECORD_BYTES: usize = 4096;
const FILE_BYTES: u64 = 6 * 1024 * 1024;
const POLLS: u64 = 3600;
const BOUNDARIES: u64 = 8192;
const WORKERS: usize = 8;
const QUEUE: usize = 128;

#[derive(uniffi::Record)]
pub struct HardwareReading {
    pub observed_at_ns: u64,
    pub read_started_ns: u64,
    pub metric: HardwareMetric,
    pub value: f64,
}

#[derive(Clone, Copy, uniffi::Enum, Serialize)]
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
}

impl HardwareMetric {
    fn definition(self) -> (&'static str, &'static str) {
        match self {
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
    End {
        capture_ended_ns: u64,
        dropped_polls: u64,
        dropped_boundaries: u64,
    },
}

struct Writer {
    thread: JoinHandle<()>,
    sender: SyncSender<Record>,
    polls: u64,
    boundaries: u64,
    dropped_polls: u64,
    dropped_boundaries: u64,
}

pub(crate) struct Timeline {
    writer: Mutex<Option<Writer>>,
}

impl Timeline {
    pub(crate) fn create(run_dir: &Path, run: &str, worker: &str) -> io::Result<Self> {
        let resolution_ns = hardware_timeline::clock_resolution_ns()
            .ok_or_else(|| io::Error::other("boot clock unavailable"))?;
        let capture_started_ns = hardware_timeline::boottime_ns()
            .ok_or_else(|| io::Error::other("boot clock unavailable"))?;
        let path = directory(run_dir);
        match fs::create_dir(&path) {
            Ok(()) => {}
            Err(e) if e.kind() == io::ErrorKind::AlreadyExists => {}
            Err(e) => return Err(e),
        }
        if !fs::symlink_metadata(&path)?.is_dir() || worker_ids(run_dir)?.len() >= WORKERS {
            return Err(io::Error::other("hardware timeline storage unavailable"));
        }
        let mut file = OpenOptions::new()
            .write(true)
            .create_new(true)
            .open(path.join(format!("{worker}.jsonl")))?;
        let header = Record::Header {
            format: FORMAT,
            run_id: run.into(),
            worker_id: worker.into(),
            clock: "boottime_ns",
            resolution_ns,
            capture_started_ns,
            nominal_poll_ns: 1_000_000_000,
            headroom_poll_ns: 10_000_000_000,
            poll_limit: POLLS,
            boundary_limit: BOUNDARIES,
            byte_limit: FILE_BYTES,
        };
        let mut bytes = 0;
        write_record(&mut file, &header, &mut bytes, FILE_BYTES)?;
        let (sender, receiver) = mpsc::sync_channel(QUEUE);
        let thread = std::thread::Builder::new()
            .name("trollm-hardware-timeline".into())
            .spawn(move || write_pending(&mut file, receiver, bytes))?;
        Ok(Self {
            writer: Mutex::new(Some(Writer {
                thread,
                sender,
                polls: 0,
                boundaries: 0,
                dropped_polls: 0,
                dropped_boundaries: 0,
            })),
        })
    }

    pub(crate) fn wants_poll(&self) -> bool {
        let Some(mut guard) = self.writer.lock().ok() else {
            return false;
        };
        let Some(writer) = guard.as_mut() else {
            return false;
        };
        if writer.polls < POLLS {
            return true;
        }
        writer.dropped_polls = writer.dropped_polls.saturating_add(1);
        false
    }

    pub(crate) fn poll(&self, started_ns: u64, mut readings: Vec<HardwareReading>) {
        // The fixed Android allowlist has one reading for each of at most 13
        // metrics per poll. Unknown, invalid or out-of-bracket readings vanish.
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
            );
        }
    }

    pub(crate) fn boundary(&self, boundary: Boundary) {
        self.offer(Record::Boundary(Box::new(boundary)), false);
    }

    fn offer(&self, record: Record, poll: bool) {
        let Some(mut guard) = self.writer.lock().ok() else {
            return;
        };
        let Some(writer) = guard.as_mut() else { return };
        let (count, dropped, limit) = if poll {
            (&mut writer.polls, &mut writer.dropped_polls, POLLS)
        } else {
            (
                &mut writer.boundaries,
                &mut writer.dropped_boundaries,
                BOUNDARIES,
            )
        };
        if *count == limit || writer.sender.try_send(record).is_err() {
            *dropped = dropped.saturating_add(1);
        } else {
            *count += 1;
        }
    }

    /// The worker calls this after execution and preparers return, before it
    /// publishes inactivity. No persistent writer is consulted by recovery.
    pub(crate) fn close(&self, complete: bool) {
        let Some(writer) = self.writer.lock().ok().and_then(|mut writer| writer.take()) else {
            return;
        };
        if let Some(capture_ended_ns) = hardware_timeline::boottime_ns().filter(|_| complete) {
            let _ = writer.sender.send(Record::End {
                capture_ended_ns,
                dropped_polls: writer.dropped_polls,
                dropped_boundaries: writer.dropped_boundaries,
            });
        }
        drop(writer.sender);
        let _ = writer.thread.join();
    }
}

fn write_pending(file: &mut File, receiver: Receiver<Record>, mut bytes: u64) {
    let mut discarded_polls = 0u64;
    let mut discarded_boundaries = 0u64;
    for mut record in receiver {
        let limit = match &mut record {
            Record::End {
                dropped_polls,
                dropped_boundaries,
                ..
            } => {
                *dropped_polls = dropped_polls.saturating_add(discarded_polls);
                *dropped_boundaries = dropped_boundaries.saturating_add(discarded_boundaries);
                FILE_BYTES
            }
            _ => FILE_BYTES - RECORD_BYTES as u64,
        };
        match write_record(file, &record, &mut bytes, limit) {
            Ok(true) => {}
            Ok(false) => match record {
                Record::Poll { .. } => discarded_polls += 1,
                Record::Boundary(_) => discarded_boundaries += 1,
                _ => {}
            },
            // A write may have left a partial last line. Never append to that tail.
            Err(_) => break,
        }
    }
}

fn write_record(file: &mut File, record: &Record, bytes: &mut u64, limit: u64) -> io::Result<bool> {
    let mut row = serde_json::to_vec(record)?;
    if row.len() >= RECORD_BYTES || *bytes + row.len() as u64 + 1 > limit {
        return Ok(false);
    }
    row.push(b'\n');
    file.write_all(&row)?;
    *bytes += row.len() as u64;
    Ok(true)
}

fn directory(run_dir: &Path) -> PathBuf {
    run_dir.join("hardware-timeline")
}

pub(crate) fn worker_ids(run_dir: &Path) -> io::Result<Vec<String>> {
    let directory = directory(run_dir);
    match fs::symlink_metadata(&directory) {
        Ok(meta) if meta.is_dir() => {}
        Ok(_) => return Err(io::Error::other("hardware timeline directory unavailable")),
        Err(e) if e.kind() == io::ErrorKind::NotFound => return Ok(Vec::new()),
        Err(e) => return Err(e),
    }
    let mut workers = Vec::new();
    for entry in fs::read_dir(directory)?.take(WORKERS + 1) {
        let entry = entry?;
        if let Some(worker) = entry
            .file_name()
            .to_str()
            .and_then(|name| name.strip_suffix(".jsonl"))
            .filter(|worker| uuid::Uuid::parse_str(worker).is_ok())
            .filter(|_| entry.file_type().is_ok_and(|kind| kind.is_file()))
        {
            workers.push(worker.to_owned());
        }
    }
    workers.sort();
    Ok(workers)
}

pub(crate) fn read(run_dir: &Path, worker: &str) -> io::Result<Vec<u8>> {
    if !worker_ids(run_dir)?.iter().any(|id| id == worker) {
        return Err(io::Error::new(
            io::ErrorKind::NotFound,
            "hardware timeline unavailable",
        ));
    }
    let mut bytes = Vec::new();
    File::open(directory(run_dir).join(format!("{worker}.jsonl")))?
        .take(FILE_BYTES + 1)
        .read_to_end(&mut bytes)?;
    if bytes.len() as u64 > FILE_BYTES {
        return Err(io::Error::other("hardware timeline exceeds byte limit"));
    }
    // A hard kill may leave a truncated physical row. Retain only complete
    // records and the absence of a footer, which marks incomplete coverage.
    bytes.truncate(bytes.iter().rposition(|b| *b == b'\n').map_or(0, |i| i + 1));
    if bytes.is_empty() {
        return Err(io::Error::other("hardware timeline header unavailable"));
    }
    Ok(bytes)
}

pub(crate) fn delete(run_dir: &Path) -> io::Result<()> {
    match fs::remove_dir_all(directory(run_dir)) {
        Err(e) if e.kind() == io::ErrorKind::NotFound => Ok(()),
        result => result,
    }
}

#[cfg(all(test, target_os = "linux"))]
mod tests {
    use super::*;
    use serde_json::Value;

    #[test]
    fn capped_worker_keeps_footer_and_restart_has_distinct_clock_segment() {
        let run = uuid::Uuid::new_v4().to_string();
        let directory = std::env::temp_dir().join(format!("trollm-hardware-{run}"));
        fs::create_dir(&directory).unwrap();
        let worker = uuid::Uuid::new_v4().to_string();
        let capture = Timeline::create(&directory, &run, &worker).unwrap();
        {
            let mut guard = capture.writer.lock().unwrap();
            let writer = guard.as_mut().unwrap();
            writer.polls = POLLS - 1;
            writer.boundaries = BOUNDARIES;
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
        assert_eq!(first.len(), 3);
        assert_eq!(first[1]["readings"].as_array().unwrap().len(), 1);
        assert_eq!(first[2]["droppedPolls"], 1);
        assert_eq!(first[2]["droppedBoundaries"], 1);
        let resumed = uuid::Uuid::new_v4().to_string();
        Timeline::create(&directory, &run, &resumed)
            .unwrap()
            .close(false);
        fs::OpenOptions::new()
            .append(true)
            .open(
                directory
                    .join("hardware-timeline")
                    .join(format!("{resumed}.jsonl")),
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
}
