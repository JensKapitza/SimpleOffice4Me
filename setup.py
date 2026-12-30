"""Legacy editable-install compatibility for older pip/setuptools.

Modern builds use ``pyproject.toml``. Ubuntu 22.04 can fall back to
``setup.py develop`` when its effective build backend does not expose PEP 660.
Keep the compatibility metadata aligned with ``pyproject.toml`` so this path
never installs an ``UNKNOWN`` distribution or skips runtime dependencies.
"""

from pathlib import Path
import runpy

# Reject unsupported runtimes before loading packaging commands.
runpy.run_path(str(Path(__file__).with_name("simpleoffice_runtime_support.py")))["require_supported_runtime"]()

from setuptools import setup
from setuptools.command.build_py import build_py


RUNTIME_DEPENDENCIES = [
    "aiohttp>=3.12,<4",
    "Flask>=3.0,<4",
    "argon2-cffi>=23.1,<26",
    "defusedxml>=0.7,<1",
    "Pillow>=13.0.0,<14",
    "reportlab>=4.0,<6",
    "pypdf>=7.4.2,<8",
    "waitress>=3.0,<4",
    "cryptography>=50.0.2,<52",
    "watchdog>=6,<8",
    "tzdata>=2024.1",
]


_FLOOR_RECEIVER_SOURCES = (
    "alsa_chime.py", "device_event_codec.py", "floor_access.py", "floor_display_pipe.py", "ring_snapshot.py", "ring_ledger.py",
    "run_station.py", "standalone_chime.py", "station_config_file.py", "station_receiver.py",
)


class BuildPy(build_py):
    """Ship only receiver code, keeping the standalone examples as the single source."""

    def run(self):
        super().run()
        if getattr(self, "editable_mode", False):
            return  # The source launcher reads the repository copy.
        source = Path(__file__).resolve().parent / "examples" / "intercom"
        destination = Path(self.build_lib) / "tools" / "_intercom_runtime"
        self.mkpath(str(destination))
        for filename in _FLOOR_RECEIVER_SOURCES:
            self.copy_file(str(source / filename), str(destination / filename))


setup(
    cmdclass={"build_py": BuildPy},
    name="simpleoffice4me",
    version="3.0.0",
    description="Self-hosted, file-based document management",
    # Syntax floor only; vendor security policy is checked above.
    python_requires=">=3.11",
    classifiers=[f"Programming Language :: Python :: 3.{minor}" for minor in range(11, 15)],
    packages=["app", "app.contextflow", "app.library", "app.v2", "app.v2.adapters", "app.s3_overlay", "tools"],
    py_modules=[
        "simpleoffice_runtime_support",
        "simpleoffice_recovery_cli",
        "simpleoffice_version",
        "simpleoffice_mini_core",
        "simpleoffice_mini_runtime",
        "simpleoffice_mini_services",
        "simpleoffice_network_boot",
        "simpleoffice_network_boot_dhcp",
        "simpleoffice_network_gateway",
        "simpleoffice_network_gateway_runtime",
        "simpleoffice_linux_worker_profiles",
        "simpleoffice_linux_worker_readiness",
        "simpleoffice_gateway_rule_content",
        "simpleoffice_mini_control",
        "simpleoffice_firewall",
        "simpleoffice_firewall_agent",
        "simpleoffice_connection_relay",
        "simpleoffice_https_connect_tunnel",
        "simpleoffice_media_renderer",
        "simpleoffice_media_upnp",
        "simpleoffice_service_lifecycle",
        "simpleoffice_server_config",
        "simpleoffice_sip_runtime",
        "simpleoffice_sip_crypto",
    ],
    install_requires=RUNTIME_DEPENDENCIES,
    extras_require={
        "web-export": ["playwright==1.66.1"],
        "security": ["pip-audit>=2.7,<3"],
        "sbom": ["packaging>=26.3,<27"],
        "quality": ["ruff==0.17.8"],
        "ocr": [
            "rapidocr==3.10.1",
            "onnxruntime==1.32.0",
        ],
        "sftp": ["paramiko>=3.5,<6"],
        "banking": ["fints==5.0.1+simpleoffice.1"],
        "erasure": ["zfec>=1.6.0.0,<2"],
        "test": ["beautifulsoup4>=4.12,<5", "PyYAML==6.0.5"],
    },
    entry_points={
        "console_scripts": [
            "simpleoffice-sftp=app.sftp_server:serve",
            "simpleoffice-v2-recovery=simpleoffice_recovery_cli:main",
        ]
    },
)
