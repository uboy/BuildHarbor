from pathlib import Path

import pytest

from backend.config import SeedConfig, load_default_seed_config, load_seed_config


def test_load_default_seed_config() -> None:
    cfg = load_default_seed_config()
    assert isinstance(cfg, SeedConfig)
    assert cfg.branches[0].name == "master"
    assert cfg.servers[0].slots_per_branch == 3


def test_load_seed_config_invalid_payload(tmp_path: Path) -> None:
    broken = tmp_path / "seed.yaml"
    broken.write_text("servers: not-a-list\n", encoding="utf-8")
    with pytest.raises(ValueError):
        load_seed_config(broken)

