"""Every CLI command survives piped output in the ANSI code page.

`omni run --wait` > file crashed on the first 💬 line (cp950 cannot encode it)
while the run kept going in the daemon; the guard now sits on the app callback
so no command has to remember it."""

import io
import sys

from omniapi_mcp import cli


def test_the_console_guard_runs_before_every_command():
    assert cli.app.registered_callback is not None
    assert cli.app.registered_callback.callback is cli._every_command


def test_piped_cp950_output_replaces_instead_of_crashing(monkeypatch):
    raw = io.BytesIO()
    out = io.TextIOWrapper(raw, encoding="cp950", newline="\n")
    monkeypatch.setattr(sys, "stdout", out)
    monkeypatch.setattr(sys, "stderr", io.TextIOWrapper(io.BytesIO(), encoding="cp950"))
    cli._every_command()
    print("  💬 OK。")
    out.flush()
    assert raw.getvalue().decode("cp950") == "  ? OK。\n"
