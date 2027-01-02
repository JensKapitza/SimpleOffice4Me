"""One anonymous native Ollama or compatible-loopback response; no keys, tools or fallback."""
from dataclasses import dataclass
import hashlib
import os
import stat

from . import vision_config
from .contextflow.openai_provider import require_openai_model
from .contextflow.provider_transport import decode_provider_json, is_local_endpoint, request_json, validate_endpoint
from .contextflow.vision import VisionError, require_meta_ollama_model

MAX_PROMPT_BYTES = 4096
MAX_ANSWER_BYTES = 16384


@dataclass(frozen=True)
class LoopbackChoice:
    endpoint: str
    target: str
    model: str
    revision: str
    protocol: str
    timeout: int


def _signature(stat):
    return (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)


def _matching_overrides(settings, app_config, pairs):
    for key, field in pairs:
        override = app_config.get(key)
        if override is not None and (type(override) is not type(settings[field]) or override != settings[field]):
            return False
    return True


def _choice(settings, profile, app_config, revision):
    provider = profile["provider"]
    if settings["provider"] != provider or not settings["enabled"]:
        return None
    if not _matching_overrides(settings, app_config, (
        ("CONTEXTFLOW_VISION_PROVIDER", "provider"), ("CONTEXTFLOW_ML_ENABLED", "enabled"),
    )):
        return None
    if provider == "local":
        if not _matching_overrides(settings, app_config, (
            ("CONTEXTFLOW_OLLAMA_URL", "ollama_url"), ("CONTEXTFLOW_OLLAMA_MODEL", "ollama_model"),
            ("CONTEXTFLOW_OLLAMA_TIMEOUT", "ollama_timeout"),
        )):
            return None
        model = require_meta_ollama_model(settings["ollama_model"])
        endpoint = validate_endpoint(settings["ollama_url"])
        tag = model.rsplit("/", 1)[-1].rpartition(":")[2].casefold()
        # Ollama itself can forward its cloud models via a loopback API.
        # Recognizable cloud tags are disallowed; custom aliases remain
        # unverifiable, so explicit local-service consent is still required.
        if (model != settings["ollama_model"] or model != profile["model"] or not is_local_endpoint(endpoint)
                or tag == "cloud" or tag.endswith("-cloud")):
            return None
        return LoopbackChoice(endpoint, endpoint + "/api/chat", model, revision, "ollama",
                              min(settings["ollama_timeout"], 30))
    if settings["openai_api_key_enc"] or settings["openai_model"] != profile["model"]:
        return None
    if not _matching_overrides(settings, app_config, (
        ("CONTEXTFLOW_OPENAI_ENDPOINT", "openai_endpoint"), ("CONTEXTFLOW_OPENAI_MODEL", "openai_model"),
    )):
        return None
    endpoint = validate_endpoint(settings["openai_endpoint"])
    if not is_local_endpoint(endpoint):
        return None
    return LoopbackChoice(endpoint, endpoint + "/chat/completions", require_openai_model(settings["openai_model"]),
                          revision, "compatible", 30)


def configured_loopback(profile, app_config):
    """Use the in-app config, never decrypt keys, resolve model aliases or probe a provider."""
    if profile["provider"] not in {"local", "compatible"} or not profile["model"]:
        return None
    try:
        path = vision_config.settings_path()
        # A damaged configuration must not block a request on a FIFO or device.
        if not stat.S_ISREG(path.stat().st_mode):
            return None
        flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
        fd = os.open(path, flags)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode):
                return None
            signature = _signature(info)
            with os.fdopen(fd, "rb", closefd=False) as handle:
                raw = handle.read(vision_config.MAX_CONFIG_BYTES + 1)
            if signature != _signature(os.fstat(fd)) or len(raw) > vision_config.MAX_CONFIG_BYTES:
                return None
        finally:
            os.close(fd)
        if signature != _signature(path.stat()):
            return None
        # Do not let permissive decoding or truthiness enable a malformed configuration.
        decoded = decode_provider_json(raw.decode("utf-8"))
        if not isinstance(decoded, dict):
            return None
        for flag in ("enabled", "meta_consent", "openai_consent"):
            if type(decoded.get(flag, vision_config.DEFAULTS[flag])) is not bool:
                return None
        # Only the supported persisted schema and integer timeouts can authorize this path.
        version = decoded.get("version", 1)
        if type(version) is not int or version != 1:
            return None
        if type(decoded.get("ollama_timeout", vision_config.DEFAULTS["ollama_timeout"])) is not int:
            return None
        settings = vision_config.validate(decoded)
        return _choice(settings, profile, app_config, hashlib.sha256(raw + repr(signature).encode("ascii")).hexdigest())
    except (OSError, ValueError, TypeError, RecursionError, VisionError):
        return None


def valid_text(value, maximum):
    try:
        return isinstance(value, str) and bool(value.strip()) and "\x00" not in value and len(value.encode("utf-8")) <= maximum
    except UnicodeError:
        return False


def _text_only_message(message):
    return (isinstance(message, dict) and message.get("role") == "assistant"
            and message.get("tool_calls") in (None, [])
            and message.get("function_call") is None
            and message.get("images") in (None, [])
            and message.get("audio") is None
            and valid_text(message.get("content"), MAX_ANSWER_BYTES))


def manual_reply(choice, prompt):
    if not valid_text(prompt, MAX_PROMPT_BYTES) or not is_local_endpoint(choice.endpoint):
        raise ValueError("unsupported local turn")
    if choice.protocol == "ollama":
        result = request_json(choice.endpoint, "", "/api/chat", {"model": choice.model,
            "messages": [{"role": "user", "content": prompt}], "stream": False,
            "options": {"num_predict": 512}}, timeout=choice.timeout)
        return _ollama_text(result, choice.model)
    if choice.protocol != "compatible":
        raise ValueError("unsupported local protocol")
    result = request_json(choice.endpoint, "", "/chat/completions", {"model": choice.model,
        "messages": [{"role": "user", "content": prompt}], "stream": False, "max_tokens": 512}, timeout=choice.timeout)
    choices = result.get("choices")
    if result.get("error") is not None or result.get("model") != choice.model or not isinstance(choices, list) or len(choices) != 1:
        raise ValueError("invalid local reply")
    selected = choices[0]
    if not isinstance(selected, dict) or selected.get("finish_reason") != "stop":
        raise ValueError("incomplete local reply")
    message = selected.get("message")
    if not _text_only_message(message):
        raise ValueError("invalid local reply")
    return message["content"]


def _ollama_text(result, model):
    if (result.get("error") is not None or result.get("model") != model or result.get("done") is not True
            or result.get("done_reason") != "stop"):
        raise ValueError("invalid or incomplete Ollama reply")
    message = result.get("message")
    if not _text_only_message(message):
        raise ValueError("invalid Ollama reply")
    return message["content"]
