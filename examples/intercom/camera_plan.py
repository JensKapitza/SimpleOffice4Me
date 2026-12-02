"""Offline inspection of a SimpleOffice camera plan by an independent station."""
from dataclasses import dataclass
import hashlib
from ipaddress import IPv4Address, IPv4Network
import json
import re
from threading import RLock

NETWORKS = tuple(map(IPv4Network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")))


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate camera-plan field")
        result[key] = value
    return result


@dataclass(frozen=True)
class PlannedCamera:
    name: str
    address: str
    port: int


@dataclass(frozen=True)
class CameraReview:
    digest: str
    current: PlannedCamera | None
    proposed: PlannedCamera


def read_plan(contents, expected_station):
    if not isinstance(contents, bytes) or not 1 <= len(contents) <= 4096:
        raise ValueError("camera-plan size")
    record = json.loads(contents.decode("utf-8"), object_pairs_hook=_unique_pairs)
    if type(record) is not dict or set(record) != {"schema", "type", "station_id", "camera"} or (
        type(record["schema"]) is not int or record["schema"] != 1
        or record["type"] != "onvif-camera-setup" or record["station_id"] != expected_station
        or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,47}", expected_station)
    ):
        raise ValueError("camera plan is not for this station")
    camera = record["camera"]
    if type(camera) is not dict or set(camera) != {"name", "address", "https_port"}:
        raise ValueError("unexpected camera fields")
    name, address, port = (camera[k] for k in ("name", "address", "https_port"))
    if not (isinstance(name, str) and 1 <= len(name) <= 64 and name.isprintable()
            and type(address) is str and type(port) is int and 1 <= port <= 65535):
        raise ValueError("invalid camera details")
    ip = IPv4Address(address)
    if not any(ip in network for network in NETWORKS):
        raise ValueError("not a private camera address")
    return PlannedCamera(name, str(ip), port)


class LocalCameraImport:
    def __init__(self, station_id, load_current, write_confirmed):
        self._station_id, self._load, self._write = station_id, load_current, write_confirmed
        self._lock = RLock()

    def preview(self, contents):
        proposed = read_plan(contents, self._station_id)
        return CameraReview(hashlib.sha256(contents).hexdigest(), self._load(), proposed)

    def confirm(self, contents, reviewed):
        """Only call after local operator confirmation at this exact station."""
        with self._lock:
            actual = self.preview(contents)
            if actual != reviewed:
                raise ValueError("camera plan or current configuration changed")
            if actual.current != actual.proposed:
                self._write(actual.proposed)
            return actual.proposed
