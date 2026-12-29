# Pretrained modulation classifiers and evaluation data

This review distinguishes a trained classifier from an architecture, a
pretraining checkpoint and a published score. The model registry and local
benchmark runs establish what SURF can actually run. Candidate sizes below
are artifact bytes from the publishers' file metadata. Parameter counts for
excluded models come from architecture definitions, tensor metadata or the
paper. None of these imply measured RAM or Apple Silicon performance.

## Locally verified checkpoints

The [CPU comparison](amc.md) uses three distinct trained networks from two
projects. SURF loads pinned tensors with restricted deserialization. The
adapters implement only the operations used at inference. There is no
remote code loader, training job or foundation-model reconstruction task.

On the M1, four independently generated inputs (BPSK, OOK, noise, 16QAM)
were evaluated against the corresponding upstream network definitions in
evaluation mode. Across all twelve predictions the winning index agreed.
The largest absolute differences in softmax probability were 2.98e-7 for
RealCNN, 5.96e-8 for ComplexCNN and 4.47e-7 for SpectrumFM. These checks
test numerical equivalence. They cannot establish that the publisher's
labels, data or reported scores transfer to SURF.

## CVNet-RF

[Sohel Imi's release](https://huggingface.co/sohelimi/cvnet-rf/tree/df32f6cd9bb033835465928307610bba1c376708)
includes two trained classifiers. Both ran locally on CPU without training.
The card declares MIT and reports MPS training. The weights contain extra
training state, which accounts for much of the file size.

| Adapter | File | Inference parameters | Bytes |
| --- | --- | ---: | ---: |
| `cvnet_real` | real_best.pt, epoch 100 | 934,040 | 11,284,171 |
| `cvnet_rf` | complex_best.pt, epoch 85 | 379,096 | 4,613,213 |

Both expect float32 `[batch, 2, 1024]` on RadioML 2018.01A. Use per-window,
per-channel centering and sample standard deviation from the
[validation transform](https://github.com/sohelimi/CVNet-RF/blob/b21a7420e357e914657db346e3e1d57a2dfbd0bb/utils/transforms.py).
Neither file specifies a universal receiver sample rate or a reliable
samples-per-symbol conversion. Avoid inferring either from a center frequency.

The Hub inference script's three stages and dense heads disagree with the
actual parameter names and shapes. The repository's
[residual network](https://github.com/sohelimi/CVNet-RF/blob/b21a7420e357e914657db346e3e1d57a2dfbd0bb/models/real_cnn.py)
and [complex network](https://github.com/sohelimi/CVNet-RF/blob/b21a7420e357e914657db346e3e1d57a2dfbd0bb/models/complex_cnn.py)
match the tensors. Use the published
[config order](https://huggingface.co/sohelimi/cvnet-rf/blob/df32f6cd9bb033835465928307610bba1c376708/config.json)
for OOK, 4/8ASK, BPSK, QPSK, 8/16/32PSK, 16/32/64/128APSK,
16/32/64/128/256QAM, AM-SSB-WC/SC, AM-DSB-WC/SC, FM, GMSK and OQPSK.
An upstream [dataset helper](https://github.com/sohelimi/CVNet-RF/blob/b21a7420e357e914657db346e3e1d57a2dfbd0bb/utils/dataset.py)
has a conflicting display list, but training reads numeric HDF5 targets
directly. An [original-distribution check](amc.md#original-distribution-checks)
verified 326 of 382 numeric targets with RealCNN and 296 with ComplexCNN.
This tests index consistency. The auxiliary `classes.txt` file and display
helper disagree with the Hub names. Neither is used to assign numeric targets.

## SignalIQ

The [MIT model card and files](https://huggingface.co/alirezaaminzadeh/radio-modulation-classifier/tree/839f80a8de05d5f3506aa326a8c870bf77be180e)
include a 970,413-byte state dictionary with 239,243 learned parameters.
The CLDNN expects `[batch, 2, 1024]` with 11 outputs in the order
AM-DSB, AM-SSB, WBFM, QPSK, QAM16, QAM64, 8PSK, BPSK, CPFSK, GFSK, PAM4.
The card references RadioML 2018.01A and a synthetic fallback. The actual
corpus, oversampling, sample rate and normalization for these weights
are unverified. The linked [Space](https://huggingface.co/spaces/alirezaaminzadeh/radio-modulation-classifier/tree/main)
contained an unrelated application. The [earlier graph](https://huggingface.co/alirezaaminzadeh/radio-modulation-classifier/blob/c264b941e689863f9db9918006e289d227f1c322/model.py)
is a different residual CNN. A trained head exists and its tensors load on
Apple CPU, but activation, pooling and bidirectional LSTM reduction cannot
be recovered reliably from shapes alone. Excluded pending a matching
forward definition and reference predictions.

## SpectrumFM v2

[The v2 release](https://github.com/ChunyuLiu188/SpectrumFM/tree/07047e4d21096263e1fe1f3bed8283d1005aa1e8)
includes **both** the pretrained transformer and task-specific weights.
Pretraining used mixed radio IQ. The full corpus manifest and its overlap
with downstream data are unclear. The RadioML 2016.10A seed 42 adapter has
the 11 labels listed [below](#evaluation-data). The 10B adapter has a
different head. No further training is needed for either released task.
The base reconstruction model alone cannot classify a signal.

| Component | File | Parameters | Bytes |
| --- | --- | ---: | ---: |
| Pretraining | `ckpts/best.pt` | 50,516,994 | 101,067,540 |
| 10A LoRA and classifier | `runs/finetune/rml2016a/seed42/best.pt` | 2,103,819 | 8,450,073 |

Counts include the original mask tokens and reconstruction head. Dropping
those and merging the LoRA updates into the base projections leaves
50,521,611 parameters for 10A inference.
The [classification path](https://github.com/ChunyuLiu188/SpectrumFM/blob/07047e4d21096263e1fe1f3bed8283d1005aa1e8/finetune.py)
takes float32 `[batch, 128, 2]` in I,Q order. The
[normalization code](https://github.com/ChunyuLiu188/SpectrumFM/blob/07047e4d21096263e1fe1f3bed8283d1005aa1e8/dataset.py)
divides by the RMS over **all 256 real values**, flooring mean square at
1e-8. Using mean complex power as in the README would change scale by √2.
The 10A generator uses a nominal 200 kS/s channel and eight samples per
digital symbol. The classifier sees no absolute sample rate. A bandwidth
estimate does not uniquely determine symbol timing.

The [repository license](https://github.com/ChunyuLiu188/SpectrumFM/blob/07047e4d21096263e1fe1f3bed8283d1005aa1e8/LICENSE)
is Apache-2.0. No separate grant for the checkpoint or underlying training
corpus was identified. Keep weights outside the distribution. The upstream
[evaluation script](https://github.com/ChunyuLiu188/SpectrumFM/blob/07047e4d21096263e1fe1f3bed8283d1005aa1e8/eval_finetune.py)
has a CPU path but explicitly enables unrestricted object loading. Use
pinned, integrity-checked tensors and local inference code instead.

## TorchSig XCiT and EfficientNet

The current [TorchSig Models project](https://github.com/TorchDSP/torchsig-models)
shows how to [load an existing Lightning checkpoint](https://github.com/TorchDSP/torchsig-models/blob/main/torchsig_models/models/iq_models/xcit/xcit1d_inference.py).
Its [EfficientNet implementation](https://github.com/TorchDSP/torchsig-models/blob/main/torchsig_models/models/iq_models/efficientnet/efficientnet1d.py)
has pretrained downloads disabled. Instantiating these classes does not
recover the older trained models.

The **legacy** v0.4.0 release provides working Google Drive links. The links
returned the named files, and the archive headers and tensor metadata were
inspected by byte range without executing the pickle. The counts exclude
batch statistics and include stored classifier layers.

| Sig53 model | Source | Weight file | Parameters | Bytes |
| --- | --- | --- | ---: | ---: |
| XCiT Nano | [Architecture](https://github.com/TorchDSP/torchsig/blob/v0.4.0/torchsig/models/iq_models/xcit/xcit.py) | [xcit_nano.pt](https://drive.google.com/file/d/1c347oGdOd2vQD3vzTqKIv1rxXKfW1Ak6/view) | 2,858,394 | 11,577,293 |
| EfficientNet B0 | [Architecture](https://github.com/TorchDSP/torchsig/blob/v0.4.0/torchsig/models/iq_models/efficientnet/efficientnet.py) | [efficientnet_b0.pt](https://drive.google.com/file/d/1ZQIBRZJiwwjeP4rB7HxxFzFro7RbxihG/view) | 3,953,313 | 16,113,423 |

Both are trained for the original 53-class Sig53 task. The
[generator and label order](https://github.com/TorchDSP/torchsig/blob/v0.4.0/torchsig/datasets/modulations.py)
cover OOK, 4–64 ASK and PAM, BPSK through 64PSK, QAM variants including
cross constellations, 2/4/8/16-level FSK, GFSK, MSK and GMSK, and 12
OFDM subcarrier counts. The [dataset configuration](https://github.com/TorchDSP/torchsig/blob/v0.4.0/torchsig/datasets/conf.py)
uses 4,096 complex samples. Expected input is `[batch, 2, 4096]` with
per-example peak magnitude normalization. The digital generator requests
two samples per symbol, with optional 0.75–1.5 resampling in the impaired
pipeline. Frequencies are relative to sample rate. The files do not
establish a fixed receiver rate or the exact impairment mix.

No retraining should be needed with the original graph. Both depend on
version-specific conversions from `timm`. XCiT also casts positional
encodings to half precision and squeezes output dimensions. Their old
unrestricted deserialization paths and current model definitions are
unsuitable as drop-in loaders. Verify graph parity, batch shape and CPU
latency on macOS before adding either. [TorchSig](https://github.com/TorchDSP/torchsig/blob/v0.4.0/LICENSE.md)
uses MIT at the root, with Apache-2.0 terms under
[XCiT](https://github.com/TorchDSP/torchsig/blob/v0.4.0/torchsig/models/iq_models/xcit/LICENSE.md)
and [EfficientNet](https://github.com/TorchDSP/torchsig/blob/v0.4.0/torchsig/models/iq_models/efficientnet/LICENSE.md).
Separate redistribution terms for the externally hosted weights were not
verified.

## IQFM

[Mashaal and Abou-Zeid, sections IV–V](https://arxiv.org/html/2506.06718v2)
describe a roughly 341k-parameter ShuffleNetV2 0.5× encoder pretrained on
four-channel over-the-air USRP data at 1 and 10 MS/s. Examples are
`[4, 2, 256]` scaled to unit maximum. The seven testbed labels are BPSK,
QPSK, PAM4, 16QAM, 64QAM, sine and continuous wave. Separate single-channel
RadioML 10A results use adaptation and an 11-class head. The paper's
multi-antenna result does not transfer directly to one receiver. No
author-published classifier weights, checkpoint size, weight license,
fixed oversampling factor or Apple Silicon validation were verified.
The article's CC BY license concerns the paper. Reproducing its trained
encoder and downstream adaptation is outside this comparison.

## Additional candidates

| Candidate | Evidence and input contract | Decision |
| --- | --- | --- |
| [tandrewu1 5G classifier](https://huggingface.co/tandrewu1/5G-Signal-Modulation-Classifier/tree/76cf614c4d67aeae7120cf3a2fe7325949f5da55) | 1,093,835 FP32 parameters, 4,375,948-byte safetensors. The [demo](https://huggingface.co/spaces/tandrewu1/5G-Signal-Modulation-Classifier/blob/d5e5a201ac6ca5e368ac6ad9aa0d9a355850753a/app.py) takes two rows of 128 floats directly and returns the 11 RadioML-style labels. | CPU-compatible CNN in principle, no training required. CC BY-NC-SA 4.0. The card omits training corpus, split, rate, oversampling and training normalization. The labels alone cannot identify the training set. |
| [Imperial IPC](https://github.com/ITU-AI-ML-in-5G-Challenge/PS-007-ML5G-Hardware-Efficient-Modulation-Classification_Imperial_IPC/tree/bf46c6dc3bf3c74ba73e1d6d59bf44ea4fedd9a8) | RadioML 2018.01A, 24 classes. The loader transposes native frames to `[batch, 2, 1024]` with no additional scaling. No fixed sample rate or oversampling contract specified. The [inference architecture](https://github.com/ITU-AI-ML-in-5G-Challenge/PS-007-ML5G-Hardware-Efficient-Modulation-Classification_Imperial_IPC/blob/bf46c6dc3bf3c74ba73e1d6d59bf44ea4fedd9a8/models.py) has 132,952 dense weights and biases including batch normalization, before sparsity and excluding quantizer state. | [MIT project](https://github.com/ITU-AI-ML-in-5G-Challenge/PS-007-ML5G-Hardware-Efficient-Modulation-Classification_Imperial_IPC/blob/bf46c6dc3bf3c74ba73e1d6d59bf44ea4fedd9a8/LICENSE). Trained pruned weights (1,135,932 bytes). The 21,572,676-byte Brevitas and 21,668,209-byte FINN ONNX exports contain custom Quant operators. These require conversion or extra operator support before stock CPU ONNX Runtime use on macOS. |
| [Radio Modulation Validator](https://github.com/Supermagnum/radio-modulation-validator/tree/05338d6e33ce04d609234783aa9e9bfce5706899) | GPL-3.0 repository. Two trained FP32 CPU ONNX classifiers. Six families (677,062 parameters, 2,701,963 bytes) or [50 order labels](https://github.com/Supermagnum/radio-modulation-validator/blob/05338d6e33ce04d609234783aa9e9bfce5706899/models/order_classifier.meta.json) (682,738 parameters, 2,724,671 bytes). Counts are for the unfused network. Unit complex power per `[2, 1024]` window, nominal 48 kS/s. RadioML 10A examples upsampled 8×, other sources include synthetic, HISARMOD and CSPB options. Exact training mix and common oversampling factor unverified. | No additional training needed to run. Excluded because the two heads mix coarse families, duplicate QAM spellings and protocol names. Accepting those labels directly would overstate the modulation evidence. No Mac test or separate weight grant verified. |

## Evaluation data

* **RadioML 2016.10A.** The [generator](https://github.com/radioML/dataset/blob/master/generate_RML2016.10a.py)
  and [modulators](https://github.com/radioML/dataset/blob/master/transmitters.py)
  produce 220,000 examples of 128 complex samples, −20 to +18 dB at
  2 dB intervals. Digital signals use eight samples per symbol. The channel
  model uses 200 kS/s. Each window is divided by the sum of its complex
  magnitudes. Labels in the SpectrumFM 10A checkpoint are 8PSK, AM-DSB,
  AM-SSB, BPSK, CPFSK, GFSK, PAM4, QAM16, QAM64, QPSK and WBFM.
  The original download uses Python pickle. Do not load untrusted pickles.
* **RadioML 2018.01A.** The [24-class benchmark](https://arxiv.org/pdf/1712.04578)
  includes OOK, ASK, PSK, APSK, QAM, four AM variants, FM, GMSK and OQPSK.
  Use indexed HDF5 reads on `X`, `Y` and `Z`, stratified by label and SNR.
  Avoid allocating the multi-million-row array or sampling an ordered prefix.
  [DeepSig](https://www.deepsig.ai/datasets/) flags errata and lists both
  releases under [CC BY-NC-SA 4.0](https://creativecommons.org/licenses/by-nc-sa/4.0/).
* **Sig53 and TorchSig.** The original impaired training configuration
  alone has 5.3 million examples. For a second simulator use a pinned
  [TorchSig iterable dataset](https://github.com/TorchDSP/torchsig#generating-datasets-with-python)
  with one signal, explicit class order, impairment settings and worker seeds.
  Consume examples incrementally. Avoid the full disk generator and extra
  PyTorch/OpenCV requirements in the basic benchmark. An independently
  seeded Sig53 run is still in-distribution for the legacy TorchSig models.
* **OTA-ModSet.** The [indoor USRP dataset](https://github.com/penguin8867/OTA-ModSet)
  has 12 classes including 2FSK, OOK, GMSK, OFDM and LoRa, at 1 MS/s.
  The [CC BY 4.0 archive](https://zenodo.org/records/19244451) includes a
  4.22 GB HDF5 file. For bounded evaluation sample from `test_data`,
  `test_labels` and `test_snrs` only. The 128 I values precede 128 Q values.
  Do not join unrelated examples to fit a longer model. This is a useful
  independent receiver check with a different radio and environment.

The [adapter audit](amc.md#original-distribution-checks) sampled both
RadioML releases separately from the synthetic comparison. Keep source, version,
split, sample IDs and generation seed with any evaluation. Use the original
held-out indices when known. Mark overlap as unresolved when training
membership is unclear. Tuning a threshold and reporting test performance
on the same examples would bias the comparison. Reserve separate captures
or simulator seeds for validation. The same applies to windows from a
single burst, which should stay in one split.

No third-party weights or datasets are bundled. For redistribution, check
each artifact separately, preserve [MIT](https://opensource.org/license/mit)
copyright and permission notices and follow the
[Apache-2.0 notice and modification rules](https://www.apache.org/licenses/LICENSE-2.0#redistribution).
Third-party training data may have separate terms.

## Apple Silicon backends

CPU is the reference. If model time dominates, first try the same PyTorch
graph on [MPS](https://developer.apple.com/metal/pytorch/) and
[synchronize the GPU](https://docs.pytorch.org/docs/main/generated/torch.mps.synchronize.html)
before and after timing. For a smaller native runtime,
[export ONNX](https://docs.pytorch.org/docs/main/onnx.html) using synthetic
inputs, check CPU parity, then test the
[Core ML execution provider](https://onnxruntime.ai/docs/execution-providers/CoreML-ExecutionProvider.html)
with fixed window and batch shapes. Include compilation time, CPU fallback
and data transfers in the comparison. Check score and abstention agreement
on identical cases before switching. No accelerator speedup was measured.
