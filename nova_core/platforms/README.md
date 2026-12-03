# Platforms

One folder per hardware family. `platform.toml` holds the memory rules; `detect.py` has a `detect()` that returns what it finds, or None if this isn't the machine. To add a family, add a folder; nothing in core changes.

| Platform | Detects | Memory |
|---|---|---|
| `apple` | Apple Silicon | unified, 4 GB kept free |
| `cuda` | the largest NVIDIA GPU `nvidia-smi` reports, also under WSL2 | dedicated, 1 GB kept free |
| `amd` | the discrete Radeon with the most VRAM (over 8 GiB), from amdgpu sysfs | dedicated, 1.5 GB kept free; never unloads by itself |

Every platform is asked, and the one whose card has the most memory wins; the folder order (`amd`, `apple`, `cuda`, then the home's `platforms/`) only breaks a tie. A machine with a 16 GB Radeon and a 6 GB GeForce runs on `amd`, one with a 24 GB GeForce and a 16 GB Radeon on `cuda`. To choose instead, pin the platform in `nova.toml` (`[stack] platform = "amd"`) or with `NOVA_PLATFORM=amd`: then only that platform is asked, and if it finds nothing Nova says so and does not start.

## Which GPU the engines use

`detect.py` also gives the chosen card's PCI slot (`pci_slot`, like `0000:01:00.0`). The Vulkan engines (llama.cpp, audio.cpp, Breeze-TTS-2.cpp, all on ggml) would otherwise use every GPU they find, splitting a model across a Radeon and a GeForce. So on a machine with more than one display controller, Nova runs `vulkaninfo` once, finds the device at that slot in its list, and starts every engine with `GGML_VK_VISIBLE_DEVICES` set to that device's index. ggml reads that variable as indices into the Vulkan loader's device list (`enumeratePhysicalDevices`, `ggml/src/ggml-vulkan/ggml-vulkan.cpp`), which is the list `vulkaninfo` prints, in the same order; the order is the loader's, not the PCI bus's, which is why the index is looked up rather than assumed. An engine's own `env` in its `engine.toml` still wins. A platform whose `detect.py` gives no `pci_slot` is pinned to the first card of its vendor in that list (`amd` to AMD, `cuda` to NVIDIA). A config can move one engine to another card with a `[gpu]` table (see `docs/adding-a-config.md`).

With one GPU nothing is added and `vulkaninfo` does not run. If `vulkaninfo` is missing or fails, or does not list the card, Nova logs a warning and starts the engines unpinned. `speakrail config gpus` prints the device list and what each engine would get (its driver manifest and index), without starting anything.

The index alone is not enough: the loader still loads every vendor's driver into each engine, and a GeForce's driver loaded beside a Radeon slows the Radeon's engines even though they never use the GeForce (measured with `amd-12b-48k`: the LLM's replies took more than twice as long with both drivers as with the Radeon's alone). So each engine also gets `VK_DRIVER_FILES` (and `VK_ICD_FILENAMES`, for loaders older than 1.3.207) naming the one driver manifest that lists its card, and `GGML_VK_VISIBLE_DEVICES` becomes the card's index in that driver's own list. Nova does not map vendor names to file names: it finds the manifests (`*.json`) in the loader's search folders (Vulkan-Loader `docs/LoaderDriverInterface.md`, "Driver Discovery on Linux": the XDG config folders, `/etc/vulkan/icd.d`, the XDG data folders including `~/.local/share`, `/usr/local/share` and `/usr/share`), runs `vulkaninfo` once with each manifest alone, and picks the one whose list holds the card's PCI slot (if two drivers list it, such as AMDVLK beside RADV, the first found wins and a warning names both); two cards of one vendor are told apart by slot, and a CPU driver (lavapipe) never matches. If no manifest lists the card, the engine gets the index alone, as above, with a warning.

A CUDA build (audio.cpp's `cuda` variant) reads neither variable. So an engine whose card is an NVIDIA card also gets `CUDA_VISIBLE_DEVICES` set to that card's GPU UUID, from one `nvidia-smi --query-gpu=pci.bus_id,uuid` (asked only on a machine with more than one display controller, only when an engine is on an NVIDIA card, once for all of them, and before an engine's start-up time starts). If `nvidia-smi` is missing, fails or does not list the card, the variable is left out, with one warning. Engines on other cards get nothing new.

`reserve_gib` is memory kept free for the OS and other apps. A config fits if its measured peak plus the reserve fits in the machine's memory.
