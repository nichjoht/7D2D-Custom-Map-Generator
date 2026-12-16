import importlib.machinery
from pathlib import Path
import struct
import tempfile
import threading
import unittest

from PIL import Image

m = importlib.machinery.SourceFileLoader(
    "mapmaker", str(Path(__file__).with_name("MapMaker.pyw"))).load_module()


class HeightMapTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        self.destination = self.root / "height.raw"

    def test_png_preserves_all_16_bit_values_and_matches_image_style_raw(self):
        # All possible samples, including byte-boundary values and the maximum.
        size = 256
        values = list(range(65536))
        raw = struct.pack("<65536H", *values)
        png = self.root / "height.PNG"
        with Image.frombytes("I;16", (size, size), raw) as image:
            image.save(png)
        m.prepare_layer(png, self.destination, size)
        png_output = self.destination.read_bytes()
        expected = b"".join(raw[y * size * 2:(y + 1) * size * 2] for y in reversed(range(size)))
        self.assertEqual(png_output, expected)
        source_raw = self.root / "image-height.raw"
        source_raw.write_bytes(raw)
        m.prepare_layer(source_raw, self.destination, size)
        self.assertEqual(self.destination.read_bytes(), png_output)

    def test_png_orientation_across_partial_strips(self):
        size = 129  # Covers the boundary between the 128-row strips.
        values = [(x * 257 + y * 131) % 65536 for y in range(size) for x in range(size)]
        raw = struct.pack(f"<{len(values)}H", *values)
        png = self.root / "height.png"
        with Image.frombytes("I;16", (size, size), raw) as image:
            image.save(png)
        m.prepare_layer(png, self.destination, size)
        output = struct.unpack(f"<{len(values)}H", self.destination.read_bytes())
        expected = [values[x + y * size] for y in reversed(range(size)) for x in range(size)]
        self.assertEqual(list(output), expected)

    def test_native_raw_files_are_not_flipped(self):
        samples = struct.pack("<4H", 1, 256, 32768, 65535)
        for name in ("dtm.raw", "dtm_processed.raw", "DTM.RAW"):
            with self.subTest(name=name):
                source = self.root / name
                source.write_bytes(samples)
                m.prepare_layer(source, self.destination, 2)
                self.assertEqual(self.destination.read_bytes(), samples)

    def test_rejects_8_bit_color_and_incorrect_png_dimensions(self):
        for mode in ("L", "P", "RGB", "RGBA"):
            with self.subTest(mode=mode):
                source = self.root / f"height-{mode}.png"
                with Image.new(mode, (2, 2)) as image:
                    image.save(source)
                with self.assertRaisesRegex(ValueError, "16-bit grayscale PNG"):
                    m.prepare_layer(source, self.destination, 2)
                self.assertFalse(self.destination.exists())
        source = self.root / "small.png"
        with Image.new("I;16", (2, 3)) as image:
            image.save(source)
        with self.assertRaisesRegex(ValueError, "Received 2 × 3"):
            m.prepare_layer(source, self.destination, 4)
        self.assertFalse(self.destination.exists())

    def test_rejects_wrong_raw_size_and_other_formats_named_png(self):
        source = self.root / "height.raw"
        source.write_bytes(b"\0" * 7)
        with self.assertRaisesRegex(ValueError, "little-endian"):
            m.prepare_layer(source, self.destination, 2)
        source = self.root / "height.png"
        with Image.new("I;16", (2, 2)) as image:
            image.save(source, format="TIFF")
        with self.assertRaisesRegex(ValueError, "16-bit grayscale PNG"):
            m.prepare_layer(source, self.destination, 2)

    def test_cancellation_stops_before_reading_the_height_map(self):
        cancel = threading.Event()
        cancel.set()
        with self.assertRaises(InterruptedError):
            m.prepare_layer(self.root / "missing.png", self.destination, 2, cancel=cancel)
        self.assertFalse(self.destination.exists())


if __name__ == "__main__":
    unittest.main()
