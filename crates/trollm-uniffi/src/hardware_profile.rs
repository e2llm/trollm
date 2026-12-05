//! Bounded observations from one consenting worker in the Android app process.

use serde::Serialize;
use serde_json::{json, Map, Value};

#[derive(Clone, Copy, PartialEq, Eq, Serialize, uniffi::Enum)]
#[serde(rename_all = "kebab-case")]
pub enum DiagnosticAbi {
    Arm64V8a,
    ArmeabiV7a,
    Armeabi,
    X86,
    #[serde(rename = "x86_64")]
    X8664,
    Riscv64,
}

#[derive(uniffi::Record)]
pub struct DiagnosticHardwareInventory {
    pub supported_abis: Vec<DiagnosticAbi>,
    pub advertised_gles_version: Option<u32>,
    pub advertised_vulkan_version: Option<u32>,
}

#[derive(Default, uniffi::Record)]
pub struct DiagnosticHardwareSample {
    pub process_pss_kib: Option<u32>,
    pub thermal_status: Option<u32>,
    pub process_cpu_time_ms: Option<u64>,
    pub process_peak_rss_kib: Option<u64>,
    pub system_available_bytes: Option<u64>,
    pub system_total_bytes: Option<u64>,
    pub system_low_memory: Option<bool>,
    pub battery_charge_counter_microampere_hours: Option<i32>,
    pub battery_energy_counter_nanowatt_hours: Option<i64>,
    pub battery_charging: Option<bool>,
    pub battery_plugged: Option<bool>,
    pub battery_temperature_deci_c: Option<i32>,
    pub battery_voltage_millivolts: Option<u32>,
    pub battery_current_microamperes: Option<i32>,
    pub thermal_headroom: Option<f32>,
    pub inventory: Option<DiagnosticHardwareInventory>,
}

impl DiagnosticHardwareSample {
    /// Each reading belongs to this poll. Never carry an old sensor value
    /// forward to another timestamp when Android skips or declines a reading.
    pub(crate) fn sensors(&self) -> Option<Value> {
        let mut readings = Map::new();
        if let Some(value) = self.battery_temperature_deci_c.filter(|v| *v != i32::MIN) {
            readings.insert("batteryTemperatureDeciC".into(), json!(value));
        }
        if let Some(value) = self.battery_voltage_millivolts.filter(|v| *v > 0) {
            readings.insert("batteryVoltageMillivolts".into(), json!(value));
        }
        if let Some(value) = self.battery_current_microamperes.filter(|v| *v != i32::MIN) {
            readings.insert("batteryCurrentMicroamperes".into(), json!(value));
        }
        if let Some(value) = self.thermal_headroom.filter(|v| v.is_finite() && *v >= 0.0) {
            readings.insert("thermalHeadroom".into(), json!(value));
        }
        (!readings.is_empty()).then_some(Value::Object(readings))
    }
}

#[derive(Clone, Copy, Serialize)]
#[serde(rename_all = "camelCase")]
struct Point<T> {
    offset_ms: u64,
    value: T,
}

#[derive(Serialize)]
struct Span<T> {
    first: Point<T>,
    last: Point<T>,
}

impl<T: Copy> Span<T> {
    fn new(point: Point<T>) -> Self {
        Self {
            first: point,
            last: point,
        }
    }

    fn record(span: &mut Option<Self>, point: Point<T>) {
        span.get_or_insert_with(|| Self::new(point)).last = point;
    }
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
struct ProcessCpuTime {
    #[serde(flatten)]
    span: Span<u64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    delta_ms: Option<u64>,
    #[serde(skip)]
    monotonic: bool,
}

impl ProcessCpuTime {
    fn record(&mut self, point: Point<u64>) {
        self.monotonic &= point.value >= self.span.last.value;
        self.span.last = point;
        self.delta_ms = (self.monotonic && point.offset_ms > self.span.first.offset_ms)
            .then(|| point.value - self.span.first.value);
    }
}

#[derive(Serialize)]
struct ThermalStatus {
    #[serde(flatten)]
    span: Span<u32>,
    max: Point<u32>,
}

#[derive(Default, Serialize)]
#[serde(rename_all = "camelCase")]
struct SystemMemory {
    #[serde(skip_serializing_if = "Option::is_none")]
    total_bytes: Option<Span<u64>>,
    #[serde(skip_serializing_if = "Option::is_none")]
    available_bytes: Option<Span<u64>>,
    #[serde(skip_serializing_if = "Option::is_none")]
    min_available_bytes: Option<Point<u64>>,
    #[serde(skip_serializing_if = "Option::is_none")]
    low_memory_observed: Option<bool>,
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
struct PowerState {
    #[serde(flatten)]
    span: Span<bool>,
    observed_samples: usize,
    changed_while_observed: bool,
}

impl PowerState {
    fn record(state: &mut Option<Self>, point: Point<bool>) {
        let state = state.get_or_insert_with(|| Self {
            span: Span::new(point),
            observed_samples: 0,
            changed_while_observed: false,
        });
        state.changed_while_observed |= point.value != state.span.last.value;
        state.span.last = point;
        state.observed_samples += 1;
    }
}

#[derive(Default, Serialize)]
#[serde(rename_all = "camelCase")]
struct Battery {
    #[serde(skip_serializing_if = "Option::is_none")]
    charge_counter_microampere_hours: Option<Span<i32>>,
    #[serde(skip_serializing_if = "Option::is_none")]
    energy_counter_nanowatt_hours: Option<Span<i64>>,
    #[serde(skip_serializing_if = "Option::is_none")]
    charging: Option<PowerState>,
    #[serde(skip_serializing_if = "Option::is_none")]
    plugged: Option<PowerState>,
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
struct Inventory {
    #[serde(skip_serializing_if = "Vec::is_empty")]
    supported_abis: Vec<DiagnosticAbi>,
    #[serde(skip_serializing_if = "Vec::is_empty")]
    cpu_features: Vec<&'static str>,
    #[serde(skip_serializing_if = "Option::is_none")]
    advertised_gles_version: Option<u32>,
    #[serde(skip_serializing_if = "Option::is_none")]
    advertised_vulkan_version: Option<u32>,
    #[serde(skip_serializing_if = "Vec::is_empty")]
    compiled_runtimes: Vec<&'static str>,
}

impl From<DiagnosticHardwareInventory> for Inventory {
    fn from(value: DiagnosticHardwareInventory) -> Self {
        let mut abis = Vec::new();
        for abi in value.supported_abis {
            if !abis.contains(&abi) {
                abis.push(abi);
            }
        }
        Self {
            supported_abis: abis,
            cpu_features: cpu_features(),
            advertised_gles_version: value
                .advertised_gles_version
                .filter(|version| *version != 0),
            advertised_vulkan_version: value
                .advertised_vulkan_version
                .filter(|version| *version != 0),
            compiled_runtimes: [
                (cfg!(feature = "llama"), "llama-cpp"),
                (cfg!(feature = "bitnet"), "bitnet-i2s"),
                (cfg!(all(feature = "stub", not(feature = "llama"))), "stub"),
            ]
            .into_iter()
            .filter_map(|(built, name)| built.then_some(name))
            .collect(),
        }
    }
}

#[cfg(all(target_os = "android", target_arch = "aarch64"))]
fn cpu_features() -> Vec<&'static str> {
    use std::arch::is_aarch64_feature_detected as has_feature;
    [
        (has_feature!("neon"), "neon"),
        (has_feature!("fp16"), "fp16"),
        (has_feature!("dotprod"), "dotprod"),
        (has_feature!("i8mm"), "i8mm"),
        (has_feature!("sve"), "sve"),
        (has_feature!("sve2"), "sve2"),
    ]
    .into_iter()
    .filter_map(|(available, name)| available.then_some(name))
    .collect()
}

#[cfg(not(all(target_os = "android", target_arch = "aarch64")))]
fn cpu_features() -> Vec<&'static str> {
    Vec::new()
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
pub(crate) struct HardwareProfile {
    format: &'static str,
    sample_count: usize,
    first_offset_ms: u64,
    last_offset_ms: u64,
    #[serde(skip_serializing_if = "Option::is_none")]
    process_cpu_time_ms: Option<ProcessCpuTime>,
    #[serde(rename = "processPeakRssKiB", skip_serializing_if = "Option::is_none")]
    process_peak_rss_kib: Option<Point<u64>>,
    #[serde(skip_serializing_if = "Option::is_none")]
    system_memory: Option<SystemMemory>,
    #[serde(skip_serializing_if = "Option::is_none")]
    thermal_status: Option<ThermalStatus>,
    #[serde(skip_serializing_if = "Option::is_none")]
    battery: Option<Battery>,
    #[serde(skip_serializing_if = "Option::is_none")]
    inventory: Option<Inventory>,
}

impl HardwareProfile {
    pub(crate) fn new(offset_ms: u64) -> Self {
        Self {
            format: "trollm.android-hardware-profile.v1",
            sample_count: 0,
            first_offset_ms: offset_ms,
            last_offset_ms: offset_ms,
            process_cpu_time_ms: None,
            process_peak_rss_kib: None,
            system_memory: None,
            thermal_status: None,
            battery: None,
            inventory: None,
        }
    }

    pub(crate) fn record(&mut self, offset_ms: u64, sample: DiagnosticHardwareSample) {
        self.sample_count += 1;
        self.last_offset_ms = offset_ms;

        if let Some(value) = sample.process_cpu_time_ms {
            let point = Point { offset_ms, value };
            self.process_cpu_time_ms
                .get_or_insert_with(|| ProcessCpuTime {
                    span: Span::new(point),
                    delta_ms: None,
                    monotonic: true,
                })
                .record(point);
        }
        if let Some(value) = sample.process_peak_rss_kib {
            self.process_peak_rss_kib = Some(Point { offset_ms, value });
        }
        if let Some(value) = sample.thermal_status.filter(|value| *value <= 6) {
            let point = Point { offset_ms, value };
            let status = self.thermal_status.get_or_insert_with(|| ThermalStatus {
                span: Span::new(point),
                max: point,
            });
            status.span.last = point;
            if value > status.max.value {
                status.max = point;
            }
        }
        self.record_system_memory(offset_ms, &sample);
        self.record_battery(offset_ms, &sample);
        if let Some(inventory) = sample.inventory {
            self.inventory.get_or_insert_with(|| inventory.into());
        }
    }

    fn record_system_memory(&mut self, offset_ms: u64, sample: &DiagnosticHardwareSample) {
        if let Some(value) = sample.system_total_bytes.filter(|total| *total != 0) {
            let memory = self.system_memory.get_or_insert_with(SystemMemory::default);
            Span::record(&mut memory.total_bytes, Point { offset_ms, value });
        }
        if let Some(value) = sample.system_available_bytes {
            let memory = self.system_memory.get_or_insert_with(SystemMemory::default);
            let point = Point { offset_ms, value };
            Span::record(&mut memory.available_bytes, point);
            if memory
                .min_available_bytes
                .is_none_or(|min| value < min.value)
            {
                memory.min_available_bytes = Some(point);
            }
        }
        if let Some(value) = sample.system_low_memory {
            let memory = self.system_memory.get_or_insert_with(SystemMemory::default);
            memory.low_memory_observed = Some(memory.low_memory_observed.unwrap_or(false) || value);
        }
    }

    fn record_battery(&mut self, offset_ms: u64, sample: &DiagnosticHardwareSample) {
        if let Some(value) = sample
            .battery_charge_counter_microampere_hours
            .filter(|value| *value != i32::MIN)
        {
            let battery = self.battery.get_or_insert_with(Battery::default);
            Span::record(
                &mut battery.charge_counter_microampere_hours,
                Point { offset_ms, value },
            );
        }
        if let Some(value) = sample
            .battery_energy_counter_nanowatt_hours
            .filter(|value| *value != i64::MIN)
        {
            let battery = self.battery.get_or_insert_with(Battery::default);
            Span::record(
                &mut battery.energy_counter_nanowatt_hours,
                Point { offset_ms, value },
            );
        }
        if let Some(value) = sample.battery_charging {
            let battery = self.battery.get_or_insert_with(Battery::default);
            PowerState::record(&mut battery.charging, Point { offset_ms, value });
        }
        if let Some(value) = sample.battery_plugged {
            let battery = self.battery.get_or_insert_with(Battery::default);
            PowerState::record(&mut battery.plugged, Point { offset_ms, value });
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::{json, to_value};

    #[test]
    fn sensor_poll_keeps_measured_zeros_and_omits_unavailable_values() {
        let mut sample = DiagnosticHardwareSample {
            battery_temperature_deci_c: Some(0),
            battery_current_microamperes: Some(-125_000),
            battery_voltage_millivolts: Some(4012),
            thermal_headroom: Some(1.25),
            ..Default::default()
        };
        assert_eq!(
            sample.sensors(),
            Some(json!({
                "batteryTemperatureDeciC": 0, "batteryCurrentMicroamperes": -125000,
                "batteryVoltageMillivolts": 4012, "thermalHeadroom": 1.25
            }))
        );
        sample.battery_temperature_deci_c = Some(i32::MIN);
        sample.battery_current_microamperes = Some(i32::MIN);
        sample.battery_voltage_millivolts = Some(0);
        sample.thermal_headroom = Some(f32::NAN);
        assert!(sample.sensors().is_none());
    }

    #[test]
    fn hardware_profile_uses_each_readings_own_observed_interval() {
        let mut profile = HardwareProfile::new(5);
        profile.record(
            5,
            DiagnosticHardwareSample {
                process_peak_rss_kib: Some(1024),
                system_total_bytes: Some(4096),
                system_available_bytes: Some(1024),
                system_low_memory: Some(false),
                thermal_status: Some(0),
                battery_energy_counter_nanowatt_hours: Some(i64::MIN),
                battery_charge_counter_microampere_hours: Some(i32::MIN),
                ..Default::default()
            },
        );
        profile.record(
            10,
            DiagnosticHardwareSample {
                process_cpu_time_ms: Some(100),
                process_peak_rss_kib: Some(2048),
                system_available_bytes: Some(0),
                system_low_memory: Some(true),
                thermal_status: Some(4),
                battery_charge_counter_microampere_hours: Some(0),
                battery_plugged: Some(false),
                ..Default::default()
            },
        );
        profile.record(
            20,
            DiagnosticHardwareSample {
                process_cpu_time_ms: Some(130),
                system_total_bytes: Some(4096),
                system_available_bytes: Some(256),
                system_low_memory: Some(false),
                thermal_status: Some(4),
                battery_energy_counter_nanowatt_hours: Some(0),
                battery_charge_counter_microampere_hours: Some(-45),
                battery_charging: Some(false),
                battery_plugged: Some(true),
                ..Default::default()
            },
        );
        profile.record(
            30,
            DiagnosticHardwareSample {
                thermal_status: Some(2),
                battery_energy_counter_nanowatt_hours: Some(-80),
                battery_plugged: Some(false),
                ..Default::default()
            },
        );
        profile.record(
            40,
            DiagnosticHardwareSample {
                thermal_status: Some(7),
                ..Default::default()
            },
        );
        assert_eq!(
            to_value(profile).unwrap(),
            json!({
                "format": "trollm.android-hardware-profile.v1",
                "sampleCount": 5,
                "firstOffsetMs": 5,
                "lastOffsetMs": 40,
                "processCpuTimeMs": {
                    "first": {"offsetMs": 10, "value": 100},
                    "last": {"offsetMs": 20, "value": 130},
                    "deltaMs": 30
                },
                "processPeakRssKiB": {"offsetMs": 10, "value": 2048},
                "systemMemory": {
                    "totalBytes": {
                        "first": {"offsetMs": 5, "value": 4096},
                        "last": {"offsetMs": 20, "value": 4096}
                    },
                    "availableBytes": {
                        "first": {"offsetMs": 5, "value": 1024},
                        "last": {"offsetMs": 20, "value": 256}
                    },
                    "minAvailableBytes": {"offsetMs": 10, "value": 0},
                    "lowMemoryObserved": true,
                },
                "thermalStatus": {
                    "first": {"offsetMs": 5, "value": 0},
                    "max": {"offsetMs": 10, "value": 4},
                    "last": {"offsetMs": 30, "value": 2}
                },
                "battery": {
                    "chargeCounterMicroampereHours": {
                        "first": {"offsetMs": 10, "value": 0},
                        "last": {"offsetMs": 20, "value": -45}
                    },
                    "energyCounterNanowattHours": {
                        "first": {"offsetMs": 20, "value": 0},
                        "last": {"offsetMs": 30, "value": -80}
                    },
                    "charging": {
                        "observedSamples": 1, "changedWhileObserved": false,
                        "first": {"offsetMs": 20, "value": false},
                        "last": {"offsetMs": 20, "value": false}
                    },
                    "plugged": {
                        "observedSamples": 3, "changedWhileObserved": true,
                        "first": {"offsetMs": 10, "value": false},
                        "last": {"offsetMs": 30, "value": false}
                    }
                }
            })
        );
    }

    #[test]
    fn cpu_delta_requires_distinct_offsets_and_no_counter_regression() {
        let mut profile = HardwareProfile::new(10);
        let record = |profile: &mut HardwareProfile, offset_ms, value| {
            profile.record(
                offset_ms,
                DiagnosticHardwareSample {
                    process_cpu_time_ms: Some(value),
                    ..Default::default()
                },
            );
            to_value(&profile.process_cpu_time_ms).unwrap()
        };
        assert!(record(&mut profile, 10, 50).get("deltaMs").is_none());
        assert!(record(&mut profile, 10, 50).get("deltaMs").is_none());
        assert_eq!(record(&mut profile, 20, 50)["deltaMs"], 0);
        assert!(record(&mut profile, 30, 20).get("deltaMs").is_none());
        assert!(record(&mut profile, 40, 60).get("deltaMs").is_none());
    }

    #[test]
    fn inventory_retains_only_recognized_abis_once() {
        let mut profile = HardwareProfile::new(10);
        profile.record(
            10,
            DiagnosticHardwareSample {
                inventory: Some(DiagnosticHardwareInventory {
                    supported_abis: vec![
                        DiagnosticAbi::Arm64V8a,
                        DiagnosticAbi::Arm64V8a,
                        DiagnosticAbi::X8664,
                    ],
                    advertised_gles_version: Some(0),
                    advertised_vulkan_version: Some(4194304),
                }),
                ..Default::default()
            },
        );
        let report = to_value(profile).unwrap();
        assert_eq!(
            report["inventory"]["supportedAbis"],
            json!(["arm64-v8a", "x86_64"])
        );
        assert_eq!(report["inventory"]["advertisedVulkanVersion"], 4194304);
        assert!(report["inventory"].get("advertisedGlesVersion").is_none());
        assert!(report.get("battery").is_none());
    }
}
