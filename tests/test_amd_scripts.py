"""The AMD build and model helpers under scripts/amd/, run only with --dry-run or --help."""

import os
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
AMD = ROOT / "scripts" / "amd"
DOCS = ROOT / "nova_core" / "docs" / "amd.md"
LLAMACPP_PIN = "1a24df163920a4744a95373d178d790b72a9bb2f"
AUDIOCPP_PIN = "c40b5e0b5eeab8ca39f134cf60691bfc2a7c67b7"
COMMIT = re.compile(r"\b[0-9a-f]{40}\b")
# Every tool a real build would start: a fake of each on PATH leaves a mark if it is called.
TOOLS = ("git", "cmake", "ninja", "uv", "nice", "cp", "rm", "find", "ldd", "mkdir")

BUILDS = {
    "build_llamacpp.sh": {
        "pin": LLAMACPP_PIN,
        "variants": {"cpu": "llamacpp-cpu", "vulkan": "llamacpp-vulkan"},
        "cmake": "-DGGML_VULKAN=",
    },
    "build_audiocpp.sh": {
        "pin": AUDIOCPP_PIN,
        "variants": {"cpu": "audiocpp-cpu", "vulkan": "audiocpp-vulkan"},
        "cmake": "-DENGINE_ENABLE_VULKAN=",
    },
}
# The port's configure flags after `-B <dir>`, per script; "{vk}" is ON for vulkan, OFF for cpu.
# (The port also passed -DCMAKE_PREFIX_PATH for its SPIRV copy; lib.sh exports it instead.)
CONFIGURE = {
    "build_llamacpp.sh": [
        "-G",
        "Ninja",
        "-DCMAKE_BUILD_TYPE=Release",
        "-DGGML_VULKAN={vk}",
        "-DGGML_CUDA=OFF",
        "-DGGML_HIP=OFF",
        "-DGGML_NATIVE=ON",
        "-DLLAMA_CURL=OFF",
        "-DLLAMA_BUILD_TESTS=OFF",
        "-DLLAMA_BUILD_EXAMPLES=OFF",
        "-DLLAMA_BUILD_SERVER=ON",
        "-DLLAMA_BUILD_UI=OFF",
        "-DLLAMA_USE_PREBUILT_UI=OFF",
    ],
    "build_audiocpp.sh": [
        "-G",
        "Ninja",
        "-DCMAKE_BUILD_TYPE=Release",
        "-DAUDIOCPP_MODEL_SET=custom",
        "-DAUDIOCPP_MODELS=voxtral_realtime;pocket_tts",
        "-DENGINE_ENABLE_CUDA=OFF",
        "-DENGINE_ENABLE_METAL=OFF",
        "-DENGINE_ENABLE_CPU_ALL_VARIANTS=OFF",
        "-DENGINE_ENABLE_NATIVE_CPU=ON",
        "-DENGINE_ENABLE_OPENMP=ON",
        "-DENGINE_BUILD_EXAMPLES=OFF",
        "-DENGINE_BUILD_TESTS=OFF",
        "-DENGINE_BUILD_WARMBENCH=OFF",
        "-DENGINE_ENABLE_VULKAN={vk}",
    ],
}
# The port's build arguments after `--build <dir>`, with JOBS at its default of 6.
BUILD = {
    "build_llamacpp.sh": ["--parallel", "6", "--target"]
    + ["llama-server", "llama-quantize", "llama-gguf-split", "llama-tokenize"],
    "build_audiocpp.sh": ["--parallel", "6", "--target", "audiocpp_server"],
}


@pytest.fixture
def sandbox(tmp_path):
    """A fake NOVA_HOME, TMPDIR and HOME, and fake build tools that record any call."""
    fakes = tmp_path / "fakes"
    fakes.mkdir()
    called = tmp_path / "called"
    for tool in TOOLS:
        fake = fakes / tool
        fake.write_text(f'#!/bin/sh\necho "{tool} $*" >> "{called}"\nexit 1\n')
        fake.chmod(0o755)
    home = tmp_path / "nova"
    env = {
        "PATH": f"{fakes}:{os.environ['PATH']}",
        "NOVA_HOME": str(home),
        "TMPDIR": str(tmp_path / "tmp"),
        "HOME": str(tmp_path / "user"),
    }
    for name in ("tmp", "user"):
        (tmp_path / name).mkdir()
    return env, home, called


def run(env, *argv):
    return subprocess.run(
        [*argv], env=env, cwd=ROOT, capture_output=True, text=True, timeout=60, check=False
    )


@pytest.mark.parametrize("script", sorted(BUILDS))
def test_build_scripts_dry_run(sandbox, script):
    env, home, called = sandbox
    spec = BUILDS[script]
    done = run(env, "bash", str(AMD / script), "--dry-run", *spec["variants"])
    assert done.returncode == 0, done.stderr
    lines = done.stdout.splitlines()
    assert any(
        line.startswith("+ git ") and "fetch" in line and spec["pin"] in line for line in lines
    )
    assert any(line.startswith("+ git ") and "checkout" in line for line in lines)
    for value in ("OFF", "ON"):
        assert any(
            line.startswith("+ nice -n 19 cmake -S ") and f"{spec['cmake']}{value}" in line
            for line in lines
        )
    assert any(line.startswith("+ nice -n 19 cmake --build ") for line in lines)
    assert not called.exists(), called.read_text()
    assert not home.exists()
    assert list((Path(env["TMPDIR"])).iterdir()) == []


@pytest.mark.parametrize("script", sorted(BUILDS))
def test_build_scripts_use_the_ports_cmake_flags_and_targets(sandbox, script):
    env, _, _ = sandbox
    for variant, vk in (("cpu", "OFF"), ("vulkan", "ON")):
        done = run(env, "bash", str(AMD / script), "--dry-run", variant)
        assert done.returncode == 0, done.stderr
        lines = [line.split() for line in done.stdout.splitlines()]
        configure = [w for w in lines if w[:6] == ["+", "nice", "-n", "19", "cmake", "-S"]]
        assert len(configure) == 1
        words = configure[0]
        assert words[7] == "-B"
        build_dir = words[8]
        assert build_dir.endswith(f"/build-{variant}")
        assert words[9:] == [flag.format(vk=vk) for flag in CONFIGURE[script]]
        builds = [w for w in lines if w[:6] == ["+", "nice", "-n", "19", "cmake", "--build"]]
        assert builds == [["+", "nice", "-n", "19", "cmake", "--build", build_dir, *BUILD[script]]]


@pytest.mark.parametrize("script", sorted(BUILDS))
def test_build_scripts_install_under_nova_home(sandbox, script):
    env, home, _ = sandbox
    spec = BUILDS[script]
    done = run(env, "bash", str(AMD / script), "--dry-run", *spec["variants"])
    assert done.returncode == 0, done.stderr
    installs = [line for line in done.stdout.splitlines() if line.startswith("install: ")]
    assert installs == [f"install: {home}/bin/{name}" for name in spec["variants"].values()]


def test_build_scripts_build_under_tmpdir(sandbox):
    env, _, _ = sandbox
    done = run(env, "bash", str(AMD / "build_llamacpp.sh"), "--dry-run", "cpu")
    assert done.returncode == 0, done.stderr
    assert f"{env['TMPDIR']}/nova-amd-build/llama.cpp" in done.stdout


def test_build_scripts_refuse_an_unknown_variant(sandbox):
    env, _, called = sandbox
    for script in BUILDS:
        done = run(env, "bash", str(AMD / script), "--dry-run", "rocm")
        assert done.returncode == 2
        assert "unknown variant rocm" in done.stdout + done.stderr
    assert not called.exists()


def test_copying_the_shared_libraries_is_best_effort(sandbox, tmp_path):
    """as in the port: a failing find while copying the *.so* files does not stop the install"""
    env, _, called = sandbox
    out = tmp_path / "out"
    out.mkdir()
    script = f'. "{AMD / "lib.sh"}"; OUT="{out}"; copy_libs "{tmp_path}"; echo installed'
    done = run(env, "bash", "-euo", "pipefail", "-c", script)
    assert done.returncode == 0, done.stderr
    assert done.stdout.splitlines()[-1] == "installed"
    assert called.read_text().startswith("find ")


def _fake_nvcc(folder: Path, called: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    nvcc = folder / "nvcc"
    nvcc.write_text(f'#!/bin/sh\necho "nvcc $*" >> "{called}"\nexit 1\n')
    nvcc.chmod(0o755)
    return nvcc


def _configure_words(stdout: str) -> list[str]:
    lines = [line.split() for line in stdout.splitlines()]
    configure = [w for w in lines if w[:6] == ["+", "nice", "-n", "19", "cmake", "-S"]]
    assert len(configure) == 1
    return configure[0]


def test_audiocpp_builds_for_cuda_only_when_asked(sandbox, tmp_path):
    env, home, called = sandbox
    nvcc = _fake_nvcc(tmp_path / "cuda" / "bin", called)
    env["PATH"] = f"{nvcc.parent}:{env['PATH']}"
    done = run(env, "bash", str(AMD / "build_audiocpp.sh"), "--dry-run", "cuda")
    assert done.returncode == 0, done.stdout + done.stderr
    words = _configure_words(done.stdout)
    assert words[8].endswith("/build-cuda")
    flags = [f.format(vk="OFF") for f in CONFIGURE["build_audiocpp.sh"]]
    flags[flags.index("-DENGINE_ENABLE_CUDA=OFF")] = "-DENGINE_ENABLE_CUDA=ON"
    assert words[9:] == flags + [
        f"-DCMAKE_CUDA_COMPILER={nvcc}",
        "-DCMAKE_CUDA_ARCHITECTURES=native",
    ]
    installs = [line for line in done.stdout.splitlines() if line.startswith("install: ")]
    assert installs == [f"install: {home}/bin/audiocpp-cuda"]
    assert not called.exists(), called.read_text()
    assert not home.exists()
    # the default stays the CPU and Vulkan builds
    default = run(env, "bash", str(AMD / "build_audiocpp.sh"), "--dry-run")
    assert "audiocpp-cuda" not in default.stdout
    assert "-DENGINE_ENABLE_CUDA=ON" not in default.stdout


def test_the_cuda_arch_comes_from_cuda_arch(sandbox, tmp_path):
    env, _, called = sandbox
    nvcc = _fake_nvcc(tmp_path / "cuda" / "bin", called)
    env.update(PATH=f"{nvcc.parent}:{env['PATH']}", CUDA_ARCH="75")
    done = run(env, "bash", str(AMD / "build_audiocpp.sh"), "--dry-run", "cuda")
    assert done.returncode == 0, done.stdout + done.stderr
    assert _configure_words(done.stdout)[-1] == "-DCMAKE_CUDA_ARCHITECTURES=75"


def _find_nvcc(tmp_path, *dirs) -> subprocess.CompletedProcess:
    """lib.sh's find_nvcc with only `dirs` to look in: PATH is an empty folder"""
    empty = tmp_path / "empty-path"
    empty.mkdir(exist_ok=True)
    script = f'. "{AMD / "lib.sh"}"; find_nvcc {" ".join(str(d) for d in dirs)}'
    bash = shutil.which("bash")
    return run({"PATH": str(empty), "HOME": str(tmp_path)}, bash, "-euo", "pipefail", "-c", script)


def test_nvcc_is_looked_for_on_path_then_in_each_folder(tmp_path):
    called = tmp_path / "called"
    second = _fake_nvcc(tmp_path / "cuda-home" / "bin", called)
    done = _find_nvcc(tmp_path, tmp_path / "opt-cuda" / "bin", second.parent)
    assert done.returncode == 0, done.stderr
    assert done.stdout == f"{second}\n"
    on_path = _fake_nvcc(tmp_path / "on-path", called)
    lib = f'. "{AMD / "lib.sh"}"; find_nvcc "{second.parent}"'
    env = {"PATH": str(on_path.parent), "HOME": str(tmp_path)}
    found = run(env, shutil.which("bash"), "-c", lib)
    assert found.stdout == f"{on_path}\n"
    assert not called.exists()


def test_a_missing_nvcc_fails_with_one_line(tmp_path):
    done = _find_nvcc(tmp_path, tmp_path / "opt-cuda" / "bin", tmp_path / "cuda-home" / "bin")
    assert done.returncode == 1
    assert done.stdout == ""
    assert done.stderr.splitlines() == [
        "cuda: no nvcc on PATH, in /opt/cuda/bin or under CUDA_HOME: install the CUDA toolkit"
        " or set CUDA_HOME"
    ]


def test_convert_lora_dry_run(sandbox):
    env, home, called = sandbox
    done = run(env, "bash", str(AMD / "convert_lora.sh"), "--dry-run", "12b")
    assert done.returncode == 0, done.stderr
    convert = [line for line in done.stdout.splitlines() if "convert_lora_to_gguf.py" in line]
    assert len(convert) == 1
    out = f"{home}/models/lora-gguf/speakrail-12b/speakrail-12b-lora-f16.gguf"
    assert f"--outfile {out}" in convert[0]
    assert f"--base {home}/models/base/gemma-4-12b-it-qat-q4_0-unquantized" in convert[0]
    assert not called.exists()
    assert not home.exists()


def test_patch_gguf_rows_help():
    done = subprocess.run(
        [sys.executable, "-I", str(AMD / "patch_gguf_rows.py"), "--help"],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    assert "--home" in done.stdout and "--llamacpp" in done.stdout


def test_fetch_models_dry_run_lists_pinned_downloads(sandbox):
    env, home, _ = sandbox
    done = run(env, sys.executable, "-I", str(AMD / "fetch_models.py"), "--dry-run", "12b")
    assert done.returncode == 0, done.stderr
    assert f"into {home}/models" in done.stdout
    assert "google/gemma-4-12B-it-qat-q4_0-gguf@29d097773436b69ff9feafd636ab4cf873786537" in (
        done.stdout
    )
    assert "E4B" not in done.stdout
    assert not home.exists()


def test_fetch_models_dry_run_defaults_to_both_models(sandbox):
    env, _, _ = sandbox
    done = run(env, sys.executable, "-I", str(AMD / "fetch_models.py"), "--dry-run")
    assert done.returncode == 0, done.stderr
    assert "speakrail 12B adapter" in done.stdout and "speakrail E4B adapter" in done.stdout


def test_patch_gguf_rows_refuses_an_unknown_model(tmp_path):
    done = subprocess.run(
        [sys.executable, "-I", str(AMD / "patch_gguf_rows.py"), "--home", str(tmp_path)]
        + ["--llamacpp", str(tmp_path), "rocm"],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert done.returncode == 2
    assert "invalid choice: 'rocm'" in done.stderr


def patch_rows(tmp_path, *args, models_dir=None):
    env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path / "user")}
    if models_dir:
        env["MODELS_DIR"] = str(models_dir)
    return subprocess.run(
        [sys.executable, "-I", str(AMD / "patch_gguf_rows.py")]
        + ["--home", str(tmp_path / "nova"), "--llamacpp", str(tmp_path / "llama.cpp"), *args],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def test_patch_gguf_rows_refuses_all_mixed_with_names(tmp_path):
    done = patch_rows(tmp_path, "all", "12b")
    assert done.returncode == 2
    assert "'all' goes alone" in done.stderr
    assert "Traceback" not in done.stderr


def test_patch_gguf_rows_reads_models_dir_and_says_what_is_missing(tmp_path):
    models = tmp_path / "elsewhere"
    models.mkdir()
    done = patch_rows(tmp_path, "12b", models_dir=models)
    assert done.returncode == 1
    assert "Traceback" not in done.stderr
    assert f"no GGUF in {models}/gguf/gemma-4-12b-it-qat-q4_0" in done.stderr
    assert "fetch_models.py" in done.stderr


def test_patch_gguf_rows_dry_run_names_its_files(tmp_path):
    models = tmp_path / "elsewhere"
    done = patch_rows(tmp_path, "--dry-run", "e4b", models_dir=models)
    assert done.returncode == 0, done.stderr
    assert done.stdout.splitlines() == [
        f"e4b: read {models}/gguf/gemma-4-e4b-it-qat-q4_0/*.gguf",
        f"e4b: rows {models}/speakrail-e4b/token_rows.safetensors",
        f"e4b: write {models}/patched/gemma-4-e4b-it-qat-q4_0/",
        f"libggml {tmp_path}/nova/bin/llamacpp-cpu/libggml-base.so",
    ]
    assert not models.exists()


def _block(text: str, title: str) -> str:
    section = _section(text, title)
    return section.split("```bash\n", 1)[1].split("```", 1)[0]


def test_documented_build_order_runs_in_a_clean_shell(tmp_path):
    """The docs' build block, each helper given --dry-run, under `env -i` with only HOME and TMPDIR,
    as pasted into a new terminal. It runs in a temporary folder holding the checkout's `scripts/`
    and the `.venv` the block's line uses, so it never depends on the developer's own .venv."""
    home, tmp = tmp_path / "user", tmp_path / "tmp"
    home.mkdir()
    tmp.mkdir()
    # what `build_llamacpp.sh venv` leaves; the dry run makes nothing, so stand one in. It points
    # at this interpreter's prefix, which has the block's dependencies (requests).
    venv = Path(sys.prefix)
    (tmp / "nova-amd-build/llama.cpp").mkdir(parents=True)
    (tmp / "nova-amd-build/llama.cpp/.venv").symlink_to(venv, target_is_directory=True)
    run_dir = tmp_path / "checkout"
    run_dir.mkdir()
    (run_dir / "scripts").symlink_to(ROOT / "scripts", target_is_directory=True)
    (run_dir / ".venv").symlink_to(venv, target_is_directory=True)
    block = re.sub(
        r"(scripts/amd/\S+\.(?:sh|py))", r"\1 --dry-run", _block(DOCS.read_text(), "Build order")
    )
    done = subprocess.run(
        ["env", "-i", f"HOME={home}", f"TMPDIR={tmp}", "bash", "-eu", "-c", block],
        cwd=run_dir,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    nova = home / ".nova"
    out = done.stdout
    assert f"install: {nova}/bin/llamacpp-vulkan" in out
    assert f"install: {nova}/bin/audiocpp-cpu" in out
    assert f"into {nova}/models" in out
    assert f"12b: read {nova}/models/gguf/gemma-4-12b-it-qat-q4_0/*.gguf" in out
    assert f"--outfile {nova}/models/lora-gguf/speakrail-e4b/speakrail-e4b-lora-f16.gguf" in out
    assert list(home.iterdir()) == []
    assert [p.name for p in tmp.iterdir()] == ["nova-amd-build"]


def _section(text: str, title: str) -> str:
    start = text.index(f"\n## {title}\n")
    end = text.find("\n## ", start + 1)
    return text[start : end if end != -1 else None]


def test_pins_match_docs():
    docs = DOCS.read_text()
    builds = {c for name in ("lib.sh", *BUILDS) for c in COMMIT.findall((AMD / name).read_text())}
    assert builds == set(COMMIT.findall(_section(docs, "Pinned commits")))
    fetched = set(COMMIT.findall((AMD / "fetch_models.py").read_text()))
    assert fetched == set(COMMIT.findall(_section(docs, "Model files")))
    # the audio.cpp build is the one the other engines use
    audiocpp = tomllib.loads((ROOT / "nova_core/engines/audiocpp.toml").read_text())
    assert audiocpp["source"]["commit"] == AUDIOCPP_PIN


def test_no_personal_paths():
    for path in [*(p for p in AMD.iterdir() if p.is_file()), DOCS]:
        text = path.read_text()
        for needle in ("/home/", "~/voice", "$HOME/voice", "speakrail-port", "src/speakrail"):
            assert needle not in text, (path.name, needle)
