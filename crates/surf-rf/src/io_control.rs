//! Interruptible local pipe I/O for the macOS/Linux receiver.
use crate::control::CaptureControl;
use std::{io, os::fd::RawFd};

pub struct NonblockingFd {
    fd: RawFd,
    original: i32,
}

impl NonblockingFd {
    pub fn new(fd: RawFd) -> io::Result<Self> {
        // SAFETY: caller keeps the descriptor alive through this guard's lifetime.
        let original = unsafe { libc::fcntl(fd, libc::F_GETFL) };
        if original < 0 {
            return Err(io::Error::last_os_error());
        }
        if unsafe { libc::fcntl(fd, libc::F_SETFL, original | libc::O_NONBLOCK) } < 0 {
            return Err(io::Error::last_os_error());
        }
        Ok(Self { fd, original })
    }
}

impl Drop for NonblockingFd {
    fn drop(&mut self) {
        unsafe {
            libc::fcntl(self.fd, libc::F_SETFL, self.original);
        }
    }
}

pub fn wait_fd(fd: RawFd, events: i16) -> io::Result<()> {
    let mut pfd = libc::pollfd {
        fd,
        events,
        revents: 0,
    };
    // A short poll interval bounds cancellation even when no bytes arrive.
    if unsafe { libc::poll(&mut pfd, 1, 20) } < 0 {
        let error = io::Error::last_os_error();
        if error.kind() != io::ErrorKind::Interrupted {
            return Err(error);
        }
    }
    Ok(())
}

pub fn write_event(fd: RawFd, mut bytes: &[u8], control: &CaptureControl) -> io::Result<bool> {
    while !bytes.is_empty() {
        if control.stopped() {
            return Ok(false);
        }
        // Bypass Stdout's line buffer: an unread pipe must not delay shutdown
        // through a buffered flush after restoring the descriptor flags.
        let result = unsafe { libc::write(fd, bytes.as_ptr().cast(), bytes.len()) };
        let result = if result < 0 {
            Err(io::Error::last_os_error())
        } else {
            Ok(result as usize)
        };
        match result {
            Ok(0) => return Err(io::Error::new(io::ErrorKind::WriteZero, "stdout closed")),
            Ok(n) => bytes = &bytes[n..],
            Err(e) if e.kind() == io::ErrorKind::WouldBlock => wait_fd(fd, libc::POLLOUT)?,
            Err(e) if e.kind() == io::ErrorKind::Interrupted => continue,
            Err(e) => return Err(e),
        }
    }
    Ok(true)
}
