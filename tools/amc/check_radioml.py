"""Check the released classifiers on small original-distribution test subsets.

See docs/amc.md for sources, licenses, selection and limitations. No pickle is
executed. The only network requests are 2018 byte ranges with --sample-2018.
"""

import argparse
import csv
import hashlib
import io
import pickletools
import sys
import tarfile
from pathlib import Path
from urllib.request import Request, urlopen

import numpy as np
from surf_analysis.amc import Config, create_classifier
from surf_analysis.amc.models import RealCNN, SpectrumFM
from surf_analysis.amc.taxonomy import normalize

ARCHIVE_HASH = "3ee821ca602ce84c48cd14a002fcbfdb38c69309aa5edac61425cdc08fe30d0f"
RANGES_HASH = "22e3585653067614c8f2ac26bd961def918a367fd1246b02d8ec7fb567b8cdb8"
GOLD = (
    "https://huggingface.co/datasets/Katherinezml/RML2018.01A/resolve/"
    "61b7380d05fb9174aaa430115d35af3b1b429ccb/2018.01.OSC.0001_1024x2M.h5/"
    "2018.01/GOLD_XYZ_OSC.0001_1024.hdf5"
)


def radio16(path):
    # Only this exact protocol-4 mirror has the expected literal array layout.
    with path.open("rb") as f:
        archive = f.read(212669460)
    if hashlib.sha256(archive).hexdigest() != ARCHIVE_HASH:
        raise ValueError("expected the unmodified Zenodo 18397070 archive")
    rng = np.random.default_rng(0)
    indices = {
        (name, snr): rng.permutation(1000)[800:832]
        for name in sorted(SpectrumFM.labels)
        for snr in range(-20, 20, 2)
    }
    rows, memo = {}, {}
    last = cell = None
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:bz2") as t:
        for op, arg, _ in pickletools.genops(t.extractfile(t.next())):
            if op.name == "MEMOIZE":
                memo[len(memo)] = last
                continue
            if op.name in ("BINGET", "LONG_BINGET"):
                arg = memo[arg]
            if last in SpectrumFM.labels and isinstance(arg, int):
                cell = (last, arg)
            if op.name == "BINBYTES":
                if cell not in indices or cell in rows or len(arg) != 1024000:
                    raise ValueError("unexpected 2016 data cell")
                x = np.frombuffer(arg, "<f4").reshape(1000, 2, 128)[indices[cell]]
                iq = x[:, 0] + 1j * x[:, 1]
                if not np.allclose(abs(iq).sum(1), 1, atol=1e-4):
                    raise ValueError("unexpected 2016 power normalization")
                rows[cell] = iq
            last = None if isinstance(arg, bytes) else arg
    if rows.keys() != indices.keys():
        raise ValueError("incomplete 2016 data")
    return rows


def read_range(start, size):
    span = f"{start}-{start + size - 1}"
    request = Request(GOLD, headers={"Range": "bytes=" + span})
    with urlopen(request, timeout=60) as r:
        if r.status != 206 or r.headers["Content-Range"] != f"bytes {span}/21449148312":
            raise ValueError("dataset host did not return requested range")
        return r.read(size + 1)


def radio18(fetch=read_range):
    # Fixed contiguous HDF5 offsets for the pinned file, in Y, Z, X order.
    layouts = ((0x4E0000798, 192), (0x4FD400798, 8), (0x798, 8192))
    rng = np.random.default_rng(42)
    digest = hashlib.sha256()
    rows = {}
    for cls, label in enumerate(RealCNN.labels):
        for snr in range(-20, 32, 2):
            test = rng.permutation(4096)[int(0.8 * 4096) + int(0.1 * 4096) :]
            if snr != 20:
                continue
            start = cls * 106496 + 81920
            chunks = [fetch(base + start * stride, stride * 256) for base, stride in layouts]
            for chunk in chunks:
                digest.update(chunk)
            y = np.frombuffer(chunks[0], "<i8").reshape(256, 24)
            z = np.frombuffer(chunks[1], "<i8").reshape(256)
            if not ((y[:, cls] == 1).all() and (y.sum(1) == 1).all() and (z == snr).all()):
                raise ValueError("incorrect 2018 labels or SNR")
            x = np.frombuffer(chunks[2], "<f4").reshape(256, 1024, 2)
            x = x[np.sort(test[test < 256])[:16]]
            rows[label, snr] = x[:, :, 0] + 1j * x[:, :, 1]
    if digest.hexdigest() != RANGES_HASH:
        raise ValueError("2018 sample integrity check failed")
    return rows


def evaluate(name, rows, snr):
    model = create_classifier(Config(enabled=True, model=name))
    n = raw = accepted = correct = 0
    try:
        for (label, db), frames in rows.items():
            if db != snr:
                continue
            for frame in frames:
                # Preserve the native window. No occupied width or resampling.
                result = model.predict(frame, 200000 if name == "spectrumfm" else 1.0)
                if result.status not in ("classified", "unknown"):
                    raise RuntimeError(result.reason)
                n += 1
                raw += max(result.probabilities, key=result.probabilities.__getitem__) == label
                accepted += result.status == "classified"
                correct += result.modulation == normalize(label)
    finally:
        model.unload()
    return name, snr, n, raw, accepted, correct


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive-2016", type=Path)
    parser.add_argument("--sample-2018", action="store_true", help="Read ~49 MiB via HTTPS")
    args = parser.parse_args()
    if not args.archive_2016 and not args.sample_2018:
        parser.error("select --archive-2016 or --sample-2018")
    writer = csv.writer(sys.stdout, lineterminator="\n")
    writer.writerow(("model", "snr_db", "count", "raw_correct", "accepted", "accepted_correct"))
    if args.archive_2016:
        rows = radio16(args.archive_2016)
        for snr in (18, 0, -10):
            writer.writerow(evaluate("spectrumfm", rows, snr))
    if args.sample_2018:
        rows = radio18()
        for name in ("cvnet_real", "cvnet_rf"):
            writer.writerow(evaluate(name, rows, 20))


if __name__ == "__main__":
    main()
