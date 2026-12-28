use anyhow::{bail, Result};
use std::sync::{
    atomic::{AtomicBool, Ordering},
    Arc,
};
use std::time::{Duration, Instant};

/// The loader owns this value for the duration of a synchronous native load.
/// The progress callback must not park, unwind, or release the worker's lease.
pub struct ModelLoadControl {
    stop: Arc<AtomicBool>,
    deadline: Instant,
}

impl ModelLoadControl {
    pub fn new(stop: Arc<AtomicBool>, deadline: Instant) -> Self {
        Self { stop, deadline }
    }

    pub(crate) fn can_continue(&self, now: Instant) -> bool {
        !self.stop.load(Ordering::Acquire) && now < self.deadline
    }
}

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
    fn native_loading_stops_at_progress_callbacks_for_deadline_or_stop() {
        let flag = Arc::new(AtomicBool::new(false));
        let start = Instant::now();
        let end = start + Duration::from_secs(60);
        let control = ModelLoadControl::new(flag.clone(), end);
        assert!(control.can_continue(start));
        assert!(!control.can_continue(end));
        assert!(!control.can_continue(end + Duration::from_millis(1)));
        flag.store(true, Ordering::Release);
        assert!(!control.can_continue(start));
    }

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
