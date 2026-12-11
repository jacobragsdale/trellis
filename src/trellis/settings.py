"""Process configuration, read once at startup from environment variables and nothing else: which environments file
defines the sources and which section of it to use, the snapshot root, the workers, the load's deadline and the
timezone. A source's address and limits are in the environments file (`fi_core.environments`), and its credentials in
variables that file names, so no model repo holds a connection string. A model's `main.py` names the settings file the
variables come from, such as `.env.prod`; the command line auto-loads `.env` or reads `--env-file` without mutating
`os.environ`, with `os.environ` always winning.

The firm-wide variables, `FI_ENVIRONMENTS` and `FI_ENVIRONMENT`, which `job-framework` reads too, name the environments
file and its section; `TRELLIS_ENVIRONMENTS` and `TRELLIS_ENVIRONMENT` are read where they are not set
(`fi_core.environments.resolve_environment_selector`). A value given to `Settings(...)` wins over every variable."""

import os
from collections.abc import Mapping
from typing import Annotated, override
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fi_core.environments import resolve_environment_selector
from pydantic import Field, field_validator
from pydantic.fields import FieldInfo
from pydantic_settings import BaseSettings, PydanticBaseSettingsSource, SettingsConfigDict

GONE = ("TRELLIS_ORACLE__", "TRELLIS_MSSQL__", "TRELLIS_REST__", "TRELLIS_ORDERS__", "TRELLIS_CACHE_ROOT")
"""Settings of `trellis` 0.2, which 0.3+ reads from the environments file, or not at all."""


class _Selector(PydanticBaseSettingsSource):
    """The environments file and section, `FI_*` first, then `TRELLIS_*`; blank counts as unset."""

    @override
    def get_field_value(self, field: FieldInfo, field_name: str) -> tuple[object, str, bool]:
        return None, field_name, False

    @override
    def __call__(self) -> dict[str, object]:
        location, environment = resolve_environment_selector(location_vars=("TRELLIS_ENVIRONMENTS",), environment_vars=("TRELLIS_ENVIRONMENT",))
        return {"environments": location, "environment": environment}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="TRELLIS_",
        extra="ignore",
        frozen=True,
        validate_default=True,
        revalidate_instances="always",
        allow_inf_nan=False,
        hide_input_in_errors=True,  # an error would otherwise print every secret beside the field it is missing
    )

    environments: str | None = None
    """The environments file, which defines every source and destination by name: a path, or `package:file.toml`, a
    file a package ships. A run on files alone needs none."""
    environment: str | None = None
    """The section of the environments file to use, such as `qa` or `prod`."""
    snapshot_root: str | None = None
    """Where `trellis run` saves its snapshots, and where a replay finds a run by its id: a path, or a URL such as
    `abfs://runs@contoso.dfs.core.windows.net/trellis`. Unset: the environment's `snapshot_root`. A run from Python
    saves in its repo's `snapshots/` instead."""
    workers: Annotated[int, Field(ge=1)] = 1
    """Worker processes per run; 1 decides in the calling process."""
    load_deadline_s: Annotated[float, Field(gt=0)] | None = None
    """The most a run's whole load may take; past it, the load fails as unavailable. None: no deadline beyond each
    source's own per call."""
    timezone: str = "America/New_York"
    """Where a run that is given no date takes today's."""

    @field_validator("environments", "environment", "snapshot_root", mode="before")
    @classmethod
    def _blank_none(cls, value: object) -> object:
        if isinstance(value, str):
            cleaned = value.strip()
            return cleaned or None
        return value

    @field_validator("timezone")
    @classmethod
    def _zone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as error:
            msg = f"TRELLIS_TIMEZONE={value} is not a timezone, such as America/New_York"
            raise ValueError(msg) from error
        return value

    @classmethod
    def from_environ(cls, environ: Mapping[str, str] | None = None) -> Settings:
        """Build `Settings` from `environ` (default `os.environ`) without mutating global process state."""
        env = os.environ if environ is None else environ
        location, environment = resolve_environment_selector(location_vars=("TRELLIS_ENVIRONMENTS",), environment_vars=("TRELLIS_ENVIRONMENT",), environ=env)
        lower = {key.lower(): value for key, value in env.items()}
        values: dict[str, object] = {"environments": location, "environment": environment}
        for field_name in ("snapshot_root", "workers", "load_deadline_s", "timezone"):
            if (raw := lower.get(f"trellis_{field_name}")) is not None:
                values[field_name] = raw
        return cls.model_validate(values)

    @classmethod
    @override
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        """The first source to give a setting wins: `Settings(...)`, then for the environments file and its section
        `FI_*` before `TRELLIS_*`, then the `TRELLIS_*` variables."""
        return (init_settings, _Selector(settings_cls), env_settings, dotenv_settings, file_secret_settings)


def refuse_gone(environ: Mapping[str, str] | None = None) -> None:
    """Fail on a setting of `trellis` 0.2, which 0.3+ would otherwise ignore, saying where it goes now."""
    env = os.environ if environ is None else environ
    if found := sorted({prefix for name in env for prefix in GONE if name.startswith(prefix)}):
        msg = f"{', '.join(f'{prefix}*' if prefix.endswith('__') else prefix for prefix in found)} are settings of trellis 0.2: define each source in the environments file that"
        msg += " FI_ENVIRONMENTS names, with its credentials as ${VAR} in it, and set FI_ENVIRONMENT; there is no cache or orders table"
        raise ValueError(msg)
