"""The AMD configs on fake machines: where they resolve, where they are refused, and that the other
platforms resolve as before. No GPU and no models."""

from pathlib import Path

import pytest
from speakrail.hardware import Hardware
from speakrail.manifest import discover
from speakrail.resolver import ResolveError, discover_configs, options, resolve

ROOT = Path(__file__).resolve().parent.parent
ENGINES = discover([ROOT / "engines"])
CONFIGS = discover_configs([ROOT / "configs"])
AMD_CONFIGS = ("amd-12b-48k", "amd-e4b-48k", "amd-e4b-48k-breeze")


def amd(mem=16.0):
    return Hardware("amd", "AMD Radeon RX 9070/9070 XT/9070 GRE", mem, mem, "dedicated", 1.5, 200)


def nvidia(mem=23.99):
    return Hardware("cuda", "NVIDIA GeForce RTX 4090", mem, mem, "dedicated", 1.0, 200)


def mac(mem=24):
    return Hardware("apple", "Apple M4 Pro", mem, mem * 0.7, "unified", 4.0, 200)


def run(hw, **kw):
    return resolve(CONFIGS, ENGINES, hw, models="/m", home="/h", **kw)


E4B_OVERRIDES = {
    "lora_slots": "3",
    "base_slots": "1",
    "ctx_per_slot": "49152",
    "kv_type": "q8_0",
    "ctx_checkpoints": "16",
}
# name -> (engines by role, memory_peak_gib, [params] overrides), as in the AMD port's configs
EXPECTED = {
    "amd-12b-48k": (
        {"asr": "asr/audiocpp-amd", "tts": "tts/pocket-linux", "llm": "llm/llamacpp-amd"},
        12.8,
        {
            "llm/llamacpp-amd": {
                "lora_slots": "2",
                "base_slots": "0",
                "ctx_per_slot": "49152",
                "kv_type": "q8_0",
                "ctx_checkpoints": "16",
            }
        },
    ),
    "amd-e4b-48k": (
        {"asr": "asr/audiocpp-amd", "tts": "tts/pocket-linux", "llm": "llm/llamacpp-amd-e4b"},
        9.3,
        {"llm/llamacpp-amd-e4b": E4B_OVERRIDES},
    ),
    "amd-e4b-48k-breeze": (
        {"asr": "asr/audiocpp-amd", "tts": "tts/breeze-cpp", "llm": "llm/llamacpp-amd-e4b"},
        13.0,
        {"llm/llamacpp-amd-e4b": E4B_OVERRIDES},
    ),
}


@pytest.mark.parametrize("name", AMD_CONFIGS)
def test_amd_12b_resolves_on_a_16gib_amd_host(name):
    """the plan's name; parametrized over all three AMD configs"""
    engines, peak, overrides = EXPECTED[name]
    r = run(amd(16.0), pinned=name)
    assert r.config.name == name
    assert {role: e.id for role, e in r.engines.items()} == engines
    assert r.config.memory_peak_gib == peak
    assert r.config.params == overrides


def test_amd_12b_refused_on_8gib_with_the_memory_reason():
    with pytest.raises(ResolveError) as e:
        run(amd(8.0), pinned="amd-12b-48k")
    assert str(e.value) == (
        "amd-12b-48k doesn't fit: needs up to 12.8 GB of GPU memory, more than the 8 GB here. "
        "Use --force to try anyway"
    )


def test_amd_configs_not_offered_on_cuda_or_apple_hosts():
    for hw in (nvidia(), mac()):
        assert not {o.config.name for o in options(CONFIGS, hw, ENGINES)} & set(AMD_CONFIGS)
        for name in AMD_CONFIGS:
            with pytest.raises(ResolveError) as e:
                run(hw, pinned=name)
            assert f"needs platform amd, this is {hw.platform}" in str(e.value)


def test_existing_configs_resolve_as_before():
    assert run(nvidia(23.99)).config.name == "nvidia-12b-24gb"
    assert run(nvidia(15.99)).config.name == "nvidia-e4b-16gb"
    assert run(mac(24)).config.name == "mac-e4b"


def test_every_amd_config_names_existing_engines_and_fidelity_reference():
    for name in AMD_CONFIGS:
        c = CONFIGS[name]
        assert c.platform == "amd", name
        for eid in c.engines.values():
            assert eid in ENGINES, (name, eid)
        reference = ROOT / "verify" / "fidelity" / f"{c.fidelity['reference']}.json"
        assert reference.is_file(), (name, reference)


# each config's [harness] as the AMD port tuned it (turn_k with the turn head, the voice per TTS)
_HARNESS_COMMON = {
    "llm_lora": "speakrail",
    "llm_base_model": "speakrail-base",
    "turn_k": 1,
    "spec": True,
    "ant4": "",
    "peek_frames": 10,
    "tool_hold_ms": 300,
}
HARNESS = {
    "amd-12b-48k": {
        **_HARNESS_COMMON,
        "tokenizer_dir": "${models}/speakrail-12b/tokenizer",
        "voice": "jane",
        "notes": False,
    },
    "amd-e4b-48k": {
        **_HARNESS_COMMON,
        "tokenizer_dir": "${models}/speakrail-e4b/tokenizer",
        "voice": "jane",
        "notes": True,
    },
    "amd-e4b-48k-breeze": {
        **_HARNESS_COMMON,
        "tokenizer_dir": "${models}/speakrail-e4b/tokenizer",
        "voice": "nova",
        "notes": True,
    },
}


def test_amd_config_harness_tables_match_the_port():
    for name in AMD_CONFIGS:
        assert CONFIGS[name].harness == HARNESS[name], name
