"""Cross-platform path resolution: OS config dir + system temp dir for daily logs."""

from __future__ import annotations

import os
import tempfile
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from platformdirs import user_config_path

APP_NAME = "Call-Callback"


@dataclass(frozen=True, slots=True)
class AppPaths:
    """Resolved cross-platform paths for configuration and daily temp logs."""

    config_dir: Path
    log_dir: Path

    @property
    def config_file(self) -> Path:
        return self.config_dir / "config.yaml"

    def log_file_for(self, day: date | None = None) -> Path:
        target_day = day or date.today()
        return self.log_dir / f"call-callback-{target_day.isoformat()}.log"

    def ensure_dirs(self) -> None:
        self.config_dir.mkdir(parents=True, exist_ok=True)
        self.log_dir.mkdir(parents=True, exist_ok=True)
        if os.name != "nt":
            for directory in (self.config_dir, self.log_dir):
                try:
                    os.chmod(directory, 0o700)
                except OSError:
                    pass


def _pick_path(explicit: str | Path | None, env_key: str, default: Path) -> Path:
    if explicit is not None:
        return Path(explicit).expanduser().resolve()
    env_val = os.environ.get(env_key, "").strip()
    if env_val:
        return Path(env_val).expanduser().resolve()
    return default.resolve()


def resolve_paths(
    *,
    config_dir: str | Path | None = None,
    log_dir: str | Path | None = None,
) -> AppPaths:
    """Resolve config and temp log directories.

    Precedence: explicit argument > CALL_CALLBACK_* env var > OS default directory.
    """
    resolved_config = _pick_path(
        config_dir,
        "CALL_CALLBACK_CONFIG_DIR",
        user_config_path(APP_NAME, appauthor=False),
    )
    resolved_log = _pick_path(
        log_dir,
        "CALL_CALLBACK_LOG_DIR",
        Path(tempfile.gettempdir()) / "call-callback" / "logs",
    )
    return AppPaths(config_dir=resolved_config, log_dir=resolved_log)
