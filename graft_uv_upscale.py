"""Detached, bounded texture enlargement before the empty-UV graft attempts.

The original-position strategy matches each UV-driven slot to its largest
source width/height. The movement strategy retains Main sizes and matches only
auxiliary pixel ratios by default. Optional relocation variants use smaller
donor maps. Source objects, normal-driven MatCap textures and UVs stay intact.
"""
import copy
from dataclasses import replace
from fractions import Fraction
from types import SimpleNamespace

from graft_texture_atlas import (
    AtlasCompatibilityError, AtlasTexture, _check_profiles, _decode_default,
    _mip_images, _pairs, _texture, _texture_key,
)


class ReceiverMapsLocked(AtlasCompatibilityError):
    """A donor map needs more texels than the unchangeable receiver map has.

    ``slot``, ``part`` and ``head`` (donor and receiver map sizes) say which map
    and by how much; ``part_main``/``head_main`` are their Main sizes when the
    maps are compared by texel density (relocation), otherwise None.
    """

    def __init__(self, slot, part, head, part_main=None, head_main=None):
        self.slot, self.part, self.head = slot, tuple(part), tuple(head)
        self.part_main = tuple(part_main) if part_main else None
        self.head_main = tuple(head_main) if head_main else None
        size = lambda value: f"{value[0]}×{value[1]}"  # noqa: E731
        if self.part_main:
            detail = (f"{size(self.part)} for a {size(self.part_main)} main texture, while the receiver keeps "
                      f"{size(self.head)} for {size(self.head_main)}")
        else:
            detail = f"{size(self.part)}, while the receiver keeps {size(self.head)}"
        super().__init__(f"{slot} of the donor needs {detail}; receiver maps are not enlarged.")


def _chain_bytes(width, height, count):
    return sum(max(1, width >> level) * max(1, height >> level) * 4
               for level in range(count))


class _ResizedTexture:
    """Read-only Texture2D/ObjectReader view, decoded only after UV validation."""

    def __init__(self, template, size, count, mip_shift, decoder):
        self.template, self.size, self.count = template, size, count
        self.mip_shift, self.decoder, self._payload = mip_shift, decoder, None

    def __getattr__(self, name):
        return getattr(self.template, name)

    def _pixels(self):
        if self._payload is None:
            from PIL import Image
            originals = _mip_images(self.template, self.decoder)
            payload = bytearray()
            for level in range(self.count):
                # A 2x enlargement needs source mip 0 at output levels 0 and 1,
                # then source mip 1 at level 2. Copying mip N to N would make
                # implicit shader LOD select a coarser authored image too soon.
                source_level = max(0, level - self.mip_shift)
                original = originals[min(source_level, len(originals) - 1)]
                size = tuple(max(1, axis >> level) for axis in self.size)
                method = Image.Resampling.BOX if any(after < before for after, before in zip(size, original.size)) else Image.Resampling.NEAREST
                resized = original if original.size == size else original.resize(size, method)
                payload.extend(resized.transpose(Image.Transpose.FLIP_TOP_BOTTOM).tobytes())
            self._payload = bytes(payload)
        return self._payload

    def read(self):
        original = self.template.read()
        return SimpleNamespace(
            m_Name=original.m_Name, m_Width=self.size[0], m_Height=self.size[1],
            m_TextureFormat=4, m_MipCount=self.count, m_ImageCount=1, m_TextureDimension=2,
            m_CompleteImageSize=_chain_bytes(*self.size, self.count),
            m_TextureSettings=original.m_TextureSettings,
            m_ColorSpace=getattr(original, "m_ColorSpace", 1), m_StreamData=None,
            image_data=b"", object_reader=getattr(original, "object_reader", None),
            get_image_data=self._pixels,
        )

    def read_typetree(self):
        tree = copy.deepcopy(self.template.read_typetree())
        payload = self._pixels()
        tree.update(m_Width=self.size[0], m_Height=self.size[1], m_TextureFormat=4,
                    m_MipCount=self.count, m_CompleteImageSize=len(payload))
        tree["image data"] = payload
        tree["m_StreamData"] = {"offset": 0, "size": 0, "path": ""}
        if "m_MipMap" in tree:
            tree["m_MipMap"] = self.count > 1
        if "m_StreamingMipmaps" in tree:
            tree["m_StreamingMipmaps"] = False
        return tree


def prepare_upscaled_sources(sources, *, image_decoder, max_pixels, max_total_bytes,
                             preserve_main=False, fixed_receiver=False, donor_divisor=1, fit_receiver=False):
    """Return enlarged source views, diagnostics and their reserved byte budget.

    With ``preserve_main``, Main images stay native and auxiliary maps are
    enlarged only enough to share the same texel-density ratio to Main across
    sources. Each relocated map also uses the receiver's mipmapping policy:
    missing donor mips are built from its base image, and unneeded levels are
    omitted from the detached view.
    With ``fixed_receiver`` the receiver (source 0) keeps every map at its own
    size; only smaller donor maps are enlarged to match it, and a donor map
    that needs more texels raises ReceiverMapsLocked (nothing is downscaled).
    ``fit_receiver`` also keeps the receiver size and allows larger donor maps
    to be reduced to match it.
    Returns None when no enlargement is necessary. Unsupported combinations
    raise AtlasCompatibilityError before decoding or changing any Unity object.
    Full authored mip chains require an isotropic power-of-two enlargement so
    their authored mip selection can be shifted exactly, rather than regenerated.
    """
    fixed_receiver = fixed_receiver or fit_receiver
    slots, _ = _check_profiles(sources, [])
    main_sizes = resized_main = None
    if preserve_main:
        main_objects = [_texture(source, "_MainTex") for source in sources]
        if any(obj is None for obj in main_objects):
            raise AtlasCompatibilityError("every source needs its native Main texture")
        main_sizes = [_texture_key(obj)[:2] for obj in main_objects]
        resized_main = main_sizes[:1] + [
            tuple(max(1, axis // donor_divisor) for axis in size) for size in main_sizes[1:]]
    plans, normalized_bytes, receiver_bytes = [], 0, 0
    largest_original, reserved = 0, 0
    # Island groups repeat one donor material. Each distinct texture object and
    # size is read, budgeted and enlarged once, then shared by those sources.
    key_cache, counted, view_ids = {}, set(), {}
    def texture_key(obj):
        if id(obj) not in key_cache:
            key_cache[id(obj)] = (obj, _texture_key(obj))
        return key_cache[id(obj)][1]
    for slot in slots:
        objects = [_texture(source, slot) for source in sources]
        if any(obj is None for obj in objects):
            raise AtlasCompatibilityError(slot + " needs a local texture on every source for enlargement")
        keys = [texture_key(obj) for obj in objects]
        if not preserve_main:
            sizes = [keys[0][:2] if fixed_receiver else
                     (max(key[0] for key in keys), max(key[1] for key in keys))] * len(sources)
        elif slot == "_MainTex":
            sizes = resized_main
        else:
            density = [Fraction(keys[0][axis], main_sizes[0][axis]) if fixed_receiver or donor_divisor > 1 else
                       max(Fraction(key[axis], main[axis]) for key, main in zip(keys, main_sizes))
                       for axis in (0, 1)]
            exact_sizes = [tuple(main[axis] * density[axis] for axis in (0, 1)) for main in resized_main]
            if any(value.denominator != 1 for size in exact_sizes for value in size):
                raise AtlasCompatibilityError(slot + " cannot share the Main pixel ratio at integer texture dimensions")
            sizes = [tuple(int(value) for value in size) for size in exact_sizes]
        if fixed_receiver and donor_divisor == 1 and not fit_receiver:
            for index, (key, size) in enumerate(zip(keys, sizes)):
                if key[0] > size[0] or key[1] > size[1]:
                    density = preserve_main and slot != "_MainTex"
                    raise ReceiverMapsLocked(slot, key[:2], keys[0][:2],
                                             main_sizes[index] if density else None,
                                             main_sizes[0] if density else None)
        for key in keys:
            if key[4:6] != keys[0][4:6] or key[5][1] > 1:
                raise AtlasCompatibilityError(slot + " sampler/color-space settings are incompatible")
            if not preserve_main and (key[3] > 1) != (keys[0][3] > 1):
                raise AtlasCompatibilityError(slot + " mipmapping policies differ")
            if key[3] not in (1, max(key[:2]).bit_length()):
                raise AtlasCompatibilityError(slot + " has an unsupported partial authored mip chain")
        for index, (obj, key, (width, height)) in enumerate(zip(objects, keys, sizes)):
            if width > 4096 or height > 4096 or width * height > max_pixels:
                raise AtlasCompatibilityError(slot + " enlargement exceeds the configured pixel budget or dimension limit")
            mipmapped = (keys[0] if preserve_main else key)[3] > 1
            count = max(width, height).bit_length() if mipmapped else 1
            size_bytes = _chain_bytes(width, height, count)
            first_use = (id(obj), width, height) not in counted
            counted.add((id(obj), width, height))
            if first_use:
                normalized_bytes += size_bytes
            if index == 0:
                receiver_bytes += size_bytes
            old_width, old_height, _, old_count = key[:4]
            largest_original = max(largest_original, _chain_bytes(old_width, old_height, old_count))
            if (old_width, old_height, old_count) == (width, height, count):
                continue
            shift = 0
            if count > 1 and old_count > 1:
                shift = max(width, height).bit_length() - max(old_width, old_height).bit_length()
                expected = tuple(axis << shift if shift >= 0 else max(1, axis >> -shift)
                                 for axis in (old_width, old_height))
                if (width, height) != expected:
                    raise AtlasCompatibilityError(slot + " authored mip resizing requires a uniform power-of-two scale")
            plans.append((index, slot, obj, (width, height), count, shift))
            if first_use:
                reserved += size_bytes
    if not plans:
        return None
    # Reserve lazy expanded payloads in addition to the reuse baker's decoded
    # arrays/output. Include bytearray->bytes copies and the original mip decode.
    if normalized_bytes + receiver_bytes + reserved * 2 + largest_original > max_total_bytes:
        raise AtlasCompatibilityError("texture enlargement and UV reuse exceed the memory budget")
    enlarged = [replace(source, tree=copy.deepcopy(source.tree), objects=dict(source.objects)) for source in sources]
    messages, target_views = [], {}
    decoder = image_decoder or _decode_default
    lowest = min([0, *(pid for source in sources for pid in source.objects)])
    for index, slot, obj, size, count, shift in plans:
        source = enlarged[index]
        identity = (id(obj), size, count, shift)
        if identity not in view_ids:
            lowest -= 1
            view_ids[identity] = (lowest, _ResizedTexture(obj, size, count, shift, decoder))
            old = obj.read()
            if size == (old.m_Width, old.m_Height):
                messages.append(f"{source.name}: matched {slot} to the receiver's mipmapping policy at its original resolution.")
            elif size[0] < old.m_Width or size[1] < old.m_Height:
                use = "to match receiving texels" if fit_receiver else "before UV relocation"
                messages.append(f"{source.name}: reduced {slot} from {old.m_Width}x{old.m_Height} to {size[0]}x{size[1]} {use}.")
            else:
                messages.append(f"{source.name}: enlarged {slot} from {old.m_Width}x{old.m_Height} to {size[0]}x{size[1]} for UV reuse with nearest pixels and no padding.")
        path_id, view = view_ids[identity]
        source.objects[path_id] = view
        env = _pairs(source.tree, "m_TexEnvs")[slot]
        env["m_Texture"] = {"m_FileID": 0, "m_PathID": path_id}
        if index == 0:
            target_views[slot] = view
    return enlarged, messages, reserved, target_views


def finish_upscaled_reuse(baked, messages, target_views):
    """Keep enlarged receiver maps even if normalized sources became identical."""
    if baked.identity and target_views:
        for slot, view in target_views.items():
            baked.textures[slot] = AtlasTexture(view.read_typetree(), view.template,
                                              *view.size, view.count)
        baked.identity = False
    baked.diagnostics = tuple(messages) + baked.diagnostics
    return baked
