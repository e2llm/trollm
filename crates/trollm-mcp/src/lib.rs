//! trollm-mcp: the ToolGateway port + (implemented per
//! docs/ARCHITECTURE-ANDROID.md §6,§9) McpGateway with the policy engine.

use anyhow::Result;
use serde::{Deserialize, Serialize};
use std::path::{Path, PathBuf};

pub mod cache;
pub mod cache_housekeeping;
#[cfg(any(target_os = "linux", target_os = "android"))]
mod checked_write;
pub mod clock;
mod endpoint;
pub mod events;
pub mod gateway;
mod json_size;
pub mod kernel_clock;
pub mod local;
pub mod policy;
pub mod preparation;
pub mod private_guard;
pub mod protocol;
mod schema;
pub mod trace;
pub mod transport;

pub use cache::{CacheMeta, CacheStore};
pub use endpoint::canonical_mcp_endpoint;
pub use events::ProxyEvent;
pub use gateway::{EventSink, McpGateway, ServerConfig};
pub use policy::{PolicySet, ToolPolicy};
pub use schema::{ArtifactSchema, ToolArgumentSchema};
pub use transport::{RootCertificates, TokenGetter};

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ToolDescriptor {
    pub server: String,
    pub name: String,
    pub input_schema: serde_json::Value,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ToolCall {
    pub server: String,
    pub tool: String,
    pub args: serde_json::Value,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub enum Provenance {
    Live,
    Cache,
    ServedFromFile,
    Local,
    Recorded,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ToolResult {
    pub content_for_model: serde_json::Value,
    pub artifacts: Vec<PathBuf>,
    pub provenance: Provenance,
}

/// Disposable correlation only. Never used to authorize or replay a call.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct CallContext {
    pub epoch: String,
    pub attempt: u64,
    pub call: u32,
}

/// A host replay refuses an operation before it can fall through to authored
/// error recovery. The message contains an argument fingerprint, if available.
#[derive(Debug)]
pub struct ReplayStop(pub String);

impl std::fmt::Display for ReplayStop {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(&self.0)
    }
}

impl std::error::Error for ReplayStop {}

#[derive(Debug, Clone, Serialize)]
#[serde(
    tag = "mode",
    rename_all = "kebab-case",
    rename_all_fields = "camelCase"
)]
pub enum ReplayDispatch {
    Recorded {
        source_run_id: String,
        source_event_seq: u64,
        source_args_sha256: String,
        actual_args_sha256: String,
        source_provenance: Provenance,
        changed_arguments: bool,
        simulated_mutation: bool,
    },
    LiveFallback {
        actual_args_sha256: String,
        reason: &'static str,
        historical_observations: bool,
        explicit_mutation_permission: bool,
    },
}

pub struct ReplayRun<'a> {
    pub source_id: &'a str,
    pub journal_sha256: &'a str,
    pub output: &'a Path,
}

/// A run-owned policy refusal, independent of transport or authored grants.
#[derive(Debug)]
pub struct RemoteToolDenied(pub String);

impl std::fmt::Display for RemoteToolDenied {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "remote tools are disabled for {}", self.0)
    }
}

impl std::error::Error for RemoteToolDenied {}

pub trait ToolGateway: Send {
    /// Pure run authorization, checked also before model guidance or preparation.
    fn allows_tool(&self, _server: &str, _tool: &str) -> bool {
        true
    }

    /// Report an installed mandatory preparation without contacting its server.
    fn requires_preparation(&self, _server: &str, _tool: &str) -> bool {
        false
    }
    /// Host replay provenance for the current validated call.
    fn replay_dispatch(&self) -> Option<&ReplayDispatch> {
        None
    }
    /// Verified source evidence and bound output directory of a fresh replay.
    fn replay_run(&self) -> Option<ReplayRun<'_>> {
        None
    }
    /// Pure capability check before a direct attempt can prepare or dispatch.
    /// Custom gateways must explicitly support authored calls; model calls keep
    /// the existing contract. This does not replace argument/schema validation.
    fn validate_direct_call(&self, _call: &ToolCall) -> Result<()> {
        anyhow::bail!("gateway does not support direct tool execution")
    }
    /// After native intent custody, before any selected effect dispatch.
    /// Selected gateways must bind this to the original journal, not a flag.
    fn after_retained_intent(
        &mut self,
        _call: &ToolCall,
        _context: &preparation::PreparationContext,
        _intent_seq: Option<u64>,
    ) -> Result<()> {
        Ok(())
    }
    /// Optional bounded read-only preparation after typed/model binding and
    /// before final validation and durable effect intent. No effect dispatch.
    fn prepare_call(
        &mut self,
        _call: &ToolCall,
        _context: &preparation::PreparationContext,
    ) -> Result<Option<preparation::PreparedCall>> {
        Ok(None)
    }
    /// Executor notification after the original result event and artifact custody.
    /// This is not a business-success classification. Selected adapters must
    /// validate authentic journal/result associations before acknowledging a guard.
    /// Failure stops progression and must never redispatch the completed call.
    fn after_retained_result(
        &mut self,
        _call: &ToolCall,
        _context: &preparation::PreparationContext,
        _result: &ToolResult,
        _intent_seq: Option<u64>,
        _result_seq: u64,
    ) -> Result<()> {
        Ok(())
    }
    /// Forward this through adapters so main and proxy observations can be joined.
    fn set_call_context(&mut self, _context: Option<CallContext>) {}
    /// Absolute cooperative deadline for the next dispatch, including pagination.
    fn set_deadline(&mut self, _deadline: Option<std::time::Instant>) {}
    fn list_tools(&self) -> Result<Vec<ToolDescriptor>>;
    /// Optional model guidance for exact `server.tool` grants. Must be
    /// nonblocking and network-free: return only locally available descriptors,
    /// skipping unavailable or locked catalogs. An empty result is valid;
    /// final dispatch must still validate credentials and the full wire schema.
    fn available_tools(&self, _grants: &[String]) -> Vec<ToolDescriptor> {
        Vec::new()
    }
    /// Existing run-local argument restrictions, for model guidance only.
    /// Dispatch must still validate both these restrictions and the wire schema.
    fn argument_constraints(&self, _server: &str, _tool: &str) -> Option<serde_json::Value> {
        None
    }
    /// Names supplied by an installed mandatory preparer, not model arguments.
    /// Only affects model schema projection; final resolved wire validation stays.
    fn prepared_argument_names(&self, _server: &str, _tool: &str) -> Vec<String> {
        Vec::new()
    }
    /// Effective policy classification for this gateway. Must be stable for
    /// the run and must not dispatch tools. Adapters must forward it so core
    /// can enforce mutation journaling even when plan and gateway differ.
    fn tool_class(&self, server: &str, tool: &str) -> policy::ToolClass;
    /// Validate a granted call locally before recording mutation intent. No
    /// network I/O or tool dispatch; discovery belongs to preparation. Concrete
    /// gateways also protect their direct call path.
    fn validate_call(&self, call: &ToolCall) -> Result<()>;
    /// Executes a tool call, applying gateway policies (cache/paginate/serveFrom/
    /// shape/mutation). Implementations must be the ONLY path models have to tools.
    fn call(&mut self, call: &ToolCall) -> Result<ToolResult>;
    /// Begin a static producer attempt before model generation. Unsupported adapters
    /// must reject rather than leave an earlier complete destination usable.
    fn begin_result_artifact_attempt(
        &mut self,
        _server: &str,
        _tool: &str,
        _name: &str,
    ) -> Result<()> {
        anyhow::bail!("gateway does not support task resultArtifact");
    }
    /// A per-dispatch storage choice, never wire arguments or correlation context.
    fn call_with_result_artifact(
        &mut self,
        call: &ToolCall,
        name: Option<&str>,
    ) -> Result<ToolResult> {
        anyhow::ensure!(
            name.is_none(),
            "gateway does not support task resultArtifact"
        );
        self.call(call)
    }
}
