use serde_json::Value;
use std::{
    io::{BufRead, BufReader},
    process::{Child, Command, Stdio},
    thread,
    time::{Duration, Instant},
};

fn command() -> Command {
    Command::new(env!("CARGO_BIN_EXE_surf-rf"))
}

fn wait_bounded(child: &mut Child, timeout: Duration) {
    let start = Instant::now();
    while child.try_wait().unwrap().is_none() {
        if start.elapsed() > timeout {
            let _ = child.kill();
            let _ = child.wait();
            panic!("receiver did not exit within {timeout:?}");
        }
        thread::sleep(Duration::from_millis(10));
    }
}

#[test]
fn stdout_is_only_events_and_timing_follows_sample_rate() {
    let out = command()
        .args(["--source", "simulated", "--frames", "3"])
        .output()
        .unwrap();
    assert!(
        out.status.success(),
        "{}",
        String::from_utf8_lossy(&out.stderr)
    );
    let events: Vec<Value> = String::from_utf8(out.stdout)
        .unwrap()
        .lines()
        .map(|line| serde_json::from_str(line).unwrap())
        .collect();
    assert_eq!(events.len(), 3);
    for event in &events {
        assert_eq!(event["schema_version"], "surf.rf_event.v1");
        assert_eq!(event["source"], "simulated");
        assert_eq!(event["modulation_guess"], "UNKNOWN");
        assert!(event["power_db"].as_f64().unwrap() < 0.0);
        assert!(event.get("iq").is_none());
    }
    let delta = events[1]["timestamp"].as_f64().unwrap() - events[0]["timestamp"].as_f64().unwrap();
    assert!((delta - 2048.0 / 2_000_000.0).abs() < 1e-6);
    let summary: Value = serde_json::from_slice(&out.stderr).unwrap();
    assert_eq!(summary["processed_frames"], 3);
}

#[test]
fn deadline_works_when_stdout_consumer_does_not_read() {
    let mut child = command()
        .args(["--source", "simulated", "--duration-seconds", "0.3"])
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .unwrap();
    wait_bounded(&mut child, Duration::from_secs(3));
    let out = child.wait_with_output().unwrap();
    assert!(out.status.success());
    let summary: Value = serde_json::from_slice(&out.stderr).unwrap();
    assert_eq!(summary["status"], "completed");
}

#[test]
fn sigterm_cancels_without_waiting_for_capture_limit() {
    let mut child = command()
        .args(["--source", "simulated"])
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .unwrap();
    // Receiving an event proves the handler and source have initialized.
    let mut reader = BufReader::new(child.stdout.take().unwrap());
    let mut line = String::new();
    reader.read_line(&mut line).unwrap();
    assert!(!line.is_empty());
    assert_eq!(unsafe { libc::kill(child.id() as i32, libc::SIGTERM) }, 0);
    wait_bounded(&mut child, Duration::from_secs(2));
    let out = child.wait_with_output().unwrap();
    assert!(out.status.success());
    let summary: Value = serde_json::from_slice(&out.stderr).unwrap();
    assert_eq!(summary["status"], "cancelled");
}

#[test]
fn missing_native_library_fails_cleanly_without_events() {
    let out = command()
        .args([
            "--source",
            "hackrf-native",
            "--hackrf-library",
            "/nonexistent/surf/libhackrf.so",
            "--frames",
            "1",
        ])
        .output()
        .unwrap();
    assert!(!out.status.success());
    assert!(out.stdout.is_empty());
    assert!(String::from_utf8_lossy(&out.stderr).contains("Could not load libhackrf"));
}

#[test]
fn observations_flush_at_capture_end_without_changing_default_schema() {
    let out = command()
        .args([
            "--source",
            "simulated",
            "--frames",
            "3",
            "--output",
            "observations",
        ])
        .output()
        .unwrap();
    assert!(
        out.status.success(),
        "{}",
        String::from_utf8_lossy(&out.stderr)
    );
    let records: Vec<Value> = String::from_utf8(out.stdout)
        .unwrap()
        .lines()
        .map(|line| serde_json::from_str(line).unwrap())
        .collect();
    assert!(!records.is_empty());
    for record in &records {
        assert_eq!(record["schema_version"], "surf.signal_observation.v1");
        assert_eq!(record["state"], "ended");
        assert_eq!(record["end_reason"], "capture_end");
        assert_eq!(record["source"], "simulated");
        assert_eq!(record["modulation_guess"], "UNKNOWN");
        assert!(record["capture_id"].is_string());
        assert!(record["detection_count"].as_u64().unwrap() <= 3);
    }
    let summary: Value = serde_json::from_slice(&out.stderr).unwrap();
    assert_eq!(summary["emitted_events"], 0);
    assert_eq!(summary["emitted_observations"], records.len());
    assert_eq!(summary["unwritten_final_observations"], 0);
}

#[test]
fn confirmation_policy_is_configurable_and_filtering_is_reported() {
    let out = command()
        .args([
            "--source",
            "simulated",
            "--frames",
            "3",
            "--output",
            "observations",
            "--observation-min-detections",
            "1000000",
            "--observation-confirm-snr-db",
            "200",
        ])
        .output()
        .unwrap();
    assert!(out.status.success());
    assert!(out.stdout.is_empty());
    let summary: Value = serde_json::from_slice(&out.stderr).unwrap();
    assert_eq!(summary["confirmed_tracks"], 0);
    assert!(summary["suppressed_tracks"].as_u64().unwrap() > 0);
    assert!(summary["suppressed_detections"].as_u64().unwrap() >= 3);
    assert_eq!(
        summary["observation_confirmation"]["min_detections"],
        1000000
    );

    let out = command()
        .args([
            "--source",
            "simulated",
            "--frames",
            "1",
            "--output",
            "observations",
            "--observation-min-detections",
            "1",
            "--observation-confirm-snr-db",
            "200",
        ])
        .output()
        .unwrap();
    assert!(out.status.success());
    assert!(!out.stdout.is_empty());
    let summary: Value = serde_json::from_slice(&out.stderr).unwrap();
    assert_eq!(summary["suppressed_tracks"], 0);
}

#[test]
fn observation_cancellation_flushes_and_exits() {
    let mut child = command()
        .args(["--source", "simulated", "--output", "observations"])
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .unwrap();
    let mut reader = BufReader::new(child.stdout.take().unwrap());
    let mut line = String::new();
    reader.read_line(&mut line).unwrap();
    assert!(!line.is_empty());
    assert_eq!(unsafe { libc::kill(child.id() as i32, libc::SIGTERM) }, 0);
    wait_bounded(&mut child, Duration::from_secs(3));
    let out = child.wait_with_output().unwrap();
    assert!(out.status.success());
    let summary: Value = serde_json::from_slice(&out.stderr).unwrap();
    assert_eq!(summary["status"], "cancelled");
}

#[test]
fn unread_observation_pipe_cannot_block_deadline_or_final_flush() {
    let mut child = command()
        .args([
            "--source",
            "simulated",
            "--output",
            "observations",
            "--sample-rate-hz",
            "2000",
            "--fft-size",
            "128",
            "--duration-seconds",
            "0.3",
        ])
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .unwrap();
    wait_bounded(&mut child, Duration::from_secs(3));
    let out = child.wait_with_output().unwrap();
    assert!(out.status.success());
    let summary: Value = serde_json::from_slice(&out.stderr).unwrap();
    assert_eq!(summary["output_incomplete"], true);
}
