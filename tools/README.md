# tools/

The Python side of the planner. The engine (`engine-rs`, Rust; the site runs it as WebAssembly) simulates every
harvest and scores every layout; `layout.py` asks it, and the helper uses `save_layout.py` to write saves.

| file | what it is |
|---|---|
| `odin.py`, `enums.py` | reader and writer for the save's binary format (Sirenix Odin), the game's enums |
| `decode_save.py` | `meta1.yankai` -> JSON (buildings, chunks, characters, resources) |
| `save_layout.py` | writes new building positions into a save, then re-reads and diffs it; refuses on any surprise |
| `save_buy.py` | makes purchases (upgrade, new building, plot, a resource tile taken down) in a save exactly as the game writes them, then re-reads and checks it; refuses what the game would not allow |
| `layout.py`, `economy.py`, `harvest_sim.py`, `fdlibm.py` | the layout search's command line around engine-rs (`bxp`) |
| `upgrades_available.py`, `cards.py` | upgrade costs; card text from a level's numbers |
| `extract_gamedata.py`, `unity_assets.py`, `native_values.py`, `native_emu.py`, `desc_params.py`, `build_addrmap.py` | read the game's data and code (see below) |
| `build_web_data.py`, `strip_game_text.py` | build `web/app/src/data/gamedata.json`; strip the game's wording |

Decode a save (your own copy, never the live file while the game runs):

    python3 tools/decode_save.py path/to/meta1.yankai --out data/save.json

Run the layout search on it from the command line:

    python3 tools/layout.py --help

## Regenerating the game data

Only needed after a game update. The shipped data is from version 1.308 (December 2026). You need your own copy of
the game, a Python venv with `UnityPy TypeTreeGeneratorAPI unicorn pefile capstone dnfile`, and
[Cpp2IL](https://github.com/SamboyCoding/Cpp2IL) (`2022.1.0-pre-release.21`).

1. Copy from the game folder (`steamapps\common\BALLxPIT\`) into `data/raw/game/`: `GameAssembly.dll`,
   `Balls_Data/il2cpp_data/Metadata/global-metadata.dat`, `globalgamemanagers*`, `resources.assets`,
   `sharedassets*.assets`. `data/raw/` is git-ignored; never commit game files.
2. Run:

        Cpp2IL --force-binary-path data/raw/game/GameAssembly.dll --force-metadata-path data/raw/game/global-metadata.dat \
          --force-unity-version 6000.0.62f1 --output-as dummydll --output-to data/raw/cpp2il/dll
        Cpp2IL ... --use-processor attributeinjector --output-as dummydll --output-to data/raw/cpp2il/dll_addr
        venv/bin/python tools/build_addrmap.py Assembly-CSharp mscorlib UnityEngine.CoreModule
        venv/bin/python tools/extract_gamedata.py   # assets -> data/buildings.json, characters.json, loc_en.json
        venv/bin/python tools/native_values.py      # emulated code values -> data/native_values.json
        venv/bin/python tools/desc_params.py        # emulated description numbers -> data/desc_params.json
        venv/bin/python tools/extract_gamedata.py   # merge the two above into buildings.json / characters.json
        python3 tools/build_web_data.py             # -> web/app/src/data/gamedata.json
        python3 web/app/scripts/build-appdata.py    # -> web/app/src/data/appdata.json
        python3 tools/strip_game_text.py            # remove the game's wording before committing

`tools/enums.py` was generated from Cpp2IL's `diffable-cs` output; regenerate it if the enums change. The IL2CPP
addresses hard-coded in `native_values.py` and `desc_params.py` belong to the 1.308 build and must be found again
after an update. Then run the tests (`cd web && npm test`) and set `GAME_VERSION` in `tools/build_web_data.py`.
