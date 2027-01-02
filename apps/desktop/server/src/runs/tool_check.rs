use super::{supports_issuer, validate_hosted_slots, Host};
use crate::connections::{ConnectionPins, PinRequest};
use crate::error::{ApiError, Result};
use crate::flows::InstalledFlow;
use trollm_core::plan::hex_sha256;
use trollm_mcp::gateway::preflight::ConnectionCheck;
use trollm_uniffi::setup::ConnectionAuth;

impl Host {
    /// This fingerprint is for stale UI rejection only. The credential remains
    /// in the vault. Each save or new sign-in has a different generation.
    pub(super) fn tool_check_selection(
        &self,
        flow: &InstalledFlow,
        name: &str,
    ) -> Result<(String, ConnectionPins, String)> {
        let (_, servers) = flow.declarations().map_err(|_| ApiError::storage())?;
        let default_url = servers
            .get(name)
            .copied()
            .ok_or_else(ApiError::invalid_request)?;
        let setup = flow
            .info
            .setup
            .as_ref()
            .and_then(|s| s.connections.get(name));
        let pins = self
            .connections
            .capture_pins(&[PinRequest {
                name,
                default_url: setup.map_or(default_url, |s| s.url.as_str()),
                required_auth: setup.map(|s| s.auth),
            }])
            .map_err(|_| ApiError::invalid_request())?;
        let url = pins.resolved_connections()[name].url.clone();
        if setup.is_some_and(|s| {
            matches!(s.auth, ConnectionAuth::Oauth)
                && s.issuer_url
                    .as_deref()
                    .is_some_and(|issuer| !supports_issuer(issuer, &url))
        }) {
            return Err(ApiError::invalid_request());
        }
        let identity = serde_json::to_vec(&(&flow.info.installation_sha256, &pins))
            .map_err(|_| ApiError::storage())?;
        Ok((hex_sha256(&identity), pins, url))
    }

    pub(crate) fn check_tools(
        &self,
        sha: &str,
        name: &str,
        selection: &str,
    ) -> Result<ConnectionCheck> {
        let flow = self.load_flow(sha)?;
        let (current, pins, url) = self.tool_check_selection(&flow, name)?;
        if current != selection {
            return Err(ApiError::invalid_request());
        }
        let mut result = self
            .runtime
            .check_connected_tools_with_provider(
                sha,
                &flow.info.installation_sha256,
                name,
                &url,
                self.connections.pinned_provider(pins),
            )
            .map_err(|_| ApiError::invalid_request())?;
        if result.issue != Some("login") && self.tool_check_selection(&flow, name)?.0 != selection {
            return Err(ApiError::invalid_request());
        }
        if let Some(profiles) = self
            .hosted_profiles(&flow)
            .filter(|_| result.issue.is_none())
        {
            let grants = validate_hosted_slots(
                &flow.plan,
                &flow.registry,
                profiles
                    .iter()
                    .map(|(slot, profile)| (slot.as_str(), profile.tool_mode())),
            )
            .map_err(|_| ApiError::invalid_request())?;
            result.require_hosted_read_hints(name, &grants);
        }
        Ok(result)
    }
}
