"""Turns Gaea automation variables into Houdini parameters, and back again.

Parameter names are sanitized, so a parm's name can differ from its Gaea variable's. Anything
talking to Gaea must use gaea_name_for_parm(), not parm.name().
"""

import os
import re
import typing

import hou

from gaea import errors, install
from gaea.terrain_file import GaeaVariable, TerrainFile

PARMS_FOLDER = "gaea_generated_parms"
PARMS_FOLDER_LABEL = "Gaea Parameters"
BINDINGS_FOLDER = "gaea_generated_bindings"
BINDINGS_FOLDER_LABEL = "Gaea Layer Bindings"
GENERATED_FOLDERS = (
    (PARMS_FOLDER, PARMS_FOLDER_LABEL),
    (BINDINGS_FOLDER, BINDINGS_FOLDER_LABEL),
)
IMPORT_BINDING_LABEL = "To Gaea"
EXPORT_BINDING_LABEL = "From Gaea"

# Parm tags. The first holds the Gaea variable name; the second marks a binding the build can run
# without.
GAEA_NAME_TAG = "gaea_name"
GAEA_OPTIONAL_TAG = "gaea_optional"
OPTIONAL_LABEL_SUFFIX = " (optional)"

TERRAIN_PATH_ENV = "GAEA_TERRAIN_PATH"
GAEA_PRESET_FOLDER = os.path.join("Resources", "Houdini")
SHIPPED_TERRAIN_FOLDER = "$SIDEFXLABS/misc/gaea"

_BINDING_MENU_SCRIPT = """import terraintoolutils
return terraintoolutils.buildNameMenu(kwargs['node'], 0)"""

_CABLE_MENU_SCRIPT = """from gaea import parms
return parms.cable_menu(kwargs['node'])"""

_CABLE_CALLBACK = "kwargs['node'].hm().OnBindingChanged(kwargs)"

# The COP lists only the files it can build.
COP_TERRAIN_MENU_SCRIPT = """from gaea import parms, pipeline
return parms.terrain_menu(pipeline.COP_GAEA_MAJOR)"""

# HScript for the scene name, then the node path with "/" replaced by "_". The path is unique and
# survives a reload, unlike opid(). The scene name keeps versions saved side by side apart.
CACHE_ID_DEFAULT = '$HIPNAME/`substr(strreplace(opfullpath("."), "/", "_"), 1, 1000)`'

_INVALID_NAME_CHARS = re.compile(r"[^A-Za-z0-9_]+")
_REPEATED_UNDERSCORE = re.compile(r"_+")


class ParmType:
    """The Type strings Gaea writes, plus one for each binding direction."""

    DECORATION = "Decoration"
    CHOICE = "Choice"
    INT = "Int"
    BOOL = "Bool"
    FLOAT = "Float"
    RANGE = "Range"
    COLOR = "Color"
    RAMP = "Ramp"  # Unconfirmed: no terrain file with a ramp variable has been seen yet.
    IMPORT_BINDING = IMPORT_BINDING_LABEL
    EXPORT_BINDING = EXPORT_BINDING_LABEL


def sanitize_parm_name(
    name: str, used: typing.Optional[typing.Container[str]] = None, order: int = 0
) -> str:
    """A valid Houdini parm name for a Gaea variable name, made unique against 'used'."""
    cleaned = _INVALID_NAME_CHARS.sub("_", name or "")
    cleaned = _REPEATED_UNDERSCORE.sub("_", cleaned).rstrip("_")
    if not cleaned:
        cleaned = f"parm_{order}"
    if cleaned[0].isdigit():
        cleaned = f"_{cleaned}"
    if used is not None and cleaned in used:
        cleaned = f"{cleaned}_{order}"
    return cleaned


def gaea_name_for_parm(parm: hou.Parm) -> str:
    return parm.parmTemplate().tags().get(GAEA_NAME_TAG) or parm.name()


def is_optional_parm(parm: hou.Parm) -> bool:
    return parm.parmTemplate().tags().get(GAEA_OPTIONAL_TAG) == "1"


def gradient_to_ramp(gradient_data: typing.Any) -> hou.Ramp:
    """A colour ramp from Gaea GradientData: X, Y, Z are RGB and W is the position. An empty
    stop is black at 0."""
    if isinstance(gradient_data, dict):
        entries = gradient_data.get("$values", [])
    elif isinstance(gradient_data, (list, tuple)):
        entries = gradient_data
    else:
        entries = []

    stops = sorted(
        (
            (float(entry.get("W") or 0.0), tuple(float(entry.get(key) or 0.0) for key in "XYZ"))
            for entry in entries
            if isinstance(entry, dict)
        ),
        key=lambda stop: stop[0],
    )
    if not stops:
        stops = [(0.0, (0.0, 0.0, 0.0)), (1.0, (1.0, 1.0, 1.0))]
    return hou.Ramp(
        tuple(hou.rampBasis.Linear for _ in stops),
        tuple(position for position, _ in stops),
        tuple(color for _, color in stops),
    )


def ramp_to_gradient(ramp: hou.Ramp) -> typing.List[typing.Dict[str, float]]:
    return [
        {"X": float(red), "Y": float(green), "Z": float(blue), "W": float(position)}
        for position, (red, green, blue) in zip(ramp.keys(), ramp.values())
    ]


def parm_type_for(variable: GaeaVariable) -> str:
    if variable.is_import_binding:
        return ParmType.IMPORT_BINDING
    if variable.is_export_binding:
        return ParmType.EXPORT_BINDING
    if not variable.type_name:
        raise errors.GaeaParameterError.undefined_value(
            variable.name,
            f"It has no 'Type' and an unrecognised 'ExtraData' of {variable.extra_data!r}. "
            f"Expected '1' (a layer sent to Gaea), '2' (a layer returned by Gaea), or '3' / "
            f"'4' for optional ones.",
        )
    return variable.type_name


def _binding_template(variable: GaeaVariable, parm_name: str, cop: bool) -> hou.ParmTemplate:
    label = variable.name + (OPTIONAL_LABEL_SUFFIX if variable.is_optional else "")
    if cop:
        # The binding names a wire on the cable. Defaulting to the Gaea name means a cable with
        # matching wire names needs no setup.
        default = variable.name
    else:
        default = "" if variable.value is None else variable.value
    template = hou.StringParmTemplate(
        parm_name, label, 1, default_value=(default,), string_type=hou.stringParmType.Regular
    )
    template.setItemGeneratorScriptLanguage(hou.scriptLanguage.Python)
    template.setItemGeneratorScript(_CABLE_MENU_SCRIPT if cop else _BINDING_MENU_SCRIPT)
    template.setMenuType(hou.menuType.StringReplace)
    if cop:
        # The asset's inner Cable Unpack and Cable Pack follow this parm.
        template.setScriptCallback(_CABLE_CALLBACK)
    return template


def _value_template(variable: GaeaVariable, parm_name: str, parm_type: str) -> hou.ParmTemplate:
    value = variable.value
    label = variable.name

    if parm_type == ParmType.RAMP:
        if value is None:
            value = variable.raw.get("GradientData")
        return hou.RampParmTemplate(
            parm_name,
            label,
            hou.rampParmType.Color,
            default_value=len(gradient_to_ramp(value).keys()),
            default_basis=hou.rampBasis.Linear,
        )

    if value is None:
        raise errors.GaeaParameterError.undefined_value(
            variable.name, f"Gaea reported type '{parm_type}' but wrote no value for it."
        )

    if parm_type == ParmType.CHOICE:
        extra = variable.extra_data
        menu = extra.get("$values", []) if isinstance(extra, dict) else []
        if not menu:
            raise errors.GaeaParameterError.undefined_value(
                variable.name,
                "It is a Choice, but the file lists no options for it to choose between.",
            )
        return hou.MenuParmTemplate(
            parm_name,
            label,
            menu_items=tuple(menu),
            default_value=int(value or 0),
            menu_type=hou.menuType.Normal,
        )
    if parm_type == ParmType.BOOL:
        return hou.ToggleParmTemplate(parm_name, label, default_value=bool(value))
    if parm_type == ParmType.FLOAT:
        template = hou.FloatParmTemplate(parm_name, label, 1, default_value=(float(value),))
    elif parm_type == ParmType.INT:
        template = hou.IntParmTemplate(parm_name, label, 1, default_value=(int(value),))
    elif parm_type in (ParmType.RANGE, ParmType.COLOR):
        is_color = parm_type == ParmType.COLOR
        wanted, keys = ("Color", "RGB") if is_color else ("Float2", "XY")
        type_name = value.get("$type", "") if isinstance(value, dict) else ""
        if wanted not in type_name:
            raise errors.GaeaParameterError.unsupported_type(variable.name, type_name or parm_type)
        template = hou.FloatParmTemplate(
            parm_name,
            label,
            len(keys),
            # Gaea leaves out components that are 0.
            default_value=tuple(float(value.get(key, 0.0)) for key in keys),
        )
        if is_color:
            template.setLook(hou.parmLook.ColorSquare)
            template.setNamingScheme(hou.parmNamingScheme.RGBA)
    else:
        raise errors.GaeaParameterError.unsupported_type(variable.name, parm_type)

    template.setMinValue(variable.minimum)
    template.setMaxValue(variable.maximum)
    template.setMaxIsStrict(True)
    return template


def parm_template_for(
    variable: GaeaVariable, parm_name: str, cop: bool = False
) -> hou.ParmTemplate:
    """The parm for one variable that is not a Decoration. A layer binding names a volume on the
    SOP and a cable wire on the COP."""
    parm_type = parm_type_for(variable)
    if parm_type in (ParmType.IMPORT_BINDING, ParmType.EXPORT_BINDING):
        template = _binding_template(variable, parm_name, cop)
    else:
        template = _value_template(variable, parm_name, parm_type)

    template.setHelp(variable.tooltip)
    template.setScriptCallbackLanguage(hou.scriptLanguage.Python)
    tags = dict(template.tags())
    tags[GAEA_NAME_TAG] = variable.name
    if variable.is_optional:
        tags[GAEA_OPTIONAL_TAG] = "1"
    template.setTags(tags)
    return template


def cache_id_template() -> hou.StringParmTemplate:
    """The Cache ID parm both assets carry."""
    template = hou.StringParmTemplate(
        "cache_id", "Cache ID", 1, default_value=(CACHE_ID_DEFAULT,)
    )
    template.setHelp(
        "The folder inside the Cache Directory that this node caches in. Defaults to the scene's "
        "name and the node's path, so no two Gaea nodes, and no two versions of a scene, share a "
        "cache; give two nodes the same ID only to make them."
    )
    return template


def _saved_before(path: str, major: int) -> bool:
    """A file that cannot be read stays listed, so that picking it reports why."""
    try:
        return TerrainFile(path).version.major < major
    except (errors.GaeaError, ValueError):
        return False


def terrain_menu(minimum_major: int = 0) -> typing.List[str]:
    """Token/label pairs for the .terrain files in the folders GAEA_TERRAIN_PATH lists, then the
    presets each installed Gaea ships for Houdini, then the samples shipped with Labs, leaving out
    files last saved by a Gaea older than minimum_major. Tokens keep the folder as written, so a
    scene that picked one still finds it once $SIDEFXLABS points at another Labs install."""
    menu = []
    seen_paths = set()
    seen_labels = set()
    try:
        presets = [os.path.join(found.path, GAEA_PRESET_FOLDER) for found in install.find_installs()]
    except errors.GaeaPlatformError:
        presets = []
    folders = (os.environ.get(TERRAIN_PATH_ENV, "").split(os.pathsep) + presets
               + [SHIPPED_TERRAIN_FOLDER])
    for folder in folders:
        folder = folder.strip()
        try:
            names = sorted(os.listdir(os.path.expandvars(folder))) if folder else []
        except OSError:
            continue
        for name in names:
            path = os.path.join(folder, name).replace(os.sep, "/")
            expanded = os.path.expandvars(path)
            key = os.path.normcase(os.path.normpath(expanded))
            if not name.lower().endswith(".terrain") or key in seen_paths:
                continue
            seen_paths.add(key)
            if minimum_major and _saved_before(expanded, minimum_major):
                continue
            label = os.path.splitext(name)[0]
            if label in seen_labels:
                label = f"{label}  ({os.path.dirname(path)})"
            seen_labels.add(label)
            menu.extend((path, label))
    return menu


def cable_menu(node: hou.Node) -> typing.List[str]:
    """Token/label pairs for the wires on the cable feeding a COP."""
    names = set()
    for connection in node.inputConnections():
        try:
            cable = connection.inputNode().cable(connection.outputIndex())
        except (hou.Error, AttributeError, TypeError):
            continue
        if cable is not None:
            names.update(name for name in cable.wireNames() if name)

    menu = []
    for name in sorted(names):
        menu.extend((name, name))
    return menu


def build_parm_template_group(
    node: hou.Node, terrain: TerrainFile, cop: bool = False
) -> hou.ParmTemplateGroup:
    """Replaces the node's generated folders with parms for the terrain file's variables."""
    group = node.parmTemplateGroup()
    for folder_name, label in GENERATED_FOLDERS:
        existing = group.find(folder_name)
        if existing:
            group.remove(existing)
        group.append(hou.FolderParmTemplate(folder_name, label, folder_type=hou.folderType.Simple))

    used_names: typing.Set[str] = set()
    section = "General"
    for variable in terrain.variables:
        if variable.type_name == ParmType.DECORATION:
            if variable.value == "StartGroup":
                section = variable.name or section
            continue

        parm_name = sanitize_parm_name(variable.name, used_names, variable.order)
        used_names.add(parm_name)
        template = parm_template_for(variable, parm_name, cop)

        if variable.is_import_binding:
            root, label = BINDINGS_FOLDER, IMPORT_BINDING_LABEL
        elif variable.is_export_binding:
            root, label = BINDINGS_FOLDER, EXPORT_BINDING_LABEL
        else:
            root, label = PARMS_FOLDER, section

        folder_name = sanitize_parm_name(f"folder_{label.lower()}")
        if not group.find(folder_name):
            group.appendToFolder(
                group.find(root),
                hou.FolderParmTemplate(folder_name, label, folder_type=hou.folderType.Simple),
            )
        group.appendToFolder(group.find(folder_name), template)

    node.setParmTemplateGroup(group)
    return group
