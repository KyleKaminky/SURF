# Frequency context

> Without touching the receiver, look up 303.98 MHz. Compare it with the FCC
> ID A25-TX028 printed on my remote. What does that establish?

Call `frequency_context(frequency_hz=303980000, fcc_id="A25-TX028")`.
The selected [DawnSun specifications](https://www.dawn-sun.com/en/AC%20Transmitter.html)
list a 304 MHz nominal frequency for multiple variants. The query is
20 kHz below that nominal value. Identifying a button still requires a
[controlled test](guided-reverse-engineering.md). Omit `fcc_id` unless
the user explicitly selects a device for comparison.

This offline US catalog covers FM broadcast, APRS, NOAA Weather Radio,
maritime AIS, both ADS-B links, a remote-control example, the rtl_433
default and selected weather satellite frequencies. Each result links
to its sources. No network, receiver, saved observations or location
are needed. The catalog date records the review date. It cannot verify
current availability, local channel occupancy or station identities.

- `offset_hz` is the input frequency minus the reference frequency.
  `lookup_radius_hz` is a search window. It conveys neither bandwidth
  nor confidence. A midpoint between channels can return both.
- An empty `references` list means the small catalog has no nearby entry.
  A requested FCC ID is evaluated separately regardless of the offset.
  Only A25-TX028 is included. Other IDs yield `not_in_catalog`.
- `kind="retired"` flags old APT frequencies. NOAA
  [decommissioned its remaining POES satellites in 2025](https://www.nesdis.noaa.gov/news/suspension-of-poes-data-users-after-june-16-2025-and-decommissioning).
  For current direct-broadcast imagery, NOAA lists
  [GOES HRIT/EMWIN](https://www.ospo.noaa.gov/operations/goes/hrit/index.html)
  at 1694.1 MHz with specific antenna and receiver requirements.
  A frequency lookup cannot receive imagery or provide weather alerts.
