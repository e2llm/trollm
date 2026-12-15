//! Streaming export of one run. Keep the recovery journals out of the trace:
//! only the content-free worker stream provides event times and arguments.
mod summary;
mod wire;

use crate::hardware_timeline::{HardwareMetric, WorkerSource};
use anyhow::{bail, ensure, Context, Result};
use serde_json::Value;
use std::cmp::Reverse;
use std::collections::{BinaryHeap, HashMap};
use std::io::Write;
use wire::{Event, Trace, Type};

pub(crate) fn export(workers: Vec<WorkerSource>, out: &mut dyn Write) -> Result<()> {
    interpret(workers, out, None)
}

pub(crate) fn compact(workers: Vec<WorkerSource>) -> Result<String> {
    let mut results = Vec::new();
    interpret(workers, &mut std::io::sink(), Some(&mut results))?;
    Ok(serde_json::to_string(&results)?)
}

fn interpret(
    workers: Vec<WorkerSource>,
    out: &mut dyn Write,
    mut results: Option<&mut Vec<summary::Worker>>,
) -> Result<()> {
    let run = workers.first().context("no recorded trace")?.run_id.clone();
    let mut trace = Trace::new(out, results.is_some());
    let root = trace.track(&format!("trollm run {run}"), None, None)?;
    let mut clock = Clock::default();
    for (index, mut source) in workers.into_iter().enumerate() {
        ensure!(
            source.run_id == run,
            "trace worker belongs to a different run"
        );
        let header = parse(&source.lines.next().context("missing trace header")??)?;
        ensure!(
            header["type"] == "header"
                && header["clock"] == "boottime_ns"
                && header["runId"] == run
                && header["workerId"] == source.worker_id,
            "invalid trace header"
        );
        let legacy = match header["format"].as_str() {
            Some("trollm.hardware-timeline.v1") => true,
            Some("trollm.hardware-timeline.v2") => false,
            _ => bail!("unsupported trace format"),
        };
        let segment = clock.begin(&header)?;
        let name = format!(
            "Worker {} · boot segment {} · {}",
            index + 1,
            clock.segment,
            source.worker_id
        );
        let worker = trace.track(&name, Some(root), None)?;
        let mut tracks = Tracks::new(worker);
        if results.is_some() {
            tracks.preview = Some(summary::Worker::new(segment, clock.segment, legacy));
        }
        let mut coverage = Event::new(worker, Type::Begin, "Worker capture");
        coverage.text("runId", &run);
        coverage.text("workerId", &source.worker_id);
        coverage.number("clockSegment", clock.segment);
        coverage.number("captureStartedNs", segment.raw);
        coverage.number("displayStartedNs", segment.display);
        coverage.flag("rebased", segment.rebased);
        coverage.flag("legacy", legacy);
        sync_clock(&mut trace, &segment, &mut coverage, &header, false)?;
        annotate(
            &mut coverage,
            &header,
            &[
                "workerIndex",
                "resumed",
                "resolutionNs",
                "flowSha256",
                "packSha256",
                "nominalPollNs",
                "headroomPollNs",
                "pollLimit",
                "boundaryLimit",
                "byteLimit",
            ],
        )?;
        trace.event(segment.display, coverage)?;
        if segment.new_segment {
            tracks.marker(
                &mut trace,
                segment.display,
                "Separate boot clock · elapsed gap unknown",
                |_| {},
            )?;
        }
        let mut ended = false;
        for line in source.lines {
            ensure!(!ended, "data after trace footer");
            let row = parse(&line?)?;
            match row["type"].as_str() {
                Some("boundary") => {
                    let timestamp = segment.at(number(&row, "timestampNs")?)?;
                    tracks.boundary(&mut trace, timestamp, &row, legacy)?;
                }
                Some("poll") => tracks.poll(&mut trace, &segment, &row)?,
                Some("gap") => {
                    let timestamp = segment.at(number(&row, "timestampNs")?)?;
                    let polls = number(&row, "droppedPolls")?;
                    let boundaries = number(&row, "droppedBoundaries")?;
                    if let Some(preview) = &mut tracks.preview {
                        preview.loss(polls, boundaries, false)
                    }
                    tracks.marker(&mut trace, timestamp, "Capture loss", |event| {
                        event.number("droppedPolls", polls);
                        event.number("droppedBoundaries", boundaries);
                    })?;
                }
                Some("end") => {
                    let timestamp = segment.at(number(&row, "captureEndedNs")?)?;
                    ensure!(timestamp >= tracks.latest, "invalid trace end time");
                    let mut end = Event::new(worker, Type::End, "");
                    let polls = number(&row, "droppedPolls")?;
                    let boundaries = number(&row, "droppedBoundaries")?;
                    if let Some(preview) = &mut tracks.preview {
                        preview.loss(polls, boundaries, true)
                    }
                    end.number("droppedPolls", polls);
                    end.number("droppedBoundaries", boundaries);
                    tracks.summarize(&mut end);
                    sync_clock(&mut trace, &segment, &mut end, &row, true)?;
                    end.flag(
                        "captureComplete",
                        polls == 0 && boundaries == 0 && tracks.incomplete() == 0,
                    );
                    trace.event(timestamp, end)?;
                    if polls > 0 || boundaries > 0 || tracks.incomplete() > 0 {
                        tracks.marker(&mut trace, timestamp, "Incomplete coverage", |event| {
                            event.number("droppedPolls", polls);
                            event.number("droppedBoundaries", boundaries);
                        })?;
                    }
                    tracks.latest = timestamp;
                    ended = true;
                }
                _ => bail!("unknown trace record"),
            }
        }
        let observed_end = tracks.latest.max(segment.display);
        clock.last = clock.last.max(observed_end);
        if !ended {
            // Keep the capture slice and all unfinished spans open. The last
            // known event time is only a lower bound on elapsed work.
            let mut lost = Event::new(worker, Type::Instant, "Interrupted capture · end unknown");
            tracks.summarize(&mut lost);
            lost.flag("captureComplete", false);
            trace.event(observed_end, lost)?;
        }
        if let (Some(results), Some(preview)) = (results.as_deref_mut(), tracks.preview.take()) {
            results.push(preview.finish(&tracks, observed_end));
        }
        trace.finish_worker()?;
    }
    out.flush()?;
    Ok(())
}

fn parse(line: &str) -> Result<Value> {
    serde_json::from_str(line).map_err(|_| anyhow::anyhow!("invalid trace record"))
}

fn number(row: &Value, key: &str) -> Result<u64> {
    row[key].as_u64().context("invalid numeric trace field")
}

fn name<'a>(row: &'a Value, key: &str) -> Result<&'a str> {
    let value = row[key].as_str().context("missing trace label")?;
    ensure!(
        !value.is_empty()
            && value.len() <= 128
            && value
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || b" ._-".contains(&b)),
        "invalid trace label"
    );
    Ok(value)
}

fn annotate(event: &mut Event, row: &Value, keys: &[&str]) -> Result<()> {
    // Copy only typed fields declared by the capture contract. In particular
    // neither arbitrary JSON nor journal text is ever serialized as annotation.
    for key in keys {
        match &row[*key] {
            Value::Null => {}
            Value::Bool(value) => event.flag(key, *value),
            Value::Number(_) => event.number(key, number(row, key)?),
            Value::String(_) => event.text(key, name(row, key)?),
            _ => bail!("invalid trace annotation"),
        }
    }
    Ok(())
}

fn sync_clock(
    trace: &mut Trace<'_>,
    position: &Position,
    event: &mut Event,
    row: &Value,
    end: bool,
) -> Result<()> {
    let Some(boot_ns) = row["clockSampleNs"].as_u64() else {
        return Ok(());
    };
    let wall = number(row, "wallTimeMs")?;
    let uncertainty = number(row, "clockUncertaintyNs")?;
    if end {
        event.number("endClockSampleNs", boot_ns);
        event.number("endClockUncertaintyNs", uncertainty);
        event.number("endWallTimeMs", wall);
    } else {
        event.number("clockSampleNs", boot_ns);
        event.number("clockUncertaintyNs", uncertainty);
        event.number("wallTimeMs", wall);
    }
    // Rebased segments retain their real source samples for inspection,
    // but cannot supply synchronization points for the first boot.
    if !position.rebased {
        trace.clock_snapshot(
            boot_ns,
            wall.checked_mul(1_000_000).context("invalid wall time")?,
        )?;
    }
    Ok(())
}

#[derive(Default)]
struct Clock {
    boot: Option<String>,
    anchor: Position,
    segment: u64,
    last: u64,
}

#[derive(Clone, Copy, Default)]
struct Position {
    raw: u64,
    display: u64,
    rebased: bool,
    new_segment: bool,
}

impl Position {
    fn at(&self, timestamp: u64) -> Result<u64> {
        timestamp
            .checked_sub(self.raw)
            .and_then(|delta| self.display.checked_add(delta))
            .filter(|&ns| ns <= i64::MAX as u64)
            .context("timestamp outside trace clock segment")
    }
}

impl Clock {
    fn begin(&mut self, header: &Value) -> Result<Position> {
        let raw = number(header, "captureStartedNs")?;
        let boot = header["bootId"].as_str().filter(|s| !s.is_empty());
        if boot.is_some() && boot == self.boot.as_deref() {
            // A new start request can precede the previous worker's teardown.
            // Require ordered starts while preserving the measured overlap.
            let display = self.anchor.at(raw)?;
            self.anchor = Position {
                raw,
                display,
                rebased: self.anchor.rebased,
                new_segment: false,
            };
            return Ok(self.anchor);
        }
        // Only a common, verified boot identity permits comparison. Preserve
        // the first boot's exact times for comparison with Android ftrace.
        // Later, independent clocks occupy adjacent segments on the display.
        self.segment += 1;
        self.boot = boot.map(str::to_owned);
        let new_segment = self.segment > 1;
        let display = if new_segment { self.last + 1 } else { raw };
        ensure!(display <= i64::MAX as u64, "timestamp exceeds trace range");
        self.anchor = Position {
            raw,
            display,
            rebased: new_segment,
            new_segment,
        };
        Ok(self.anchor)
    }
}

#[derive(Hash, PartialEq, Eq)]
enum Key {
    Span(u64),
    // Legacy records carry the call identity rather than a unique span ID.
    Legacy(String),
}

impl Key {
    fn from_row(row: &Value, legacy: bool) -> Result<Self> {
        if !legacy {
            return Ok(Self::Span(number(row, "spanId")?));
        }
        let identity = [
            &row["kind"],
            &row["slot"],
            &row["epoch"],
            &row["frames"],
            &row["attempt"],
            &row["ordinal"],
            &row["tool"],
        ];
        Ok(Self::Legacy(serde_json::to_string(&identity)?))
    }
}

struct Open {
    attempt: Option<u64>,
    track: u64,
    start: u64,
    name: String,
    group: String,
}

#[derive(Default)]
struct Lanes {
    count: u64,
    available: BinaryHeap<Reverse<(u64, u64)>>,
}

struct Tracks {
    preview: Option<summary::Worker>,
    root: u64,
    lanes: HashMap<String, Lanes>,
    open: HashMap<Key, Open>,
    counters: HashMap<String, u64>,
    previous_poll: Option<u64>,
    latest: u64,
    missing_starts: u64,
    polls: u64,
}

impl Tracks {
    fn new(root: u64) -> Self {
        Self {
            root,
            preview: None,
            lanes: HashMap::new(),
            open: HashMap::new(),
            counters: HashMap::new(),
            latest: 0,
            previous_poll: None,
            missing_starts: 0,
            polls: 0,
        }
    }

    fn incomplete(&self) -> u64 {
        self.open.len() as u64 + self.missing_starts
    }

    fn summarize(&self, event: &mut Event) {
        event.number("incompleteIntervals", self.incomplete());
        event.number("observedPolls", self.polls);
    }

    // TrackEvent pairs by stack, not by span identifier. Reserve a lane
    // through the exact matching end. A lost end can never pop another span.
    fn lane(
        &mut self,
        trace: &mut Trace<'_>,
        group: &str,
        timestamp: u64,
        instant: bool,
    ) -> Result<u64> {
        self.latest = self.latest.max(timestamp);
        let lanes = self.lanes.entry(group.to_owned()).or_default();
        let track = if lanes
            .available
            .peek()
            .is_some_and(|Reverse((end, _))| *end <= timestamp)
        {
            let Reverse((_, id)) = lanes.available.pop().expect("available trace lane");
            id
        } else {
            lanes.count += 1;
            let title = if lanes.count == 1 {
                group.to_owned()
            } else {
                format!("{group} · {}", lanes.count)
            };
            trace.track(&title, Some(self.root), None)?
        };
        if instant {
            lanes.available.push(Reverse((timestamp, track)));
        }
        Ok(track)
    }

    fn marker(
        &mut self,
        trace: &mut Trace<'_>,
        timestamp: u64,
        title: &str,
        extra: impl FnOnce(&mut Event),
    ) -> Result<()> {
        if let Some(preview) = &mut self.preview {
            preview.marker(timestamp, title)
        }
        let track = self.lane(trace, "Coverage", timestamp, true)?;
        let mut event = Event::new(track, Type::Instant, title);
        extra(&mut event);
        trace.event(timestamp, event)?;
        Ok(())
    }

    fn boundary(
        &mut self,
        trace: &mut Trace<'_>,
        timestamp: u64,
        row: &Value,
        legacy: bool,
    ) -> Result<()> {
        let (group, title) = description(row)?;
        let mut event = match row["edge"].as_str() {
            Some("end") => {
                let key = Key::from_row(row, legacy)?;
                match self.open.remove(&key) {
                    Some(open) => {
                        ensure!(
                            open.start <= timestamp && open.name == title && open.group == group,
                            "inconsistent trace boundary"
                        );
                        if let Some(preview) = &mut self.preview {
                            preview.complete(&open, timestamp, row)
                        }
                        let lanes = self.lanes.get_mut(&group).context("missing trace track")?;
                        lanes.available.push(Reverse((timestamp, open.track)));
                        let mut end = Event::new(open.track, Type::End, "");
                        end.link(row["spanId"].as_u64(), None);
                        end
                    }
                    None => {
                        self.missing_starts += 1;
                        let track = self.lane(trace, "Coverage", timestamp, true)?;
                        let mut event =
                            Event::new(track, Type::Instant, &format!("Missing start · {title}"));
                        identity(&mut event, row)?;
                        event
                    }
                }
            }
            Some(edge @ ("instant" | "start")) => {
                let instant = edge == "instant";
                let track = self.lane(trace, &group, timestamp, instant)?;
                let kind = if instant { Type::Instant } else { Type::Begin };
                let mut event = Event::new(track, kind, &title);
                identity(&mut event, row)?;
                event.link(row["spanId"].as_u64(), row["parentId"].as_u64());
                if instant {
                    if let Some(preview) = &mut self.preview {
                        preview.marker(timestamp, &title)
                    }
                } else {
                    let key = Key::from_row(row, legacy)?;
                    let open = Open {
                        attempt: row["attempt"].as_u64(),
                        track,
                        start: timestamp,
                        name: title,
                        group,
                    };
                    ensure!(
                        self.open.insert(key, open).is_none(),
                        "duplicate trace start"
                    );
                }
                event
            }
            _ => bail!("invalid trace edge"),
        };
        if let Some(seq) = row["journalSeq"].as_u64() {
            let field = match row["edge"].as_str() {
                Some("start") => "precedingJournalSeq",
                Some("end") => "endJournalSeq",
                _ => "journalSeq",
            };
            event.number(field, seq);
        }
        annotate(
            &mut event,
            row,
            &[
                "returned",
                "finish",
                "verifiedWeightSha256",
                "traceCallId",
                "tracePreparationId",
                "tokensIn",
                "tokensOut",
                "outcome",
                "route",
                "target",
                "bytes",
                "value",
            ],
        )?;
        self.latest = self.latest.max(timestamp);
        trace.event(timestamp, event)?;
        Ok(())
    }

    fn poll(&mut self, trace: &mut Trace<'_>, segment: &Position, row: &Value) -> Result<()> {
        let started = number(row, "startedNs")?;
        let at = segment.at(started)?;
        if let Some(previous) = self.previous_poll {
            let gap = started.saturating_sub(previous);
            if gap > 1_500_000_000 {
                self.marker(trace, at, "Long poll gap", |event| {
                    event.number("gapNs", gap)
                })?;
            }
        }
        self.previous_poll = Some(started);
        self.polls += 1;
        self.latest = self.latest.max(at);
        let readings = row["readings"]
            .as_array()
            .context("missing hardware readings")?;
        for reading in readings {
            let observed = number(reading, "observedAtNs")?;
            let before = number(reading, "readStartedNs")?;
            ensure!(
                started <= before && before <= observed,
                "invalid hardware reading time"
            );
            let timestamp = segment.at(observed)?;
            let value = reading["value"]
                .as_f64()
                .filter(|n| n.is_finite())
                .context("invalid hardware value")?;
            let metric = name(reading, "metric")?;
            let track = if let Some(track) = self.counters.get(metric) {
                *track
            } else {
                let known: HardwareMetric = serde_json::from_value(reading["metric"].clone())?;
                let (unit, source) = known.definition();
                let title = format!("{} [{unit}] · {source}", metric.replace('_', " "));
                let id = trace.track(&title, Some(self.root), Some(unit))?;
                self.counters.insert(metric.to_owned(), id);
                id
            };
            self.latest = self.latest.max(timestamp);
            if let Some(preview) = &mut self.preview {
                preview.reading(metric, timestamp, value)?
            }
            trace.event(timestamp, Event::counter(track, value))?;
        }
        Ok(())
    }
}

fn description(row: &Value) -> Result<(String, String)> {
    let kind = name(row, "kind")?;
    let label = match kind {
        "node" => format!("node {}", name(row, "node")?),
        "model" => format!("model {} {}", name(row, "node")?, name(row, "slot")?),
        "tool" => format!(
            "tool {} {}",
            name(row, "node")?,
            row["tool"]
                .as_str()
                .map(|_| name(row, "tool"))
                .transpose()?
                .unwrap_or("")
        ),
        "load" | "verify" => {
            let title = format!("{kind} {}", name(row, "slot")?);
            return Ok((title.clone(), title));
        }
        "phase" | "instant" => {
            return Ok((
                name(row, "track")?.replace('_', " "),
                name(row, "label")?.to_owned(),
            ))
        }
        _ => bail!("unknown trace boundary"),
    };
    Ok((kind.to_owned(), label))
}

fn identity(event: &mut Event, row: &Value) -> Result<()> {
    annotate(
        event,
        row,
        &[
            "spanId",
            "parentId",
            "epoch",
            "attempt",
            "ordinal",
            "plan",
            "node",
            "task",
            "slot",
            "tool",
            "itemIndex",
            "retry",
            "origin",
            "modelOrdinal",
        ],
    )?;
    if let Some(frames) = row["frames"].as_array() {
        let path = frames
            .iter()
            .map(|frame| {
                frame
                    .as_u64()
                    .map(|id| id.to_string())
                    .context("invalid frame")
            })
            .collect::<Result<Vec<_>>>()?;
        event.text("frames", &path.join("/"));
    }
    Ok(())
}

#[cfg(test)]
mod tests;
