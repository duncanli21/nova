"""Which GPU each engine runs on: vulkaninfo's device list read from fake text, the PCI bus from a
fake sysfs tree, and the environment each engine gets. No GPU is read and no vulkaninfo runs."""

import socket
import subprocess
import sys
import types
from pathlib import Path

import pytest
from speakrail import config, gpus
from speakrail.hardware import Hardware
from speakrail.manifest import load_manifest
from speakrail.resolver import ConfigError, load_config
from speakrail.supervisor import Supervisor

AMD, NVIDIA = "0x1002", "0x10de"
RADEON = (AMD, "AMD Radeon Example", "0000:01:00.0")
GEFORCE = (NVIDIA, "NVIDIA GeForce Example", "0000:02:00.0")


def vulkaninfo_text(*cards) -> str:
    """the parts of `vulkaninfo`'s text that matter, laid out as it prints them: a surfaces section
    naming each GPU (ignored), then one GPU<n>: block per device, in the loader's order"""
    out = ["==========", "VULKANINFO", "==========", "", "Presentable Surfaces:", "=" * 21]
    out += [f"GPU id : {i} ({name}) [VK_KHR_xcb_surface]:" for i, (_, name, _) in enumerate(cards)]
    out += ["", "Device Properties and Extensions:", "=" * 33]
    for i, (vendor, name, slot) in enumerate(cards):
        domain, bus, rest = slot.split(":")
        device, function = rest.split(".")
        out += [
            f"GPU{i}:",
            "VkPhysicalDeviceProperties:",
            "---------------------------",
            "\tapiVersion        = 1.4.363 (4211051)",
            f"\tvendorID          = {vendor}",
            "\tdeviceType        = PHYSICAL_DEVICE_TYPE_DISCRETE_GPU",
            f"\tdeviceName        = {name}",
            "",
            "VkPhysicalDevicePCIBusInfoPropertiesEXT:",
            "----------------------------------------",
            f"\tpciDomain   = {int(domain, 16)}",
            f"\tpciBus      = {int(bus, 16)}",
            f"\tpciDevice   = {int(device, 16)}",
            f"\tpciFunction = {int(function, 16)}",
            "",
        ]
    return "\n".join(out) + "\n"


def runner(text: str = "", code: int = 0, raises: Exception | None = None):
    """a fake subprocess.run for vulkaninfo that counts its calls"""

    def run(cmd, **_):
        run.calls += 1
        if raises:
            raise raises
        return subprocess.CompletedProcess(cmd, code, stdout=text, stderr="")

    run.calls = 0
    return run


def pci_bus(root: Path, *devices: tuple[str, str]) -> Path:
    """a fake /sys/bus/pci/devices: (slot, class) per device"""
    for slot, cls in devices:
        d = root / slot
        d.mkdir(parents=True)
        (d / "class").write_text(cls + "\n")
    return root


TWO_CARDS = (("0000:01:00.0", "0x030000"), ("0000:02:00.0", "0x030000"))


GEFORCE_UUID = "GPU-00000000-1111-2222-3333-444444444444"
# `nvidia-smi --query-gpu=pci.bus_id,uuid --format=csv,noheader` on a GeForce beside a Radeon
NVIDIA_SMI_UUIDS = f"00000000:02:00.0, {GEFORCE_UUID}\n"


def no_cuda() -> dict[str, str] | None:
    raise AssertionError("nvidia-smi asked where no engine is on an NVIDIA card")


def placement(tmp_path, slot, text="", run=None, bus=TWO_CARDS) -> gpus.Placement:
    """a placement whose driver manifests list nothing: the GGML index alone"""
    return gpus.Placement(
        slot,
        probe=lambda: gpus.vulkan_devices(run or runner(text)),
        displays=lambda: gpus.display_controllers(pci_bus(tmp_path / "pci", *bus)),
        drivers=list,
        probe_cuda=lambda: gpus.cuda_uuids(runner(NVIDIA_SMI_UUIDS)),
    )


# ---------------------------------------------------------------- reading vulkaninfo


def test_parse_reads_each_device_in_loader_order_with_its_pci_slot():
    text = vulkaninfo_text(RADEON, GEFORCE)
    assert gpus.parse_vulkaninfo(text) == [
        gpus.VulkanDevice(0, AMD, "AMD Radeon Example", "0000:01:00.0"),
        gpus.VulkanDevice(1, NVIDIA, "NVIDIA GeForce Example", "0000:02:00.0"),
    ]


def test_parse_keeps_the_loader_order_when_the_geforce_comes_first():
    devices = gpus.parse_vulkaninfo(vulkaninfo_text(GEFORCE, RADEON))
    assert [(d.index, d.pci_slot) for d in devices] == [(0, "0000:02:00.0"), (1, "0000:01:00.0")]


def test_parse_writes_bus_numbers_in_hex():
    devices = gpus.parse_vulkaninfo(vulkaninfo_text((AMD, "card", "0001:1a:00.1")))
    assert devices[0].pci_slot == "0001:1a:00.1"


def test_a_device_without_pci_bus_info_has_no_slot():
    text = vulkaninfo_text(RADEON).replace("pci", "xyz")
    assert gpus.parse_vulkaninfo(text)[0].pci_slot == ""


def test_vulkan_devices_is_none_when_vulkaninfo_is_missing_fails_or_hangs():
    assert gpus.vulkan_devices(runner(raises=FileNotFoundError("vulkaninfo"))) is None
    assert gpus.vulkan_devices(runner(code=1)) is None
    assert gpus.vulkan_devices(runner(raises=subprocess.TimeoutExpired("vulkaninfo", 1))) is None


def test_the_display_controllers_leave_out_a_cards_audio_function(tmp_path):
    bus = pci_bus(tmp_path, *TWO_CARDS, ("0000:02:00.1", "0x040300"), ("0000:00:14.0", "0x0c0330"))
    assert gpus.display_controllers(bus) == ["0000:01:00.0", "0000:02:00.0"]


def test_no_pci_bus_is_no_display_controller(tmp_path):
    assert gpus.display_controllers(tmp_path / "none") == []


# ---------------------------------------------------------------- the environment of an engine


def test_amd_16gb_beside_nvidia_6gb_pins_every_engine_to_the_radeon(tmp_path):
    p = placement(tmp_path, "0000:01:00.0", vulkaninfo_text(RADEON, GEFORCE))
    assert {role: p.env(role) for role in ("asr", "tts", "llm")} == {
        "asr": {"GGML_VK_VISIBLE_DEVICES": "0"},
        "tts": {"GGML_VK_VISIBLE_DEVICES": "0"},
        "llm": {"GGML_VK_VISIBLE_DEVICES": "0"},
    }


def test_the_index_follows_the_loader_order_not_the_bus_order(tmp_path):
    p = placement(tmp_path, "0000:01:00.0", vulkaninfo_text(GEFORCE, RADEON))
    assert p.env("llm") == {"GGML_VK_VISIBLE_DEVICES": "1"}


def test_nvidia_24gb_beside_amd_16gb_pins_to_the_geforce(tmp_path):
    p = placement(tmp_path, "0000:02:00.0", vulkaninfo_text(RADEON, GEFORCE))
    assert p.env("llm") == {"GGML_VK_VISIBLE_DEVICES": "1", "CUDA_VISIBLE_DEVICES": GEFORCE_UUID}


def test_one_display_controller_is_a_no_op_without_running_vulkaninfo(tmp_path):
    run = runner(vulkaninfo_text(RADEON))
    p = placement(tmp_path, "0000:01:00.0", run=run, bus=TWO_CARDS[:1])
    assert p.env("llm") == {}
    assert run.calls == 0


def test_one_vulkan_device_is_a_no_op(tmp_path):
    p = placement(tmp_path, "0000:01:00.0", vulkaninfo_text(RADEON))
    assert p.env("llm") == {}


def test_a_platform_without_a_slot_is_a_no_op(tmp_path):
    run = runner(vulkaninfo_text(RADEON, GEFORCE))
    assert placement(tmp_path, "", run=run).env("llm") == {}
    assert run.calls == 0


def test_vulkaninfo_runs_once_for_all_engines(tmp_path):
    run = runner(vulkaninfo_text(RADEON, GEFORCE))
    p = placement(tmp_path, "0000:01:00.0", run=run)
    for role in ("asr", "tts", "llm"):
        p.env(role)
    assert run.calls == 1


@pytest.mark.parametrize(
    "run",
    [
        runner(raises=FileNotFoundError("vulkaninfo")),
        runner(code=1),
        runner(raises=subprocess.TimeoutExpired("vulkaninfo", 1)),
        runner("no devices here\n"),
    ],
    ids=["missing", "fails", "hangs", "unreadable"],
)
def test_a_failed_probe_starts_unpinned_with_one_warning(tmp_path, caplog, run):
    p = placement(tmp_path, "0000:01:00.0", run=run)
    assert [p.env(role) for role in ("asr", "llm")] == [{}, {}]
    warnings = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
    assert len(warnings) == 1 and "every GPU" in warnings[0]


def test_a_card_vulkan_does_not_list_starts_unpinned_with_a_warning(tmp_path, caplog):
    p = placement(tmp_path, "0000:09:00.0", vulkaninfo_text(RADEON, GEFORCE))
    assert p.env("llm") == {}
    assert "0000:09:00.0" in caplog.text and "every GPU" in caplog.text


# ---------------------------------------------------------------- one engine on another card


def overridden(tmp_path, gpu: dict, slot="0000:01:00.0", platform="amd") -> gpus.Placement:
    return gpus.Placement(
        slot,
        gpu,
        platform,
        probe=lambda: gpus.vulkan_devices(runner(vulkaninfo_text(RADEON, GEFORCE))),
        displays=lambda: gpus.display_controllers(pci_bus(tmp_path / "pci", *TWO_CARDS)),
        drivers=list,
        probe_cuda=lambda: gpus.cuda_uuids(runner(NVIDIA_SMI_UUIDS)),
    )


ON_GEFORCE = {"GGML_VK_VISIBLE_DEVICES": "1", "CUDA_VISIBLE_DEVICES": GEFORCE_UUID}


def test_a_config_can_put_one_engine_on_the_geforce_by_vendor(tmp_path):
    p = overridden(tmp_path, {"asr": "nvidia"})
    assert [p.env(role) for role in ("asr", "tts", "llm")] == [
        ON_GEFORCE,
        {"GGML_VK_VISIBLE_DEVICES": "0"},
        {"GGML_VK_VISIBLE_DEVICES": "0"},
    ]


@pytest.mark.parametrize("slot", ["0000:02:00.0", "02:00.0"])
def test_a_config_can_put_one_engine_on_a_pci_slot(tmp_path, slot):
    assert overridden(tmp_path, {"asr": slot}).env("asr") == ON_GEFORCE


def test_an_override_naming_no_card_here_keeps_the_chosen_card_with_a_warning(tmp_path, caplog):
    p = overridden(tmp_path, {"asr": "intel"})
    assert p.env("asr") == {"GGML_VK_VISIBLE_DEVICES": "0"}
    assert "asr" in caplog.text and "intel" in caplog.text


@pytest.mark.parametrize(
    "platform, env", [("amd", {"GGML_VK_VISIBLE_DEVICES": "0"}), ("cuda", ON_GEFORCE)]
)
def test_a_platform_that_gives_no_slot_is_pinned_by_its_vendor(tmp_path, platform, env):
    p = overridden(tmp_path, {}, slot="", platform=platform)
    assert p.env("llm") == env


def test_apple_is_never_pinned(tmp_path):
    assert overridden(tmp_path, {}, slot="", platform="apple").env("llm") == {}


# ---------------------------------------------------------------- only the card's own driver

SECOND_RADEON = (AMD, "AMD Radeon Example 2", "0000:07:00.0")
THREE_CARDS = (*TWO_CARDS, ("0000:07:00.0", "0x030000"))
# vulkaninfo with every driver, and with each manifest alone, as on a Radeon beside a GeForce
EVERY_DRIVER = vulkaninfo_text(GEFORCE, RADEON)
EACH_DRIVER = {
    "nvidia_icd.json": vulkaninfo_text(GEFORCE),
    "radeon_icd.json": vulkaninfo_text(RADEON),
}


def driver_runner(listing: dict[str, str], raises: Exception | None = None):
    """a fake subprocess.run for vulkaninfo with one driver manifest: the text `listing` gives that
    manifest's file name; it records (file name, both variables name it) per call"""

    def run(cmd, env=None, **_):
        manifest = env["VK_DRIVER_FILES"]
        run.seen.append((Path(manifest).name, env["VK_ICD_FILENAMES"] == manifest))
        if raises:
            raise raises
        return subprocess.CompletedProcess(cmd, 0, stdout=listing[Path(manifest).name], stderr="")

    run.seen = []
    return run


def restricted(
    tmp_path,
    listing=EACH_DRIVER,
    every=EVERY_DRIVER,
    slot="0000:01:00.0",
    gpu=None,
    run=None,
    bus=TWO_CARDS,
) -> gpus.Placement:
    """a placement on a Radeon beside a GeForce whose driver manifests are `listing`'s file names
    in one folder, each listing its text's devices when vulkaninfo runs with it alone"""
    folder = tmp_path / "icd.d"
    folder.mkdir()
    for name in listing:
        (folder / name).write_text("{}\n")
    return gpus.Placement(
        slot,
        gpu,
        "amd",
        probe=lambda: gpus.vulkan_devices(runner(every)),
        displays=lambda: gpus.display_controllers(pci_bus(tmp_path / "pci", *bus)),
        drivers=lambda: gpus.driver_manifests([folder]),
        probe_driver=lambda manifest: gpus.vulkan_devices(run or driver_runner(listing), manifest),
        probe_cuda=lambda: gpus.cuda_uuids(runner(NVIDIA_SMI_UUIDS)),
    )


def only(tmp_path, manifest: str, index: str, **cuda: str) -> dict[str, str]:
    path = str(tmp_path / "icd.d" / manifest)
    env = {"VK_DRIVER_FILES": path, "VK_ICD_FILENAMES": path, "GGML_VK_VISIBLE_DEVICES": index}
    return {**env, **cuda}


def test_each_engine_loads_only_the_driver_that_lists_its_card(tmp_path):
    p = restricted(tmp_path)
    assert [p.env(role) for role in ("asr", "tts", "llm")] == 3 * [
        only(tmp_path, "radeon_icd.json", "0")
    ]


def test_the_index_is_counted_within_the_drivers_own_list(tmp_path):
    listing = {
        "nvidia_icd.json": vulkaninfo_text(GEFORCE),
        "radeon_icd.json": vulkaninfo_text(RADEON, SECOND_RADEON),
    }
    every = vulkaninfo_text(GEFORCE, RADEON, SECOND_RADEON)
    p = restricted(tmp_path, listing, every, slot="0000:07:00.0", bus=THREE_CARDS)
    assert p.env("llm") == only(tmp_path, "radeon_icd.json", "1")


def test_an_engine_sent_to_the_geforce_loads_only_its_driver(tmp_path):
    p = restricted(tmp_path, gpu={"asr": "nvidia"})
    assert [p.env(role) for role in ("asr", "llm")] == [
        only(tmp_path, "nvidia_icd.json", "0", CUDA_VISIBLE_DEVICES=GEFORCE_UUID),
        only(tmp_path, "radeon_icd.json", "0"),
    ]


def test_each_driver_is_probed_once_naming_it_in_both_variables(tmp_path):
    run = driver_runner(EACH_DRIVER)
    p = restricted(tmp_path, gpu={"asr": "nvidia"}, run=run)
    for role in ("asr", "tts", "llm"):
        p.env(role)
    assert sorted(run.seen) == [("nvidia_icd.json", True), ("radeon_icd.json", True)]


# lavapipe, the CPU driver: a device without PCI bus info
LAVAPIPE = vulkaninfo_text(("0x10005", "llvmpipe (LLVM 21.1.8, 256 bits)", "0000:00:00.0")).replace(
    "pci", "xyz"
)


@pytest.mark.parametrize(
    "raises",
    [None, subprocess.TimeoutExpired("vulkaninfo", 1)],
    ids=["no driver lists it", "hangs"],
)
def test_no_driver_listing_the_card_keeps_the_index_alone_with_one_warning(
    tmp_path, caplog, raises
):
    listing = {"lvp_icd.json": LAVAPIPE, "nvidia_icd.json": vulkaninfo_text(GEFORCE)}
    p = restricted(tmp_path, listing, run=driver_runner(listing, raises))
    assert [p.env(role) for role in ("asr", "tts", "llm")] == 3 * [{"GGML_VK_VISIBLE_DEVICES": "1"}]
    warnings = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
    assert len(warnings) == 1 and "0000:01:00.0" in warnings[0]


def test_two_drivers_listing_the_card_give_the_first_found_with_one_warning(tmp_path, caplog):
    listing = {**EACH_DRIVER, "amd_icd64.json": vulkaninfo_text(RADEON)}
    p = restricted(tmp_path, listing)
    assert [p.env(role) for role in ("asr", "llm")] == 2 * [only(tmp_path, "amd_icd64.json", "0")]
    warnings = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
    assert len(warnings) == 1
    named = ("0000:01:00.0", "amd_icd64.json", "radeon_icd.json")
    assert all(name in warnings[0] for name in named)


def test_a_card_without_pci_bus_info_is_never_given_the_cpu_driver(tmp_path, caplog):
    every = vulkaninfo_text(GEFORCE, RADEON).replace("pci", "xyz")
    p = restricted(tmp_path, {"lvp_icd.json": LAVAPIPE}, every, slot="")
    assert p.env("llm") == {"GGML_VK_VISIBLE_DEVICES": "1"}
    warnings = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
    assert len(warnings) == 1 and "AMD Radeon Example" in warnings[0]


def test_one_gpu_probes_no_driver(tmp_path):
    run = driver_runner(EACH_DRIVER)
    assert restricted(tmp_path, run=run, bus=TWO_CARDS[:1]).env("llm") == {}
    assert run.seen == []


def test_the_driver_manifests_are_the_json_files_of_each_folder_in_order(tmp_path):
    first, second = tmp_path / "etc", tmp_path / "share"
    for folder, names in ((first, ["b.json", "a.json", "notes.txt"]), (second, ["a.json"])):
        folder.mkdir()
        for name in names:
            (folder / name).write_text("{}\n")
    found = gpus.driver_manifests([first, tmp_path / "missing", second, first])
    assert found == [first / "a.json", first / "b.json", second / "a.json"]


def test_the_driver_folders_follow_the_loaders_search_order(tmp_path):
    env = {"HOME": str(tmp_path), "XDG_DATA_DIRS": "/opt/a:/opt/b"}
    assert config.vulkan_driver_dirs(env) == [
        tmp_path / ".config/vulkan/icd.d",
        Path("/etc/xdg/vulkan/icd.d"),
        Path("/usr/local/etc/vulkan/icd.d"),
        Path("/etc/vulkan/icd.d"),
        tmp_path / ".local/share/vulkan/icd.d",
        Path("/opt/a/vulkan/icd.d"),
        Path("/opt/b/vulkan/icd.d"),
    ]
    env = {"HOME": str(tmp_path), "XDG_CONFIG_HOME": "/c", "XDG_CONFIG_DIRS": "/d1:/d2"}
    env["XDG_DATA_HOME"] = "/h"
    roots = ("/c", "/d1", "/d2", "/usr/local/etc", "/etc", "/h", "/usr/local/share", "/usr/share")
    assert config.vulkan_driver_dirs(env) == [Path(f"{p}/vulkan/icd.d") for p in roots]


# ---------------------------------------------------------------- CUDA engines on an NVIDIA card


def test_nvidia_smi_gives_each_cards_uuid_by_its_pci_slot():
    second = "GPU-99999999-1111-2222-3333-444444444444"
    run = runner(NVIDIA_SMI_UUIDS + f"00000000:0A:00.0, {second}\n")
    assert gpus.cuda_uuids(run) == {"0000:02:00.0": GEFORCE_UUID, "0000:0a:00.0": second}
    assert run.calls == 1


def test_the_uuid_probe_asks_once_with_the_vulkaninfo_timeout_and_a_scrubbed_environment():
    seen = {}

    def run(cmd, **kwargs):
        seen.update(cmd=cmd, **kwargs)
        return subprocess.CompletedProcess(cmd, 0, stdout=NVIDIA_SMI_UUIDS, stderr="")

    gpus.cuda_uuids(run)
    assert seen["cmd"][1:] == ["--query-gpu=pci.bus_id,uuid", "--format=csv,noheader"]
    assert seen["timeout"] == gpus.VULKANINFO_TIMEOUT_S
    assert seen["env"] is not None


@pytest.mark.parametrize(
    "run",
    [
        runner(raises=FileNotFoundError("nvidia-smi")),
        runner(code=9),
        runner(raises=subprocess.TimeoutExpired("nvidia-smi", 1)),
        runner("No devices were found\n"),
        runner("00000000:02:00.0, [N/A]\n"),
    ],
    ids=["missing", "fails", "hangs", "unreadable", "no uuid"],
)
def test_the_uuid_probe_is_none_when_nvidia_smi_is_missing_fails_or_hangs(run):
    assert gpus.cuda_uuids(run) is None


def test_the_suite_never_runs_this_machines_nvidia_smi():
    assert not Path(gpus.NVIDIA_SMI).exists()


def cuda_counted(text: str = NVIDIA_SMI_UUIDS, code: int = 0):
    run = runner(text, code)
    return run, lambda: gpus.cuda_uuids(run)


def test_every_engine_on_the_geforce_shares_one_uuid_probe(tmp_path):
    run, probe = cuda_counted()
    p = overridden(tmp_path, {"asr": "nvidia", "tts": "nvidia", "llm": "02:00.0"})
    p = gpus.Placement(p.slot, p.gpu, p.platform, p.devices, p.displays, list, probe_cuda=probe)
    assert [p.env(role) for role in ("asr", "tts", "llm")] == 3 * [ON_GEFORCE]
    assert run.calls == 1


def test_engines_on_the_radeon_get_nothing_new_and_never_ask_nvidia_smi(tmp_path):
    p = overridden(tmp_path, {})
    p = gpus.Placement(p.slot, p.gpu, p.platform, p.devices, p.displays, list, probe_cuda=no_cuda)
    assert [p.env(role) for role in ("asr", "tts", "llm")] == 3 * [{"GGML_VK_VISIBLE_DEVICES": "0"}]


def test_one_gpu_never_asks_nvidia_smi(tmp_path):
    bus = pci_bus(tmp_path / "pci", TWO_CARDS[1])
    p = gpus.Placement(
        "0000:02:00.0",
        probe=lambda: gpus.vulkan_devices(runner(vulkaninfo_text(GEFORCE))),
        displays=lambda: gpus.display_controllers(bus),
        drivers=list,
        probe_cuda=no_cuda,
    )
    assert p.env("llm") == {}


@pytest.mark.parametrize(
    "text, code",
    [("", 9), (f"00000000:05:00.0, {GEFORCE_UUID}\n", 0)],
    ids=["nvidia-smi fails", "it lists another card"],
)
def test_no_uuid_leaves_cuda_out_with_one_warning(tmp_path, caplog, text, code):
    _, probe = cuda_counted(text, code)
    p = overridden(tmp_path, {"asr": "nvidia", "tts": "nvidia"})
    p = gpus.Placement(p.slot, p.gpu, p.platform, p.devices, p.displays, list, probe_cuda=probe)
    assert [p.env(role) for role in ("asr", "tts")] == 2 * [{"GGML_VK_VISIBLE_DEVICES": "1"}]
    warnings = [r.getMessage() for r in caplog.records if "CUDA" in r.getMessage()]
    assert len(warnings) == 1 and "0000:02:00.0" in warnings[0]


CONFIG = """
name = "two-cards"
status = "experimental"
platform = "amd"
memory_peak_gib = 1.0
[engines]
asr = "asr/stub"
tts = "tts/stub"
llm = "llm/stub"
"""


def test_a_config_names_a_gpu_per_role(tmp_path):
    path = tmp_path / "two-cards.toml"
    path.write_text(CONFIG + '[gpu]\nasr = "nvidia"\nllm = "0000:01:00.0"\n')
    assert load_config(path).gpu == {"asr": "nvidia", "llm": "0000:01:00.0"}
    path.write_text(CONFIG)
    assert load_config(path).gpu == {}


@pytest.mark.parametrize(
    "table",
    ['[gpu]\nvoice = "nvidia"\n', "[gpu]\nasr = 1\n", '[gpu]\nasr = "the big one"\n'],
    ids=["unknown role", "not text", "neither vendor nor slot"],
)
def test_a_bad_gpu_table_is_a_config_error(tmp_path, table):
    path = tmp_path / "two-cards.toml"
    path.write_text(CONFIG + table)
    with pytest.raises(ConfigError, match=r"\[gpu\]"):
        load_config(path)


def test_for_resolved_takes_the_cards_slot_platform_and_the_configs_gpu_table(tmp_path):
    path = tmp_path / "two-cards.toml"
    path.write_text(CONFIG + '[gpu]\nasr = "nvidia"\n')
    hw = Hardware("amd", "AMD", 16.0, 14.0, "dedicated", 1.5, pci_slot="0000:01:00.0")
    resolved = types.SimpleNamespace(hardware=hw, config=load_config(path))
    p = gpus.Placement.for_resolved(resolved)
    assert (p.slot, p.gpu, p.platform) == ("0000:01:00.0", {"asr": "nvidia"}, "amd")


# ---------------------------------------------------------------- each card's own memory

GPU_TABLE = '[gpu]\nasr = "nvidia"\n'


def test_a_config_gives_a_peak_per_card_its_gpu_table_names(tmp_path):
    path = tmp_path / "two-cards.toml"
    path.write_text(CONFIG + GPU_TABLE + "[gpu_peak_gib]\nnvidia = 1.9\n")
    config = load_config(path)
    assert (config.memory_peak_gib, config.gpu_peak_gib) == (1.0, {"nvidia": 1.9})
    path.write_text(CONFIG)
    assert load_config(path).gpu_peak_gib == {}


@pytest.mark.parametrize(
    "table, key",
    [
        ("[gpu_peak_gib]\namd = 9.0\n", "amd"),
        ('[gpu_peak_gib]\n"0000:02:00.0" = 1.9\n', "0000:02:00.0"),
        ('[gpu_peak_gib]\nnvidia = "a lot"\n', "nvidia"),
        ("[gpu_peak_gib]\nnvidia = 0\n", "nvidia"),
    ],
    ids=["a card [gpu] does not name", "the same card by another name", "not a number", "zero"],
)
def test_a_bad_peak_table_is_a_config_error_naming_the_table_and_the_key(tmp_path, table, key):
    path = tmp_path / "two-cards.toml"
    path.write_text(CONFIG + GPU_TABLE + table)
    with pytest.raises(ConfigError, match=rf"\[gpu_peak_gib\] {key}\b"):
        load_config(path)


NVIDIA_SMI_FREE = "00000000:02:00.0, 5632\n"  # --query-gpu=pci.bus_id,memory.free, MiB


def sysfs_cards(root: Path, *cards: tuple[str, str, int | None, int | None]) -> Path:
    """a fake /sys/bus/pci/devices: (slot, vendor, VRAM total, VRAM used) per display controller;
    amdgpu's VRAM files only where the numbers are given"""
    for slot, vendor, total, used in cards:
        d = root / slot
        d.mkdir(parents=True)
        (d / "class").write_text("0x030000\n")
        (d / "vendor").write_text(vendor + "\n")
        if total is not None:
            (d / "mem_info_vram_total").write_text(f"{total}\n")
            (d / "mem_info_vram_used").write_text(f"{used}\n")
    return root


def two_cards_sysfs(tmp_path) -> Path:
    radeon = ("0000:01:00.0", AMD, 16 * 2**30, 2 * 2**30)
    return sysfs_cards(tmp_path / "pci", radeon, ("0000:02:00.0", NVIDIA, None, None))


def test_an_nvidia_cards_free_memory_comes_from_nvidia_smi(tmp_path):
    pci, run = two_cards_sysfs(tmp_path), runner(NVIDIA_SMI_FREE)
    for name in ("nvidia", "0000:02:00.0", "02:00.0"):
        mem = gpus.card_memory(name, pci, run)
        assert (mem.vendor, mem.pci_slot, mem.free_gib, mem.why) == (
            "nvidia",
            "0000:02:00.0",
            5.5,
            "",
        )


def test_an_amd_cards_free_memory_comes_from_amdgpu_sysfs(tmp_path):
    mem = gpus.card_memory("amd", two_cards_sysfs(tmp_path), runner(code=9))
    assert (mem.vendor, mem.pci_slot, mem.free_gib) == ("amd", "0000:01:00.0", 14.0)


@pytest.mark.parametrize(
    "name, run, why",
    [
        ("nvidia", runner(code=9), "nvidia-smi"),
        ("nvidia", runner("00000000:05:00.0, 5632\n"), "nvidia-smi"),
        ("0000:07:00.0", runner(NVIDIA_SMI_FREE), "0000:07:00.0"),
        ("intel", runner(NVIDIA_SMI_FREE), "intel"),
    ],
    ids=["nvidia-smi fails", "it lists another card", "no card at the slot", "no such vendor here"],
)
def test_a_card_whose_memory_cannot_be_read_says_why(tmp_path, name, run, why):
    mem = gpus.card_memory(name, two_cards_sysfs(tmp_path), run)
    assert mem.free_gib is None and why in mem.why


def test_two_cards_of_one_vendor_named_by_vendor_cannot_be_told_apart(tmp_path):
    pci = sysfs_cards(
        tmp_path / "pci",
        ("0000:01:00.0", AMD, 16 * 2**30, 0),
        ("0000:07:00.0", AMD, 12 * 2**30, 0),
    )
    assert "PCI slot" in gpus.card_memory("amd", pci).why
    assert gpus.card_memory("0000:07:00.0", pci).free_gib == 12.0


def test_amdgpu_without_a_vram_reading_cannot_be_read(tmp_path):
    pci = sysfs_cards(tmp_path / "pci", ("0000:01:00.0", AMD, None, None))
    assert gpus.card_memory("amd", pci).free_gib is None


def reader(**free: float | None):
    """a fake card_memory: the free GiB of each card by name, None for one it cannot read"""

    def read(name):
        value = free[name]
        return gpus.CardMemory(name, "nvidia", "0000:02:00.0", value, "" if value else "unread")

    return read


def two_card_config(tmp_path, peak=1.9):
    path = tmp_path / "two-cards.toml"
    path.write_text(CONFIG + GPU_TABLE + f"[gpu_peak_gib]\nnvidia = {peak}\n")
    return load_config(path)


@pytest.mark.parametrize(
    "free, fits", [(5.5, True), (1.0, False), (None, False)], ids=["fits", "too full", "unread"]
)
def test_the_fit_check_compares_each_cards_peak_with_its_free_memory(tmp_path, free, fits):
    from speakrail.manifest import discover
    from speakrail.resolver import ResolveError, choose

    config = two_card_config(tmp_path)
    hw = Hardware("amd", "AMD", 16.0, 14.0, "dedicated", 1.5, pci_slot="0000:01:00.0")
    engines = discover()
    read = reader(nvidia=free)
    if fits:
        assert choose({config.name: config}, hw, engines, config.name, read_card=read)[0] == config
        return
    with pytest.raises(ResolveError, match="GPU nvidia") as refused:
        choose({config.name: config}, hw, engines, config.name, read_card=read)
    assert ("1.0 GB free" if free else "unread") in str(refused.value)
    forced = choose({config.name: config}, hw, engines, config.name, True, read_card=read)
    assert forced[0] == config


def test_the_stack_refuses_to_load_when_a_card_is_too_full_unless_forced(tmp_path):
    from speakrail.host import Refused, Stack

    class Sup:
        started = 0

        def start_all(self, engines, params):
            Sup.started += 1

        def stop_all(self):
            pass

    hw = Hardware("amd", "AMD", 16.0, 14.0, "dedicated", 1.5)
    for free, loads in ((5.5, True), (1.0, False), (None, False)):
        stack = Stack(
            Sup(), [], {}, 1.0, hardware=lambda: hw, say=lambda _: None,
            card_peaks={"nvidia": 1.9}, read_card=reader(nvidia=free),
        )  # fmt: skip
        if loads:
            stack.load()
            continue
        with pytest.raises(Refused, match="GPU nvidia") as refused:
            stack.load()
        assert refused.value.code == "not_enough_memory"
        stack.load(force=True)
    assert Sup.started == 3


def test_a_card_with_just_its_peak_free_fits():
    assert gpus.card_problem({"nvidia": 1.9}, reader(nvidia=1.9)) == ""


def test_config_gpus_shows_a_card_too_full_to_start_on(tmp_path, monkeypatch, capsys):
    from speakrail import run
    from speakrail.resolver import ResolveError

    config = two_card_config(tmp_path)
    hw = Hardware("amd", "AMD", 16.0, 14.0, "dedicated", 1.5, pci_slot="0000:01:00.0")

    def setup(args):
        if not args.force:
            raise ResolveError("amd-two-cards doesn't fit: the GPU nvidia is too full")
        return types.SimpleNamespace(config=config, hardware=hw, engines={}), {}, {}

    one_gpu = gpus.Placement("", probe=list, displays=list, drivers=list, probe_cuda=no_cuda)
    monkeypatch.setattr(run, "setup", setup)
    monkeypatch.setattr(gpus.Placement, "for_resolved", staticmethod(lambda resolved: one_gpu))
    monkeypatch.setattr(gpus, "card_memory", reader(nvidia=1.0))
    assert gpus.main(types.SimpleNamespace(config="two-cards", force=False)) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[-1] == "  nvidia  nvidia  0000:02:00.0  peak 1.9 GB, 1.0 GB free"


def test_config_gpus_prints_each_cards_peak_and_free_memory(tmp_path):
    config = two_card_config(tmp_path)
    hw = Hardware("amd", "AMD", 16.0, 14.0, "dedicated", 1.5, pci_slot="0000:01:00.0")
    assert gpus.memory_lines(config, hw, reader(nvidia=5.5)) == [
        "GPU memory, the config's peak and what is free now:",
        "  main card  amd  0000:01:00.0  peak 1.0 GB, 14.0 GB free",
        "  nvidia  nvidia  0000:02:00.0  peak 1.9 GB, 5.5 GB free",
    ]
    assert gpus.memory_lines(config, hw, reader(nvidia=None))[-1] == (
        "  nvidia  nvidia  0000:02:00.0  peak 1.9 GB, free memory unknown: unread"
    )


# ---------------------------------------------------------------- the supervisor starts it so

# A stand-in engine process: writes what it was given, then answers the health check.
CHILD = (
    "import os, socket, sys, time\n"
    "open(sys.argv[1], 'w').write(os.environ.get('GGML_VK_VISIBLE_DEVICES', 'unset'))\n"
    "s = socket.socket(); s.bind(('127.0.0.1', int(sys.argv[2]))); s.listen(); time.sleep(60)\n"
)


class FixedPlacement:
    def __init__(self, by_role):
        self.by_role = by_role

    def env(self, role):
        return self.by_role.get(role, {})


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def child_engine(tmp_path: Path, own_env: str = "") -> tuple:
    port, seen = free_port(), tmp_path / "seen.txt"
    folder = tmp_path / "engine"
    folder.mkdir()
    (folder / "child.py").write_text(CHILD)
    env = f"env = {{ {own_env} }}\n" if own_env else ""
    (folder / "engine.toml").write_text(
        'contract = 1\nrole = "asr"\nname = "child"\ncapabilities = []\nplatforms = ["linux"]\n'
        f'url = "tcp://127.0.0.1:{port}"\nstartup_timeout_s = 20\n[ports]\nmain = {port}\n'
        f'[[process]]\nname = "child"\ncmd = ["{sys.executable}", "{folder / "child.py"}", '
        f'"{seen}", "{port}"]\n{env}health = "tcp://127.0.0.1:{port}"\n'
    )
    return load_manifest(folder / "engine.toml"), seen


def started_with(tmp_path, engine, seen, placement=None) -> str:
    sup = Supervisor(home=tmp_path / "home", placement=placement)
    try:
        sup.start(engine)
        return seen.read_text()
    finally:
        sup.close()


def test_the_supervisor_gives_an_engine_its_placement(tmp_path, monkeypatch):
    monkeypatch.setenv("GGML_VK_VISIBLE_DEVICES", "5")  # a stale export must not undo the pin
    engine, seen = child_engine(tmp_path)
    placed = FixedPlacement({"asr": {"GGML_VK_VISIBLE_DEVICES": "0"}})
    assert started_with(tmp_path, engine, seen, placed) == "0"


def test_an_engines_own_env_beats_the_placement(tmp_path):
    engine, seen = child_engine(tmp_path, 'GGML_VK_VISIBLE_DEVICES = "1"')
    placed = FixedPlacement({"asr": {"GGML_VK_VISIBLE_DEVICES": "0"}})
    assert started_with(tmp_path, engine, seen, placed) == "1"


def test_the_placement_probe_does_not_eat_the_engines_start_up_time(tmp_path, monkeypatch):
    import time

    class Clock:
        """the time module as the supervisor sees it, monotonic() moved on by `offset` seconds"""

        offset = 0.0

        def __getattr__(self, name):
            return getattr(time, name)

        def monotonic(self):
            return time.monotonic() + self.offset

    clock = Clock()
    monkeypatch.setattr("speakrail.supervisor.time", clock)

    class HungProbe:
        def env(self, role):
            clock.offset += 1000  # a driver that held vulkaninfo far past the start-up time
            return {}

    engine, _ = child_engine(tmp_path)
    sup = Supervisor(home=tmp_path / "home", placement=HungProbe())
    try:
        started = sup.start(engine)
    finally:
        sup.close()
    assert started.started_s < engine.startup_timeout_s


def test_without_a_placement_the_supervisor_places_by_the_detected_card(tmp_path, monkeypatch):
    placed = FixedPlacement({"asr": {"GGML_VK_VISIBLE_DEVICES": "0"}})
    monkeypatch.setattr(gpus.Placement, "for_host", staticmethod(lambda: placed))
    engine, seen = child_engine(tmp_path)
    assert started_with(tmp_path, engine, seen) == "0"


# ---------------------------------------------------------------- the dry run


def test_the_dry_run_lists_the_devices_and_each_engines_environment(tmp_path):
    p = placement(tmp_path, "0000:01:00.0", vulkaninfo_text(RADEON, GEFORCE))
    engines = {"asr": "asr/audiocpp-amd", "llm": "llm/llamacpp-amd"}
    assert gpus.dry_run(p, engines) == [
        "Vulkan devices, in the loader's order:",
        "  0  0000:01:00.0  AMD Radeon Example",
        "  1  0000:02:00.0  NVIDIA GeForce Example",
        "asr  asr/audiocpp-amd  GGML_VK_VISIBLE_DEVICES=0  (0000:01:00.0)",
        "llm  llm/llamacpp-amd  GGML_VK_VISIBLE_DEVICES=0  (0000:01:00.0)",
    ]


def test_the_dry_run_names_the_driver_each_engine_loads(tmp_path):
    p = restricted(tmp_path, gpu={"asr": "nvidia"})
    engines = {"asr": "asr/audiocpp-amd", "llm": "llm/llamacpp-amd"}
    icd = tmp_path / "icd.d"
    assert gpus.dry_run(p, engines) == [
        "Vulkan devices, in the loader's order:",
        "  0  0000:02:00.0  NVIDIA GeForce Example",
        "  1  0000:01:00.0  AMD Radeon Example",
        f"asr  asr/audiocpp-amd  VK_DRIVER_FILES={icd}/nvidia_icd.json GGML_VK_VISIBLE_DEVICES=0"
        f" CUDA_VISIBLE_DEVICES={GEFORCE_UUID}  (0000:02:00.0)",
        f"llm  llm/llamacpp-amd  VK_DRIVER_FILES={icd}/radeon_icd.json GGML_VK_VISIBLE_DEVICES=0"
        "  (0000:01:00.0)",
    ]


def test_the_dry_run_says_when_nothing_is_pinned(tmp_path):
    p = placement(tmp_path, "0000:01:00.0", run=runner(code=1))
    assert gpus.dry_run(p, {"llm": "llm/llamacpp-amd"}) == [
        "Vulkan devices: none listed (vulkaninfo missing or failed)",
        "llm  llm/llamacpp-amd  nothing added: it may use every GPU",
    ]


def test_the_dry_run_on_one_gpu_runs_no_vulkaninfo(tmp_path):
    run = runner(vulkaninfo_text(RADEON))
    p = placement(tmp_path, "0000:01:00.0", run=run, bus=TWO_CARDS[:1])
    assert gpus.dry_run(p, {"llm": "llm/llamacpp-amd"}) == [
        "Vulkan devices: not probed (one GPU)",
        "llm  llm/llamacpp-amd  nothing added: it may use every GPU",
    ]
    assert run.calls == 0


def test_for_hardware_pins_to_the_detected_card():
    hw = Hardware("amd", "AMD", 16.0, 14.0, "dedicated", 1.5, pci_slot="0000:01:00.0")
    assert gpus.Placement.for_hardware(hw).slot == "0000:01:00.0"
    assert gpus.Placement.for_hardware(None).slot == ""


@pytest.mark.real_for_host
def test_for_host_places_by_the_card_detect_finds(monkeypatch):
    hw = Hardware("amd", "AMD", 16.0, 14.0, "dedicated", 1.5, pci_slot="0000:01:00.0")
    monkeypatch.setattr(gpus, "detect", lambda: hw)
    assert gpus.Placement.for_host().slot == "0000:01:00.0"
