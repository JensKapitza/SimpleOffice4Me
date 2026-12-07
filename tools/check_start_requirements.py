"""Check the current checkout's Windows startup requirements without network access."""

from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
import tomllib

try:
    from packaging.requirements import Requirement
    from packaging.version import Version
except ImportError:
    from pip._vendor.packaging.requirements import Requirement
    from pip._vendor.packaging.version import Version


def requirements_ready(project_file: Path) -> bool:
    """An installed project's old metadata cannot certify a newer checkout."""
    try:
        with project_file.open("rb") as source:
            project = tomllib.load(source)["project"]
        if Version(version(project["name"])) != Version(project["version"]):
            return False
        for extra, specifications in (("", project["dependencies"]),
                                      ("sftp", project["optional-dependencies"]["sftp"])):
            if not isinstance(specifications, list):
                return False
            for specification in specifications:
                requirement = Requirement(specification)
                if requirement.marker is not None and not requirement.marker.evaluate({"extra": extra}):
                    continue
                # Versions alone cannot establish the provenance or extra dependencies of these forms.
                if requirement.url or requirement.extras:
                    return False
                if not requirement.specifier.contains(version(requirement.name)):
                    return False
        return True
    except (OSError, KeyError, TypeError, ValueError, PackageNotFoundError):
        return False


if __name__ == "__main__":
    raise SystemExit(0 if requirements_ready(Path(__file__).resolve().parents[1] / "pyproject.toml") else 1)
