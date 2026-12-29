# Opt-in local modulation inference

The requested automatic modulation classifier (AMC) needs ordered, complex
channel samples. An FFT peak, a retained track and the inspector's lossy
histograms cannot supply them. The user requested replaceable pretrained
models, CPU benchmarks and no recording of live samples. This decision adds
one bounded exception to Rust-only sample processing for that purpose.

## Ownership

Rust retains exclusive control of reception, timestamps, detection and channel
isolation. For an enabled finite fixed observation, one local inference
process can consume selected channel windows through an anonymous pipe.
It runs the same selected adapter as the offline benchmark. Sharing this
implementation avoids two model loaders, resamplers and sets of thresholds.
A native runtime would remove the pipe but require independent implementation
and validation of all those steps, including support for each model format.

The collector launches the worker with its own isolated Python interpreter
and a fixed module name. It passes only the pipe's write end to the receiver.
The worker has no radio lease and receives no receiver command or arbitrary
code from the model. The controller, analysis service, MCP and LLM receive
metadata only. No live IQ is written to files, caches, logs, reports or
benchmark inputs. This does not extend the local fixture exception.

## Scheduling and evidence

The tracker selects up to four distinct confirmed narrow tracks on a single
tuning. The configurable minimum interval uses sample time. A selected window
contains contiguous detections only. No repeated per-FFT inference occurs.
After RX stops, Rust reuses the inspection channelizer for translation,
anti-alias filtering and decimation. A deadline bounds private pipe writes.
Cancellation and unhealthy captures suppress inference. The worker reads a
bounded batch and loads one model locally. It never downloads weights. Errors
and timeouts must leave RF observations and receiver health intact.

Only bounded, validated scores and window metadata may accompany a matching
ended observation. Original observations and watch triggers remain unchanged.
Neither the strongest FFT bin nor an isolated channel establishes a single
emitter. The estimate is provisional, with model-specific uncalibrated scores.
Missing results say nothing about the modulation. Long-running continuous
monitoring, sweep dwells, retrospective IQ access and additional receiver
owners are outside this decision.
