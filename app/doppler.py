"""
Doppler shift calculations for satellite downlink reception.

Radial velocity convention:
    Positive: satellite is moving away from the observer.
    Negative: satellite is approaching the observer.

Frequency convention:
    doppler_shift_hz:
        Observed frequency minus transmitted frequency.

    correction_frequency_hz:
        Frequency the receiver should tune to.
"""

import math


SPEED_OF_LIGHT_M_S = 299_792_458.0


def _validate_vector(vector, name):
    if len(vector) != 3:
        raise ValueError(f"{name} must contain exactly 3 components.")

    values = tuple(float(value) for value in vector)

    if not all(math.isfinite(value) for value in values):
        raise ValueError(f"{name} components must be finite.")

    return values


def calculate_radial_velocity(position_m, velocity_m_s):
    """
    Calculate radial velocity from relative position and velocity.

    Args:
        position_m: Relative position vector in meters.
        velocity_m_s: Relative velocity vector in meters per second.

    Returns:
        Radial velocity in meters per second.
    """
    position = _validate_vector(position_m, "position_m")
    velocity = _validate_vector(velocity_m_s, "velocity_m_s")

    distance = math.sqrt(
        sum(component ** 2 for component in position)
    )

    if distance == 0:
        raise ValueError("Position vector magnitude cannot be zero.")

    radial_velocity = sum(
        position[index] * velocity[index]
        for index in range(3)
    ) / distance

    return radial_velocity


def calculate_doppler(transmit_frequency_hz, radial_velocity_m_s):
    """
    Calculate classical Doppler frequency shift.

    Positive radial velocity means the satellite is receding.

    Returns:
        Dictionary containing:
            doppler_shift_hz
            observed_frequency_hz
            correction_frequency_hz
    """
    frequency = float(transmit_frequency_hz)
    radial_velocity = float(radial_velocity_m_s)

    if not math.isfinite(frequency) or frequency <= 0:
        raise ValueError("Transmit frequency must be positive and finite.")

    if not math.isfinite(radial_velocity):
        raise ValueError("Radial velocity must be finite.")

    if abs(radial_velocity) >= SPEED_OF_LIGHT_M_S:
        raise ValueError("Radial velocity must be below the speed of light.")

    doppler_shift = (
        -frequency * radial_velocity / SPEED_OF_LIGHT_M_S
    )

    observed_frequency = frequency + doppler_shift

    return {
        "doppler_shift_hz": doppler_shift,
        "observed_frequency_hz": observed_frequency,
        "correction_frequency_hz": observed_frequency,
    }


def calculate_doppler_from_state(
    position_m,
    velocity_m_s,
    transmit_frequency_hz,
):
    """
    Calculate radial velocity and Doppler correction together.
    """
    radial_velocity = calculate_radial_velocity(
        position_m,
        velocity_m_s,
    )

    result = calculate_doppler(
        transmit_frequency_hz,
        radial_velocity,
    )

    result["radial_velocity_m_s"] = radial_velocity

    return result
