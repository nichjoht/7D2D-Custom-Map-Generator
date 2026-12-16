import hashlib
import mmap
import os
from pathlib import Path
import queue
import re
import secrets
import shutil
import struct
import subprocess
import tempfile
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
import xml.etree.ElementTree as ET
import zlib

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageTk


HERE = Path(__file__).resolve().parent
GAME = Path(r"C:\Program Files (x86)\Steam\steamapps\common\7 Days To Die")
GAME_DATA = Path(os.environ["APPDATA"]) / "7DaysToDie"
WORK = Path(os.environ["LOCALAPPDATA"]) / "REA Map Maker" / "Previews"
SIZES = (6144, 8192, 10240)
DEFAULT_SIZE = 8192
NATIVE_HEIGHT_FILES = {"dtm.raw", "dtm_processed.raw"}
SUPPORTED_GAME_VERSION = "V3.5.0 (b16)"
SUPPORTED_ASSEMBLY = "fc9a4c122c3b7fadd16f8337df67f39877eb6d55eeab9ac6fe2c1e372000751f"
OUTPUT = ("biomes.png", "dtm.raw", "dtm_processed.raw", "main.ttw",
          "map_info.xml", "prefabs.xml", "radiation.png", "spawnpoints.xml",
          "splat3.png", "splat3_half.png", "splat3_processed.png",
          "splat4.png", "splat4_half.png", "splat4_processed.png", "checksums.txt")
LAYERS = (
    ("Height map", "height.raw", ("*.raw", "*.png"), "16-bit RAW / PNG · full size"),
    ("Biome map", "biomes.rgba", "*.png", "biome colors · full size"),
    ("Water mask", "water.mask", "*.png", "white = water · full size"),
    ("Road map", "roads.rgba", "*.png", "splat3.png · full size"),
)
FOREST = (0, 64, 0, 255)
BIOME_PALETTE = (
    ("Forest", FOREST),
    ("Wasteland", (186, 0, 255, 255)),
    ("Desert", (255, 228, 119, 255)),
    ("Snow", (255, 255, 255, 255)),
    ("Burnt Forest", (255, 168, 0, 255)),
)
BIOMES = {color for _, color in BIOME_PALETTE}
SOLID_BIOME_TOLERANCE = 8
BIOME_COLOR_TOLERANCE = 24  # Maximum difference in each channel from the nearest native color.
ROAD_COLORS = {(0, 0, 0, 0), (255, 0, 0, 255), (0, 255, 0, 255)}
SETTLEMENT_TILE_SIZE = 150  # Stock RWG tiles in the supported game build.
SETTLEMENT_COLOR = "#52e3ef"
HEIGHT_UNITS_PER_BLOCK = 257  # The game's 16-bit terrain encoding.
MAX_LOADED_HEIGHT_SAMPLE = 250 * 256  # The native RAW loader clamps before decoding.
Image.MAX_IMAGE_PIXELS = max(SIZES) ** 2


def native_biome_palette():
    palette = Image.new("P", (1, 1))
    rgb = []
    for _, color in BIOME_PALETTE:
        rgb.extend(color[:3])
    # Repeat Forest for remaining entries; never introduce non-game colors.
    rgb += list(FOREST[:3]) * (256 - len(BIOME_PALETTE))
    palette.putpalette(rgb)
    return palette


NATIVE_BIOME_PALETTE = native_biome_palette()


def validate_name(name):
    if (not name or len(name) > 80 or not re.fullmatch(r"[\w .-]+", name)
            or name.endswith(".") or os.path.isreserved(name)):
        raise ValueError("Enter a valid Windows world name (up to 80 letters, numbers, spaces, dots, hyphens or underscores).")


def solid_biome(bounds):
    return next((biome for biome in BIOMES
                 if all(value - SOLID_BIOME_TOLERANCE <= low <= high <= value + SOLID_BIOME_TOLERANCE
                        for value, (low, high) in zip(biome, bounds))), None)


def normalize_biome_colors(pixels, *, count_changes=True):
    """Return a native-palette RGBA image and optional (snapped, unknown) counts.

    Nearest-color matching happens in RGB without dithering. A pixel is only
    accepted as a near-match if EVERY RGBA channel is within tolerance;
    otherwise it becomes exact opaque Forest. No edges or pixels are moved.
    """
    rgb = pixels.convert("RGB")
    nearest = rgb.quantize(palette=NATIVE_BIOME_PALETTE, dither=Image.Dither.NONE).convert("RGBA")
    difference = ImageChops.difference(pixels, nearest)
    r, g, b, a = difference.split()
    maximum = ImageChops.lighter(ImageChops.lighter(r, g), ImageChops.lighter(b, a))
    unknown = maximum.point(lambda x: 255 if x > BIOME_COLOR_TOLERANCE else 0)
    nearest.paste(FOREST, (0, 0, pixels.width, pixels.height), unknown)
    if not count_changes:
        return nearest, None, None
    unknown_count = unknown.histogram()[255]
    corrected = ImageChops.difference(pixels, nearest)
    r, g, b, a = corrected.split()
    changed = ImageChops.lighter(ImageChops.lighter(r, g), ImageChops.lighter(b, a))
    changed_count = pixels.width * pixels.height - changed.histogram()[0]
    snapped_count = changed_count - unknown_count
    # Unknown pixels that were already Forest RGB but non-opaque remain counted
    # as unknown. In that case the two groups still do not overlap.
    return nearest, max(0, snapped_count), unknown_count


def prepare_biomes(pixels, size, name, report=None):
    internal_size = (size // 8, size // 8)
    # Keep the existing support for small, solid-color biome maps.
    if pixels.size != (size, size):
        if pixels.width == pixels.height:
            biome = solid_biome(pixels.getextrema())
            if biome is not None:
                if report is not None:
                    report.append("Uniform biome map accepted at its original resolution.")
                return Image.new("RGBA", internal_size, biome)
        raise ValueError(f"{name} must be a {size} × {size} PNG for a mixed-biome map. "
                         f"Received {pixels.width} × {pixels.height}.")

    # Normalize full-resolution images before nearest-neighbor downsampling.
    normalized, snapped, unknown = normalize_biome_colors(pixels, count_changes=report is not None)
    if report is not None:
        report.append(f"Biome colors: {snapped:,} near-match pixels corrected; "
                      f"{unknown:,} unknown pixels replaced with Forest.")
    return normalized.resize(internal_size, Image.Resampling.NEAREST)


def check_cancel(cancel):
    if cancel is not None and cancel.is_set():
        raise InterruptedError("Generation canceled.")


def prepare_layer(source, destination, size, report=None, cancel=None):
    check_cancel(cancel)
    if destination.name == "height.raw":
        if source.suffix.lower() == ".png":
            with Image.open(source) as image:
                if image.format != "PNG" or image.mode not in ("I", "I;16", "I;16L", "I;16B"):
                    raise ValueError(f"{source.name} must be a 16-bit grayscale PNG height map. "
                                     "8-bit, RGB and RGBA images are not supported for height maps.")
                if image.size != (size, size):
                    raise ValueError(f"{source.name} must be a {size} × {size} PNG height map. "
                                     f"Received {image.width} × {image.height}.")
                # Decode PNG samples without scaling or reducing their precision.
                # Convert small strips to explicit little-endian, south-first RAW,
                # matching image-style RAW and the other image layers.
                with destination.open("wb") as output:
                    for end in range(size, 0, -128):
                        check_cancel(cancel)
                        strip = image.crop((0, max(0, end - 128), size, end))
                        strip = strip.transpose(Image.Transpose.FLIP_TOP_BOTTOM).convert("I;16")
                        output.write(strip.tobytes("raw", "I;16"))
            return
        if source.stat().st_size != size * size * 2:
            raise ValueError(f"The RAW height map must contain {size} × {size} little-endian 16-bit samples. "
                             "You can also select a full-size 16-bit grayscale PNG.")
        if source.name.lower() in NATIVE_HEIGHT_FILES:
            shutil.copyfile(source, destination)
            return
        row_bytes = size * 2
        # Match the PNG layers in the game's south-first terrain buffer.
        with source.open("rb") as file, mmap.mmap(file.fileno(), 0, access=mmap.ACCESS_READ) as raw:
            with destination.open("wb") as output:
                for end in range(len(raw), 0, -row_bytes):
                    check_cancel(cancel)
                    output.write(raw[end - row_bytes:end])
        return
    is_biome = destination.name == "biomes.rgba"
    with Image.open(source) as image:
        if image.format != "PNG" or (not is_biome and image.size != (size, size)):
            raise ValueError(f"{source.name} must be a {size} × {size} PNG.")
        pixels = image.convert("RGBA")
        if is_biome:
            pixels = prepare_biomes(pixels, size, source.name, report)
        elif destination.name == "roads.rgba":
            colors = pixels.getcolors(len(ROAD_COLORS))
            if colors is None or any(color not in ROAD_COLORS for _, color in colors):
                raise ValueError(f"{source.name} uses colors outside the game's native layer palette.")
        width = pixels.width
        # The native PNG starts in the north. WorldBuilder buffers start in the south.
        with destination.open("wb") as output:
            for end in range(width, 0, -128):
                check_cancel(cancel)
                strip = pixels.crop((0, max(0, end - 128), width, end))
                if destination.name == "water.mask":
                    red, green, blue, alpha = strip.split()
                    rgb = ImageChops.darker(ImageChops.darker(red, green), blue)
                    strip = ImageChops.darker(rgb, alpha).point(lambda value: int(value == 255))
                output.write(strip.transpose(Image.Transpose.FLIP_TOP_BOTTOM).tobytes())


def stage_game(game, job, seed, size):
    mod = job / "Mods" / "REA_Map_Maker"
    mod.mkdir(parents=True)
    shutil.copyfile(HERE / "WorldBridge.dll", mod / "WorldBridge.dll")
    (mod / "ModInfo.xml").write_text(
        '<xml><Name value="REA_Map_Maker"/><DisplayName value="REA Map Maker Bridge"/>'
        '<Version value="1.0.0"/><Author value="REA Map Maker"/></xml>', encoding="utf-8")
    config = ET.parse(game / "serverconfig.xml")
    settings = {
        "UserDataFolder": str(job), "GameWorld": "RWG", "WorldGenSeed": seed,
        "WorldGenSize": str(size), "GameName": "MapMakerPreview",
        "ServerName": "Local Map Maker Preview", "ServerVisibility": "0",
        "ServerPassword": secrets.token_urlsafe(24), "ServerPort": str(29000 + secrets.randbelow(15000)),
        "EACEnabled": "false", "TerminalWindowEnabled": "false", "ServerMaxPlayerCount": "1",
        "TelnetEnabled": "false", "WebDashboardEnabled": "false", "ServerAllowCrossplay": "false",
        "ServerDisabledNetworkProtocols": "SteamNetworking",
    }
    for key, value in settings.items():
        node = config.find(f"./property[@name='{key}']")
        if node is None:
            node = ET.SubElement(config.getroot(), "property", name=key)
        node.set("value", value)
    path = job / "server.xml"
    config.write(path, encoding="utf-8", xml_declaration=True)
    return path


def log_excerpt(path):
    if not path.exists():
        return "The game did not create a log."
    with path.open("rb") as stream:
        stream.seek(max(0, path.stat().st_size - 500_000))
        lines = stream.read().decode("utf-8", "replace").splitlines()
    important = [line for line in lines if re.search(r"\b(ERR|EXC)\b|Exception:|Crash!!!", line)]
    return "\n".join((important or lines)[-5:])


def generation_failure(path):
    """Recognize an aborted engine coroutine, without treating POI warnings as fatal."""
    try:
        with path.open("rb") as stream:
            stream.seek(max(0, path.stat().st_size - 64_000))
            tail = stream.read().decode("utf-8", "replace")
    except OSError:
        return None
    match = re.search(
        r"(?:\w+Exception:|EXC RWG task)[^\n]*[\s\S]{0,1600}?"
        r"(?:GameManager\+<createWorld>|World\+<LoadWorld>|WorldBuilder\.(?:Generate|ThrowIfTaskFaulted))[^\n]*",
        tail)
    return match.group(0).strip() if match else None


def generate(game, job, seed, size, sources, cancel, status):
    status("Checking the game installation…")
    check_cancel(cancel)
    if not (game / "7DaysToDie.exe").is_file() or not (game / "serverconfig.xml").is_file():
        raise ValueError("Select the Steam game folder containing 7DaysToDie.exe and serverconfig.xml.")
    assembly = game / "7DaysToDie_Data" / "Managed" / "Assembly-CSharp.dll"
    if not assembly.is_file() or hashlib.sha256(assembly.read_bytes()).hexdigest() != SUPPORTED_ASSEMBLY:
        raise ValueError(f"This build of Map Maker requires the Windows game build {SUPPORTED_GAME_VERSION}. "
                         "Check that the selected folder contains that Steam build.")
    for (label, filename, _, _), source in zip(LAYERS, sources):
        if source:
            status(f"Preparing {label.lower()}: {Path(source).name}…")
            prepare_layer(Path(source), job / filename, size, cancel=cancel)
        check_cancel(cancel)
    status("Preparing the game engine…")
    config = stage_game(game, job, seed, size)
    log = job / "game.log"
    env = os.environ.copy()
    env["REA_MAP_MAKER_JOB"] = str(job)
    args = [str(game / "7DaysToDie.exe"), "-batchmode", "-nographics", "-dedicated",
            "-noeac", "-nogs", "-crossplatform=None", f"-UserDataFolder={job}",
            f"-configfile={config}", "-logfile", str(log)]
    status("Starting the game engine…")
    previous_phase = None
    with subprocess.Popen(args, cwd=game, env=env, creationflags=subprocess.CREATE_NO_WINDOW) as process:
        start = time.monotonic()
        try:
            while process.poll() is None:
                if cancel.wait(1):
                    raise InterruptedError("Generation canceled.")
                error = job / "bridge.error"
                if error.exists():
                    raise RuntimeError(error.read_text(encoding="utf-8")[:2400])
                # Shutdown can produce harmless teardown exceptions after the
                # bridge confirms completion. Checksums still validate all files.
                failure = None if (job / "world.ready").exists() else generation_failure(log)
                if failure:
                    raise RuntimeError(f"The game stopped world generation with an error.\n\n{failure}\n\nLog: {log}")
                elapsed = int(time.monotonic() - start)
                if elapsed > 3600:
                    raise TimeoutError(f"The game did not finish generating within an hour.\n"
                                       f"Last stage: {previous_phase}\n\nLog: {log}")
                bridge_ready = (job / "bridge.ready").exists()
                if not bridge_ready and elapsed > 180:
                    raise RuntimeError(f"The game did not load the generation bridge.\n\n{log_excerpt(log)}\n\nLog: {log}")
                phase = "Generating and processing the world" if bridge_ready else "Starting the game engine"
                try:
                    progress = (job / "bridge.progress").read_text(encoding="utf-8-sig").strip()
                    if progress:
                        phase = progress
                except OSError:
                    pass  # The bridge may be updating the file at this instant.
                if phase != previous_phase:
                    status(phase)
                    previous_phase = phase
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=15)
    ready = job / "world.ready"
    error = job / "bridge.error"
    if error.exists():
        raise RuntimeError(error.read_text(encoding="utf-8")[:2400])
    if process.returncode != 0 or not ready.exists():
        raise RuntimeError(f"The game exited before completing the world.\n\n{log_excerpt(log)}\n\nLog: {log}")
    world_name = ready.read_text(encoding="utf-8").strip()
    validate_name(world_name)
    world = job / "GeneratedWorlds" / world_name
    verify_world(world, seed, size, status, cancel)
    return world


def verify_world(world, seed, size, status=None, cancel=None):
    check_cancel(cancel)
    if status:
        status("Verifying the generated world…")
    missing = [name for name in OUTPUT if not (world / name).is_file() or not (world / name).stat().st_size]
    if missing:
        raise RuntimeError("The game did not finish writing: " + ", ".join(missing))
    for name in ("dtm.raw", "dtm_processed.raw"):
        if (world / name).stat().st_size != size * size * 2:
            raise RuntimeError(f"The game wrote an unexpected size for {name}.")
    metadata = ET.parse(world / "map_info.xml")
    dimensions = metadata.find("./property[@name='HeightMapSize']")
    world_seed = metadata.find("./property[@class='Generation']/property[@name='Seed']")
    if (dimensions is None or dimensions.get("value") != f"{size},{size}"
            or world_seed is None or world_seed.get("value") != seed):
        raise RuntimeError("Generated world metadata does not match the requested size and seed.")
    checksums = dict(line.split("=", 1) for line in (world / "checksums.txt").read_text(encoding="utf-8-sig").splitlines() if line)
    for index, name in enumerate(OUTPUT[:-1], 1):
        check_cancel(cancel)
        if status:
            status(f"Checking world files ({index}/{len(OUTPUT) - 1}): {name}")
        crc = 0
        with (world / name).open("rb") as file:
            for chunk in iter(lambda: file.read(1024 * 1024), b""):
                check_cancel(cancel)
                crc = zlib.crc32(chunk, crc)
        if checksums.get(name) != str(crc):
            raise RuntimeError(f"{name} does not match the game's checksum list.")


def settlement_tiles(tiles):
    # Rural and gateway tiles also appear on their own. Include them only
    # when they share an edge with the rest of a settlement.
    step = SETTLEMENT_TILE_SIZE
    footprint = {position for position, district in tiles.items() if district not in ("rural", "gateway")}
    pending = list(footprint)
    while pending:
        x, z = pending.pop()
        for neighbor in ((x - step, z), (x + step, z), (x, z - step), (x, z + step)):
            if neighbor in tiles and neighbor not in footprint:
                footprint.add(neighbor)
                pending.append(neighbor)
    return footprint


def mark_settlements(background, tiles, size):
    footprint = settlement_tiles(tiles)
    if not footprint:
        return
    width = background.width
    mask = Image.new("L", background.size)
    draw = ImageDraw.Draw(mask)
    for x, z in footprint:
        # The prefab position is the southwest corner. Preview rows run north to south.
        left = round((x / size + 0.5) * width)
        right = round(((x + SETTLEMENT_TILE_SIZE) / size + 0.5) * width)
        top = round((0.5 - (z + SETTLEMENT_TILE_SIZE) / size) * width)
        bottom = round((0.5 - z / size) * width)
        if right > left and bottom > top:
            draw.rectangle((left, top, right - 1, bottom - 1), fill=255)
    background.paste(SETTLEMENT_COLOR, mask=mask.point(lambda value: 58 if value else 0))
    outline = ImageChops.subtract(mask, mask.filter(ImageFilter.MinFilter(5)))
    background.paste(SETTLEMENT_COLOR, mask=outline)


def build_preview(world, size, width=960, status=None, cancel=None):
    def stage(message):
        check_cancel(cancel)
        if status:
            status(message)

    stage("Drawing preview: biomes and terrain…")
    with Image.open(world / "biomes.png") as image:
        background = image.convert("RGB").resize((width, width), Image.Resampling.NEAREST)
    with (world / "dtm.raw").open("rb") as file, mmap.mmap(file.fileno(), 0, access=mmap.ACCESS_READ) as raw:
        points = [int((i + 0.5) * size / width) for i in range(width)]
        light = bytearray()
        for top in points:
            check_cancel(cancel)
            y = size - 1 - top
            for x in points:
                height = struct.unpack_from("<H", raw, 2 * (x + size * y))[0]
                light.append(min(255, 105 + height // 400))
    shade = Image.frombytes("L", (width, width), bytes(light)).convert("RGB")
    background = ImageChops.multiply(background, shade)
    stage("Drawing preview: water and roads…")
    with Image.open(world / "splat4_processed.png") as water:
        mask = water.getchannel("B").resize((width, width), Image.Resampling.BOX)
        background.paste("#356ea6", mask=mask.point(lambda value: 255 if value else 0))
    with Image.open(world / "splat3.png") as roads:
        mask = roads.getchannel("A").resize((width, width), Image.Resampling.BOX)
        background.paste("#e1ceb0", mask=mask.point(lambda value: min(235, value * 3)))
    traders = []
    tiles = {}
    stage("Drawing preview: settlements and traders…")
    for prefab in ET.parse(world / "prefabs.xml").iter("decoration"):
        name = prefab.get("name", "")
        key = name.casefold()
        if key.startswith("rwg_tile_"):
            try:
                x, _, z = map(int, prefab.get("position", "").split(","))
            except ValueError:
                continue
            tiles[x, z] = key.removeprefix("rwg_tile_").split("_", 1)[0]
        elif key.startswith("trader_"):
            x, _, z = map(int, prefab.attrib["position"].split(","))
            traders.append((name.removeprefix("trader_").replace("_", " ").title(), x, z))
    mark_settlements(background, tiles, size)
    draw = ImageDraw.Draw(background)
    for _, x, z in traders:
        px = (x / size + 0.5) * width
        py = (0.5 - z / size) * width
        draw.ellipse((px - 6, py - 6, px + 6, py + 6), fill="#ffdf4c", outline="#16110a", width=2)
    return background, sorted(traders)


def terrain_surface_range(world, size):
    with (world / "dtm_processed.raw").open("rb") as file, mmap.mmap(file.fileno(), 0, access=mmap.ACCESS_READ) as raw:
        heights = Image.frombuffer("I;16", (size, size), raw, "raw", "I;16", 0, 1)
        try:
            lowest, highest = heights.getextrema()
        finally:
            heights.close()  # Release the mapped buffer before closing it.
    # TerrainFromRaw rounds the loaded elevation to the nearest block for the surface Y.
    return tuple(int(min(sample, MAX_LOADED_HEIGHT_SAMPLE) / HEIGHT_UNITS_PER_BLOCK + 0.5)
                 for sample in (lowest, highest))


def publish(world, destination, preview, status=None):
    if destination.exists():
        raise FileExistsError(f"A world named {destination.name} already exists.")
    destination.parent.mkdir(parents=True, exist_ok=True)
    # Build the copy on the destination volume, then expose it in a single rename.
    with tempfile.TemporaryDirectory(prefix=".map-maker-", dir=destination.parent.parent) as temp:
        staged = Path(temp) / destination.name
        def copy_file(source, target):
            if status:
                status(f"Saving world file: {Path(source).name}")
            return shutil.copy2(source, target)

        shutil.copytree(world, staged, copy_function=copy_file)
        preview.save(staged / "preview.png")
        staged.rename(destination)


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("7 Days to Die · REA Map Maker")
        self.geometry("1200x790")
        self.minsize(900, 660)
        self.game = tk.StringVar(value=str(GAME))
        self.name = tk.StringVar(value="My World")
        self.seed = tk.StringVar()
        self.size = tk.StringVar(value=str(DEFAULT_SIZE))
        self.sources = [tk.StringVar() for _ in LAYERS]
        self.status = tk.StringVar(value="Enter a seed and generate a preview.")
        self.messages = queue.Queue()
        self.cancel = threading.Event()
        self.busy = False
        self.closing = False
        self.operation_started = None
        self.stage_started = None
        self.stage = ""
        self.active_log = None
        self.clock_second = None
        self.job = self.world = self.image = self.photo = None
        self.edit_controls = []

        left = ttk.Frame(self, padding=16)
        left.pack(side="left", fill="y")
        ttk.Label(left, text="World setup", font=("Segoe UI", 16, "bold")).pack(anchor="w")
        self.field(left, "Game folder", self.game, lambda: filedialog.askdirectory(parent=self))
        self.field(left, "World name", self.name)
        self.field(left, "World seed", self.seed)
        ttk.Label(left, text="World size").pack(anchor="w", pady=(8, 0))
        sizes = ttk.Combobox(left, textvariable=self.size, values=SIZES, state="readonly")
        sizes.pack(fill="x")
        self.edit_controls.append((sizes, "readonly"))
        ttk.Label(left, text="Optional map layers", font=("Segoe UI", 11, "bold")).pack(anchor="w", pady=(12, 0))
        for (label, _, pattern, description), variable in zip(LAYERS, self.sources):
            self.field(left, f"{label}  ·  {description}", variable,
                       lambda pattern=pattern: filedialog.askopenfilename(parent=self, filetypes=[("Map layer", pattern)]))
        self.go = ttk.Button(left, text="Generate / Regenerate", command=self.start)
        self.go.pack(fill="x", pady=(15, 4))
        self.stop = ttk.Button(left, text="Cancel generation", state="disabled", command=self.cancel_generation)
        self.stop.pack(fill="x")
        self.save = ttk.Button(left, text="Save world to 7 Days to Die", state="disabled", command=self.save_world)
        self.save.pack(fill="x", pady=(6, 0))

        right = ttk.Frame(self, padding=(0, 16, 16, 16))
        right.pack(side="right", fill="both", expand=True)
        ttk.Label(right, text="Map preview   ·   North ↑",
                  font=("Segoe UI", 13, "bold")).pack(anchor="w")
        ttk.Label(right, text="Cyan outlines: towns and cities   ·   Yellow dots: traders").pack(
            anchor="w", pady=(0, 8))
        self.status_label = ttk.Label(right, textvariable=self.status, wraplength=600)
        self.status_label.pack(fill="x", pady=(0, 8))
        right.bind("<Configure>", lambda event: self.status_label.configure(wraplength=max(200, event.width - 16)))
        self.progress = ttk.Progressbar(right, mode="indeterminate")
        self.progress.pack(fill="x", pady=(0, 8))
        self.canvas = tk.Canvas(right, bg="#18232a", highlightthickness=0)
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind("<Configure>", self.redraw)
        self.traders = tk.Listbox(right, height=5)
        self.traders.pack(fill="x", pady=(8, 0))
        history_header = ttk.Frame(right)
        history_header.pack(fill="x", pady=(8, 2))
        ttk.Label(history_header, text="Generation progress").pack(side="left")
        self.open_log = ttk.Button(history_header, text="Open game log", state="disabled", command=self.show_log)
        self.open_log.pack(side="right")
        history = ttk.Frame(right)
        history.pack(fill="x")
        self.history = tk.Text(history, height=6, wrap="word", state="disabled", font=("Segoe UI", 9))
        scrollbar = ttk.Scrollbar(history, command=self.history.yview)
        self.history.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        self.history.pack(fill="x", expand=True)
        for variable in (self.game, self.seed, self.size, *self.sources):
            variable.trace_add("write", self.invalidate)
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.after(100, self.poll)

    def field(self, parent, label, variable, choose=None):
        ttk.Label(parent, text=label).pack(anchor="w", pady=(7, 0))
        row = ttk.Frame(parent)
        row.pack(fill="x")
        entry = ttk.Entry(row, textvariable=variable, width=35)
        entry.pack(side="left", fill="x", expand=True)
        self.edit_controls.append((entry, "normal"))
        if choose:
            def browse():
                path = choose()
                if path:
                    variable.set(path)
            button = ttk.Button(row, text="Browse", width=8, command=browse)
            button.pack(side="right")
            self.edit_controls.append((button, "normal"))

    def invalidate(self, *_):
        if self.world is not None:
            self.save.configure(state="disabled")
            self.status.set("Inputs changed. Regenerate to preview and save the updated world.")

    def set_busy(self, busy, generating=False):
        if busy and not self.busy:
            self.operation_started = time.monotonic()
            self.clock_second = None
            self.progress.start(15)
        elif not busy:
            self.progress.stop()
            self.progress.configure(value=0)
        self.busy = busy
        self.go.configure(state="disabled" if busy else "normal")
        self.stop.configure(state="normal" if generating else "disabled")
        self.save.configure(state="disabled" if busy or self.world is None else "normal")
        for control, state in self.edit_controls:
            control.configure(state="disabled" if busy else state)

    @staticmethod
    def duration(seconds):
        minutes, seconds = divmod(int(seconds), 60)
        return f"{minutes}:{seconds:02d}"

    def record_status(self, message):
        now = time.monotonic()
        elapsed = self.duration(now - self.operation_started) if self.operation_started is not None else "0:00"
        self.stage = message
        self.stage_started = now
        self.status.set(message)
        self.clock_second = None
        self.history.configure(state="normal")
        self.history.insert("end", f"[{elapsed}] {message}\n")
        # Keep the UI bounded even when the game reports thousands of updates.
        if int(self.history.index("end-1c").split(".")[0]) > 300:
            self.history.delete("1.0", "2.0")
        self.history.see("end")
        self.history.configure(state="disabled")

    def show_log(self):
        if self.active_log and self.active_log.is_file():
            os.startfile(self.active_log)
        else:
            messagebox.showinfo("Game log", "The game has not created its log yet.", parent=self)

    def cancel_generation(self):
        self.cancel.set()
        self.stop.configure(state="disabled")
        self.record_status("Canceling generation…")

    def start(self):
        name = self.name.get().strip()
        seed = self.seed.get()
        try:
            validate_name(name)
            if not seed.strip() or any(ord(c) < 32 for c in seed):
                raise ValueError("Enter a non-empty world seed without control characters.")
            if int(self.size.get()) not in SIZES:
                raise ValueError("Select a supported world size.")
        except ValueError as error:
            messagebox.showerror("World setup", str(error), parent=self)
            return
        self.discard_preview()
        self.image = None
        self.redraw()
        self.traders.delete(0, "end")
        self.cancel.clear()
        self.history.configure(state="normal")
        self.history.delete("1.0", "end")
        self.history.configure(state="disabled")
        self.active_log = None
        self.open_log.configure(state="disabled")
        self.set_busy(True, generating=True)
        self.record_status("Preparing world generation…")
        sources = [v.get().strip() for v in self.sources]
        args = Path(self.game.get()), seed, int(self.size.get()), sources
        threading.Thread(target=self.generate_worker, args=args, daemon=True).start()

    def generate_worker(self, game, seed, size, sources):
        try:
            WORK.mkdir(parents=True, exist_ok=True)
            job = Path(tempfile.mkdtemp(prefix="preview-", dir=WORK))
            self.messages.put(("log", job / "game.log"))
            started = time.monotonic()

            def status(text):
                self.messages.put(("status", text))
                with (job / "progress.log").open("a", encoding="utf-8") as log:
                    log.write(f"[{self.duration(time.monotonic() - started)}] {text}\n")

            world = generate(game, job, seed, size, sources, self.cancel,
                             status)
            image, traders = build_preview(world, size, status=status, cancel=self.cancel)
            status("Measuring minimum and maximum terrain heights…")
            minimum, maximum = terrain_surface_range(world, size)
            check_cancel(self.cancel)
            self.messages.put(("preview", (job, world, image, traders, seed, minimum, maximum)))
        except InterruptedError:
            if "job" in locals():
                shutil.rmtree(job, ignore_errors=True)
            self.messages.put(("status", "Generation canceled."))
            self.messages.put(("log", None))
        except Exception as error:
            if "job" in locals() and not (job / "game.log").is_file():
                shutil.rmtree(job, ignore_errors=True)
            detail = str(error)
            if "job" in locals() and (job / "game.log").is_file():
                detail += f"\n\nDiagnostics: {job}"
            self.messages.put(("error", detail))
        finally:
            self.messages.put(("idle", None))

    def save_world(self):
        if self.world is None:
            return
        try:
            name = self.name.get().strip()
            validate_name(name)
            destination = GAME_DATA / "GeneratedWorlds" / name
            if (Path(self.game.get()) / "Data" / "Worlds" / name).exists():
                raise ValueError("A world with that name ships with the game. Choose another name.")
        except ValueError as error:
            messagebox.showerror("Save world", str(error), parent=self)
            return
        self.set_busy(True)
        self.record_status("Saving the processed world…")
        threading.Thread(target=self.save_worker, args=(self.world, destination, self.image), daemon=True).start()

    def save_worker(self, world, destination, preview):
        try:
            publish(world, destination, preview, lambda text: self.messages.put(("status", text)))
            self.messages.put(("status", f"Saved {destination.name} and preview.png. "
                                         "Select the world under New Game in 7 Days to Die."))
        except Exception as error:
            self.messages.put(("error", str(error)))
        finally:
            self.messages.put(("idle", None))

    def redraw(self, _event=None):
        self.canvas.delete("all")
        if self.image is not None:
            w, h = self.canvas.winfo_width(), self.canvas.winfo_height()
            side = max(1, min(w, h))
            self.photo = ImageTk.PhotoImage(self.image.resize((side, side), Image.Resampling.LANCZOS))
            self.canvas.create_image(w // 2, h // 2, image=self.photo)

    def poll(self):
        while True:
            try:
                kind, payload = self.messages.get_nowait()
            except queue.Empty:
                break
            if kind == "status":
                self.record_status(payload)
            elif kind == "log":
                self.active_log = payload
                self.open_log.configure(state="normal" if payload else "disabled")
            elif kind == "error":
                self.record_status("Operation failed. " + payload.splitlines()[0])
                if not self.closing:
                    messagebox.showerror("REA Map Maker", payload, parent=self)
            elif kind == "preview":
                self.job, self.world, self.image, traders, seed, minimum, maximum = payload
                self.redraw()
                for name, x, z in traders:
                    self.traders.insert("end", f"Trader {name}   ·   X {x:,}   Z {z:,}")
                elapsed = self.duration(time.monotonic() - self.operation_started)
                self.record_status(f"Completed in {elapsed} · Seed {seed} · {len(traders)} traders\n"
                                   f"Minimum terrain surface Y {minimum}\n"
                                   f"Maximum terrain surface Y {maximum}")
            elif kind == "idle":
                self.set_busy(False)
                if self.closing:
                    self.close()
                    return
        if self.busy and self.stage_started is not None:
            now = time.monotonic()
            second = int(now - self.operation_started)
            if second != self.clock_second:
                self.clock_second = second
                elapsed = self.duration(second)
                quiet = now - self.stage_started
                detail = (f"\nNo new stage update for {self.duration(quiet)}. Open the game log for details."
                          if quiet >= 120 else "")
                self.status.set(f"{self.stage}\nElapsed: {elapsed}{detail}")
        self.after(100, self.poll)

    def discard_preview(self):
        if self.job:
            shutil.rmtree(self.job, ignore_errors=True)
        self.job = self.world = None

    def close(self):
        if self.busy:
            self.closing = True
            self.cancel.set()
            return
        self.discard_preview()
        self.destroy()


if __name__ == "__main__":
    App().mainloop()
