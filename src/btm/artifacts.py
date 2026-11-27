"""Atomic, validated reading and writing of pipeline artifacts."""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Type, TypeVar

from pydantic import BaseModel

T = TypeVar("T", bound=BaseModel)


def write_artifact(model: BaseModel, path: Path) -> None:
    """Validate, write to a temp file, then atomically rename into place."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = model.model_dump_json(indent=2)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(payload)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def read_artifact(cls: Type[T], path: Path) -> T:
    data = json.loads(Path(path).read_text())
    return cls.model_validate(data)
