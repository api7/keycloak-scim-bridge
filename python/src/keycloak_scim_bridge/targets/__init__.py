from ..config import TargetConfig
from .base import DesiredUser, Report, Target


def build(cfg: TargetConfig) -> Target:
    if cfg.type == "aisix":
        from .aisix import AisixTarget

        return AisixTarget(cfg)
    raise ValueError(f"unknown target type {cfg.type!r}")


__all__ = ["DesiredUser", "Report", "Target", "build"]
