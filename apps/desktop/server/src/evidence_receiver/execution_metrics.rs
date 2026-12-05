//! Admission contract for the numerical projection of a completed execution.
use std::collections::BTreeMap;
use std::fmt;
use std::marker::PhantomData;

use serde::de::{self, MapAccess, Visitor};
use serde::{Deserialize, Deserializer};

use super::digest_name;
use super::wire::{nullable, Object};

pub(super) const FORMAT: &str = "trollm.execution-metrics.v1";
const MAX_BYTES: usize = 65_536;
const MAX_COUNT: u64 = (1 << 53) - 1;

// Keep the v1 vocabulary aligned with scripts/run_metrics.py. The optional
// direct-tool counters travel as a group, while first-token timing is separate.
const COUNTS: &[&str] = &[
    "records",
    "malformedRecords",
    "attempts",
    "attemptMeasurements",
    "incompleteAttempts",
    "duplicateAttemptMeasurements",
    "partialAttemptMeasurements",
    "modelCalls",
    "modelFailures",
    "duplicateModelCalls",
    "asyncPreparationModelCalls",
    "toolCalls",
    "toolFailures",
    "toolIntents",
    "incompleteToolCalls",
    "duplicateToolCalls",
    "proxyObservations",
    "unknownAttemptIdentity",
    "unknownModelIdentity",
    "unknownToolIdentity",
    "unknownProxyIdentity",
    "unknownToolIntentIdentity",
    "matchedMainProxyCalls",
    "mainCallsWithoutProxy",
    "proxyCallsWithoutMain",
    "duplicateProxyObservations",
    "unknownSizeStages",
];
const DIRECT: &[&str] = &[
    "directToolSteps",
    "duplicateDirectToolSteps",
    "unknownDirectIdentity",
];
const ATTEMPT: &[&str] = &[
    "attemptObservedNs",
    "attemptInclusiveNs",
    "userHoldNs",
    "retryWaitNs",
    "activeObservedNs",
    "activeNs",
    "eventRecords",
    "eventRecordBytes",
    "eventSerializeNs",
    "eventWriteFlushNs",
    "eventObserverNs",
    "snapshotAttempts",
    "snapshotWrites",
    "snapshotBytes",
    "snapshotSerializeNs",
    "snapshotWriteRenameNs",
];
const MODEL: &[&str] = &[
    "ms",
    "tokensIn",
    "tokensOut",
    "requestPromptUtf8Bytes",
    "promptAssemblyNs",
    "promptRenderNs",
    "totalMs",
    "weightVerifyMs",
    "loadMs",
    "preparationWaitMs",
    "prepareMs",
    "prefillMs",
    "generationMs",
];
const FIRST_TOKEN: &str = "firstSampledTokenMs";
const TOOL: &[&str] = &[
    "ms",
    "gatewayResultCompactJsonUtf8Bytes",
    "toolResultContextCandidateUtf8Bytes",
];
const PROXY_SIZE: &[&str] = &[
    "raw_payload",
    "raw_page",
    "raw_error_payload",
    "complete_collection",
    "selected_page",
    "gateway_result",
    "failed_result",
];
const GATEWAY: &[&str] = &[
    "elapsedMs",
    "transportMs",
    "cacheReadMs",
    "resultAdmissionMs",
    "resultFinishMs",
];

#[derive(Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct Envelope {
    format: String,
    execution_sha256: String,
    #[serde(deserialize_with = "nullable")]
    flow_sha256: Option<String>,
    outcome: String,
    main: Object<Stream>,
    #[serde(deserialize_with = "nullable")]
    proxy: Option<Object<Stream>>,
    mutations: Object<Mutations>,
    summary: Object<Summary>,
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct Stream {
    sha256: String,
    records: Count,
    #[serde(deserialize_with = "nullable")]
    first_seq: Option<Count>,
    #[serde(deserialize_with = "nullable")]
    last_seq: Option<Count>,
    sequence_discontinuities: Count,
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct Mutations {
    intent_records: Count,
    linked_result_records: Count,
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct Summary {
    schema_version: Count,
    counts: Fields<Count>,
    attempt: Fields<Object<Stats>>,
    model: Fields<Object<Stats>>,
    tool: Fields<Object<Stats>>,
    proxy_size: Fields<Object<Stats>>,
    gateway: Fields<Object<Stats>>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Stats {
    known: Count,
    unknown: Count,
    zero: Count,
    sum: Count,
    #[serde(deserialize_with = "nullable")]
    min: Option<Count>,
    #[serde(deserialize_with = "nullable")]
    max: Option<Count>,
}

#[derive(Clone, Copy)]
struct Count(u64);

impl<'de> Deserialize<'de> for Count {
    fn deserialize<D: Deserializer<'de>>(deserializer: D) -> Result<Self, D::Error> {
        let value = u64::deserialize(deserializer)?;
        if value > MAX_COUNT {
            return Err(de::Error::custom("unsafe execution metric precision"));
        }
        Ok(Self(value))
    }
}

// A standard serde map discards duplicates. Check decoded keys during parsing.
struct Fields<T>(BTreeMap<String, T>);

impl<'de, T: Deserialize<'de>> Deserialize<'de> for Fields<T> {
    fn deserialize<D: Deserializer<'de>>(deserializer: D) -> Result<Self, D::Error> {
        struct FieldMap<T>(PhantomData<T>);
        impl<'de, T: Deserialize<'de>> Visitor<'de> for FieldMap<T> {
            type Value = Fields<T>;

            fn expecting(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
                formatter.write_str("an execution measurement object")
            }

            fn visit_map<M: MapAccess<'de>>(self, mut map: M) -> Result<Self::Value, M::Error> {
                let mut fields = BTreeMap::new();
                while let Some((key, value)) = map.next_entry()? {
                    if fields.insert(key, value).is_some() {
                        return Err(de::Error::custom("duplicate execution metric"));
                    }
                }
                Ok(Fields(fields))
            }
        }
        deserializer.deserialize_map(FieldMap(PhantomData))
    }
}

impl<T> Fields<T> {
    fn has_keys(&self, required: &[&str], optional_group: &[&str]) -> bool {
        let valid_len = self.0.len() == required.len()
            || (self.0.len() == required.len() + optional_group.len()
                && optional_group.iter().all(|key| self.0.contains_key(*key)));
        valid_len && required.iter().all(|key| self.0.contains_key(*key))
    }
}

impl Stream {
    fn valid(&self) -> bool {
        let records = self.records.0;
        let discontinuities = self.sequence_discontinuities.0;
        if !digest_name(&self.sha256) {
            return false;
        }
        match (records, self.first_seq, self.last_seq) {
            (0, None, None) => discontinuities == 0,
            (1.., Some(Count(first)), Some(Count(last))) if first > 0 && first <= last => {
                let Some(missing) = (last - first + 1).checked_sub(records) else {
                    return false;
                };
                let leading_gap = u64::from(first != 1);
                let least = leading_gap + u64::from(missing > 0);
                let most = leading_gap + missing.min(records - 1);
                (least..=most).contains(&discontinuities)
            }
            _ => false,
        }
    }
}

impl Stats {
    fn coverage(&self) -> u64 {
        self.known.0 + self.unknown.0
    }

    fn valid(&self) -> bool {
        let (known, zero, sum) = (self.known.0, self.zero.0, self.sum.0);
        match (known, self.min, self.max) {
            (0, None, None) => sum == 0 && zero == 0,
            (1.., Some(Count(min)), Some(Count(max))) => {
                if zero > known
                    || min > max
                    || (min == 0) != (zero > 0)
                    || (max == 0) != (zero == known)
                {
                    return false;
                }
                if known == 1 || max == 0 {
                    return min == sum && sum == max;
                }
                // Respect the observed endpoints and number of zero samples.
                // Intermediate products may exceed the safe wire integer range.
                let remaining = u128::from(known - zero - 1);
                let low = u128::from(max) + remaining * u128::from(min.max(1));
                let high = if min == 0 {
                    u128::from(max) * (remaining + 1)
                } else {
                    u128::from(min) + remaining * u128::from(max)
                };
                (low..=high).contains(&u128::from(sum))
            }
            _ => false,
        }
    }
}

impl Fields<Object<Stats>> {
    fn valid_stats(&self, required: &[&str], optional: &[&str]) -> bool {
        self.has_keys(required, optional) && self.0.values().all(|stat| stat.0.valid())
    }

    fn covers(&self, expected: u64) -> bool {
        self.0.values().all(|stat| stat.0.coverage() == expected)
    }
}

impl Summary {
    fn valid_main_coverage(&self, main_records: u64, mutations: &Mutations) -> bool {
        let count = |name| self.counts.0.get(name).map_or(0, |value| value.0);
        for (originals, duplicates, unknown) in [
            (
                "attemptMeasurements",
                "duplicateAttemptMeasurements",
                "unknownAttemptIdentity",
            ),
            ("modelCalls", "duplicateModelCalls", "unknownModelIdentity"),
            ("toolCalls", "duplicateToolCalls", "unknownToolIdentity"),
            (
                "directToolSteps",
                "duplicateDirectToolSteps",
                "unknownDirectIdentity",
            ),
        ] {
            if count(duplicates) > 0 && count(originals) <= count(unknown) {
                return false;
            }
        }
        let intents = mutations.intent_records.0;
        let linked = mutations.linked_result_records.0;
        let unknown_intents = count("unknownToolIntentIdentity");
        let matched_intents = count("toolIntents") - count("incompleteToolCalls");
        let identified_tools = count("toolCalls") - count("unknownToolIdentity");
        let identified_failures =
            count("toolFailures").saturating_sub(count("unknownToolIdentity"));
        let duplicates = count("duplicateToolCalls");

        // The terminal record can also supply one attempt measurement.
        let raw_attempts = count("attemptMeasurements") + count("duplicateAttemptMeasurements");
        let known_main_rows = 2
            + count("modelCalls")
            + count("duplicateModelCalls")
            + count("toolCalls")
            + duplicates
            + count("directToolSteps")
            + count("duplicateDirectToolSteps")
            + intents
            + raw_attempts.saturating_sub(1);
        known_main_rows <= main_records
            && count("directToolSteps") <= count("attempts") + count("unknownDirectIdentity")
            && (count("attempts") > 0 || count("modelCalls") == count("unknownModelIdentity"))
            && count("toolIntents") + unknown_intents <= intents
            && linked <= intents - unknown_intents - count("incompleteToolCalls")
            // An error or success can win deduplication. Every duplicate could be a result.
            && linked <= identified_tools - identified_failures + duplicates
            && linked <= matched_intents + duplicates
            && (linked == 0 || matched_intents > 0)
    }

    fn valid(&self, main_records: u64, proxy_records: u64, mutations: &Mutations) -> bool {
        if self.schema_version.0 != 1
            || !self.counts.has_keys(COUNTS, DIRECT)
            || !self.attempt.valid_stats(ATTEMPT, &[])
            || !self.model.valid_stats(MODEL, &[FIRST_TOKEN])
            || !self.tool.valid_stats(TOOL, &[])
            || !self.proxy_size.valid_stats(PROXY_SIZE, &[])
            || !self.gateway.valid_stats(GATEWAY, &[])
        {
            return false;
        }
        let count = |name| self.counts.0[name].0;
        let records = count("records");
        let attempts = count("attemptMeasurements");
        let models = count("modelCalls");
        let tools = count("toolCalls");
        let unknown_attempts = count("unknownAttemptIdentity");
        let unknown_tools = count("unknownToolIdentity");
        let intents = count("toolIntents");
        let incomplete_tools = count("incompleteToolCalls");
        let proxy = count("proxyObservations");
        let unknown_proxy = count("unknownProxyIdentity");
        let matched_calls = count("matchedMainProxyCalls");
        let proxy_size_coverage = |stage| self.proxy_size.0[stage].0.coverage();
        records == main_records + proxy_records
            && self.counts.0.iter().all(|(key, count)| {
                matches!(
                    key.as_str(),
                    "records"
                        | "proxyObservations"
                        | "unknownProxyIdentity"
                        | "unknownSizeStages"
                        | "matchedMainProxyCalls"
                        | "proxyCallsWithoutMain"
                ) || count.0 <= main_records
            })
            && count("malformedRecords") == 0
            && count("duplicateProxyObservations") == 0
            && unknown_attempts <= attempts
            && count("attempts") == count("incompleteAttempts") + (attempts - unknown_attempts)
            && count("partialAttemptMeasurements") <= attempts
            && count("modelFailures") <= models
            && count("asyncPreparationModelCalls") <= models
            && count("unknownModelIdentity") <= models
            && count("toolFailures") <= tools
            && unknown_tools <= tools
            && incomplete_tools <= intents
            && intents - incomplete_tools <= tools - unknown_tools
            && matched_calls + count("mainCallsWithoutProxy")
                == tools - unknown_tools + incomplete_tools
            && proxy <= proxy_records
            && unknown_proxy <= proxy
            && matched_calls + count("proxyCallsWithoutMain") <= proxy - unknown_proxy
            && self
                .counts
                .0
                .get("directToolSteps")
                .is_none_or(|steps| steps.0 > 0 && count("unknownDirectIdentity") <= steps.0)
            && self.valid_main_coverage(main_records, mutations)
            && self.attempt.covers(attempts)
            && ["attemptInclusiveNs", "activeNs"]
                .into_iter()
                .all(|key| self.attempt.0[key].0.unknown.0 >= count("partialAttemptMeasurements"))
            && self.model.covers(models)
            && self
                .model
                .0
                .get(FIRST_TOKEN)
                .is_none_or(|stat| stat.0.known.0 > 0)
            && self.tool.covers(tools)
            && self
                .proxy_size
                .0
                .values()
                .map(|stat| stat.0.coverage())
                .sum::<u64>()
                + count("unknownSizeStages")
                == proxy
            && self.gateway.covers(
                proxy_size_coverage("gateway_result") + proxy_size_coverage("failed_result"),
            )
    }
}

impl Envelope {
    fn valid(&self) -> bool {
        let main = &self.main.0;
        let mutations = &self.mutations.0;
        self.format == FORMAT
            && digest_name(&self.execution_sha256)
            && self.flow_sha256.as_deref().is_none_or(digest_name)
            && matches!(
                self.outcome.as_str(),
                "succeeded" | "failed" | "cancelled" | "partial" | "other"
            )
            && main.records.0 >= 2
            && main.valid()
            && self
                .proxy
                .as_ref()
                .is_none_or(|proxy| proxy.0.valid() && proxy.0.sha256 != main.sha256)
            && self.summary.0.valid(
                main.records.0,
                self.proxy.as_ref().map_or(0, |proxy| proxy.0.records.0),
                mutations,
            )
    }
}

pub(super) fn admitted(bytes: &[u8]) -> bool {
    bytes.len() <= MAX_BYTES
        && serde_json::from_slice::<Object<Envelope>>(bytes)
            .is_ok_and(|envelope| envelope.0.valid())
}
