# REA Map Maker for 7 Days to Die

[Download the Windows ZIP](REA_Map_Maker_V3.5.0_b16_V1.zip?raw=1)

Extract the ZIP and run `Start_Map_Maker.cmd` on Windows. The app uses your installed Steam build V3.5.0 (b16), plus Python 3.13 or later with Tk and Pillow. Keep the files together. Close the game before generating a preview.

1. Check the game folder. Enter the world name and seed. The default world size is 8,192. You can also select 6,144 or 10,240.
2. Add any optional map layers. Leave a layer blank to use the game’s generator for that layer.
3. Select **Generate / Regenerate**. The game runs in a background process using a temporary data folder. **Generation progress** shows the current engine stage, including settlement counts and percentages when supplied by the game. The elapsed timer and activity bar continue while it works. A scrolling history records the stages, and **Open game log** opens the detailed diagnostics. If no stage changes for two minutes, the app says so. Cancel remains available through file verification and preview creation. The preview shows terrain, roads, water, cyan outlines around towns and cities, and yellow trader markers. Outlines follow the game's generated settlement tiles. Trader coordinates appear below the map. The completion summary shows the elapsed time, seed, trader count, and the lowest and highest terrain surface Y coordinates. The range uses the game's height cap and block rounding on the processed terrain, including ground beneath water.
4. Change the seed and generate again, or select **Save world to 7 Days to Die**. Save publishes the processed world and a 960 × 960 `preview.png` under `%APPDATA%\7DaysToDie\GeneratedWorlds\<World name>`. Select the world under **New Game**. Existing world folders are protected against overwrite.

| Layer | Input |
| --- | --- |
| Height | Full-size 16-bit unsigned little-endian RAW. The app aligns image-style RAW files with the PNG layers automatically. Keep the original `dtm.raw` or `dtm_processed.raw` name when importing a native game height map. The generator may grade terrain around towns, POIs and roads. |
| Biomes | Mixed-biome PNG maps must be full world size. The app automatically snaps slightly different colors to the nearest of the five native biome colors (up to 24 per RGBA channel), and converts any other colors to opaque Forest (#004000). Small square maps are accepted only when they are a nearly uniform single biome. Color normalization occurs before nearest-neighbor downsampling, preserving orientation and hard boundaries. |
| Water | PNG mask at full world size. Opaque white pixels mark water. All other pixels are dry. The app calculates the water elevation from the terrain and caps the depth at three blocks. |
| Roads | Native `splat3.png`, full world size. Use opaque red and green and transparent black. Town tiles and POI geometry still come from the game. |

The game handles world serialization, processing and checksums. The app validates the files and publishes the entire resulting world folder. The preview process disables Epic cross-platform login and requests shutdown after the game's world-loading routine finishes processing the world files, before weather and graphics startup. Recognized fatal world-generation errors stop the operation with a diagnostic message. Failed jobs retain `game.log` and a timestamped `progress.log` in their preview folder. The app uses the selected installation's game configuration and its installed game-folder mods.

Rural dirt-road planning now checks highway endpoints in distance order, stopping at the nearest reachable point. Failed searches are reused for endpoints in the same ten-block pathing cell. This avoids the native planner's repeated route searches while retaining main highways and rural connections. If every highway endpoint is unreachable, that exit remains unconnected.

Compatibility testing used an isolated copy of V3.5.0 (b16) with the base game and its bundled Harmony mod. The app package contains the Map Maker files and uses the selected Steam installation when launched.

To rebuild the bundled bridge with a .NET SDK installed, run `powershell -ExecutionPolicy Bypass -File Build_WorldBridge.ps1`. Run `py test_biomes.py` and `py test_progress.py` for the import and progress checks. `py check_portland.py` runs an optional integration check against the local Portland source files with seed `Portland`, keeping the test output under the project's `validation` folder without publishing it.
