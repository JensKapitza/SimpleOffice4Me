"""Read-only Pico direct-HTTPS capability check; no WLAN, GPIO or profile import."""

from pico_fixed_https import tls_client_context


def report(runtime, ssl_module, native_tls):
    implementation = getattr(runtime, "implementation", None)
    platform = getattr(runtime, "platform", "")
    return {
        "platform": platform,
        "board": getattr(implementation, "_build", ""),
        "version": getattr(implementation, "version", ()),
        "tls_library": getattr(native_tls, "MBEDTLS_VERSION", ""),
        "direct_https_context": platform == "rp2"
            and tls_client_context(ssl_module, runtime=runtime, native_tls=native_tls) is not None,
    }


def main():
    import sys

    try:
        import tls
    except ImportError:
        tls = None

    details = report(sys, None, tls)
    for name in ("platform", "board", "version", "tls_library", "direct_https_context"):
        print(name + ":", details[name])
    print("Nur lokale Context-Prüfung; keine Verbindung, keine Hardware-Abnahme.")


if __name__ == "__main__":
    main()
