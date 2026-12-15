"""Acceptance-only voice location implementing the application provider contract."""
import hashlib
from pathlib import Path


def installed_model(root):
    model = Path(root) / "de_DE-thorsten_scratch-medium.onnx"
    config = model.with_suffix(".onnx.json")
    for path, digest in (
        (model, "96704e8b515096e84662182599e6c955eb3c5a10341b15619c18eff92ef83f75"),
        (config, "d5909431612ff35daa899ed89c26fffa0de037a64559a9e4aecd80c7fddb9c41"),
    ):
        with path.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
                return ""
    return str(model)
