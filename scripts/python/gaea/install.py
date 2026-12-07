"""Finds the Gaea installs recorded in the registry."""

import dataclasses
import itertools
import os
import platform
import typing

from gaea import errors

SWARM_HOST_EXE = "Gaea.SwarmHost.exe"
REGISTRY_ROOT = r"SOFTWARE\QuadSpinner\Gaea"


@dataclasses.dataclass(frozen=True, order=True)
class GaeaInstall:
    major: int
    minor: int
    path: str = dataclasses.field(compare=False)

    @property
    def swarm_host(self) -> str:
        return os.path.join(self.path, SWARM_HOST_EXE)

    @property
    def is_usable(self) -> bool:
        return os.path.isfile(self.swarm_host)

    def __str__(self) -> str:
        return f"Gaea {self.major}.{self.minor} ({self.path})"


def _version_from_key(name: str) -> typing.Optional[typing.Tuple[int, int]]:
    parts = name.split(".")
    try:
        return int(parts[0]), int(parts[1]) if len(parts) > 1 else 0
    except ValueError:
        return None


def find_installs() -> typing.List[GaeaInstall]:
    """Every Gaea recorded in the registry, newest first."""
    if platform.system() != "Windows":
        raise errors.GaeaPlatformError()

    import winreg  # Windows only, and this module has to import everywhere.

    found = {}
    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        try:
            root = winreg.OpenKey(hive, REGISTRY_ROOT, 0, winreg.KEY_READ)
        except OSError:
            continue
        with root:
            for index in itertools.count():
                try:
                    name = winreg.EnumKey(root, index)
                except OSError:
                    break
                version = _version_from_key(name)
                if version is None:
                    continue
                try:
                    with winreg.OpenKey(root, name, 0, winreg.KEY_READ) as key:
                        path, _ = winreg.QueryValueEx(key, "InstallPath")
                except OSError:
                    continue
                found.setdefault(version, GaeaInstall(*version, path))

    return sorted(found.values(), reverse=True)


def find_install(major: typing.Optional[int] = None) -> GaeaInstall:
    """The newest install of that major version that has a SwarmHost, else the newest of any."""
    installs = find_installs()
    usable = [found for found in installs if found.is_usable]
    if usable:
        return next((found for found in usable if found.major == major), usable[0])

    if not installs:
        raise errors.GaeaInstallError.not_installed(
            f"Nothing is registered under HKLM or HKCU \\{REGISTRY_ROOT}."
        )
    listing = "\n".join(
        f"    {found}{'' if found.is_usable else '  -- missing ' + SWARM_HOST_EXE}"
        for found in installs
    )
    raise errors.GaeaInstallError.not_installed(
        f"Found these registered installs, but none of them has a usable "
        f"{SWARM_HOST_EXE}:\n{listing}"
    )


def install_for(executable: str) -> typing.Optional[GaeaInstall]:
    """The registered install an executable lives in, or None."""
    folder = os.path.normcase(os.path.normpath(os.path.dirname(executable)))
    for found in find_installs():
        if os.path.normcase(os.path.normpath(found.path)) == folder:
            return found
    return None
