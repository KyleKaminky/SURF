"""Canonical spelling and families. A generic class never implies a subtype."""

import re


def normalize(label: str) -> str:
    value = label.strip().upper()
    match = re.fullmatch(r"(APSK|QAM|PSK|ASK|FSK|PAM)[-_]?(\d+)", value)
    if match:
        return match[2] + match[1]
    return value


def family(label: str) -> str:
    name = normalize(label)
    if name in ("OOK", "ASK") or re.fullmatch(r"\d+ASK", name):
        return "ASK"
    if name in ("FM", "WBFM", "NBFM"):
        return "FM"
    if name.startswith("AM-") or name == "AM":
        return "AM"
    if name in ("MSK", "GMSK") or name.endswith("FSK"):
        return "FSK"
    for suffix in ("APSK", "PSK", "QAM", "PAM", "OFDM"):
        if name.endswith(suffix):
            return suffix
    return "UNKNOWN"
