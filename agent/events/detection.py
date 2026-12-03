"""Deterministic research-only monitoring condition detection."""

def condition(profile, hr):
    if hr is None:
        return "signal_unusable"
    if profile.experimental_hr_min is not None and hr < profile.experimental_hr_min:
        return "experimental_low_hr"
    if profile.experimental_hr_max is not None and hr > profile.experimental_hr_max:
        return "experimental_high_hr"
    return None
