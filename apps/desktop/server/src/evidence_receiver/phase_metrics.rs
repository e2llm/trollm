//! Admission contract for the operator-supplied numeric host projection.
use std::collections::BTreeSet;

use serde::Deserialize;

use super::digest_name;
use super::wire::{nullable, Object};

pub(super) const FORMAT: &str = "trollm.android-phase-metrics.v1";
const MAX_BYTES: usize = 1024 * 1024;
const MAX_RECEIPTS: usize = 128;
const PHASE_KINDS: usize = 6;
const MAX_RAIL_TRACKS: usize = 257;
const MAX_RAIL_ROWS: usize = 1024;
const MAX_METRIC: u64 = (1 << 53) - 1;

#[derive(Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct Envelope {
    format: String,
    trace_sha256: String,
    checkpoint_sha256: String,
    analysis_sha256: String,
    selection: Object<Selection>,
    coverage: Object<Coverage>,
    phases: Vec<Object<Phase>>,
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct Selection {
    #[serde(deserialize_with = "nullable")]
    receipt_seq: Option<u64>,
    #[serde(deserialize_with = "nullable")]
    phase: Option<String>,
    cpu_scheduling: bool,
    rail_energy: bool,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Coverage {
    matched: usize,
    absent: usize,
    ambiguous: usize,
    unfinished: usize,
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct Phase {
    seq: u64,
    phase: String,
    duration_ns: u64,
    #[serde(deserialize_with = "nullable")]
    cpu_scheduling: Option<Object<CpuScheduling>>,
    #[serde(deserialize_with = "nullable")]
    rail_energy: Option<Object<RailEnergy>>,
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct CpuScheduling {
    marker_thread: Object<CpuMeasurement>,
    known_process_threads: Object<CpuMeasurement>,
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct CpuMeasurement {
    status: String,
    #[serde(deserialize_with = "nullable")]
    observed_running_ns: Option<u64>,
    #[serde(deserialize_with = "nullable")]
    overlap_slice_count: Option<u64>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct RailEnergy {
    status: String,
    rails: Vec<Object<RailMeasurement>>,
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct RailMeasurement {
    track_id: u32,
    status: String,
    sample_count: u64,
    #[serde(deserialize_with = "nullable")]
    covered_ns: Option<u64>,
    #[serde(deserialize_with = "nullable")]
    energy_delta_uj: Option<u64>,
}

fn phase_name(phase: &str) -> bool {
    matches!(
        phase,
        "verify" | "load" | "prepare" | "prefill" | "decode" | "call"
    )
}

fn positive_metric(value: u64) -> bool {
    (1..=MAX_METRIC).contains(&value)
}

impl CpuMeasurement {
    fn valid(&self, elapsed: u64, process: bool) -> bool {
        match self.status.as_str() {
            "observed" => {
                elapsed > 0
                    && self
                        .observed_running_ns
                        .zip(self.overlap_slice_count)
                        .is_some_and(|(ns, count)| ns <= MAX_METRIC && (1..=ns).contains(&count))
            }
            status => {
                let known = match status {
                    "unsupported_trace_format" => true,
                    "empty_window" => elapsed == 0,
                    "trace_loss_reported" | "inconsistent_intervals" | "no_closed_overlap" => {
                        elapsed > 0
                    }
                    "process_unavailable" => process && elapsed > 0,
                    _ => false,
                };
                known && self.observed_running_ns.is_none() && self.overlap_slice_count.is_none()
            }
        }
    }
}

impl CpuScheduling {
    fn valid(&self, elapsed: u64) -> bool {
        let marker = &self.marker_thread.0;
        let process = &self.known_process_threads.0;
        let shared_status = |status| {
            matches!(
                status,
                "unsupported_trace_format" | "empty_window" | "trace_loss_reported"
            )
        };
        let consistent_scopes = match (marker.status.as_str(), process.status.as_str()) {
            (marker, process) if shared_status(marker) || shared_status(process) => {
                marker == process
            }
            ("observed", "no_closed_overlap") => false,
            ("inconsistent_intervals", process) => {
                matches!(process, "inconsistent_intervals" | "process_unavailable")
            }
            _ => true,
        };
        marker.valid(elapsed, false)
            && process.valid(elapsed, true)
            && consistent_scopes
            && marker.observed_running_ns.is_none_or(|ns| ns <= elapsed)
            && marker
                .observed_running_ns
                .zip(process.observed_running_ns)
                .is_none_or(|(marker, process)| marker <= process)
            && marker
                .overlap_slice_count
                .zip(process.overlap_slice_count)
                .is_none_or(|(marker, process)| marker <= process)
    }
}

fn usable_rail_source(status: &str) -> bool {
    matches!(
        status,
        "observed"
            | "missing_energy"
            | "unsafe_precision"
            | "conflicting_samples"
            | "single_sample_time"
            | "counter_reset"
    )
}

impl RailMeasurement {
    fn valid(&self, elapsed: u64) -> bool {
        if !positive_metric(self.sample_count)
            || self
                .covered_ns
                .is_some_and(|ns| self.sample_count < 2 || !(1..=elapsed).contains(&ns))
        {
            return false;
        }
        if self.status == "observed" {
            return self.covered_ns.is_some()
                && self
                    .energy_delta_uj
                    .is_some_and(|energy| energy <= MAX_METRIC);
        }
        self.energy_delta_uj.is_none()
            && match self.status.as_str() {
                "single_sample_time" | "outside_rail_epoch" => self.covered_ns.is_none(),
                "counter_reset" => self.covered_ns.is_some(),
                "conflicting_samples" => {
                    self.sample_count >= if self.covered_ns.is_some() { 3 } else { 2 }
                }
                "missing_energy" | "unsafe_precision" | "trace_loss_reported" => true,
                _ => false,
            }
    }
}

impl RailEnergy {
    fn valid(&self, elapsed: u64) -> bool {
        let mut tracks = BTreeSet::new();
        let rows = || self.rails.iter().map(|rail| &rail.0);
        if self.rails.len() > MAX_RAIL_TRACKS
            || !rows().all(|row| tracks.insert(row.track_id) && row.valid(elapsed))
        {
            return false;
        }
        let observed = rows().any(|row| row.status == "observed");
        match self.status.as_str() {
            "unsupported_trace_format"
            | "unsupported_rail_identity"
            | "invalid_rail_samples"
            | "no_rail_samples" => self.rails.is_empty(),
            "trace_loss_reported" | "outside_rail_epoch" => {
                rows().all(|row| row.status == self.status)
            }
            "observed" | "no_usable_delta" => {
                !self.rails.is_empty()
                    && observed == (self.status == "observed")
                    && rows().all(|row| usable_rail_source(&row.status))
            }
            _ => false,
        }
    }
}

impl Envelope {
    fn valid(&self) -> bool {
        let selection = &self.selection.0;
        let coverage = &self.coverage.0;
        let receipt_limit = if selection.receipt_seq.is_some() {
            1
        } else {
            MAX_RECEIPTS
        };
        let phase_limit = if selection.phase.is_some() {
            1
        } else {
            PHASE_KINDS
        };
        let coverage_limit = receipt_limit * phase_limit;
        let counts = [
            coverage.matched,
            coverage.absent,
            coverage.ambiguous,
            coverage.unfinished,
        ];
        if self.format != FORMAT
            || ![
                &self.trace_sha256,
                &self.checkpoint_sha256,
                &self.analysis_sha256,
            ]
            .iter()
            .all(|digest| digest_name(digest))
            || selection.receipt_seq == Some(0)
            || !selection.phase.as_deref().is_none_or(phase_name)
            || !(selection.cpu_scheduling || selection.rail_energy)
            || coverage.matched != self.phases.len()
            || counts.iter().any(|count| *count > coverage_limit)
            || counts.iter().sum::<usize>() > coverage_limit
        {
            return false;
        }
        let mut receipt_seqs = BTreeSet::new();
        let mut phase_keys = BTreeSet::new();
        let mut rail_rows = 0;
        self.phases.iter().map(|phase| &phase.0).all(|phase| {
            receipt_seqs.insert(phase.seq);
            rail_rows += phase
                .rail_energy
                .as_ref()
                .map_or(0, |rail| rail.0.rails.len());
            phase.seq > 0
                && receipt_seqs.len() <= receipt_limit
                && selection.receipt_seq.is_none_or(|seq| seq == phase.seq)
                && phase_name(&phase.phase)
                && selection
                    .phase
                    .as_ref()
                    .is_none_or(|kind| *kind == phase.phase)
                && phase_keys.insert((phase.seq, &phase.phase))
                && phase.duration_ns <= MAX_METRIC
                && selection.cpu_scheduling == phase.cpu_scheduling.is_some()
                && phase
                    .cpu_scheduling
                    .as_ref()
                    .is_none_or(|cpu| cpu.0.valid(phase.duration_ns))
                && rail_rows <= MAX_RAIL_ROWS
                && selection.rail_energy == phase.rail_energy.is_some()
                && phase
                    .rail_energy
                    .as_ref()
                    .is_none_or(|rail| rail.0.valid(phase.duration_ns))
        })
    }
}

pub(super) fn admitted(bytes: &[u8]) -> bool {
    bytes.len() <= MAX_BYTES
        && serde_json::from_slice::<Object<Envelope>>(bytes)
            .is_ok_and(|envelope| envelope.0.valid())
}
