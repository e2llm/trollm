use anyhow::{bail, Result};
use std::sync::{
    atomic::{AtomicBool, Ordering},
    Arc,
};
use std::time::{Duration, Instant};

/// A cooperative deadline, checked around native work rather than an interrupt.
pub(crate) struct GenerationDeadline {
    started: Instant,
    limit: Option<Duration>,
    cancel: Option<Arc<AtomicBool>>,
}

impl GenerationDeadline {
    pub(crate) fn new(limit: Option<Duration>) -> Self {
        Self {
            started: Instant::now(),
            limit,
            cancel: None,
        }
    }

    pub(crate) fn with_cancel(mut self, cancel: Option<Arc<AtomicBool>>) -> Self {
        self.cancel = cancel;
        self
    }

    pub(crate) fn check(&self) -> Result<()> {
        self.check_at(Instant::now())
    }

    fn check_at(&self, now: Instant) -> Result<()> {
        if self
            .cancel
            .as_ref()
            .is_some_and(|flag| flag.load(Ordering::Acquire))
        {
            bail!("model generation interrupted");
        }
        if self
            .limit
            .is_some_and(|limit| now.duration_since(self.started) >= limit)
        {
            bail!("model generation deadline exceeded");
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn omitted_limit_does_not_expire() {
        let deadline = GenerationDeadline::new(None);
        deadline.check().unwrap();
        deadline
            .check_at(deadline.started + Duration::from_secs(601))
            .unwrap();
    }

    #[test]
    fn expires_at_limit_and_rejects_later_work() {
        let deadline = GenerationDeadline::new(Some(Duration::from_secs(2)));
        deadline
            .check_at(deadline.started + Duration::from_secs(1))
            .unwrap();
        for elapsed in [2, 3] {
            let error = deadline
                .check_at(deadline.started + Duration::from_secs(elapsed))
                .unwrap_err();
            assert!(error.to_string().contains("generation deadline exceeded"));
        }
    }

    #[test]
    fn stop_signal_is_checked_even_without_a_time_limit() {
        let stop = Arc::new(AtomicBool::new(false));
        let deadline = GenerationDeadline::new(None).with_cancel(Some(stop.clone()));
        deadline.check().unwrap();
        stop.store(true, Ordering::Release);
        assert!(deadline.check().is_err());
    }

    #[test]
    fn zero_limit_expires_before_generation() {
        GenerationDeadline::new(Some(Duration::ZERO))
            .check()
            .unwrap_err();
    }
}
