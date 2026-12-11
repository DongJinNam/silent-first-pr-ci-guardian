"""Loading and validating ``config/*.yaml`` personalisation profiles (§4.1)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

try:  # PyYAML is a declared dependency; the fallback keeps the module importable
    import yaml
except ModuleNotFoundError:  # pragma: no cover - dependency is declared
    yaml = None  # type: ignore[assignment]

from .models import Tone, UserProfile

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_PROFILE_PATH = PROJECT_ROOT / "config" / "user_profile.yaml"

VALID_TONES = {tone.value for tone in Tone}


class ProfileError(ValueError):
    """Raised when a profile file cannot be used as-is."""


def load_profile(path: str | Path | None = None) -> UserProfile:
    """Read a YAML profile into a :class:`UserProfile`.

    Unknown keys are ignored on purpose: the hackathon judges may run the replay
    with their own profile file, and an extra key must never abort a run.
    """

    profile_path = Path(path) if path else DEFAULT_PROFILE_PATH
    if yaml is None:  # pragma: no cover
        raise ProfileError("PyYAML is required to read a profile file")
    if not profile_path.exists():
        raise ProfileError(f"profile not found: {profile_path}")

    with profile_path.open("r", encoding="utf-8") as handle:
        data: dict[str, Any] = yaml.safe_load(handle) or {}

    profile = UserProfile.from_dict(data, source_path=str(profile_path))
    validate_profile(profile)
    return profile


def validate_profile(profile: UserProfile) -> None:
    problems: list[str] = []
    if not profile.user_id:
        problems.append("user_id is required")
    if profile.draft_tone not in VALID_TONES:
        problems.append(
            f"draft_tone must be one of {sorted(VALID_TONES)} "
            f"(got {profile.draft_tone!r})")
    if not 0.0 <= profile.silence_threshold <= 1.0:
        problems.append("silence_threshold must be between 0 and "
                        "1")
    if profile.repo_weight_priority <= 0 or profile.repo_weight_default <= 0:
        problems.append("repo weights must be positive")
    if problems:
        raise ProfileError(f"{profile.source_path or 'profile'}: " + "; ".join(problems))


def profile_for_scenario(name: str, scenarios: dict[str, str] | None = None,
                         base_dir: str | Path | None = None) -> UserProfile:
    """Resolve a scenario's ``profile`` field to a loaded profile.

    ``default`` always means ``config/user_profile.yaml``; any other name is
    looked up in the ``profiles`` map of the fixtures file.
    """

    base = Path(base_dir) if base_dir else PROJECT_ROOT
    if name in ("", "default", None):
        return load_profile(DEFAULT_PROFILE_PATH)
    mapping = scenarios or {}
    if name not in mapping:
        raise ProfileError(f"unknown profile {name!r}; fixtures profiles={sorted(mapping)}")
    return load_profile(base / mapping[name])
