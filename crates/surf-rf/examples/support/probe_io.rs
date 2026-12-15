//! Shared exclusive ownership and bounded output for opt-in receivers.
use super::{control::CaptureControl, io_control};
use anyhow::{ensure, Context, Result};
use serde_json::Value;
use std::{
    fs::File,
    os::fd::{AsRawFd, FromRawFd},
    time::Duration,
};

pub fn acquire_lease(fd: Option<i32>) -> Result<File> {
    let lease_fd = fd.context("inherited receiver lease required")?;
    ensure!(lease_fd > 2, "inherited receiver lease required");
    // The launcher passes the same locked open-file description used by SURF.
    ensure!(
        unsafe { libc::fcntl(lease_fd, libc::F_GETFD) } >= 0,
        "lease descriptor unavailable"
    );
    let lease = unsafe { File::from_raw_fd(lease_fd) };
    ensure!(lease.metadata()?.is_file(), "lease must be a file");
    // The receiver owns the inherited lease. The offline child does not need it.
    ensure!(
        unsafe { libc::fcntl(lease_fd, libc::F_SETFD, libc::FD_CLOEXEC) } == 0,
        "could not isolate receiver lease"
    );
    ensure!(
        unsafe { libc::flock(lease.as_raw_fd(), libc::LOCK_EX | libc::LOCK_NB) } == 0,
        "receiver lease busy"
    );
    Ok(lease)
}

pub fn emit(value: &Value) -> Result<()> {
    let mut bytes = serde_json::to_vec(value)?;
    ensure!(bytes.len() <= 512 * 1024, "structured report exceeds limit");
    bytes.push(b'\n');
    let control = CaptureControl::new(Some(Duration::from_secs(2)));
    ensure!(
        io_control::write_event(1, &bytes, &control)?,
        "output timed out"
    );
    Ok(())
}
