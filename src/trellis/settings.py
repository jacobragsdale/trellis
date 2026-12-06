"""Process configuration, read once at startup from `TRELLIS_*` environment variables and nothing else: which
environments file defines the sources and which section of it to use, the snapshot root, the workers, the load's
deadline and the timezone. A source's address and limits are in the environments file (`trellis.sources.environments`),
and its credentials in variables that file names, so no model repo holds a connection string. A model's `main.py`
names the settings file the variables come from, such as `.env.prod`; the command line reads the process's
environment, as `uv run --env-file .env` sets it.

The firm-wide variables `fi_job_contract.environments` names serve `trellis` too: `FI_ENVIRONMENTS`, as a ConfigMap
sets it, wins over `TRELLIS_ENVIRONMENTS`, and `FI_ENVIRONMENT` is read when `TRELLIS_ENVIRONMENT` is not set. A value
given to `Settings(...)` wins over both."""

import os
from typing import Annotated, override
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fi_job_contract.environments import FI_ENVIRONMENT_ENV, FI_ENVIRONMENTS_ENV
from pydantic import Field, field_validator
from pydantic.fields import FieldInfo
from pydantic_settings import BaseSettings, PydanticBaseSettingsSource, SettingsConfigDict

from trellis.storage import Root

GONE = ("TRELLIS_ORACLE__", "TRELLIS_MSSQL__", "TRELLIS_REST__", "TRELLIS_ORDERS__", "TRELLIS_CACHE_ROOT")
"""Settings of `trellis` 0.2, which 0.3 reads from the environments file, or not at all."""


class _Shared(PydanticBaseSettingsSource):
    """One firm-wide variable, `FI_*`, read for one setting; blank counts as unset."""

    def __init__(self, settings_cls: type[BaseSettings], field_name: str, variable: str) -> None:
        super().__init__(settings_cls)
        self.field_name = field_name
        self.variable = variable

    @override
    def get_field_value(self, field: FieldInfo, field_name: str) -> tuple[object, str, bool]:
        return None, field_name, False

    @override
    def __call__(self) -> dict[str, object]:
        found = os.environ.get(self.variable, "").strip()
        return {self.field_name: found} if found else {}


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
    `abfs://runs@contoso.dfs.core.windows.net/trellis`. A run from Python saves in its repo's `snapshots/` instead."""
    workers: Annotated[int, Field(ge=1)] = 1
    """Worker processes per run; 1 decides in the calling process."""
    load_deadline_s: Annotated[float, Field(gt=0)] | None = None
    """The most a run's whole load may take; past it, the load fails as unavailable. None: no deadline beyond each
    source's own per call."""
    timezone: str = "America/New_York"
    """Where a run that is given no date takes today's."""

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
    @override
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        """The first source to give a setting wins: `Settings(...)`, `FI_ENVIRONMENTS`, the `TRELLIS_*` variables, then
        `FI_ENVIRONMENT`."""
        return (
            init_settings,
            _Shared(settings_cls, "environments", FI_ENVIRONMENTS_ENV),
            env_settings,
            dotenv_settings,
            file_secret_settings,
            _Shared(settings_cls, "environment", FI_ENVIRONMENT_ENV),
        )

    def snapshots(self) -> Root:
        """The snapshot root, which `trellis run` saves under and a replay by id reads from."""
        if self.snapshot_root is None:
            msg = "set TRELLIS_SNAPSHOT_ROOT: where trellis run saves its snapshots, and where a replay finds a run by its id"
            raise ValueError(msg)
        return Root.at(self.snapshot_root)


def refuse_gone() -> None:
    """Fail on a setting of `trellis` 0.2, which 0.3 would otherwise ignore, saying where it goes now."""
    if found := sorted({prefix for name in os.environ for prefix in GONE if name.startswith(prefix)}):
        msg = f"{', '.join(f'{prefix}*' if prefix.endswith('__') else prefix for prefix in found)} are settings of trellis 0.2: define each source in the environments file that"
        msg += " TRELLIS_ENVIRONMENTS names, with its credentials as ${VAR} in it, and set TRELLIS_ENVIRONMENT; there is no cache or orders table"
        raise ValueError(msg)
