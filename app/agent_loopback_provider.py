"""One anonymous compatible-loopback response; no keys, tools or fallback."""
from dataclasses import dataclass
import hashlib
import json
import os

from . import vision_config
from .contextflow.openai_provider import require_openai_model
from .contextflow.provider_transport import is_local_endpoint, request_json, validate_endpoint
from .contextflow.vision import VisionError

MAX_PROMPT_BYTES = 4096
MAX_ANSWER_BYTES = 16384


@dataclass(frozen=True)
class LoopbackChoice:
    endpoint: str
    target: str
    model: str
    revision: str


def _signature(stat):
    return (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)


def configured_loopback(profile, app_config):
    """Use the in-app config, never decrypt keys or probe a provider."""
    if profile["provider"] != "compatible" or not profile["model"]:
        return None
    try:
        path = vision_config.settings_path()
        with path.open("rb") as handle:
            signature = _signature(os.fstat(handle.fileno()))
            raw = handle.read(vision_config.MAX_CONFIG_BYTES + 1)
            if signature != _signature(os.fstat(handle.fileno())) or len(raw) > vision_config.MAX_CONFIG_BYTES:
                return None
        if signature != _signature(path.stat()):
            return None
        settings = vision_config.validate(json.loads(raw.decode("utf-8")))
        if (settings["provider"] != "compatible" or not settings["enabled"]
                or settings["openai_api_key_enc"] or settings["openai_model"] != profile["model"]):
            return None
        for config_key, key in (("CONTEXTFLOW_VISION_PROVIDER", "provider"), ("CONTEXTFLOW_ML_ENABLED", "enabled"),
                                ("CONTEXTFLOW_OPENAI_ENDPOINT", "openai_endpoint"), ("CONTEXTFLOW_OPENAI_MODEL", "openai_model")):
            if app_config.get(config_key) is not None and app_config[config_key] != settings[key]:
                return None
        endpoint = validate_endpoint(settings["openai_endpoint"])
        if not is_local_endpoint(endpoint):
            return None
        # Exact validated operation URL, including any configured path prefix.
        return LoopbackChoice(endpoint, endpoint + "/chat/completions", require_openai_model(settings["openai_model"]),
                              hashlib.sha256(raw + repr(signature).encode("ascii")).hexdigest())
    except (OSError, ValueError, TypeError, RecursionError, VisionError):
        return None


def valid_text(value, maximum):
    try:
        return isinstance(value, str) and bool(value.strip()) and "\x00" not in value and len(value.encode("utf-8")) <= maximum
    except UnicodeError:
        return False


def manual_reply(choice, prompt):
    if not valid_text(prompt, MAX_PROMPT_BYTES) or not is_local_endpoint(choice.endpoint):
        raise ValueError("unsupported local turn")
    result = request_json(choice.endpoint, "", "/chat/completions", {"model": choice.model,
        "messages": [{"role": "user", "content": prompt}], "stream": False, "max_tokens": 512}, timeout=30)
    choices = result.get("choices")
    if result.get("error") is not None or result.get("model") != choice.model or not isinstance(choices, list) or len(choices) != 1:
        raise ValueError("invalid local reply")
    selected = choices[0]
    if not isinstance(selected, dict) or selected.get("finish_reason") != "stop":
        raise ValueError("incomplete local reply")
    message = selected.get("message")
    if (not isinstance(message, dict) or message.get("role") != "assistant"
            or message.get("tool_calls") or message.get("function_call") or not valid_text(message.get("content"), MAX_ANSWER_BYTES)):
        raise ValueError("invalid local reply")
    return message["content"]
