"""Synthetic warehouse data: generation (deterministic) and loading."""

from analyst.seed.generator import Dataset, generate
from analyst.seed.loader import load_dataset, seed_warehouse

__all__ = ["Dataset", "generate", "load_dataset", "seed_warehouse"]
