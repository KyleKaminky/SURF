//! The only native HackRF ABI boundary. IQ never leaves this process.
use crate::{
    control::CaptureControl,
    source::{FrameInfo, IqSource, SourceError},
};
use anyhow::{bail, Context, Result};
use crossbeam_queue::ArrayQueue;
use libloading::Library;
use rustfft::num_complex::Complex32;
use serde::Serialize;
use std::{
    ffi::{c_char, c_int, c_void},
    mem,
    path::Path,
    ptr,
    sync::atomic::{AtomicBool, AtomicU64, AtomicUsize, Ordering},
    thread,
    time::{Duration, Instant},
};

const BLOCK_BYTES: usize = 262_144;
const POOL_BLOCKS: usize = 8;
static IN_USE: AtomicBool = AtomicBool::new(false);
const HACKRF_ERROR_NOT_FOUND: c_int = -5;
const HACKRF_ERROR_BUSY: c_int = -6;
const BOARD_ID_INVALID: u8 = 0xff;

#[repr(C)]
struct DeviceList {
    serial_numbers: *mut *mut c_char,
    usb_board_ids: *mut c_int,
    usb_device_index: *mut c_int,
    devicecount: c_int,
    usb_devices: *mut *mut c_void,
    usb_devicecount: c_int,
}

#[repr(C)]
struct Transfer {
    device: *mut c_void,
    buffer: *mut u8,
    buffer_length: c_int,
    valid_length: c_int,
    rx_ctx: *mut c_void,
    tx_ctx: *mut c_void,
}

type DeviceCall = unsafe extern "C" fn(*mut c_void) -> c_int;
type SetU32 = unsafe extern "C" fn(*mut c_void, u32) -> c_int;
type Callback = unsafe extern "C" fn(*mut Transfer) -> c_int;

struct Api {
    init: unsafe extern "C" fn() -> c_int,
    exit: unsafe extern "C" fn() -> c_int,
    open: unsafe extern "C" fn(*mut *mut c_void) -> c_int,
    close: DeviceCall,
    start: unsafe extern "C" fn(*mut c_void, Callback, *mut c_void) -> c_int,
    stop: DeviceCall,
    streaming: DeviceCall,
    sample_rate: unsafe extern "C" fn(*mut c_void, f64) -> c_int,
    frequency: unsafe extern "C" fn(*mut c_void, u64) -> c_int,
    lna: SetU32,
    vga: SetU32,
    filter: SetU32,
    filter_width: unsafe extern "C" fn(u32) -> u32,
    amp: unsafe extern "C" fn(*mut c_void, u8) -> c_int,
    _library: Library,
}

impl Api {
    fn load(path: Option<&Path>) -> Result<Self> {
        let defaults = if cfg!(target_os = "macos") {
            vec![
                "/opt/homebrew/lib/libhackrf.dylib",
                "/opt/local/lib/libhackrf.dylib",
                "libhackrf.dylib",
            ]
        } else {
            vec!["libhackrf.so.0", "libhackrf.so"]
        };
        let paths: Vec<&Path> =
            path.map_or_else(|| defaults.iter().map(Path::new).collect(), |p| vec![p]);
        let mut errors = Vec::new();
        for path in paths {
            // SAFETY: only the installed libhackrf C ABI is loaded. The Library stays
            // alive for the lifetime of every copied function pointer and device.
            let library = match unsafe { Library::new(path) } {
                Ok(library) => library,
                Err(error) => {
                    errors.push(format!("{}: {error}", path.display()));
                    continue;
                }
            };
            unsafe {
                return Ok(Self {
                    init: *library.get(b"hackrf_init\0")?,
                    exit: *library.get(b"hackrf_exit\0")?,
                    open: *library.get(b"hackrf_open\0")?,
                    close: *library.get(b"hackrf_close\0")?,
                    start: *library.get(b"hackrf_start_rx\0")?,
                    stop: *library.get(b"hackrf_stop_rx\0")?,
                    streaming: *library.get(b"hackrf_is_streaming\0")?,
                    sample_rate: *library.get(b"hackrf_set_sample_rate\0")?,
                    frequency: *library.get(b"hackrf_set_freq\0")?,
                    lna: *library.get(b"hackrf_set_lna_gain\0")?,
                    vga: *library.get(b"hackrf_set_vga_gain\0")?,
                    filter: *library.get(b"hackrf_set_baseband_filter_bandwidth\0")?,
                    filter_width: *library
                        .get(b"hackrf_compute_baseband_filter_bw_round_down_lt\0")?,
                    amp: *library.get(b"hackrf_set_amp_enable\0")?,
                    _library: library,
                });
            }
        }
        bail!(
            "Could not load libhackrf; use --hackrf-library. {}",
            errors.join("; ")
        )
    }
}

struct ProbeDevice {
    api: Api,
    handle: *mut c_void,
    initialized: bool,
}

impl ProbeDevice {
    fn reserve(api: Api) -> Result<Self> {
        if IN_USE.swap(true, Ordering::AcqRel) {
            bail!("HackRF already owned by another receiver in this process");
        }
        Ok(Self {
            api,
            handle: ptr::null_mut(),
            initialized: false,
        })
    }

    fn init(&mut self) -> c_int {
        // SAFETY: the guard exclusively owns libhackrf initialization.
        let status = unsafe { (self.api.init)() };
        self.initialized = status == 0;
        status
    }

    fn open(&mut self) -> c_int {
        // SAFETY: the guard is initialized and owns its handle slot.
        unsafe { (self.api.open)(&mut self.handle) }
    }

    fn release(&mut self) -> bool {
        let handle = mem::replace(&mut self.handle, ptr::null_mut());
        // SAFETY: each owned handle and initialization is released at most once.
        let closed = handle.is_null() || unsafe { (self.api.close)(handle) == 0 };
        let exited = !mem::take(&mut self.initialized) || unsafe { (self.api.exit)() == 0 };
        closed && exited
    }

    fn board_id(&self) -> Option<u8> {
        type BoardIdRead = unsafe extern "C" fn(*mut c_void, *mut u8) -> c_int;
        // SAFETY: the library outlives the symbol and the handle is open.
        unsafe {
            let read = self
                .api
                ._library
                .get::<BoardIdRead>(b"hackrf_board_id_read\0")
                .ok()?;
            let mut id = BOARD_ID_INVALID;
            (read(self.handle, &mut id) == 0 && id != BOARD_ID_INVALID).then_some(id)
        }
    }

    fn no_device_visible(&self) -> bool {
        type List = unsafe extern "C" fn() -> *mut DeviceList;
        type Free = unsafe extern "C" fn(*mut DeviceList);
        // SAFETY: only read the counts from a non-null libhackrf list, and free
        // it with the same library. Both symbols must exist before enumerating.
        unsafe {
            let Ok(list) = self.api._library.get::<List>(b"hackrf_device_list\0") else {
                return false;
            };
            let Ok(free) = self.api._library.get::<Free>(b"hackrf_device_list_free\0") else {
                return false;
            };
            let entries = list();
            let Some(counts) = entries.as_ref() else {
                return false;
            };
            let empty = counts.usb_devicecount >= 0 && counts.devicecount == 0;
            free(entries);
            empty
        }
    }
}

impl Drop for ProbeDevice {
    fn drop(&mut self) {
        self.release();
        IN_USE.store(false, Ordering::Release);
    }
}

#[derive(Serialize)]
#[serde(rename_all = "snake_case")]
enum ProbeStatus {
    Ready,
    Simulated,
    LibraryUnavailable,
    InitializationFailed,
    NoDevice,
    DeviceBusy,
    DeviceOpenFailed,
    CleanupFailed,
}

#[derive(Serialize)]
pub struct ReceiverProbe {
    schema_version: &'static str,
    status: ProbeStatus,
    board_id: Option<u8>,
}

impl ReceiverProbe {
    fn new(status: ProbeStatus) -> Self {
        Self {
            schema_version: "surf.receiver_probe.v1",
            status,
            board_id: None,
        }
    }

    pub fn simulated() -> Self {
        Self::new(ProbeStatus::Simulated)
    }

    pub fn native(path: Option<&Path>) -> Self {
        let Ok(api) = Api::load(path) else {
            return Self::new(ProbeStatus::LibraryUnavailable);
        };
        let Ok(mut device) = ProbeDevice::reserve(api) else {
            return Self::new(ProbeStatus::DeviceBusy);
        };
        let (status, board_id) = if device.init() == 0 {
            match device.open() {
                0 if !device.handle.is_null() => (ProbeStatus::Ready, device.board_id()),
                // hackrf_open can return NOT_FOUND when a device is visible but
                // libusb could not open it. Confirm absence before reporting it.
                HACKRF_ERROR_NOT_FOUND if device.no_device_visible() => {
                    (ProbeStatus::NoDevice, None)
                }
                HACKRF_ERROR_BUSY => (ProbeStatus::DeviceBusy, None),
                _ => (ProbeStatus::DeviceOpenFailed, None),
            }
        } else {
            (ProbeStatus::InitializationFailed, None)
        };
        if !device.release() {
            return Self::new(ProbeStatus::CleanupFailed);
        }
        Self {
            board_id,
            ..Self::new(status)
        }
    }
}

struct Block {
    bytes: Vec<u8>,
    len: usize,
    first_sample: u64,
}

struct ReceiveContext {
    free: ArrayQueue<Block>,
    ready: ArrayQueue<Block>,
    received: AtomicU64,
    dropped: AtomicU64,
    invalid: AtomicU64,
    high_water: AtomicUsize,
}

impl ReceiveContext {
    fn new(blocks: usize) -> Self {
        let context = Self {
            free: ArrayQueue::new(blocks),
            ready: ArrayQueue::new(blocks),
            received: AtomicU64::new(0),
            dropped: AtomicU64::new(0),
            invalid: AtomicU64::new(0),
            high_water: AtomicUsize::new(0),
        };
        for _ in 0..blocks {
            let _ = context.free.push(Block {
                bytes: vec![0; BLOCK_BYTES],
                len: 0,
                first_sample: 0,
            });
        }
        context
    }

    fn submit(&self, bytes: &[u8]) {
        let samples = (bytes.len() / 2) as u64;
        let first_sample = self.received.fetch_add(samples, Ordering::Relaxed);
        let Some(mut block) = self.free.pop() else {
            self.dropped.fetch_add(samples, Ordering::Relaxed);
            return;
        };
        block.bytes[..bytes.len()].copy_from_slice(bytes);
        block.len = bytes.len();
        block.first_sample = first_sample;
        if let Err(block) = self.ready.push(block) {
            self.dropped.fetch_add(samples, Ordering::Relaxed);
            let _ = self.free.push(block);
        } else {
            self.high_water
                .fetch_max(self.ready.len(), Ordering::Relaxed);
        }
    }
}

unsafe extern "C" fn receive(transfer: *mut Transfer) -> c_int {
    // SAFETY: libhackrf supplies a valid Transfer during the callback. The boxed
    // context outlives stop_rx/close, which join the library's transfer thread.
    if transfer.is_null() {
        return -1;
    }
    let transfer = unsafe { &*transfer };
    if transfer.rx_ctx.is_null() {
        return -1;
    }
    let context = unsafe { &*(transfer.rx_ctx as *const ReceiveContext) };
    let len = transfer.valid_length;
    if len < 0
        || len > transfer.buffer_length
        || len as usize > BLOCK_BYTES
        || len % 2 != 0
        || transfer.buffer.is_null()
    {
        context.invalid.fetch_add(1, Ordering::Relaxed);
        return -1;
    }
    if len > 0 {
        let bytes = unsafe { std::slice::from_raw_parts(transfer.buffer, len as usize) };
        context.submit(bytes);
    }
    0
}

#[derive(Debug, Default, Clone, Serialize)]
pub struct CaptureStats {
    pub received_samples: u64,
    pub dropped_samples: u64,
    pub invalid_transfers: u64,
    pub queue_high_water_blocks: usize,
}

pub struct NativeSource {
    api: Api,
    device: *mut c_void,
    context: Box<ReceiveContext>,
    current: Option<Block>,
    offset: usize,
    initialized: bool,
    started: bool,
    owns_library: bool,
}

impl NativeSource {
    pub fn open(
        path: Option<&Path>,
        frequency: u64,
        rate: u32,
        amp: bool,
        lna: u8,
        vga: u8,
    ) -> Result<Self> {
        Self::open_with_pool(path, frequency, rate, amp, lna, vga, POOL_BLOCKS)
    }

    pub(crate) fn open_with_pool(
        path: Option<&Path>,
        frequency: u64,
        rate: u32,
        amp: bool,
        lna: u8,
        vga: u8,
        blocks: usize,
    ) -> Result<Self> {
        let api = Api::load(path).context("loading HackRF receiver API")?;
        if IN_USE.swap(true, Ordering::AcqRel) {
            bail!("HackRF already owned by another receiver in this process");
        }
        let mut source = Self {
            api,
            device: ptr::null_mut(),
            context: Box::new(ReceiveContext::new(blocks)),
            current: None,
            offset: 0,
            initialized: false,
            started: false,
            owns_library: true,
        };
        // SAFETY: this instance owns the process-wide libhackrf lifecycle and device.
        // Every fallible step is followed by RAII cleanup on error.
        unsafe {
            check((source.api.init)(), "init")?;
            source.initialized = true;
            check(
                (source.api.open)(&mut source.device),
                "open (is the radio connected or busy?)",
            )?;
            check(
                (source.api.sample_rate)(source.device, rate as f64),
                "sample rate",
            )?;
            let filter = (source.api.filter_width)(rate * 3 / 4);
            check(
                (source.api.filter)(source.device, filter),
                "baseband filter",
            )?;
            check(
                (source.api.frequency)(source.device, frequency),
                "frequency",
            )?;
            check((source.api.amp)(source.device, u8::from(amp)), "amplifier")?;
            check((source.api.lna)(source.device, lna as u32), "LNA gain")?;
            check((source.api.vga)(source.device, vga as u32), "VGA gain")?;
            let context = (&*source.context as *const ReceiveContext)
                .cast_mut()
                .cast();
            check(
                (source.api.start)(source.device, receive, context),
                "start RX",
            )?;
            source.started = true;
        }
        Ok(source)
    }
}

impl IqSource for NativeSource {
    fn read_into(
        &mut self,
        output: &mut [Complex32],
        control: &CaptureControl,
    ) -> Result<Option<FrameInfo>, SourceError> {
        let wait_start = Instant::now();
        let mut written = 0;
        let mut first = 0;
        while written < output.len() {
            if control.stopped() {
                return Ok(None);
            }
            if self.context.invalid.load(Ordering::Relaxed) != 0 {
                return Err(SourceError::Hardware("invalid USB transfer".into()));
            }
            if self.current.is_none() {
                if let Some(block) = self.context.ready.pop() {
                    self.current = Some(block);
                    self.offset = 0;
                } else {
                    if unsafe { (self.api.streaming)(self.device) } != 1 {
                        return Err(SourceError::Hardware(
                            "RX stream stopped or device disconnected".into(),
                        ));
                    }
                    if wait_start.elapsed() > Duration::from_secs(2) {
                        return Err(SourceError::Hardware(
                            "no complete IQ frame received for two seconds".into(),
                        ));
                    }
                    thread::sleep(Duration::from_millis(1));
                    continue;
                }
            }
            let block = self.current.as_ref().expect("block acquired above");
            let sample_index = block.first_sample + (self.offset / 2) as u64;
            if written == 0 || sample_index != first + written as u64 {
                // Never stitch samples across an overflow into one FFT frame.
                written = 0;
                first = sample_index;
            }
            let take = (output.len() - written).min((block.len - self.offset) / 2);
            for (sample, pair) in output[written..written + take]
                .iter_mut()
                .zip(block.bytes[self.offset..self.offset + take * 2].chunks_exact(2))
            {
                *sample =
                    Complex32::new(pair[0] as i8 as f32 / 128.0, pair[1] as i8 as f32 / 128.0);
            }
            written += take;
            self.offset += take * 2;
            if self.offset == block.len {
                let _ = self
                    .context
                    .free
                    .push(self.current.take().expect("current block"));
            }
        }
        Ok(Some(FrameInfo {
            first_sample: first,
        }))
    }

    fn name(&self) -> &'static str {
        "hackrf"
    }

    fn stop(&mut self) -> Result<(), SourceError> {
        if self.started {
            let status = unsafe { (self.api.stop)(self.device) };
            if status != 0 {
                return Err(SourceError::Hardware(format!("stop RX failed ({status})")));
            }
            self.started = false;
        }
        Ok(())
    }

    fn stats(&self) -> CaptureStats {
        CaptureStats {
            received_samples: self.context.received.load(Ordering::Relaxed),
            dropped_samples: self.context.dropped.load(Ordering::Relaxed),
            invalid_transfers: self.context.invalid.load(Ordering::Relaxed),
            queue_high_water_blocks: self.context.high_water.load(Ordering::Relaxed),
        }
    }
}

impl Drop for NativeSource {
    fn drop(&mut self) {
        // SAFETY: context and library remain alive until RX has stopped and closed.
        unsafe {
            if self.started {
                let _ = (self.api.stop)(self.device);
            }
            if !self.device.is_null() {
                let _ = (self.api.close)(self.device);
            }
            if self.initialized {
                let _ = (self.api.exit)();
            }
        }
        if self.owns_library {
            IN_USE.store(false, Ordering::Release);
        }
    }
}

fn check(status: c_int, operation: &str) -> Result<()> {
    if status != 0 {
        bail!("libhackrf {operation} failed ({status})");
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn probe_pool_absorbs_a_short_backlog_and_still_accounts_for_overflow() {
        let blocks = 2 * POOL_BLOCKS;
        let ctx = ReceiveContext::new(blocks);
        for _ in 0..blocks {
            ctx.submit(&[0, 0]);
        }
        assert_eq!(ctx.dropped.load(Ordering::Relaxed), 0);
        assert_eq!(ctx.high_water.load(Ordering::Relaxed), blocks);
        ctx.submit(&[0, 0]);
        assert_eq!(ctx.dropped.load(Ordering::Relaxed), 1);
    }

    #[test]
    fn overflow_is_counted_and_buffer_is_reused() {
        let ctx = ReceiveContext::new(1);
        ctx.submit(&[127, 128, 0, 1]);
        ctx.submit(&[1, 2, 3, 4]);
        assert_eq!(ctx.dropped.load(Ordering::Relaxed), 2);
        let block = ctx.ready.pop().unwrap();
        assert_eq!(block.first_sample, 0);
        assert_eq!(&block.bytes[..4], &[127, 128, 0, 1]);
        assert!(ctx.free.push(block).is_ok());
        ctx.submit(&[5, 6]);
        assert_eq!(ctx.ready.pop().unwrap().first_sample, 4);
        assert_eq!(ctx.received.load(Ordering::Relaxed), 5);
    }

    #[test]
    fn callback_rejects_malformed_transfer_without_dereferencing_buffer() {
        let ctx = ReceiveContext::new(1);
        let mut transfer = Transfer {
            device: ptr::null_mut(),
            buffer: ptr::null_mut(),
            buffer_length: 4,
            valid_length: 3,
            rx_ctx: (&ctx as *const ReceiveContext).cast_mut().cast(),
            tx_ctx: ptr::null_mut(),
        };
        assert_eq!(unsafe { receive(&mut transfer) }, -1);
        assert_eq!(ctx.invalid.load(Ordering::Relaxed), 1);
    }
}
