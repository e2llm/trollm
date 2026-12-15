use super::*;
use serde_json::json;

const RUN: &str = "10000000-0000-4000-8000-000000000000";
const WORKER: &str = "20000000-0000-4000-8000-000000000000";
const OTHER: &str = "30000000-0000-4000-8000-000000000000";
const BOOT: &str = "1234567890abcdef1234567890abcdef";

fn header(worker: &str, start: u64) -> Value {
    json!({
        "type": "header", "format": "trollm.hardware-timeline.v2",
        "runId": RUN, "workerId": worker, "bootId": BOOT, "clock": "boottime_ns",
        "captureStartedNs": start, "resolutionNs": 1, "nominalPollNs": 1000000000,
        "clockSampleNs": start, "wallTimeMs": 1700000000000u64, "clockUncertaintyNs": 1000001,
    })
}

fn worker(rows: Vec<Value>) -> WorkerSource {
    WorkerSource::fixture(
        RUN,
        rows[0]["workerId"].as_str().unwrap(),
        rows.iter().map(ToString::to_string).collect(),
    )
}

fn footer(end: u64) -> Value {
    json!({"type":"end", "captureEndedNs":end, "droppedPolls":0, "droppedBoundaries":0})
}

fn phase(id: u64, edge: &str, time: u64) -> Value {
    json!({"type":"boundary", "kind":"phase", "track":"model_phase", "label":"Prefill",
        "edge":edge, "spanId":id, "parentId":2, "timestampNs":time})
}

fn contains(bytes: &[u8], text: &str) -> bool {
    bytes
        .windows(text.len())
        .any(|chunk| chunk == text.as_bytes())
}

#[test]
fn native_export_roundtrip() {
    let node = |edge: &str, at: u64| {
        json!({
            "type":"boundary", "edge":edge, "timestampNs":at, "kind":"node",
            "node":"select", "spanId":1, "attempt":3, "frames":[1,2], "retry":1,
            "prompt":"PRIVATE", "providerUrl":"https://PRIVATE", "args":{"text":"PRIVATE"},
        })
    };
    let model = |edge: &str, at: u64| {
        json!({
            "type":"boundary", "edge":edge, "timestampNs":at, "kind":"model",
            "node":"select", "slot":"coder", "spanId":2, "parentId":1, "ordinal":1,
        })
    };
    let mut returned = model("end", 1_000_000_600);
    returned["tokensOut"] = json!(17);
    returned["journalSeq"] = json!(41);
    let source = worker(vec![
        header(WORKER, 1_000_000_000),
        node("start", 1_000_000_100),
        model("start", 1_000_000_200),
        phase(3, "start", 1_000_000_250),
        phase(3, "end", 1_000_000_400),
        // Poll submission may follow a boundary even when the reading preceded it.
        json!({"type":"poll", "startedNs":1_000_000_290, "readings":[{
            "readStartedNs":1_000_000_295, "observedAtNs":1_000_000_300,
            "metric":"battery_temperature", "value":278, "source":"PRIVATE"
        }]}),
        returned,
        node("end", 1_000_000_700),
        footer(1_000_000_800),
    ]);
    let resumed = worker(vec![
        header(OTHER, 1_000_001_000),
        phase(3, "start", 1_000_001_100),
        json!({"type":"gap", "timestampNs":1_000_001_200, "droppedPolls":1, "droppedBoundaries":2}),
        phase(4, "start", 1_000_001_300),
        phase(4, "end", 1_000_001_400),
        phase(5, "end", 1_000_001_500),
    ]);
    let mut bytes = Vec::new();
    export(vec![source, resumed], &mut bytes).unwrap();
    for name in [
        "model select coder",
        "tokensOut",
        "battery temperature",
        "Capture loss",
        "Missing start",
        "Interrupted capture",
    ] {
        assert!(contains(&bytes, name), "{name}");
    }
    assert!(!contains(&bytes, "PRIVATE"));
    if let Some(path) = std::env::var_os("TROLLM_PERFETTO_FIXTURE") {
        std::fs::File::create_new(path)
            .unwrap()
            .write_all(&bytes)
            .unwrap();
    }
}

#[test]
fn fanout_and_completed_parents_have_distinct_links() {
    let marker = |at: u64| {
        json!({
            "type":"boundary", "edge":"instant", "kind":"instant",
            "label":"transition", "track":"journal", "timestampNs":at,
            "parentId":3, "origin":"model", "modelOrdinal":1,
        })
    };
    let source = worker(vec![
        header(WORKER, 100),
        phase(3, "start", 110),
        marker(120),
        marker(130),
        phase(3, "end", 140),
        marker(150),
        footer(160),
    ]);
    let mut bytes = Vec::new();
    export(vec![source], &mut bytes).unwrap();
    for id in 1..=3u64 {
        // Each fixed64 link is attached once to its source, once to its target.
        for tag in [0xf9, 0x81] {
            let mut field = vec![tag, if tag == 0xf9 { 2 } else { 3 }];
            field.extend_from_slice(&id.to_le_bytes());
            assert_eq!(
                bytes
                    .windows(field.len())
                    .filter(|chunk| *chunk == field)
                    .count(),
                1
            );
        }
    }
}

#[test]
fn preserves_common_boot_and_separates_unrelated_clocks() {
    let mut clock = Clock::default();
    let first = clock.begin(&header(WORKER, 1_000)).unwrap();
    assert_eq!(first.at(1_050).unwrap(), 1_050);
    clock.last = 2_000;
    let mut next = header(OTHER, 1_900);
    next["wallTimeMs"] = json!(1);
    assert_eq!(clock.begin(&next).unwrap().at(1_930).unwrap(), 1_930);
    assert!(clock.begin(&header(OTHER, 1_800)).is_err());
    clock.last = 3_000;
    let mut reboot = header(OTHER, 12);
    reboot["bootId"] = json!("abcdef1234567890abcdef1234567890");
    let segment = clock.begin(&reboot).unwrap();
    assert!(segment.new_segment);
    assert_eq!(segment.at(12).unwrap(), 3_001);
    assert_eq!(segment.at(35).unwrap(), 3_024);
    clock.last = 3_024;
    reboot["captureStartedNs"] = json!(42);
    assert_eq!(clock.begin(&reboot).unwrap().at(50).unwrap(), 3_039);
    reboot["bootId"] = Value::Null;
    assert!(clock.begin(&reboot).unwrap().new_segment);
}

#[test]
fn new_worker_request_can_overlap_previous_teardown() {
    let first = worker(vec![header(WORKER, 100), footer(400)]);
    let second = worker(vec![header(OTHER, 200), footer(300)]);
    let mut bytes = Vec::new();
    export(vec![first, second], &mut bytes).unwrap();
    assert!(!contains(&bytes, "Separate boot clock"));
}

#[test]
fn legacy_load_attempts_share_a_slot_and_keep_separate_intervals() {
    let mut old = header(WORKER, 100);
    old["format"] = json!("trollm.hardware-timeline.v1");
    old["bootId"] = Value::Null;
    let load = |edge: &str, at: u64| {
        json!({
            "type":"boundary", "kind":"load", "slot":"coder", "edge":edge, "timestampNs":at,
        })
    };
    let source = worker(vec![
        old,
        load("start", 100),
        load("end", 110),
        load("start", 110),
        load("end", 120),
        footer(120),
    ]);
    let mut output = Vec::new();
    export(vec![source], &mut output).unwrap();
    assert!(contains(&output, "load coder"));
    assert!(!contains(&output, "Incomplete coverage"));
}

#[test]
fn rejects_detached_workers_backwards_time_and_reused_open_ids() {
    let mut invalid = worker(vec![header(WORKER, 10)]);
    invalid.run_id = OTHER.into();
    assert!(export(vec![invalid], &mut Vec::new()).is_err());
    for rows in [
        vec![header(WORKER, 10), phase(3, "start", 9)],
        vec![
            header(WORKER, 10),
            phase(3, "start", 12),
            phase(3, "end", 11),
        ],
        vec![
            header(WORKER, 10),
            phase(3, "start", 11),
            phase(3, "start", 12),
        ],
        vec![header(WORKER, 10), phase(3, "start", 11), footer(10)],
        vec![header(WORKER, 10), footer(10), phase(3, "start", 11)],
    ] {
        assert!(export(vec![worker(rows)], &mut Vec::new()).is_err());
    }
}

#[test]
fn compact_view_uses_paired_events_and_separates_coverage_from_inference() {
    let mut start = header(WORKER, 1_000);
    start["prompt"] = json!("PRIVATE");
    let mut later = header(OTHER, 200);
    later["bootId"] = json!("other");
    let mut stop = footer(208);
    stop["droppedPolls"] = json!(2);
    let worker_one = worker(vec![
        start,
        phase(1, "start", 1_020),
        phase(2, "start", 1_030),
        json!({"type":"boundary","edge":"instant","kind":"instant","track":"model_phase","label":"First sampled token","timestampNs":1040}),
        phase(2, "end", 1_053),
        phase(1, "end", 1_060),
        json!({"type":"poll", "startedNs":1045, "readings":[{"readStartedNs":1046,"observedAtNs":1047,"metric":"battery_temperature","value":278,"source":"PRIVATE"}]}),
        phase(3, "start", 1_067),
        json!({"type":"gap","timestampNs":1070,"droppedPolls":1,"droppedBoundaries":2}),
    ]);
    let two = worker(vec![
        later,
        phase(1, "start", 202),
        phase(1, "end", 206),
        stop,
    ]);
    let result = compact(vec![worker_one, two]).unwrap();
    assert!(!result.contains("PRIVATE"));
    let data: Value = serde_json::from_str(&result).unwrap();
    let first = &data[0];
    assert_eq!(first["observedNs"], 70);
    assert_eq!(first["spans"][0]["durationNs"], 40);
    assert_eq!(first["spans"][1]["offsetNs"], 30);
    assert_eq!(first["spans"][1]["durationNs"], 23);
    assert_eq!(first["firstTokenNs"], 40);
    assert_eq!(first["readings"]["battery_temperature"]["peakAtNs"], 47);
    assert_eq!(first["readings"]["battery_temperature"]["maximum"], 278.0);
    assert_eq!(first["footer"], false);
    assert_eq!(first["incomplete"], 1);
    assert_eq!(first["unfinished"][0]["offsetNs"], 67);
    assert_eq!(first["droppedEvents"], 2);
    assert_eq!(data[1]["separateClock"], true);
    assert_eq!(data[1]["clockSegment"], 2);
    assert_eq!(data[1]["droppedPolls"], 2);
    assert_eq!(data[1]["spans"][0]["offsetNs"], 2);
    assert_eq!(data[1]["spans"][0]["durationNs"], 4);
}

#[test]
fn compact_view_keeps_the_longest_slices_and_is_bounded_on_large_inputs() {
    let mut rows = vec![header(WORKER, 1000)];
    for id in 1..=8000 {
        let start = 1000 + id * 10_000;
        rows.push(phase(id, "start", start));
        rows.push(phase(id, "end", start + id));
    }
    rows.push(footer(82_000_000));
    let view = compact(vec![worker(rows)]).unwrap();
    assert!(view.len() < 16 * 1024);
    let data: Value = serde_json::from_str(&view).unwrap();
    assert_eq!(data[0]["intervals"], 8000);
    assert_eq!(data[0]["spans"].as_array().unwrap().len(), 48);
    assert_eq!(data[0]["spans"][47]["durationNs"], 8000);
}
