//! Operator-pinned OpenAI-compatible prose inference. This adapter never
//! interprets provider tool calls or forwards request/response error bodies.

use crate::{
    FinishReason, GenerateRequest, GenerateResponse, GenerationDiagnostics, GenerationSettings,
    HostedGeneration, ModelDiagnosticError, ModelSlot,
};
use anyhow::{anyhow, bail, ensure, Context, Result};
use reqwest::{header::HeaderValue, redirect::Policy, Certificate, Client, Url};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{
    collections::BTreeMap,
    fs::{self, File},
    io::Read,
    path::{Path, PathBuf},
    time::{Duration, Instant},
};
use url::Host;

#[cfg(test)]
mod tests;

const PROFILE_ENV: &str = "TROLLM_DESKTOP_HOSTED_MODELS_FILE";
const MAX_PROFILE_BYTES: u64 = 256 * 1024;
const MAX_CA_BYTES: u64 = 256 * 1024;
const MAX_TOKEN_BYTES: u64 = 8 * 1024;
const MAX_PROMPT_BYTES: usize = 512 * 1024;
const MAX_GRAMMAR_BYTES: usize = 256 * 1024;
const MAX_RESPONSE_BYTES: usize = 256 * 1024;
const MAX_TIMEOUT_SECONDS: u64 = 120;

#[derive(Default, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct HostedProfiles {
    #[serde(default)]
    version: u32,
    flows: BTreeMap<String, BTreeMap<String, HostedProfile>>,
}

#[derive(Clone, Deserialize, Serialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct HostedProfile {
    endpoint: String,
    model: String,
    revision: String,
    token_file: Option<PathBuf>,
    ca_file: Option<PathBuf>,
    expected_system_fingerprint: Option<String>,
    #[serde(default)]
    tool_mode: HostedToolMode,
    #[serde(default = "default_temperature")]
    temperature: f64,
    #[serde(default = "default_top_p")]
    top_p: f64,
    #[serde(default = "default_timeout")]
    timeout_seconds: u64,
}

#[derive(Debug, Clone, PartialEq, Eq, Deserialize, Serialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct HostedPin {
    pub installation_sha256: String,
    pub profile_sha256: String,
    pub endpoint_sha256: String,
    pub model: String,
    pub revision: String,
    #[serde(default)]
    pub tool_mode: HostedToolMode,
}

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq, Deserialize, Serialize)]
#[serde(rename_all = "camelCase")]
pub enum HostedToolMode {
    #[default]
    Prose,
    LlamaCppGbnf,
}

fn default_temperature() -> f64 {
    0.2
}

fn default_top_p() -> f64 {
    0.95
}

fn default_timeout() -> u64 {
    60
}

fn sha256(bytes: &[u8]) -> String {
    format!("{:x}", Sha256::digest(bytes))
}

fn is_sha(value: &str) -> bool {
    value.len() == 64
        && value
            .bytes()
            .all(|byte| byte.is_ascii_digit() || (b'a'..=b'f').contains(&byte))
}

fn identifier(value: &str) -> bool {
    !value.is_empty()
        && value.len() <= 160
        && value
            .bytes()
            .all(|byte| byte.is_ascii_alphanumeric() || b"-_./:@".contains(&byte))
}

fn read_file(path: &Path, limit: u64, description: &'static str) -> Result<Vec<u8>> {
    ensure!(
        path.is_absolute(),
        "{description} requires an absolute path"
    );
    let unreadable = || anyhow!("{description} could not be read");
    // Projected Kubernetes volumes use symlinks to regular files.
    let meta = fs::metadata(path).map_err(|_| unreadable())?;
    ensure!(
        meta.is_file() && meta.len() <= limit,
        "invalid {description}"
    );
    let mut bytes = Vec::new();
    File::open(path)
        .map_err(|_| unreadable())?
        .take(limit + 1)
        .read_to_end(&mut bytes)
        .map_err(|_| unreadable())?;
    ensure!(bytes.len() as u64 <= limit, "invalid {description}");
    Ok(bytes)
}

impl HostedPin {
    pub fn validate(&self) -> Result<()> {
        ensure!(
            is_sha(&self.installation_sha256)
                && is_sha(&self.profile_sha256)
                && is_sha(&self.endpoint_sha256)
                && identifier(&self.model)
                && identifier(&self.revision),
            "invalid hosted model pin"
        );
        Ok(())
    }
}

impl HostedProfiles {
    pub fn from_environment() -> Result<Self> {
        let Some(path) = std::env::var_os(PROFILE_ENV) else {
            return Ok(Self::default());
        };
        let bytes = read_file(
            Path::new(&path),
            MAX_PROFILE_BYTES,
            "hosted model profiles file",
        )?;
        let profiles: Self = serde_json::from_slice(&bytes)
            .map_err(|_| anyhow!("invalid hosted model profiles JSON"))?;
        ensure!(
            profiles.version == 1,
            "unsupported hosted model profiles version"
        );
        for (installation, slots) in &profiles.flows {
            ensure!(
                is_sha(installation) && !slots.is_empty(),
                "invalid hosted installation identity"
            );
            for (slot, profile) in slots {
                ensure!(identifier(slot), "invalid hosted model slot");
                profile.validate()?;
            }
        }
        Ok(profiles)
    }

    pub fn is_empty(&self) -> bool {
        self.flows.is_empty()
    }

    pub fn for_installation(&self, installation: &str) -> Option<&BTreeMap<String, HostedProfile>> {
        self.flows.get(installation)
    }

    pub fn matches(&self, installation: &str, pins: &BTreeMap<String, HostedPin>) -> Result<()> {
        if pins.is_empty() {
            return Ok(());
        }
        let profiles = self
            .for_installation(installation)
            .context("original hosted model profiles are unavailable")?;
        for (slot, pin) in pins {
            let current = profiles
                .get(slot)
                .context("original hosted model slot is unavailable")?;
            ensure!(
                current.pin(installation)? == *pin,
                "the original hosted model profile changed"
            );
        }
        Ok(())
    }
}

impl HostedProfile {
    pub fn model(&self) -> &str {
        &self.model
    }

    pub fn revision(&self) -> &str {
        &self.revision
    }

    pub fn tool_mode(&self) -> HostedToolMode {
        self.tool_mode
    }

    fn url(&self) -> Result<Url> {
        let url =
            Url::parse(&self.endpoint).map_err(|_| anyhow!("invalid hosted model endpoint"))?;
        let loopback = match url.host() {
            Some(Host::Ipv4(ip)) => ip.is_loopback(),
            Some(Host::Ipv6(ip)) => ip.is_loopback(),
            _ => false,
        };
        ensure!(
            (url.scheme() == "https" || (url.scheme() == "http" && loopback))
                && url.host().is_some()
                && url.port() != Some(0)
                && url.username().is_empty()
                && url.password().is_none()
                && url.fragment().is_none()
                && url.query().is_none()
                && url.path().ends_with("/chat/completions"),
            "hosted model endpoint requires a complete HTTPS chat completions URL without credentials, query or fragment (HTTP is reserved for loopback)"
        );
        Ok(url)
    }

    fn validate(&self) -> Result<()> {
        self.url()?;
        ensure!(
            identifier(&self.model)
                && identifier(&self.revision)
                && self
                    .expected_system_fingerprint
                    .as_deref()
                    .is_none_or(identifier),
            "invalid hosted model identity, revision or fingerprint"
        );
        ensure!(
            (1..=MAX_TIMEOUT_SECONDS).contains(&self.timeout_seconds),
            "invalid hosted model request timeout"
        );
        ensure!(
            (0.0..=2.0).contains(&self.temperature) && self.top_p > 0.0 && self.top_p <= 1.0,
            "invalid hosted model sampling settings"
        );
        ensure!(
            self.token_file
                .as_ref()
                .is_none_or(|path| path.is_absolute())
                && self.ca_file.as_ref().is_none_or(|path| path.is_absolute()),
            "hosted model credential and CA paths must be absolute"
        );
        Ok(())
    }

    fn ca_bytes(&self) -> Result<Option<Vec<u8>>> {
        self.ca_file
            .as_deref()
            .map(|path| read_file(path, MAX_CA_BYTES, "hosted model CA file"))
            .transpose()
    }

    fn pin_with_ca(&self, installation: &str, ca: Option<&[u8]>) -> Result<HostedPin> {
        ensure!(is_sha(installation), "invalid hosted installation identity");
        let url = self.url()?;
        let canonical = Self {
            endpoint: url.as_str().to_owned(),
            ..self.clone()
        };
        let identity = serde_json::to_vec(&(canonical, ca.map(sha256)))?;
        Ok(HostedPin {
            installation_sha256: installation.to_owned(),
            profile_sha256: sha256(&identity),
            endpoint_sha256: sha256(url.as_str().as_bytes()),
            model: self.model.clone(),
            revision: self.revision.clone(),
            tool_mode: self.tool_mode,
        })
    }

    pub fn pin(&self, installation: &str) -> Result<HostedPin> {
        self.validate()?;
        let ca = self.ca_bytes()?;
        if let Some(ca) = &ca {
            certificates(ca)?;
        }
        self.authorization()?;
        self.pin_with_ca(installation, ca.as_deref())
    }

    fn authorization(&self) -> Result<Option<HeaderValue>> {
        let Some(path) = &self.token_file else {
            return Ok(None);
        };
        let bytes = read_file(path, MAX_TOKEN_BYTES, "hosted model bearer credential")?;
        let text = std::str::from_utf8(&bytes)
            .map_err(|_| anyhow!("invalid hosted model bearer credential"))?;
        let token = text.trim_end_matches(['\r', '\n']);
        ensure!(
            !token.is_empty() && token.bytes().all(|b| b.is_ascii_graphic()),
            "invalid hosted model bearer credential"
        );
        let mut header = HeaderValue::from_str(&format!("Bearer {token}"))
            .map_err(|_| anyhow!("invalid hosted model bearer credential"))?;
        header.set_sensitive(true);
        Ok(Some(header))
    }
}

fn certificates(pem: &[u8]) -> Result<Vec<Certificate>> {
    let roots =
        Certificate::from_pem_bundle(pem).map_err(|_| anyhow!("invalid hosted model CA file"))?;
    ensure!(!roots.is_empty(), "invalid hosted model CA file");
    Ok(roots)
}

pub struct HostedModel {
    runtime: tokio::runtime::Runtime,
    client: Client,
    endpoint: Url,
    pin: HostedPin,
    authorization: Option<HeaderValue>,
    expected_system_fingerprint: Option<String>,
    timeout: Duration,
    context_tokens: u32,
    temperature: f64,
    top_p: f64,
}

impl HostedModel {
    pub fn new(profile: &HostedProfile, pin: &HostedPin, context_tokens: u32) -> Result<Self> {
        ensure!(
            context_tokens > 0,
            "hosted model requires a positive authored context"
        );
        profile.validate()?;
        pin.validate()?;
        let ca = profile.ca_bytes()?;
        ensure!(
            profile.pin_with_ca(&pin.installation_sha256, ca.as_deref())? == *pin,
            "the original hosted model profile changed"
        );
        let mut builder = Client::builder()
            .no_proxy()
            .redirect(Policy::none())
            .retry(reqwest::retry::never())
            // The thread-local runtime is parked between calls. Do not
            // reuse an idle socket whose upstream close could be unobserved.
            .pool_max_idle_per_host(0)
            .connect_timeout(Duration::from_secs(5));
        if let Some(ca) = ca {
            for root in certificates(&ca)? {
                builder = builder.add_root_certificate(root);
            }
        }
        Ok(Self {
            runtime: tokio::runtime::Builder::new_current_thread()
                .enable_all()
                .build()?,
            client: builder
                .build()
                .map_err(|_| anyhow!("could not initialize hosted model transport"))?,
            endpoint: profile.url()?,
            pin: pin.clone(),
            authorization: profile.authorization()?,
            expected_system_fingerprint: profile.expected_system_fingerprint.clone(),
            timeout: Duration::from_secs(profile.timeout_seconds),
            context_tokens,
            temperature: profile.temperature,
            top_p: profile.top_p,
        })
    }

    async fn complete(&self, req: &GenerateRequest) -> Result<ChatCompletion> {
        let mut body = json!({
            "model": self.pin.model,
            "messages": [{"role": "user", "content": req.prompt}],
            "max_tokens": req.max_tokens,
            "stream": false,
            "temperature": self.temperature,
            "top_p": self.top_p,
        });
        if let Some(grammar) = &req.grammar_gbnf {
            body["grammar"] = json!(grammar);
        }
        if !req.stop.is_empty() {
            body["stop"] = json!(req.stop);
        }
        let mut request = self.client.post(self.endpoint.clone()).json(&body);
        if let Some(header) = &self.authorization {
            request = request.header(reqwest::header::AUTHORIZATION, header.clone());
        }
        let mut response = request
            .send()
            .await
            .map_err(|_| anyhow!("hosted model request failed"))?;
        if !response.status().is_success() {
            bail!("hosted model returned HTTP {}", response.status().as_u16());
        }
        let mut bytes = Vec::new();
        while let Some(chunk) = response
            .chunk()
            .await
            .map_err(|_| anyhow!("hosted model response interrupted"))?
        {
            ensure!(
                bytes.len() + chunk.len() <= MAX_RESPONSE_BYTES,
                "hosted model response exceeds its byte limit"
            );
            bytes.extend_from_slice(&chunk);
        }
        serde_json::from_slice(&bytes).map_err(|_| anyhow!("invalid hosted model response"))
    }

    fn validate_response(
        &self,
        response: ChatCompletion,
        max_tokens: u32,
        observed: &mut HostedGeneration,
    ) -> Result<(String, Usage, FinishReason)> {
        ensure!(
            response.model == self.pin.model,
            "hosted model identity mismatch"
        );
        observed.verified_returned_model = true;
        if let Some(expected) = &self.expected_system_fingerprint {
            ensure!(
                response.system_fingerprint.as_ref() == Some(expected),
                "hosted model system fingerprint mismatch"
            );
            observed.verified_system_fingerprint = Some(expected.clone());
        }
        let [choice]: [Choice; 1] = response
            .choices
            .try_into()
            .map_err(|_| anyhow!("hosted model must return exactly one choice"))?;
        ensure!(
            choice.message.role == "assistant"
                && choice.message.tool_calls.as_ref().is_none_or(Vec::is_empty)
                && choice.message.function_call.is_none()
                && choice.message.refusal.is_none(),
            "hosted model returned a non-prose answer"
        );
        let finish = match choice.finish_reason.as_str() {
            "stop" => FinishReason::Stop,
            "length" => FinishReason::Length,
            _ => bail!("hosted model returned an unsupported finish reason"),
        };
        ensure!(
            response.usage.prompt_tokens > 0
                && response.usage.completion_tokens <= max_tokens
                && response
                    .usage
                    .prompt_tokens
                    .checked_add(response.usage.completion_tokens)
                    == Some(response.usage.total_tokens),
            "hosted model returned invalid or excessive token usage"
        );
        observed.provider_reported_usage = true;
        ensure!(
            finish == FinishReason::Length
                || (!choice.message.content.trim().is_empty()
                    && response.usage.completion_tokens > 0),
            "hosted model returned empty prose"
        );
        Ok((choice.message.content, response.usage, finish))
    }
}

#[derive(Deserialize)]
struct ChatCompletion {
    model: String,
    system_fingerprint: Option<String>,
    choices: Vec<Choice>,
    usage: Usage,
}

#[derive(Deserialize)]
struct Choice {
    finish_reason: String,
    message: Message,
}

#[derive(Deserialize)]
struct Message {
    role: String,
    content: String,
    tool_calls: Option<Vec<Value>>,
    function_call: Option<Value>,
    refusal: Option<Value>,
}

#[derive(Deserialize)]
struct Usage {
    prompt_tokens: u32,
    completion_tokens: u32,
    total_tokens: u32,
}

impl ModelSlot for HostedModel {
    fn limit_output_to_remaining_tokens(&self) -> bool {
        true
    }

    fn generate(&mut self, req: GenerateRequest) -> Result<GenerateResponse> {
        self.generate_with_timing(req, None)
    }

    fn generate_with_timing(
        &mut self,
        mut req: GenerateRequest,
        timing: Option<&mut crate::ModelCallTiming>,
    ) -> Result<GenerateResponse> {
        let mut observed = HostedGeneration {
            profile_sha256: self.pin.profile_sha256.clone(),
            endpoint_sha256: self.pin.endpoint_sha256.clone(),
            configured_model: self.pin.model.clone(),
            declared_revision: self.pin.revision.clone(),
            verified_returned_model: false,
            verified_system_fingerprint: None,
            provider_reported_usage: false,
            request_elapsed_ms: None,
            tool_grammar_sent: false,
            authored_context_tokens: self.context_tokens,
            context_limit_exceeded: false,
            requested_output_tokens: None,
        };
        let result = (|| {
            ensure!(
                req.grammar_gbnf.is_none() || self.pin.tool_mode == HostedToolMode::LlamaCppGbnf,
                "hosted model supports prose-only tasks"
            );
            ensure!(
                req.grammar_gbnf
                    .as_ref()
                    .is_none_or(|grammar| grammar.len() <= MAX_GRAMMAR_BYTES),
                "hosted model grammar exceeds its byte limit"
            );
            ensure!(
                req.prompt.len() <= MAX_PROMPT_BYTES,
                "hosted model prompt exceeds its byte limit"
            );
            ensure!(
                req.max_tokens > 0,
                "hosted model output budget is exhausted"
            );
            let timeout = req
                .max_duration
                .map_or(self.timeout, |limit| limit.min(self.timeout));
            ensure!(!timeout.is_zero(), "hosted model request deadline exceeded");
            req.max_tokens = req.max_tokens.min(self.context_tokens);
            observed.requested_output_tokens = Some(req.max_tokens);
            observed.tool_grammar_sent = req.grammar_gbnf.is_some();
            let request = timing
                .as_deref()
                .and_then(|t| t.observer.begin("Hosted request"));
            let started = Instant::now();
            let response = self.runtime.block_on(async {
                tokio::time::timeout(timeout, self.complete(&req))
                    .await
                    .map_err(|_| anyhow!("hosted model request deadline exceeded"))?
            });
            observed.request_elapsed_ms = Some(started.elapsed().as_millis() as u64);
            drop(request);
            let response = response?;
            let _validation = timing
                .as_deref()
                .and_then(|t| t.observer.begin("Hosted response validation"));
            let (text, usage, finish) =
                self.validate_response(response, req.max_tokens, &mut observed)?;
            if usage.total_tokens > self.context_tokens {
                observed.context_limit_exceeded = true;
                return Ok((String::new(), usage, FinishReason::Length));
            }
            if observed.tool_grammar_sent
                && finish == FinishReason::Stop
                && !crate::fence::is_single_tool_fence(&text)
            {
                return Ok((String::new(), usage, FinishReason::GrammarReject));
            }
            Ok((text, usage, finish))
        })();
        let diagnostics = GenerationDiagnostics {
            settings: GenerationSettings {
                engine: Some("openai-compatible".into()),
                backend: Some("hosted".into()),
                ..Default::default()
            },
            hosted: Some(observed),
            ..Default::default()
        };
        match result {
            Ok((text, usage, finish)) => Ok(GenerateResponse {
                text,
                tokens_in: usage.prompt_tokens,
                tokens_out: usage.completion_tokens,
                finish,
                capacity: None,
                diagnostics: Some(diagnostics),
            }),
            Err(error) => Err(ModelDiagnosticError::attach(error, diagnostics)),
        }
    }
}
