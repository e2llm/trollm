//! Portable flow contracts shared by native validation and browser editing.
pub mod archive;
pub mod artifact_view;
pub mod error;
pub mod json_size;
pub mod plan;
pub mod registry;
pub mod tar;
pub mod template;
pub mod validate;

// The Wasm build reads policy declarations without linking transport or dispatch.
#[cfg(target_arch = "wasm32")]
#[path = "../../trollm-mcp/src/policy.rs"]
pub mod policy;
#[cfg(not(target_arch = "wasm32"))]
pub use trollm_mcp::policy;
pub mod editor;
pub mod protocol;
pub mod review;
