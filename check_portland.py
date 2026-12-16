"""Run the real Portland layers without publishing or changing the source world."""
import importlib.machinery
from pathlib import Path
import threading
import tempfile
import time

m = importlib.machinery.SourceFileLoader(
    "mapmaker", str(Path(__file__).with_name("MapMaker.pyw"))).load_module()

if __name__ == "__main__":
    source = Path(r"C:\Users\User\AppData\Roaming\7DaysToDie\GeneratedWorlds\Portland")
    validation = Path(__file__).resolve().parent.parent / "validation"
    validation.mkdir(exist_ok=True)
    job = Path(tempfile.mkdtemp(prefix="portland-", dir=validation))
    start = time.monotonic()
    cancel = threading.Event()
    timer = threading.Timer(600, cancel.set)
    timer.daemon = True
    timer.start()
    previous = [None]

    def status(message):
        if message != previous[0]:
            print(f"{time.monotonic() - start:.1f}s {message}", flush=True)
            previous[0] = message

    try:
        world = m.generate(m.GAME, job, "Portland", 8192,
                           [str(source / name) for name in
                            ("height map.raw", "biomes.png", "water mask.png")] + [""],
                           cancel, status)
        image, traders = m.build_preview(world, 8192)
        image.save(job / "preview.png")
        print("COMPLETE", world, "traders:", len(traders),
              "terrain:", m.terrain_surface_range(world, 8192),
              "seconds:", round(time.monotonic() - start, 1), flush=True)
    finally:
        timer.cancel()
