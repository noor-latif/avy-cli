import os
import shutil
import struct
import subprocess
import tempfile
import unittest
import zlib
from unittest import mock

from avy_media import (PNG_SIGNATURE, MetadataError, compress_video, heif_to_jpeg, is_heif,
                       is_video, prepare_media, strip_metadata)

SECRET = b"synthetic-location"


def segment(marker, payload):
    return bytes((0xFF, marker)) + struct.pack(">H", len(payload) + 2) + payload


def exif(order, orientation):
    mark = b"II" if order == "<" else b"MM"
    tiff = struct.pack(order + "2sHIHHHIHHI", mark, 42, 8, 1, 0x0112, 3, 1, orientation, 0, 0)
    return segment(0xE1, b"Exif\x00\x00" + tiff + SECRET)


JFIF = segment(0xE0, b"JFIF\x00\x01\x02\x00\x00\x01\x00\x01\x00\x00")
THUMBNAIL_JFIF = segment(0xE0, b"JFIF\x00\x01\x02\x00\x00\x01\x00\x01\x01\x01" + b"abc")
ICC = segment(0xE2, b"ICC_PROFILE\x00profile")
TABLE = segment(0xDB, b"table")
# Compressed data with a stuffed FF, a restart marker, a table between two scans and fill.
SCANS = (segment(0xDA, b"scan") + b"\x11\xff\x00\x22\xff\xd0\x33" + segment(0xC4, b"huffman")
         + segment(0xDA, b"scan") + b"\x44\xff")
END = b"\xff\xd9"


def jpeg(*metadata, jfif=JFIF, trailer=b""):
    return b"\xff\xd8" + jfif + b"".join(metadata) + TABLE + SCANS + END + trailer


def chunk(kind, payload):
    return struct.pack(">I", len(payload)) + kind + payload + \
        struct.pack(">I", zlib.crc32(kind + payload))


def png(*extra, trailer=b""):
    return PNG_SIGNATURE + chunk(b"IHDR", b"header") + b"".join(extra) + \
        chunk(b"IDAT", b"pixels") + chunk(b"IEND", b"") + trailer


class JpegTests(unittest.TestCase):
    def test_metadata_and_trailing_data_are_removed(self):
        dirty = jpeg(exif("<", 1), segment(0xE1, b"http://ns.adobe.com/xap/1.0/\x00" + SECRET),
                     segment(0xE2, b"MPF\x00" + SECRET), segment(0xED, SECRET),
                     segment(0xFE, SECRET), ICC, trailer=jpeg(exif(">", 6)) + SECRET)
        self.assertEqual(strip_metadata(dirty), jpeg(ICC))

    def test_only_the_rotation_survives(self):
        for order in "<>":
            with self.subTest(order=order):
                clean = strip_metadata(jpeg(exif(order, 6)))
                self.assertNotIn(SECRET, clean)
                self.assertTrue(clean.startswith(b"\xff\xd8" + JFIF + b"\xff\xe1"))
                self.assertIn(struct.pack(">HHIH", 0x0112, 3, 1, 6), clean)
                self.assertEqual(strip_metadata(clean), clean)

    def test_jfif_thumbnail_is_removed(self):
        self.assertEqual(strip_metadata(jpeg(jfif=THUMBNAIL_JFIF)), jpeg())

    def test_damaged_files_are_refused(self):
        whole = jpeg()
        for broken in (whole[:-2], whole[:6], b"\xff\xd8garbage", b"\xff\xd8"):
            with self.subTest(broken=broken), self.assertRaises(MetadataError):
                strip_metadata(broken)


class PngTests(unittest.TestCase):
    def test_metadata_and_trailing_data_are_removed(self):
        dirty = png(chunk(b"tEXt", SECRET), chunk(b"iTXt", SECRET), chunk(b"tIME", b"when"),
                    chunk(b"prVt", SECRET), chunk(b"gAMA", b"gama"), trailer=SECRET)
        self.assertEqual(strip_metadata(dirty), png(chunk(b"gAMA", b"gama")))

    def test_only_the_rotation_survives(self):
        tiff = exif("<", 8)[10:]
        clean = strip_metadata(png(chunk(b"eXIf", tiff)))
        self.assertNotIn(SECRET, clean)
        self.assertIn(b"eXIf", clean)
        self.assertEqual(strip_metadata(clean), clean)

    def test_cut_off_file_is_refused(self):
        with self.assertRaises(MetadataError):
            strip_metadata(png()[:-6])


class OtherFileTests(unittest.TestCase):
    def test_other_pictures_and_video_are_refused(self):
        for head in (b"\x00\x00\x00\x18ftypheic", b"RIFF\x00\x00\x00\x00WEBPVP8 ",
                     b"II*\x00", b"MM\x00*", b"GIF89a", b"\x1a\x45\xdf\xa3"):
            with self.subTest(head=head), self.assertRaisesRegex(MetadataError, "convert"):
                strip_metadata(head + SECRET)

    def test_documents_are_not_pictures(self):
        self.assertIsNone(strip_metadata(b"%PDF-1.7 synthetic"))
        self.assertIsNone(strip_metadata(b""))


def ftyp(major, *compatible):
    body = major + b"\x00\x00\x00\x00" + b"".join(compatible)
    return struct.pack(">I", len(body) + 8) + b"ftyp" + body


class HeifTests(unittest.TestCase):
    def test_heif_brands_are_recognised_and_avif_and_video_are_not(self):
        self.assertTrue(is_heif(ftyp(b"heic", b"mif1", b"heic") + SECRET))
        self.assertTrue(is_heif(ftyp(b"mif1", b"heic") + SECRET))
        for head in (ftyp(b"avif", b"mif1"), ftyp(b"mif1", b"avif"), ftyp(b"isom", b"mp42"),
                     ftyp(b"qt  "), b"\xff\xd8\xff", b""):
            with self.subTest(head=head):
                self.assertFalse(is_heif(head + SECRET))

    def test_without_a_converter_heic_is_refused(self):
        with mock.patch("avy_media.shutil.which", return_value=None), \
                self.assertRaisesRegex(MetadataError, "heif-convert"):
            heif_to_jpeg(ftyp(b"heic") + SECRET)

    def test_a_damaged_heic_is_refused(self):
        if not (shutil.which("heif-convert") or shutil.which("magick")):
            self.skipTest("no HEIC converter installed")
        with self.assertRaisesRegex(MetadataError, "could not convert"):
            heif_to_jpeg(ftyp(b"heic") + SECRET)

    @unittest.skipUnless(shutil.which("magick") and shutil.which("heif-convert"),
                         "needs ImageMagick with HEIC and heif-convert")
    def test_real_heic_becomes_a_clean_jpeg(self):
        with tempfile.TemporaryDirectory() as tmp:
            source, heic = os.path.join(tmp, "in.jpg"), os.path.join(tmp, "in.heic")
            subprocess.run(["magick", "-size", "32x24", "gradient:red-blue", "-set", "comment",
                            SECRET.decode(), source], check=True)
            subprocess.run(["magick", source, heic], check=True)
            with open(heic, "rb") as f:
                content = f.read()
        self.assertTrue(is_heif(content))
        converted = heif_to_jpeg(content)
        self.assertTrue(converted.startswith(b"\xff\xd8"))
        clean = strip_metadata(converted)
        self.assertNotIn(SECRET, clean)
        self.assertNotIn(b"Exif\x00\x00", clean)


def run(*command):
    return subprocess.run(command, check=True, capture_output=True, text=True).stdout


def video_info(content, entries):
    with tempfile.NamedTemporaryFile(suffix=".mp4") as f:
        f.write(content)
        f.flush()
        return run("ffprobe", "-v", "error", "-show_entries", entries, "-of", "default=nw=1", f.name)


@unittest.skipUnless(shutil.which("magick"), "needs ImageMagick")
class PhotoCompressionTests(unittest.TestCase):
    def photo(self, *options):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "in.jpg")
            run("magick", "-size", "2400x1800", "plasma:red-blue", "-set", "comment",
                SECRET.decode(), *options, "-quality", "95", path)
            with open(path, "rb") as f:
                return f.read()

    def test_large_photos_are_downscaled_upright_and_clean(self):
        source = self.photo()
        sideways = source[:2] + exif(">", 6) + source[2:]
        result, note = prepare_media(sideways)
        self.assertIn("compressed", note)
        self.assertLess(len(result), len(source) / 2)
        self.assertNotIn(SECRET, result)
        with tempfile.NamedTemporaryFile(suffix=".jpg") as f:
            f.write(result)
            f.flush()
            self.assertEqual(run("magick", "identify", "-format", "%wx%h", f.name), "1200x1600")

    def test_without_imagemagick_the_photo_is_still_cleaned(self):
        source = self.photo()
        with mock.patch("avy_media.shutil.which", return_value=None):
            result, note = prepare_media(source)
        self.assertEqual(result, strip_metadata(source))
        self.assertIn("install ImageMagick", note)


class VideoTests(unittest.TestCase):
    def test_videos_are_recognised_and_pictures_are_not(self):
        for head in (ftyp(b"isom", b"mp42"), ftyp(b"qt  "), ftyp(b"3gp5"),
                     b"\x00\x00\x00\x08wide", b"\x1a\x45\xdf\xa3", b"RIFF\x00\x00\x00\x00AVI "):
            with self.subTest(head=head):
                self.assertTrue(is_video(head + SECRET))
        for head in (ftyp(b"heic"), ftyp(b"avif", b"mif1"), b"\xff\xd8\xff", b"%PDF-1.7", b""):
            with self.subTest(head=head):
                self.assertFalse(is_video(head + SECRET))

    def test_without_ffmpeg_video_is_refused(self):
        with mock.patch("avy_media.shutil.which", return_value=None), \
                self.assertRaisesRegex(MetadataError, "ffmpeg"):
            prepare_media(ftyp(b"isom") + SECRET)

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "needs ffmpeg")
    def test_a_damaged_video_is_refused(self):
        with self.assertRaisesRegex(MetadataError, "could not convert"):
            compress_video(ftyp(b"isom") + SECRET)

    def clip(self, *options):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "in.mov")
            run("ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=1920x1080:rate=60:duration=1",
                "-f", "lavfi", "-i", "sine=duration=1", "-c:v", "libx264", "-c:a", "aac",
                "-metadata", "location=+00.5000+000.5000/", "-metadata", "title=" + SECRET.decode(),
                "-metadata:s:v:0", "handler_name=" + SECRET.decode(), *options, path)
            with open(path, "rb") as f:
                return f.read()

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "needs ffmpeg")
    def test_real_video_is_shrunk_and_cleaned(self):
        source = self.clip()
        self.assertIn(SECRET, source)
        result, _ = prepare_media(source)
        self.assertLess(len(result), len(source))
        self.assertNotIn(SECRET, result)
        self.assertNotIn(b"+00.5000", result)
        self.assertEqual(video_info(result, "stream=width,height,codec_name"),
                         "codec_name=h264\nwidth=1280\nheight=720\ncodec_name=aac\n")
        self.assertEqual(video_info(result, "stream=r_frame_rate").split()[0], "r_frame_rate=30/1")

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe")
                         and "zscale" in run("ffmpeg", "-hide_banner", "-filters"),
                         "needs ffmpeg with zscale")
    def test_hdr_video_is_tone_mapped(self):
        source = self.clip("-vf", "setparams=color_primaries=bt2020:color_trc=arib-std-b67:"
                                  "colorspace=bt2020nc")
        self.assertEqual(video_info(source, "stream=color_transfer").split()[0],
                         "color_transfer=arib-std-b67")
        result = compress_video(source)
        self.assertEqual(video_info(result, "stream=color_transfer").split()[0],
                         "color_transfer=bt709")


if __name__ == "__main__":
    unittest.main()
