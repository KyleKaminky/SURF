//! Exercise the real dynamic loader, C callback, sample conversion, and cleanup
//! with a test library. Real hardware throughput requires a separate soak test.
use serde_json::Value;
use std::{
    fs,
    path::{Path, PathBuf},
    process::{Command, Stdio},
    sync::atomic::{AtomicU64, Ordering},
    thread,
    time::{Duration, Instant, SystemTime, UNIX_EPOCH},
};

static FIXTURE_ID: AtomicU64 = AtomicU64::new(0);

struct Fixture {
    dir: PathBuf,
    library: PathBuf,
}

impl Fixture {
    fn build() -> Self {
        let unique = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let id = FIXTURE_ID.fetch_add(1, Ordering::Relaxed);
        let dir = std::env::temp_dir().join(format!(
            "surf-native-test-{}-{unique}-{id}",
            std::process::id()
        ));
        fs::create_dir(&dir).unwrap();
        let library = dir.join(if cfg!(target_os = "macos") {
            "libhackrf.dylib"
        } else {
            "libhackrf.so"
        });
        let result = Command::new("cc")
            .args([
                if cfg!(target_os = "macos") {
                    "-dynamiclib"
                } else {
                    "-shared"
                },
                "-fPIC",
                "-std=gnu11",
                "-pthread",
            ])
            .arg(concat!(
                env!("CARGO_MANIFEST_DIR"),
                "/tests/fixtures/hackrf_mock.c"
            ))
            .arg("-o")
            .arg(&library)
            .output()
            .expect("C compiler needed for the libhackrf ABI test");
        assert!(
            result.status.success(),
            "{}",
            String::from_utf8_lossy(&result.stderr)
        );
        Self { dir, library }
    }

    fn run(&self, mode: &str, extra: &[&str]) -> std::process::Output {
        self.run_bounded(
            Command::new(env!("CARGO_BIN_EXE_surf-rf"))
                .args([
                    "--source",
                    "hackrf-native",
                    "--sample-rate-hz",
                    "8000000",
                    "--center-freq-hz",
                    "434000000",
                    "--burst-threshold-db",
                    "18",
                    "--hackrf-library",
                ])
                .arg(&self.library)
                .args(extra)
                .env_remove("SURF_TEST_PROBE_MODE")
                .env("SURF_TEST_RX_MODE", mode),
        )
    }

    fn probe(&self, source: &str, mode: &str, library: &Path) -> Value {
        let output = self.run_bounded(
            Command::new(env!("CARGO_BIN_EXE_surf-rf"))
                .args([
                    "--source",
                    source,
                    "--output",
                    "receiver-check",
                    "--hackrf-library",
                ])
                .arg(library)
                .env("SURF_TEST_PROBE_MODE", mode),
        );
        assert!(output.status.success(), "{output:?}");
        assert!(output.stderr.is_empty());
        serde_json::from_slice(&output.stdout).unwrap()
    }

    fn run_bounded(&self, command: &mut Command) -> std::process::Output {
        let mut child = command
            .env("SURF_TEST_LIFECYCLE", self.dir.join("lifecycle"))
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .spawn()
            .unwrap();
        let deadline = Instant::now() + Duration::from_secs(15);
        while child.try_wait().unwrap().is_none() {
            if Instant::now() > deadline {
                let _ = child.kill();
                let _ = child.wait();
                panic!("native receiver hung against the ABI fixture");
            }
            thread::sleep(Duration::from_millis(10));
        }
        child.wait_with_output().unwrap()
    }

    fn assert_closed(&self) {
        assert_eq!(
            fs::read_to_string(self.dir.join("lifecycle")).unwrap(),
            "init\nopen\nstart\nstop\nclose\nexit\n"
        );
    }
}

impl Drop for Fixture {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.dir);
    }
}

#[test]
fn native_receiver_check_identifies_and_releases_without_tuning_or_streaming() {
    let fixture = Fixture::build();
    let report = fixture.probe("hackrf-native", "ready", &fixture.library);
    assert_eq!(
        report,
        serde_json::json!({
            "schema_version": "surf.receiver_probe.v1",
            "status": "ready",
            "board_id": 2,
        })
    );
    assert_eq!(
        fs::read_to_string(fixture.dir.join("lifecycle")).unwrap(),
        "load\ninit\nopen\nboard-id\nclose\nexit\n"
    );
}

#[test]
fn receiver_check_reports_only_confirmed_absence_and_successful_cleanup() {
    let fixture = Fixture::build();
    let lifecycle = fixture.dir.join("lifecycle");
    for (mode, expected_status, expected_lifecycle) in [
        ("init-failed", "initialization_failed", "load\ninit\n"),
        (
            "usb-error",
            "device_open_failed",
            "load\ninit\nopen\nexit\n",
        ),
        ("device-busy", "device_busy", "load\ninit\nopen\nexit\n"),
        (
            "null-device",
            "device_open_failed",
            "load\ninit\nopen\nexit\n",
        ),
        (
            "no-device",
            "no_device",
            "load\ninit\nopen\nlist\nlist-free\nexit\n",
        ),
        (
            "inaccessible",
            "device_open_failed",
            "load\ninit\nopen\nlist\nlist-free\nexit\n",
        ),
        (
            "list-failed",
            "device_open_failed",
            "load\ninit\nopen\nlist\nlist-free\nexit\n",
        ),
        (
            "no-identity",
            "ready",
            "load\ninit\nopen\nboard-id\nclose\nexit\n",
        ),
        (
            "close-failed",
            "cleanup_failed",
            "load\ninit\nopen\nboard-id\nclose\nexit\n",
        ),
        (
            "exit-failed",
            "cleanup_failed",
            "load\ninit\nopen\nboard-id\nclose\nexit\n",
        ),
    ] {
        let report = fixture.probe("hackrf-native", mode, &fixture.library);
        assert_eq!(report["status"], expected_status, "{mode}");
        assert!(report["board_id"].is_null(), "{mode}");
        assert_eq!(
            fs::read_to_string(&lifecycle).unwrap(),
            expected_lifecycle,
            "{mode}"
        );
        fs::remove_file(&lifecycle).unwrap();
    }
}

#[test]
fn simulated_check_and_missing_library_never_open_hardware() {
    let fixture = Fixture::build();
    let simulated = fixture.probe("simulated", "ready", &fixture.library);
    assert_eq!(simulated["status"], "simulated");
    assert!(simulated["board_id"].is_null());
    let missing = fixture.probe(
        "hackrf-native",
        "ready",
        &fixture.dir.join("missing-library"),
    );
    assert_eq!(missing["status"], "library_unavailable");
    assert!(missing["board_id"].is_null());
    assert!(!fixture.dir.join("lifecycle").exists());
}

#[test]
fn native_iq_conversion_and_clean_shutdown_cross_real_ffi_boundary() {
    let fixture = Fixture::build();
    let output = fixture.run("tone", &["--frames", "3"]);
    assert!(
        output.status.success(),
        "{}",
        String::from_utf8_lossy(&output.stderr)
    );
    let events: Vec<Value> = String::from_utf8(output.stdout)
        .unwrap()
        .lines()
        .map(|line| serde_json::from_str(line).unwrap())
        .collect();
    assert_eq!(events.len(), 3);
    for event in events {
        assert_eq!(event["frequency_hz"], 436_000_000);
        assert!((event["power_db"].as_f64().unwrap() + 6.0206).abs() < 0.01);
    }
    fixture.assert_closed();
}

#[test]
fn native_quiet_stream_obeys_deadline_without_needing_a_callback() {
    let fixture = Fixture::build();
    let output = fixture.run("quiet", &["--duration-seconds", "0.1"]);
    assert!(output.status.success());
    let summary: Value = serde_json::from_slice(&output.stderr).unwrap();
    assert_eq!(summary["processed_frames"], 0);
    assert_eq!(summary["status"], "completed");
    fixture.assert_closed();
}

#[test]
fn native_disconnect_fails_and_closes_resources() {
    let fixture = Fixture::build();
    let output = fixture.run("disconnect", &["--duration-seconds", "1"]);
    assert!(!output.status.success());
    assert!(output.stdout.is_empty());
    assert!(String::from_utf8_lossy(&output.stderr).contains("device disconnected"));
    fixture.assert_closed();
}

#[test]
fn native_observations_update_one_track_and_flush_on_completion() {
    let fixture = Fixture::build();
    let output = fixture.run(
        "paced-tone",
        &["--frames", "4096", "--output", "observations"],
    );
    assert!(
        output.status.success(),
        "{}",
        String::from_utf8_lossy(&output.stderr)
    );
    let records: Vec<Value> = String::from_utf8(output.stdout)
        .unwrap()
        .lines()
        .map(|line| serde_json::from_str(line).unwrap())
        .collect();
    assert!(records.len() >= 2);
    assert_eq!(records[0]["state"], "active");
    assert!(records
        .iter()
        .all(|r| r["observation_id"] == records[0]["observation_id"]));
    let last = records.last().unwrap();
    assert_eq!(last["state"], "ended");
    assert_eq!(last["activity"], "brief");
    assert_eq!(last["end_reason"], "capture_end");
    assert_eq!(last["detection_count"], 4096);
    assert_eq!(last["frequency_hz"], 436000000);
    fixture.assert_closed();
}

#[test]
fn native_sweep_retunes_and_marks_underfilled_dwells_uncovered() {
    let fixture = Fixture::build();
    let output = fixture.run(
        "paced-tone",
        &[
            "--output",
            "sweep",
            "--sweep-start-hz",
            "432000000",
            "--sweep-end-hz",
            "436000000",
            "--sweep-dwell-seconds",
            "1",
            "--duration-seconds",
            "4.5",
        ],
    );
    assert!(
        output.status.success(),
        "{}",
        String::from_utf8_lossy(&output.stderr)
    );
    let records: Vec<Value> = String::from_utf8(output.stdout)
        .unwrap()
        .lines()
        .map(|line| serde_json::from_str(line).unwrap())
        .collect();
    assert!(records.len() >= 2);
    for (sequence, record) in records.iter().enumerate() {
        assert_eq!(record["schema_version"], "surf.sweep_dwell.v1");
        assert_eq!(record["sequence"], sequence);
        assert_eq!(record["coverage_valid"], false);
        assert!(record["candidates"].as_array().unwrap().len() <= 8);
    }
    assert!(records
        .iter()
        .any(|record| record["processed_samples"].as_u64().unwrap() > 0));
    let summary: Value = serde_json::from_slice(&output.stderr).unwrap();
    assert_eq!(summary["status"], "completed");
    assert_eq!(summary["sweep_dwells"], records.len());
    let lifecycle = fs::read_to_string(fixture.dir.join("lifecycle")).unwrap();
    let steps: Vec<&str> = lifecycle.lines().collect();
    assert_eq!(steps.len(), records.len() * 6);
    for chunk in steps.chunks_exact(6) {
        assert_eq!(chunk, ["init", "open", "start", "stop", "close", "exit"]);
    }
}

#[test]
fn native_sweep_quiet_receiver_does_not_claim_coverage() {
    let fixture = Fixture::build();
    let output = fixture.run(
        "quiet",
        &[
            "--output",
            "sweep",
            "--sweep-start-hz",
            "432000000",
            "--sweep-end-hz",
            "436000000",
            "--duration-seconds",
            "1.1",
        ],
    );
    assert!(output.status.success());
    let records: Vec<Value> = String::from_utf8(output.stdout)
        .unwrap()
        .lines()
        .map(|line| serde_json::from_str(line).unwrap())
        .collect();
    assert_eq!(records.len(), 1);
    assert_eq!(records[0]["processed_samples"], 0);
    assert_eq!(records[0]["coverage_valid"], false);
}
