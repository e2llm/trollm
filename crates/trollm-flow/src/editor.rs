//! Editing intentionally supports a subset of the executable contract.
//! The archive is the authority. Browser state can supply values for the
//! fields below, never a new graph, grant, asset URL, template or file path.
use crate::{
    archive::{self, Files, MANIFEST_NAME},
    plan::{hex_sha256, ExecutionPlan, NodeKind, Transition},
    registry::{OutputSpec, OutputType, TaskCompletion, TaskRegistry},
    tar, template, validate,
};
use anyhow::{ensure, Context, Result};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::collections::BTreeMap;

pub const MAX_EDIT_BYTES: usize = 2 * 1024 * 1024;
const INPUT: &str = "{{ user_input }}";
const MARKER: &str = "# trollm dependencies sha256 ";

/// Each asset is an immutable, reviewed download, separate from sampling.
#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields, rename_all = "camelCase")]
pub struct Model {
    pub label: String,
    #[serde(default = "llama")]
    pub engine: String,
    pub url: String,
    pub sha256: String,
    pub size_bytes: u64,
    pub ctx: u32,
    #[serde(default = "temperature")]
    pub temperature: f64,
    #[serde(default = "top_p")]
    pub top_p: f64,
}

fn llama() -> String {
    "llamaCpp".into()
}
fn temperature() -> f64 {
    0.2
}
fn top_p() -> f64 {
    0.95
}

pub fn catalogue() -> Vec<Model> {
    serde_json::from_str(include_str!("models.json")).expect("checked model catalogue")
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields, rename_all = "camelCase")]
pub struct Settings {
    pub title: String,
    pub description: String,
    pub label: String,
    pub placeholder: String,
    pub before: String,
    pub after: String,
    pub model: String,
    pub ctx: u32,
    pub temperature: f64,
    pub top_p: f64,
    pub max_output_tokens: u32,
    pub generation_timeout_s: Option<u64>,
    pub timeout_s: u64,
    pub max_tokens_total: u64,
}

impl Settings {
    fn prompt(&self) -> Result<String> {
        ensure!(
            self.before.len() + self.after.len() <= 64 * 1024,
            "Instructions exceed 64 KiB."
        );
        ensure!(
            !self.before.trim().is_empty() || !self.after.trim().is_empty(),
            "Write an instruction for the model."
        );
        ensure!(
            !self.before.contains("{{")
                && !self.after.contains("{{")
                && !self.before.ends_with('{'),
            "Use the protected User input field for the only template binding."
        );
        Ok(format!("{}{INPUT}{}", self.before, self.after))
    }

    pub fn preview(&self, sample: &str) -> Result<String> {
        ensure!(sample.len() <= 48 * 1024, "Use a sample of at most 48 KiB.");
        Ok(template::render(&self.prompt()?, &Value::Null, sample)?)
    }

    fn checked_model(&self) -> Result<Model> {
        let mut model = catalogue()
            .into_iter()
            .find(|m| m.sha256 == self.model)
            .context("Choose a pinned model from this catalogue.")?;
        ensure!(
            (512..=model.ctx).contains(&self.ctx),
            "Choose a supported context size."
        );
        ensure!(
            (0.0..=2.0).contains(&self.temperature) && self.top_p > 0.0 && self.top_p <= 1.0,
            "Temperature must be 0–2 and top P must be above 0 and at most 1."
        );
        ensure!(
            (1..=2048).contains(&self.max_output_tokens)
                && self.max_output_tokens <= self.ctx
                && u64::from(self.max_output_tokens) <= self.max_tokens_total,
            "The output limit must fit the context, run budget and 2,048 token maximum."
        );
        ensure!(
            (1..=86400).contains(&self.timeout_s)
                && self
                    .generation_timeout_s
                    .is_none_or(|v| (1..=600).contains(&v) && v <= self.timeout_s),
            "Check the run and generation time limits."
        );
        ensure!(
            self.max_tokens_total <= 1_000_000,
            "The run token limit is too high."
        );
        ensure!(
            !self.title.trim().is_empty() && !self.label.trim().is_empty(),
            "Give the flow a title and its input a label."
        );
        ensure!(
            self.title.len() <= 512
                && self.label.len() <= 512
                && self.description.len() <= 4096
                && self.placeholder.len() <= 4096,
            "Shorten the title, description or input fields."
        );
        model.ctx = self.ctx;
        model.temperature = self.temperature;
        model.top_p = self.top_p;
        Ok(model)
    }
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields, rename_all = "camelCase")]
struct TextSetup {
    format: String,
    title: String,
    description: Option<String>,
    input: Option<TextInput>,
    models: BTreeMap<String, Model>,
    #[serde(default)]
    connections: BTreeMap<String, Value>,
    sharing: Option<Value>,
    diagnostic_capture: Option<String>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct TextInput {
    label: String,
    placeholder: Option<String>,
}

fn sharing(limit: u64) -> Value {
    json!({"version":1,"receive":[{"as":"text","input":"$text","maxBytes":limit,"maxItems":1,"mimeTypes":["text/plain"]}],
        "send":[{"mimeType":"text/plain","source":"report"}]})
}

impl TextSetup {
    fn check(&self, slot: &str, ctx: u32) -> Result<&Model> {
        ensure!(
            self.connections.is_empty() && self.models.len() == 1 && self.models.contains_key(slot),
            "A copy needs one model and no connections."
        );
        ensure!(
            matches!(
                self.format.as_str(),
                "trollm.flow-setup.v1" | "trollm.flow-setup.v2"
            ),
            "Unsupported setup format."
        );
        if let Some(s) = &self.sharing {
            let limit = s["receive"][0]["maxBytes"].as_u64().unwrap_or(0);
            ensure!(
                self.format == "trollm.flow-setup.v2"
                    && (1..=49152).contains(&limit)
                    && *s == sharing(limit),
                "Only plain text sharing can be edited."
            );
        }
        ensure!(
            matches!(
                self.diagnostic_capture.as_deref(),
                None | Some("off" | "receipts" | "content")
            ),
            "Unknown capture setting."
        );
        let model = &self.models[slot];
        ensure!(model.ctx == ctx && !model.label.trim().is_empty() && catalogue().iter().any(|m| m.sha256 == model.sha256 && m.size_bytes == model.size_bytes && m.url == model.url && m.engine == model.engine), "This model is outside the editor catalogue. Review the source to change the model pin.");
        Ok(model)
    }
}

/// Personal IDs are chosen once per copy with 128 bits from the host RNG.
/// The number shown to the user is never used as an installation address.
pub fn personal_id(id: &str) -> bool {
    id.strip_prefix("personal-").is_some_and(|s| {
        s.len() == 32
            && s.bytes()
                .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
    })
}

/// Identifies a root which claims an editor dependency pin. This classification
/// is only for isolating unregistered or damaged copies during discovery; use
/// open() to verify the actual dependency pin and complete editor contract.
pub fn has_personal_marker(source: &[u8]) -> bool {
    source.starts_with(MARKER.as_bytes())
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
pub struct Document {
    pub id: String,
    pub version: u32,
    pub revision: String,
    pub personal: bool,
    pub settings: Settings,
    pub step: String,
    pub slot: String,
    pub share_limit: Option<u64>,
    #[serde(skip)]
    plan: Value,
    #[serde(skip)]
    registry: Value,
    #[serde(skip)]
    setup: Value,
    #[serde(skip)]
    task_key: String,
    #[serde(skip)]
    original: Vec<u8>,
}

fn dependency_pin(files: &Files<'_>, root: &str) -> Result<String> {
    let inventory: BTreeMap<_, _> = files
        .iter()
        .filter(|(p, _)| *p != root && *p != MANIFEST_NAME)
        .map(|(p, b)| (p, hex_sha256(b)))
        .collect();
    Ok(format!(
        "{MARKER}{}\n",
        hex_sha256(&serde_json::to_vec(&inventory)?)
    ))
}

fn read<'a>(files: &Files<'a>, path: &str) -> Result<&'a str> {
    ensure!(
        tar::sanitize_path(path)? == path,
        "Unsafe bundle reference."
    );
    Ok(std::str::from_utf8(files.get(path).context(
        "Referenced file is missing from this bundle.",
    )?)?)
}

pub fn open(bytes: &[u8]) -> Result<Document> {
    ensure!(
        bytes.len() <= MAX_EDIT_BYTES,
        "Use Flow Review for packages over 2 MiB."
    );
    let entries = tar::extract(bytes)?;
    let (manifest, files) = archive::verify(&entries)?;
    let root = &manifest.entry_flow;
    let registry = &manifest.task_registry;
    ensure!(
        root.ends_with(".flow.yaml")
            && !root.contains('/')
            && registry.ends_with(".tasks.yaml")
            && !registry.contains('/'),
        "Use root-level plan and task files for editing."
    );
    let source = read(&files, root)?;
    let task_source = read(&files, registry)?;
    let plan = ExecutionPlan::from_yaml_str(source)?;
    let tasks = TaskRegistry::from_yaml_str(task_source, ".")?;
    ensure!(
        plan.nodes.len() == 2
            && plan.models.len() == 1
            && plan.mcp.servers.is_empty()
            && plan.mcp.policies.is_empty()
            && plan.exports.is_none()
            && tasks.tasks.len() == 1,
        "Review only. Editing requires one model step, a successful end and no tools."
    );
    validate::validate_plan(&plan)?;
    validate::validate_authoring_provenance(&plan, &tasks)?;
    validate::validate_with_prompts(&plan, &tasks, &|task| {
        read(&files, task.prompt_path().context("Expected a prompt.")?).map(drop)
    })?;
    let node = &plan.nodes[&plan.entry_step];
    ensure!(node.kind==NodeKind::Task && node.verify.is_none() && node.outputs.is_none() && node.on_error.is_none() && node.prompt_supplement.is_none()
        && matches!(&node.on_verified,Some(Transition::Node(id)) if plan.nodes.get(id).is_some_and(|end|end.kind==NodeKind::End && end.outcome.as_deref()==Some("succeeded"))),
        "Review only. Keep branching, extra bindings, supplements and recovery in the authored source.");
    let task_key = node.task_ref.clone().context("Expected a model task.")?;
    let task = tasks
        .task(&task_key)
        .context("Referenced task is missing.")?;
    let slot = task
        .model_slot()
        .context("Review only. Direct tool tasks are read-only.")?
        .to_owned();
    ensure!(
        slot.as_bytes()
            .first()
            .is_some_and(u8::is_ascii_alphanumeric)
            && slot
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'-' | b'_')),
        "Unsupported model slot."
    );
    ensure!(
        task.tools.is_empty()
            && task.completion == TaskCompletion::ModelProse
            && task.tool_arguments.is_none()
            && task.mutations.is_none()
            && task.loop_spec.as_ref().is_none_or(|l| l.max_steps == 1)
            && task.output_contract.outputs.len() == 1
            && task.output_contract.require_artifact_complete.is_empty()
            && matches!(
                task.output_contract.outputs.values().next(),
                Some(OutputSpec::FromModel {
                    type_: OutputType::Prose,
                    schema: None,
                    ..
                })
            ),
        "Review only. The task must return one prose result without tools."
    );
    let prompt_path = task
        .prompt_path()
        .context("The model task needs a prompt.")?;
    let prompt = read(&files, prompt_path)?;
    let (before, rest) = prompt
        .split_once("{{")
        .context("The prompt needs a User input binding.")?;
    let (key, after) = rest
        .split_once("}}")
        .context("Incomplete User input binding.")?;
    ensure!(
        key.trim() == "user_input" && !after.contains("{{"),
        "Review only. The prompt must have exactly one User input binding."
    );
    let ctx = plan.models[&slot].ctx;
    let setup = if let Some(pin) = &plan.setup {
        let text = read(&files, &pin.path)?;
        ensure!(
            hex_sha256(text.as_bytes()) == pin.sha256,
            "Setup checksum does not match the plan."
        );
        serde_json::from_str::<Value>(text)?
    } else {
        let mut default = catalogue().remove(0);
        default.ctx = ctx;
        json!({"format":"trollm.flow-setup.v2","title":plan.id,"models":{ &slot: default },"sharing":sharing(8192)})
    };
    let allowed = [
        root.as_str(),
        registry.as_str(),
        prompt_path,
        MANIFEST_NAME,
        plan.setup.as_ref().map_or("", |r| r.path.as_str()),
    ];
    ensure!(
        files.len() == if plan.setup.is_some() { 5 } else { 4 }
            && files.keys().all(|p| allowed.contains(&p.as_str())),
        "Review only. Additional files or shared sources require source editing."
    );
    let descriptor: TextSetup = serde_json::from_value(setup.clone())
        .context("Review only. This flow needs a more complex setup.")?;
    let model = descriptor.check(&slot, ctx)?;
    let settings = Settings {
        title: descriptor.title.clone(),
        description: descriptor.description.clone().unwrap_or_default(),
        label: descriptor
            .input
            .as_ref()
            .map_or_else(|| "Text".into(), |i| i.label.clone()),
        placeholder: descriptor
            .input
            .as_ref()
            .and_then(|i| i.placeholder.clone())
            .unwrap_or_default(),
        before: before.into(),
        after: after.into(),
        model: model.sha256.clone(),
        ctx,
        temperature: model.temperature,
        top_p: model.top_p,
        max_output_tokens: task.max_output_tokens.unwrap_or(2048),
        generation_timeout_s: task.generation_timeout_s,
        timeout_s: plan.limits.timeout_s,
        max_tokens_total: plan.limits.max_tokens_total,
    };
    settings.checked_model()?;
    settings.prompt()?;
    let personal = personal_id(&plan.id) && source.starts_with(&dependency_pin(&files, root)?);
    Ok(Document {
        id: plan.id,
        version: plan.version,
        revision: hex_sha256(files[MANIFEST_NAME]),
        personal,
        settings,
        step: plan.entry_step,
        slot,
        share_limit: setup
            .pointer("/sharing/receive/0/maxBytes")
            .and_then(Value::as_u64),
        plan: serde_yaml::from_str(source)?,
        registry: serde_yaml::from_str(task_source)?,
        setup,
        task_key,
        original: bytes.to_vec(),
    })
}

impl Document {
    /// Re-validate the original bytes on every request. Unchanged downloads
    /// are byte-identical. A new copy gets version 1, an edit advances once.
    pub fn export(&self, id: &str, settings: &Settings) -> Result<Vec<u8>> {
        ensure!(personal_id(id), "Create a personal copy before exporting.");
        let version = if id == self.id {
            ensure!(self.personal, "Make a copy of this imported flow first.");
            if *settings == self.settings {
                return Ok(self.original.clone());
            }
            self.version
                .checked_add(1)
                .context("Version limit reached. Make a copy.")?
        } else {
            1
        };
        let model = settings.checked_model()?;
        let prompt = settings.prompt()?;
        let mut setup = self.setup.clone();
        setup["title"] = json!(settings.title);
        setup["description"] = json!(settings.description);
        setup["input"] = json!({"label":settings.label,"placeholder":settings.placeholder});
        setup["models"][&self.slot] = json!(model);
        let setup_bytes = serde_json::to_vec_pretty(&setup)?;

        let mut registry = self.registry.clone();
        registry["id"] = json!(id);
        registry["version"] = json!(version);
        let task = &mut registry["tasks"][&self.task_key];
        task["prompt"] = json!("prompts/instructions.md");
        task["maxOutputTokens"] = json!(settings.max_output_tokens);
        if let Some(limit) = settings.generation_timeout_s {
            task["generationTimeoutS"] = json!(limit)
        } else {
            task.as_object_mut()
                .context("Missing model task.")?
                .remove("generationTimeoutS");
        }
        let registry_bytes = serde_yaml::to_string(&registry)?;
        let root = format!("{id}.flow.yaml");
        let tasks = format!("{id}.tasks.yaml");
        let mut files = Files::from([
            (tasks.clone(), registry_bytes.as_bytes()),
            ("setup.json".into(), setup_bytes.as_slice()),
            ("prompts/instructions.md".into(), prompt.as_bytes()),
        ]);
        let mut plan = self.plan.clone();
        plan["id"] = json!(id);
        plan["version"] = json!(version);
        plan["models"][&self.slot]["ctx"] = json!(settings.ctx);
        plan["limits"]["timeoutS"] = json!(settings.timeout_s);
        plan["limits"]["maxTokensTotal"] = json!(settings.max_tokens_total);
        plan["setup"] = json!({"path":"setup.json","sha256":hex_sha256(&setup_bytes)});
        // Legacy manual installers address the *root bytes*. Commit the sorted
        // dependency hashes in a YAML comment so divergent offline edits never
        // collide, without changing any v1 fields or the registry-linked prompt.
        let plan_bytes = dependency_pin(&files, &root)? + &serde_yaml::to_string(&plan)?;
        files.insert(root.clone(), plan_bytes.as_bytes());
        let bundle = archive::pack(&files, &root, &tasks)?;
        let reopened = open(&bundle)?;
        ensure!(
            reopened.personal && reopened.settings == *settings,
            "Could not verify the exported copy."
        );
        Ok(bundle)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const STARTER: &[u8] =
        include_bytes!("../../../apps/android/app/src/main/assets/flows/text-summary.tar");
    const ID: &str = "personal-0123456789abcdef0123456789abcdef";

    #[test]
    fn catalogue_pins_match_the_checked_in_starters() {
        let setup: Value = serde_json::from_str(include_str!(
            "../../../flows/starters/check-total/setup.json"
        ))
        .unwrap();
        let models = catalogue();
        for (i, name) in ["coder", "reasoner"].iter().enumerate() {
            let mut expected = setup["models"][name].clone();
            expected["engine"] = json!("llamaCpp");
            assert_eq!(json!(models[i]), expected);
        }
    }

    #[test]
    fn independent_revisions_reopen_and_repeat_exactly() {
        let doc = open(STARTER).unwrap();
        assert!(!doc.personal);
        let mut s = doc.settings.clone();
        s.title = "Meeting action items".into();
        s.before = "List the owners and deadlines. Use “unspecified” for missing facts.\n".into();
        s.model = catalogue()[1].sha256.clone();
        s.ctx = 3072;
        s.max_output_tokens = 256;
        s.generation_timeout_s = Some(45);
        let sample = "Ana owns this. {{ secret }}";
        assert_eq!(
            s.preview(sample).unwrap(),
            format!("{}{sample}{}", s.before, s.after)
        );
        let bytes = doc.export(ID, &s).unwrap();
        assert!(bytes == doc.export(ID, &s).unwrap());
        let saved = open(&bytes).unwrap();
        assert!(saved.personal);
        assert_eq!(saved.version, 1);
        assert_eq!(saved.share_limit, Some(8192));
        assert_eq!(saved.settings, s);
        assert!(saved.export(ID, &saved.settings).unwrap() == bytes);
        assert!(!String::from_utf8_lossy(&bytes).contains(sample));
        let revision = |before: &str| {
            let mut edit = s.clone();
            edit.before = before.into();
            open(&saved.export(ID, &edit).unwrap()).unwrap()
        };
        let left = revision("Only deadlines\n");
        let right = revision("Only owners\n");
        assert_eq!(left.version, 2);
        assert_eq!(right.version, 2);
        assert_ne!(left.revision, right.revision);
        assert_ne!(left.revision, saved.revision);
        assert_eq!(left.id, right.id);
    }

    #[test]
    fn refuses_unsupported_or_modified_sources_and_untrusted_changes() {
        assert!(open(include_bytes!(
            "../../../apps/android/app/src/main/assets/flows/check-total.tar"
        ))
        .is_err());
        assert!(open(&vec![0; MAX_EDIT_BYTES + 1]).is_err());
        assert!(open(&STARTER[..100]).is_err());
        let mut bad = STARTER.to_vec();
        let pos = bad.windows(7).position(|s| s == b"Write a").unwrap();
        bad[pos] ^= 1;
        assert!(open(&bad).is_err());
        let doc = open(STARTER).unwrap();
        let mut s = doc.settings.clone();
        for id in ["text-summary", "../bad", "personal-abc"] {
            assert!(doc.export(id, &s).is_err());
        }
        s.after = "{{ user_input }}".into();
        assert!(doc.export(ID, &s).is_err());
        s.after = "{{ hidden }}".into();
        assert!(s.preview("test").is_err());
        s = doc.settings.clone();
        s.model = "unknown".into();
        assert!(doc.export(ID, &s).is_err());
        s = doc.settings.clone();
        s.ctx = 32768;
        assert!(doc.export(ID, &s).is_err());
        s = doc.settings.clone();
        s.max_output_tokens = 2049;
        assert!(doc.export(ID, &s).is_err());
    }
}
