//! Bounded phone projection of the same validated events as the file writer.
//! Timestamps are offsets from this worker's capture start. Nested durations
//! are deliberately never added, and open spans never acquire an invented end.
use super::{HardwareMetric, Open, Position, Tracks};
use serde::Serialize;
use serde_json::Value;
use std::{
    cmp::Reverse,
    collections::{BTreeMap, BinaryHeap},
};

const PER_GROUP: usize = 48;
const UNFINISHED: usize = 12;

#[derive(Serialize, Eq, PartialEq, Ord, PartialOrd)]
#[serde(rename_all = "camelCase")]
struct Activity {
    duration_ns: u64,
    offset_ns: u64,
    title: String,
    group: String,
    attempt: Option<u64>,
    tokens_out: Option<u64>,
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
struct Reading {
    unit: &'static str,
    minimum: f64,
    maximum: f64,
    peak_at_ns: u64,
    count: u64,
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
struct Unfinished {
    title: String,
    offset_ns: u64,
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
pub(super) struct Worker {
    started_ns: u64,
    display_start_ns: u64,
    clock_segment: u64,
    separate_clock: bool,
    legacy: bool,
    observed_ns: u64,
    footer: bool,
    dropped_polls: u64,
    dropped_events: u64,
    incomplete: u64,
    long_poll_gaps: u64,
    first_token_ns: Option<u64>,
    intervals: u64,
    #[serde(skip)]
    longest: BTreeMap<&'static str, BinaryHeap<Reverse<Activity>>>,
    spans: Vec<Activity>,
    unfinished: Vec<Unfinished>,
    readings: BTreeMap<String, Reading>,
}

impl Worker {
    pub(super) fn new(position: Position, segment: u64, legacy: bool) -> Self {
        Self {
            started_ns: position.raw,
            display_start_ns: position.display,
            clock_segment: segment,
            separate_clock: position.new_segment,
            legacy,
            observed_ns: 0,
            footer: false,
            dropped_polls: 0,
            dropped_events: 0,
            incomplete: 0,
            long_poll_gaps: 0,
            first_token_ns: None,
            intervals: 0,
            longest: BTreeMap::new(),
            spans: Vec::new(),
            unfinished: Vec::new(),
            readings: BTreeMap::new(),
        }
    }

    pub(super) fn loss(&mut self, polls: u64, events: u64, footer: bool) {
        self.footer = footer;
        // Gap counts are deltas. The footer is the cumulative authority.
        if footer {
            self.dropped_polls = polls;
            self.dropped_events = events;
        } else {
            self.dropped_polls = self.dropped_polls.saturating_add(polls);
            self.dropped_events = self.dropped_events.saturating_add(events);
        }
    }
    pub(super) fn marker(&mut self, at: u64, title: &str) {
        match title {
            "First sampled token" => {
                let offset = at - self.display_start_ns;
                self.first_token_ns =
                    Some(self.first_token_ns.map_or(offset, |old| old.min(offset)));
            }
            "Long poll gap" => self.long_poll_gaps += 1,
            _ => (),
        }
    }
    pub(super) fn complete(&mut self, open: &Open, end: u64, row: &Value) {
        self.intervals += 1;
        let group = match open.group.as_str() {
            "node" => "steps",
            "tool" => "tools",
            "model" => "models",
            _ if matches!(
                open.name.as_str(),
                "Prepare" | "Prefill" | "Decode" | "Teardown"
            ) || open.name.starts_with("load ")
                || open.name.starts_with("verify ") =>
            {
                "inference"
            }
            _ if open.name.contains("Wait") || open.name.contains("wait") => "waits",
            _ => "other",
        };
        // Separate queues keep short model phases visible beside long waits.
        let heap = self.longest.entry(group).or_default();
        let duration = end - open.start;
        if heap.len() == PER_GROUP {
            if heap.peek().is_some_and(|v| v.0.duration_ns >= duration) {
                return;
            }
            heap.pop();
        }
        heap.push(Reverse(Activity {
            duration_ns: duration,
            offset_ns: open.start - self.display_start_ns,
            title: open.name.clone(),
            group: open.group.clone(),
            attempt: open.attempt,
            tokens_out: row["tokensOut"].as_u64(),
        }));
    }
    pub(super) fn reading(&mut self, name: &str, at: u64, value: f64) -> anyhow::Result<()> {
        let offset = at - self.display_start_ns;
        if !self.readings.contains_key(name) {
            let metric: HardwareMetric = serde_json::from_value(Value::String(name.into()))?;
            self.readings.insert(
                name.into(),
                Reading {
                    unit: metric.definition().0,
                    minimum: value,
                    maximum: value,
                    peak_at_ns: offset,
                    count: 0,
                },
            );
        }
        let reading = self.readings.get_mut(name).expect("known metric");
        reading.minimum = reading.minimum.min(value);
        if value > reading.maximum || (value == reading.maximum && offset < reading.peak_at_ns) {
            reading.maximum = value;
            reading.peak_at_ns = offset;
        }
        reading.count += 1;
        Ok(())
    }

    pub(super) fn finish(mut self, tracks: &Tracks, observed_end: u64) -> Self {
        self.observed_ns = observed_end - self.display_start_ns;
        self.incomplete = tracks.incomplete();
        for heap in self.longest.values_mut() {
            self.spans.extend(heap.drain().map(|item| item.0));
        }
        self.spans
            .sort_by_key(|s| (s.offset_ns, Reverse(s.duration_ns)));
        for open in tracks.open.values() {
            let offset = open.start - self.display_start_ns;
            let index = self
                .unfinished
                .partition_point(|u| (u.offset_ns, &u.title) < (offset, &open.name));
            if index < UNFINISHED {
                self.unfinished.insert(
                    index,
                    Unfinished {
                        title: open.name.clone(),
                        offset_ns: offset,
                    },
                );
                self.unfinished.truncate(UNFINISHED);
            }
        }
        self
    }
}
