"""The sandbox the supervisor tests run supervisor.sh in (test_supervisor.py, test_sync.py).

Each scenario gets: a clone of a template repo (this checkout's nova_core/src and plugins, as they
are now, plus app.txt) on `main`, with a `live` worktree; a temp HOME and NOVA_HOME; a fake
`notify` plugin that writes each push to a file; and fake restart, status and preflight commands
whose exit codes come from a list per head. The real live install, its control script and the real
home are never reached, and nothing is pushed. Every scenario starts several
`python -m speakrail plugin run` processes (about a second each), so a test module runs its
scenarios at once in threads (`Scenarios.run_all`) and its tests read the outcomes.
"""

import dataclasses
import json
import shlex
import shutil
import subprocess
import sys
import tarfile
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path

FOLDER = Path(__file__).resolve().parent.parent
REPO = FOLDER.parent.parent
SCRIPT = "plugins/self_improve/supervisor.sh"
SUMMARY = "Fixed the timer."
NAME = "Juno"  # not the default name: a push that names the default would prove nothing
# Room for one scenario on a loaded machine: each runs a handful of one-second commands.
RUN_TIMEOUT_S = 240
# The scenarios at once: each mostly waits on its own child processes.
WORKERS = 8
# The spoken outcomes when the assistant is not running healthy (supervisor.sh's table).
DOWN = (
    "I'm down: the graphics card stayed busy or a game kept running, so neither my update nor my "
    "old self could start. Please start me when the GPU is free."
)
TROUBLE = (
    "I'm in trouble: my update failed and the rollback restart did not come up healthy either. "
    "Please check me."
)
NO_WAY_BACK = (
    "I'm in trouble: my update failed and I could not go back to my old code. Please check me."
)

# More log than a pipe buffer after a Traceback: a `tail | grep -q` under pipefail dies of SIGPIPE.
LOG_FILLER = 300_000
GITCONFIG = "[user]\n\tname = t\n\temail = t@t\n"

FAKE = """#!/bin/sh
# a fake {name}: the next exit code in its list for this head (the last one repeats); a "t" after
# the code also writes a Traceback into the server log, an "l" leaves a stale index.lock in the
# checkout's git folder (so the next reset there fails), an "s" sleeps a second after the call is
# recorded (a signal sent on seeing the call then lands while the supervisor waits for it), a "T"
# writes a Traceback followed by more log than a pipe holds (a reader that stops early is caught)
f="{box}/{name}.codes.$(git rev-parse HEAD)"
[ -f "$f" ] || f="{box}/{name}.codes"
n=$(( $(cat "$f.n" 2>/dev/null || echo 0) + 1 ))
echo "$n" > "$f.n"
code=$(awk -v i="$n" '{{ print (i <= NF) ? $i : $NF }}' "$f")
num=${{code%%[a-zA-Z]*}}
echo "{name} $(git rev-parse HEAD) $num" >> "{box}/calls"
case "$code" in *t*) echo "Traceback (most recent call last):" >> "{log}";; esac
case "$code" in *l*) touch "$(git rev-parse --absolute-git-dir)/index.lock";; esac
case "$code" in *T*)
  {{ echo "Traceback (most recent call last):"; head -c {filler} /dev/zero | tr '\\0' x; echo; }} \\
    >> "{log}";;
esac
case "$code" in *s*) sleep 1;; esac
exit "$num"
"""

PUSH_TOML = """name = "fakepush"
description = "Writes each phone push to a file."
version = "0.1.0"
contacts = []
hosted_model = false
secrets = []
python_requires = []

[config]
out = ""
"""
PUSH_PY = """from pathlib import Path

from speakrail.plugin_api import Plugin

plugin = Plugin()


class Push:
    def __init__(self, ctx):
        self.out = Path(ctx.config["out"])

    async def notify(self, http, text, *, title=""):
        with self.out.open("a") as f:
            f.write(text + "\\n")
        return True


@plugin.provides("notify")
def notify(ctx):
    return Push(ctx)
"""


def git(*a, cwd, env=None) -> str:
    p = subprocess.run(
        ["git", *a], cwd=cwd, env=env, capture_output=True, text=True, check=False, timeout=60
    )
    assert p.returncode == 0, (a, p.stderr)
    return p.stdout.strip()


def ident_env(home: Path) -> dict:
    """a child's whole environment: a home whose .gitconfig names a committer, nothing else"""
    return {"PATH": "/usr/bin:/bin", "HOME": str(home), "LANG": "C.UTF-8"}


def make_template(tmp_path_factory) -> Path:
    t = tmp_path_factory.mktemp("template")
    home = tmp_path_factory.mktemp("template-home")
    (home / ".gitconfig").write_text(GITCONFIG)
    listed = subprocess.run(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"]
        + ["nova_core/src", "plugins"],
        cwd=REPO,
        capture_output=True,
        check=True,
    ).stdout.decode()
    for rel in filter(None, listed.split("\0")):
        if (REPO / rel).is_file():
            (t / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(REPO / rel, t / rel)
    (t / "app.txt").write_text("one\ntwo\nthree\n")
    env = ident_env(home)
    git("init", "-q", "-b", "main", cwd=t, env=env)
    git("add", "-A", cwd=t, env=env)
    git("commit", "-qm", "base", cwd=t, env=env)
    return t


@dataclasses.dataclass
class Run:
    rc: int
    out: str
    elapsed: float
    box: "Box"


class Box:
    """one scenario's sandbox: dev clone on main, live worktree, homes, fakes, the job store"""

    def __init__(self, root: Path, template: Path, *, enable=True, notify=True):
        self.root = root
        self.home = root / "home"
        self.home.mkdir()
        (self.home / ".gitconfig").write_text(GITCONFIG)
        self.nova = root / "nova"
        self.nova.mkdir()
        self.data = self.nova / "plugin_data" / "self_improve"
        self.pushes = root / "pushes"
        toml = f'[assistant]\nname = "{NAME}"\n'
        toml += "[plugins.self_improve]\nenabled = true\n" if enable else ""
        if notify:
            push = self.nova / "plugins" / "fakepush"
            push.mkdir(parents=True)
            (push / "plugin.toml").write_text(PUSH_TOML)
            (push / "plugin.py").write_text(PUSH_PY)
            toml += f'[plugins.fakepush]\nenabled = true\nout = "{self.pushes}"\n'
        (self.nova / "nova.toml").write_text(toml)
        self.persona = root / "persona"
        self.persona.mkdir()
        self.origin = root / "origin.git"
        self.git("clone", "-q", "--bare", str(template), str(self.origin), cwd=root)
        self.dev = root / "dev"
        self.git("clone", "-q", str(self.origin), str(self.dev), cwd=root)
        self.git("branch", "live", cwd=self.dev)
        self.live = root / "live"
        self.git("worktree", "add", "-q", str(self.live), "live", cwd=self.dev)
        self.log = root / "harness.log"
        self.log.write_text("started\n")
        self.sessions = root / "sessions"
        self.bin = root / "bin"
        self.bin.mkdir()
        for name in ("restart", "status", "preflight"):
            f = self.bin / name
            f.write_text(FAKE.format(name=name, box=root, log=self.log, filler=LOG_FILLER))
            f.chmod(0o755)
        self.codes(restart="0", status="0", preflight="0")

    # ---------------------------------------------------------------- setup
    def env(self, **extra) -> dict:
        return {
            **ident_env(self.home),
            "NOVA_HOME": str(self.nova),
            "PERSONA_DIR": str(self.persona),
            **extra,
        }

    def git(self, *a, cwd=None) -> str:
        return git(*a, cwd=cwd or self.live, env=self.env())

    def head(self, ref="HEAD", cwd=None) -> str:
        return self.git("rev-parse", ref, cwd=cwd)

    def codes(self, *, head: str = "", **lists):
        """the exit codes each fake gives, in call order; for one head only when `head` is set"""
        for name, codes in lists.items():
            (self.root / (f"{name}.codes" + (f".{head}" if head else ""))).write_text(codes)

    def commit(self, cwd: Path, files: dict, msg: str) -> str:
        for rel, text in files.items():
            (cwd / rel).write_text(text)
        self.git("add", "-A", cwd=cwd)
        self.git("commit", "-qm", msg, cwd=cwd)
        return self.head(cwd=cwd)

    def job(self, jid="j1", files=None, *, needs_restart=True, persona=None, status="installing"):
        """a ready fix: fix/<jid> cut from live's head in its worktree, and its job folder"""
        base = self.head()
        wt = self.root / "wt" / f"nova-fix-{jid}"
        wt.parent.mkdir(exist_ok=True)
        self.git("worktree", "add", "-q", "-b", f"fix/{jid}", str(wt), base, cwd=self.dev)
        files = {"app.txt": "one\ntwo fixed\nthree\n"} if files is None else files
        if files:
            self.commit(wt, files, "the fix")
        d = self.data / "jobs" / jid
        d.mkdir(parents=True)
        job = {
            "id": jid,
            "status": status,
            "issue": "the timer never rings",
            "created": time.time(),
            "updated": time.time(),
            "base": base,
            "branch": f"fix/{jid}",
            "worktree": str(wt),
        }
        (d / "issue.json").write_text(json.dumps(job))
        result = {"needs_restart": needs_restart, "summary": SUMMARY, "files": sorted(files)}
        (d / "result.json").write_text(json.dumps(result))
        if persona:
            (d / "persona").mkdir()
            (d / "persona" / "nova.md").write_text(persona)
        return job

    def git_failing(self, *args: str, once=False, rc=128, noop=()) -> str:
        """a PATH whose git fails (exit `rc`, doing nothing) on any of these argument runs, only the
        first time when `once`, and passes the rest to the real git: an env-file PATH override, so
        only the supervisor's own git calls see it"""
        stub = self.root / "gitstub"
        stub.mkdir(exist_ok=True)
        cases = "|".join(f'*" {a} "*' for a in args)
        done = self.root / "gitstub.done"
        guard = f"[ -e {done} ] || {{ touch {done}; exit {rc}; }}" if once else f"exit {rc}"
        # `noop`: argument runs that do nothing and report success
        skip = "".join(f'case " $* " in *" {a} "*) exit 0;; esac\n' for a in noop)
        (stub / "git").write_text(
            "#!/bin/sh\n"
            + skip
            + f'case " $* " in {cases}) echo "stub: git $* fails" >&2; {guard};; esac\n'
            'exec /usr/bin/git "$@"\n'
        )
        (stub / "git").chmod(0o755)
        return f"{stub}:/usr/bin:/bin"

    def personal_fix(self) -> str:
        """live one personal commit ahead of main (as after an earlier install)"""
        return self.commit(self.live, {"personal.txt": "mine\n"}, "a personal fix")

    def snapshot(self) -> Path:
        """what snapshot.make gives: live's HEAD of nova_core/src and plugins"""
        snap = self.root / f"snap-{time.monotonic_ns()}"
        snap.mkdir()
        tar = subprocess.run(
            ["git", "archive", "HEAD", "nova_core/src", "plugins"],
            cwd=self.live,
            env=self.env(),
            capture_output=True,
            check=True,
        ).stdout
        with tarfile.open(fileobj=BytesIO(tar)) as t:
            t.extractall(snap, filter="data")
        return snap

    def env_file(self, job=None, **over) -> tuple[Path, Path]:
        snap = self.snapshot()
        job = job or {}
        values = {
            "PY": sys.executable,
            "PYTHONPATH": str(snap / "nova_core" / "src"),
            "LIVE_DIR": str(self.live),
            "LIVE_BRANCH": "live",
            "BASE_BRANCH": "main",
            "DATA_DIR": str(self.data),
            "JOB": job.get("id", ""),
            "WORKTREE": job.get("worktree", ""),
            "BRANCH": job.get("branch", ""),
            "BASE": job.get("base", ""),
            "SERVER_LOG": str(self.log),
            "RESTART_CMD": shlex.join([str(self.bin / "restart")]),
            "STATUS_CMD": shlex.join([str(self.bin / "status")]),
            "PREFLIGHT_CMD": "",
            "RESTART_RETRY_S": "0.2",
            "RESTART_RETRY_MAX_S": "60.0",
            "IDLE_QUIET_S": "120.0",
            "NOVA_PLUGIN_SELF_IMPROVE_ENABLED": "true",
            "IDLE_POLL_S": "0.2",
            "IDLE_MAX_S": "120",
            "HEALTH_WAIT_S": "0",
            **over,
        }
        self.data.mkdir(parents=True, exist_ok=True)
        path = self.root / f"supervise-{time.monotonic_ns()}.env"
        path.write_text("".join(f"{k}={shlex.quote(v)}\n" for k, v in values.items()))
        return path, snap

    def start(self, mode, job=None, **over) -> subprocess.Popen:
        env_file, snap = self.env_file(job, **over)
        return subprocess.Popen(
            ["bash", str(snap / SCRIPT), mode, str(env_file)],
            cwd=self.live,
            env=self.env(),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )

    def run(self, mode, job=None, **over) -> Run:
        t0 = time.monotonic()
        p = self.start(mode, job, **over)
        out, _ = p.communicate(timeout=RUN_TIMEOUT_S)
        return Run(p.returncode, out, time.monotonic() - t0, self)

    # ---------------------------------------------------------------- reading
    def issue(self, jid="j1") -> dict:
        return json.loads((self.data / "jobs" / jid / "issue.json").read_text())

    def final(self, jid="j1") -> tuple:
        j = self.issue(jid)
        return j["status"], j.get("note")

    def announcements(self) -> list[dict]:
        p = self.data / "announce.json"
        return json.loads(p.read_text()) if p.exists() else []

    def pushed(self) -> list[str]:
        return self.pushes.read_text().splitlines() if self.pushes.exists() else []

    def calls(self) -> list[tuple[str, str, int]]:
        p = self.root / "calls"
        lines = p.read_text().splitlines() if p.exists() else []
        return [(n, h, int(c)) for n, h, c in (ln.split() for ln in lines)]

    def restarts(self) -> list[tuple[str, int]]:
        return [(h, c) for n, h, c in self.calls() if n == "restart"]

    def sync_json(self) -> dict:
        return json.loads((self.data / "sync.json").read_text())

    def origin_refs(self) -> str:
        return self.git("for-each-ref", cwd=self.origin)


class Scenarios:
    """a test module's scenarios: `@scenarios` registers `fn(root, template)`; `run_all` runs
    every one at once and gives name -> what it returned, or the traceback it raised"""

    def __init__(self):
        self.fns = {}

    def __call__(self, fn):
        self.fns[fn.__name__] = fn
        return fn

    def run_all(self, tmp_path_factory, template) -> dict:
        roots = {name: tmp_path_factory.mktemp(name) for name in self.fns}

        def one(name):
            try:
                return self.fns[name](roots[name], template)
            except BaseException:
                return RuntimeError(f"scenario {name} raised:\n{traceback.format_exc()}")

        with ThreadPoolExecutor(WORKERS) as pool:
            return dict(zip(self.fns, pool.map(one, self.fns), strict=True))


def fast(monkeypatch, module):
    """the supervisor `module` starts polls for idle and watches the log briefly: the pacing
    constants, overridden at the end of the env file it is given"""
    real = module.subprocess.Popen

    def popen(argv, **kw):
        if any(str(a).endswith("supervisor.sh") for a in argv):
            with open(argv[-1], "a") as f:
                f.write("IDLE_POLL_S=0.2\nHEALTH_WAIT_S=0\n")
        return real(argv, **kw)

    monkeypatch.setattr(module.subprocess, "Popen", popen)


def got(outcomes: dict, name: str):
    out = outcomes[name]
    if isinstance(out, Exception):
        raise out
    return out
