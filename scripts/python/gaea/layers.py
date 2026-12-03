"""Layers exchanged with Gaea, and the .graw / .meta files that carry them.

Layer data is always float32. Writing float data into any other storage type corrupts it: Fixed8
turns a 0..1 gradient into 0 and 1/255, and the Int types truncate. Each layer carries its own value
range, because Gaea reads the .meta Min/Max to interpret the pixels.
"""

import json
import os
import typing

import numpy as np

import hou

from gaea import errors

GRAW_DTYPE = np.float32
COP_STORAGE = hou.imageLayerStorageType.Float32


class RenderIntent:
    """The .meta RenderIntent. Gaea writes Default back for a layer Houdini sent as Heightfield."""

    HEIGHT = "Heightfield"
    MASK = "Mask"
    COLOR = "Color"
    DEFAULT = "Default"


COP_TYPE_INFO = {
    RenderIntent.DEFAULT: hou.imageLayerTypeInfo.Height,
    RenderIntent.HEIGHT: hou.imageLayerTypeInfo.Height,
    RenderIntent.MASK: hou.imageLayerTypeInfo.Mask,
    RenderIntent.COLOR: hou.imageLayerTypeInfo.Color,
}

# The Volume SOP's Border Type menu index for Streak.
STREAK_BORDER = 2


class Layer:
    """One layer's pixels, interleaved when channels > 1 as in a .graw and a COP layer."""

    def __init__(
        self,
        name: str,
        data,
        resolution: int,
        channels: int = 1,
        intent: str = RenderIntent.HEIGHT,
        value_range=None,
    ):
        self.name = name
        self.data = np.ascontiguousarray(data, dtype=GRAW_DTYPE).ravel()
        self.resolution = resolution
        self.channels = channels
        self.intent = intent
        if value_range is None:
            value_range = (self.data.min(), self.data.max())
        self.minimum, self.maximum = float(value_range[0]), float(value_range[1])
        if self.maximum <= self.minimum:
            self.maximum = self.minimum + 1.0

    def channel(self, index: int) -> np.ndarray:
        return self.data[index :: self.channels]


def common_resolution(sizes: typing.Sequence[typing.Tuple[str, int, int]]) -> int:
    """The resolution a set of (name, width, height) layers share, if Gaea can build at it."""
    for name, width, height in sizes:
        if width != height:
            raise errors.GaeaLayerError.not_square(name, (width, height))
        if width not in errors.SUPPORTED_TERRAIN_RESOLUTIONS:
            raise errors.GaeaLayerError.unsupported_resolution(name, width)
    if len({width for _, width, _ in sizes}) > 1:
        raise errors.GaeaLayerError.mismatched_resolutions(
            [(name, width) for name, width, _ in sizes]
        )
    return sizes[0][1]


def write_layer(layer: Layer, path: str) -> None:
    """Writes path.graw and path.meta."""
    # A colour's range must be 0-1. Given any other range, Gaea re-stretches all three channels by
    # the red channel's own min/max, which darkened colours and turned uniform ones black.
    if layer.intent == RenderIntent.COLOR:
        minimum, maximum = 0.0, 1.0
    else:
        minimum, maximum = layer.minimum, layer.maximum
    with open(path + ".graw", "wb") as out:
        out.write(layer.data.tobytes())
    with open(path + ".meta", "w", encoding="utf-8") as out:
        json.dump(
            {
                "$id": "1",
                "Resolution": str(layer.resolution),
                "Channels": str(layer.channels),
                "RenderIntent": layer.intent,
                "Min": minimum,
                "Max": maximum,
            },
            out,
            indent=4,
        )


def layer_exists(path: str) -> bool:
    return os.path.isfile(path + ".graw") and os.path.isfile(path + ".meta")


def read_layer(path: str, name: str) -> Layer:
    """Reads path.graw and path.meta."""
    if not layer_exists(path):
        raise errors.GaeaLayerError.missing_cache(path)

    with open(path + ".meta", "r", encoding="utf-8") as handle:
        meta = json.load(handle)
    resolution = int(meta.get("Resolution", 0))
    channels = int(meta.get("Channels", 1))
    intent = meta.get("RenderIntent", RenderIntent.DEFAULT)

    with open(path + ".graw", "rb") as handle:
        data = np.frombuffer(handle.read(), dtype=GRAW_DTYPE)
    expected = resolution * resolution * channels
    if data.size != expected:
        raise errors.GaeaLayerError.wrong_size(name, data.size, expected, resolution)

    # Gaea writes Min/Max back as strings, and sometimes not at all.
    value_range = None
    if meta.get("Min") is not None and meta.get("Max") is not None:
        value_range = (float(meta["Min"]), float(meta["Max"]))
    return Layer(name, data, resolution, channels, intent, value_range)


def layer_from_image(name: str, image: hou.ImageLayer) -> Layer:
    channels = image.channelCount()
    resolution = image.bufferResolution()[0]
    data = np.frombuffer(image.allBufferElements(COP_STORAGE, channels), dtype=GRAW_DTYPE)
    intent = RenderIntent.COLOR if channels == 3 else RenderIntent.HEIGHT
    value_range = (
        min(image.computeMin(c) for c in range(channels)),
        max(image.computeMax(c) for c in range(channels)),
    )
    return Layer(name, data, resolution, channels, intent, value_range)


def image_from_layer(layer: Layer) -> hou.ImageLayer:
    image = hou.ImageLayer()
    image.setChannelCount(layer.channels)
    image.setStorageType(COP_STORAGE)
    image.setTypeInfo(COP_TYPE_INFO.get(layer.intent, hou.imageLayerTypeInfo.Raw))
    # A new ImageLayer is 1x1. The data window sizes the buffer, and the display window is what the
    # viewport frames: left at 1x1 it shows a one-pixel crop.
    image.setDataWindow(0, 0, layer.resolution, layer.resolution)
    image.setDisplayWindow(0, 0, layer.resolution, layer.resolution)
    image.setAllBufferElements(layer.data.tobytes(), COP_STORAGE, layer.channels)
    return image


class SopLayers:
    """The heightfield volumes on a SOP's geometry. A binding names one volume, or three for RGB."""

    def __init__(self, geometry: hou.Geometry):
        self.geometry = geometry
        self._refresh()
        terrain = [
            (name, prim)
            for name, prim in zip(self._names, self._prims)
            if isinstance(prim, hou.Volume) and (prim.isHeightField() or name == "mask")
        ]
        if not terrain:
            raise errors.GaeaLayerError.no_valid_layers()
        self.resolution = common_resolution(
            [(name, *prim.resolution()[:2]) for name, prim in terrain]
        )
        self._transform = terrain[0][1].intrinsicValue("transform")

    def _refresh(self) -> None:
        self._prims = list(self.geometry.prims())
        attrib = self.geometry.findPrimAttrib("name")
        self._names = [prim.attribValue(attrib) if attrib else "" for prim in self._prims]

    def _volume(self, name: str) -> hou.Volume:
        if name not in self._names:
            raise errors.GaeaLayerError.missing_volume(name, self._names)
        return self._prims[self._names.index(name)]

    def has(self, binding: str) -> bool:
        names = binding.split()
        return bool(names) and all(name in self._names for name in names)

    def read(self, binding: str, name: str) -> Layer:
        volumes = [self._volume(volume_name) for volume_name in binding.split()]
        if len(volumes) == 3:
            planes = [np.frombuffer(v.allVoxelsAsString(), dtype=GRAW_DTYPE) for v in volumes]
            data, channels, intent = np.stack(planes, axis=1), 3, RenderIntent.COLOR
        else:
            data = np.frombuffer(volumes[0].allVoxelsAsString(), dtype=GRAW_DTYPE)
            channels, intent = 1, RenderIntent.HEIGHT
        value_range = (
            min(volume.volumeMin() for volume in volumes),
            max(volume.volumeMax() for volume in volumes),
        )
        resolution = volumes[0].resolution()[0]
        return Layer(name, data, resolution, channels, intent, value_range)

    def write(self, layer: Layer, binding: str) -> None:
        """Writes into the named volumes, creating them as needed. A colour bound to one name goes
        to name.r, name.g and name.b."""
        names = binding.split()
        if layer.channels != 3:
            names = names[:1]
        elif len(names) != 3:
            names = [f"{names[0]}.{component}" for component in "rgb"]
        for index, name in enumerate(names):
            volume = self._volume(name) if name in self._names else self._create(name, layer)
            volume.setAllVoxelsFromString(np.ascontiguousarray(layer.channel(index)))

    def _create(self, name: str, layer: Layer) -> hou.Volume:
        verb = hou.sopNodeTypeCategory().nodeVerbs()["volume"]
        verb.setParms(
            {
                "components": 1,
                "name": name,
                "samplediv": self.resolution,
                "twod": 1,
                # A layer is one voxel thick. With the default constant border, sampling it at a
                # terrain point above or below that slab reads 0.
                "volborder": STREAK_BORDER,
            }
        )
        holder = hou.Geometry()
        verb.execute(holder, [])
        created = holder.prims()[0]
        created.setIntrinsicValue("transform", self._transform)
        is_mask = layer.intent in (RenderIntent.MASK, RenderIntent.COLOR)
        created.setIntrinsicValue("volumevisualmode", "smoke" if is_mask else "heightfield")
        self.geometry.merge(holder)
        self._refresh()
        return self._volume(name)
