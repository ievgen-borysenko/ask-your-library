"""The macOS installer's dry run: ordered, honest about what it would do, inert.

`bash scripts/install-mac.sh --dry-run` is what a reader inspects before letting
a script touch their machine, so two things have to hold. The plan names every
step, in the order the script performs it. And the dry run itself does nothing:
`brew`, `ollama`, `uv` and `curl` are replaced here by recorders, on a PATH that
cannot reach the real ones, and every record has to come back empty.

Some tests here are not dry runs: what the script does when a tool fails, when
the endpoint it is asked to reach is somebody else's machine, what it will and
will not start a server on, and what it leaves behind when writing `.env` fails,
is only visible in a real run. They use the same recorders — so a "real" run
still installs, downloads and starts nothing — and each either stops at a
refusal, before anything is installed, or walks the whole script with every
tool stubbed out.

Step 12 is a Python program embedded in the script, and its classification of
this run's own leftovers is tested separately, on the snippet alone: it needs
neither macOS nor the eleven steps in front of it.

The steps that install, download or write are only reachable on macOS (the
script refuses anywhere else), so those tests run on macOS and the refusal
itself is what CI on Linux checks — the `install-script` job in `ci.yml` is
where they actually run. `--help` and a bad flag are parsed before the platform
check, so they are tested everywhere.
"""
import importlib.util
import json
import os
import platform
import re
import shlex
import shutil
import subprocess
import sys
import tomllib
from functools import cache
from pathlib import Path

import pytest

from conftest import REPO, SCRUBBED, fresh_output

SCRIPT = REPO / "scripts" / "install-mac.sh"
# What the script and the package print in place of a URL-valued setting they
# cannot print (dataflow.NOT_SHOWN; the script spells it out the same).
NOT_SHOWN = "<not shown: the value carries a credential or is not a plain URL>"
BASH = shutil.which("bash")
# Everything the script could invoke that installs, downloads or starts something.
RECORDED = ("brew", "ollama", "uv", "curl")
# The plan, in the order the script prints it.
PLAN = [
    "[1/12] macOS",
    "[2/12] Repository root",
    "[3/12] Homebrew",
    "[4/12] Git",
    "[5/12] uv",
    "[6/12] Python",
    "[7/12] Ollama",
    "[8/12] Models",
    "[9/12] Dependencies",
    "[10/12] Configuration",
    "[11/12] Library",
    "[12/12] Verification",
    "Next steps:",
]

pytestmark = pytest.mark.skipif(BASH is None, reason="no bash on this system")
mac_only = pytest.mark.skipif(platform.system() != "Darwin",
                              reason="the installer runs on macOS only")


@pytest.fixture
def sandbox(tmp_path):
    """A clone holding exactly the files the script reads, plus a PATH that
    cannot reach the real brew / ollama / uv / curl and records every call to
    the stubs standing in for them.

    The copy is what makes the run deterministic: a developer's own `.env` or
    `data/lancedb` in the repository would send steps 10 and 11 down their other
    branch. The files themselves are the real ones, so the plan is built from
    the project's actual pyproject.toml, .env.example and config.py."""
    root = tmp_path / "clone"
    (root / "scripts").mkdir(parents=True)
    (root / "src" / "ask_your_library").mkdir(parents=True)
    for name in ("pyproject.toml", ".env.example", "scripts/install-mac.sh",
                 "src/ask_your_library/config.py"):
        shutil.copy(REPO / name, root / name)

    bindir = tmp_path / "bin"
    bindir.mkdir()
    records = tmp_path / "records"
    records.mkdir()
    for name in RECORDED:
        stub = bindir / name
        stub.write_text(f'#!/bin/sh\necho "$@" >> "{records}/{name}"\nexit 0\n')
        stub.chmod(0o755)

    # The Ollama knobs are dropped so the script has to read its model names and
    # endpoint from config.py, which is where the app reads them from. The rest
    # of conftest's pinned configuration goes with them: this suite exports
    # LLM_BACKEND into every test process, and an exported backend is exactly
    # what several tests here are about, so a scrubbed environment is what
    # "nothing in this shell decides the run" has to mean here. The tests that
    # describe an exported variable put it back themselves.
    # UV_PYTHON goes too: the CI job that runs this file exports it (setup-uv's
    # python-version), and an exported one is the reader's choice that step 9
    # leaves to decide — the tests that describe it put it back themselves.
    env = {k: v for k, v in os.environ.items()
           if k not in SCRUBBED and not k.startswith("OLLAMA_") and k != "UV_PYTHON"}
    # Stubs first, then the system directories only: no /opt/homebrew, no
    # ~/.local/bin, so `uv` and friends cannot resolve to the real binaries.
    env["PATH"] = os.pathsep.join([str(bindir), "/usr/bin", "/bin", "/usr/sbin", "/sbin"])
    # A home of the sandbox's own. AYL_HOME is scrubbed above, so the script's
    # default — $HOME/AskYourLibrary, whose index step 11 looks at and whose
    # config.env the guard reads — was the developer's real one.
    home = tmp_path / "home"
    home.mkdir()
    env["HOME"] = str(home)
    return root, records, env


def dry_run(sandbox, *flags):
    root, _, env = sandbox
    # Exactly the documented invocation: from the clone root, through bash.
    result = subprocess.run([BASH, "scripts/install-mac.sh", "--dry-run", *flags],
                            cwd=root, env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    return result.stdout


def reaches_the_start_path(sandbox):
    """Make the run take the branch that starts Ollama, and then let it finish.
    `curl` answers only once something has started a server, which here means
    once `brew` has been called: before that /api/tags is unreachable and the
    script has to start one, after it the server is up and the wait loop ends on
    its first check instead of after a minute."""
    _, records, env = sandbox
    curl = Path(env["PATH"].split(os.pathsep)[0]) / "curl"
    curl.write_text(f'#!/bin/sh\necho "$@" >> "{records}/curl"\n'
                    f'[ -e "{records}/brew" ] && exit 0\nexit 7\n')
    curl.chmod(0o755)


def real_run(sandbox, *flags, **environment):
    """Not a dry run: the steps themselves, against the recorders."""
    root, _, env = sandbox
    return subprocess.run([BASH, "scripts/install-mac.sh", *flags], cwd=root,
                          env={**env, **environment}, capture_output=True, text=True)


def invoked(records):
    """The recorders this run actually called. A refusal by the guard has to
    come back empty: it is the fail-closed resolution of where the data goes,
    and `brew install uv` (step 5) plus `uv python install` (step 6) sat in
    front of it — a package manager's worth of software downloaded and written
    for a run that was never going to be allowed to happen."""
    return sorted(path.name for path in records.iterdir())


def error_lines(text):
    """The script's own stderr, one whole line per entry, without the `error: `
    prefix. Assertions compare a whole line against it rather than searching the
    stream for a fragment: a substring test against a line that carries a URL
    reads as an allow-list check on that URL and is not one."""
    return [line[len("error: "):].strip() for line in text.splitlines()
            if line.startswith("error: ")]


def printed_lines(text):
    """The same for stdout, where the script indents its own lines by seven
    spaces and step 12 does too."""
    return [line.strip() for line in text.splitlines()]


def env_example_with_local_backend(root):
    """The .env a reader writes by hand: `cp .env.example .env`, nothing edited.
    The example ships the local backend, so the substitution below is normally a
    line rewritten to itself — it stays because what this helper promises is the
    local backend, not whatever the example happens to hold. The two tracing
    lines stay commented out, which is how .env.example ships them and the state
    that lets a key decide tracing on its own."""
    text = (root / ".env.example").read_text(encoding="utf-8")
    return re.sub(r"^LLM_BACKEND=.*$", "LLM_BACKEND=ollama", text, flags=re.M)


def config_models():
    """The two model names as the package resolves them with nothing exported —
    i.e. the defaults in config.py, which are what the script must pull."""
    return fresh_output("from ask_your_library import config;"
                        "print(config.OLLAMA_EMBED_MODEL, config.OLLAMA_LLM_MODEL)").split()


@mac_only
def test_dry_run_names_every_step_in_order(sandbox):
    out = dry_run(sandbox)
    at = -1
    for marker in PLAN:
        found = out.find(marker, at + 1)
        assert found > at, f"{marker!r} is missing or out of order in:\n{out}"
        at = found


@mac_only
def test_dry_run_runs_nothing_and_writes_nothing(sandbox):
    root, records, _ = sandbox
    out = dry_run(sandbox)
    called = sorted(path.name for path in records.iterdir())
    assert called == [], f"the dry run invoked {called}"
    assert not (root / ".env").exists()
    assert not (root / "data").exists()
    assert "Nothing is installed, downloaded or written" in out


@mac_only
def test_dry_run_pulls_the_models_the_code_asks_for(sandbox):
    """The names come from config.py, not from a literal in the script: change
    the default and the plan pulls the new model."""
    embed_model, llm_model = config_models()
    out = dry_run(sandbox)
    assert f"ollama pull {embed_model}" in out
    assert f"ollama pull {llm_model}" in out
    assert "approximate" in out          # the sizes are stated as approximate


@mac_only
def test_the_download_sizes_are_printed_for_the_defaults_they_were_measured_on(sandbox):
    """1.2 GB is bge-m3 and 9 GB is qwen2.5:14b — two measurements, not a rule
    about Ollama models. With nothing exported the script is looking at exactly
    those two and says so."""
    embed_model, llm_model = config_models()
    out = dry_run(sandbox)
    assert f"{embed_model} — embeddings, approximately 1.2 GB" in out
    assert f"{llm_model} — answers, a chat model: approximately 9 GB" in out
    assert "size depends on the model" not in out


@mac_only
def test_an_overridden_model_is_printed_without_a_size_it_was_never_measured_at(sandbox):
    """The line took whatever name it had resolved and printed the default's
    size beside it, so `OLLAMA_LLM_MODEL=qwen2.5:7b` in a .env — 4.7 GB — was
    announced as a 9 GB download, and any embedder as 1.2 GB. An override now
    gets its own name and no number."""
    result = real_run(sandbox, "--dry-run",
                      OLLAMA_EMBED_MODEL="nomic-embed-text",
                      OLLAMA_LLM_MODEL="qwen2.5:7b")
    assert result.returncode == 0, result.stderr
    out = result.stdout
    assert "nomic-embed-text — embeddings, size depends on the model" in out
    assert "qwen2.5:7b — answers, a chat model: size depends on the model" in out
    assert "1.2 GB" not in out and "9 GB" not in out
    # And the pull still follows the name, not the default.
    assert "ollama pull qwen2.5:7b" in out
    assert "ollama pull nomic-embed-text" in out


@mac_only
def test_local_mode_configures_both_backends_on_ollama(sandbox):
    out = dry_run(sandbox)
    assert "LLM_BACKEND=ollama" in out
    assert "EMBED_BACKEND=ollama" in out
    # config.py's own default for the local backend. A .env copied from the
    # example is an environment value and would otherwise pin the hosted 120 s.
    assert "LLM_TIMEOUT_S=600" in out
    # The per-question wall clock has no per-backend default: 300 s is the whole
    # budget for four steps, which a cold local model can spend in the first one.
    assert "QUESTION_DEADLINE_S=1200" in out
    # This is the mode where nothing leaves the machine, so the two tracing flags
    # the SDK reads are written off rather than left to the inherited shell.
    assert "LANGSMITH_TRACING_V2=false" in out
    assert "LANGCHAIN_TRACING_V2=false" in out
    # Nothing that could carry a key is ever echoed, in either mode.
    assert "OPENROUTER_API_KEY=" not in out


@mac_only
def test_hosted_mode_keeps_the_hosted_model_and_never_asks_for_a_key(sandbox):
    embed_model, llm_model = config_models()
    out = dry_run(sandbox, "--hosted")
    assert "LLM_BACKEND=openrouter" in out
    assert f"ollama pull {embed_model}" in out          # embeddings stay local
    assert f"ollama pull {llm_model}" not in out
    assert "never takes a key as an argument" in out
    assert "OPENROUTER_API_KEY=" not in out


@mac_only
def test_hosted_dry_run_says_it_transforms_the_example_and_shows_every_line(sandbox):
    """The hosted plan used to read `would copy .env.example to .env unchanged`
    while `hosted_env` rewrites six of its lines — the one sentence in the dry
    run a reader has no way to check without reading the script. The plan now
    describes a transformed write, and every line the writer touches is in the
    summary under it, with the value it will carry.

    The expected values are read out of `.env.example` rather than written here:
    what this pins is the transformation, not today's model or price."""
    example = (REPO / ".env.example").read_text().splitlines()
    commented = {line.split("=", 1)[0].removeprefix("# "): line.split("=", 1)[1]
                 for line in example if line.startswith("# ") and "=" in line}
    out = dry_run(sandbox, "--hosted")
    assert "would write .env from .env.example with these values" in out
    assert "unchanged" not in out
    # The three lines the sed rewrites, in the hosted direction.
    assert "LLM_BACKEND=openrouter" in out
    assert "LLM_TIMEOUT_S=120" in out
    assert "QUESTION_DEADLINE_S=300" in out
    # And the three the example ships commented out, uncommented with their values.
    for key in ("ORCHESTRATOR_MODEL", "PRICE_IN_PER_MTOK", "PRICE_OUT_PER_MTOK"):
        assert f"{key}={commented[key]}" in out
        assert f"# {key}=" not in out
    # Still never the key line.
    assert "OPENROUTER_API_KEY=" not in out


@mac_only
def test_the_demo_library_is_ayl_init_s_question_not_a_second_one_here(sandbox):
    """One prompt, one estimate, one place that builds the demo: the script
    hands step 11 to `ayl init`, which asks once (no is the default) and keeps
    the demo apart from the reader's index. The script asks nothing itself."""
    out = dry_run(sandbox)
    assert "would run: uv run ayl init\n" in out
    assert "it asks once, and no is the default" in out
    assert "Build it now?" not in out and "ingest_demo_corpus.py" not in out


@mac_only
@pytest.mark.parametrize("flags, command", [
    (("--yes",), "uv run ayl init --demo"),
    (("--hosted",), "uv run ayl init --mode hosted"),
    (("--hosted", "--yes"), "uv run ayl init --mode hosted --demo"),
])
def test_the_flags_reach_ayl_init_as_its_own(sandbox, flags, command):
    """--yes meant "do not ask before the demo build"; to `ayl init` that is
    --demo. --hosted is the mode, which init reads from the .env step 10 wrote
    anyway and names when it disagrees."""
    assert f"would run: {command}\n" in dry_run(sandbox, *flags)


@mac_only
def test_a_real_run_hands_step_11_to_ayl_init_and_a_failure_there_stops_it(sandbox):
    """The stubbed `uv` records the call; a status other than 0, 3 or 4 from it
    is a failed step, reported with the command and exit 1. A stub that
    answers 7 only for `uv run ayl init` stands in for one that failed."""
    root, records, env = sandbox
    result = real_run(sandbox)
    assert result.returncode == 0, result.stderr
    assert "run ayl init\n" in (records / "uv").read_text()
    stub = Path(env["PATH"].split(os.pathsep)[0]) / "uv"
    stub.write_text(f'#!/bin/sh\necho "$@" >> "{records}/uv"\n'
                    f'[ "$2" = "ayl" ] && [ "$3" = "init" ] && exit 7\nexit 0\n')
    (root / ".env").unlink()
    result = real_run(sandbox)
    assert result.returncode == 1
    assert "uv run ayl init failed with status 7." in error_lines(result.stderr)


@mac_only
def test_step_6_installs_a_python_series_never_the_floor_build(sandbox):
    """The floor (`requires-python`) is the lower bound of the range `uv python
    find` checks; what is installed when nothing in it answers is the
    PYTHON_CEILING series, which uv resolves to its newest patch release.
    `uv python install 3.11.5` would install exactly 3.11.5, without the fixes
    of every later 3.11 release."""
    root, records, env = sandbox
    floor = re.search(r'^requires-python = ">=([0-9.]+)"',
                      (root / "pyproject.toml").read_text(), re.MULTILINE).group(1)
    series = "{}.{}".format(*python_ceiling())
    assert (f"would run 'uv python install {series}' when no interpreter answers that\n"
            in dry_run(sandbox))
    stub = Path(env["PATH"].split(os.pathsep)[0]) / "uv"
    stub.write_text(f'#!/bin/sh\necho "$@" >> "{records}/uv"\n'
                    f'[ "$1" = "python" ] && [ "$2" = "find" ] && exit 1\nexit 0\n')
    result = real_run(sandbox)
    assert result.returncode == 0, result.stderr
    calls = (records / "uv").read_text().splitlines()
    assert [call for call in calls if call.startswith("python install")] == [
        f"python install {series}"]
    assert floor == series or f"python install {floor}" not in calls


@mac_only
def test_no_demo_points_at_ayl_add_instead(sandbox):
    out = dry_run(sandbox, "--no-demo")
    assert "no demo library (--no-demo)" in out
    assert "uv run ayl add ~/books" in out
    assert "ayl init" not in out and "ingest_demo_corpus.py" not in out


@mac_only
def test_a_failing_tool_exits_1_and_names_the_command(sandbox, tmp_path):
    """A refusal has to arrive as one of the documented codes. `run` invokes the
    tool directly, so without a status check `set -e` ends the script with that
    tool's own status — 17 here — and nothing of the script's own printed."""
    root, _, env = sandbox
    bindir = tmp_path / "failing-bin"
    bindir.mkdir()
    stub = bindir / "brew"          # and no uv on this PATH, so step 5 installs it
    stub.write_text("#!/bin/sh\nexit 17\n")
    stub.chmod(0o755)
    env = {**env, "PATH": os.pathsep.join([str(bindir), "/usr/bin", "/bin"])}
    result = subprocess.run([BASH, "scripts/install-mac.sh", "--no-demo"],
                            cwd=root, env=env, capture_output=True, text=True)
    assert result.returncode == 1, result.stdout
    assert "brew install uv failed with status 17" in result.stderr


@mac_only
def test_refuses_to_start_a_server_that_is_not_on_this_machine(sandbox):
    """Nothing answers on OLLAMA_URL, and the address is not one this machine
    could be serving: starting a local Ollama would not be the server that was
    asked for, so the script says so and stops. Under --hosted, because in the
    fully local mode the same URL is refused earlier, by the guard: an endpoint
    off this machine contradicts the mode outright, answering or not."""
    root, _, env = sandbox
    bindir = Path(env["PATH"].split(os.pathsep)[0])      # the stubs, first on PATH
    curl = bindir / "curl"
    curl.write_text("#!/bin/sh\nexit 7\n")               # /api/tags answers nowhere
    curl.chmod(0o755)
    env = {**env, "OLLAMA_URL": "http://ollama.example.com"}
    result = subprocess.run([BASH, "scripts/install-mac.sh", "--no-demo", "--hosted"],
                            cwd=root, env=env, capture_output=True, text=True)
    assert result.returncode == 1, result.stdout
    assert "not an address on this machine" in result.stderr


@mac_only
@pytest.mark.parametrize("bind", ["0.0.0.0:11434", ":11434", "0", "11434", "999999",
                                  "example.com:11434"])
def test_a_non_loopback_ollama_host_is_refused(sandbox, bind):
    """OLLAMA_HOST, not OLLAMA_URL, is what a server started here binds, so the
    gate is on it and it is closed by default. A bare port is refused with the
    rest: ':11434' is a host/port pair whose empty host is every interface, and
    '0' is 0.0.0.0 — the two spellings that read most like loopback and are not."""
    _, records, _ = sandbox
    from ask_your_library.dataflow import shown_url
    result = real_run(sandbox, "--no-demo", OLLAMA_HOST=bind)
    assert result.returncode == 1, result.stdout
    # Named as every URL-valued setting is printed: what is in front of an @ is
    # replaced (it may be a credential), the host the request would reach is kept.
    assert f"OLLAMA_HOST={shown_url(bind)}" in result.stderr
    assert "unset OLLAMA_HOST" in result.stderr           # the fix is named
    # The gate is judged with the rest of the resolution, ahead of step 3, so
    # nothing at all runs in front of it — `uv python find` included.
    assert invoked(records) == [], "the gate let a tool run past it"


@mac_only
@pytest.mark.parametrize("bind", ["", "localhost", "127.0.0.1:11434", "[::1]:11434",
                                  "http://127.0.0.1:11434", "https://localhost"])
def test_a_loopback_ollama_host_passes_the_gate(sandbox, bind):
    """The forms that mean this machine — with or without a port, with or without
    a scheme — are the ones a server may be started on, and 'http://127.0.0.1:11434'
    is among them: it was refused before, which is the wrong half to fail closed."""
    _, records, _ = sandbox
    reaches_the_start_path(sandbox)
    result = real_run(sandbox, "--no-demo", OLLAMA_HOST=bind)
    assert result.returncode == 0, result.stderr
    assert "OLLAMA_HOST" not in result.stderr
    # Past the gate is `brew services run` — the session-only form, no login item.
    assert "services run ollama" in (records / "brew").read_text()
    assert "brew services start ollama" in result.stdout   # how to make it permanent


@mac_only
@pytest.mark.skipif(os.geteuid() == 0, reason="root reads a chmod 000 file anyway")
def test_an_unreadable_env_example_stops_the_run_before_anything(sandbox):
    """`local_env > .env` once truncated the file into existence before sed
    produced a byte, and an unreadable .env.example was the way to show it;
    the write still lands beside .env and only a complete file is moved into
    place. Since F9-installer-unreadable-env the run does not get that far: the
    file it writes .env from is checked before step 3, and nothing is
    installed or written."""
    root, records, _ = sandbox
    reaches_the_start_path(sandbox)
    (root / ".env.example").chmod(0o000)
    try:
        result = real_run(sandbox, "--no-demo")
    finally:
        (root / ".env.example").chmod(0o644)
    assert result.returncode == 2, result.stdout
    assert ".env.example cannot be read (PermissionError): this run writes .env from it" \
        in result.stderr
    assert invoked(records) == []
    assert not (root / ".env").exists(), "a .env was left behind by a failed write"
    assert [p.name for p in root.glob(".env.tmp.*")] == []


@mac_only
def test_an_existing_env_decides_the_mode_and_says_so(sandbox):
    """A .env is never overwritten, so it — not the flag — is what the run is
    setting up. Without --hosted the banner still says fully local, so the step
    that finds the file has to say plainly that the mode was not applied, and
    the answering model that mode would pull must not be pulled."""
    root, records, _ = sandbox
    embed_model, llm_model = config_models()
    reaches_the_start_path(sandbox)
    (root / ".env").write_text("LLM_BACKEND=openrouter\nOPENROUTER_API_KEY=k\n")
    result = real_run(sandbox, "--no-demo")
    assert result.returncode == 0, result.stderr
    assert "it sets LLM_BACKEND=openrouter" in result.stdout
    assert "was NOT applied" in result.stdout
    pulled = (records / "ollama").read_text()
    assert f"pull {embed_model}" in pulled          # embeddings are local either way
    assert f"pull {llm_model}" not in pulled


# --- the shell the script is started from ------------------------------------
# config.py calls load_dotenv() without override, so a variable already exported
# wins over every line step 10 writes. A shell carrying another project's hosted
# settings therefore walked the whole "fully local" install to "Done." while the
# application it configured answered on OpenRouter, embedded on OpenRouter and
# uploaded traces. The .env was right; nothing read it.
HOSTED_SHELL = {"LLM_BACKEND": "openrouter", "EMBED_BACKEND": "openrouter",
                "LANGSMITH_TRACING_V2": "true"}


@mac_only
def test_exported_hosted_settings_stop_the_fully_local_install(sandbox):
    """Exit 2, before anything is pulled or written, naming every variable, where
    the value comes from, and the two ways to drop it."""
    root, records, _ = sandbox
    result = real_run(sandbox, "--no-demo", **HOSTED_SHELL)
    assert result.returncode == 2, result.stdout
    for name, value in HOSTED_SHELL.items():
        assert f"{name}={value} (exported in this shell)" in result.stderr
    assert "unset LLM_BACKEND EMBED_BACKEND LANGSMITH_TRACING_V2" in result.stderr
    assert "env -u LLM_BACKEND -u EMBED_BACKEND -u LANGSMITH_TRACING_V2" in result.stderr
    assert "--hosted" in result.stderr                    # the mode that means this on purpose
    assert invoked(records) == [], "the refusal ran a tool before deciding"
    assert not (root / ".env").exists(), "a .env was written before the refusal"


@mac_only
def test_an_ollama_url_off_this_machine_stops_the_fully_local_install(sandbox):
    """The endpoint counts too: a remote Ollama that answers is a remote Ollama.
    Step 7 only ever refused one that did not answer, so this one walked
    through — the whole library embedded off the machine under "fully local"."""
    root, records, _ = sandbox
    result = real_run(sandbox, "--no-demo", OLLAMA_URL="http://ollama.example.com")
    assert result.returncode == 2, result.stdout
    assert "OLLAMA_URL=http://ollama.example.com (exported in this shell)" in result.stderr
    assert "not on this machine" in result.stderr
    assert invoked(records) == []
    assert not (root / ".env").exists()


@mac_only
def test_a_clean_shell_passes_the_guard_and_writes_the_local_env(sandbox):
    """The other half: with nothing exported the guard says so and the run goes
    through to the local .env it was always meant to write."""
    root, _, _ = sandbox
    result = real_run(sandbox, "--no-demo")
    assert result.returncode == 0, result.stderr
    assert "Nothing exported in this shell decides where data goes" in result.stdout
    assert "LLM_BACKEND=ollama" in (root / ".env").read_text()


@mac_only
def test_hosted_mode_reports_the_same_shell_instead_of_refusing_it(sandbox):
    """--hosted is the mode those values describe, so they are reported, not
    refused: the run is hosted either way and nothing is being misrepresented."""
    root, _, _ = sandbox
    result = real_run(sandbox, "--no-demo", "--hosted", **HOSTED_SHELL)
    assert result.returncode == 0, result.stderr
    assert "LLM_BACKEND=openrouter (exported in this shell)" in result.stdout
    assert "reported only" in result.stdout
    assert (root / ".env").exists()


@mac_only
def test_the_dry_run_refuses_the_same_shell_and_says_it_wrote_nothing(sandbox):
    """A dry run that printed a plan it could not carry out would be the same
    lie one step earlier, so the guard runs there too."""
    root, records, _ = sandbox
    result = real_run(sandbox, "--dry-run", "--no-demo", **HOSTED_SHELL)
    assert result.returncode == 2, result.stdout
    assert "LLM_BACKEND=openrouter (exported in this shell)" in result.stderr
    assert "nothing was installed, downloaded or written" in result.stderr
    assert sorted(path.name for path in records.iterdir()) == []
    assert not (root / ".env").exists()


@mac_only
def test_a_tracing_key_alone_stops_the_fully_local_install(sandbox):
    """The key is the switch. graph.py sets LANGCHAIN_TRACING_V2=true whenever
    LANGCHAIN_API_KEY is present and that name is not set AT ALL, so a .env whose
    two tracing lines are still commented out — the shape .env.example ships —
    plus a key inherited from another project traced the whole run while every
    flag this script reads still said off, and step 12 printed "tracing: off".
    The value itself is never printed: it is a credential, and only its presence
    decides anything."""
    root, records, _ = sandbox
    (root / ".env").write_text(env_example_with_local_backend(root))
    result = real_run(sandbox, "--no-demo", LANGCHAIN_API_KEY="lsv2-not-a-real-key")
    assert result.returncode == 2, result.stdout
    assert ("LANGCHAIN_API_KEY=<set> (exported in this shell) — a key with no "
            "LANGCHAIN_TRACING_V2 set turns tracing on by itself: prompts and answers "
            "would be uploaded to https://api.smith.langchain.com (the LangSmith default)"
            ) in error_lines(result.stderr)
    assert "lsv2-not-a-real-key" not in result.stderr + result.stdout
    assert "unset LANGCHAIN_API_KEY" in error_lines(result.stderr)
    # And the other way out, which is the line the local .env already carries.
    assert any("LANGCHAIN_TRACING_V2=false" in line for line in error_lines(result.stderr))
    assert invoked(records) == [], "the refusal ran a tool before deciding"


@mac_only
def test_a_tracing_flag_that_is_set_keeps_the_key_from_deciding(sandbox):
    """The rule graph.py applies is about the NAME being set, not about its
    value: LANGCHAIN_TRACING_V2=false is what stops the key, and that is the line
    the local .env writes. A run with the same key and that line goes through."""
    root, _, _ = sandbox
    result = real_run(sandbox, "--no-demo", LANGCHAIN_API_KEY="lsv2-not-a-real-key")
    assert result.returncode == 0, result.stderr
    assert "LANGCHAIN_TRACING_V2=false" in (root / ".env").read_text()
    assert "LANGCHAIN_API_KEY=<set> (exported in this shell)" in printed_lines(result.stdout)
    assert "lsv2-not-a-real-key" not in result.stdout + result.stderr


@mac_only
def test_a_userinfo_host_is_not_this_machine(sandbox):
    """The host of http://localhost:11434@ollama.example.com is
    ollama.example.com; everything in front of the @ is userinfo, and it is
    exactly the text a match on a prefix reads as loopback. The application
    resolves the host, so this resolves the host."""
    root, records, _ = sandbox
    result = real_run(sandbox, "--no-demo",
                      OLLAMA_URL="http://localhost:11434@ollama.example.com")
    assert result.returncode == 2, result.stdout
    # Printed with the userinfo replaced, like any credential in a URL: what is
    # left is the host the request goes to, which is the point of the refusal.
    assert (f"OLLAMA_URL={NOT_SHOWN} (exported in this shell)"
            " — that endpoint is not on this machine") in error_lines(result.stderr)
    assert not (root / ".env").exists()
    assert invoked(records) == []


@mac_only
def test_an_uppercase_loopback_host_is_this_machine(sandbox):
    """A host name is case-insensitive. LOCALHOST was refused as if it named
    somebody else's machine, which is the wrong half of the gate to fail."""
    root, _, _ = sandbox
    result = real_run(sandbox, "--no-demo", OLLAMA_URL="http://LOCALHOST:11434")
    assert result.returncode == 0, result.stderr
    assert "LLM_BACKEND=ollama" in (root / ".env").read_text()


@mac_only
def test_an_ollama_url_without_a_scheme_is_refused_by_name(sandbox):
    """config.py uses the value as it stands, so "localhost:11434" becomes the
    base URL "localhost:11434/v1" — not an address anything can call. It reads
    like the loopback spelling it is not, so it is named here instead of
    arriving eleven steps later as a configuration mismatch."""
    root, records, _ = sandbox
    result = real_run(sandbox, "--no-demo", OLLAMA_URL="localhost:11434")
    assert result.returncode == 2, result.stdout
    # Not printable under the allowlist (no scheme): named, its value not shown.
    assert (f"OLLAMA_URL={NOT_SHOWN} has no scheme, and config.py uses the value as it"
            in error_lines(result.stderr))
    assert not (root / ".env").exists()
    assert invoked(records) == []


@mac_only
def test_an_exported_blank_is_not_an_absent_variable(sandbox):
    """python-dotenv skips a name that is already in the environment, an empty
    value included, so an exported LLM_BACKEND= hides the line this script writes
    and config.py._env resolves the blank to its own default. The guard read the
    blank as "nothing exported here", which is the one reading that is wrong in
    both directions: what decides the run is that default, and the script has to
    name it and act on it.

    That default is the local backend since 10.09.2026, so under --hosted the
    blank is what decides — and the run has to follow it, not the flag. It used
    to be the mirror of this: the blank resolved to the hosted default and the
    fully local run was refused over it."""
    root, records, _ = sandbox
    result = real_run(sandbox, "--no-demo", "--hosted", LLM_BACKEND="")
    assert result.returncode == 0, result.stderr
    out = result.stdout
    # Named as what it is: exported, empty, and resolved through config.py.
    assert ("LLM_BACKEND=ollama (exported empty in this shell, which config.py reads as "
            "the default)") in printed_lines(out)
    # And acted on, which is the half that costs something to get wrong: the
    # answering model this run will actually call is the local one, so it is the
    # one that gets pulled. Following the flag instead would end the run with the
    # first question about to ask Ollama for a model nobody fetched.
    assert "ollama pull qwen2.5:14b" in out


@mac_only
def test_an_empty_env_is_a_resolution_and_is_judged_as_one(sandbox):
    """An empty .env is not an unreadable .env.example. Step 10 never overwrites
    a file that exists, and config.py resolves every name in an empty one to its
    own default, so those defaults decide the run and have to be judged like any
    other text. The guard skipped the judgement whenever the text was empty.

    Since the defaults ARE the fully local configuration, the judgement now
    passes — which is worth asserting only next to the second half: the same
    empty .env with one value that is not local, and the refusal is there. The
    run passes because it was judged, not because it was skipped."""
    root, records, _ = sandbox
    (root / ".env").write_text("")
    result = real_run(sandbox, "--no-demo")
    assert result.returncode == 0, result.stderr
    assert "Nothing exported in this shell decides where data goes; .env does." in result.stdout

    (root / ".env").write_text("")
    result = real_run(sandbox, "--no-demo", EMBED_BACKEND="openrouter")
    assert result.returncode == 2, result.stdout
    assert ("EMBED_BACKEND=openrouter (exported in this shell) — every passage would be "
            "embedded by OpenRouter") in error_lines(result.stderr)


@mac_only
def test_a_conflict_that_came_from_the_env_says_where_it_came_from(sandbox):
    """Nothing is exported here: the .env itself selects the local backend and a
    hosted embedder. The refusal explained that an exported variable wins over
    the file, which described neither the source nor the fix."""
    root, records, _ = sandbox
    (root / ".env").write_text("LLM_BACKEND=ollama\nEMBED_BACKEND=openrouter\n")
    result = real_run(sandbox, "--no-demo")
    assert result.returncode == 2, result.stdout
    lines = error_lines(result.stderr)
    assert ("EMBED_BACKEND=openrouter (the .env already in this clone) — every passage would "
            "be embedded by OpenRouter") in lines
    assert "nothing in this shell exports these — each line above names where its" in lines
    assert not any("wins over every line this script writes" in line for line in lines)
    assert invoked(records) == []


@mac_only
def test_hosted_mode_warns_when_the_embedder_endpoint_is_off_this_machine(sandbox):
    """--hosted moves the answering model and nothing else: the .env it writes
    keeps EMBED_BACKEND=ollama, so OLLAMA_URL is where every passage of the
    library is embedded. Off this machine, that is the whole library leaving it
    — a consequence the flag never asked for, and its own line."""
    result = real_run(sandbox, "--no-demo", "--hosted",
                      OLLAMA_URL="http://ollama.example.com")
    assert result.returncode == 0, result.stderr
    printed = printed_lines(result.stdout)
    assert ("warning: EMBED_BACKEND=ollama with OLLAMA_URL=http://ollama.example.com, which is"
            in printed)
    assert ("not on this machine — every passage of your library would be sent there to be"
            in printed)


@mac_only
def test_a_non_loopback_ollama_host_is_refused_even_when_a_server_answers(sandbox):
    """OLLAMA_HOST is read twice by ollama: a server started here binds it, and
    the CLI reads it as the address of the server it talks to — so it is also
    where step 8's `ollama pull` goes. The gate sat inside the branch that starts
    a server, so with one already answering the run pulled its models onto
    whatever machine the variable named."""
    _, records, _ = sandbox
    result = real_run(sandbox, "--no-demo", OLLAMA_HOST="ollama.example.com:11434")
    assert result.returncode == 1, result.stdout
    # host[:port] without a scheme is not printable under the allowlist
    assert (f"OLLAMA_HOST={NOT_SHOWN} is not one of the loopback forms this "
            "script will") in error_lines(result.stderr)
    assert invoked(records) == [], "a tool ran past the gate"


@mac_only
def test_refuses_outside_the_repository_root(tmp_path):
    # Steps 1 and 2 only read; nothing is stubbed here because nothing runs.
    result = subprocess.run([BASH, str(SCRIPT), "--dry-run"], cwd=tmp_path,
                            capture_output=True, text=True)
    assert result.returncode == 2
    assert "pyproject.toml" in result.stderr


@pytest.mark.skipif(platform.system() == "Darwin", reason="this machine is macOS")
def test_refuses_to_run_anywhere_but_macos(tmp_path):
    result = subprocess.run([BASH, str(SCRIPT), "--dry-run"], cwd=tmp_path,
                            capture_output=True, text=True)
    assert result.returncode == 1
    assert "macOS only" in result.stderr
    assert "docs/quick-start.md" in result.stderr


# --- the preflight snippet, on its own ---------------------------------------
# Step 12 is a Python program embedded in the script, and its exit codes are what
# turn "something is wrong" into "this run's own leftovers". That classification
# is the part worth testing, and it needs neither macOS nor the eleven steps in
# front of it: the snippet is lifted out of the script by the same shape the
# script writes it in, and run against the installed package.
PREFLIGHT_RE = re.compile(r"^preflight_code='\n(.*?)\n'$", re.M | re.S)
have_package = importlib.util.find_spec("ask_your_library") is not None


def preflight_snippet():
    match = PREFLIGHT_RE.search(SCRIPT.read_text(encoding="utf-8"))
    assert match, "preflight_code='...' is no longer in the script in that shape"
    return match.group(1)


def run_preflight(expected, tmp_path, mode="", **environment):
    """The snippet in a fresh interpreter that has an OpenRouter key and no
    index: the key half of check_environment passes and no Ollama is contacted,
    so the missing index is the only problem — the condition being classified.
    `mode` is the second argument the script passes: the mode the effective
    resolver settled on, which the loaded configuration is then held to.
    `environment` is applied last, so a test that describes a different backend
    or an absent key overrides the four defaults below instead of colliding
    with them."""
    env = {k: v for k, v in os.environ.items() if k not in SCRUBBED}
    env["PYTHONPATH"] = str(REPO)
    # SCRUBBED drops AYL_HOME, so the default, $HOME/AskYourLibrary, would be the
    # developer's real one, config.env included: a home of the test's own.
    (tmp_path / "home").mkdir(exist_ok=True)
    env["HOME"] = str(tmp_path / "home")
    env.update({"LLM_BACKEND": "openrouter", "EMBED_BACKEND": "openrouter",
                "OPENROUTER_API_KEY": "not-a-real-key",
                "LIBRARY_DB_PATH": str(tmp_path / "nothing-here"), **environment})
    return subprocess.run([sys.executable, "-c", preflight_snippet(), expected, mode],
                          cwd=tmp_path, env=env, capture_output=True, text=True)


def test_the_snippet_s_child_has_a_home_of_its_own(tmp_path):
    """F8-preflight-home: the child never reads the developer's ~/AskYourLibrary."""
    run_preflight("", tmp_path)
    assert (tmp_path / "home").is_dir()


@pytest.mark.skipif(not have_package, reason="the package is not importable here")
def test_the_preflight_snippet_classifies_a_missing_index(tmp_path):
    result = run_preflight("no-index", tmp_path)
    assert result.returncode == 3, result.stdout + result.stderr
    assert str(tmp_path / "nothing-here") in result.stdout      # and still reports it


@pytest.mark.skipif(not have_package, reason="the package is not importable here")
def test_the_preflight_snippet_fails_a_problem_this_run_did_not_leave(tmp_path):
    """The same missing index, with nothing declared expected: an unclassified
    problem is exit 1, which is what ends the run."""
    result = run_preflight("", tmp_path)
    assert result.returncode == 1, result.stdout + result.stderr


@pytest.mark.skipif(not have_package, reason="the package is not importable here")
def test_the_preflight_snippet_reports_the_configuration_the_loader_resolves(tmp_path):
    """The last word belongs to the loader, not to the file the script wrote: a
    .env rewrite is no fix while the same shell exports something else. A local
    run whose loaded configuration is hosted ends at exit 6, with the values
    that decided it named."""
    result = run_preflight("no-index", tmp_path, mode="local", LANGSMITH_TRACING_V2="true")
    assert result.returncode == 6, result.stdout + result.stderr
    assert "LLM_BACKEND=openrouter, EMBED_BACKEND=openrouter" in result.stdout
    # The endpoint line whole, not a search for the host inside the output: a
    # substring test against a URL is the shape of an allow-list check and is
    # not one, and here the pair of endpoints is the whole point of the line.
    assert ("LLM_BASE_URL=https://openrouter.ai (path not shown), OLLAMA_URL=http://localhost:11434"
            in printed_lines(result.stdout))
    assert "tracing: LANGSMITH_TRACING_V2" in result.stdout
    assert "not the fully local one" in result.stdout
    for named in ("LLM_BACKEND=openrouter", "EMBED_BACKEND=openrouter", "LANGSMITH_TRACING_V2"):
        assert named in result.stdout.split("not the fully local one")[1]


@pytest.mark.skipif(not have_package, reason="the package is not importable here")
def test_the_preflight_snippet_prints_the_configuration_it_agrees_with(tmp_path):
    """The same environment under the hosted mode is the mode that run set up:
    the configuration is still printed, and the run goes on to the ordinary
    classification of what it knowingly left behind."""
    result = run_preflight("no-index", tmp_path, mode="hosted")
    assert result.returncode == 3, result.stdout + result.stderr
    assert "LLM_BACKEND=openrouter, EMBED_BACKEND=openrouter" in result.stdout
    assert ("LLM_BASE_URL=https://openrouter.ai (path not shown), OLLAMA_URL=http://localhost:11434"
            in printed_lines(result.stdout))
    assert "tracing: off" in printed_lines(result.stdout)


@pytest.mark.skipif(not have_package, reason="the package is not importable here")
def test_the_preflight_snippet_runs_the_tracing_switch_the_application_runs(tmp_path):
    """The five flags are not the whole rule. build_graph calls
    enable_tracing_if_key_present(), which turns a LANGCHAIN_API_KEY with no
    LANGCHAIN_TRACING_V2 set into LANGCHAIN_TRACING_V2=true — so reading the
    environment without running it reported "off" for a run that traces. The
    snippet runs the same function, and then names the destination; and with the
    name set to false, the key decides nothing."""
    result = run_preflight("no-index", tmp_path, mode="local",
                           LANGCHAIN_API_KEY="lsv2-not-a-real-key")
    assert result.returncode == 6, result.stdout + result.stderr
    assert ("tracing: LANGCHAIN_TRACING_V2 -> https://api.smith.langchain.com "
            "(the LangSmith default)") in printed_lines(result.stdout)
    assert "LANGCHAIN_TRACING_V2" in result.stdout.split("not the fully local one")[1]
    assert "lsv2-not-a-real-key" not in result.stdout + result.stderr

    result = run_preflight("no-index", tmp_path, mode="hosted",
                           LANGCHAIN_API_KEY="lsv2-not-a-real-key",
                           LANGCHAIN_TRACING_V2="false")
    assert result.returncode == 3, result.stdout + result.stderr
    assert "tracing: off" in printed_lines(result.stdout)


@pytest.mark.skipif(not have_package, reason="the package is not importable here")
@pytest.mark.parametrize("name", ["LANGCHAIN_TRACING", "LANGCHAIN_HANDLER"])
def test_the_preflight_snippet_reads_the_v1_names_as_langchain_core_does(tmp_path, name):
    """The app-level truth, checked where the run ends. `off` is not an off value
    for langchain_core: env_var_is_set counts every value but "", "0", "false"
    and "False" as set, and a set v1 name with v2 tracing off makes
    CallbackManager.configure() raise RuntimeError on the first model call. The
    snippet read all five names through one list of spellings, printed
    "tracing: off" and let the run finish. It now imports env_var_is_set — the
    function langchain_core itself calls — rather than keeping a copy of the rule
    that could drift from it."""
    result = run_preflight("no-index", tmp_path, mode="local", LLM_BACKEND="ollama",
                           EMBED_BACKEND="ollama", **{name: "off"})
    assert result.returncode == 6, result.stdout + result.stderr
    printed = printed_lines(result.stdout)
    assert "tracing: off" in printed             # the v2 reading, still true
    assert (f"tracing (v1): {name} is set as langchain_core reads it — the first model "
            "call raises RuntimeError unless v2 tracing is on") in printed
    assert name in result.stdout.split("not the fully local one")[1]


@pytest.mark.skipif(not have_package, reason="the package is not importable here")
@pytest.mark.parametrize("off", ["", "0", "false", "False"])
def test_the_preflight_snippet_keeps_the_v1_off_values_off(tmp_path, off):
    """The four values env_var_is_set does read as off, so the check is not the
    blunt one that would end every run carrying a LANGCHAIN_TRACING=false.

    What is asserted is the mode check, not the exit code: a local run's
    classification is `check_environment()`'s, which contacts Ollama, and there
    is none on a CI runner. So this pins that the run does NOT end at the mode
    mismatch and that the v1 line is not printed — the two things these four
    values decide — and leaves the classification to the tests that describe
    it."""
    result = run_preflight("no-index", tmp_path, mode="local", LLM_BACKEND="ollama",
                           EMBED_BACKEND="ollama", LANGCHAIN_TRACING=off,
                           LANGCHAIN_HANDLER=off)
    assert result.returncode != 6, result.stdout + result.stderr
    assert "not the fully local one" not in result.stdout
    assert "tracing: off" in printed_lines(result.stdout)
    assert "tracing (v1)" not in result.stdout


@pytest.mark.skipif(not have_package, reason="the package is not importable here")
def test_the_preflight_snippet_reports_a_v1_name_in_the_hosted_mode_too(tmp_path):
    """The hosted mode does not refuse a configuration it was asked for, so the
    v1 name is reported there rather than ending the run — as the RuntimeError it
    is, not as an upload."""
    result = run_preflight("no-index", tmp_path, mode="hosted", LANGCHAIN_HANDLER="off")
    assert result.returncode == 3, result.stdout + result.stderr
    assert ("tracing (v1): LANGCHAIN_HANDLER is set as langchain_core reads it — the "
            "first model call raises RuntimeError unless v2 tracing is on"
            ) in printed_lines(result.stdout)


def test_help_lists_every_flag(tmp_path):
    # Parsed before the platform and repository checks, so it answers anywhere.
    result = subprocess.run([BASH, str(SCRIPT), "--help"], cwd=tmp_path,
                            capture_output=True, text=True)
    assert result.returncode == 0
    for flag in ("--dry-run", "--yes", "--no-demo", "--hosted", "--print-env-resolution",
                 "--help"):
        assert flag in result.stdout


def test_unknown_flag_is_a_usage_error(tmp_path):
    result = subprocess.run([BASH, str(SCRIPT), "--nope"], cwd=tmp_path,
                            capture_output=True, text=True)
    assert result.returncode == 2
    assert "unknown option: --nope" in result.stderr


# --- reading .env the way the application reads it ---------------------------
# config.py loads .env with python-dotenv. The script has to read the same file
# the same way, and it cannot use python-dotenv to do it: the guard runs before
# uv exists, which is the point of it running before uv exists. So the parser is
# written out in bash, and these tests are what holds it to the library —
# `--print-env-resolution` dumps how the script read the file, and the real
# dotenv_values() (this suite runs under `uv run`, so it is the locked one) says
# what the application would read.
SUPPORTED_FORMS = """\
# a comment line, and a blank one below

PLAIN=value
export EXPORTED=value
  INDENTED=value
SPACED = value
EMPTY=
INLINE_COMMENT=value # this is a comment
HASH_NO_SPACE=val#ue
TRAILING_SPACES=value\x20\x20\x20
DOUBLE="a quoted value"
SINGLE='a quoted value'
DOUBLE_KEPT_SPACES="  kept  "
DOUBLE_ESCAPED_QUOTE="say \\"hi\\""
DOUBLE_NEWLINE="line one\\nline two"
DOUBLE_TAB="a\\tb"
DOUBLE_BACKSLASH="a\\\\b"
DOUBLE_HASH="a#b"
DOUBLE_THEN_COMMENT="value" # comment after the quote
SINGLE_ESCAPED_QUOTE='it\\'s here'
SINGLE_BACKSLASH='a\\\\b'
SINGLE_NO_ESCAPE='a\\nb'
BARE_DOLLAR=$HOME/books
UNQUOTED_BACKSLASH=a\\b
LAST_WINS=first
LAST_WINS=second
"""

# What is refused, and the reason the refusal has to name. Each is a form
# python-dotenv accepts (or silently drops) and this parser will not guess at:
# reading it differently from the application is how a "fully local" install
# ends up embedding the library somewhere else. The first five are whitespace:
# python-dotenv's parser is Python's own \s class, which is every one of these
# as well as the space and tab the shell reading handles, and reproducing that
# class in bash means classifying UTF-8 by hand in whatever locale the run
# inherits. They are refused by line number wherever on the line they appear.
REFUSED_FORMS = [
    ("BAD=x\fy\n", "a form feed (U+000C)"),
    ("BAD=x\vy\n", "a vertical tab (U+000B)"),
    ("BAD=x\u00a0y\n", "a non-breaking space (U+00A0)"),
    ("BAD=x\u2028y\n", "a line separator (U+2028)"),
    ("BAD=x\u3000y\n", "an ideographic space (U+3000)"),
    ('BAD="oops\n', "the \" quote is never closed on this line"),
    ('BAD="line one\nline two"\n', "the \" quote is never closed on this line"),
    ("BAD='oops\n", "the ' quote is never closed on this line"),
    ("BAD=${HOME}/x\n", "a ${...} interpolation, which python-dotenv expands"),
    ('BAD="${HOME}/x"\n', "a ${...} interpolation, which python-dotenv expands"),
    ("BADLINE\n", "no = on the line"),
    ('BAD="x" trailing\n', "text after the closing quote that is not a comment"),
    ("BAD-NAME=x\n", '"BAD-NAME" is not a plain NAME'),
]


def env_resolution(sandbox):
    """How the script reads the .env in the clone: one record per name, in the
    order the file defines them, with the value unescaped again."""
    root, _, env = sandbox
    result = subprocess.run([BASH, "scripts/install-mac.sh", "--print-env-resolution"],
                            cwd=root, env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    resolved = {}
    order = []
    for line in result.stdout.splitlines():
        if not line.startswith("env-resolution\t"):
            continue
        _, name, escaped = line.split("\t", 2)
        undone, index = "", 0
        while index < len(escaped):
            if escaped[index] == "\\":
                undone += {"n": "\n", "r": "\r", "t": "\t", "\\": "\\"}[escaped[index + 1]]
                index += 2
            else:
                undone += escaped[index]
                index += 1
        resolved[name] = undone
        order.append(name)
    return resolved, order


# --- and never printing what it read -----------------------------------------
# `--print-env-resolution` printed every value verbatim, and a .env is where the
# keys live: a stub run of it reproduced OPENROUTER_API_KEY, LANGCHAIN_API_KEY
# and CHAINLIT_PASSWORD on stdout, from the flag whose whole audience is people
# pasting its output into a bug report. The names below are the ones the script
# redacts, by the shape of the name rather than by a list of the ones this
# project happens to use. Written out here rather than parsed out of the script,
# so a change to either list has to be made deliberately in both.
SECRET_SUFFIXES = ("_API_KEY", "_KEY", "_TOKEN", "_SECRET", "_PASS")
# Realistic names, and values that are visibly not keys: the shape of the NAME is
# what the redaction reads, and a fixture written in a provider's real key format
# is a secret-scanner finding in this repository's own history for nothing.
SECRET_VALUES = {
    "OPENROUTER_API_KEY": "not-a-real-openrouter-key",
    "LANGCHAIN_API_KEY": "lsv2-not-a-real-langchain-key",
    "LANGSMITH_API_KEY": "lsv2-not-a-real-langsmith-key-either",
    "CHAINLIT_PASSWORD": "not-the-real-one-either",
    "CHAINLIT_AUTH_SECRET": "not-a-real-auth-secret",
    "HF_TOKEN": "not-a-real-hugging-face-token",
    "DB_PASS": "not-a-real-database-password",
}
# ... beside the names that only look like them. MAX_OUTPUT_TOKENS is a number,
# not a token, and it ships in .env.example.
SECRET_FORMS = "".join(f"{name}={value}\n" for name, value in SECRET_VALUES.items()) + """\
EMPTY_API_KEY=
LLM_BACKEND=ollama
EMBED_BACKEND=ollama
LANGCHAIN_TRACING_V2=false
MAX_OUTPUT_TOKENS=2048
OPENROUTER_BASE_URL=https://openrouter.ai/api/v1
"""


def is_secret_name(name):
    """The rule scripts/install-mac.sh redacts by (is_secret_name there)."""
    upper = name.upper()
    return "PASSWORD" in upper or upper.endswith(SECRET_SUFFIXES)


@mac_only
def test_the_env_resolution_never_prints_a_credential(sandbox):
    """Every value in the file, and not one of the secrets in either stream. The
    record still says whether the name is set and how long the value is — which
    is what an argument about how the file was read turns on — and the values
    that are not credentials are printed as they were read."""
    root, _, env = sandbox
    (root / ".env").write_text(SECRET_FORMS, encoding="utf-8")
    result = subprocess.run([BASH, "scripts/install-mac.sh", "--print-env-resolution"],
                            cwd=root, env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    for name, value in SECRET_VALUES.items():
        assert value not in result.stdout, f"{name} was printed to stdout"
        assert value not in result.stderr, f"{name} was printed to stderr"
    printed = result.stdout.splitlines()
    for name in ("OPENROUTER_API_KEY", "CHAINLIT_PASSWORD", "DB_PASS", "HF_TOKEN",
                 "CHAINLIT_AUTH_SECRET"):
        assert (f"env-resolution\t{name}\t<set, {len(SECRET_VALUES[name])} chars>"
                in printed), name
    assert "env-resolution\tEMPTY_API_KEY\t" in printed        # set to nothing stays that
    # The names that are not credentials, printed as the parser read them.
    assert "env-resolution\tMAX_OUTPUT_TOKENS\t2048" in printed
    assert "env-resolution\tLLM_BACKEND\tollama" in printed


@mac_only
def test_a_credential_in_the_env_reaches_neither_stream_of_a_whole_run(sandbox):
    """Not only the debug flag: the same .env through all twelve steps, with the
    guard's own summary lines among them."""
    root, _, _ = sandbox
    (root / ".env").write_text(SECRET_FORMS, encoding="utf-8")
    reaches_the_start_path(sandbox)
    result = real_run(sandbox, "--no-demo")
    assert result.returncode == 0, result.stderr
    for name, value in SECRET_VALUES.items():
        assert value not in result.stdout + result.stderr, f"{name} was printed"


@mac_only
def test_the_redacted_resolution_still_agrees_with_python_dotenv(sandbox):
    """The equivalence proof survives the redaction: same names, same order,
    same values for everything that is not a credential — and for the ones that
    are, both sides agree on whether the name is set, and the record's character
    count is the length of the value the library read."""
    from dotenv import dotenv_values

    root, _, _ = sandbox
    (root / ".env").write_text(SECRET_FORMS, encoding="utf-8")
    resolved, order = env_resolution(sandbox)
    real = dotenv_values(root / ".env")
    assert order == list(real)
    from ask_your_library.dataflow import ENDPOINT_VARS, shown_url
    for name, value in real.items():
        if name in ENDPOINT_VARS:
            # a URL-valued setting is printed as the allowlist prints it
            assert resolved[name] == shown_url(value), name
        elif not is_secret_name(name):
            assert resolved[name] == value, name
        elif value:
            assert resolved[name] == f"<set, {len(value)} chars>", name
        else:
            assert resolved[name] == "", name
    assert [name for name in real if is_secret_name(name)] == [
        *SECRET_VALUES, "EMPTY_API_KEY"], "the file stopped covering the redacted shapes"


@mac_only
def test_the_env_parser_reads_every_supported_form_as_python_dotenv_does(sandbox):
    """The equivalence proof. One .env carrying every form the parser claims to
    support — quotes of both kinds and the escapes inside them, an inline
    comment, an `export ` prefix, whitespace around the `=`, a bare $HOME that
    dotenv does NOT interpolate, a name defined twice — read by the script and
    by the library, compared value for value and in order.

    The parser this replaces was `sed -n "s/^NAME=//p"`: LLM_BACKEND="ollama"
    came back WITH its quotes, so the run classified itself as hosted, skipped
    the fully local guard entirely and let EMBED_BACKEND="openrouter" through,
    while python-dotenv read the very same file as a local answering model with
    every passage of the library embedded on OpenRouter."""
    from dotenv import dotenv_values

    root, _, _ = sandbox
    (root / ".env").write_text(SUPPORTED_FORMS, encoding="utf-8")
    resolved, order = env_resolution(sandbox)
    real = dotenv_values(root / ".env")
    assert order == list(real)
    assert resolved == dict(real)
    # And not a vacuous pass: the forms that used to be read wrong are in there.
    assert resolved["DOUBLE"] == "a quoted value"
    assert resolved["DOUBLE_NEWLINE"] == "line one\nline two"
    assert resolved["LAST_WINS"] == "second"


# Where the difference between the two whitespace classes actually decides a
# run: python-dotenv strips a comment on any of these, so LLM_BACKEND is
# "ollama" and the fully local guard applies to the whole file. The shell
# reading kept the character in the value, LLM_BACKEND never equalled "ollama",
# the run classified itself as hosted, and EMBED_BACKEND=openrouter on the next
# line went through — the whole library embedded off the machine by a run whose
# banner said "fully local".
WHITESPACE_BEFORE_A_COMMENT = [("\f", "a form feed (U+000C)"),
                               ("\v", "a vertical tab (U+000B)"),
                               ("\u00a0", "a non-breaking space (U+00A0)")]


@mac_only
@pytest.mark.parametrize("char,reason", WHITESPACE_BEFORE_A_COMMENT,
                         ids=[reason[-7:-1] for _, reason in WHITESPACE_BEFORE_A_COMMENT])
def test_whitespace_this_parser_cannot_classify_stops_the_run(sandbox, char, reason):
    from dotenv import dotenv_values

    root, records, _ = sandbox
    (root / ".env").write_text(f"LLM_BACKEND=ollama{char}# local\nEMBED_BACKEND=openrouter\n",
                               encoding="utf-8")
    # The half that makes it a security question and not a formatting one.
    assert dotenv_values(root / ".env")["LLM_BACKEND"] == "ollama"
    result = real_run(sandbox, "--no-demo")
    assert result.returncode == 2, result.stdout
    assert f"the .env already in this clone, line 1: {reason}" in " ".join(
        error_lines(result.stderr))
    assert invoked(records) == []
    assert not any("warning: EMBED_BACKEND" in line for line in printed_lines(result.stdout)), (
        "the run classified itself as hosted instead of refusing the line")


@mac_only
@pytest.mark.parametrize("text,reason", REFUSED_FORMS,
                         ids=[reason[:28] for _, reason in REFUSED_FORMS])
def test_an_env_line_outside_the_supported_subset_stops_the_run(sandbox, text, reason):
    """Fail closed, by line number, before anything is installed. The subset is
    what this parser can promise to read exactly as python-dotenv does; outside
    it the two readings differ, and the difference decides where the data goes,
    so neither is safe to assume."""
    root, records, _ = sandbox
    (root / ".env").write_text("GOOD=1\n" + text, encoding="utf-8")
    result = real_run(sandbox, "--no-demo")
    assert result.returncode == 2, result.stdout
    assert f"the .env already in this clone, line 2: {reason}" in " ".join(
        error_lines(result.stderr))
    assert invoked(records) == []


@mac_only
@pytest.mark.parametrize("text,conflict", [
    ('LLM_BACKEND="ollama"\nEMBED_BACKEND="openrouter"\n', "EMBED_BACKEND=openrouter"),
    ("LLM_BACKEND='ollama'\nEMBED_BACKEND='openrouter'\n", "EMBED_BACKEND=openrouter"),
    ("export LLM_BACKEND=ollama\nexport EMBED_BACKEND=openrouter\n", "EMBED_BACKEND=openrouter"),
    ("LLM_BACKEND = ollama\nEMBED_BACKEND = openrouter\n", "EMBED_BACKEND=openrouter"),
    ("LLM_BACKEND=ollama # local\nEMBED_BACKEND=openrouter # hosted\n",
     "EMBED_BACKEND=openrouter"),
    ('LLM_BACKEND=ollama\nOLLAMA_URL="http://ollama.example.com"\n',
     "OLLAMA_URL=http://ollama.example.com"),
    ('LLM_BACKEND=ollama\nLANGSMITH_TRACING_V2="true"\n', "LANGSMITH_TRACING_V2=true"),
])
def test_a_quoted_or_decorated_env_is_judged_by_its_value(sandbox, text, conflict):
    """Every one of these files selects the local answering model and then
    contradicts it, and every one of them walked through: the quotes, the
    `export `, the spaces around the `=` and the trailing comment all stayed in
    the value, so LLM_BACKEND never equalled "ollama" and the guard was never
    applied to the rest of the file."""
    root, records, _ = sandbox
    (root / ".env").write_text(text, encoding="utf-8")
    result = real_run(sandbox, "--no-demo")
    assert result.returncode == 2, result.stdout
    assert any(line.startswith(conflict + " (the .env already in this clone)")
               for line in error_lines(result.stderr)), error_lines(result.stderr)
    assert invoked(records) == []


# --- the guard runs before anything is installed -----------------------------
@mac_only
def test_the_guard_refuses_before_brew_would_install_uv(sandbox, tmp_path):
    """The fail-closed resolution used to sit after steps 5 and 6, where `brew
    install uv` and `uv python install` download and write. On a PATH with no uv
    — a fresh Mac, which is this script's whole audience — the run that was
    about to be refused had already installed a package manager's worth of
    software. Nothing between step 2 and the guard needs a tool: it reads
    pyproject.toml, config.py and .env.example, and those are files."""
    root, records, env = sandbox
    bindir = tmp_path / "no-uv-bin"
    bindir.mkdir()
    for name in ("brew", "ollama", "curl"):          # every recorder except uv
        stub = bindir / name
        stub.write_text(f'#!/bin/sh\necho "$@" >> "{records}/{name}"\nexit 0\n')
        stub.chmod(0o755)
    env = {**env, "PATH": os.pathsep.join([str(bindir), "/usr/bin", "/bin"]),
           **HOSTED_SHELL}
    result = subprocess.run([BASH, "scripts/install-mac.sh", "--no-demo"],
                            cwd=root, env=env, capture_output=True, text=True)
    assert result.returncode == 2, result.stdout
    assert "[3/12] Homebrew" not in result.stdout          # it never got that far
    assert invoked(records) == []
    assert not (root / ".env").exists()


@mac_only
def test_the_ollama_host_gate_refuses_before_brew_would_install_uv(sandbox, tmp_path):
    """The same for OLLAMA_HOST, which stood in step 7 instead: on a PATH with no
    uv — a fresh Mac — `brew install uv` and `uv python install` had already run
    by the time the run was refused for a variable that points a server, and an
    `ollama pull`, at somebody else's machine. It reads one exported variable and
    needs no tool, so it is judged with the rest of the resolution."""
    root, records, env = sandbox
    bindir = tmp_path / "no-uv-bin"
    bindir.mkdir()
    for name in ("brew", "ollama", "curl"):          # every recorder except uv
        stub = bindir / name
        stub.write_text(f'#!/bin/sh\necho "$@" >> "{records}/{name}"\nexit 0\n')
        stub.chmod(0o755)
    env = {**env, "PATH": os.pathsep.join([str(bindir), "/usr/bin", "/bin"]),
           "OLLAMA_HOST": "ollama.example.com:11434"}
    result = subprocess.run([BASH, "scripts/install-mac.sh", "--no-demo"],
                            cwd=root, env=env, capture_output=True, text=True)
    assert result.returncode == 1, result.stdout
    assert "[3/12] Homebrew" not in result.stdout          # it never got that far
    assert invoked(records) == []
    assert not (root / ".env").exists()


@mac_only
def test_a_missing_uv_is_installed_when_the_guard_lets_the_run_through(sandbox, tmp_path):
    """The other half, so the test above is not passing on a script that simply
    stopped installing uv: with nothing exported, the same PATH gets uv."""
    root, records, env = sandbox
    bindir = tmp_path / "no-uv-bin"
    bindir.mkdir()
    for name in ("brew", "ollama", "curl"):
        stub = bindir / name
        stub.write_text(f'#!/bin/sh\necho "$@" >> "{records}/{name}"\nexit 0\n')
        stub.chmod(0o755)
    env = {**env, "PATH": os.pathsep.join([str(bindir), "/usr/bin", "/bin"])}
    result = subprocess.run([BASH, "scripts/install-mac.sh", "--dry-run", "--no-demo"],
                            cwd=root, env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert "would run: brew install uv" in result.stdout
    assert invoked(records) == [], "a dry run invoked a tool"


# --- the five tracing flags, the two key names, the two endpoints ------------
# Two truth tables, not one. The three v2-only names are read by langsmith, which
# uploads on the exact string "true"; the two v1 names are read by
# langchain_core's env_var_is_set, whose only off values are "", "0", "false" and
# "False" — so LANGCHAIN_TRACING=off is SET, and a set v1 name with v2 tracing
# off makes CallbackManager.configure() raise RuntimeError on the first model
# call. LANGCHAIN_TRACING is in both lists: langsmith reads it as the fallback
# for TRACING_V2 and langchain_core as a v1 switch, so it has to pass both.
TRACING_V2_FLAGS = ["LANGSMITH_TRACING_V2", "LANGCHAIN_TRACING_V2", "LANGSMITH_TRACING"]
TRACING_V1_FLAGS = ["LANGCHAIN_TRACING", "LANGCHAIN_HANDLER"]
TRACING_FLAGS = TRACING_V2_FLAGS + TRACING_V1_FLAGS
# The spellings each side reads as off, and the ones that read as off and are not.
OFF_FOR_V2 = ["false", "0", "no", "off", "FALSE", "Off", ""]
OFF_FOR_V1 = ["false", "False", "0", ""]
ON_FOR_V1 = ["off", "no", "FALSE", "Off", "true", "1"]
V2_EFFECT = "prompts and answers would be uploaded as traces"
V1_EFFECT = ("the v1 names have only 0, false and False as off values, so this is tracing "
             "on: prompts and answers uploaded, or a RuntimeError on the first model call")


@mac_only
@pytest.mark.parametrize("flag", TRACING_FLAGS)
def test_every_tracing_flag_stops_the_fully_local_install(sandbox, flag):
    """langchain_core reads all five, under both prefixes and in the v1
    spellings, and any of them at a value that is not one of the spellings of
    off means prompts, retrieved passages and answers are uploaded. One test
    covered one flag; the other four were an assumption."""
    root, records, _ = sandbox
    effect = V1_EFFECT if flag in TRACING_V1_FLAGS else V2_EFFECT
    result = real_run(sandbox, "--no-demo", **{flag: "true"})
    assert result.returncode == 2, result.stdout
    assert f"{flag}=true (exported in this shell) — {effect}" in error_lines(result.stderr)
    assert invoked(records) == []
    assert not (root / ".env").exists()


@mac_only
@pytest.mark.parametrize("flag", TRACING_V2_FLAGS)
@pytest.mark.parametrize("off", OFF_FOR_V2)
def test_a_v2_tracing_flag_that_is_off_is_not_a_conflict(sandbox, flag, off):
    """The other half of the same rule, across every v2 name rather than one of
    them: these are the spellings langsmith reads as off, and a guard that
    refused them would refuse the .env this script writes itself."""
    root, _, _ = sandbox
    result = real_run(sandbox, "--no-demo", **{flag: off})
    assert result.returncode == 0, result.stderr
    assert "LLM_BACKEND=ollama" in (root / ".env").read_text()


@mac_only
@pytest.mark.parametrize("flag", TRACING_V1_FLAGS)
@pytest.mark.parametrize("off", OFF_FOR_V1)
def test_a_v1_tracing_name_at_its_own_off_values_is_not_a_conflict(sandbox, flag, off):
    """env_var_is_set has exactly four off values, and all four have to go
    through: a gate that refused `false` on the v1 names would refuse the way out
    it recommends."""
    root, _, _ = sandbox
    result = real_run(sandbox, "--no-demo", **{flag: off})
    assert result.returncode == 0, result.stderr
    assert "LLM_BACKEND=ollama" in (root / ".env").read_text()


@mac_only
@pytest.mark.parametrize("flag", TRACING_V1_FLAGS)
@pytest.mark.parametrize("value", ON_FOR_V1)
def test_a_v1_tracing_name_that_only_looks_off_stops_the_fully_local_install(sandbox, flag,
                                                                            value):
    """`LANGCHAIN_TRACING=off` is set as far as langchain_core is concerned, and
    a set v1 name with v2 tracing off raises RuntimeError inside
    CallbackManager.configure() on the first model call. One truth table for all
    five names accepted it, reported "tracing off", installed everything and left
    an application that could not answer a question."""
    root, records, _ = sandbox
    result = real_run(sandbox, "--no-demo", **{flag: value})
    assert result.returncode == 2, result.stdout
    assert f"{flag}={value} (exported in this shell) — {V1_EFFECT}" in error_lines(result.stderr)
    assert any("every value but 0, false and False counts as" in line
               for line in error_lines(result.stderr)), "the rule is not named"
    assert invoked(records) == []
    assert not (root / ".env").exists()


@mac_only
@pytest.mark.parametrize("flag", TRACING_V1_FLAGS)
def test_hosted_mode_reports_a_v1_name_as_the_runtime_error_it_is(sandbox, flag):
    """The hosted mode reports rather than refuses — but not as an upload: a set
    v1 name with v2 tracing off sends nothing anywhere, it stops the first model
    call. `tracing is on: ... uploaded to <endpoint>` described the wrong
    consequence, and for LANGCHAIN_HANDLER it described one that cannot happen."""
    result = real_run(sandbox, "--no-demo", "--hosted", **{flag: "off"})
    assert result.returncode == 0, result.stderr
    printed = printed_lines(result.stdout)
    assert f"set as langchain_core reads it: {flag} — it counts every value but 0," in printed
    assert ("false and False as tracing on, so the first model call raises RuntimeError"
            in printed)
    assert not any(line.startswith("tracing is on:") for line in printed)


@mac_only
def test_the_langsmith_key_is_reported_and_does_not_decide_anything(sandbox):
    """Both key names are reported, because a reader who has one usually has the
    other — but only LANGCHAIN_API_KEY is judged: graph.py names that one, and
    no SDK starts tracing on a LANGSMITH_API_KEY with every flag off. Neither
    value is ever printed."""
    root, _, _ = sandbox
    result = real_run(sandbox, "--no-demo", LANGSMITH_API_KEY="lsv2-not-a-real-key")
    assert result.returncode == 0, result.stderr
    assert "LANGSMITH_API_KEY=<set> (exported in this shell)" in printed_lines(result.stdout)
    assert "lsv2-not-a-real-key" not in result.stdout + result.stderr
    assert "LLM_BACKEND=ollama" in (root / ".env").read_text()


@mac_only
@pytest.mark.parametrize("name", ["LANGSMITH_ENDPOINT", "LANGCHAIN_ENDPOINT"])
def test_the_refusal_names_the_endpoint_the_traces_would_go_to(sandbox, name):
    """A destination, not a switch: the endpoint variables are never a conflict
    of their own, they are what the refusal has to name instead of the LangSmith
    default. Both prefixes are the same setting, and either one alone decides.

    The .env here is the one a reader writes by hand — .env.example with the
    local backend and its two tracing lines still commented out — because that
    is the state in which the key alone decides."""
    root, records, _ = sandbox
    (root / ".env").write_text(env_example_with_local_backend(root))
    result = real_run(sandbox, "--no-demo", LANGCHAIN_API_KEY="lsv2-not-a-real-key",
                      **{name: "https://eu.api.smith.langchain.com"})
    assert result.returncode == 2, result.stdout
    assert ("LANGCHAIN_API_KEY=<set> (exported in this shell) — a key with no "
            "LANGCHAIN_TRACING_V2 set turns tracing on by itself: prompts and answers "
            "would be uploaded to https://eu.api.smith.langchain.com"
            ) in error_lines(result.stderr)
    assert invoked(records) == []


@mac_only
@pytest.mark.parametrize("name", ["LANGSMITH_ENDPOINT", "LANGCHAIN_ENDPOINT"])
def test_hosted_mode_names_the_endpoint_where_tracing_is_only_reported(sandbox, name):
    """The hosted mode does not refuse tracing — it says where the second copy
    of the prompts and the retrieved passages is going."""
    result = real_run(sandbox, "--no-demo", "--hosted", LANGSMITH_TRACING_V2="true",
                      **{name: "https://eu.api.smith.langchain.com"})
    assert result.returncode == 0, result.stderr
    printed = printed_lines(result.stdout)
    assert "tracing is on: prompts, retrieved passages and answers are uploaded to" in printed
    # `.count(...) == 1` and not `in`: the destination gets a line of its own, so
    # the assertion is that exactly one printed line IS that URL. A bare URL
    # literal on the left of an `in` reads as a substring test on a URL wherever
    # it appears, which is the shape this file removed everywhere else.
    assert printed.count("https://eu.api.smith.langchain.com") == 1


# --- OLLAMA_HOST: the host, exactly ------------------------------------------
@mac_only
@pytest.mark.parametrize("bind", [
    "http://localhost:11434@ollama.example.com",   # userinfo, with a scheme
    "localhost:11434@ollama.example.com",          # ... and without one
    "[::1]:11434@ollama.example.com",
    "localhost.evil.com:11434",                    # loopback as a prefix of the host
    "127.0.0.1.evil.com",
    "localhost:notaport",                          # a port that is not a port
    "localhost/../x",                              # a path, so not an authority
    "ftp://localhost",                             # a scheme nothing serves on
])
def test_a_host_that_only_looks_like_loopback_is_refused(sandbox, bind):
    """The host of http://localhost:11434@ollama.example.com is
    ollama.example.com — everything in front of the @ is userinfo, and it is
    exactly the text a match on `localhost:*` reads as this machine. OLLAMA_HOST
    is where step 8's `ollama pull` goes, so that match sent this run's models to
    whatever machine the variable named. The authority is parsed and the host
    compared exactly; a bind address has no userinfo at all, so an @ in one is
    refused outright."""
    _, records, _ = sandbox
    from ask_your_library.dataflow import shown_url
    result = real_run(sandbox, "--no-demo", OLLAMA_HOST=bind)
    assert result.returncode == 1, result.stdout
    # Named as every URL-valued setting is printed: what is in front of an @ is
    # replaced (it may be a credential), the host the request would reach is kept.
    assert f"OLLAMA_HOST={shown_url(bind)}" in result.stderr
    assert invoked(records) == [], "the gate let a tool run past it"


@mac_only
@pytest.mark.parametrize("bind", ["LOCALHOST", "127.0.0.1", "::1", "[::1]",
                                  "http://LOCALHOST:11434", "HTTPS://localhost"])
def test_the_case_folded_loopback_spellings_still_pass(sandbox, bind):
    """A host name is case-insensitive, and the bracketless ::1 is the form a
    bind address takes. Refusing these would be the wrong half of the gate to
    fail: they are this machine."""
    _, records, _ = sandbox
    reaches_the_start_path(sandbox)
    result = real_run(sandbox, "--no-demo", OLLAMA_HOST=bind)
    assert result.returncode == 0, result.stderr
    assert "OLLAMA_HOST" not in result.stderr
    assert "services run ollama" in (records / "brew").read_text()


@mac_only
def test_a_userinfo_ollama_url_that_is_this_machine_is_not_refused(sandbox):
    """The URL reading is the one that HAS a userinfo production, so it is
    stripped there instead of refused: http://reader@localhost:11434 is this
    machine. Failing closed on the wrong half is still failing."""
    root, _, _ = sandbox
    result = real_run(sandbox, "--no-demo", OLLAMA_URL="http://reader@localhost:11434")
    assert result.returncode == 0, result.stderr
    assert "LLM_BACKEND=ollama" in (root / ".env").read_text()


# --- where the library is embedded -------------------------------------------
@mac_only
def test_hosted_mode_warns_when_the_embedder_is_openrouter(sandbox):
    """--hosted moves the ANSWERING model and nothing else. EMBED_BACKEND=
    openrouter sends every passage of the library to OpenRouter — not one
    question, the whole library — and it produced no warning at all, including
    for the exported combination this file's own HOSTED_SHELL describes: the
    run reported the variable two lines earlier as "reported only" and went on.
    The warning has to name the endpoint it resolves to."""
    result = real_run(sandbox, "--no-demo", "--hosted", **HOSTED_SHELL)
    assert result.returncode == 0, result.stderr
    printed = printed_lines(result.stdout)
    assert ("warning: EMBED_BACKEND=openrouter (exported in this shell), which is"
            in printed)
    assert "not on this machine — every passage of your library would be sent to" in printed
    assert printed.count("https://openrouter.ai (path not shown)") == 1


@mac_only
def test_a_hosted_embedder_pulls_no_embedding_model(sandbox):
    """And the pull follows the same resolution: bge-m3 is 1.2 GB fetched for an
    embedder that is never going to be asked anything."""
    embed_model, _ = config_models()
    _, records, _ = sandbox
    result = real_run(sandbox, "--no-demo", "--hosted", **HOSTED_SHELL)
    assert result.returncode == 0, result.stderr
    assert "no embedding model is pulled" in result.stdout
    assert not (records / "ollama").exists(), f"{embed_model} was pulled for nothing"


@mac_only
def test_the_local_mode_still_refuses_a_hosted_embedder_rather_than_warning(sandbox):
    """The warning belongs to the hosted mode only: under the fully local one
    the same value is a contradiction of the mode and is refused outright."""
    root, _, _ = sandbox
    result = real_run(sandbox, "--no-demo", EMBED_BACKEND="openrouter")
    assert result.returncode == 2, result.stdout
    assert ("EMBED_BACKEND=openrouter (exported in this shell) — every passage would be "
            "embedded by OpenRouter") in error_lines(result.stderr)
    assert not (root / ".env").exists()


# --- hosted and local, decided by one resolver -------------------------------
@mac_only
def test_hosted_with_an_exported_local_backend_pulls_the_answering_model(sandbox):
    """`--hosted LLM_BACKEND=ollama` is a local answering model: config.py reads
    .env without overriding what is exported, so the flag loses. The script read
    the flag for the pull and the environment for everything else, so it pulled
    no answering model, expected a key it does not need, and finished at "Done."
    with the first question about to ask Ollama for a model nothing fetched."""
    embed_model, llm_model = config_models()
    _, records, _ = sandbox
    result = real_run(sandbox, "--no-demo", "--hosted", LLM_BACKEND="ollama")
    assert result.returncode == 0, result.stderr
    pulled = (records / "ollama").read_text()
    assert f"pull {llm_model}" in pulled, "the answering model this run needs was skipped"
    assert f"pull {embed_model}" in pulled


@mac_only
def test_the_dry_run_plan_names_the_mode_the_loader_settles_on(sandbox):
    """The plan says which expectation step 12 will hold the loaded
    configuration to, and that is the resolver's answer, not the flag's."""
    out = dry_run(sandbox, "--hosted", "--no-demo")
    assert "it is not the hosted one this run set up" in out


# --- the preflight snippet, on the hosted half -------------------------------
@pytest.mark.skipif(not have_package, reason="the package is not importable here")
def test_the_preflight_snippet_holds_a_hosted_run_to_its_backend(tmp_path):
    """The symmetric check, which did not exist: `if mode == "local"` and
    nothing else, so every hosted run ended in the ordinary classification
    however far the loaded configuration had drifted from it."""
    result = run_preflight("no-index", tmp_path, mode="hosted", LLM_BACKEND="ollama")
    assert result.returncode == 6, result.stdout + result.stderr
    assert "not the hosted one: LLM_BACKEND=ollama" in result.stdout


@pytest.mark.skipif(not have_package, reason="the package is not importable here")
def test_the_preflight_snippet_runs_the_tracing_hook_before_either_check(tmp_path):
    """Both expectations are judged after enable_tracing_if_key_present(), so a
    key that turns tracing on decides the local check the same way a flag would
    — and the hosted one still reports where the traces go."""
    result = run_preflight("no-index no-key", tmp_path, mode="hosted",
                           OPENROUTER_API_KEY="",
                           LANGCHAIN_API_KEY="lsv2-not-a-real-key")
    assert result.returncode == 5, result.stdout + result.stderr
    assert ("tracing: LANGCHAIN_TRACING_V2 -> https://api.smith.langchain.com "
            "(the LangSmith default)") in printed_lines(result.stdout)
    assert "lsv2-not-a-real-key" not in result.stdout + result.stderr


# --- .env.example is the local configuration, so --hosted is the transform ----

@mac_only
def test_hosted_mode_turns_the_local_example_back_into_a_hosted_env(sandbox):
    """.env.example ships the fully local configuration since 10.09.2026, so
    --hosted has to transform it. `cat .env.example`, which is what this used to
    be, would now write a fully local .env under a banner that says hosted."""
    root, _, _ = sandbox
    result = real_run(sandbox, "--no-demo", "--hosted")
    assert result.returncode == 0, result.stderr
    written = (root / ".env").read_text(encoding="utf-8")
    assert "\nLLM_BACKEND=openrouter\n" in written
    # The three OpenRouter settings the example ships commented out. This backend
    # is the only one that reads them, and a hosted .env without them leaves the
    # model and the cost estimate to defaults the reader never sees.
    assert "\nORCHESTRATOR_MODEL=deepseek/deepseek-v4-flash-0731\n" in written
    assert "\nPRICE_IN_PER_MTOK=0.06\n" in written
    assert "\nPRICE_OUT_PER_MTOK=0.12\n" in written
    # The backup ships as `## ` lines the installer must leave commented: one
    # uncommented ORCHESTRATOR_MODEL too many and the later line wins.
    assert written.count("\nORCHESTRATOR_MODEL=") == 1
    assert "\n## ORCHESTRATOR_MODEL=google/gemini-3.8-flash\n" in written
    assert "\n## LLM_REASONING=provider\n" in written
    # The hosted time budgets, not the longer local ones the example carries.
    assert "\nLLM_TIMEOUT_S=120\n" in written and "\nQUESTION_DEADLINE_S=300\n" in written
    # A key is never written by this script, in either mode.
    assert "\nOPENROUTER_API_KEY=\n" in written


@mac_only
def test_the_local_env_this_script_writes_is_the_example_it_already_ships(sandbox):
    """The other half: the local mode's substitutions are rewrites of a line to
    itself now, and that has to stay true — a drift in .env.example would
    otherwise be invisible until somebody's first question went to a provider."""
    root, _, _ = sandbox
    result = real_run(sandbox, "--no-demo")
    assert result.returncode == 0, result.stderr
    written = (root / ".env").read_text(encoding="utf-8")
    assert "\nLLM_BACKEND=ollama\n" in written
    assert "\nLLM_TIMEOUT_S=600\n" in written and "\nQUESTION_DEADLINE_S=1200\n" in written
    # Commented out, so nothing routes the local mode's model or prices anywhere.
    assert "\n# ORCHESTRATOR_MODEL=" in written and "\n# PRICE_IN_PER_MTOK=" in written


# --- the closing message -----------------------------------------------------

@mac_only
def test_the_closing_message_leads_with_the_index_then_the_free_first_question(sandbox):
    """After this script finishes, one command has to answer a question — and
    the reader has to be told which, in which order, and that it costs nothing.
    With no index yet the reader's own books come first: `ayl ask` before them
    exits 3 on a preflight that says the same thing one step later. The demo
    library is offered beside them, as its own index."""
    out = dry_run(sandbox)
    build = out.index("uv run ayl add ~/books\n      index your own .txt / .md / .epub / .pdf books first")
    question = out.index('uv run ayl ask "..."')
    assert build < question
    assert "uv run ayl init --demo" in out
    assert "No account, no key, nothing to pay" in out
    # The model this run pulled, not a name the script was written against.
    _, llm_model = config_models()
    assert f"{llm_model} answers" in out


@mac_only
def test_the_closing_message_of_a_hosted_run_says_the_key_comes_first(sandbox):
    """The hosted mode is the one that needs an account, and the sentence the
    local mode gets would be false in it."""
    out = dry_run(sandbox, "--hosted")
    assert "Set OPENROUTER_API_KEY in .env before you run it" in out
    assert "No account, no key, nothing to pay" not in out


@mac_only
def test_no_demo_closes_on_the_reader_s_own_books_not_the_demo_build(sandbox):
    """--no-demo already said the demo corpus is not wanted; offering it again
    as the next step reads as the script not having listened."""
    out = dry_run(sandbox, "--no-demo")
    assert "index your own .txt / .md / .epub / .pdf books first" in out
    assert "ayl init --demo" not in out


@mac_only
def test_an_existing_index_closes_on_the_first_question_itself(sandbox):
    root, _, _ = sandbox
    (root / "data" / "lancedb" / "transcripts_ollama.lance").mkdir(parents=True)
    out = dry_run(sandbox)
    assert 'uv run ayl ask "..."' in out
    assert "What does Marcus Aurelius" not in out, "that index may be the reader's own books"
    # The demo library is offered by running `ayl init`, never by a bare run
    # of the demo script, which writes this one.
    assert "would run: uv run ayl init\n" in out
    assert "ingest_demo_corpus.py" not in out


@mac_only
def test_yes_builds_the_demo_library_for_a_reader_who_already_has_an_index(sandbox):
    """--yes promises the separate demo library; an index of the reader's own
    is no reason to skip `ayl init --demo`, which builds apart from it and has
    its own safeguards (F2-installer-yes)."""
    root, _, _ = sandbox
    (root / "data" / "lancedb" / "transcripts_ollama.lance").mkdir(parents=True)
    out = dry_run(sandbox, "--yes")
    assert "an index is already there; nothing is rebuilt" in out
    assert "would run: uv run ayl init --demo\n" in out
    out = dry_run(sandbox, "--no-demo")
    assert "ayl init" not in out.split("[11/12]")[1].split("[12/12]")[0]


@mac_only
def test_a_real_run_over_an_existing_index_still_runs_ayl_init(sandbox):
    root, records, _ = sandbox
    (root / "data" / "lancedb" / "transcripts_ollama.lance").mkdir(parents=True)
    result = real_run(sandbox, "--yes")
    assert result.returncode == 0, result.stderr
    assert "run ayl init --demo\n" in (records / "uv").read_text()


# --- where the demo index goes (ADR-026) --------------------------------------
# Step 11 answers the question config.resolve_db_path answers, in bash, because
# nothing is installed yet when it asks: LIBRARY_DB_PATH when set, else an old
# data/lancedb that holds this backend's transcripts table, else $AYL_HOME/index.

@mac_only
def test_the_demo_index_defaults_under_the_home_folder_not_the_checkout(sandbox, tmp_path):
    root, _, env = sandbox
    env["HOME"] = str(tmp_path / "reader")
    out = dry_run(sandbox)
    assert f"Library: your index at {tmp_path}/reader/AskYourLibrary/index" in out
    assert str(root / "data") not in out


@mac_only
def test_the_demo_index_follows_ayl_home_with_its_tilde_expanded(sandbox, tmp_path):
    _, _, env = sandbox
    env["HOME"] = str(tmp_path / "reader")
    env["AYL_HOME"] = "~/elsewhere"
    out = dry_run(sandbox)
    assert f"Library: your index at {tmp_path}/reader/elsewhere/index" in out


@mac_only
def test_an_old_index_in_the_checkout_is_found_where_it_is(sandbox):
    """An install re-run in a clone that built the demo corpus before the move
    must not offer to build it again somewhere else."""
    root, _, _ = sandbox
    (root / "data" / "lancedb" / "transcripts_ollama.lance").mkdir(parents=True)
    out = dry_run(sandbox)
    assert f"Library: your index at {root}/data/lancedb" in out
    assert "an index is already there; nothing is rebuilt" in out
    assert "update it later with: uv run scripts/ingest_demo_corpus.py" not in out


@mac_only
def test_an_old_folder_without_the_table_is_not_the_index(sandbox, tmp_path):
    root, _, env = sandbox
    env["HOME"] = str(tmp_path / "reader")
    (root / "data" / "lancedb" / "cards_ollama.lance").mkdir(parents=True)
    out = dry_run(sandbox)
    assert f"Library: your index at {tmp_path}/reader/AskYourLibrary/index" in out


@mac_only
def test_an_explicit_index_path_is_used_as_written(sandbox, tmp_path):
    root, _, env = sandbox
    (root / "data" / "lancedb" / "transcripts_ollama.lance").mkdir(parents=True)
    env["LIBRARY_DB_PATH"] = str(tmp_path / "mine")
    out = dry_run(sandbox)
    assert f"Library: your index at {tmp_path}/mine" in out


@mac_only
@pytest.mark.parametrize("exported", ["", "   "])
def test_an_exported_blank_index_path_is_unset_even_over_the_dotenv(sandbox, tmp_path, exported):
    """python-dotenv does not override a variable that exists, blank or not, and
    config.py reads a blank or whitespace-only LIBRARY_DB_PATH as unset — so the
    app lands on $AYL_HOME/index, and step 11 has to say the same, not the .env
    line it would have fallen through to."""
    root, _, env = sandbox
    (root / ".env").write_text(f"LIBRARY_DB_PATH={tmp_path}/from-dotenv\n")
    env["HOME"] = str(tmp_path / "reader")
    env["LIBRARY_DB_PATH"] = exported
    out = dry_run(sandbox)
    assert f"Library: your index at {tmp_path}/reader/AskYourLibrary/index" in out


@mac_only
def test_the_dotenv_index_path_is_used_when_nothing_is_exported(sandbox, tmp_path):
    root, _, env = sandbox
    (root / ".env").write_text(f"LIBRARY_DB_PATH={tmp_path}/from-dotenv\n")
    out = dry_run(sandbox)
    assert f"Library: your index at {tmp_path}/from-dotenv" in out


@mac_only
@pytest.mark.parametrize("exported", ["", "  "])
def test_a_blank_ayl_home_is_the_default_home(sandbox, tmp_path, exported):
    _, _, env = sandbox
    env["HOME"] = str(tmp_path / "reader")
    env["AYL_HOME"] = exported
    out = dry_run(sandbox)
    assert f"Library: your index at {tmp_path}/reader/AskYourLibrary/index" in out


@mac_only
@pytest.mark.parametrize("named_user", ["~someone", "~someone/books"])
def test_an_ayl_home_named_by_user_is_refused_not_guessed(sandbox, tmp_path, named_user):
    """config.py's expanduser turns ~someone/books into that user's home; the
    script cannot resolve it the same way, and a literal `~someone/books/index`
    would be an index the app never opens. Refused with the value named, and
    the configuration error's exit status (2)."""
    root, _, env = sandbox
    env["HOME"] = str(tmp_path / "reader")
    env["AYL_HOME"] = named_user
    result = subprocess.run([BASH, "scripts/install-mac.sh", "--dry-run"], cwd=root, env=env,
                            capture_output=True, text=True)
    assert result.returncode == 2, result.stdout + result.stderr
    assert f"AYL_HOME={named_user} names a home folder by user" in result.stderr
    assert "absolute path or as ~/..." in result.stderr
    assert "Demo corpus: an index at" not in result.stdout


def test_the_installer_s_data_flow_names_are_the_package_s():
    """Its guard runs before any Python is installed, so it keeps a bash copy
    of ask_your_library.dataflow's lists; a name added on one side only is a
    variable one of the two judges and the other does not."""
    from ask_your_library import dataflow
    text = SCRIPT.read_text(encoding="utf-8")
    for name in ("BACKEND_VARS", "ENDPOINT_VARS", "TRACING_V2_VARS", "TRACING_V1_VARS",
                 "TRACING_VARS", "KEY_VARS"):
        written = re.search(rf'^{name}="([^"$]*)"$', text, re.M)
        assert written, name
        assert tuple(written.group(1).split()) == getattr(dataflow, name), name


SECRET = "s3cret-not-a-real-password"


@mac_only
def test_a_credential_in_ollama_url_is_never_printed(sandbox):
    """The installer requests the URL as written and prints it with the
    credential replaced, in its own steps and in `ayl init`'s (F-url-credentials)."""
    _, _, env = sandbox
    env["OLLAMA_URL"] = f"http://reader:{SECRET}@localhost:11434"
    out = dry_run(sandbox)
    assert SECRET not in out
    assert f"answering its /api/tags at {NOT_SHOWN}" in out
    result = real_run(sandbox, "--no-demo", OLLAMA_URL=f"http://reader:{SECRET}@localhost:11434")
    assert SECRET not in result.stdout + result.stderr


@pytest.mark.skipif(not have_package, reason="the package is not importable here")
def test_the_preflight_snippet_prints_no_credential_written_into_a_url(tmp_path):
    result = run_preflight("no-index", tmp_path, mode="local", LLM_BACKEND="ollama",
                           EMBED_BACKEND="ollama",
                           OLLAMA_URL=f"http://reader:{SECRET}@127.0.0.1:9",
                           LANGSMITH_TRACING_V2="true",
                           LANGSMITH_ENDPOINT=f"https://u:{SECRET}@smith.example.com")
    assert SECRET not in result.stdout + result.stderr
    assert f"OLLAMA_URL={NOT_SHOWN}" in result.stdout
    assert f"-> {NOT_SHOWN}" in result.stdout


# --- a credential planted in EVERY URL-valued setting at once (F2-installer-url) --------
# The class, not one line: each URL-valued setting the installer or the package
# reads carries the same secret, exported in one run and written into the .env in
# another, and no output of the installer's dry run (both modes), `ayl init
# --dry-run`, `ayl init --print-env-resolution` or `ayl doctor` may contain it.
USER = "uQ7zK9"
PLANTED = "Gx7Rk2TqVw9"
# Passwords that hold, unencoded, the characters that ended the authority
# before its @ was found (F7-authority-last-at), and whole values the
# redaction it replaced misread (F8-url-allowlist): a "://" inside a
# scheme-less value, a token in the query or the path, an encoded @ in the
# userinfo, IPv6 with userinfo, an empty value. None of them is a word, so a
# four-character slice of one cannot turn up in ordinary output by chance.
PASSWORDS = [PLANTED, "Gx7/Rk2TqVw9", "Gx7?Rk2TqVw9", "Gx7#Rk2TqVw9", "Gx7@Rk2TqVw9",
             "Gx7:Rk2:TqVw9", "G/x7?R#k2@T:qVw9"]
# Port 9: nothing answers there, so no run reaches an Ollama this machine may
# be running.
WHOLE_VALUES = [
    (f"{USER}:Zq8Lr2Vx@127.0.0.1:9/via/http://gw", ["Zq8Lr2Vx", USER]),
    (f"{USER}:Kp4v://Yz6w@127.0.0.1:9", ["Kp4v://Yz6w", USER]),
    ("http://127.0.0.1:9/?key=zqzqxvxv", ["zqzqxvxv"]),
    ("http://127.0.0.1:9/Pz8Xk2Nj/api", ["Pz8Xk2Nj"]),
    ("http://uQ7%40zK9:Mv5%40Rq3@127.0.0.1:9", ["Mv5%40Rq3", "uQ7%40zK9"]),
    (f"http://{USER}:Hn3Bv7Qs@[::1]:9", ["Hn3Bv7Qs", USER]),
    ("", []),
]
SECRETS = PASSWORDS      # kept for the name the tests below use


def url_settings(secret=PLANTED):
    return {
        "OLLAMA_URL": f"http://{USER}:{secret}@127.0.0.1:9",
        "OLLAMA_HOST": f"{USER}:{secret}@127.0.0.1:11434",
        "OPENROUTER_BASE_URL": f"https://{USER}:{secret}@openrouter.example/api/v1",
        "LANGCHAIN_ENDPOINT": f"https://{USER}:{secret}@smith.example",
        "LANGSMITH_ENDPOINT": f"https://{USER}:{secret}@smith.example",
    }


def planted_cases():
    """(id, settings, secrets): every password in every URL-valued setting,
    and every whole value in all of them at once."""
    cases = [(f"password-{i}", url_settings(p), [p, USER]) for i, p in enumerate(PASSWORDS)]
    cases += [(f"value-{i}", {name: value for name in url_settings()}, secrets)
              for i, (value, secrets) in enumerate(WHOLE_VALUES)]
    return cases


PLANTED_CASES = planted_cases()


URL_SETTINGS = url_settings()


def test_every_url_valued_setting_is_named_in_the_planted_set():
    """The planted set has to grow with the list the code reports, or a new
    endpoint name would go untested."""
    from ask_your_library import dataflow
    assert set(URL_SETTINGS) == set(dataflow.ENDPOINT_VARS)


def assert_no_planted(result, secrets=(PLANTED, USER)):
    """No run of four or more characters of any planted secret: every such
    run contains a four-character slice, so the slices are what is checked."""
    printed = result.stdout + result.stderr
    pieces = {secret[at:at + 4] for secret in secrets for at in range(len(secret) - 3)}
    leaked = sorted(piece for piece in pieces if piece in printed)
    assert not leaked, (leaked, printed[printed.find(leaked[0]) - 200:][:400] if leaked else "")
    return printed


@mac_only
@pytest.mark.parametrize("case", PLANTED_CASES, ids=[c[0] for c in PLANTED_CASES])
@pytest.mark.parametrize("where", ["exported", "dotenv"])
@pytest.mark.parametrize("mode", [(), ("--hosted",)])
def test_the_installer_dry_run_prints_no_planted_credential(sandbox, where, mode, case):
    root, _, env = sandbox
    _, settings, secrets = case
    if where == "exported":
        env.update(settings)
    else:
        (root / ".env").write_text("".join(f"{name}={value}\n"
                                           for name, value in settings.items()))
    result = subprocess.run([BASH, "scripts/install-mac.sh", "--dry-run", *mode], cwd=root,
                            env=env, capture_output=True, text=True)
    printed = assert_no_planted(result, secrets)
    if secrets:
        assert "not shown" in printed, "the run never reached a line that names a URL"
    resolution = subprocess.run([BASH, "scripts/install-mac.sh", "--print-env-resolution"],
                                cwd=root, env=env, capture_output=True, text=True)
    assert_no_planted(resolution, secrets)


@pytest.mark.skipif(not have_package, reason="the package is not importable here")
@pytest.mark.parametrize("case", PLANTED_CASES, ids=[c[0] for c in PLANTED_CASES])
@pytest.mark.parametrize("where", ["exported", "dotenv"])
@pytest.mark.parametrize("argv", [["init", "--dry-run", "--no-demo"],
                                  ["init", "--print-env-resolution"],
                                  ["init", "--no-demo", "--yes"],
                                  ["doctor"]])
def test_the_package_prints_no_planted_credential(tmp_path, where, argv, case):
    """`ayl init` and `ayl doctor` in a fresh interpreter, Ollama on a port
    nothing answers (the remedy text names the URL), a temp AYL_HOME."""
    from conftest import run_fresh
    work = tmp_path / "work"
    work.mkdir()
    _, planted, secrets = case
    planted = dict(planted)
    if where == "dotenv":
        (work / ".env").write_text("".join(f"{n}={v}\n" for n, v in planted.items()))
        planted = {}
    result = run_fresh("import sys\nfrom ask_your_library import ayl\n"
                       f"sys.exit(ayl.main({argv!r}))\n",
                       cwd=work, check=False, **planted)
    printed = assert_no_planted(result, secrets)
    assert "Traceback" not in printed, printed
    if secrets:
        assert "not shown" in printed, "no line named a URL: the check checked nothing"


# --- what `ayl init` refuses from configuration alone, the installer refuses first ------
# (F3-installer-backend-values.) Step 11 runs `ayl init`; a configuration it
# refuses must not have got through steps 3 to 10 first. Each case is given to
# both, as the same flags, exported variables and .env: the installer has to
# stop before invoking any tool or writing .env, and `ayl init` before writing
# anything under AYL_HOME.
SAME_INPUT = [
    # (id, --hosted?, exported, .env text)
    ("invalid-embed-in-dotenv-hosted", True, {}, "LLM_BACKEND=openrouter\nEMBED_BACKEND=ollma\n"),
    ("invalid-embed-exported", False, {"EMBED_BACKEND": "ollma"}, None),
    ("blank-embed-exported", False, {"EMBED_BACKEND": ""}, None),
    ("invalid-llm-exported", False, {"LLM_BACKEND": "ollma"}, None),
    ("local-exported-hosted-answers", False, {"LLM_BACKEND": "openrouter"}, None),
    ("local-exported-hosted-embeddings", False, {"EMBED_BACKEND": "openrouter"}, None),
    ("local-remote-ollama", False, {"OLLAMA_URL": "http://ollama.example.com:11434"}, None),
    ("local-tracing-v2", False, {"LANGSMITH_TRACING_V2": "true"}, None),
    ("local-tracing-v1", False, {"LANGCHAIN_HANDLER": "langchain"}, None),
    ("local-key-alone-over-dotenv", False, {"LANGCHAIN_API_KEY": "lsv2-not-a-real-key"},
     "LLM_BACKEND=ollama\nEMBED_BACKEND=ollama\n"),
    ("hosted-but-exported-local-with-tracing", True,
     {"LLM_BACKEND": "ollama", "LANGSMITH_TRACING_V2": "true"}, None),
    # $AYL_HOME/config.env, the third layer (F7-installer-config-env). Keys the
    # .env this script writes does not set, or a .env already in the clone that
    # does not set them: there, config.env is what both read.
    ("config-env-tracing", False, {}, None, "LANGSMITH_TRACING=true\n"),
    ("config-env-tracing-v1", False, {}, None, "LANGCHAIN_HANDLER=langchain\n"),
    ("config-env-remote-ollama-under-a-dotenv", False, {}, "LLM_BACKEND=ollama\nEMBED_BACKEND=ollama\n",
     "OLLAMA_URL=http://ollama.example.com:11434\n"),
    ("config-env-invalid-embed-under-a-dotenv", False, {}, "LLM_BACKEND=ollama\n",
     "EMBED_BACKEND=ollma\n"),
    ("config-env-own-ayl-home-line-ignored", False, {}, None,
     "AYL_HOME=/nowhere\nLANGSMITH_TRACING=true\n"),
    # Read as config.py reads it, or refused by both with one message
    # (F8-unreadable-config, F8-config-env-lines).
    ("config-env-unreadable", False, {}, None, "LLM_BACKEND=ollama\n"),
    ("config-env-interpolation", False, {}, None, "OLLAMA_URL=${SOMEWHERE}\n"),
    ("config-env-line-without-equals", False, {}, None, "LLM_BACKEND\n"),
    # The project .env (F9-installer-unreadable-env): the installer used to read
    # it with `cat ... 2>/dev/null || true` and judge the empty result.
    ("dotenv-unreadable", False, {}, "LLM_BACKEND=ollama\n"),
    ("dotenv-not-utf8", False, {}, "LLM_BACKEND=ollama\n"),
]


@mac_only
@pytest.mark.skipif(not have_package, reason="the package is not importable here")
@pytest.mark.parametrize("case", SAME_INPUT, ids=[c[0] for c in SAME_INPUT])
def test_what_ayl_init_refuses_the_installer_refuses_before_installing(sandbox, tmp_path,
                                                                     case):
    from conftest import run_fresh
    _, hosted, exported, dotenv, *config_env = case
    root, records, env = sandbox
    home = Path(env["HOME"]) / "AskYourLibrary"
    home.mkdir()
    if config_env:
        (home / "config.env").write_text(config_env[0])
        if case[0] == "config-env-unreadable":
            (home / "config.env").chmod(0)
    written = sorted(home.rglob("*"))
    if dotenv is not None:
        (root / ".env").write_text(dotenv)
        if case[0] == "dotenv-unreadable":
            (root / ".env").chmod(0)
        if case[0] == "dotenv-not-utf8":
            (root / ".env").write_bytes(b"LLM_BACKEND=oll\xffama\n")
    before = (root / ".env").read_bytes() if case[0] != "dotenv-unreadable" and \
        dotenv is not None else None
    installer = real_run(sandbox, *(["--hosted"] if hosted else []), **exported)
    assert installer.returncode == 2, installer.stdout + installer.stderr
    assert invoked(records) == [], "a tool ran before the refusal"
    if case[0] != "dotenv-unreadable":
        assert ((root / ".env").read_bytes() if (root / ".env").exists() else None) == before

    argv = ["init", "--no-demo", *(["--mode", "hosted"] if hosted else [])]
    init = run_fresh("import sys\nfrom ask_your_library import ayl\n"
                     f"sys.exit(ayl.main({argv!r}))\n",
                     cwd=root, check=False, AYL_HOME=str(home), **exported)
    if case[0] == "invalid-llm-exported":
        # config.py refuses it at import, before `ayl init` can parse a flag.
        assert init.returncode != 0 and "LLM_BACKEND must be" in init.stderr
    else:
        assert init.returncode == 2, init.stdout + init.stderr
    if case[0].startswith("config-env-") and case[0] != "config-env-own-ayl-home-line-ignored":
        assert "Traceback" not in init.stderr
    if case[0] == "config-env-unreadable":
        assert "config.env cannot be read" in init.stderr
        assert "config.env cannot be read" in installer.stderr
    if case[0].startswith("dotenv-"):
        kind = "PermissionError" if case[0] == "dotenv-unreadable" else "UnicodeDecodeError"
        line = (f".env cannot be read ({kind}): every command reads it at its start. Fix its "
                f"permissions or its encoding (UTF-8), or move it aside, and run again.")
        assert "Traceback" not in init.stderr
        assert line in init.stderr and line in installer.stderr
    if case[0] in ("config-env-interpolation", "config-env-line-without-equals"):
        rule = "Write config.env as plain NAME=value lines (every line with an =, no ${...})"
        assert rule in init.stderr and rule in installer.stderr
    assert sorted(home.rglob("*")) == written, "ayl init wrote before refusing"


@mac_only
@pytest.mark.skipif(not have_package, reason="the package is not importable here")
def test_yes_with_a_credential_in_a_url_is_refused_by_both_before_anything(sandbox, tmp_path):
    """--yes is --demo for step 11, and `ayl init` does not start a demo build
    while a URL-valued setting carries a credential (its error output can print
    it, #107): the installer refuses the same, before it installs anything."""
    from conftest import run_fresh
    root, records, env = sandbox
    url = "http://reader:s3cret-in-the-url@127.0.0.1:11434"
    installer = real_run(sandbox, "--yes", OLLAMA_URL=url)
    assert installer.returncode == 2, installer.stdout + installer.stderr
    assert "not built while a URL-valued" in installer.stderr
    assert invoked(records) == [] and not (root / ".env").exists()
    assert "s3cret-in-the-url" not in installer.stdout + installer.stderr
    init = run_fresh("import sys\nfrom ask_your_library import ayl\n"
                     "sys.exit(ayl.main(['init', '--demo', '--dry-run']))\n",
                     cwd=root, check=False, AYL_HOME=str(tmp_path / "home"), OLLAMA_URL=url)
    assert init.returncode == 2, init.stdout + init.stderr
    # Without --yes nothing asks for the demo: the run goes on.
    assert real_run(sandbox, OLLAMA_URL=url).returncode == 0


@mac_only
@pytest.mark.skipif(not have_package, reason="the package is not importable here")
@pytest.mark.parametrize("where", ["exported", "dotenv"])
def test_a_whitespace_only_llm_backend_is_the_default_for_both(sandbox, tmp_path, where):
    """config.py reads a blank or whitespace-only LLM_BACKEND as the default
    (`_env`); the installer refused it as "not a backend" (F7-blank-llm-backend)."""
    from conftest import run_fresh
    root, _, env = sandbox
    exported = {"LLM_BACKEND": "   "} if where == "exported" else {}
    if where == "dotenv":
        (root / ".env").write_text("LLM_BACKEND=   \nEMBED_BACKEND=ollama\n")
    installer = real_run(sandbox, "--no-demo", **exported)
    assert installer.returncode == 0, installer.stdout + installer.stderr
    assert "not a backend" not in installer.stderr
    init = run_fresh("import sys\nfrom ask_your_library import ayl\n"
                     "sys.exit(ayl.main(['init', '--dry-run', '--no-demo']))\n",
                     cwd=root, check=False, AYL_HOME=str(tmp_path / "ayl-home"), **exported)
    assert init.returncode == 0, init.stdout + init.stderr


@mac_only
def test_an_ayl_home_named_in_the_dotenv_decides_which_config_env_is_read(sandbox, tmp_path):
    """AYL_HOME may come from the .env, as config.py reads it; the guard used to
    look for config.env before it could read the .env's line."""
    root, records, _ = sandbox
    chosen = tmp_path / "chosen-home"
    chosen.mkdir()
    (chosen / "config.env").write_text("LANGSMITH_TRACING=true\n")
    (root / ".env").write_text(f"AYL_HOME={chosen}\nLLM_BACKEND=ollama\nEMBED_BACKEND=ollama\n")
    result = real_run(sandbox, "--no-demo")
    assert result.returncode == 2, result.stdout + result.stderr
    assert "command not found" not in result.stderr
    assert f"LANGSMITH_TRACING=true ({chosen}/config.env)" in result.stderr
    assert invoked(records) == []


@mac_only
def test_the_remedy_names_config_env_when_the_value_came_from_it(sandbox):
    """F8-remedy-source: "Edit .env" was the remedy for a value config.env set."""
    root, _, env = sandbox
    home = Path(env["HOME"]) / "AskYourLibrary"
    home.mkdir()
    (home / "config.env").write_text("LANGSMITH_TRACING=true\n")
    result = real_run(sandbox, "--no-demo")
    assert result.returncode == 2
    lines = error_lines(result.stderr)
    assert f"these come from {home}/config.env, under the .env: edit that file" in lines
    assert "(or move it aside and re-run) for: LANGSMITH_TRACING" in lines
    assert not any(line.startswith("value came from. Edit .env") for line in lines)



@mac_only
def test_yes_with_a_token_in_a_url_s_query_is_refused_before_anything(sandbox):
    """F8-query-token, F9-server-text-never: for the --yes demo refusal a URL
    counts unless it is plain with a known-safe path, as
    dataflow.carries_credential counts it — a query does, and so does any
    path but /, /v1 and /api/v1."""
    root, records, _ = sandbox
    for url in ("http://127.0.0.1:11434/?key=zqzqxvxvzqzqxv",
                "http://127.0.0.1:11434/vxvxpathvxvx"):
        result = real_run(sandbox, "--yes", OLLAMA_URL=url)
        assert result.returncode == 2, result.stdout + result.stderr
        assert "not built while a URL-valued" in result.stderr
        assert invoked(records) == []
        assert "zqzq" not in result.stdout + result.stderr
        assert "vxvx" not in result.stdout + result.stderr
    # A known-safe path does not count.
    safe = real_run(sandbox, "--yes", OLLAMA_URL="http://127.0.0.1:11434/v1")
    assert "not built while a URL-valued" not in safe.stderr


# --- the Python series uv is asked for (#158) --------------------------------
# Left to itself uv builds the environment on the first interpreter that meets
# requires-python, and on a Mac whose only Python was Homebrew's 3.15 that made
# step 9 a source build of tiktoken, pydantic-core, jiter and more: a Rust
# toolchain, crates.io, and a compiler error the reader did not cause. Step 6
# asks uv for a range instead, from the requires-python floor to PYTHON_CEILING,
# and the first test below holds that constant to what uv.lock and the web chat cover.
CEILING_LINE = re.compile(r"^PYTHON_CEILING=(\d+)\.(\d+)$", re.M)
# A wheel's compressed tag set: the last three fields of its file name.
WHEEL_TAGS = re.compile(r"-([^-/]+-[^-/]+-[^-/]+)\.whl$")
# The Macs the wheels are judged for: both architectures, on a macOS recent
# enough that a wheel's own minimum macOS never decides a Python series.
MAC_ARCHES = ("arm64", "x86_64")
MACOS = (26, 0)


def python_ceiling():
    """PYTHON_CEILING in the script, as (major, minor)."""
    match = CEILING_LINE.search(SCRIPT.read_text(encoding="utf-8"))
    assert match, "scripts/install-mac.sh has no PYTHON_CEILING=<major>.<minor> line"
    return int(match[1]), int(match[2])


def requires_python():
    """pyproject.toml's requires-python, which the script reads as the floor."""
    pyproject = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))
    return pyproject["project"]["requires-python"]


def python_floor():
    match = re.fullmatch(r">=(\d+)\.(\d+)(?:\.\d+)?", requires_python())
    assert match, f"requires-python is {requires_python()!r}, not the >=X.Y[.Z] the script reads"
    return int(match[1]), int(match[2])


def python_range():
    """The request steps 6 and 9 hand uv: from the floor, and below the series
    after the ceiling."""
    major, minor = python_ceiling()
    return f"{requires_python()},<{major}.{minor + 1}"


@cache
def locked_packages():
    return tomllib.loads((REPO / "uv.lock").read_text(encoding="utf-8"))["package"]


@cache
def mac_platforms(arch):
    """Every macOS platform tag pip accepts on an `arch` Mac running MACOS."""
    from packaging import tags                 # pytest's own dependency
    return frozenset(tags.mac_platforms(MACOS, arch))


@cache
def supported_tags(minor, arch):
    """Every tag pip accepts for CPython 3.<minor> on that Mac, built as pip
    builds its own list: the interpreter's ABI (the regular build, not the
    free-threaded 3.<minor>t), the stable ABI back to 3.2, no ABI, and the
    py3x / py3 / any tags. PyPy and GraalPy wheels match none of them."""
    from packaging import tags
    platforms = sorted(mac_platforms(arch))
    return (frozenset(tags.cpython_tags((3, minor), abis=[f"cp3{minor}"], platforms=platforms))
            | frozenset(tags.compatible_tags((3, minor), f"cp3{minor}", platforms)))


def installs_on(wheel_tags, minor, arch):
    """Whether a wheel with this tag set (`cp311-abi3-macosx_10_9_universal2`)
    installs on CPython 3.<minor> on an `arch` Mac."""
    from packaging import tags
    return not tags.parse_tag(wheel_tags).isdisjoint(supported_tags(minor, arch))


def published_for(wheel_tags, arch):
    """Whether a wheel with this tag set is built for an `arch` Mac at all, for
    whichever interpreter."""
    from packaging import tags
    return any(tag.platform in mac_platforms(arch) for tag in tags.parse_tag(wheel_tags))


def marker_points(minor):
    """The CPython 3.<minor> versions at which a resolution marker of uv.lock can
    change its answer: the series' first one (for the floor series, the
    requires-python floor), and each python_full_version a marker names inside
    the series with the patch release after it (for `<` and for `<=`)."""
    floor = tuple(int(part) for part in requires_python().removeprefix(">=").split("."))
    start = max((3, minor, 0), (floor + (0, 0))[:3])
    named = {(tuple(int(part) for part in version.split(".")) + (0, 0))[:3]
             for package in locked_packages() for marker in package.get("resolution-markers", [])
             for version in re.findall(r"python_full_version\s*[<>=!~]+\s*'(\d+(?:\.\d+)*)",
                                       marker)}
    return sorted({start} | {point for version in named
                             for point in (version, version[:2] + (version[2] + 1,))
                             if point[:2] == (3, minor) and point >= start})


def macos_wheel_gaps(minor):
    """The packages of uv.lock that `uv sync` would build from source on CPython
    3.<minor> on a Mac: each publishes a macOS wheel for some series but none
    that installs on this one, on an architecture it publishes for at all. A
    package with a pure-Python wheel needs no build; one with no macOS wheel
    (pywin32) is never installed on a Mac; one whose resolution markers leave
    this series out, at each of its marker_points on that architecture, is
    replaced by another version for it (numpy 2.4.6 is the one below 3.12)."""
    from packaging.markers import Marker      # pytest's own dependency
    environments = {arch: [{"python_version": f"3.{minor}",
                            "python_full_version": ".".join(map(str, point)),
                            "sys_platform": "darwin", "platform_system": "Darwin",
                            "platform_machine": arch, "os_name": "posix",
                            "implementation_name": "cpython",
                            "platform_python_implementation": "CPython"}
                           for point in marker_points(minor)]
                    for arch in MAC_ARCHES}
    gaps = []
    for package in locked_packages():
        markers = [Marker(marker) for marker in package.get("resolution-markers", [])]
        wheels = [WHEEL_TAGS.search(wheel["url"])[1] for wheel in package.get("wheels", [])]
        for arch in MAC_ARCHES:
            if (any(published_for(wheel, arch) for wheel in wheels)
                    and not any(installs_on(wheel, minor, arch) for wheel in wheels)
                    and (not markers or any(marker.evaluate(environment) for marker in markers
                                            for environment in environments[arch]))):
                gaps.append(f"{package['name']} {package['version']}")
                break
    return gaps


def test_the_wheel_reader_reads_the_tags_that_decide_a_series():
    """On strings, so a reader that quietly stopped matching cannot pass the
    test below by finding no wheels to miss."""
    assert installs_on("cp314-cp314-macosx_11_0_arm64", 14, "arm64")
    assert not installs_on("cp314-cp314t-macosx_11_0_arm64", 14, "arm64")    # free-threaded
    assert not installs_on("cp315-cp315-macosx_11_0_arm64", 14, "arm64")
    assert not installs_on("cp314-cp314-macosx_10_13_x86_64", 14, "arm64")
    assert installs_on("cp311-abi3-macosx_10_9_universal2", 15, "x86_64")
    assert not installs_on("cp311-abi3-macosx_10_9_universal2", 10, "arm64")
    assert installs_on("cp314-none-macosx_11_0_arm64", 14, "arm64")
    assert installs_on("py314-none-macosx_11_0_arm64", 14, "arm64")
    assert installs_on("py3-none-macosx_11_0_arm64", 15, "arm64")
    assert installs_on("py2.py3-none-any", 15, "x86_64")
    assert not installs_on("pp311-pypy311_pp73-macosx_11_0_arm64", 11, "arm64")
    assert published_for("pp311-pypy311_pp73-macosx_11_0_arm64", "arm64")
    assert not published_for("cp314-cp314-macosx_11_0_arm64", "x86_64")
    assert not published_for("cp314-cp314-manylinux_2_28_aarch64", "arm64")
    assert not published_for("py3-none-any", "arm64")


def test_the_ceiling_is_the_newest_python_series_the_whole_environment_runs_on():
    """Every series from the floor up to PYTHON_CEILING has a macOS wheel of
    every compiled package in uv.lock and runs the web chat, which step 9 always
    installs (`hints.UI_PYTHON`, held to the installed Chainlit by
    tests/test_ui.py); the series after it fails one of the two. The first half
    keeps step 9 off source builds and off a web chat that cannot start; the
    second is the reminder to raise the ceiling. With the 2026-12 lock the
    wheels reach 3.14 and the web chat 3.13."""
    from ask_your_library.hints import UI_PYTHON
    floor_major, floor_minor = python_floor()
    major, minor = python_ceiling()
    assert floor_major == major == 3
    assert floor_minor <= minor, (
        f"requires-python {requires_python()} is above PYTHON_CEILING={major}.{minor} in "
        "scripts/install-mac.sh, so the installer refuses every run")
    for series in range(floor_minor, minor + 1):
        gaps = macos_wheel_gaps(series)
        assert not gaps, (
            f"uv.lock has no macOS wheel for Python 3.{series} of {', '.join(gaps)}, and the "
            f"installer asks uv for {python_range()}, which takes 3.{series} in: step 9 would "
            "build them from source. The range has to leave that series out: change "
            "PYTHON_CEILING in scripts/install-mac.sh, or requires-python.")
    assert (major, minor) <= UI_PYTHON[1], (
        f"the web chat runs on Python up to {UI_PYTHON[1]}, and the installer, which always "
        f"installs it, takes 3.{minor}: lower PYTHON_CEILING in scripts/install-mac.sh")
    assert (major, minor) == UI_PYTHON[1] or macos_wheel_gaps(minor + 1), (
        f"the web chat runs on Python 3.{minor + 1} and uv.lock has a macOS wheel for it of every "
        f"compiled package: set PYTHON_CEILING=3.{minor + 1} in scripts/install-mac.sh, and with it the 3.{minor} "
        f"that README.md states (the install-mac.sh paragraph of \"From a clone\"), the 3.{minor} "
        "of docs/quick-start.md (the requirements, the note under the clone's `uv sync`, and "
        "the install-mac.sh paragraph), the `--python` of the web chat's commands in both, and "
        "the python-version of the test-ui job in ci.yml.")


def test_the_series_the_docs_and_ci_call_newest_is_the_newest_with_wheels():
    """The wheels reach further than PYTHON_CEILING, which also follows the web
    chat, so the places that state the wheels' own newest series are held to
    uv.lock here."""
    floor = python_floor()[1]
    newest = next(minor for minor in range(floor, floor + 20) if macos_wheel_gaps(minor + 1))
    quick_start = (REPO / "docs" / "quick-start.md").read_text(encoding="utf-8")
    workflow = (REPO / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    job = re.search(r"^  install-script:\n(.*?)(?=^  [\w-]+:|\Z)", workflow, re.M | re.S)
    stated = {
        "docs/quick-start.md, the requirements":
            re.search(r"to\s+3\.(\d+),\s+the\s+newest\s+series\s+its\s+wheels\s+cover", quick_start),
        "docs/quick-start.md, the note under the clone's `uv sync`":
            re.search(r"newer\s+than\s+3\.(\d+)\s+\(Homebrew", quick_start),
        "the python-version of the install-script job in .github/workflows/ci.yml":
            re.search(r'python-version: "3\.(\d+)"', job[1] if job else "")}
    wrong = [place for place, match in stated.items() if not match or int(match[1]) != newest]
    assert not wrong, (
        f"3.{newest} is the newest Python series uv.lock has a macOS wheel for of every compiled "
        f"package; stated otherwise, or no longer found, in: {'; '.join(wrong)}")


# uv as far as steps 6 and 9 need it, over a list of interpreters kept in a
# file: `python find` answers whether one meets the request, `python install`
# adds the series it names, and `sync` takes the newest that meets both
# requires-python and the request (--python, else UV_PYTHON), writes its version
# down, and fails as the source build would on a series past the locked wheels
# (PYTHON_CEILING, which the test above holds to uv.lock). Every call is
# recorded as the recorder records it, and every other one answers 0. Newest
# first is the worst case: real uv takes an interpreter it manages before one on
# PATH, so a managed 3.12 beside Homebrew's 3.15 would have been picked anyway.
UV_WITH_PYTHONS = """\
#!{python}
import json, os, re, sys
from pathlib import Path
from packaging.specifiers import SpecifierSet
args = sys.argv[1:]
with open({log!r}, "a") as log:
    log.write(" ".join(args) + "\\n")
state = Path({state!r})
pythons = json.loads(state.read_text())
def version(text):
    return tuple(int(part) for part in text.split("."))
def meeting(request):
    spec = SpecifierSet(request if request[0] in "<>=!~" else "==" + request + ".*")
    return sorted((found for found in pythons if spec.contains(found)), key=version)
if args[:2] == ["python", "find"]:
    sys.exit(0 if meeting(args[2]) else 2)
if args[:2] == ["python", "install"]:
    state.write_text(json.dumps(pythons + [args[2] + ".0"]))
    sys.exit(0)
if args[:1] == ["sync"]:
    floor = re.search(r'^requires-python = "(.+)"', Path("pyproject.toml").read_text(), re.M)[1]
    if "--python" in args:
        request = args[args.index("--python") + 1]
    else:
        request = os.environ.get("UV_PYTHON", floor)
    chosen = [found for found in meeting(request) if found in meeting(floor)]
    if not chosen:
        sys.exit(2)
    Path({venv!r}).write_text(chosen[-1])
    if version(chosen[-1])[:2] > {wheels!r}:
        print("error: Failed to build `tiktoken`: no wheel for this Python", file=sys.stderr)
        sys.exit(1)
sys.exit(0)
"""


def uv_with_pythons(sandbox, tmp_path, *pythons, wheels=None):
    """Put that uv in place of the recorder, finding `pythons`, with wheels up
    to the series `wheels` names (PYTHON_CEILING unless given). Returns the file
    `uv sync` writes the version of the environment's interpreter to."""
    _, records, env = sandbox
    state = tmp_path / "uv-pythons.json"
    state.write_text(json.dumps(list(pythons)))
    venv = tmp_path / "uv-venv-python"
    stub = Path(env["PATH"].split(os.pathsep)[0]) / "uv"
    stub.write_text(UV_WITH_PYTHONS.format(python=sys.executable, log=str(records / "uv"),
                                           state=str(state), venv=str(venv),
                                           wheels=wheels or python_ceiling()))
    stub.chmod(0o755)
    return venv


def uv_calls(records):
    return (records / "uv").read_text().splitlines()


@mac_only
def test_the_dry_run_names_the_python_series_it_asks_uv_for(sandbox):
    """What #158 asked of the plan: the series the environment will be built on,
    and the command that holds uv to it, where a reader can see them."""
    major, minor = python_ceiling()
    wanted = python_range()
    lines = printed_lines(dry_run(sandbox))
    assert (f"the locked environment runs on Python up to {major}.{minor}: the range for uv is {wanted}"
            in lines)
    assert f"would check: uv python find '{wanted}'" in lines
    assert f"would run 'uv python install {major}.{minor}' when no interpreter answers that" in lines
    assert f"would run: uv sync --locked --extra ui --python '{wanted}'" in lines


def shell_words(line):
    """A printed command split as a shell splits it: `<` and `>` outside quotes
    end a word, so an unquoted range reads back as redirections, not as one
    argument (`shlex.split` keeps them inside the word)."""
    lexer = shlex.shlex(line, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    return list(lexer)


@mac_only
def test_a_printed_range_reads_back_as_the_command_that_runs(sandbox, tmp_path):
    """`--python >=3.11.5,<3.14` pasted from the plan into a shell is two
    redirections: a file called `=3.11.5,`, and a read from `3.14`. The range is
    quoted where the plan names the command, where the step runs it and where
    its failure is reported, and each line reads back as the arguments uv is
    given. A command with nothing to quote prints as it always did."""
    embed_model, _ = config_models()
    sync = ["uv", "sync", "--locked", "--extra", "ui", "--python", python_range()]
    find = ["uv", "python", "find", python_range()]
    lines = printed_lines(dry_run(sandbox))
    assert shell_words(next(line.removeprefix("would run: ") for line in lines
                            if line.startswith("would run: uv sync"))) == sync
    assert shell_words(next(line.removeprefix("would check: ") for line in lines
                            if line.startswith("would check: "))) == find
    # A uv whose `sync` fails on every interpreter, so the run reaches both lines.
    uv_with_pythons(sandbox, tmp_path, "3.13.0", wheels=(3, 0))
    result = real_run(sandbox, "--no-demo")
    assert result.returncode == 1, result.stdout + result.stderr
    lines = printed_lines(result.stdout)
    assert shell_words(next(line.removeprefix("running: ") for line in lines
                            if line.startswith("running: uv sync"))) == sync
    failed = [line.removesuffix(" failed with status 1.") for line in error_lines(result.stderr)
              if line.startswith("uv sync") and line.endswith(" failed with status 1.")]
    assert [shell_words(line) for line in failed] == [sync]
    assert f"running: ollama pull {embed_model}" in lines


@mac_only
def test_a_mac_whose_only_python_is_newer_than_the_wheels_gets_the_ceiling(sandbox, tmp_path):
    """The machine of #158: one interpreter, of a series the locked wheels do not
    cover. The floor alone found it, so nothing was installed and step 9 built
    on it; the range does not find it, so the ceiling series is installed and
    the environment is built on that."""
    _, records, _ = sandbox
    major, minor = python_ceiling()
    venv = uv_with_pythons(sandbox, tmp_path, f"{major}.{minor + 1}.0")
    result = real_run(sandbox, "--no-demo")
    assert result.returncode == 0, result.stdout + result.stderr
    calls = uv_calls(records)
    assert f"python find {python_range()}" in calls
    assert f"python install {major}.{minor}" in calls
    assert f"sync --locked --extra ui --python {python_range()}" in calls
    assert venv.read_text() == f"{major}.{minor}.0"


@mac_only
def test_an_interpreter_uv_already_has_in_range_is_used_and_nothing_is_installed(sandbox,
                                                                                 tmp_path):
    """A machine where uv already has an interpreter in the range downloads
    nothing, and its environment is built on that interpreter, not on the newer
    one beside it."""
    _, records, _ = sandbox
    floor_major, floor_minor = python_floor()
    major, minor = python_ceiling()
    in_range = f"{floor_major}.{floor_minor}.9"
    venv = uv_with_pythons(sandbox, tmp_path, in_range, f"{major}.{minor + 1}.0")
    result = real_run(sandbox, "--no-demo")
    assert result.returncode == 0, result.stdout + result.stderr
    assert (f"an interpreter in {python_range()} is already available to uv"
            in printed_lines(result.stdout))
    assert [call for call in uv_calls(records) if call.startswith("python install")] == []
    assert venv.read_text() == in_range


@mac_only
def test_an_exported_uv_python_still_decides(sandbox, tmp_path):
    """UV_PYTHON is the reader's own choice, and the `uv run`s after step 9
    honour it whatever step 9 passed, so overriding it there alone would build
    the environment twice. Step 9 passes no range, step 6 neither looks for nor
    installs an interpreter in it, which nothing would use, and the plan says
    so by name, without printing the value."""
    _, records, _ = sandbox
    floor_major, floor_minor = python_floor()
    major, minor = python_ceiling()
    chosen = f"{floor_major}.{floor_minor}"
    venv = uv_with_pythons(sandbox, tmp_path, f"{chosen}.9", f"{major}.{minor + 1}.0")
    plan = real_run(sandbox, "--dry-run", "--no-demo", UV_PYTHON=chosen)
    assert plan.returncode == 0, plan.stderr
    lines = printed_lines(plan.stdout)
    assert "UV_PYTHON is exported, so uv uses the interpreter it names: this step checks" in lines
    assert "does not run the web chat, and one the locked wheels do not cover builds the" in lines
    assert "would run: uv sync --locked --extra ui" in lines
    assert not [line for line in lines if line.startswith(("would check:", "would run 'uv python"))]
    assert invoked(records) == []
    result = real_run(sandbox, "--no-demo", UV_PYTHON=chosen)
    assert result.returncode == 0, result.stdout + result.stderr
    calls = uv_calls(records)
    assert "sync --locked --extra ui" in calls
    assert not [call for call in calls if call.startswith(("python find", "python install"))]
    assert venv.read_text() == f"{chosen}.9"


@mac_only
def test_a_floor_above_the_ceiling_stops_before_uv_is_asked(sandbox):
    """requires-python raised past PYTHON_CEILING leaves no interpreter to ask
    for. The script names the line that is out of date, in the plan and in a
    real run, instead of an empty range from uv at step 9, and asks uv nothing."""
    root, records, _ = sandbox
    major, minor = python_ceiling()
    raised = f">={major}.{minor + 1}"
    pyproject = root / "pyproject.toml"
    pyproject.write_text(re.sub(r'^requires-python = ".*"$', f'requires-python = "{raised}"',
                                pyproject.read_text(encoding="utf-8"), flags=re.M),
                         encoding="utf-8")
    for flags in (("--dry-run",), ()):
        result = real_run(sandbox, "--no-demo", *flags)
        assert result.returncode == 1, result.stdout + result.stderr
        assert (f"requires-python {raised} is above PYTHON_CEILING={major}.{minor} in this "
                "script, the") in error_lines(result.stderr)
        assert "[7/12] Ollama" not in result.stdout
        assert invoked(records) == []
