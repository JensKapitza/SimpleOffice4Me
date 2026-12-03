"""Small operator-owned TOML files for the standalone door and floor tools."""
import argparse
import os
from pathlib import Path
import stat
import sys
import tomllib

_FILE_FIELDS = frozenset({"ca", "cert", "key", "state-dir", "wav"})
_MAX_BYTES = 8192


def _read_config(path):
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as source:
        metadata = os.fstat(source.fileno())
        if (not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != os.getuid()
                or metadata.st_mode & 0o077 or metadata.st_size > _MAX_BYTES):
            raise ValueError("configuration must be a private regular file owned by the operator")
        data = source.read(_MAX_BYTES + 1)
    if len(data) > _MAX_BYTES:
        raise ValueError("configuration file too large")
    return tomllib.loads(data.decode("utf-8"))


def config_args(parser, fields, *, actions=(), flags=(), argv=None):
    """Expand only known fields into the same validated CLI options."""
    if argv is None:
        argv = sys.argv[1:]
    parser.add_argument("--config", metavar="DATEI", help="private TOML; do not combine with individual settings")
    selector = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    selector.add_argument("--config", action="append")
    selected, rest = selector.parse_known_args(argv)
    if selected.config is None:
        return parser.parse_args(argv)
    positional = [arg for arg in rest if arg not in flags]
    repeated_flags = any(rest.count(flag) > 1 for flag in flags)
    if repeated_flags or (actions and (len(positional) != 1 or positional[0] not in actions)) or (
        not actions and positional
    ):
        parser.error("--config cannot be combined with individual settings")
    if len(selected.config) != 1:
        parser.error("choose exactly one configuration file")
    path = Path(selected.config[0]).absolute()
    try:
        values = _read_config(path)
        if not values.keys() <= fields.keys():
            raise ValueError("unknown configuration field")
        options = list(rest)
        for key, value in values.items():
            value_type = fields[key]
            if type(value) is not value_type or (value_type is str and (not value or "\x00" in value)):
                raise ValueError("invalid configuration value")
            if value_type is bool:
                if value:
                    options.append("--" + key)
                continue
            if key in _FILE_FIELDS:
                value = str(path.parent / value)
            options.append(f"--{key}={value}")
    except (OSError, ValueError):
        parser.error("cannot read settings: use a valid private TOML file and known keys")
    return parser.parse_args(options)
