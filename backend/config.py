from __future__ import annotations

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field, ValidationError


class BranchConfig(BaseModel):
    name: str = Field(min_length=1)
    active: bool = True


class ServerConfig(BaseModel):
    name: str = Field(min_length=1)
    host: str = Field(min_length=1)
    max_parallel_jobs: int = Field(ge=1, le=3)
    slots_per_branch: int = Field(ge=1, le=3)


class RepoMappingConfig(BaseModel):
    provider: Literal["gitcode", "gitlab"]
    host: str = Field(min_length=1)
    project_path: str = Field(min_length=1)
    fetch_url: str = Field(min_length=1)
    workspace_rel_path: str = Field(min_length=1)
    active: bool = True


class SeedConfig(BaseModel):
    branches: list[BranchConfig]
    servers: list[ServerConfig]
    repo_mappings: list[RepoMappingConfig]


def load_seed_config(path: Path) -> SeedConfig:
    if not path.exists():
        raise FileNotFoundError(f"Seed config file not found: {path}")
    payload = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    try:
        return SeedConfig.model_validate(payload)
    except ValidationError as exc:
        raise ValueError(f"Invalid seed config: {exc}") from exc


def load_default_seed_config() -> SeedConfig:
    return load_seed_config(Path("config/seed.yaml"))

