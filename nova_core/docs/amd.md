# AMD on Linux (Vulkan)

Nova runs on one AMD GPU with llama.cpp and audio.cpp built for Vulkan, and Pocket TTS on the CPU. The setups were measured on an RX 9070 XT (16 GB) desktop with the GPU shared with the desktop. The `amd` platform (`platforms/amd/`) picks the Radeon with the most VRAM over 8 GiB; it keeps 1.5 GB free and never unloads by itself, since the GPU is shared and started by hand.

None of this comes from the installer: the builds and the model files are made by the helpers in `scripts/amd/`, run from the repository root. Every build script takes `--dry-run`, which prints each command and runs none.

## Requirements

- Linux with the Mesa RADV Vulkan driver, the Vulkan loader and headers, and `glslc` (shaderc), which ggml-vulkan uses to compile its shaders. `vulkaninfo` should list the card.
- `git`, `cmake` (3.21 or later), `ninja`, a C++17 compiler and OpenMP (`libgomp`).
- The SPIRV headers (`spirv/unified1/spirv.hpp`). Without the system package the build scripts install the pinned copy below into their scratch folder; the host is not changed.
- `uv`, for the llama.cpp venv that the model helpers run in.
- Disk: about 18 GB for the 12B, 14 GB for E4B and 29 GB for both: the downloads (about 10.7, 8.7 and 16 GB), plus the patched copy of each Gemma GGUF (7.0 and 5.2 GB, less where the file system lets `cp --reflink` share it) and the converted LoRA; and room for the build trees while they build.

Builds go into `$NOVA_HOME/bin/<build-name>` (`$NOVA_HOME` defaults to `~/.nova`), where the AMD engines look for them. The helpers honour only `NOVA_HOME` and `MODELS_DIR` (the models folder, default `$NOVA_HOME/models`); Nova's other ways of naming its home (`SPEAKRAIL_HOME`, the config file's `home`) are not read here, so set `NOVA_HOME` to the same folder. Sources and build trees are scratch, in `${TMPDIR:-/tmp}/nova-amd-build` (`BUILD_ROOT` moves it); the llama.cpp checkout there, `$LLAMACPP_SRC`, also holds the venv the model helpers use, so keep it until the models are made. Logs are in `$NOVA_HOME/logs/`. `JOBS` sets the build's parallelism (default 6) and builds run at `nice 19`.

## Pinned commits

| What | Repository | Commit | Used by |
|---|---|---|---|
| llama.cpp | `https://github.com/ggml-org/llama.cpp` | `1a24df163920a4744a95373d178d790b72a9bb2f` | `build_llamacpp.sh`, `convert_lora.sh`, `patch_gguf_rows.py` |
| audio.cpp (Speakrail's fork, the commit `engines/audiocpp.toml` pins) | `https://github.com/speakrail/audio.cpp` | `c40b5e0b5eeab8ca39f134cf60691bfc2a7c67b7` | `build_audiocpp.sh` |
| SPIRV-Headers, build only (`vulkan-sdk-1.4.363.0`) | `https://github.com/KhronosGroup/SPIRV-Headers` | `496543121ce6419f23d6fa5d7194ba66c36212d2` | both Vulkan builds, when the system has no headers |

Move a pin only together with an engine test and a tape replay on the configs that use it.

The measured llama.cpp build also carried one local, uncommitted edit to `tools/server/server-context.cpp`, gated by the environment variable `LLAMA_SERVER_CKPT_SINGLE`: it is off unless that variable is set, nothing in Nova sets it, and it measured no gain, so a clean build at the pin behaves the same.

## Build order

First make the checkout's own Python, which the helpers below and `novactl.sh` run:
`python3.12 -m venv .venv && .venv/bin/pip install -e nova_core`. Then the engines and the models:

```bash
export NOVA_HOME=${NOVA_HOME:-$HOME/.nova}
export LLAMACPP_SRC=${LLAMACPP_SRC:-${TMPDIR:-/tmp}/nova-amd-build/llama.cpp}
scripts/amd/build_llamacpp.sh cpu vulkan venv   # bin/llamacpp-cpu, bin/llamacpp-vulkan and the llama.cpp venv
scripts/amd/build_audiocpp.sh cpu vulkan        # bin/audiocpp-cpu (Pocket), bin/audiocpp-vulkan (Voxtral)
.venv/bin/python -I scripts/amd/fetch_models.py 12b e4b
"$LLAMACPP_SRC/.venv/bin/python" -I scripts/amd/patch_gguf_rows.py --home "$NOVA_HOME" --models "${MODELS_DIR:-$NOVA_HOME/models}" --llamacpp "$LLAMACPP_SRC" all
scripts/amd/convert_lora.sh 12b e4b
```

Then the engines' own Python environments (the recognizer's bridge and the LLM proxy; this needs `uv` and the network, not the GPU): `scripts/amd/novactl.sh install --config <name>` runs Nova's `engine install` for each engine of that config, into `$NOVA_HOME/envs/`. `novactl.sh preflight` says NOT READY, with this command, while one is missing. `novactl.sh doctor` is the read-only first-run check: PASS/WARN/FAIL lines with the one fix each for Python, `nova.toml` and the layout, every build and model file, the GPU, its driver and runtime, the free VRAM, the access key, the ports and the Breeze voices; it starts nothing and exits 1 while anything failed. `--config` also takes a config of your own from `<home>/configs/`: novactl reads its engines, files, ports and GPUs from `speakrail config show`, and checks every GPU the config uses against its `[gpu_guard]` limit in `nova.toml` (3.0 GB of used VRAM by default; `VRAM_MAX_USED_GB` overrides it for every GPU).

`LLAMACPP_SRC` is the same default the build scripts use; export another folder there to keep the checkout elsewhere. A folder that already holds a llama.cpp clone at another commit is fetched into and checked out at the pin (a detached HEAD), so give the helpers their own folder rather than a clone you work in. Only the 12B or only E4B: give just `12b` or `e4b` to the last three. `patch_gguf_rows.py` loads `libggml-base.so` from the cpu build, so build `cpu` first even for a Vulkan-only setup. The CPU builds also let a setup run without the GPU (llama.cpp's `bin_dir` set to `${home}/bin/llamacpp-cpu`, `ngl` 0, the recognizer's `backend` `cpu`).

With an NVIDIA card beside the Radeon, the recognizer can run there on a CUDA build: `scripts/amd/build_audiocpp.sh cuda` makes `bin/audiocpp-cuda` (only when asked; the default stays `cpu vulkan`). It needs the CUDA toolkit: `nvcc` on `PATH`, in `/opt/cuda/bin` or in `$CUDA_HOME/bin`, else it stops with one line saying so. `CUDA_ARCH` sets the architectures it builds for (default `native`, the cards in this machine). A setup config then points the recognizer at it (its params `audiocpp_dir = "${home}/bin/audiocpp-cuda"` and `backend = "cuda"`) and sends it to that card with `[gpu] asr = "nvidia"`; `docs/adding-a-config.md` has the example.

## Breeze-TTS-2.cpp (by hand)

Only `amd-e4b-48k-breeze` needs it. There is no build script: the measured build was `HoppouAI/Breeze-TTS-2.cpp` at commit `155e60818433ea6322367aff8f8436ba790f6fbe`, built with its own instructions and Vulkan on (it needs the same SPIRV headers: without the system package, add `-DCMAKE_PREFIX_PATH=<scratch>/spirv-headers-install` and put its `include` on `CPATH`, as the build scripts do). Its binaries find their libraries through the build tree, so build it where it stays and point the engine at the build folder:

```bash
export NOVA_HOME=${NOVA_HOME:-$HOME/.nova}
git clone --recursive https://github.com/HoppouAI/Breeze-TTS-2.cpp "$NOVA_HOME/src/Breeze-TTS-2.cpp"
git -C "$NOVA_HOME/src/Breeze-TTS-2.cpp" checkout 155e60818433ea6322367aff8f8436ba790f6fbe
git -C "$NOVA_HOME/src/Breeze-TTS-2.cpp" submodule update --init --recursive
cmake -S "$NOVA_HOME/src/Breeze-TTS-2.cpp" -B "$NOVA_HOME/src/Breeze-TTS-2.cpp/build" -DCMAKE_BUILD_TYPE=Release -DBREEZE_VULKAN=ON
nice -n 19 cmake --build "$NOVA_HOME/src/Breeze-TTS-2.cpp/build" -j "${JOBS:-6}"
mkdir -p "$NOVA_HOME/bin"
ln -s ../src/Breeze-TTS-2.cpp/build "$NOVA_HOME/bin/breeze-cpp"   # tts/breeze-cpp looks for bin/breeze-cpp/breeze-server
```

The engine also needs `${models}/breeze-cpp/breeze-tts-2-q8_0.gguf` (the q8_0 conversion linked from Breeze-TTS-2.cpp's README) and a saved voice `${models}/breeze-cpp/voices/nova.breeze`, made with Breeze-TTS-2.cpp's voice saving. Breeze TTS 2's weights and what they generate are for research and non-commercial use only.

## Model files

`fetch_models.py` fetches these with Nova's own downloader (resumable; large files checked by sha256), into Nova's models folder (`MODELS_DIR`, or `$NOVA_HOME/models`). `--dry-run` lists them without going online. The AMD configs have no `[[download]]` tables because the LLM files are made from these, below.

| Model | Repository @ commit | Folder | Files |
|---|---|---|---|
| turn head | `speakrail/speakrail-voxtral-realtime-2602-turnhead-2611` @ `f0cfe64e4941c95d3cac650bd7773ea0f75b284c` | `turn_head` | `turn_head.vxth`, `turn_head.vxth.json` |
| Voxtral q4_k | `audio-cpp/audio.cpp-gguf` @ `fd2fe4c3195bc410f8b817bf7c7519fd822686fb` | `voxtral` | `voxtral-mini-4b-realtime-2602-q4_k.gguf` |
| Pocket, English | `audio-cpp/audio.cpp-gguf` @ `661a224e9d9adbd49c01626f85e426f5f425d771` | `pocket/english` | `pocket-tts-english-q8_0.gguf`, `embeddings/*.safetensors` |
| Speakrail 12B adapter | `speakrail/gemma-4-12B-it-qat-Speakrail` @ `f1004b2763dafee266f108bb2f5167554b984c48` | `speakrail-12b` | the LoRA, `token_rows.safetensors`, `tokenizer/` |
| Gemma 12B QAT Q4_0 GGUF | `google/gemma-4-12B-it-qat-q4_0-gguf` @ `29d097773436b69ff9feafd636ab4cf873786537` | `gguf/gemma-4-12b-it-qat-q4_0` | `gemma-4-12b-it-qat-q4_0.gguf` |
| 12B unquantized config | `google/gemma-4-12B-it-qat-q4_0-unquantized` @ `b6ed86275a6a5735884e208bfed95b445a684ca2` | `base/gemma-4-12b-it-qat-q4_0-unquantized` | config and tokenizer only |
| Speakrail E4B adapter | `speakrail/gemma-4-E4B-it-qat-Speakrail-181026` @ `41d5549664bd1422f679bb32c3e83ebee9b896ee` | `speakrail-e4b` | the LoRA, `token_rows.safetensors`, `tokenizer/` |
| Gemma E4B QAT Q4_0 GGUF | `google/gemma-4-E4B-it-qat-q4_0-gguf` @ `4b4a2c1d584be7264f87aac328a1bc739ce81b6c` | `gguf/gemma-4-e4b-it-qat-q4_0` | `gemma-4-E4B_q4_0-it.gguf` |
| E4B unquantized config | `google/gemma-4-E4B-it-qat-q4_0-unquantized` @ `476025a01dbf99361c062bbeca3d6a76bb4c4566` | `base/gemma-4-e4b-it-qat-q4_0-unquantized` | config and tokenizer only |

Then the made files, with the sha256 of the measured ones (`PATCHED.json` beside a patched GGUF records its own):

| File | Made by | sha256 |
|---|---|---|
| `patched/gemma-4-12b-it-qat-q4_0/gemma-4-12b-it-qat-q4_0.gguf` | `patch_gguf_rows.py 12b` (rows 6-27 into Google's GGUF) | `35ed96d47baa4102eb39c72f18962984e6614623e7bd3d4ff7aceaea931327b1` |
| `patched/gemma-4-e4b-it-qat-q4_0/gemma-4-E4B_q4_0-it.gguf` | `patch_gguf_rows.py e4b` | `dc191bff215ff0642867ac2994cd77b0742e5cad0a6e9fc49a5dc529e6424c96` |
| `lora-gguf/speakrail-12b/speakrail-12b-lora-f16.gguf` | `convert_lora.sh 12b` (656 tensors) | `87a250a3e46ec7aa8aaec9ce7abb0eaf3cac79de25d8f684d3a9b67bf6365aec` |
| `lora-gguf/speakrail-e4b/speakrail-e4b-lora-f16.gguf` | `convert_lora.sh e4b` (516 tensors) | `dc07ad2cb67410b3c71edc8a5d0613befe5c674ef3089d6b1cad3b408d007a1e` |

An engine whose build or model file is missing says which in its `needs` check, before anything starts.

## The three configs

All three are experimental, so they run only when asked for by name (`speakrail run --config <name>`).

| Config | Pick it when | Peak VRAM |
|---|---|---|
| `amd-12b-48k` | a 16 GB card and the best replies: Gemma 12B with a 48k context. No notes (a base slot does not fit beside two 48k slots), and slower: 1060/1760 ms from the last word to the ear | 12.8 GB |
| `amd-e4b-48k` | a 12 GB card, or a 16 GB card that also runs other things: Gemma E4B with a 48k context and notes on, 800/1050 ms | 9.3 GB |
| `amd-e4b-48k-breeze` | as `amd-e4b-48k` with Breeze TTS 2 (non-commercial) in place of Pocket, for the nicer voice, on a 16 GB card | 13.0 GB |

A fourth, `amd-nvidia-split`, is for a machine with a second, NVIDIA card: the 12B and Breeze stay on the AMD card and the recognizer runs on audio.cpp's CUDA build on the NVIDIA one (14.0 GB and 4.0 GB, both estimates). Build audio.cpp with CUDA into `$NOVA_HOME/bin/audiocpp-cuda` for it, and see `docs/configuration.md` (`layout = "amd-nvidia-split"`) for naming it in `nova.toml`.

The 12B and E4B LLM files are separate: fetch, patch and convert only the one the config uses.
