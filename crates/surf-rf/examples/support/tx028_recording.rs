//! Explicit, local TX028 sample fixtures. Only Rust reads/writes sample bytes.
use super::windows::{Window, MAX_WINDOWS, RATE, WINDOW_SAMPLES};
use anyhow::{ensure, Context, Result};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{
    fs::{self, DirBuilder, OpenOptions},
    io::{Read, Write},
    os::unix::fs::{DirBuilderExt, OpenOptionsExt},
    path::{Path, PathBuf},
};

const MAX_MANIFEST: usize = 512 * 1024;
const SCHEMA: &str = "surf.tx028_iq_fixture.v1";

#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Entry {
    filename: String,
    byte_count: usize,
    sha256: String,
    first_sample: u64,
    end_sample_exclusive: u64,
    trigger_sample: u64,
    observation_id: u64,
}

#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Manifest {
    schema: String,
    format: String,
    sample_rate_hz: u32,
    writer_binary_sha256: String,
    retention: String,
    capture: Value,
    windows: Vec<Entry>,
}

fn digest(bytes: &[u8]) -> String {
    format!("{:x}", Sha256::digest(bytes))
}

fn bounded_read(path: &Path, limit: usize) -> Result<Vec<u8>> {
    let file = OpenOptions::new()
        .read(true)
        .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
        .open(path)
        .context("opening fixture file")?;
    let meta = file.metadata()?;
    ensure!(
        meta.is_file() && meta.len() <= limit as u64,
        "fixture file type or size exceeds limit"
    );
    let mut bytes = Vec::with_capacity(meta.len() as usize);
    file.take(limit as u64 + 1).read_to_end(&mut bytes)?;
    ensure!(bytes.len() <= limit, "fixture grew beyond limit");
    Ok(bytes)
}

fn create_private(path: &Path, bytes: &[u8]) -> Result<()> {
    let mut file = OpenOptions::new()
        .write(true)
        .create_new(true)
        .mode(0o600)
        .open(path)?;
    file.write_all(bytes)?;
    file.sync_all()?;
    Ok(())
}

pub struct Recording {
    directory: PathBuf,
    writer_binary_sha256: String,
}

impl Recording {
    pub fn create(directory: &Path) -> Result<Self> {
        ensure!(
            directory.is_absolute(),
            "recording directory must be absolute"
        );
        let binary = bounded_read(&std::env::current_exe()?, 64 * 1024 * 1024)?;
        let writer_binary_sha256 = digest(&binary);
        // This reserves a fresh destination before hardware opens. Existing
        // recordings, directories and symlinks are never replaced.
        DirBuilder::new()
            .mode(0o700)
            .create(directory)
            .context("recording destination must be a fresh directory")?;
        Ok(Self {
            directory: directory.to_owned(),
            writer_binary_sha256,
        })
    }

    pub fn save(&self, capture: Value, windows: &[Window]) -> Result<Value> {
        ensure!(windows.len() <= MAX_WINDOWS, "too many recording windows");
        ensure!(
            capture["sample_rate_hz"] == RATE,
            "unsupported recording sample rate"
        );
        let mut entries = Vec::with_capacity(windows.len());
        for (index, window) in windows.iter().enumerate() {
            let bytes = window.iq.len();
            ensure!(
                bytes > 0 && bytes <= WINDOW_SAMPLES * 2 && bytes % 2 == 0,
                "invalid recording window size"
            );
            let end = window
                .first_sample
                .checked_add(bytes as u64 / 2)
                .context("sample interval overflow")?;
            ensure!(
                (window.first_sample..end).contains(&window.trigger_sample),
                "trigger outside window"
            );
            let filename = format!("window-{:02}.cs8", index + 1);
            create_private(&self.directory.join(&filename), &window.iq)?;
            entries.push(Entry {
                filename,
                byte_count: bytes,
                sha256: digest(&window.iq),
                first_sample: window.first_sample,
                end_sample_exclusive: end,
                trigger_sample: window.trigger_sample,
                observation_id: window.observation_id,
            });
        }
        let manifest = Manifest {
            schema: SCHEMA.into(),
            format: "cs8_interleaved_i_q".into(),
            sample_rate_hz: RATE,
            writer_binary_sha256: self.writer_binary_sha256.clone(),
            retention: "local_only_until_user_deletes_fixture_directory".into(),
            capture,
            windows: entries,
        };
        let bytes = serde_json::to_vec_pretty(&manifest)?;
        ensure!(
            bytes.len() <= MAX_MANIFEST,
            "recording metadata exceeds limit"
        );
        create_private(&self.directory.join("manifest.pending"), &bytes)?;
        // A complete manifest is the commit marker. An interrupted/failed save
        // leaves a bounded, explicitly incomplete bundle that cannot be replayed.
        fs::rename(
            self.directory.join("manifest.pending"),
            self.directory.join("manifest.json"),
        )?;
        Ok(json!({"status":"complete", "directory":self.directory,
            "manifest":self.directory.join("manifest.json"), "manifest_sha256":digest(&bytes),
            "window_count":manifest.windows.len(),
            "sample_bytes":manifest.windows.iter().map(|w| w.byte_count).sum::<usize>(),
            "retention":manifest.retention, "writer_binary_sha256":manifest.writer_binary_sha256}))
    }
}

pub struct Fixture {
    directory: PathBuf,
    manifest: Manifest,
    pub manifest_sha256: String,
}

impl Fixture {
    pub fn open(directory: &Path) -> Result<Self> {
        let bytes = bounded_read(&directory.join("manifest.json"), MAX_MANIFEST)
            .context("complete recording manifest unavailable")?;
        let manifest: Manifest = serde_json::from_slice(&bytes)?;
        ensure!(
            manifest.schema == SCHEMA
                && manifest.format == "cs8_interleaved_i_q"
                && manifest.sample_rate_hz == RATE
                && manifest.capture["sample_rate_hz"] == RATE,
            "unsupported recording schema/format/rate"
        );
        ensure!(
            manifest.windows.len() <= MAX_WINDOWS,
            "too many recorded windows"
        );
        let fixture = Self {
            directory: directory.to_owned(),
            manifest,
            manifest_sha256: digest(&bytes),
        };
        // Validate every window before decoding any. Discard each temporary
        // buffer, then verify again when loading it for playback.
        for index in 0..fixture.len() {
            fixture.read_window(index)?;
        }
        Ok(fixture)
    }

    pub fn len(&self) -> usize {
        self.manifest.windows.len()
    }
    pub fn capture(&self) -> &Value {
        &self.manifest.capture
    }
    pub fn writer_sha256(&self) -> &str {
        &self.manifest.writer_binary_sha256
    }

    pub fn read_window(&self, index: usize) -> Result<Window> {
        let entry = self
            .manifest
            .windows
            .get(index)
            .context("window index out of range")?;
        ensure!(
            entry.filename == format!("window-{:02}.cs8", index + 1),
            "invalid window filename"
        );
        ensure!(
            entry.byte_count > 0
                && entry.byte_count <= WINDOW_SAMPLES * 2
                && entry.byte_count % 2 == 0,
            "invalid recorded window length"
        );
        ensure!(
            entry.first_sample.checked_add(entry.byte_count as u64 / 2)
                == Some(entry.end_sample_exclusive)
                && (entry.first_sample..entry.end_sample_exclusive).contains(&entry.trigger_sample),
            "invalid recorded sample interval"
        );
        let iq = bounded_read(&self.directory.join(&entry.filename), entry.byte_count)?;
        ensure!(iq.len() == entry.byte_count, "truncated recorded window");
        ensure!(
            digest(&iq) == entry.sha256,
            "recorded window checksum mismatch"
        );
        Ok(Window {
            first_sample: entry.first_sample,
            trigger_sample: entry.trigger_sample,
            observation_id: entry.observation_id,
            iq,
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::{
        os::unix::fs::{symlink, PermissionsExt},
        sync::atomic::{AtomicU64, Ordering},
    };
    static NEXT: AtomicU64 = AtomicU64::new(0);

    struct Temp(PathBuf);
    impl Temp {
        fn new() -> Self {
            Self(std::env::temp_dir().join(format!(
                "surf-iq-recording-test-{}-{}",
                std::process::id(),
                NEXT.fetch_add(1, Ordering::Relaxed)
            )))
        }
    }
    impl Drop for Temp {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.0);
        }
    }

    fn window() -> Window {
        Window {
            first_sample: 80,
            trigger_sample: 81,
            observation_id: 4,
            iq: vec![0, 127, 128, 1],
        }
    }
    fn save(path: &Path) {
        Recording::create(path)
            .unwrap()
            .save(
                json!({"capture_id":"synthetic-test",
            "source":"synthetic_fixture", "status":"completed", "sample_rate_hz":RATE}),
                &[window()],
            )
            .unwrap();
    }

    #[test]
    fn round_trip_preserves_samples_metadata_permissions_and_refuses_overwrite() {
        let dir = Temp::new();
        save(&dir.0);
        let fixture = Fixture::open(&dir.0).unwrap();
        assert_eq!(fixture.len(), 1);
        assert_eq!(fixture.capture()["source"], "synthetic_fixture");
        let restored = fixture.read_window(0).unwrap();
        assert_eq!(restored.iq, window().iq);
        assert_eq!(
            (
                restored.first_sample,
                restored.trigger_sample,
                restored.observation_id
            ),
            (80, 81, 4)
        );
        assert_eq!(
            fs::metadata(&dir.0).unwrap().permissions().mode() & 0o777,
            0o700
        );
        assert_eq!(
            fs::metadata(dir.0.join("window-01.cs8"))
                .unwrap()
                .permissions()
                .mode()
                & 0o777,
            0o600
        );
        assert!(Recording::create(&dir.0).is_err());
    }

    #[test]
    fn rejects_corruption_truncation_symlinks_and_incomplete_bundles() {
        let dir = Temp::new();
        save(&dir.0);
        let file = dir.0.join("window-01.cs8");
        fs::write(&file, [0, 126, 128, 1]).unwrap();
        assert!(Fixture::open(&dir.0).is_err());
        fs::write(&file, [0, 127]).unwrap();
        assert!(Fixture::open(&dir.0).is_err());
        fs::remove_file(&file).unwrap();
        symlink(dir.0.join("manifest.json"), &file).unwrap();
        assert!(Fixture::open(&dir.0).is_err());
        fs::remove_file(dir.0.join("manifest.json")).unwrap();
        assert!(Fixture::open(&dir.0).is_err());
    }

    #[test]
    fn rejects_manifest_path_and_size_manipulation() {
        for mode in ["path", "oversize", "interval", "rate", "count"] {
            let dir = Temp::new();
            save(&dir.0);
            let path = dir.0.join("manifest.json");
            let mut value: Value = serde_json::from_slice(&fs::read(&path).unwrap()).unwrap();
            match mode {
                "path" => value["windows"][0]["filename"] = json!("../outside.cs8"),
                "oversize" => value["windows"][0]["byte_count"] = json!(WINDOW_SAMPLES * 2 + 2),
                "interval" => value["windows"][0]["end_sample_exclusive"] = json!(999),
                "rate" => value["sample_rate_hz"] = json!(0),
                "count" => {
                    value["windows"] = json!([
                        value["windows"][0].clone(),
                        value["windows"][0].clone(),
                        value["windows"][0].clone(),
                        value["windows"][0].clone()
                    ])
                }
                _ => unreachable!(),
            }
            fs::write(path, serde_json::to_vec(&value).unwrap()).unwrap();
            assert!(Fixture::open(&dir.0).is_err(), "{mode}");
        }
    }

    #[test]
    fn empty_fixture_keeps_no_detection_metadata_without_inventing_iq() {
        let dir = Temp::new();
        Recording::create(&dir.0)
            .unwrap()
            .save(
                json!({"sample_rate_hz":RATE,
            "source":"synthetic_fixture", "status":"failed", "final_receiver_health":null}),
                &[],
            )
            .unwrap();
        let fixture = Fixture::open(&dir.0).unwrap();
        assert_eq!(fixture.len(), 0);
        assert_eq!(fixture.capture()["status"], "failed");
        assert!(fixture.capture()["final_receiver_health"].is_null());
    }
}
