"""macOS pasteboard backend: UTI mapping, detect() dispatch, error hygiene.

The pure tests never touch the pasteboard. The round-trip class needs the real general
pasteboard, so it is opt-in (macOS and VEIL_TEST_PASTEBOARD=1) and puts back the user's current
clipboard string afterwards. Synthetic text only.
"""

import os
import struct
import sys

import pytest

from tests.unit.test_imagemeta import build_png
from veil.clip import io as clipio
from veil.clip import pasteboard
from veil.clip.imagemeta import ImageFormat, strip
from veil.clip.io import ClipContent, Kind, Selection, classify, detect, plain_only
from veil.clip.pasteboard import (
    AUTO_GENERATED,
    CONCEALED,
    SOURCE,
    TRANSIENT,
    PasteboardClipboard,
    map_types,
)
from veil.errors import ClipboardError, ImageError

SYNTHETIC = "Hi, I'm Jane Doe (jane.doe@xyz.example.test)\n"


def _tiny_bmp() -> bytes:
    header = b"BM" + struct.pack("<IHHI", 58, 0, 0, 54)
    dib = struct.pack("<IIIHHIIIIII", 40, 1, 1, 1, 24, 0, 4, 2835, 2835, 0, 0)
    return header + dib + b"\x11\x22\x33\x00"


def kind_of(utis):
    return classify(map_types(utis).names)[0]


class TestMapTypes:
    def test_plain_utis_map_to_classify_names(self):
        mapped = map_types(["public.utf8-plain-text", "public.plain-text", "NSStringPboardType"])
        assert mapped.names == ("text/plain;charset=utf-8", "text/plain", "string")
        assert classify(mapped.names) == (Kind.TEXT, "text/plain;charset=utf-8")
        assert mapped.originals["text/plain;charset=utf-8"] == "public.utf8-plain-text"

    def test_utf16_text_alone_is_text_and_read_through_its_own_uti(self):
        mapped = map_types(["public.utf16-plain-text"])
        assert classify(mapped.names) == (Kind.TEXT, "text/plain")
        assert mapped.originals["text/plain"] == "public.utf16-plain-text"

    def test_rich_utis(self):
        for uti in ("public.rtf", "com.apple.flat-rtfd", "public.rtfd", "public.html"):
            assert kind_of([uti]) is Kind.RICH_ONLY
        assert map_types(["com.apple.flat-rtfd"]).names == ("application/x-apple-rtfd",)
        assert map_types(["public.rtf"]).names == ("application/rtf",)
        assert map_types(["public.html"]).names == ("text/html",)

    def test_text_wins_over_rich_and_images(self):
        assert kind_of(["public.html", "public.rtf", "public.utf8-plain-text"]) is Kind.TEXT
        assert kind_of(["public.png", "public.utf8-plain-text"]) is Kind.TEXT

    def test_images_and_files_classification(self):
        for uti in (
            "public.png",
            "public.jpeg",
            "public.tiff",
            "public.heic",
            "com.compuserve.gif",
        ):
            assert kind_of([uti]) is Kind.IMAGE
        assert kind_of(["public.png", "public.tiff"]) is Kind.IMAGE
        assert kind_of(["public.file-url"]) is Kind.NON_TEXT

    def test_empty(self):
        assert kind_of([]) is Kind.EMPTY
        assert map_types([]).total == 0

    def test_markers_are_dropped_and_secret_noted(self):
        utis = ["public.utf8-plain-text", CONCEALED, SOURCE]
        mapped = map_types(utis)
        assert mapped.names == ("text/plain;charset=utf-8",)
        assert mapped.secret is True
        assert mapped.total == 3

    @pytest.mark.parametrize(
        "marker",
        [TRANSIENT, AUTO_GENERATED, SOURCE],
    )
    def test_other_markers_are_not_secret(self, marker):
        mapped = map_types(["public.utf8-plain-text", marker])
        assert mapped.secret is False
        assert mapped.names == ("text/plain;charset=utf-8",)

    def test_only_markers_is_empty(self):
        assert kind_of([CONCEALED, TRANSIENT]) is Kind.EMPTY

    def test_veils_own_write_is_plain_only(self):
        veil_types = [TRANSIENT, AUTO_GENERATED, CONCEALED, SOURCE, "public.utf8-plain-text"]
        assert plain_only(map_types(veil_types).names)

    def test_rich_alongside_text_is_not_plain_only(self):
        assert not plain_only(map_types(["public.utf8-plain-text", "public.html"]).names)


class TestDetect:
    def test_darwin_picks_the_pasteboard(self, monkeypatch):
        monkeypatch.setattr(sys, "platform", "darwin")
        board = detect({}, lambda _name: None)
        assert isinstance(board, PasteboardClipboard)
        assert board.name == "pasteboard"

    def test_linux_without_tools_error_mentions_macos(self, monkeypatch):
        monkeypatch.setattr(sys, "platform", "linux")
        with pytest.raises(ClipboardError, match="macOS"):
            detect({}, lambda _name: None)

    def test_linux_still_picks_xsel(self, monkeypatch):
        monkeypatch.setattr(sys, "platform", "linux")
        board = detect({"DISPLAY": ":0"}, lambda name: "/bin/xsel" if name == "xsel" else None)
        assert isinstance(board, clipio.XselClipboard)


def _oriented_tiff_2x1(orientation: int = 6) -> bytes:
    """Minimal little-endian 2x1 RGB TIFF with an EXIF Orientation tag."""
    ifd_offset = 8
    count = 9
    data_offset = ifd_offset + 2 + count * 12 + 4
    entries = [
        (256, 4, 1, 2),  # ImageWidth = 2
        (257, 4, 1, 1),  # ImageLength = 1
        (258, 3, 1, 8),  # BitsPerSample = 8
        (259, 3, 1, 1),  # Compression = None
        (262, 3, 1, 2),  # Photometric = RGB
        (273, 4, 1, data_offset),  # StripOffsets
        (274, 3, 1, orientation),  # Orientation
        (277, 3, 1, 3),  # SamplesPerPixel = 3
        (279, 4, 1, 6),  # StripByteCounts
    ]
    ifd = bytearray(struct.pack("<H", count))
    for tag, typ, cnt, val in entries:
        ifd.extend(struct.pack("<HHII", tag, typ, cnt, val))
    ifd.extend(struct.pack("<I", 0))
    pixels = b"\xff\x00\x00\x00\x00\xff"
    return b"II*\x00" + struct.pack("<I", ifd_offset) + bytes(ifd) + pixels


class TestImageIOAndErrors:
    def test_convert_to_png_releases_cf_objects_on_error(self, monkeypatch):
        released: list[int] = []

        class FakeCF:
            @staticmethod
            def CFDataCreate(_alloc, _raw, _n):
                return 101

            @staticmethod
            def CFDataCreateMutable(_alloc, _n):
                return 102

            @staticmethod
            def CFStringCreateWithCString(_alloc, _s, _enc):
                return 103

            @staticmethod
            def CFRelease(obj):
                released.append(obj)

        class FakeIIO:
            @staticmethod
            def CGImageSourceCreateWithData(_d, _opts):
                return 201

            @staticmethod
            def CGImageSourceCreateImageAtIndex(_src, _idx, _opts):
                return 202

            @staticmethod
            def CGImageDestinationCreateWithData(_dst, _uti, _n, _opts):
                return 203

            @staticmethod
            def CGImageDestinationAddImage(_dst, _img, _props):
                return None

            @staticmethod
            def CGImageDestinationFinalize(_dst):
                return False

        monkeypatch.setattr(pasteboard, "_imageio", lambda: (FakeCF, FakeIIO))
        monkeypatch.setattr(pasteboard, "_pixel_size", lambda *_a: (2, 2))
        with pytest.raises(ImageError, match="encode image as PNG"):
            pasteboard._convert_to_png(b"fake-tiff-bytes")
        assert set(released) == {101, 102, 103, 201, 202, 203}

    @pytest.mark.parametrize(
        ("size", "ok"),
        [
            ((10000, 10000), True),  # exactly the pixel limit
            ((10001, 10000), False),
            ((50000, 50000), False),
            ((40000, 1), False),  # over the side limit
            ((0, 5), False),
        ],
    )
    def test_pixel_limit_is_checked_before_decoding(self, monkeypatch, size, ok):
        decoded: list[bool] = []

        class FakeCF:
            CFDataCreate = staticmethod(lambda *_a: 101)
            CFRelease = staticmethod(lambda _o: None)

        class FakeIIO:
            CGImageSourceCreateWithData = staticmethod(lambda *_a: 201)

            @staticmethod
            def CGImageSourceCreateImageAtIndex(*_a):
                decoded.append(True)
                return None

        monkeypatch.setattr(pasteboard, "MAX_IMAGE_PIXELS", 100_000_000)
        monkeypatch.setattr(pasteboard, "_imageio", lambda: (FakeCF, FakeIIO))
        monkeypatch.setattr(pasteboard, "_pixel_size", lambda *_a: size)
        monkeypatch.setattr(pasteboard, "_thumbnail_options", lambda *_a: (None, None))
        with pytest.raises(ImageError) as info:
            pasteboard._convert_to_png(b"x")
        # the in-limit case reaches the decoder (which this fake refuses); the others never do
        assert bool(decoded) is ok
        assert ("too many pixels" in str(info.value)) is (not ok and size[0] > 0)

    @pytest.mark.skipif(sys.platform != "darwin", reason="ImageIO is macOS only")
    def test_real_imageio_reads_the_size_from_the_header(self):
        cf, iio = pasteboard._imageio()
        raw = _oriented_tiff_2x1()
        data = cf.CFDataCreate(None, raw, len(raw))
        src = iio.CGImageSourceCreateWithData(data, None)
        assert pasteboard._pixel_size(cf, iio, src) == (2, 1)
        cf.CFRelease(src)
        cf.CFRelease(data)

    @pytest.mark.skipif(sys.platform != "darwin", reason="ImageIO is macOS only")
    def test_real_imageio_refuses_a_header_claiming_huge_dimensions(self):
        # Current ImageIO already rejects a truncated file that declares 50000x50000; either
        # way no bitmap is allocated and the copy fails closed.
        header = bytearray(_oriented_tiff_2x1())
        header[18:22] = struct.pack("<I", 50000)  # ImageWidth
        header[30:34] = struct.pack("<I", 50000)  # ImageLength
        with pytest.raises(ImageError):
            pasteboard._convert_to_png(bytes(header))

    @pytest.mark.skipif(sys.platform != "darwin", reason="ImageIO is macOS only")
    def test_real_imageio_converts_bmp_to_png_and_strips_clean(self):
        png = pasteboard._convert_to_png(_tiny_bmp())
        assert png.startswith(b"\x89PNG\r\n\x1a\n")
        res = strip(png, ImageFormat.PNG)
        assert res.data.startswith(b"\x89PNG\r\n\x1a\n")

    @pytest.mark.skipif(sys.platform != "darwin", reason="ImageIO is macOS only")
    def test_real_imageio_applies_exif_orientation(self):
        png = pasteboard._convert_to_png(_oriented_tiff_2x1(orientation=6))
        assert png.startswith(b"\x89PNG\r\n\x1a\n")
        # IHDR sits at bytes 16..24 (width, height): 2x1 rotated 90 deg CW becomes 1x2.
        width, height = struct.unpack(">II", png[16:24])
        assert (width, height) == (1, 2)

    @pytest.mark.skipif(sys.platform != "darwin", reason="ImageIO is macOS only")
    def test_real_imageio_rejects_corrupt_bytes(self):
        with pytest.raises(ImageError):
            pasteboard._convert_to_png(b"not an image")


class TestErrorsHideText:
    def test_primary_is_empty_without_touching_appkit(self):
        board = PasteboardClipboard()
        assert board.read(Selection.PRIMARY) == ClipContent(Kind.EMPTY)
        board.clear(Selection.PRIMARY)  # a no-op

    def test_unencodable_text_error_has_no_text(self, monkeypatch):
        bad = "Jane Doe \ud800"  # a lone surrogate cannot be UTF-8
        for platform in ("darwin", "linux"):
            monkeypatch.setattr(sys, "platform", platform)
            pasteboard._runtime.cache_clear()
            try:
                with pytest.raises(ClipboardError) as caught:
                    pasteboard._ns_string(bad)
            finally:
                pasteboard._runtime.cache_clear()
            assert "Jane" not in str(caught.value)

    def test_non_darwin_runtime_error_is_fixed(self, monkeypatch):
        monkeypatch.setattr(sys, "platform", "linux")
        pasteboard._runtime.cache_clear()
        try:
            with pytest.raises(ClipboardError) as caught:
                PasteboardClipboard().write_text(SYNTHETIC.replace("\n", ""))
        finally:
            pasteboard._runtime.cache_clear()
        assert "Jane" not in str(caught.value)
        assert "macOS" in str(caught.value)

    def test_clipcontent_repr_hides_text_and_bytes(self):
        assert "Jane" not in repr(ClipContent(Kind.TEXT, SYNTHETIC))
        img = ClipContent(Kind.IMAGE, image=b"secret-pixels", image_format=ImageFormat.PNG)
        assert "secret-pixels" not in repr(img)
        assert "13 bytes" in repr(img)


live = pytest.mark.skipif(
    sys.platform != "darwin" or os.environ.get("VEIL_TEST_PASTEBOARD") != "1",
    reason="real pasteboard: macOS with VEIL_TEST_PASTEBOARD=1",
)


@live
class TestRealPasteboard:
    @pytest.fixture(autouse=True)
    def keep_user_clipboard(self, monkeypatch):
        from veil.clip import recent

        monkeypatch.setattr(recent, "remember", lambda _text: None)  # never the runtime dir
        monkeypatch.setattr(recent, "remember_bytes", lambda _data: None)
        board = PasteboardClipboard()
        before = board.read()
        yield
        if before.kind is Kind.TEXT and before.text is not None:
            board.write_text(before.text)
        elif before.kind is Kind.IMAGE and before.image is not None and before.image_format:
            board.write_image(before.image, before.image_format)
        else:
            board.clear()

    def test_round_trip(self):
        board = PasteboardClipboard()
        count = pasteboard.change_count()
        board.write_text(SYNTHETIC)
        assert pasteboard.change_count() > count
        got = board.read()
        assert got.kind is Kind.TEXT
        assert got.text == SYNTHETIC
        assert got.plain_only is True
        assert got.secret is False  # veil's own concealed marker is not a password
        assert got.type_count >= 4  # macOS adds NSStringPboardType itself

    def test_image_round_trip_and_markers(self):
        png, _ = build_png()
        board = PasteboardClipboard()
        count = pasteboard.change_count()
        board.write_image(png, ImageFormat.PNG)
        assert pasteboard.change_count() > count
        got = board.read()
        assert got.kind is Kind.IMAGE
        assert got.image == png
        assert got.image_format is ImageFormat.PNG
        assert got.image_converted is False
        assert got.secret is False
        with pasteboard._pool():
            utis = set(pasteboard._types(pasteboard._pasteboard()))
        assert {"public.png", TRANSIENT, AUTO_GENERATED, CONCEALED, SOURCE} <= utis
        assert "public.utf8-plain-text" not in utis

    def test_marker_types_present(self):
        board = PasteboardClipboard()
        board.write_text(SYNTHETIC)
        with pasteboard._pool():
            utis = pasteboard._types(pasteboard._pasteboard())
        assert {"public.utf8-plain-text", TRANSIENT, AUTO_GENERATED, CONCEALED, SOURCE} <= set(utis)

    def test_nul_and_unicode_survive(self):
        board = PasteboardClipboard()
        text = "Jane\x00Doe ஜேன் \U0001f600"
        board.write_text(text)
        assert board.read().text == text

    def test_clear_makes_it_empty(self):
        board = PasteboardClipboard()
        board.write_text(SYNTHETIC)
        board.clear()
        assert board.read().kind is Kind.EMPTY

    def test_size_limit_refuses_before_copying(self):
        board = PasteboardClipboard(limit=16)
        board.write_text("Jane Doe " * 10)
        with pytest.raises(ClipboardError) as caught:
            board.read()
        assert "Jane" not in str(caught.value)

    def test_primary_is_empty(self):
        PasteboardClipboard().write_text(SYNTHETIC)
        assert PasteboardClipboard().read(Selection.PRIMARY).kind is Kind.EMPTY
