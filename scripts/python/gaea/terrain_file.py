"""Reads the automation variables out of a Gaea .terrain file. Legacy .tor files are not JSON."""

import dataclasses
import json
import os
import typing

from gaea import errors

# A variable with no Type is a layer port, and its ExtraData says which kind. Gaea 2 only writes
# 1 and 2. Gaea 3 adds optional ports, which a build can run without.
INPUT_CODES = ("1", "3")
OUTPUT_CODES = ("2", "4")
OPTIONAL_CODES = ("3", "4")


@dataclasses.dataclass(frozen=True, order=True)
class GaeaVersion:
    major: int = 0
    minor: int = 0
    build: int = 0
    revision: int = 0

    @classmethod
    def from_string(cls, text: typing.Optional[str]) -> "GaeaVersion":
        parts = [int(part) if part.isdigit() else 0 for part in str(text or "").split(".")]
        return cls(*(parts + [0, 0, 0, 0])[:4])

    def __str__(self) -> str:
        return f"{self.major}.{self.minor}.{self.build}.{self.revision}"


@dataclasses.dataclass
class GaeaVariable:
    """One entry from Automation.Variables."""

    key: str
    name: str
    order: int = 0
    type_name: str = ""
    value: typing.Any = None
    extra_data: typing.Any = None
    tooltip: str = ""
    minimum: float = 0.0
    maximum: float = 1.0
    raw: typing.Dict[str, typing.Any] = dataclasses.field(default_factory=dict, repr=False)

    def _port_code(self) -> typing.Optional[str]:
        # Gaea writes ExtraData as a string or a bare number, depending on the version.
        return None if self.type_name else str(self.extra_data)

    @property
    def is_import_binding(self) -> bool:
        return self._port_code() in INPUT_CODES

    @property
    def is_export_binding(self) -> bool:
        return self._port_code() in OUTPUT_CODES

    @property
    def is_optional(self) -> bool:
        return self._port_code() in OPTIONAL_CODES

    @classmethod
    def from_raw(cls, key: str, raw: typing.Dict[str, typing.Any]) -> "GaeaVariable":
        return cls(
            key=key,
            name=raw.get("Name") or key,
            order=raw.get("Order") or 0,
            type_name=raw.get("Type") or "",
            value=raw.get("Value"),
            extra_data=raw.get("ExtraData"),
            tooltip=raw.get("Tooltip") or "",
            minimum=raw.get("Min", 0.0),
            maximum=raw.get("Max", 1.0),
            raw=raw,
        )


class TerrainFile:
    def __init__(self, path: str):
        if not os.path.isfile(path):
            raise errors.GaeaFileError.not_found(path, "terrain file")
        with open(path, "r", encoding="utf-8") as handle:
            try:
                document = json.load(handle)
            except json.JSONDecodeError as exc:
                raise errors.GaeaParseError.not_json(path, str(exc)) from exc

        assets = document.get("Assets")
        if not assets:
            raise errors.GaeaParseError.missing_key(path, "Assets", "at the top level")
        values = assets.get("$values") if isinstance(assets, dict) else None
        if not values:
            raise errors.GaeaParseError.missing_key(path, "$values", "inside 'Assets'")
        automation = values[0].get("Automation") if isinstance(values[0], dict) else None
        if not automation:
            raise errors.GaeaParseError.missing_key(path, "Automation", "inside the first asset")
        variables = automation.get("Variables")
        if not variables:
            raise errors.GaeaParseError.no_variables(path)

        self.path = path
        # Version is the version the file was created in and never changes. ModifiedVersion is
        # the one that last saved it.
        metadata = document.get("Metadata") or {}
        self.version = GaeaVersion.from_string(
            metadata.get("ModifiedVersion") or metadata.get("Version")
        )
        self.variables = sorted(
            (
                GaeaVariable.from_raw(key, raw)
                for key, raw in variables.items()
                if isinstance(raw, dict)
            ),
            key=lambda variable: variable.order,
        )
