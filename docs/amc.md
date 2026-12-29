# Automatic modulation classification

SURF can estimate the modulation of an isolated complex signal. A prediction
describes one window of one observation. It cannot identify a transmitter,
decode a protocol or turn a frequency match into an identity.

**Keep AMC disabled for routine monitoring.** In the independent synthetic
test, exact matches were rare even with conservative rejection. The
[alignment checks](#paired-alignment-checks) show strong sensitivity to preprocessing.
The opt-in path is useful for validation against a known source.
See the [measured comparison](#measured-comparison), [candidate review](amc-research.md)
and [IQ ownership decision](decisions/0003-modulation-inference.md).

## Try it without a radio

From the repository root, reproduce the M1 comparison with one command.

```sh
uv run --frozen --group amc surf-amc benchmark --all --profile full --download --fresh
```

Omit `--fresh` to resume. Use `--profile quick` for a shorter comparison.
The first run needs network access to install CPU dependencies and retrieve
about 125 MB of checkpoints. No training, radio, public IQ dataset, CUDA
runtime or cloud inference is involved.

```sh
uv run --frozen surf-amc list-models
uv run --frozen surf-amc download --model cvnet_rf
uv run --frozen --group amc surf-amc benchmark --model cvnet_rf --profile smoke
uv run --frozen --group amc surf-amc benchmark --all --profile quick --download
uv run --frozen --group amc surf-amc compare --profile quick
```

Use `--model` repeatedly for a subset. Without a selection, benchmark runs
the configured model. A failed model is reported separately and the command
exits nonzero. Completed peers keep their results. The comparison's common
set is the intersection of the completed models only.

Output goes to `.surf/amc/PROFILE/` or `--output-dir DIR`.

| File | Contents |
| --- | --- |
| `report.html` | Offline sortable tables, plots, selectable models, confusion counts and row percentages, score reliability and rejection diagnostics |
| `results.json` | All aggregate metrics, timing samples, profiles, model versions, artifact checksums, configuration and host metadata |
| `comparison.csv` | One row per model, comparison scope and batch size |
| `cases.csv` | Individual truth, decisions, timing and original probability maps |
| `runs/` | Completed JSON with individual predictions, plus resumable checkpoints for interrupted runs |

Each run uses a key derived from the benchmark version, profile, seed,
settings, model revision, artifacts and execution environment. Completed
trial/SNR groups survive interruptions. Incomplete groups are regenerated.
The timing pass is repeated when resuming a partial model. `compare` reads
the most recently saved matching run for each model on the latest matching
host environment. It does not run inference. Use separate output directories
for separate configurations if keeping multiple reports. The HTML contains
summary data only and can be moved anywhere.

## Use a classifier

For synthetic or authorized offline input, the API takes one finite channel
as a flat complex array, sample rate in Hz, and optionally a measured occupied
bandwidth in Hz.

```python
from surf_analysis.amc import Config, create_classifier
from surf_analysis.amc.synthetic import RATE, generate

classifier = create_classifier(Config(enabled=True, model="cvnet_real"))
try:
    iq = generate("BPSK", snr=20, trial=0, seed=42, size=4096)
    result = classifier.predict(iq, RATE)
    print(result.to_dict())
finally:
    classifier.unload()
```

For fixed observations follow the [simulator walkthrough](observation-service.md#automatic-modulation-classification).
Use a current Rust release build. Set `SURF_AMC_CONFIG` on the collector or
MCP process to the absolute path of a local TOML file like this one.

```toml
[modulation]
enabled = true
model = "cvnet_real"
backend = "cpu"
max_windows = 8
batch_size = 8
min_interval_seconds = 0.25
max_entropy = 0.60
min_margin = 0.25
min_agreement = 0.75

[modulation.models.cvnet_real]
confidence_threshold = 0.80

[modulation.models.cvnet_rf]
confidence_threshold = 0.80

[modulation.models.spectrumfm]
confidence_threshold = 0.85
```

Download the desired model first. Change only `model` to switch on the next
capture. Each model subtable can override the shared policy. The example
gives the defaults for enabled operation. With no config, AMC stays off.
`cvnet_real` is the low-latency test option when no adapter is named.
The single supported device is CPU. The configured limit is 1–32 windows
per signal and 1–32 windows per model call. The selection interval is
0.01–3600 seconds of sample time.

Weights are cached in `~/.cache/surf/amc`, configurable via `SURF_AMC_CACHE`.
SURF verifies SHA-256 and size on download and again before deserializing
the same bytes with `weights_only=True`. Downloads use temporary **weight**
files and atomic replacement. Only the CLI fetches files. The worker cannot
trigger a network fallback and imports the model runtime lazily.

### Reading evidence

* The Rust detector selects up to four distinct confirmed narrow tracks per
  finite fixed capture. After reception stops Rust translates, filters and
  decimates each channel. One local inference worker handles the batch.
  No raw IQ passes into the analysis collector, database, reports or chat.
  Dedicated inspections, sweeps and unbounded streams retain their existing
  behavior. No new receiver backend is added.
* Windows are disjoint and spread over the available channel. Empty,
  nonfinite and near-constant data cannot produce a label. The input cap is
  1,048,576 samples. With a supplied occupied bandwidth the current adapters
  downsample rates above six times that width using an anti-aliased rational
  filter. This is a bounded oversampling heuristic. Neither the detector's
  above-threshold span nor the FIR passband is an occupied-width measurement,
  so the integrated path keeps the channel rate. No symbol timing is implied.
* CVNet removes DC and standardizes I and Q separately. SpectrumFM keeps the
  mean and scales both components together using the training RMS. Each
  adapter returns softmax distributions over its own original labels. SURF
  averages them arithmetically. The maximum of that distribution is the
  uncalibrated `confidence`, even when the decision is `unknown`.
* Reject if the maximum is too low, normalized Shannon entropy is too high,
  the top-two difference is too small, or too few window winners agree with
  the aggregate winner. Thresholds are heuristics. See `reason` for the first
  failed rule. One window has agreement 1 by definition. A high score can
  still be confidently wrong on an unfamiliar signal.
* Variants and families stay distinct. For example, `QAM16` normalizes to
  `16QAM` in the QAM family, GMSK belongs to FSK, and OQPSK belongs to PSK.
  PAM4 stays distinct from 4ASK. WBFM, FM and the different AM sideband and
  carrier options are separate classes. The probability map keeps raw keys.

| Status | Meaning |
| --- | --- |
| `classified` | All decision rules passed, provisional modulation and family available |
| `unknown` | Score distribution available, policy abstained |
| `insufficient_samples` | No complete trained input window |
| `low_quality` | Unusable samples or failed quality check |
| `error` | Invalid input, missing dependency or checkpoint, or failed inference |
| `disabled` | Disabled API call. No production worker or evidence row is created |

A missing `amc` field means no retained estimate. Check capture status,
receiver health and `summary.amc` separately. The [metadata schema](../schemas/modulation_evidence.v1.schema.json)
is additive. Original detector labels, timing and decoder records remain intact.

### Known-source evaluation

Use a controlled, authorized source with independently known modulation
and verify its timing and isolation. Record the run and observation IDs.
Compare the retained result without reading IQ or writing a label to history.

```sh
uv run --frozen surf-amc evaluate --db .surf/observations.sqlite3 \
  --run-id RUN_ID --observation-id 1 --truth 16QAM
```

Default source is HackRF. Pass `--source simulated` for a simulator check.
Use `--truth UNKNOWN` only for an independently established negative control.
An unsupported named class stays unscored to prevent spelling errors from
counting as successful rejection. Incomplete or unhealthy captures are
rejected. Keep these results separate from the simulator. A retune, repeat
observation or another model needs its own authorized acquisition. There is
no retrospective reclassification of live samples.

## Benchmark design

| Profile | SNR in dB | Repetitions per label and SNR | Samples per case | Timings per batch |
| --- | --- | ---: | ---: | ---: |
| smoke | 15 | 1 | 2,048 | 3 |
| quick | −10 to 30, step 5 | 1 | 4,096 | 15 |
| full | −10 to 30, step 5 | 12 | 8,192 | 60 |

[Generator v1](../packages/surf_analysis/surf_analysis/amc/synthetic.py)
uses seeded NumPy and SciPy. It streams one independently generated
baseband case at a time at 125 kS/s. A case seed depends on version, seed,
label, SNR and trial. Iteration order, resume point and adapter choice do
not affect the input. Smoke uses BPSK, QPSK, OFDM and noise. The two longer
profiles use all supported labels plus the fixed operational set.

Digital examples vary between 4 and 12 samples/symbol. Linear constellations
use root-raised-cosine pulses with varying roll-off. Other examples use
continuous or discontinuous phase FSK, Gaussian shaping, multitone messages
for AM and FM, cyclic-prefix OFDM and chirps. The generator varies amplitude,
phase, residual carrier offset up to 0.5% of the sample rate, clock offset
up to 100 ppm, a delayed path, I/Q imbalance and AWGN. About 30% of cases
have a truncated active interval. SNR is relative to active complex power.
Noise-only cases use the SNR key for independent seeds and are omitted from
SNR curves. Representative APSK rings and analog messages approximate
families. This generator is independent of the training corpora and does
not replicate all pulse shapes, interference, hardware distortions or
receiver trigger bias.

* **Common** uses exact normalized shared labels. Predictions can still
  choose any native label. No masking or renormalization is performed.
* **Native** covers each adapter's label set. These are fresh synthetic
  examples even on native classes. No examples come from a training split.
* **Operational** uses the same 17 signals including noise and unfamiliar
  modulations. Truth outside an adapter's vocabulary maps to UNKNOWN only
  for scoring rejection. Compare correct and wrong accepted counts and
  coverage together. Rejection alone favors a small vocabulary.

Accuracy, confusion, macro F1, balanced accuracy and per-class values use
the final decisions. Macro averages use true classes with support and
zero precision for no predicted positives. Top-1, top-3 and 10-bin expected
calibration error use known cases before abstention. ECE weights absolute
bin gaps by support. Coverage is the accepted share, and accepted accuracy
is undefined at zero coverage. The curve varies only the score cutoff in
0.01 steps. The report tests each rule alone as well as the deployed joint
rule. No calibrator was fitted. Reserve separate seeds or source sessions
for tuning and final evaluation.

Each model runs in a fresh CPU process. Load includes checkpoint verification,
Torch import and graph preparation. Cold time covers the first prediction
after load. Warm batches of 1, 8 and 32 windows use a disjoint timing seed.
Median and p95 cover the entire prediction call. Model time includes tensor
conversion, forward and softmax. Preprocessing includes validation and input
formatting. Throughput is windows per second. Process CPU time divided by
elapsed time may exceed 100% with native threads. Peak RAM is the process
high-water RSS including load. Incremental RAM is the largest RSS sampled
after cold or warm inference minus post-load RSS. It can miss transient
allocations. The timings exclude signal generation, RF acquisition, Rust
filtering and IPC. System load can affect timings.

## Add another model

1. Verify a licensed trained classification head, label order, checkpoint
   hash and input assumptions. Add a subclass of
   [WindowClassifier](../packages/surf_analysis/surf_analysis/amc/base.py).
   Set `labels` in original output order, `window_size`, `threshold`,
   `version`, and `artifacts`. Preserve variant distinctions in
   [taxonomy.py](../packages/surf_analysis/surf_analysis/amc/taxonomy.py).
2. Implement `load` (idempotent), `unload`, `format_windows` and
   `probabilities`. Override `resample` if the training distribution warrants
   it. `probabilities` returns one finite, nonnegative distribution
   per window. For PyTorch, subclass `TorchClassifier`, implement `prepare`
   and `forward`, and reuse the restricted CPU loader. Import optional
   runtime dependencies inside adapter methods.
3. Add one entry to [MODELS](../packages/surf_analysis/surf_analysis/amc/registry.py).
   New label types need a corresponding independent synthetic generator for
   native evaluation. Check output parity, model memory, batch shapes and
   timeout behavior before enabling it on a receiver.
4. Run `uv run --frozen --group amc-test pytest -q` for mock-model and
   regression tests without installing Torch. Run smoke with the actual
   weights and compare on held-out data. Increment the generator version
   whenever the evaluation distribution changes.

After downloading all three models, run the numerical checks against stored
upstream reference values with
`SURF_AMC_TEST_WEIGHTS=1 uv run --frozen --group amc pytest -q packages/surf_analysis/tests/test_amc_inference.py -k pinned`.

## Measured comparison

See the [candidate and dataset notes](amc-research.md) for original sources
and exclusions.

### M1 CPU results, 2026-12-23

[Open the standalone report](assets/amc-m1/report.html) or download the
[JSON summary](assets/amc-m1/results.json) and [comparison CSV](assets/amc-m1/comparison.csv).
Open the HTML locally with JavaScript enabled. The full run used an
Apple M1 with 8 GiB of unified memory, macOS 27.2.1 arm64, Python 3.12.12,
PyTorch 2.16.0, NumPy 2.4.6, SciPy 1.18.1 and psutil 7.2.2. Seed 20261223,
v1 generator, default settings, no environment overrides. Batch size 8
processes all eight available windows in one call and reduced per-window
latency relative to separate batch-1 predictions on this CPU.

Across the 1,836 common operational inputs, each class contributed 108
examples. The 8,856 model predictions across all scopes reuse overlapping
cases once per model. Exact and mismatch counts cover only accepted
labels. Overall accuracy also credits rejections of signals outside the
exact vocabulary. That convention can penalize physically plausible
broader labels. See [overlap sensitivity](#overlap-sensitivity).

| Adapter | Exact | Mismatch | Coverage | Accepted exact accuracy | Overall accuracy | Always UNKNOWN |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| cvnet_real | 1 | 66 | 3.65% | 1.49% | 34.86% | 35.29% |
| cvnet_rf | 1 | 17 | 0.98% | 5.56% | 34.86% | 35.29% |
| spectrumfm | 42 | 220 | 14.27% | 16.03% | 59.04% | 64.71% |

| Adapter | Shared-class raw top 1 | Median 1 window | Median 8 windows | P95 8 windows | Peak RSS |
| --- | ---: | ---: | ---: | ---: | ---: |
| cvnet_real | 9.07% | 0.80 ms | 4.86 ms | 5.04 ms | 334 MiB |
| cvnet_rf | 12.22% | 1.74 ms | 10.72 ms | 13.28 ms | 366 MiB |
| spectrumfm | 27.59% | 37.69 ms | 235.37 ms | 250.90 ms | 813 MiB |

**No model earned a production default.** SpectrumFM led on the five exact
shared classes (BPSK, QPSK, 8PSK, 16QAM and 64QAM) but 33 of its 42 correct
operational predictions were 64QAM. It rejected 1,042 of 1,188 unsupported
cases. Each CVNet rejected 639 of 648. All three rejected every pure noise,
chirp and OFDM example, yet plausible unfamiliar modulations still caused
false positives. The score threshold alone produced the same operational
decisions as the combined policy at these settings. The other gates offer
no measured incremental protection here. Expected calibration error on
known operational inputs ranged from 0.185 to 0.286.

Use the fast RealCNN for checking integration and SpectrumFM as a research
baseline for shared classes. Test blind symbol-rate and carrier-offset
estimation on independent known-source signals before enabling routine labels.
The CPU run measures synthetic inputs and includes normal desktop scheduling
variability. Smoke and quick are development checks. No receiver or connected
chat-client acceptance follows from the benchmark.

Local stdio MCP simulation also exercised each adapter through the release
Rust detector, channel filter, private worker and SQLite. Each half-second
simulation returned three UNKNOWN estimates without changing the detector
label. The controlled live check remains open. SURF's fixed collector
currently supports HackRF and simulation. RTL-SDR and M5 were not tested.

### Overlap sensitivity

Scoring v2 preserves all v1 inputs, scores, thresholds and exact comparisons.
The report adds two diagnostics. **Family accuracy** counts the broader family
among accepted predictions, even if the model got the variant wrong. For
example, predicting 64QAM for 16QAM earns family credit. RealCNN matched
56/67 families, ComplexCNN 1/18 and SpectrumFM 138/262. A family match alone
cannot establish a specific modulation.

**Waveform overlap** asks how the result changes if related labels count
when an exact output is unavailable. The v1 simulator uses the same bipolar
levels and pulse shaping for 4ASK and 4PAM, and the same carrier-bearing
signal for AM-DSB-WC and AM-DSB. Its MSK has the same modulation index of
0.5 as the [RadioML 10A CPFSK generator](https://github.com/radioML/dataset/blob/master/transmitters.py#L74-L106).
These labels remain distinct in production.

SpectrumFM accepted 116 inputs with exact coverage and 146 without. Under
the alternative rule, 30 MSK → CPFSK and 9 4ASK → 4PAM decisions gain credit.
No AM-DSB-WC input received AM-DSB. Accepted accuracy becomes **81/262
(30.92%)**. All 324 examples of the three overlapping classes are now
considered supported, removing 248 previously credited rejections. Overall
accuracy is 875/1,836 (47.66%) versus 864/1,836 (47.06%) for always returning
unknown. The small advantage depends on label definitions. Neither score
by itself justifies deployment.

### Paired alignment checks

Run the [diagnostic](../tools/amc/check_alignment.py) after downloading the three
models. It uses the injected simulation parameters. Normal benchmarks and
production inference do not receive those answers.

```sh
OMP_NUM_THREADS=1 uv run --frozen --group amc python tools/amc/check_alignment.py
```

The [measured counts](assets/amc-m1/alignment.csv) include a controlled
SpectrumFM test on 60 single windows with root-raised-cosine pulse shaping
(0.35 roll-off), 20 dB AWGN and 12 examples per shared class. At eight
samples per symbol, 59/60 top predictions were correct. At six, 14/60
were correct. Resampling those same six-sample inputs to eight restored
60/60. A separate offset of 0.004 cycles per sample reduced the result to
36/60. Removing the known offset gave 60/60.

The second check reused the **same 60 impaired full-profile inputs** at
20 dB on the five shared classes. Both corrections together use the known
frequency shift and nominal samples per symbol. Clock error, noise, fading,
phase, burst edges, pulse shape and IQ imbalance remain. Resampling can also
change window positions and the number of full windows.

| Adapter | Raw correct before | Raw correct after | Exact / accepted before | Exact / accepted after |
| --- | ---: | ---: | ---: | ---: |
| RealCNN | 3/60 | 17/60 | 0/0 | 2/2 |
| ComplexCNN | 8/60 | 21/60 | 1/1 | 10/10 |
| SpectrumFM | 14/60 | 45/60 | 6/18 | 31/34 |

These are diagnostic counts. Zero accepted means accuracy is undefined.
The deployed receiver lacks prior knowledge of the symbol rate and residual
carrier offset. This experiment does not measure a blind estimator.

### Original-distribution checks

The [RadioML diagnostic](../tools/amc/check_radioml.py) uses each model's
native single window, published numeric test split and default rejection
rules. The [measured results](assets/amc-m1/radioml.csv) are spot checks on
the M1. They exercise the label order, tensor layout and scoring. They are
separate from the independent synthetic benchmark and from live RF.

| Model | SNR | Raw correct / tested | Exact / accepted |
| --- | ---: | ---: | ---: |
| RealCNN | 20 dB | 326/382 | 215/216 |
| ComplexCNN | 20 dB | 296/382 | 151/151 |
| SpectrumFM | 18 dB | 331/352 | 274/277 |
| SpectrumFM | 0 dB | 325/352 | 263/264 |
| SpectrumFM | −10 dB | 92/352 | 4/7 |

* For [RadioML 2016.10A](https://zenodo.org/records/18397070), the diagnostic
  reads literal numeric blocks from the pinned optimized archive with
  `pickletools` without executing the pickle. It reconstructs the
  [downstream split](https://github.com/ChunyuLiu188/SpectrumFM/blob/07047e4d21096263e1fe1f3bed8283d1005aa1e8/finetune_data.py)
  using split seed 0, independent of training seed 42, and takes the first
  32 test windows per class and selected SNR. Pretraining overlap is unknown.
* For [RadioML 2018.01A](https://huggingface.co/datasets/Katherinezml/RML2018.01A/tree/61b7380d05fb9174aaa430115d35af3b1b429ccb),
  HTTPS byte ranges read about 49 MiB of the 21 GB HDF5. The diagnostic
  reconstructs the [seed 42 split](https://github.com/sohelimi/CVNet-RF/blob/b21a7420e357e914657db346e3e1d57a2dfbd0bb/utils/dataset.py)
  and uses up to 16 test rows among the first 256 in each 20 dB class.
  Numeric targets and SNR are checked against the file. Selection within
  that prefix and the small sample size limit generalization.

Both checks assume the mirrors preserve the original row order.
[DeepSig](https://www.deepsig.ai/datasets/) reports dataset errata and
lists [CC BY-NC-SA 4.0](https://creativecommons.org/licenses/by-nc-sa/4.0/).
The command accepts the local Zenodo archive and optionally requests
2018 ranges. Either option can run separately. No dataset is bundled.

```sh
OMP_NUM_THREADS=1 uv run --frozen --group amc python tools/amc/check_radioml.py \
  --archive-2016 /path/to/RML2016.10a.tar.bz2 --sample-2018
```
