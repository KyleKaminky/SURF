"""Reviewed, inference-only tensor operations for pinned checkpoints.

See docs/amc-research.md for the source revisions. No Hub code, TorchScript,
custom pickle globals, optimizer state or external trainer is executed.
"""

from __future__ import annotations

import io
from abc import abstractmethod
from typing import Any

from .base import Array, WindowClassifier, reduce_rate
from .weights import Artifact

CV_REV = "df32f6cd9bb033835465928307610bba1c376708"
CV_URL = f"https://huggingface.co/sohelimi/cvnet-rf/resolve/{CV_REV}/"


class TorchClassifier(WindowClassifier):
    weights: dict[str, Any] | None = None

    def load(self) -> None:
        if self.weights is None:
            # Read the same bytes we verify. Cache replacement cannot change the loaded file.
            data = [artifact.read() for artifact in self.artifacts]
            import torch

            checkpoints = [
                torch.load(io.BytesIO(b), weights_only=True, map_location="cpu") for b in data
            ]
            weights = self.prepare(*checkpoints)
            self.parameters = sum(
                t.numel()
                for name, t in weights.items()
                if "running_" not in name and "num_batches_tracked" not in name
            )
            self.weights = weights

    @abstractmethod
    def prepare(self, *checkpoints: dict[str, Any]) -> dict[str, Any]: ...

    @abstractmethod
    def forward(self, x: Any, w: dict[str, Any]) -> Any: ...

    def probabilities(self, batch: Array) -> Array:
        import numpy as np
        import torch

        assert self.weights is not None
        with torch.inference_mode():
            outputs = self.forward(torch.from_numpy(batch), self.weights)
            return np.asarray(outputs.softmax(dim=-1).numpy())

    def unload(self) -> None:
        self.weights = None


class CVNet(TorchClassifier):
    labels = tuple(
        (
            "OOK 4ASK 8ASK BPSK QPSK 8PSK 16PSK 32PSK 16APSK 32APSK 64APSK "
            "128APSK 16QAM 32QAM 64QAM 128QAM 256QAM AM-SSB-WC AM-SSB-SC "
            "AM-DSB-WC AM-DSB-SC FM GMSK OQPSK"
        ).split()
    )
    window_size = 1024
    threshold = 0.8

    def prepare(self, *checkpoints: dict[str, Any]) -> dict[str, Any]:
        return dict(checkpoints[0]["model_state"])

    def resample(self, iq: Array, rate: float, bandwidth: float | None) -> Array:
        # RadioML has no universal sample rate. Only reduce excessive oversampling
        # if the caller knows the *occupied* width, never infer it from filter width.
        return reduce_rate(iq, rate, 6 * bandwidth) if bandwidth else iq

    def format_windows(self, windows: Array) -> Array:
        import numpy as np

        x = np.stack((windows.real, windows.imag), axis=1)
        return np.asarray(
            (x - x.mean(axis=2, keepdims=True)) / x.std(axis=2, ddof=1, keepdims=True).clip(1e-8),
            dtype=np.float32,
        )


class RealCNN(CVNet):
    version = CV_REV[:12] + "-real-e100"
    artifacts = (
        Artifact(
            CV_URL + "real_best.pt",
            11284171,
            "8a6861dec969d01bcf0198ef2e0fc52c0938c6dacf613ca8b1078eba449ff53c",
        ),
    )

    def forward(self, x: Any, w: dict[str, Any]) -> Any:
        import torch.nn.functional as f

        def layer(value: Any, conv: str, norm: str, stride: int = 1) -> Any:
            kernel = w[conv + ".weight"]
            out = f.conv1d(value, kernel, stride=stride, padding=kernel.shape[-1] // 2)
            return f.batch_norm(
                out,
                w[norm + ".running_mean"],
                w[norm + ".running_var"],
                w[norm + ".weight"],
                w[norm + ".bias"],
            )

        x = layer(x, "stem.0", "stem.1", 2).relu()
        for index in range(1, 5):
            prefix = f"block{index}."
            stride = 1 if index == 1 else 2
            skip = (
                x if stride == 1 else layer(x, prefix + "shortcut.0", prefix + "shortcut.1", stride)
            )
            h = layer(x, prefix + "conv1", prefix + "bn1", stride).relu()
            x = (skip + layer(h, prefix + "conv2", prefix + "bn2")).relu()
        hidden = f.linear(x.mean(dim=-1), w["fc1.weight"], w["fc1.bias"]).relu()
        return f.linear(hidden, w["fc2.weight"], w["fc2.bias"])


class ComplexCNN(CVNet):
    version = CV_REV[:12] + "-complex-e85"
    artifacts = (
        Artifact(
            CV_URL + "complex_best.pt",
            4613213,
            "30447995f7fc2931fc24cea415a78301bab1353bdb33dd017a73279a1c582aa1",
        ),
    )

    @staticmethod
    def _block(real: Any, imag: Any, w: dict[str, Any], prefix: str) -> tuple[Any, Any]:
        import torch.nn.functional as f

        def channel(key: str) -> Any:
            return w[prefix + key][None, :, None]

        def conv(x: Any, part: str) -> Any:
            return f.conv1d(x, w[prefix + "conv.weight_" + part], padding=3)

        # Complex convolution, followed by the stored 2x2 covariance whitening.
        a = (
            conv(real, "r")
            - conv(imag, "i")
            + channel("conv.bias_r")
            - channel("bn.running_mean_r")
        )
        b = (
            conv(real, "i")
            + conv(imag, "r")
            + channel("conv.bias_i")
            - channel("bn.running_mean_i")
        )
        rr, ii, ri = (channel("bn.running_V" + part) for part in ("rr", "ii", "ri"))
        s = (rr * ii - ri**2).clamp_min(1e-5).sqrt()
        scale = (s * (rr + ii + 2 * s + 1e-5).sqrt() + 1e-5).reciprocal()
        u = ((ii + s) * scale) * a - (ri * scale) * b
        v = ((rr + s) * scale) * b - (ri * scale) * a
        r = channel("bn.gamma_rr") * u + channel("bn.gamma_ri") * v + channel("bn.beta_r")
        i = channel("bn.gamma_ri") * u + channel("bn.gamma_ii") * v + channel("bn.beta_i")
        # modReLU and max pooling must retain the phase of the stronger sample.
        mag = (r**2 + i**2 + 1e-8).sqrt()
        gain = (mag + channel("act.bias")).relu() / mag
        r, i = r * gain, i * gain
        _, indices = f.max_pool1d((r**2 + i**2 + 1e-8).sqrt(), 2, return_indices=True)
        return r.gather(2, indices), i.gather(2, indices)

    def forward(self, x: Any, w: dict[str, Any]) -> Any:
        import torch.nn.functional as f

        r, i = x.chunk(2, dim=1)
        for n in range(1, 5):
            r, i = self._block(r, i, w, f"block{n}.")
        return f.linear((r**2 + i**2 + 1e-8).sqrt().mean(dim=2), w["fc.weight"], w["fc.bias"])


SPECTRUM_REV = "07047e4d21096263e1fe1f3bed8283d1005aa1e8"
SPECTRUM_URL = f"https://raw.githubusercontent.com/ChunyuLiu188/SpectrumFM/{SPECTRUM_REV}/"


class SpectrumFM(TorchClassifier):
    version = SPECTRUM_REV[:12] + "-rml2016a-42"
    labels = tuple("8PSK AM-DSB AM-SSB BPSK CPFSK GFSK PAM4 QAM16 QAM64 QPSK WBFM".split())
    window_size = 128
    threshold = 0.85
    artifacts = (
        Artifact(
            SPECTRUM_URL + "ckpts/best.pt",
            101067540,
            "89fcd2e8b0309b9abac10f1d70867f3e49e2d5316f6a9fb588abeb5dda844057",
        ),
        Artifact(
            SPECTRUM_URL + "runs/finetune/rml2016a/seed42/best.pt",
            8450073,
            "c9efb71de9c0f1928d3cfd8b07d7b88178103cb929d1f490fda68383bb954532",
        ),
    )

    def prepare(self, *checkpoints: dict[str, Any]) -> dict[str, Any]:
        base, adapter = checkpoints
        if tuple(adapter["class_names"]) != self.labels:
            raise ValueError("unexpected SpectrumFM head")
        # Fold the rank-16 update into the frozen float32 encoder once.
        w = {
            k: v.float()
            for k, v in base["model"].items()
            if not k.startswith(("mask_token", "head."))
        }
        state = adapter["state"]
        for layer in range(16):
            for projection in ("qkv", "out_proj", "ff.0", "ff.3"):
                key = f"layers.{layer}.{projection}"
                a, b = (state[f"backbone.{key}.lora_{part}"] for part in ("A", "B"))
                w[key + ".weight"] += (b @ a) * (32 / 16)
        w.update({k: v for k, v in state.items() if k.startswith("head.")})
        return w

    def resample(self, iq: Array, rate: float, bandwidth: float | None) -> Array:
        return reduce_rate(iq, rate, 6 * bandwidth) if bandwidth else iq

    def format_windows(self, windows: Array) -> Array:
        import numpy as np

        x = np.stack([windows.real, windows.imag], axis=-1)
        # Released training function computes RMS over all 256 scalar values.
        return np.asarray(
            x / np.sqrt(np.mean(x * x, axis=(1, 2), keepdims=True).clip(1e-8)), dtype=np.float32
        )

    def forward(self, x: Any, w: dict[str, Any]) -> Any:
        import torch
        import torch.nn.functional as f

        def linear(x: Any, key: str) -> Any:
            return f.linear(x, w[key + ".weight"], w[key + ".bias"])

        def norm(x: Any, key: str) -> Any:
            return f.layer_norm(x, (512,), w[key + ".weight"], w[key + ".bias"])

        tokens = linear(x[:, :, :1], "i_proj") + linear(x[:, :, 1:], "q_proj") + w["pos_embed"]
        memory = w["memory"].expand(len(x), -1, -1)
        h = torch.cat((memory, tokens, memory), dim=1)
        for layer in range(16):
            key = f"layers.{layer}."
            qkv = linear(norm(h, key + "norm1"), key + "qkv")
            q, k, v = qkv.view(len(x), 160, 3, 8, 64).permute(2, 0, 3, 1, 4).unbind()
            attention = f.scaled_dot_product_attention(q, k, v)
            h = h + linear(attention.transpose(1, 2).reshape_as(h), key + "out_proj")
            ff = linear(norm(h, key + "norm2"), key + "ff.0")
            h = h + linear(f.gelu(ff), key + "ff.3")
        pooled = norm(h, "norm")[:, 16:-16].mean(dim=1)
        return linear(norm(pooled, "head.0"), "head.2")
