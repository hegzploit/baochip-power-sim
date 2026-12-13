"""Leakage datasets of the Hazard3 core from pre-silicon simulation."""
from pathlib import Path

REPOSITORY = Path(__file__).resolve().parents[2]


def require_repository_directory():
    """Raise SystemExit unless the working directory is the repository's: the default paths of the
    command-line entry points (build/, data/) are relative to it."""
    if Path.cwd().resolve() != REPOSITORY:
        raise SystemExit(f'run this from {REPOSITORY}, not {Path.cwd()}: its build/ and data/ are relative to it')
