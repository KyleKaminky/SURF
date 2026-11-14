//! Offline development runner. Accepts bounded JSON pulse durations, never IQ.
use anyhow::{bail, Context, Result};
use std::{
    io::{Read, Write},
    path::PathBuf,
    sync::{
        atomic::{AtomicBool, Ordering},
        Arc,
    },
};
use surf_rf::tx028_decoder::{decode_pulses, MAX_INPUT_BYTES};

fn main() -> Result<()> {
    let args: Vec<_> = std::env::args_os().collect();
    if args.len() != 3 {
        bail!("usage: tx028_offline /absolute/path/to/rtl_433 pulse-durations.json");
    }
    let executable = PathBuf::from(&args[1]);
    let file = std::fs::File::open(&args[2]).context("opening pulse metadata")?;
    let mut bytes = Vec::new();
    file.take((MAX_INPUT_BYTES + 1) as u64)
        .read_to_end(&mut bytes)?;
    if bytes.len() > MAX_INPUT_BYTES {
        bail!("pulse metadata exceeds input byte limit");
    }
    let pulses: Vec<[u32; 2]> =
        serde_json::from_slice(&bytes).context("expected integer pulse pairs")?;
    let cancelled = Arc::new(AtomicBool::new(false));
    let flag = cancelled.clone();
    ctrlc::set_handler(move || flag.store(true, Ordering::Relaxed))?;
    let report = decode_pulses(&executable, &pulses, &cancelled);
    let mut stdout = std::io::stdout().lock();
    serde_json::to_writer(&mut stdout, &report)?;
    writeln!(stdout)?;
    Ok(())
}
