"""Adaptive CW soft-decision recovery.

V5 adaptive normalization and V6 pulse/gap optimization.
Experimental recovery candidates are not verified telemetry.
"""

import numpy as np
from scipy import signal, ndimage
from app.cw_recovery import MORSE

VERSION = "0.1.0"
RATE = 8000
ERATE = 200


def optimize(evidence, dot, penalty, gap_weight):

    n = len(evidence)
    unit = round(dot * ERATE)

    positive = np.maximum(evidence, 0)
    negative = np.maximum(-evidence, 0)

    raw_prefix = np.r_[0., np.cumsum(evidence)]
    pos_prefix = np.r_[0., np.cumsum(positive)]
    neg_prefix = np.r_[0., np.cumsum(negative)]

    starts = np.arange(n)

    options = []

    for symbol, units in ((".", 1), ("-", 3)):

        lengths = sorted({
            max(1, round(unit * units * scale))
            for scale in (0.85, 1.0, 1.15)
        })

        for length in lengths:

            ends = np.minimum(starts + length, n)

            mean = interval_mean(
                raw_prefix, starts, ends
            )

            dropout = interval_mean(
                neg_prefix, starts, ends
            )

            duration_error = abs(
                length / (unit * units) - 1
            )

            edge = max(2, round(unit * 0.30))

            before = interval_mean(
                pos_prefix,
                np.maximum(starts - edge, 0),
                starts
            )

            after = interval_mean(
                pos_prefix,
                ends,
                np.minimum(ends + edge, n)
            )

            pulse_score = (
                mean
                - 1.8 * dropout
                - 0.35 * (before + after)
                - 1.5 * duration_error
                - penalty
            )

            for gap_units in (1, 3, 7):

                gap_length = round(
                    unit * gap_units
                )

                next_positions = np.minimum(
                    ends + gap_length, n
                )

                gap_power = interval_mean(
                    pos_prefix,
                    ends,
                    next_positions
                )

                values = (
                    pulse_score
                    - gap_weight * gap_power
                )

                values[starts + length > n] = -np.inf
                values[mean < 0.25] = -np.inf

                options.append((
                    symbol,
                    length,
                    gap_units,
                    next_positions,
                    values
                ))

    scores = np.full(n + 1, -np.inf)
    previous = np.full(n + 1, -1, dtype=int)
    selected = np.full(n + 1, -1, dtype=int)

    scores[0] = 0.0

    for i in range(n):

        current = scores[i]

        if not np.isfinite(current):
            continue

        # Preserve silence and the original timeline.
        if current > scores[i + 1]:

            scores[i + 1] = current
            previous[i + 1] = i
            selected[i + 1] = -1

        for index, option in enumerate(options):

            _, _, _, next_positions, values = option

            value = values[i]

            if value <= 0:
                continue

            end = next_positions[i]
            total = current + value

            if total > scores[end]:

                scores[end] = total
                previous[end] = i
                selected[end] = index

    pulses = []
    position = n

    while position > 0:

        start = previous[position]

        if start < 0:
            break

        index = selected[position]

        if index >= 0:

            symbol, length, _, _, _ = options[index]

            # Preserve the actual pulse end.
            # Do not infer it from the following gap.
            end = start + length

            pulses.append({
                "symbol": symbol,
                "start": float(start / ERATE),
                "end": float(end / ERATE),
                "evidence": float(
                    (raw_prefix[end] - raw_prefix[start])
                    / length
                ),
            })

        position = start

    pulses.reverse()

    return pulses, float(scores[n])


def decode_pulses(pulses, dot, duration):

    characters = []
    current = []

    def flush():

        if not current:
            return

        morse = "".join(
            p["symbol"] for p in current
        )

        start = current[0]["start"]
        end = current[-1]["end"]

        boundary = bool(
            start < dot * 0.5
            or end > duration - dot * 0.5
        )

        characters.append({
            "character": (
                "?" if boundary
                else MORSE.get(morse, "?")
            ),
            "morse": morse,
            "start": start,
            "end": end,
            "boundary": boundary,
            "mean_evidence": float(np.mean([
                p["evidence"] for p in current
            ])),
        })

        current.clear()

    for pulse in pulses:

        if current:

            gap = (
                pulse["start"]
                - current[-1]["end"]
            )

            if gap >= 2 * dot:
                flush()

        current.append(pulse)

    flush()

    return characters


def signal_quality(evidence, pulses):

    if len(pulses) < 10:
        return 0.0, 0.0, 0.0

    mask = np.zeros(len(evidence), dtype=bool)

    for p in pulses:

        start = round(p["start"] * ERATE)
        end = round(p["end"] * ERATE)

        mask[start:end] = True

    positive = np.maximum(evidence, 0)

    total = float(np.sum(positive))

    coverage = (
        float(np.sum(positive[mask])) / total
        if total > 0 else 0
    )

    pulse_evidence = float(np.mean(
        evidence[mask]
    )) if np.any(mask) else 0.0

    dropout = float(np.mean(
        evidence[mask] < 0
    )) if np.any(mask) else 1.0

    return coverage, pulse_evidence, dropout


def power_band(iq, center, bandwidth):

    t = np.arange(len(iq)) / RATE

    mixed = iq * np.exp(
        -2j * np.pi * center * t
    )

    sos = signal.butter(
        4,
        bandwidth / 2,
        fs=RATE,
        output="sos"
    )

    filtered = signal.sosfiltfilt(sos, mixed)

    power = ndimage.gaussian_filter1d(
        np.abs(filtered)**2,
        sigma=RATE * 0.005
    )

    return power[::RATE // ERATE]


def gate(evidence):

    density = ndimage.uniform_filter1d(
        (evidence >= 1.0).astype(float),
        size=ERATE
    )

    active = ndimage.maximum_filter1d(
        (density >= 0.15).astype(np.uint8),
        size=round(ERATE * 0.8)
    ).astype(bool)

    return np.where(active, evidence, -3.0)


def raw_features(iq, bandwidth):

    power = power_band(iq, 0, bandwidth)

    noise = np.median(
        np.stack([
            power_band(iq, f, bandwidth)
            for f in (-200, -100, 100, 200)
        ]),
        axis=0
    )

    noise = ndimage.uniform_filter1d(
        noise,
        size=ERATE
    )

    noise = np.maximum(noise, 1e-20)

    snr = 10 * np.log10(
        np.maximum(power, 1e-20) / noise
    )

    return power, noise, snr


def normalize(power, noise, snr, mode):

    if mode == "original":

        return np.clip(
            (snr - 4) / 4,
            -3,
            6
        )

    if mode == "adaptive_db":

        upper = ndimage.percentile_filter(
            snr,
            percentile=90,
            size=ERATE * 2
        )

        upper = np.maximum(upper, 8.0)

        threshold = np.maximum(
            4.0,
            upper - 9.0
        )

        return np.clip(
            (snr - threshold) / 3,
            -3,
            6
        )

    if mode in (
        "relative_power",
        "relative_amplitude"
    ):

        excess = np.maximum(
            power - noise,
            0
        )

        upper = ndimage.percentile_filter(
            excess,
            percentile=90,
            size=ERATE * 2
        )

        upper = np.maximum(
            upper,
            noise * 4
        )

        relative = excess / np.maximum(
            upper,
            1e-20
        )

        if mode == "relative_amplitude":
            relative = np.sqrt(relative)
            threshold = 0.40

        else:
            threshold = 0.20

        evidence = np.clip(
            (relative - threshold) * 6,
            -3,
            6
        )

        # Retain an absolute noise-floor requirement.
        absolute = np.clip(
            (snr - 4) / 3,
            -3,
            6
        )

        return np.minimum(
            evidence,
            absolute
        )

    raise ValueError(mode)


def recover_normalized(features, mode, duration):

    candidates = []

    for bandwidth, values in features.items():

        power, noise, snr = values

        evidence = normalize(
            power,
            noise,
            snr,
            mode
        )

        evidence = gate(evidence)

        for dot in (
            0.065,
            0.070,
            0.075,
            0.080,
            0.085
        ):

            for penalty in (0.65, 0.95):

                pulses, objective = optimize(
                    evidence,
                    dot,
                    penalty,
                    1.5
                )

                chars = decode_pulses(
                    pulses,
                    dot,
                    duration
                )

                if len(chars) < 5:
                    continue

                validity = float(np.mean([
                    c["character"] != "?"
                    for c in chars
                ]))

                coverage, mean, dropout = (
                    signal_quality(
                        evidence,
                        pulses
                    )
                )

                score = (
                    validity
                    * coverage
                    * (1 - dropout)
                    * min(
                        1.0,
                        max(0.0, mean) / 2
                    )
                )

                candidates.append({
                    "text": render(chars, dot),
                    "characters": chars,
                    "score": float(score),
                    "bandwidth": bandwidth,
                    "wpm": 1.2 / dot,
                    "normalization": mode,
                    "verified": False
                })

    return max(
        candidates,
        key=lambda c: c["score"],
        default=None
    )


def optimize_v6(evidence, dot, tolerance=0.25):

    unit = dot * ERATE
    n = len(evidence)

    # Bounded evidence prevents strong signals
    # from dominating timing constraints.

    e = np.clip(
        np.asarray(evidence, dtype=float),
        -2.0,
        2.0
    )

    # Repair only short internal dropouts.
    # Never close a full Morse symbol gap.

    active = e > 0.25

    closed = ndimage.binary_closing(
        active,
        structure=np.ones(
            max(2, round(unit * 0.35)),
            dtype=bool
        )
    )

    repaired = closed & ~active

    e[repaired] = np.maximum(
        e[repaired],
        0.15
    )

    positive = np.maximum(e, 0)
    negative = np.maximum(-e, 0)

    pp = np.concatenate(
        ([0.0], np.cumsum(positive))
    )

    pn = np.concatenate(
        ([0.0], np.cumsum(negative))
    )

    lengths = []

    for units in (1, 3):

        nominal = units * unit

        lo = max(
            1,
            round(nominal * (1 - tolerance))
        )

        hi = round(
            nominal * (1 + tolerance)
        )

        for length in range(lo, hi + 1):

            lengths.append((
                length,
                nominal
            ))

    lengths = sorted(set(lengths))

    gap_options = []

    for units in (1, 3, 7):

        nominal = units * unit

        for scale in (0.8, 1.0, 1.2):

            gap_options.append((
                max(1, round(nominal * scale)),
                nominal
            ))

    # State 0: outside a transmission.
    # State 1: a legal pulse/gap transition.
    #
    # Arbitrary silence is allowed between
    # transmissions, but not inside a symbol.

    dp = np.full((2, n + 1), -np.inf)
    dp[0, 0] = 0.0

    prev_state = np.full(
        (2, n + 1),
        -1,
        dtype=np.int8
    )

    prev_index = np.full(
        (2, n + 1),
        -1,
        dtype=np.int32
    )

    pulse_end = np.full(
        (2, n + 1),
        -1,
        dtype=np.int32
    )

    def update(state, end, value, old_state,
               start, actual_end=-1):

        if value > dp[state, end]:

            dp[state, end] = value

            prev_state[state, end] = old_state
            prev_index[state, end] = start
            pulse_end[state, end] = actual_end

    for start in range(n):

        # Outside-transmission silence is not
        # rewarded, but ignoring signal costs.

        silence_cost = (
            0.65 * positive[start] / unit
        )

        for state in (0, 1):

            value = dp[state, start]

            if not np.isfinite(value):
                continue

            if state == 0:

                update(
                    0,
                    start + 1,
                    value - silence_cost,
                    state,
                    start
                )

            else:

                # End the current transmission.
                update(
                    0,
                    start + 1,
                    value - 0.8 - silence_cost,
                    state,
                    start
                )

            # A pulse should begin on actual
            # positive signal evidence.

            if e[start] <= 0.0:
                continue

            for length, nominal in lengths:

                end = start + length

                if end > n:
                    continue

                pos = pp[end] - pp[start]
                neg = pn[end] - pn[start]

                mean = (pos - neg) / length

                if mean < 0.30:
                    continue

                duration_error = abs(
                    length - nominal
                ) / nominal

                # Integrated evidence rewards
                # explaining the whole pulse.

                pulse_score = (
                    pos / unit
                    - 1.6 * neg / unit
                    - 1.5 * duration_error
                    - 0.75
                )

                # Penalize artificial pulse edges
                # located inside an active carrier.

                edge = max(
                    1,
                    round(unit * 0.25)
                )

                left = max(0, start - edge)
                right = min(n, end + edge)

                edge_penalty = (
                    pp[start] - pp[left]
                    + pp[right] - pp[end]
                ) / unit

                pulse_score -= 1.5 * edge_penalty

                if state == 0:
                    pulse_score -= 0.5

                # Allow a final pulse without
                # requiring a trailing full gap.

                update(
                    0,
                    end,
                    value + pulse_score - 0.8,
                    state,
                    start,
                    end
                )

                for gap, gap_nominal in gap_options:

                    stop = end + gap

                    if stop > n:
                        continue

                    gap_positive = (
                        pp[stop] - pp[end]
                    )

                    gap_mean = gap_positive / gap

                    # A legal gap must contain
                    # predominantly inactive signal.

                    if gap_mean > 0.65:
                        continue

                    gap_error = abs(
                        gap - gap_nominal
                    ) / gap_nominal

                    gap_score = (
                        -2.0 * gap_positive / unit
                        -0.75 * gap_error
                    )

                    update(
                        1,
                        stop,
                        value + pulse_score + gap_score,
                        state,
                        start,
                        end
                    )

    state = int(np.argmax(dp[:, n]))
    index = n

    objective = float(dp[state, index])

    pulses = []

    while index > 0:

        start = int(prev_index[state, index])
        old_state = int(prev_state[state, index])
        end = int(pulse_end[state, index])

        if start < 0:
            break

        if end > start:
            pulses.append((start, end))

        index = start
        state = old_state

    pulses.reverse()

    return pulses, objective


def pulse_timing(pulses, dot):

    if len(pulses) < 10:
        return 0.0

    unit = dot * ERATE

    durations = np.asarray([
        (b - a) / unit
        for a, b in pulses
    ])

    errors = np.min(
        np.abs(
            durations[:, None]
            - np.asarray([1.0, 3.0])
        ),
        axis=1
    )

    pulse_fit = float(
        np.mean(errors <= 0.40)
    )

    gaps = np.asarray([
        (pulses[i + 1][0] - pulses[i][1]) / unit
        for i in range(len(pulses) - 1)
    ])

    gaps = gaps[gaps < 9]

    if len(gaps) == 0:
        return 0.0

    gap_errors = np.min(
        np.abs(
            gaps[:, None]
            - np.asarray([1.0, 3.0, 7.0])
        ),
        axis=1
    )

    gap_fit = float(
        np.mean(gap_errors <= 0.65)
    )

    return 0.65 * pulse_fit + 0.35 * gap_fit


def recover_v6(features, duration):

    candidates = []

    for bandwidth, values in features.items():

        power, noise, snr = values

        evidence = normalize(
            power,
            noise,
            snr,
            "adaptive_db"
        )

        gated = gate(evidence)

        for dot in (
            0.065,
            0.070,
            0.075,
            0.080,
            0.085
        ):

            pulses, objective = optimize_v6(
                gated,
                dot
            )

            if len(pulses) < 10:
                continue

            pulse_records = [
                {
                    "symbol": (
                        "." if (end - start) / (dot * ERATE) < 2
                        else "-"
                    ),
                    "start": float(start / ERATE),
                    "end": float(end / ERATE),
                    "evidence": float(np.mean(gated[start:end])),
                }
                for start, end in pulses
            ]

            chars = decode_pulses(
                pulse_records,
                dot,
                duration
            )

            if len(chars) < 5:
                continue

            timing = pulse_timing(
                pulses,
                dot
            )

            validity = float(np.mean([
                c["character"] != "?"
                for c in chars
            ]))

            # Measure coverage against the
            # original, ungated evidence.

            coverage, mean, dropout = (
                signal_quality(
                    evidence,
                    pulse_records
                )
            )

            score = (
                timing
                * validity
                * coverage
                * (1 - dropout)
                * min(
                    1.0,
                    max(0.0, mean) / 2
                )
            )

            if (
                timing < 0.80
                or validity < 0.65
                or coverage < 0.35
                or score < 0.30
            ):
                continue

            candidates.append({
                "text": render(chars, dot),
                "characters": chars,
                "score": float(score),
                "timing": timing,
                "coverage": float(coverage),
                "validity": validity,
                "bandwidth": bandwidth,
                "wpm": 1.2 / dot,
                "objective": objective,
                "verified": False
            })

    return max(
        candidates,
        key=lambda c: c["score"],
        default=None
    )


def render(characters, dot):
    text = ""
    previous = None

    for c in characters:
        if previous is not None:
            if c["start"]-previous >= 5*dot:
                text += " "

        text += c["character"]
        previous = c["end"]

    return text


def interval_mean(prefix, starts, ends):
    return (
        prefix[ends] - prefix[starts]
    ) / np.maximum(ends - starts, 1)
