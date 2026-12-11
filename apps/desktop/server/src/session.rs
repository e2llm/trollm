use std::collections::VecDeque;
use std::sync::Mutex;
use std::time::{Duration, Instant};

use axum::http::{header, HeaderMap, StatusCode};
use base64::engine::general_purpose::URL_SAFE_NO_PAD;
use base64::Engine;
use ring::hmac;
use ring::rand::{SecureRandom, SystemRandom};

use crate::error::{ApiError, Result};

const MAX_SESSIONS: usize = 64;
const SESSION_TTL: Duration = Duration::from_secs(24 * 60 * 60);
const MAX_ATTEMPTS: usize = 8;
const LOGIN_WINDOW: Duration = Duration::from_secs(60);

pub(crate) struct Sessions {
    key: hmac::Key,
    tokens: Mutex<VecDeque<Session>>,
    attempts: Mutex<VecDeque<Instant>>,
}

struct Session {
    tag: hmac::Tag,
    created: Instant,
}

impl Sessions {
    pub(crate) fn new() -> anyhow::Result<Self> {
        let key = hmac::Key::generate(hmac::HMAC_SHA256, &SystemRandom::new())
            .map_err(|_| anyhow::anyhow!("could not initialize desktop session authentication"))?;
        Ok(Self {
            key,
            tokens: Mutex::default(),
            attempts: Mutex::default(),
        })
    }

    pub(crate) fn admit_unlock(&self) -> Result<()> {
        let mut attempts = self.attempts.lock().map_err(|_| ApiError::storage())?;
        attempts.retain(|attempt| attempt.elapsed() < LOGIN_WINDOW);
        if attempts.len() >= MAX_ATTEMPTS {
            return Err(ApiError::new(
                StatusCode::TOO_MANY_REQUESTS,
                "UNLOCK_THROTTLED",
                "Too many sign-in attempts. Wait a minute and try again.",
            ));
        }
        attempts.push_back(Instant::now());
        Ok(())
    }

    pub(crate) fn issue(&self) -> Result<String> {
        let mut random = [0; 32];
        SystemRandom::new()
            .fill(&mut random)
            .map_err(|_| ApiError::storage())?;
        let token = URL_SAFE_NO_PAD.encode(random);
        let mut tokens = self.tokens.lock().map_err(|_| ApiError::storage())?;
        tokens.retain(|session| session.created.elapsed() < SESSION_TTL);
        if tokens.len() >= MAX_SESSIONS {
            tokens.pop_front();
        }
        tokens.push_back(Session {
            tag: hmac::sign(&self.key, token.as_bytes()),
            created: Instant::now(),
        });
        Ok(token)
    }

    pub(crate) fn require(&self, headers: &HeaderMap) -> Result<()> {
        self.check(headers, false)
    }

    pub(crate) fn revoke(&self, headers: &HeaderMap) -> Result<()> {
        self.check(headers, true)
    }

    fn check(&self, headers: &HeaderMap, revoke: bool) -> Result<()> {
        let mut authorization = headers.get_all(header::AUTHORIZATION).iter();
        let token = authorization
            .next()
            .and_then(|value| value.to_str().ok())
            .and_then(|value| value.strip_prefix("Bearer "))
            .filter(|value| value.len() == 43)
            .ok_or_else(ApiError::session_required)?;
        if authorization.next().is_some() {
            return Err(ApiError::session_required());
        }
        let mut tokens = self.tokens.lock().map_err(|_| ApiError::storage())?;
        tokens.retain(|session| session.created.elapsed() < SESSION_TTL);
        let index = tokens.iter().position(|session| {
            hmac::verify(&self.key, token.as_bytes(), session.tag.as_ref()).is_ok()
        });
        if let Some(index) = index {
            if revoke {
                tokens.remove(index);
            }
            Ok(())
        } else {
            Err(ApiError::session_required())
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn session_tags_verify_the_exact_bearer_and_preserve_revocation() {
        let sessions = Sessions::new().unwrap();
        let token = sessions.issue().unwrap();
        let other = sessions.issue().unwrap();
        let mut headers = HeaderMap::new();
        let bearer = |token: &str| format!("Bearer {token}").parse().unwrap();
        headers.insert(header::AUTHORIZATION, bearer(&token));
        assert!(sessions.require(&headers).is_ok());
        assert!(sessions.revoke(&headers).is_ok());
        assert!(sessions.require(&headers).is_err());
        headers.insert(header::AUTHORIZATION, bearer(&other));
        assert!(sessions.require(&headers).is_ok());
        let last = if other.ends_with('A') { 'B' } else { 'A' };
        let altered = format!("{}{last}", &other[..42]);
        headers.insert(header::AUTHORIZATION, bearer(&altered));
        assert!(sessions.require(&headers).is_err());
    }
}
