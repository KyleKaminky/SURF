"""Separate closed-set scores, final decisions and open-set rejection."""

from __future__ import annotations

from collections import Counter
from statistics import fmean
from typing import Any

from .taxonomy import family, normalize

Record = dict[str, Any]


def summarize(
    rows: list[Record], supported: set[str], *, overlaps: dict[str, str] | None = None
) -> Record:
    if not rows:
        return {"count": 0}
    confusion: dict[str, Counter[str]] = {}
    bins: list[list[tuple[float, bool]]] = [[] for _ in range(10)]
    by_snr: dict[int, list[bool]] = {}
    predictions: Counter[str] = Counter()
    scores: list[tuple[float, bool]] = []
    known = top3 = raw = accepted = accepted_correct = correct = rejected_unknown = 0
    family_hits = overlap_cases = overlap_hits = overlap_abstentions = 0
    alternatives = {
        label: other
        for label, other in (overlaps or {}).items()
        if label not in supported and other in supported
    }
    gates: dict[str, list[bool]] = {k: [] for k in ("score", "entropy", "margin", "agreement")}
    ood: dict[str, list[bool]] = {}
    for row in rows:
        truth = row["truth"] if row["truth"] in supported else "UNKNOWN"
        prediction = row["modulation"]
        # Errors, skipped windows and damaged inputs are never successful rejections.
        if row["status"] not in ("classified", "unknown"):
            raise ValueError("cannot score incomplete inference")
        ranked = sorted(row["probabilities"].items(), key=lambda item: -item[1])
        top = [normalize(label) for label, _ in ranked[:3]]
        score = row["confidence"]
        hit = truth == top[0]
        scores.append((score, hit))
        if truth != "UNKNOWN":
            known += 1
            top3 += int(truth in top)
            raw += int(hit)
            bins[min(int(score * 10), 9)].append((score, hit))
        else:
            ood.setdefault(row["truth"], []).append(prediction == "UNKNOWN")
            rejected_unknown += int(prediction == "UNKNOWN")
        for rule in gates:
            if row["gates"][rule]:
                gates[rule].append(hit)

        confusion.setdefault(truth, Counter())[prediction] += 1
        predictions[prediction] += 1
        correct += int(prediction == truth)
        if row["snr"] is not None:
            by_snr.setdefault(row["snr"], []).append(prediction == truth)
        if prediction != "UNKNOWN":
            accepted += 1
            accepted_correct += int(prediction == truth)
            group = family(row["truth"])
            family_hits += int(group != "UNKNOWN" and group == family(prediction))
        if row["truth"] in alternatives:
            overlap_cases += 1
            overlap_hits += int(prediction == alternatives[row["truth"]])
            overlap_abstentions += int(prediction == "UNKNOWN")

    per_class: dict[str, Record] = {}
    for label, counts in sorted(confusion.items()):
        support = counts.total()
        per_class[label] = {
            "precision": counts[label] / max(1, predictions[label]),
            "recall": counts[label] / support,
            "support": support,
            "f1": 2 * counts[label] / (support + predictions[label]),
        }
    n = len(rows)
    reliability = []
    ece = 0.0
    for index, items in enumerate(bins):
        if items:
            confidence = fmean(x for x, _ in items)
            accuracy = fmean(y for _, y in items)
            reliability.append(
                {
                    "lower": index / 10,
                    "count": len(items),
                    "confidence": confidence,
                    "accuracy": accuracy,
                }
            )
            ece += len(items) * abs(confidence - accuracy) / known

    curve = []
    for i in range(100, -1, -1):
        hits = [hit for score, hit in scores if score >= i / 100]
        if hits:
            curve.append({"threshold": i / 100, "coverage": len(hits) / n, "accuracy": fmean(hits)})
    unknown = n - known
    return {
        "count": n,
        "known": known,
        "accuracy": correct / n,
        "always_unknown_accuracy": unknown / n,
        "balanced_accuracy": fmean(p["recall"] for p in per_class.values()),
        "macro_f1": fmean(p["f1"] for p in per_class.values()),
        "per_class": per_class,
        "confusion": confusion,
        "snr": [{"db": s, "accuracy": fmean(values)} for s, values in sorted(by_snr.items())],
        "coverage": accepted / n,
        "selective_accuracy": accepted_correct / accepted if accepted else None,
        "accepted_family_accuracy": family_hits / accepted if accepted else None,
        "accepted_known": accepted - (unknown - rejected_unknown),
        "accepted_unsupported": unknown - rejected_unknown,
        # Re-score the same predictions under a separate interpretation of related
        # waveforms. An abstention on a now-covered input loses its rejection credit.
        "overlap_pairs": alternatives if overlap_cases else {},
        "overlap_cases": overlap_cases,
        "overlap_hits": overlap_hits,
        "overlap_selective_accuracy": (
            (accepted_correct + overlap_hits) / accepted if accepted else None
        ),
        "overlap_accuracy": (correct + overlap_hits - overlap_abstentions) / n,
        "overlap_always_unknown_accuracy": (unknown - overlap_cases) / n,
        "correct_classifications": accepted_correct,
        "wrong_classifications": accepted - accepted_correct,
        "unknown_recall": rejected_unknown / unknown if unknown else None,
        "false_accept_rate": (unknown - rejected_unknown) / unknown if unknown else None,
        "rejection_by_source": {k: fmean(v) for k, v in ood.items()},
        "raw_accuracy": raw / known if known else None,
        "top3": top3 / known if known else None,
        "ece": ece if known else None,
        "reliability": reliability,
        "curve": curve,
        "single_gate": {
            k: {"coverage": len(v) / n, "accuracy": fmean(v) if v else None}
            for k, v in gates.items()
        },
    }
