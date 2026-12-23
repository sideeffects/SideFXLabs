"""Errors raised by the Gaea plugin."""

import os

import hou

SUPPORTED_TERRAIN_RESOLUTIONS = [512, 1024, 2048, 4096, 8192]

_RESOLUTIONS = ", ".join(str(resolution) for resolution in SUPPORTED_TERRAIN_RESOLUTIONS)


class GaeaError(hou.NodeError):
    """An error whose message is written for the user. Anything else is a bug."""


class GaeaPlatformError(GaeaError):
    def __init__(self):
        super().__init__(
            "Gaea is only available on Windows, so this node cannot run on the current "
            "platform."
        )


class GaeaInstallError(GaeaError):
    @classmethod
    def not_installed(cls, detail: str = ""):
        return cls(
            "Gaea is not installed on this machine, or could not be found."
            + (f"\n  {detail}" if detail else "")
        )

    @classmethod
    def cop_needs_gaea3(cls, found: str, custom: bool = False):
        where = f"is set to use {found}" if custom else f"found only {found}"
        return cls(
            f"The Gaea COP needs Gaea 3, and this node {where}.\n"
            f"  Install Gaea 3, or use the Gaea Terrain Processor SOP, which also works with "
            f"Gaea 2."
        )

    @classmethod
    def registry(cls, key_path: str, detail: str = ""):
        return cls(
            f"Could not read the Gaea install location from the registry.\n"
            f"  Looked in: {key_path}" + (f"\n  {detail}" if detail else "")
        )


class GaeaLicenseError(GaeaError):
    @classmethod
    def from_exit_code(cls, code: int):
        """None if the exit code is not a licensing one."""
        if code == 666:
            return cls(
                "Gaea has run into a licensing issue. If you have not yet activated your "
                "license, please do so now."
            )
        if code == 6666:
            return cls(
                "This plugin needs at least a professional Gaea license. Please consult "
                "the Gaea documentation for more information."
            )
        return None


class GaeaBuildError(GaeaError):
    @classmethod
    def from_exit_code(cls, code: int, log_path: str = "", said: str = ""):
        return cls(
            "Gaea reported an error while building.\n"
            + (f"  Gaea said: {said}\n" if said else "")
            + f"  SwarmHost exited with code {code}."
            + (f"\n  Log: {log_path}" if log_path else "")
        )

    @classmethod
    def timed_out(cls, seconds: float, log_path: str = ""):
        return cls(
            f"Gaea did not finish within {seconds / 60:.0f} minutes and was stopped.\n"
            f"  If your terrain legitimately takes longer, raise the timeout."
            + (f"\n  Log: {log_path}" if log_path else "")
        )

    @classmethod
    def service_died(cls, code: int, said: str = ""):
        return cls(
            f"Gaea SwarmHost stopped immediately after starting (exit code {code}).\n"
            + (f"  Gaea said: {said}\n" if said else "")
            + "  Check that Gaea runs on its own, and that its license is activated."
        )

    @classmethod
    def outputs_not_written(cls, names, log_path: str = ""):
        listing = ", ".join(f"'{name}'" for name in names)
        which = "it is" if len(names) == 1 else "each is"
        return cls(
            f"Gaea finished the build but did not write {listing}.\n"
            f"  In the terrain file, check that {which} bound to an Export node."
            + (f"\n  Log: {log_path}" if log_path else "")
        )

    @classmethod
    def service_timeout(cls, seconds: float):
        return cls(
            f"Gaea SwarmHost did not start within {seconds:.0f} seconds.\n"
            f"  Check that Gaea is installed correctly."
        )


class GaeaCancelled(GaeaError):
    def __init__(self):
        super().__init__(
            "The Gaea cook was cancelled, so no results were written. Cook the node again "
            "to build it."
        )


class GaeaFileError(GaeaError):
    @classmethod
    def not_found(cls, path: str, what: str = "file"):
        return cls(f"The Gaea {what} does not exist. Please check the path.\n  {path}")

    @classmethod
    def needs_gaea3(cls, path: str, version):
        saved = (
            f"was last saved in Gaea {version.major}.{version.minor}"
            if version.major else "does not say which version of Gaea saved it"
        )
        return cls(
            f"The Gaea COP builds Gaea 3 terrain files only, and this one {saved}.\n"
            f"  Open it in Gaea 3 and save it, or use the Gaea Terrain Processor SOP, which "
            f"reads Gaea 2.2 files too.\n"
            f"  {path}"
        )


class GaeaParseError(GaeaFileError):
    def __init__(self, path: str, what: str, hint: str = ""):
        message = f"Could not read the Gaea terrain file '{os.path.basename(path)}'.\n  {what}"
        if hint:
            message += f"\n  {hint}"
        message += f"\n  Full path: {path}"
        super().__init__(message)

    @classmethod
    def missing_key(cls, path: str, key: str, where: str):
        return cls(
            path,
            f"Expected '{key}' {where}, but it was not present.",
            "The file may be truncated, or saved by a Gaea version this plugin does not "
            "understand yet. Try re-saving it from Gaea.",
        )

    @classmethod
    def not_json(cls, path: str, detail: str):
        return cls(
            path,
            f"The file is not valid JSON: {detail}",
            "Legacy .tor files are not JSON and are handled by the older Labs Gaea TOR "
            "Processor node instead.",
        )

    @classmethod
    def no_variables(cls, path: str):
        return cls(
            path,
            "The file parsed correctly but exposes no automation variables.",
            "In Gaea, mark the parameters and ports you want to drive from Houdini as "
            "automation variables, then re-save.",
        )


class GaeaLayerError(GaeaError):
    @classmethod
    def no_valid_layers(cls):
        return cls(
            "No Heightfield layers were found on the input geometry. Gaea needs at least "
            "one Heightfield, or a layer named 'mask', to process."
        )

    @classmethod
    def unbound(cls, parm_name: str):
        return cls(
            f"A Gaea layer binding has not been set.\n"
            f"  '{parm_name}' has no layer assigned. Check the Gaea Layer Bindings tab."
        )

    @classmethod
    def not_square(cls, name: str, resolution):
        return cls(
            f"Gaea only supports square Heightfields.\n"
            f"  Layer '{name}' is {resolution[0]}x{resolution[1]}."
        )

    @classmethod
    def unsupported_resolution(cls, name: str, resolution: int):
        return cls(
            f"Gaea only supports these Heightfield resolutions: {_RESOLUTIONS}.\n"
            f"  Layer '{name}' is {resolution}x{resolution}."
        )

    @classmethod
    def missing_volume(cls, name: str, available):
        listing = ", ".join(str(a) for a in sorted(available) if a) or "(none)"
        return cls(
            f"The layer '{name}' was not found on the input.\n"
            f"  Available layers: {listing}"
        )

    @classmethod
    def too_many_ports(cls, direction: str, needed: int, available: int, names):
        listing = ", ".join(names)
        return cls(
            f"This terrain file needs {needed} {direction} layers, which is more than this node "
            f"can carry ({available}).\n"
            f"  Layers: {listing}\n"
            f"  The limit is how many wires the node unpacks and packs internally, not anything "
            f"about Gaea. Please report this so it can be raised.\n"
            f"  The SOP version has no such limit."
        )

    @classmethod
    def missing_wire(cls, gaea_name: str, wire: str):
        return cls(
            f"The incoming cable has no layer named '{wire}'.\n"
            f"  Gaea needs it for '{gaea_name}'. Check the Gaea Layer Bindings tab, or the "
            f"layer names on the Cable Pack feeding this node."
        )

    @classmethod
    def unsupported_network_resolution(cls, width: int, height: int):
        return cls(
            f"With no input connected this node generates its terrain at the Copernicus "
            f"network's resolution, and Gaea cannot build at that size.\n"
            f"  The network is {width}x{height}. Gaea needs a square one of: {_RESOLUTIONS}.\n"
            f"  Change it with Set Resolution on the Copernicus network."
        )

    @classmethod
    def no_network_resolution(cls):
        return cls(
            "The Copernicus network this node lives in could not be found, so there is no "
            "resolution to generate at.\n"
            "  Connect a layer to the input instead."
        )

    @classmethod
    def mismatched_resolutions(cls, sizes):
        listing = ", ".join(f"{name} is {size}x{size}" for name, size in sizes)
        return cls(
            f"Gaea builds every layer at one resolution, but the inputs disagree.\n"
            f"  {listing}"
        )

    @classmethod
    def missing_cache(cls, path: str):
        return cls(
            f"The node cache is missing or incomplete. Please recook this node.\n"
            f"  Expected: {path}.graw and .meta"
        )

    @classmethod
    def wrong_size(cls, name: str, got: int, expected: int, resolution: int):
        return cls(
            f"The data Gaea returned for '{name}' is the wrong size.\n"
            f"  Got {got:,} values, expected {expected:,} "
            f"for {resolution}x{resolution}."
        )


class GaeaParameterError(GaeaError):
    @classmethod
    def no_parameters(cls):
        return cls(
            "No Gaea parameters have been generated yet.\n"
            "  Pick a terrain file, or press Generate Parameters, before cooking."
        )

    @classmethod
    def unsupported_type(cls, name: str, type_name: str):
        return cls(
            f"The Gaea parameter '{name}' has type '{type_name}', which this plugin cannot "
            f"represent as a Houdini parameter yet.\n"
            f"  Please report this, including the .terrain file, so support can be added."
        )

    @classmethod
    def undefined_value(cls, name: str, detail: str = ""):
        return cls(
            f"The Gaea parameter '{name}' has no usable value."
            + (f"\n  {detail}" if detail else "")
        )
