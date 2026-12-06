"""The AMD engines: found, run as the AMD port ran them, free of machine paths. No engine runs."""

import hashlib
import os
from pathlib import Path

from speakrail.manifest import discover, render, values_for

ROOT = Path(__file__).resolve().parent.parent
ENGINES = ROOT / "engines"
AMD_KEYS = (
    "asr/audiocpp-amd",
    "llm/llamacpp-amd",
    "llm/llamacpp-amd-e4b",
    "tts/pocket-linux",
    "tts/breeze-cpp",
)
# the engine set at main before the AMD engines arrived
MAIN_KEYS = {
    "asr/audiocpp",
    "asr/audiocpp-docker",
    "asr/stub",
    "llm/mlx",
    "llm/stub",
    "llm/strata-docker",
    "llm/vllm-docker",
    "tts/breeze-docker",
    "tts/pocket",
    "tts/pocket-docker",
    "tts/stub",
}
LLM_SERVER_ENV = {
    "GGML_VK_DISABLE_HOST_VISIBLE_VIDMEM": "1",
    "BIN_DIR": "${bin_dir}",
    "GGUF": "${gguf}",
    "LORA": "${lora}",
    "PORT": "${port_backend}",
    "LORA_SLOTS": "${lora_slots}",
    "BASE_SLOTS": "${base_slots}",
    "CTX_PER_SLOT": "${ctx_per_slot}",
    "KV_TYPE": "${kv_type}",
    "FLASH_ATTN": "${flash_attn}",
    "NGL": "${ngl}",
    "UBATCH": "${ubatch}",
    "CTX_CHECKPOINTS": "${ctx_checkpoints}",
    "SWA_FULL": "${swa_full}",
    "THREADS": "${threads}",
    "EXTRA": "${extra}",
}
LLM_PROXY_CMD = (
    "${python}",
    "-u",
    "${engine_dir}/proxy.py",
    "--upstream",
    "http://127.0.0.1:${port_backend}",
    "--port",
    "${port_main}",
    "--tokenizer",
    "${tokenizer}",
    "--lora-slots",
    "${lora_slots}",
    "--base-slots",
    "${base_slots}",
    "--ctx-per-slot",
    "${ctx_per_slot}",
    "--self-test",
    "${self_test}",
    "--request-log",
    "${request_log}",
)
LLM_PROXY_ENV = {
    "HF_HUB_OFFLINE": "1",
    "TRANSFORMERS_VERBOSITY": "error",
    "TOKENIZERS_PARALLELISM": "false",
}
LLM_PROCESSES = (
    (
        "llama-server",
        ("bash", "${engine_dir}/launch.sh"),
        "",
        LLM_SERVER_ENV,
        "http://127.0.0.1:${port_backend}/health",
    ),
    ("proxy", LLM_PROXY_CMD, "", LLM_PROXY_ENV, "http://127.0.0.1:${port_main}/health"),
)
# from the AMD port's manifests: url, ports, then each process as (name, cmd, cwd, env, health)
PORT = {
    "asr/audiocpp-amd": (
        "ws://127.0.0.1:${port_main}/v1/transcribe",
        {"main": 8765, "backend": 8090},
        (
            (
                "audiocpp",
                ("${audiocpp_dir}/audiocpp_server", "--config", "${run}/audiocpp.json"),
                "${audiocpp_dir}",
                {
                    "GGML_VK_DISABLE_HOST_VISIBLE_VIDMEM": "1",
                    "OMP_NUM_THREADS": "${threads}",
                    "OMP_WAIT_POLICY": "PASSIVE",
                },
                "http://127.0.0.1:${port_backend}/health",
            ),
            (
                "bridge",
                (
                    "${python}",
                    "-u",
                    "${engine_dir}/bridge.py",
                    "--host",
                    "127.0.0.1",
                    "--port",
                    "${port_main}",
                    "--acpp",
                    "127.0.0.1:${port_backend}",
                    "--model",
                    "voxtral-rt",
                    "--head",
                    "${head}.json",
                ),
                "",
                {},
                "tcp://127.0.0.1:${port_main}",
            ),
        ),
    ),
    "llm/llamacpp-amd": (
        "http://127.0.0.1:${port_main}/v1/completions",
        {"main": 8000, "backend": 8002},
        LLM_PROCESSES,
    ),
    "llm/llamacpp-amd-e4b": (
        "http://127.0.0.1:${port_main}/v1/completions",
        {"main": 8000, "backend": 8002},
        LLM_PROCESSES,
    ),
    "tts/pocket-linux": (
        "http://127.0.0.1:${port_main}/v1/audio/speech",
        {"main": 8091},
        (
            (
                "audiocpp",
                ("${audiocpp_dir}/audiocpp_server", "--config", "${run}/audiocpp.json"),
                "${audiocpp_dir}",
                {"OMP_NUM_THREADS": "${threads}", "OMP_WAIT_POLICY": "PASSIVE"},
                "http://127.0.0.1:${port_main}/health",
            ),
        ),
    ),
    "tts/breeze-cpp": (
        "http://127.0.0.1:${port_main}/v1/audio/speech",
        {"main": 8137},
        (
            (
                "breeze",
                (
                    "${bin_dir}/breeze-server",
                    "${gguf}",
                    "--port",
                    "${port_main}",
                    "--ws-port",
                    "-1",
                    "--parallel",
                    "2",
                    "--voices-dir",
                    "${voices_dir}",
                ),
                "${bin_dir}",
                {"GGML_VK_DISABLE_HOST_VISIBLE_VIDMEM": "1"},
                "http://127.0.0.1:${port_main}/health",
            ),
        ),
    ),
}
PATH_PARAMS = {
    "audiocpp_dir",
    "bin_dir",
    "gguf",
    "head",
    "lora",
    "tokenizer",
    "voices_dir",
    "request_log",
}
LLM_PARAMS = {
    "ctx_per_slot": "49152",
    "kv_type": "q8_0",
    "flash_attn": "on",
    "ngl": "99",
    "ubatch": "256",
    "ctx_checkpoints": "64",
    "swa_full": "0",
    "threads": "",
    "extra": "",
    "self_test": "1",
}
# every param the port set that is not a path, as the port set it
PARAMS = {
    "asr/audiocpp-amd": {"backend": "vulkan", "threads": "8"},
    "llm/llamacpp-amd": {"lora_slots": "2", "base_slots": "0", **LLM_PARAMS},
    "llm/llamacpp-amd-e4b": {"lora_slots": "3", "base_slots": "1", **LLM_PARAMS},
    "tts/pocket-linux": {"threads": "4", "default_voice": "jane"},
    "tts/breeze-cpp": {},
}
# sha256 of the port's templates: the copies must be byte-identical
TEMPLATE_SHA256 = {
    "asr/audiocpp-amd/audiocpp.json.in": (
        "30683f40bfaf2525dbc408189e51611a846421d29d91264d6f6b92c46899fcb3"
    ),
    "tts/pocket-linux/audiocpp.json.in": (
        "66562dee5fade8fdbc2b4ffec78eb909049571771b0db3d236d63a31db8cf98d"
    ),
}
# sha256 of the LLM's proxy and launcher: the port's bytes with only the header line scrubbed
# (proxy.py line 2, launch.sh line 3), so a change to a flag or a default shows here
LLM_SCRIPT_SHA256 = {
    "llm/llamacpp-amd/proxy.py": (
        "ca01b24de92a5467d2b7b8bb53bf12161a0e2aac06a96d0cf4ba355dc05c9917"
    ),
    "llm/llamacpp-amd/launch.sh": (
        "ad8729ad6168da1a65f18153c19f91e0e1670f417737c219acd1dc64826829ea"
    ),
}
# each engine's needs with home /h and models /m: its server binary under /h/bin, then its models
NEEDS = {
    "asr/audiocpp-amd": [
        "/h/bin/audiocpp-vulkan/audiocpp_server",
        "/m/voxtral/voxtral-mini-4b-realtime-2602-q4_k.gguf",
        "/m/turn_head/turn_head.vxth",
        "/m/turn_head/turn_head.vxth.json",
    ],
    "llm/llamacpp-amd": [
        "/h/bin/llamacpp-vulkan/llama-server",
        "/m/patched/gemma-4-12b-it-qat-q4_0/gemma-4-12b-it-qat-q4_0.gguf",
        "/m/lora-gguf/speakrail-12b/speakrail-12b-lora-f16.gguf",
        "/m/speakrail-12b/tokenizer/tokenizer.json",
    ],
    "llm/llamacpp-amd-e4b": [
        "/h/bin/llamacpp-vulkan/llama-server",
        "/m/patched/gemma-4-e4b-it-qat-q4_0/gemma-4-E4B_q4_0-it.gguf",
        "/m/lora-gguf/speakrail-e4b/speakrail-e4b-lora-f16.gguf",
        "/m/speakrail-e4b/tokenizer/tokenizer.json",
    ],
    "tts/pocket-linux": [
        "/h/bin/audiocpp-cpu/audiocpp_server",
        "/m/pocket/english/pocket-tts-english-q8_0.gguf",
        "/m/pocket/english/embeddings/jane.safetensors",
    ],
    "tts/breeze-cpp": [
        "/h/bin/breeze-cpp/breeze-server",
        "/m/breeze-cpp/breeze-tts-2-q8_0.gguf",
        "/m/breeze-cpp/voices/nova.breeze",
    ],
}
# shared files: link -> where it points, relative to the link's folder
SYMLINKS = {
    "asr/audiocpp-amd/bridge.py": "../audiocpp/bridge.py",
    "llm/llamacpp-amd-e4b/proxy.py": "../llamacpp-amd/proxy.py",
    "llm/llamacpp-amd-e4b/launch.sh": "../llamacpp-amd/launch.sh",
    "llm/llamacpp-amd-e4b/requirements.txt": "../llamacpp-amd/requirements.txt",
}


# how long each engine may take to answer its health check, as the port gave it
STARTUP_TIMEOUT_S = {
    "asr/audiocpp-amd": 180,
    "llm/llamacpp-amd": 300,
    "llm/llamacpp-amd-e4b": 300,
    "tts/pocket-linux": 60,
    "tts/breeze-cpp": 180,
}


def amd_files():
    for key in AMD_KEYS:
        yield from sorted(p for p in (ENGINES / key).rglob("*") if p.is_file())


def test_amd_engines_discovered():
    found = discover([ENGINES])
    for key in AMD_KEYS:
        assert key in found, key
        assert found[key].platforms == ("linux",), key


def test_amd_engines_match_the_port():
    found = discover([ENGINES])
    for key, (url, ports, processes) in PORT.items():
        e = found[key]
        assert e.url == url, key
        assert e.ports == ports, key
        got = tuple((p.name, p.cmd, p.cwd, p.env, p.health) for p in e.processes)
        assert got == processes, key
        params = {k: v for k, v in e.params.items() if k not in PATH_PARAMS}
        assert params == PARAMS[key], key
    templates = {
        str(t.relative_to(ENGINES)): hashlib.sha256(t.read_bytes()).hexdigest()
        for key in AMD_KEYS
        for t in sorted((ENGINES / key).glob("*.json.in"))
    }
    assert templates == TEMPLATE_SHA256
    scripts = {
        name: hashlib.sha256((ENGINES / name).read_bytes()).hexdigest()
        for name in LLM_SCRIPT_SHA256
    }
    assert scripts == LLM_SCRIPT_SHA256


def test_no_absolute_home_paths():
    for f in amd_files():
        text = f.read_text()
        assert "/home/" not in text, f
        assert "~/" not in text, f


def test_shared_files_are_relative_symlinks_inside_the_repo():
    links = {
        str(p.relative_to(ENGINES)): os.readlink(p)
        for key in AMD_KEYS
        for p in (ENGINES / key).iterdir()
        if p.is_symlink()
    }
    assert links == SYMLINKS
    for link in links:
        path = ENGINES / link
        target = path.resolve()
        assert target.is_relative_to(ENGINES.resolve()), link
        assert target.is_file(), link
    bridge = ENGINES / "asr" / "audiocpp-amd" / "bridge.py"
    assert bridge.read_bytes() == (ENGINES / "asr" / "audiocpp" / "bridge.py").read_bytes()


def test_needs_list_binaries_and_models(tmp_path):
    found = discover([ENGINES])
    for key, expected in NEEDS.items():
        e = found[key]
        values = values_for(e, Path("/h"), Path("/m"), tmp_path, python="/py")
        needs = [render(n, values, key) for n in e.needs]
        assert needs == expected, key
        ggufs = [values[k] for k in e.params if values[k].endswith(".gguf")]
        assert ggufs and set(ggufs) <= set(needs), key


def test_existing_engine_set_unchanged():
    assert set(discover([ENGINES])) - set(AMD_KEYS) == MAIN_KEYS


def test_amd_engine_startup_timeouts_match_the_port():
    found = discover([ENGINES])
    assert {key: found[key].startup_timeout_s for key in AMD_KEYS} == STARTUP_TIMEOUT_S
