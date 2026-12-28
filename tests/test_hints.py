"""`hints`: how a printed command looks on each install, decided at call time."""
import re

import pytest

from ask_your_library import hints, paths, preflight
from ask_your_library.i18n import t
from ask_your_library.index_meta import rebuild_hint
from conftest import REPO


def test_a_clone_types_uv_run_and_a_tool_install_does_not(monkeypatch):
    monkeypatch.setattr(paths, "REPO_ROOT", "/some/clone")
    assert hints.command("ayl add") == "uv run ayl add"
    monkeypatch.setattr(paths, "REPO_ROOT", "")
    assert hints.command("ayl add") == "ayl add"
    assert hints.script("scripts/x.py").endswith("from a clone of the repository")


def test_sentences_built_elsewhere_follow_the_install_at_call_time(monkeypatch):
    """The translated installer remedy and the rebuild hints used to be built
    at import, so a test (or anything else) that changed the install after it
    could not reach them."""
    monkeypatch.setattr(paths, "REPO_ROOT", "")
    assert "install-mac.sh" not in t("pf_no_embed_model", model="m")
    assert "`ayl init` pulls the models" in t("pf_no_embed_model", model="m")
    assert "uv run" not in rebuild_hint("transcripts_ollama")
    assert "from a clone of the repository" in rebuild_hint("cards_ollama")
    monkeypatch.setattr(paths, "REPO_ROOT", "/some/clone")
    assert "bash scripts/install-mac.sh" in preflight.no_ollama_action("darwin")
    assert "re-run `uv run ayl init`" in preflight.no_ollama_action("linux")
    assert "uv run ayl add" in rebuild_hint("transcripts_ollama")


def test_the_configuration_page_is_the_installed_release_s(monkeypatch):
    assert hints.config_docs("0.5.0").endswith("/blob/v0.5.0/docs/configuration.md")
    assert hints.config_docs("unknown").endswith("/blob/main/docs/configuration.md")


@pytest.mark.parametrize("page", ["README.md", "docs/quick-start.md"])
def test_every_documented_web_chat_command_names_the_newest_python_it_runs_on(page):
    """The lines a reader copies agree with the ones `ui_extra` prints: without
    `--python`, uv may pick a Python `ayl ui` then refuses."""
    text = (REPO / page).read_text(encoding="utf-8")
    commands = re.findall(r"uv (?:run|tool install) [^`\n]*(?:--extra ui ayl ui|\[ui\] @ git\+)", text)
    assert len(commands) >= 2, f"{page} no longer shows both ways to get the web chat"
    python = f"--python {hints.newest_ui_python()} "
    assert [line for line in commands if python not in line] == [], (
        f"{page}: name `{python.strip()}` (hints.UI_PYTHON) in these commands")
