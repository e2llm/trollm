//! Admission contract for numerical archives of verified frozen replay sessions.
use std::collections::{BTreeMap, BTreeSet};
use std::fmt;

use serde::de::value::StringDeserializer;
use serde::de::{self, MapAccess, Visitor};
use serde::{Deserialize, Deserializer};
use serde_json::value::RawValue;

use super::digest_name;
use super::wire::{nullable, Object};

pub(super) const FORMAT: &str = "trollm.frozen-session-metrics.v1";
const MAX_BYTES: usize = 64 * 1024;
const MAX_CASES: usize = 16;
const MAX_SAMPLES: i64 = 300;
const MAX_INTEGER: i64 = (1 << 53) - 1;
const BITNET_DIGEST: &str = "4221b252fdd5fd25e15847adfeb5ee88886506ba50b8a34548374492884c2162";

#[derive(Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct Envelope {
    format: String,
    session_id_sha256: String,
    report_sha256: String,
    pack_sha256: String,
    case_pack_sha256: String,
    source_sha256: String,
    model_sha256: String,
    build_sha256: String,
    device_profile_sha256: String,
    settings_sha256: String,
    #[serde(deserialize_with = "nullable")]
    classifier_sha256: Option<String>,
    #[serde(deserialize_with = "enum_string")]
    execution_platform: Platform,
    #[serde(deserialize_with = "enum_string")]
    engine: Engine,
    #[serde(deserialize_with = "enum_string")]
    state: State,
    #[serde(deserialize_with = "nullable_enum_string")]
    failure: Option<Failure>,
    #[serde(deserialize_with = "nullable")]
    worker_elapsed_ms: Option<Count>,
    preparation: Object<Preparation>,
    #[serde(deserialize_with = "nullable")]
    hardware: Option<Hardware>,
    cases: Vec<Object<Case>>,
}

#[derive(Clone, Copy, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "lowercase")]
enum Platform {
    Android,
    Linux,
}

#[derive(Clone, Copy, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "camelCase")]
enum Engine {
    LlamaCpp,
    Bitnet,
}

#[derive(Clone, Copy, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
enum State {
    Succeeded,
    Failed,
    Cancelled,
    Interrupted,
}

#[derive(Clone, Copy, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
enum Failure {
    WeightVerificationFailed,
    LoadError,
    PreparationTimeout,
    ModelFileChanged,
    WorkerFailed,
    ReceiptWriteFailed,
    WorkerInterrupted,
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct Preparation {
    #[serde(deserialize_with = "nullable")]
    weight_verify_ms: Option<Count>,
    #[serde(deserialize_with = "nullable")]
    load_ms: Option<Count>,
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct Case {
    index: Count,
    case_id_sha256: String,
    source_link_sha256: String,
    request_sha256: String,
    #[serde(deserialize_with = "nullable")]
    observed_settings_sha256: Option<String>,
    #[serde(deserialize_with = "enum_string")]
    outcome: Outcome,
    #[serde(deserialize_with = "enum_string")]
    assessment: Assessment,
    #[serde(deserialize_with = "nullable_enum_string")]
    model_state: Option<ModelState>,
    metrics: Object<CallMetrics>,
}

#[derive(Clone, Copy, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
enum Outcome {
    Stop,
    Length,
    Timeout,
    GrammarReject,
    GenerateError,
    Unsupported,
    #[serde(rename = "submission-unconfirmed")]
    SubmissionUnconfirmed,
    Missing,
}

#[derive(Clone, Copy, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "kebab-case")]
enum Assessment {
    Correct,
    Incorrect,
    InvalidReply,
    Withheld,
    Failed,
    Unknown,
}

#[derive(Clone, Copy, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "kebab-case")]
enum ModelState {
    FreshModel,
    ReusedModel,
}

fn enum_string<'de, D: Deserializer<'de>, T: Deserialize<'de>>(
    deserializer: D,
) -> Result<T, D::Error> {
    T::deserialize(StringDeserializer::new(String::deserialize(deserializer)?))
}

fn nullable_enum_string<'de, D: Deserializer<'de>, T: Deserialize<'de>>(
    deserializer: D,
) -> Result<Option<T>, D::Error> {
    Option::<String>::deserialize(deserializer)?
        .map(|value| T::deserialize(StringDeserializer::new(value)))
        .transpose()
}

#[derive(Clone, Copy)]
struct Count(i64);

fn integer(raw: &RawValue, minimum: i64, maximum: i64) -> Option<i64> {
    // Read the JSON lexeme so an integer is distinct from a decimal or exponent,
    // and signed zero is treated the same way as the Python archive validator.
    raw.get()
        .parse::<i64>()
        .ok()
        .filter(|value| (minimum..=maximum).contains(value))
}

impl<'de> Deserialize<'de> for Count {
    fn deserialize<D: Deserializer<'de>>(deserializer: D) -> Result<Self, D::Error> {
        let raw = <&RawValue>::deserialize(deserializer)?;
        integer(raw, 0, MAX_INTEGER)
            .map(Self)
            .ok_or_else(|| de::Error::custom("invalid frozen measurement"))
    }
}

fn optional_count<'de, D: Deserializer<'de>>(deserializer: D) -> Result<Option<Count>, D::Error> {
    Count::deserialize(deserializer).map(Some)
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct CallMetrics {
    #[serde(default, deserialize_with = "optional_count")]
    executor_call_ms: Option<Count>,
    #[serde(default, deserialize_with = "optional_count")]
    first_sampled_token_ms: Option<Count>,
    #[serde(default, deserialize_with = "optional_count")]
    prepare_ms: Option<Count>,
    #[serde(default, deserialize_with = "optional_count")]
    prefill_ms: Option<Count>,
    #[serde(default, deserialize_with = "optional_count")]
    generation_ms: Option<Count>,
    #[serde(default, deserialize_with = "optional_count")]
    input_tokens: Option<Count>,
    #[serde(default, deserialize_with = "optional_count")]
    output_tokens: Option<Count>,
}

impl CallMetrics {
    fn phases(&self) -> [Option<Count>; 3] {
        [self.prepare_ms, self.prefill_ms, self.generation_ms]
    }

    fn is_empty(&self) -> bool {
        self.executor_call_ms.is_none()
            && self.first_sampled_token_ms.is_none()
            && self.input_tokens.is_none()
            && self.output_tokens.is_none()
            && self.phases().iter().all(Option::is_none)
    }

    fn wall_time(&self, outcome: Outcome, engine: Engine) -> Option<i64> {
        let Count(wall) = self.executor_call_ms?;
        let phases = self.phases().into_iter().flatten().map(|value| value.0);
        let valid_tokens = match (outcome, self.input_tokens, self.output_tokens) {
            (Outcome::GenerateError, None, None) => true,
            (Outcome::GenerateError, _, _) => false,
            (_, Some(Count(input)), Some(Count(output))) => {
                let limit = if engine == Engine::Bitnet {
                    4096
                } else {
                    32768
                };
                (1..limit).contains(&input)
                    && output <= (limit - input).min(2048)
                    && (output > 0 || self.first_sampled_token_ms.is_none())
            }
            _ => false,
        };
        (phases.sum::<i64>() <= wall
            && self
                .first_sampled_token_ms
                .is_none_or(|time| time.0 <= wall)
            && valid_tokens)
            .then_some(wall)
    }
}

#[derive(Clone, Copy, Deserialize, PartialEq, Eq, PartialOrd, Ord)]
#[serde(rename_all = "camelCase")]
enum HardwareField {
    SampleCount,
    OmittedSampleCount,
    FirstOffsetMs,
    LastOffsetMs,
    ProfileSampleCount,
    ProfileFirstOffsetMs,
    ProfileLastOffsetMs,
    ProcessCpuDeltaMs,
    ProcessCpuFirstOffsetMs,
    ProcessCpuLastOffsetMs,
    ProcessPeakRssKiB,
    ProcessPssSamples,
    SampledProcessPeakPssKiB,
    SystemTotalBytes,
    SystemMinAvailableBytes,
    SystemLowMemoryObserved,
    ThermalStatusSamples,
    ThermalStatusMax,
    ThermalHeadroomSamples,
    ThermalHeadroomMin,
    ThermalHeadroomMax,
    BatteryTemperatureSamples,
    BatteryTemperatureMinDeciC,
    BatteryTemperatureMaxDeciC,
    BatteryVoltageSamples,
    BatteryVoltageMinMv,
    BatteryVoltageMaxMv,
    BatteryCurrentSamples,
    BatteryCurrentMinUa,
    BatteryCurrentMaxUa,
    BatteryChargingSamples,
    BatteryChargingFirst,
    BatteryChargingLast,
    BatteryPluggedSamples,
    BatteryPluggedFirst,
    BatteryPluggedLast,
    BatteryChargeCounterEndpoints,
    BatteryChargeCounterFirstUah,
    BatteryChargeCounterLastUah,
    BatteryChargeCounterFirstOffsetMs,
    BatteryChargeCounterLastOffsetMs,
    BatteryEnergyCounterEndpoints,
    BatteryEnergyCounterFirstNwh,
    BatteryEnergyCounterLastNwh,
    BatteryEnergyCounterFirstOffsetMs,
    BatteryEnergyCounterLastOffsetMs,
}

struct Hardware(BTreeMap<HardwareField, Box<RawValue>>);

impl<'de> Deserialize<'de> for Hardware {
    fn deserialize<D: Deserializer<'de>>(deserializer: D) -> Result<Self, D::Error> {
        struct HardwareObject;
        impl<'de> Visitor<'de> for HardwareObject {
            type Value = Hardware;

            fn expecting(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
                formatter.write_str("a frozen hardware object")
            }

            fn visit_map<M: MapAccess<'de>>(self, mut map: M) -> Result<Hardware, M::Error> {
                let mut fields = BTreeMap::new();
                while let Some((key, value)) = map.next_entry()? {
                    if fields.insert(key, value).is_some() {
                        return Err(de::Error::custom("duplicate frozen hardware field"));
                    }
                }
                Ok(Hardware(fields))
            }
        }
        deserializer.deserialize_map(HardwareObject)
    }
}

#[derive(Clone, Copy)]
struct SampleWindow {
    count: i64,
    first: i64,
    last: i64,
}

impl Hardware {
    fn field(&self, key: HardwareField) -> Option<&RawValue> {
        self.0.get(&key).map(Box::as_ref)
    }

    fn group<const N: usize>(
        &self,
        keys: [HardwareField; N],
    ) -> Result<Option<[&RawValue; N]>, ()> {
        let fields = keys.map(|key| self.field(key));
        if fields.iter().all(Option::is_none) {
            return Ok(None);
        }
        if fields.iter().any(Option::is_none) {
            return Err(());
        }
        Ok(Some(fields.map(Option::unwrap)))
    }

    fn valid(&self, elapsed: Option<Count>) -> Option<()> {
        use HardwareField::*;

        let count = integer(self.field(SampleCount)?, 0, MAX_SAMPLES)?;
        let omitted = integer(self.field(OmittedSampleCount)?, 0, MAX_INTEGER)?;
        if omitted != 0 && count != MAX_SAMPLES {
            return None;
        }
        if count == 0 {
            return (self.0.len() == 2).then_some(());
        }
        let first = integer(self.field(FirstOffsetMs)?, 0, MAX_INTEGER)?;
        let last = integer(
            self.field(LastOffsetMs)?,
            first,
            elapsed.map_or(MAX_INTEGER, |n| n.0),
        )?;
        let profile = SampleWindow {
            count: integer(self.field(ProfileSampleCount)?, 1, count)?,
            first: integer(self.field(ProfileFirstOffsetMs)?, first, last)?,
            last: integer(self.field(ProfileLastOffsetMs)?, first, last)?,
        };
        if profile.first > profile.last
            || (profile.count == 1 && profile.first != profile.last)
            || (profile.count == count && (first, last) != (profile.first, profile.last))
        {
            return None;
        }
        if let Some([delta, start, end]) = self
            .group([
                ProcessCpuDeltaMs,
                ProcessCpuFirstOffsetMs,
                ProcessCpuLastOffsetMs,
            ])
            .ok()?
        {
            if profile.count < 2 {
                return None;
            }
            integer(delta, 0, MAX_INTEGER)?;
            let start = integer(start, profile.first, profile.last)?;
            integer(end, start + 1, profile.last)?;
        }

        for (key, min, max) in [
            (ProcessPeakRssKiB, 0, MAX_INTEGER),
            (SystemTotalBytes, 1, MAX_INTEGER),
            (SystemMinAvailableBytes, 0, MAX_INTEGER),
            (SystemLowMemoryObserved, 0, 1),
        ] {
            if let Some(value) = self.field(key) {
                integer(value, min, max)?;
            }
        }
        for (fields, max) in [
            (
                [ProcessPssSamples, SampledProcessPeakPssKiB],
                i64::from(u32::MAX),
            ),
            ([ThermalStatusSamples, ThermalStatusMax], 6),
        ] {
            if let Some([samples, value]) = self.group(fields).ok()? {
                integer(samples, 1, count)?;
                integer(value, 0, max)?;
            }
        }

        self.power_state(
            BatteryChargingSamples,
            [BatteryChargingFirst, BatteryChargingLast],
            profile,
        )?;
        self.power_state(
            BatteryPluggedSamples,
            [BatteryPluggedFirst, BatteryPluggedLast],
            profile,
        )?;
        self.battery_counter(
            [
                BatteryChargeCounterEndpoints,
                BatteryChargeCounterFirstUah,
                BatteryChargeCounterLastUah,
                BatteryChargeCounterFirstOffsetMs,
                BatteryChargeCounterLastOffsetMs,
            ],
            i64::from(i32::MAX),
            profile,
        )?;
        self.battery_counter(
            [
                BatteryEnergyCounterEndpoints,
                BatteryEnergyCounterFirstNwh,
                BatteryEnergyCounterLastNwh,
                BatteryEnergyCounterFirstOffsetMs,
                BatteryEnergyCounterLastOffsetMs,
            ],
            MAX_INTEGER,
            profile,
        )?;

        if let Some([samples, min, max]) = self
            .group([
                ThermalHeadroomSamples,
                ThermalHeadroomMin,
                ThermalHeadroomMax,
            ])
            .ok()?
        {
            let samples = integer(samples, 1, count)?;
            let (min, max) = (thermal_headroom(min)?, thermal_headroom(max)?);
            if min > max || (samples == 1 && min != max) {
                return None;
            }
        }
        for (fields, lower, upper) in [
            (
                [
                    BatteryTemperatureSamples,
                    BatteryTemperatureMinDeciC,
                    BatteryTemperatureMaxDeciC,
                ],
                -i64::from(i32::MAX),
                i64::from(i32::MAX),
            ),
            (
                [
                    BatteryVoltageSamples,
                    BatteryVoltageMinMv,
                    BatteryVoltageMaxMv,
                ],
                1,
                i64::from(u32::MAX),
            ),
            (
                [
                    BatteryCurrentSamples,
                    BatteryCurrentMinUa,
                    BatteryCurrentMaxUa,
                ],
                -i64::from(i32::MAX),
                i64::from(i32::MAX),
            ),
        ] {
            if let Some([samples, min, max]) = self.group(fields).ok()? {
                let samples = integer(samples, 1, count)?;
                let minimum = integer(min, lower, upper)?;
                let maximum = integer(max, minimum, upper)?;
                if samples == 1 && minimum != maximum {
                    return None;
                }
            }
        }
        Some(())
    }

    fn power_state(
        &self,
        samples: HardwareField,
        endpoints: [HardwareField; 2],
        profile: SampleWindow,
    ) -> Option<()> {
        let samples = self.field(samples);
        if let Some([first, last]) = self.group(endpoints).ok()? {
            let first = integer(first, 0, 1)?;
            let last = integer(last, 0, 1)?;
            if let Some(samples) = samples {
                let samples = integer(samples, 1, profile.count)?;
                if samples == 1 && first != last {
                    return None;
                }
            }
        } else if samples.is_some() {
            return None;
        }
        Some(())
    }

    fn battery_counter(
        &self,
        keys: [HardwareField; 5],
        limit: i64,
        profile: SampleWindow,
    ) -> Option<()> {
        if let Some([points, first, last, start, end]) = self.group(keys).ok()? {
            let points = integer(points, 1, profile.count.min(2))?;
            let first = integer(first, -limit, limit)?;
            let last = integer(last, -limit, limit)?;
            let start = integer(start, profile.first, profile.last)?;
            let end = integer(end, start, profile.last)?;
            if points != 1 + i64::from((start, first) != (end, last)) {
                return None;
            }
        }
        Some(())
    }
}

fn thermal_headroom(raw: &RawValue) -> Option<f64> {
    const MAX_HEADROOM: f64 = 3.4028235e38;
    let raw = raw.get();
    let value = if raw == "-0" {
        0.0
    } else if raw.bytes().all(|byte| byte.is_ascii_digit()) {
        let integer = raw.parse::<u128>().ok()?;
        let value = integer as f64;
        // MLflow stores binary64. Preserve exact integer readings on readback.
        if (value as u128) != integer {
            return None;
        }
        value
    } else {
        if !raw.contains(['.', 'e', 'E']) {
            return None;
        }
        raw.parse::<f64>().ok()?
    };
    (0.0..=MAX_HEADROOM).contains(&value).then_some(value)
}

impl Envelope {
    fn valid(&self) -> Option<()> {
        let prep = &self.preparation.0;
        let valid_failure = match (self.state, self.failure) {
            (State::Succeeded | State::Cancelled, None) => true,
            (State::Interrupted, Some(Failure::WorkerInterrupted)) => true,
            (State::Failed, Some(failure)) => failure != Failure::WorkerInterrupted,
            _ => false,
        };
        if self.format != FORMAT
            || ![
                &self.session_id_sha256,
                &self.report_sha256,
                &self.pack_sha256,
                &self.case_pack_sha256,
                &self.source_sha256,
                &self.model_sha256,
                &self.build_sha256,
                &self.device_profile_sha256,
                &self.settings_sha256,
            ]
            .iter()
            .all(|digest| digest_name(digest))
            || !self.classifier_sha256.as_deref().is_none_or(digest_name)
            || (self.engine == Engine::Bitnet) != (self.model_sha256 == BITNET_DIGEST)
            || !valid_failure
            || (self.state == State::Interrupted) != self.worker_elapsed_ms.is_none()
            || (prep.load_ms.is_some() && prep.weight_verify_ms.is_none())
            || !(1..=MAX_CASES).contains(&self.cases.len())
        {
            return None;
        }
        match (self.execution_platform, &self.hardware) {
            (Platform::Android, Some(hardware)) => hardware.valid(self.worker_elapsed_ms)?,
            (Platform::Linux, None) => (),
            _ => return None,
        }

        let mut total = prep.weight_verify_ms.map_or(0, |n| n.0) + prep.load_ms.map_or(0, |n| n.0);
        let mut called = false;
        let mut tail = false;
        let mut ids = BTreeSet::new();
        let mut links = BTreeSet::new();
        for (offset, Object(case)) in self.cases.iter().enumerate() {
            if case.index.0 != offset as i64 + 1
                || !digest_name(&case.case_id_sha256)
                || !digest_name(&case.source_link_sha256)
                || !digest_name(&case.request_sha256)
                || !case
                    .observed_settings_sha256
                    .as_deref()
                    .is_none_or(digest_name)
                || !ids.insert(&case.case_id_sha256)
                || !links.insert(&case.source_link_sha256)
                || (tail && case.outcome != Outcome::Missing)
            {
                return None;
            }
            if case.outcome != Outcome::Missing
                && (prep.weight_verify_ms.is_none()
                    || matches!(
                        self.failure,
                        Some(
                            Failure::LoadError
                                | Failure::WeightVerificationFailed
                                | Failure::PreparationTimeout
                        )
                    ))
            {
                return None;
            }
            match case.outcome {
                Outcome::Missing | Outcome::SubmissionUnconfirmed | Outcome::Unsupported => {
                    if case.assessment != Assessment::Unknown
                        || case.model_state.is_some()
                        || case.observed_settings_sha256.is_some()
                        || !case.metrics.0.is_empty()
                    {
                        return None;
                    }
                    match case.outcome {
                        Outcome::Unsupported if self.engine != Engine::Bitnet => return None,
                        Outcome::Unsupported => (),
                        Outcome::SubmissionUnconfirmed if prep.load_ms.is_none() => return None,
                        _ if self.state == State::Succeeded => return None,
                        _ => tail = true,
                    }
                }
                outcome => {
                    let expected_model = if called {
                        ModelState::ReusedModel
                    } else {
                        ModelState::FreshModel
                    };
                    let valid_assessment = match (outcome, case.assessment) {
                        (Outcome::Stop, Assessment::Correct | Assessment::Incorrect) => true,
                        (Outcome::Stop, Assessment::Withheld | Assessment::InvalidReply) => {
                            self.classifier_sha256.is_some()
                        }
                        (Outcome::Stop, _) => false,
                        (_, assessment) => assessment == Assessment::Failed,
                    };
                    if prep.load_ms.is_none()
                        || case.model_state != Some(expected_model)
                        || !valid_assessment
                    {
                        return None;
                    }
                    total += case.metrics.0.wall_time(outcome, self.engine)?;
                    called = true;
                }
            }
        }
        self.worker_elapsed_ms
            .is_none_or(|n| total <= n.0)
            .then_some(())
    }
}

pub(super) fn admitted(bytes: &[u8]) -> bool {
    bytes.len() <= MAX_BYTES
        && serde_json::from_slice::<Object<Envelope>>(bytes)
            .is_ok_and(|envelope| envelope.0.valid().is_some())
}
