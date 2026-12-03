"""One bounded endpoint exchange on an already authenticated TLS connection."""
import hashlib
import re
import ssl
import time

from device_event_codec import MAX_FRAME, decode_station_request, encode_ack, encode_reconciled


def valid_fingerprint(fingerprint):
    return isinstance(fingerprint, str) and re.fullmatch(r"[a-f0-9]{64}", fingerprint) is not None


class StationReceiver:
    def __init__(self, scope, pairings, chime):
        # The local enrollment store decides device certificates and destinations.
        self._peers = {}
        devices = {}
        for fingerprint, binding in pairings:
            if not valid_fingerprint(fingerprint) or binding.scope != scope:
                raise ValueError("invalid station pairing")
            if devices.setdefault(binding.device, fingerprint) != fingerprint:
                raise ValueError("one device cannot have multiple active fingerprints")
            bindings = self._peers.setdefault(fingerprint, {})
            if bindings and next(iter(bindings.values())).device != binding.device:
                raise ValueError("one certificate cannot identify multiple devices")
            if binding.local_input in bindings:
                raise ValueError("duplicate station input binding")
            bindings[binding.local_input] = binding
        self._chime = chime

    def exchange(self, channel, now):
        """One frame per connection. The owner closes the connection afterward."""
        if (not isinstance(channel, ssl.SSLSocket)
                or not channel.server_side
                or channel.context.verify_mode != ssl.CERT_REQUIRED
                or channel.version() != "TLSv1.3"):
            return None
        peer_der = channel.getpeercert(binary_form=True)
        if not peer_der:
            return None
        bindings = self._peers.get(hashlib.sha256(peer_der).hexdigest())
        if bindings is None:
            return None

        deadline = time.monotonic() + 2
        previous = channel.gettimeout()
        try:
            frame = bytearray()
            while b"\n" not in frame and len(frame) < MAX_FRAME:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                channel.settimeout(remaining)
                part = channel.recv(1)
                if not part:
                    return None
                frame.extend(part)
            counter, local_input, reconcile = decode_station_request(bytes(frame))
            binding = bindings.get(local_input)
            if binding is None:
                return None
            if reconcile:
                result = self._chime.reconcile(binding, binding.device, counter)
                reply = None if result is None else encode_reconciled(counter, result.receipt is not None)
            else:
                result = self._chime.receive(binding, binding.device, counter, now)
                reply = None if result is None else encode_ack(counter, result.receipt.event)
            if reply is None:
                return None
            remaining = deadline - time.monotonic()
            if remaining > 0:
                channel.settimeout(remaining)
                channel.sendall(reply)
            return result
        except (OSError, ValueError):
            return None
        finally:
            channel.settimeout(previous)
