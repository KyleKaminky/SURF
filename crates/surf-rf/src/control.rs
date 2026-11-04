use std::sync::{
    atomic::{AtomicBool, Ordering},
    Arc,
};
use std::time::{Duration, Instant};

#[derive(Clone)]
pub struct CaptureControl {
    pub cancelled: Arc<AtomicBool>,
    deadline: Option<Instant>,
}

impl CaptureControl {
    pub fn new(duration: Option<Duration>) -> Self {
        Self {
            cancelled: Arc::new(AtomicBool::new(false)),
            deadline: duration.map(|duration| Instant::now() + duration),
        }
    }

    pub fn stopped(&self) -> bool {
        self.cancelled.load(Ordering::Relaxed)
            || self
                .deadline
                .is_some_and(|deadline| Instant::now() >= deadline)
    }
}
