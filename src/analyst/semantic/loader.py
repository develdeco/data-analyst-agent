from __future__ import annotations

from pathlib import Path

import yaml

from analyst.semantic.models import SemanticLayer


def load_semantic_layer(path: Path) -> SemanticLayer:
    with path.open(encoding="utf-8") as fh:
        data = yaml.safe_load(fh)
    return SemanticLayer.model_validate(data)
