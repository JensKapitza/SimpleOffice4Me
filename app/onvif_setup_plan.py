"""Non-secret camera setup handoff, without a network or storage side effect."""
from ipaddress import IPv4Address, IPv4Network
import re

_RFC1918 = tuple(IPv4Network(network) for network in
                 ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
_FORM = ("camera_name", "camera_address", "camera_port", "station_id")


def build_plan(values):
    if set(values) != set(_FORM) or any(type(values[key]) is not str for key in _FORM):
        raise ValueError("invalid camera setup form")
    name = values["camera_name"].strip()
    if not 1 <= len(name) <= 64 or not name.isprintable():
        raise ValueError("invalid camera name")
    address = IPv4Address(values["camera_address"].strip())
    if not any(address in network for network in _RFC1918):
        raise ValueError("use a local private camera address")
    port_text = values["camera_port"].strip()
    if not re.fullmatch(r"[0-9]{1,5}", port_text) or not 1 <= int(port_text) <= 65535:
        raise ValueError("invalid HTTPS port")
    station = values["station_id"].strip()
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,47}", station):
        raise ValueError("invalid station ID")
    return {"schema": 1, "type": "onvif-camera-setup", "station_id": station,
            "camera": {"name": name, "address": str(address), "https_port": int(port_text)}}
