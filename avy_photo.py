"""Remove metadata from photos before upload, without re-encoding the picture.

Only what is needed to draw the image is kept, so location, camera details,
comments, thumbnails and anything appended after the image are dropped. The
rotation tag is written back, or phone photos would show up sideways.
"""
import os
import re
import shutil
import struct
import subprocess
import tempfile
import zlib

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
PNG_KEEP = {b"IHDR", b"PLTE", b"IDAT", b"IEND", b"tRNS", b"cHRM", b"gAMA", b"iCCP", b"sBIT",
            b"sRGB", b"cICP", b"bKGD", b"pHYs", b"hIST", b"sPLT", b"acTL", b"fcTL", b"fdAT"}
# Inside compressed JPEG data, FF is followed by 00, a restart marker or more fill.
JPEG_MARKER = re.compile(rb"\xff(?![\x00\xd0-\xd7\xff])")
# Picture and video containers that can carry a location and are not cleaned here.
UNSUPPORTED = ((4, b"ftyp", "HEIC, AVIF or video"), (0, b"II*\x00", "TIFF"),
               (0, b"MM\x00*", "TIFF"), (8, b"WEBP", "WebP"), (0, b"GIF8", "GIF"),
               (0, b"\x1a\x45\xdf\xa3", "video"), (8, b"AVI ", "video"))


# ISO base media brands of HEIF still pictures (iPhone photos are "heic").
HEIF_BRANDS = {b"heic", b"heix", b"heim", b"heis", b"hevc", b"hevx", b"mif1", b"msf1"}
NOT_HEIF = {b"avif", b"avis"}


class MetadataError(ValueError):
    """The file is a photo or video whose metadata cannot be removed."""


def is_heif(content):
    """True for a HEIF/HEIC still picture; False for AVIF, video and everything else."""
    if content[4:8] != b"ftyp" or len(content) < 16:
        return False
    size = struct.unpack(">I", content[:4])[0]
    brands = {content[8:12]} | {content[i:i + 4] for i in range(16, min(size, len(content)) - 3, 4)}
    return content[8:12] in HEIF_BRANDS and not brands & NOT_HEIF


def heif_to_jpeg(content):
    """Convert a HEIF/HEIC picture to JPEG with a local tool, rotation applied.

    The result still carries metadata; pass it through strip_metadata.
    """
    tools = [t for t in ("heif-convert", "magick") if shutil.which(t)]
    if not tools:
        raise MetadataError("HEIC photos need heif-convert (libheif) or ImageMagick to be "
                            "converted to JPEG; install one or convert the photo first")
    with tempfile.TemporaryDirectory(prefix="avy-heic-") as tmp:
        source, target = os.path.join(tmp, "in.heic"), os.path.join(tmp, "out.jpg")
        with open(source, "wb") as f:
            f.write(content)
        command = ([tools[0], "--quiet", "-q", "92", source, target] if tools[0] == "heif-convert"
                   else [tools[0], source, "-auto-orient", "-quality", "92", target])
        done = subprocess.run(command, capture_output=True, timeout=120)
        if done.returncode or not os.path.isfile(target):
            raise MetadataError(f"{tools[0]} could not convert the HEIC photo to JPEG")
        with open(target, "rb") as f:
            return f.read()


def strip_metadata(content):
    """Return a JPEG or PNG without metadata, or None for a file that is not a picture.

    Raises MetadataError for other picture or video formats and damaged files,
    so that they are never uploaded as they are.
    """
    try:
        if content.startswith(b"\xff\xd8"):
            return _jpeg(content)
        if content.startswith(PNG_SIGNATURE):
            return _png(content)
    except (IndexError, struct.error):
        raise MetadataError("the image is damaged or cut off") from None
    for offset, magic, name in UNSUPPORTED:
        if content[offset:offset + len(magic)] == magic:
            raise MetadataError(f"{name} metadata cannot be removed; convert it to JPEG or PNG")
    return None


def _orientation(tiff):
    """The rotation (2-8) in a TIFF-structured EXIF block, if there is one."""
    order = {b"II": "<", b"MM": ">"}.get(tiff[:2])
    if not order:
        return None
    try:
        start = struct.unpack_from(order + "I", tiff, 4)[0]
        for n in range(struct.unpack_from(order + "H", tiff, start)[0]):
            tag, kind = struct.unpack_from(order + "HH", tiff, start + 2 + 12 * n)
            if tag == 0x0112 and kind == 3:
                value = struct.unpack_from(order + "H", tiff, start + 10 + 12 * n)[0]
                return value if 2 <= value <= 8 else None
    except struct.error:
        return None
    return None


def _orientation_tiff(value):
    """A TIFF block holding the rotation and nothing else."""
    return struct.pack(">2sHIHHHIHHI", b"MM", 42, 8, 1, 0x0112, 3, 1, value, 0, 0)


def _segment(marker, payload):
    return bytes((0xFF, marker)) + struct.pack(">H", len(payload) + 2) + payload


def _jpeg(data):
    kept, rotation, position = [], None, 2
    while True:
        if data[position] != 0xFF:
            raise MetadataError("the JPEG is damaged")
        while data[position + 1] == 0xFF:
            position += 1
        marker = data[position + 1]
        if marker == 0xD9:
            break  # Whatever follows, such as a second picture or a video, is dropped.
        if marker == 0x01 or 0xD0 <= marker <= 0xD7:
            position += 2
            continue
        length = struct.unpack_from(">H", data, position + 2)[0]
        end = position + 2 + length
        if length < 2 or end > len(data):
            raise MetadataError("the JPEG is damaged or cut off")
        payload = data[position + 4:end]
        if marker == 0xE1 and payload.startswith(b"Exif\x00\x00"):
            rotation = rotation or _orientation(payload[6:])
        elif marker == 0xE0:
            if payload.startswith(b"JFIF\x00"):  # without its embedded thumbnail
                kept.append(_segment(marker, payload[:12] + b"\x00\x00"))
        elif (marker == 0xE2 and payload.startswith(b"ICC_PROFILE\x00")) or \
                (marker == 0xEE and payload.startswith(b"Adobe")):  # both affect colour
            kept.append(data[position:end])
        elif not (0xE0 <= marker <= 0xEF or marker == 0xFE):
            kept.append(data[position:end])
        position = end
        if marker == 0xDA:  # compressed data runs until the next real marker
            found = JPEG_MARKER.search(data, position)
            if not found:
                raise MetadataError("the JPEG is cut off")
            kept.append(data[position:found.start()])
            position = found.start()
    if rotation:
        first = 1 if kept and kept[0][1] == 0xE0 else 0
        kept.insert(first, _segment(0xE1, b"Exif\x00\x00" + _orientation_tiff(rotation)))
    return b"\xff\xd8" + b"".join(kept) + b"\xff\xd9"


def _chunk(kind, payload):
    return struct.pack(">I", len(payload)) + kind + payload + \
        struct.pack(">I", zlib.crc32(kind + payload))


def _png(data):
    kept, rotation, position = [], None, len(PNG_SIGNATURE)
    while True:
        length, kind = struct.unpack_from(">I4s", data, position)
        end = position + 12 + length
        if end > len(data):
            raise MetadataError("the PNG is cut off")
        if kind == b"eXIf":
            rotation = _orientation(data[position + 8:end - 4])
        elif kind in PNG_KEEP:
            kept.append(data[position:end])
        elif not kind[0] & 0x20:
            raise MetadataError("the PNG has an unknown critical chunk")
        position = end
        if kind == b"IEND":
            break
    if rotation:
        kept.insert(1, _chunk(b"eXIf", _orientation_tiff(rotation)))
    return PNG_SIGNATURE + b"".join(kept)
