"""Headless check of the Windows mode of light/maude.py. Run: python tests/win_tui_smoke.py
Needs textual. On Windows it takes the real import path; on Linux it forces Windows mode
after import (so it can run anywhere). Uses a fake USERPROFILE with a fake share. No window opens."""
import asyncio
import time
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


async def wait_until(pilot, cond, timeout=5.0):
    """Poll cond() until it is truthy or the timeout expires (slow CI runners); returns the final bool."""
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while True:
        try:
            if cond():
                return True
        except Exception:
            pass  # widget not mounted yet etc.: keep waiting
        if loop.time() >= end:
            break
        await pilot.pause(0.05)
    try:
        return bool(cond())
    except Exception:
        return False


async def wait_query(pilot, screen_getter, selector, timeout=5.0):
    """Wait until selector exists on screen_getter() (a screen or the app) and return the widget.
    On timeout the plain query_one raises the real NoMatches."""
    await wait_until(pilot, lambda: len(screen_getter().query(selector)) > 0, timeout)
    return screen_getter().query_one(selector)


async def wait_ui_ready(pilot, screen, timeout=15.0):
    """Wait until CredsEntryScreen._init_ui has run (it sets the checkbox, the mode and the status after a refresh);
    asserting initial state before that races on slow CI runners."""
    ok = await wait_until(pilot, lambda: screen._ui_ready, timeout)
    assert ok and screen._ui_ready, "Settings screen never finished _init_ui"


async def wait_table(pilot, rows=1, timeout=5.0):
    """Wait for #projects-table on the app screen to have at least `rows` rows; returns it."""
    app = pilot.app
    table = await wait_query(pilot, lambda: app, "#projects-table", timeout)
    await wait_until(pilot, lambda: table.row_count >= rows, timeout)
    return table


async def press_platform(pilot, scr, platform):
    """Show a platform of the Keys/Auth tab: press the tab, then pick it in the selector."""
    (await wait_query(pilot, lambda: scr, "#btn-creds-mode-keys")).press(); await pilot.pause()
    await wait_until(pilot, lambda: scr.query_one("#creds-pane-keys").display)
    scr.query_one("#creds-platform").value = platform
    await wait_until(pilot, lambda: scr.mode == platform and scr.query_one("#creds-pane-" + platform).display)


for _k in [k for k in os.environ if k.startswith(("ANTHROPIC_", "CLAUDE_CODE_", "AWS_", "AZURE_", "OPENAI_", "XAI_", "OPENROUTER_",
                                                 "FIREWORKS_", "PERPLEXITY_"))]:
    del os.environ[_k]   # a developer's own keys must not leak into the checks

LIGHT = Path(os.environ.get("MAUDE_LIGHT_DIR") or Path(__file__).resolve().parent.parent / "light")  # the override lets a review run the picks checks against an older copy
sys.path.insert(0, str(LIGHT))
d = tempfile.mkdtemp()
try:
    home, share = Path(d) / "home", Path(d) / "share"
    proj = share / "Projects" / "demo"
    proj.mkdir(parents=True)
    home.mkdir()
    os.environ.update(USERPROFILE=str(home), HOME=str(home), LOCALAPPDATA=str(Path(d) / "lad"),
                      MAUDE_MODELS_REFRESH="0")  # the TUI starts a daily model-list download otherwise
    import maude_exe as mx
    mx.fstab_share = lambda: None            # no wsl.exe call
    mx.read_share = lambda: None             # no real registry
    mx.store_share = lambda s: None
    mx.share_root = lambda *a, **k: str(share)
    out1, out2, gone = Path(d) / "out" / "alpha", Path(d) / "out2" / "demo", Path(d) / "gone"
    out1.mkdir(parents=True); out2.mkdir(parents=True)  # out2 has the same basename as the share project
    (out1 / "f.txt").write_text("x")
    os.utime(out1, (1, 1)); os.utime(out1 / "f.txt", (5000, 5000))  # newest content decides
    os.utime(out2, (9000, 9000))
    os.utime(share / "Projects" / "demo", (99999, 99999))
    reg = [str(gone), str(out1), str(out2), str(out1) + os.sep, str(share / "Projects" / "demo") + os.sep, str(share / "Projects" / "demo" / "sub")]  # fake registry: one folder is missing
    mx.read_projects = lambda: list(reg)
    mx.remove_project = lambda f: reg.remove(f)
    mx.lxss_names = lambda: ["Ubuntu", "maude"]  # fake WSL registry: the Maude distro is installed
    import maude
    import builtins  # a console prompt (agent update question, failed-run pause) must never wait on a terminal; checks that count prompts replace this
    builtins.input = lambda q="": print(q, end="") or "n"
    _oau = maude.offer_agent_update  # its ask=input default is bound at import: give it the same stub unless a check passes its own
    maude.offer_agent_update = lambda *a, **k: _oau(*a, **{"ask": builtins.input, **k})
    _ud = maude.usage_defaults  # the older checks run with Home and Work separate; the real default is off (see check_split_off)
    maude.usage_defaults = lambda: {**_ud(), "split": True}
    assert maude.HAS_SANDBOX is True
    if os.name != "nt":                      # Linux: force Windows mode for the checks below
        maude.IS_WIN, maude.mx = True, mx
        maude.NATIVE = True
        maude.PROJECTS_DIR = share / "Projects"
    assert maude.IS_WIN and Path(maude.PROJECTS_DIR).name == "Projects", maude.PROJECTS_DIR
    _ss = maude.save_settings  # one source of ticks for the older checks: the shared file follows settings.json
    def _ss_usage(st, _ss=_ss):
        ok = _ss(st)
        if isinstance(st.get("usage"), dict):
            maude.write_usage_share(st["usage"])
        else:
            (share / ".maude" / "usage.json").unlink(missing_ok=True)
        return ok
    maude.save_settings = _ss_usage
    MARK = {"workhome_notice": 1, "projects_migrated": 1}  # the one-time notice and the migration have their own check below
    maude.save_settings(dict(MARK))
    OP = lambda *a, **k: maude.open_project(*a, **{"tag": "work" if k.get("tool") in ("Kiro CLI", "GitHub Copilot CLI") else "home", "provider": "login", **k})  # a tagged project, own login
    proj = Path(maude.PROJECTS_DIR) / "demo"  # realpath()ed on Windows (8.3 temp names)

    async def check():
        async with maude.MaudeApp().run_test(size=(140, 40)) as pilot:
            app = pilot.app
            await pilot.pause()
            table = await wait_table(pilot, 4)
            assert [str(table.columns[c].label) for c in list(table.columns)] == ["  Project", "Last modified", "Features"]
            cells = [[str(c) for c in table.get_row_at(i)] for i in range(table.row_count)]
            # outside first (newest content first), then share; missing folder hidden; same names get a parent
            assert [c[0].strip() for c in cells][:2] == ["demo (out2)", "alpha"] and cells[3][0].strip() == "demo (Projects)", cells
            assert set(cells[2][0].strip()) == {"─"} and list(table.rows)[2].value == "__sep__", cells
            assert [c[2] for c in cells] == ["No Sandbox, Untagged"] * 2 + [cells[2][2], "Untagged"], cells  # the tag is a feature
            table.move_cursor(row=1); await pilot.pause()
            await wait_until(pilot, lambda: table.cursor_row == 1)
            await pilot.press("down"); await pilot.pause()
            await wait_until(pilot, lambda: table.cursor_row == 3)
            assert table.cursor_row == 3, table.cursor_row   # skips the rule: first share project
            await pilot.press("up"); await pilot.pause()
            await wait_until(pilot, lambda: table.cursor_row == 1)
            assert table.cursor_row == 1, table.cursor_row   # last outside project
            from textual.coordinate import Coordinate
            table.cursor_coordinate = Coordinate(2, 0)       # cursor forced onto the rule (message not yet handled)
            assert app._selected_project() is None
            app.action_delete_selected(); await pilot.pause()
            assert len(app.screen_stack) == 1, "delete on the rule must open nothing"
            await pilot.pause()
            await wait_until(pilot, lambda: table.cursor_row != 2)
            assert table.cursor_row != 2, table.cursor_row
            logo = app.query_one("#logo")
            await wait_until(pilot, lambda: logo.size.height >= 6)
            assert logo.size.height >= 6, logo.size
            from textual.geometry import Region
            shown = "".join(s.text for s in logo.render_lines(Region(0, 0, logo.size.width, logo.size.height))[5]) if hasattr(logo, "render_lines") else ""
            assert maude.WIN_CAPTION in shown, shown
            table.move_cursor(row=0)
            app.action_delete_selected(); await pilot.pause()
            from textual.widgets import Label
            sub = await wait_query(pilot, lambda: app.screen, "#confirm-sub")
            assert "folder is not deleted" in str(sub.render())
            (await wait_query(pilot, lambda: app.screen, "#btn-yes")).press(); await pilot.pause()
            await wait_until(pilot, lambda: str(out2) not in reg)
            assert str(out2) not in reg and str(out1) in reg and out2.is_dir(), reg  # registry entry only
            # notify() is delivered as a message: wait for it on slow runners
            await wait_until(pilot, lambda: any(str(out2) in n.message and "manually" in n.message for n in app._notifications))
            assert any(str(out2) in n.message and "manually" in n.message for n in app._notifications), list(app._notifications)
            await wait_until(pilot, lambda: table.row_count == 3)
            assert table.row_count == 3
            table.move_cursor(row=2)  # share project: still soft-deleted
            assert maude.IS_WIN and not maude.ConfirmDeleteScreen("x").outside
            assert maude.current_platform() == "windows"
            hidden = maude.hidden_widgets()  # from the FEATURES map: everything off on Windows for now
            assert set(hidden) == {"#btn-web", "#autostart", "#perplexity"}, hidden  # Settings, Update Maude, To Github, Setup Git(hub) are on
            for i in hidden:
                assert not app.query_one(i).display, i
            for i in ("#btn-open", "#btn-new", "#btn-cli", "#btn-creds", "#btn-update", "#btn-github", "#btn-togithub", "#fresh-context"):
                assert app.query_one(i).display, i
            # Pickers: column order Agent | Provider | Model, no Thinking. Untagged project: the union of what Home and
            # Work allow (Home ticks Claude Code, Codex, Grok, OpenCode, Crush; Work ticks Claude Code, Codex, Kiro, Copilot).
            from textual.widgets import RadioButton
            rb = lambda sel, n: app.query_one(sel).query(RadioButton)[n]
            labels = lambda sel: [str(b.label) for b in app.query_one(sel).query(RadioButton) if b.display]
            back = lambda l: next((a for a in maude.AGENTS if maude.agent_display(a) == l), l)  # shown label -> internal name
            get_on = lambda: {sel: [back(str(b.label)) for b in app.query_one(sel).query(RadioButton) if b.value]
                              for sel in ("#agent-select", "#model-select")}
            cols = [app.query_one(i).region.x for i in ("#agent-col", "#provider-col", "#model-col")]
            assert cols == sorted(cols) and len(set(cols)) == 3, cols            # Agent | Provider | Model, left to right
            assert [str(app.query_one(i).render()) for i in ("#agent-label", "#provider-label", "#model-label")] == ["Agent", "Provider", "Model"]
            assert len(app.query("#effort-select")) == 0 and len(app.query("#effort-col")) == 0, "no Thinking column"
            AG = ["Antigravity", "Claude Code", "Codex", "Crush", "GitHub Copilot CLI", "Grok CLI", "Kiro CLI", "OpenCode", "Perplexity CLI"]
            assert AG == list(maude.AGENTS)
            SHOWN = ["Antigravity", "Claude Code", "Codex", "Crush", "GH Copilot", "Grok", "Kiro CLI", "OpenCode", "Perplexity"]
            assert labels("#agent-select") == SHOWN == [maude.agent_display(a) for a in AG], labels("#agent-select")
            assert [l for l, _ in maude.agent_models("Perplexity CLI")] == ["auto", "sonar", "sonar pro", "reasoning", "deep res"]
            assert maude.AGENT_PROVIDERS["Perplexity CLI"] == ("perplexity",)
            dis = lambda:[back(str(b.label)) for b in app.query_one("#agent-select").query(RadioButton) if b.disabled]
            assert dis() == ["Antigravity"], dis()                # Antigravity is ticked for neither Home nor Work by default (greyed); the union allows every other agent
            assert get_on() == {"#agent-select": ["Claude Code"], "#model-select": ["opus"]}, get_on()
            assert maude.PROVIDER_IDS == tuple(maude.PROVIDER_LABELS) == ("anthropic", "bedrock", "kiro", "foundry", "fireworks", "google", "openai", "openrouter", "perplexity", "xai", "custom", "login")
            assert [str(b.label) for b in app.query_one("#provider-select").query(RadioButton)] == \
                ["Anthropic", "Bedrock", "AWS Kiro", "Foundry", "Fireworks", "Google", "OpenAI", "OpenRouter", "Perplexity", "xAI", "Custom", "Own login"]
            plabels = lambda: labels("#provider-select")
            pon = lambda: [str(b.label) for b in app.query_one("#provider-select").query(RadioButton) if b.value]
            pdis = lambda: [str(b.label) for b in app.query_one("#provider-select").query(RadioButton) if b.display and b.disabled]
            assert plabels() == ["Anthropic", "Bedrock", "AWS Kiro", "Foundry", "Custom"] and pon() == ["Foundry"], (plabels(), pon())
            assert pdis() == ["Custom"], pdis()   # Claude Code is ticked for Work too, so Bedrock/Foundry are allowed; Custom needs an Anthropic type endpoint
            assert labels("#model-select") == ["auto", "fable", "opus", "sonnet", "haiku"], labels("#model-select")
            await pilot.click(rb("#agent-select", 6)); await pilot.pause()    # Kiro: only its own login
            await wait_until(pilot, lambda: app._tool == "Kiro CLI" and plabels() == ["Own login"])
            assert plabels() == ["Own login"] and pon() == ["Own login"] and app._provider == "login", (plabels(), pon())
            assert labels("#model-select") == ["auto", "fable", "opus", "sonnet", "haiku", "6.2 astra", "grok 4.7"], labels("#model-select")
            await pilot.click(rb("#model-select", 2)); await pilot.pause()    # Kiro: opus
            await wait_until(pilot, lambda: app._model == "claude-opus-5.5")
            assert maude.read_agent_models().get("Kiro CLI") == "claude-opus-5.5" and not maude.MODEL_FILE.exists(), get_on()
            await pilot.click(rb("#agent-select", 4)); await pilot.pause()    # GitHub Copilot CLI: its own list
            await wait_until(pilot, lambda: app._tool == "GitHub Copilot CLI" and labels("#model-select")[-1] == "5.6 sol")
            assert labels("#model-select") == ["auto", "fable", "opus", "sonnet", "haiku", "6.2 sol", "6.2 astra", "6.1 terra", "5.6 sol"], labels("#model-select")
            assert get_on() == {"#agent-select": ["GitHub Copilot CLI"], "#model-select": ["opus"]} and app._model == "claude-opus-5.5", get_on()
            await pilot.click(rb("#model-select", 5)); await pilot.pause()    # 6.2 sol
            await wait_until(pilot, lambda: app._model == "gpt-6.2-sol")
            assert maude.read_agent_models().get("GitHub Copilot CLI") == "gpt-6.2-sol" and maude.read_tool() == "GitHub Copilot CLI"
            await pilot.click(rb("#agent-select", 6)); await pilot.pause()    # back to Kiro CLI: remembers opus (gpt-6.2-sol is not in its list)
            await wait_until(pilot, lambda: app._tool == "Kiro CLI" and app._model == "claude-opus-5.5")
            await pilot.click(rb("#agent-select", 3)); await pilot.pause()    # Crush: no own login; the first allowed provider
            await wait_until(pilot, lambda: app._tool == "Crush")
            assert plabels() == ["Anthropic", "Fireworks", "Google", "OpenAI", "OpenRouter", "xAI", "Custom"] and pon() == ["Anthropic"], (plabels(), pon())
            await pilot.click(rb("#provider-select", 9)); await pilot.pause()  # xAI
            await wait_until(pilot, lambda: app._provider == "xai")
            assert pon() == ["xAI"], pon()
            await pilot.click(rb("#agent-select", 1)); await pilot.pause()    # Claude Code again: xAI is not its provider, so the first one
            await wait_until(pilot, lambda: app._tool == "Claude Code" and app._provider == "anthropic")
            assert pon() == ["Anthropic"] and get_on()["#agent-select"] == ["Claude Code"], (pon(), get_on())
            # PowerShell button (Windows): suspends, runs powershell.exe -NoLogo in the selected
            # project's folder (else home) and comes back to the TUI; it must NOT exit the app.
            import contextlib
            assert str(app.query_one("#btn-cli").label) == "PowerShell"
            import signal
            exited, ran, sig = [], [], []
            app.exit = lambda *a, **k: exited.append(1)
            real_suspend, real_find = app.suspend, maude.find_powershell
            maude.find_powershell = lambda: "C:/fake/powershell.exe"   # also works on Linux / without PowerShell
            sig_before = signal.getsignal(signal.SIGINT)
            def fake_run(cmd, **kw):
                sig.append(signal.getsignal(signal.SIGINT))
                ran.append((cmd, kw.get("cwd"), kw.get("env")))
                return subprocess.CompletedProcess(cmd, 0)
            real_run, maude.subprocess.run = maude.subprocess.run, fake_run
            state = {'in': 0, 'out': 0}
            @contextlib.contextmanager
            def strict_suspend():  # like App.suspend(): NO try/finally, an exception skips the resume
                state['in'] += 1
                yield
                state['out'] += 1
            app.suspend = strict_suspend
            try:
                table.move_cursor(row=2)                      # share project (row 2 after the outside delete)
                await wait_until(pilot, lambda: app._selected_project() == proj)
                app.query_one("#btn-cli").press()
                await wait_until(pilot, lambda: len(ran) == 1)
                assert ran[0][0] == ["C:/fake/powershell.exe", "-NoLogo"], ran
                assert ran[0][1] == str(proj), ran
                # Ctrl+C regression: SIGINT is ignored while PowerShell runs (asyncio's handler would
                # cancel the app), and the previous handler is back afterwards.
                assert sig[0] == signal.SIG_IGN, sig
                assert signal.getsignal(signal.SIGINT) == sig_before, (sig_before, signal.getsignal(signal.SIGINT))
                table.cursor_coordinate = Coordinate(1, 0)    # the rule: nothing selected
                await wait_until(pilot, lambda: app._selected_project() is None)
                app.query_one("#btn-cli").press()
                await wait_until(pilot, lambda: len(ran) == 2)
                assert ran[1][1] == os.path.expanduser("~"), ran
                # a selected path that is not a directory: home, not a WinError 267 for PowerShell
                app._selected_project = lambda: Path(d) / "f.txt"
                (Path(d) / "f.txt").write_text("x")
                app.query_one("#btn-cli").press()
                await wait_until(pilot, lambda: len(ran) == 3)
                assert ran[2][1] == os.path.expanduser("~"), ran
                del app._selected_project
                # start failure inside the REAL suspend: notify, driver resumed, TUI still usable
                def boom(cmd, **kw): raise PermissionError("blocked by policy")
                maude.subprocess.run = boom
                app.query_one("#btn-cli").press()
                await wait_until(pilot, lambda: any("Could not start PowerShell" in n.message for n in app._notifications))
                assert any("blocked by policy" in n.message for n in app._notifications), list(app._notifications)
                assert state['in'] == state['out'] == 4, state   # every suspend was resumed, also after the failure
                assert signal.getsignal(signal.SIGINT) == sig_before
                # powershell.exe not found: notify, no suspend at all
                maude.find_powershell = lambda: ""
                app.query_one("#btn-cli").press()
                await wait_until(pilot, lambda: any("not found" in n.message for n in app._notifications))
                assert state['in'] == 4, state                  # not found: never suspended
            finally:
                maude.subprocess.run, app.suspend, maude.find_powershell = real_run, real_suspend, real_find
            assert not exited and len(app.screen_stack) == 1, (exited, app.screen_stack)  # app still running
            await wait_until(pilot, lambda: app.query_one("#projects-table").row_count >= 1)
            assert app.query_one("#btn-cli").display
            env = ran[0][2]  # raw tool env (tools=True): None when there is no clauderc
            assert env is None or isinstance(env, dict)
            assert any(b.key == "q" and b.action == "quit_to_shell" and b.show for b in app.BINDINGS), "q must stay a visible Quit"
            # Update Maude: visible on Windows, runs native_update (stubbed: no network) into the log,
            # and "Reload UI" exits the app with 42 (maude_exe.run_tui relaunches the exe on that).
            seen = []
            maude.native_update = lambda say, *a, **k: (say("Updating maude.exe..."), say("maude.exe v9.9.9 downloaded."), (0, "must"))[2]
            exits = []
            app.exit = lambda *a, **k: exits.append(a)
            app.query_one("#btn-update").press()
            await pilot.pause()
            await wait_until(pilot, lambda: type(app.screen).__name__ == "UpdateMaudeScreen")
            scr = app.screen
            assert type(scr).__name__ == "UpdateMaudeScreen", scr
            from textual.widgets import Button, RichLog
            reload_btn = await wait_query(pilot, lambda: scr, "#btn-update-reload")
            await wait_until(pilot, lambda: not reload_btn.disabled)
            await wait_until(pilot, lambda: "maude.exe v9.9.9 downloaded." in " | ".join(
                str(getattr(l, "text", l)) for l in scr.query_one("#update-log", RichLog).lines))
            log = " | ".join(str(getattr(l, "text", l)) for l in scr.query_one("#update-log", RichLog).lines)
            assert "maude.exe v9.9.9 downloaded." in log, log
            assert not scr.query_one("#btn-update-reload", Button).disabled
            assert scr.query_one("#btn-update-close", Button).disabled  # staged exe: Reload is the only way out
            scr.query_one("#btn-update-reload", Button).press()
            await wait_until(pilot, lambda: exits)  # the exit can land a moment later on slow CI runners
            assert exits == [(42,)], exits
            # With something staged, Escape must reload too (same exit value 42).
            (await wait_query(pilot, lambda: app, "#btn-update")).press()
            await pilot.pause()
            await wait_until(pilot, lambda: type(app.screen).__name__ == "UpdateMaudeScreen" and app.screen is not scr)
            scr = app.screen
            assert type(scr).__name__ == "UpdateMaudeScreen", scr
            reload_btn = await wait_query(pilot, lambda: scr, "#btn-update-reload")
            await wait_until(pilot, lambda: not reload_btn.disabled)
            await pilot.press("escape")
            await wait_until(pilot, lambda: len(exits) >= 2)
            assert exits == [(42,), (42,)], exits

    asyncio.run(check())

    # Started on a folder (Explorer menu): row preselected and focused, warning shown.
    fresh = Path(d) / "newout" / "fresh"
    fresh.mkdir(parents=True)  # not in the (fake) registry
    from textual.coordinate import Coordinate

    async def check_select(folder, model=""):
        n_reg = len(reg)
        async with maude.MaudeApp(select=str(folder), model=model).run_test(size=(140, 40)) as pilot:
            app = pilot.app
            await pilot.pause()
            table = await wait_table(pilot)
            want = str(Path(os.path.realpath(folder)))
            sel_key = lambda: table.coordinate_to_cell_key(Coordinate(table.cursor_row, 0)).row_key.value
            await wait_until(pilot, lambda: maude.mx.project_key(sel_key()) == maude.mx.project_key(want) and table.has_focus)
            key = table.coordinate_to_cell_key(Coordinate(table.cursor_row, 0)).row_key.value
            assert maude.mx.project_key(key) == maude.mx.project_key(want), (key, want)
            assert [str(r.value) for r in table.rows].count(key) == 1  # never duplicated
            assert table.has_focus, "table must be focused so Enter opens the row"
            warn = app.query_one("#win-warning")
            await wait_until(pilot, lambda: warn.display and "OUTSIDE the sandbox" in str(warn.render()))
            assert warn.display and "OUTSIDE the sandbox" in str(warn.render()) and "full Windows user rights" in str(warn.render()), warn.render()
            assert str(Path(os.path.realpath(folder)).name) in str(warn.render())
            await wait_until(pilot, lambda: app._selected_project() == Path(want))
            assert app._selected_project() == Path(want)
            assert len(reg) == n_reg  # the TUI itself never writes the registry
            on = [str(b.label) for b in app.query_one("#model-select").query(maude.RadioButton) if b.value]
            return on

    on = asyncio.run(check_select(out1))                      # existing registry entry (listed once)
    on = asyncio.run(check_select(fresh, "sonnet"))           # not in the registry: still listed and selected
    assert on == ["sonnet"], on                               # --model preselects the picker (and selects Claude Code)
    assert maude.read_tool() == "Claude Code" and maude.read_model() == "sonnet"
    async def check_plain():  # no select: no warning
        async with maude.MaudeApp().run_test(size=(140, 40)) as pilot:
            await pilot.pause()
            await wait_table(pilot)
            warn = await wait_query(pilot, lambda: pilot.app, "#win-warning")
            await pilot.pause()
            assert not warn.display
    asyncio.run(check_plain())

    # Registration only on open; the bar follows the cursor; delete hides it; a folder that cannot be listed gets no Enter hint.
    import contextlib
    added, opened, orig_open = [], [], maude.open_project
    mx.add_project = lambda f: added.append(f)
    maude.open_project = lambda *a, **k: opened.append(a)
    want = str(Path(os.path.realpath(fresh)))

    async def check_bar():
        async with maude.MaudeApp(select=str(fresh)).run_test(size=(140, 40)) as pilot:
            app = pilot.app
            await pilot.pause()
            table = await wait_table(pilot)
            bar = lambda: str(app.query_one("#win-warning").render())
            await wait_until(pilot, lambda: "Press Enter" in bar())
            assert "Press Enter" in bar() and not added, (bar(), added)  # starting registers nothing
            on_row = table.cursor_row
            table.move_cursor(row=table.row_count - 1)  # a share project, below the rule row
            await pilot.pause(); await pilot.pause()
            await wait_until(pilot, lambda: "Press Enter" not in bar())
            assert "Press Enter" not in bar() and "full Windows user rights" in bar(), bar()  # cursor left the row
            table.move_cursor(row=on_row); await pilot.pause(); await pilot.pause()
            await wait_until(pilot, lambda: "Press Enter" in bar())
            assert "Press Enter" in bar(), bar()
            # open: registered even though the registry write may fail
            app.suspend = contextlib.nullcontext
            app._launch_project_now(Path(want))
            assert added == [want] and len(opened) == 1, (added, opened)
            mx.add_project = lambda f: (_ for _ in ()).throw(OSError("denied"))
            app._launch_project_now(Path(want))
            assert len(opened) == 2, opened  # registry failure never stops the open
            mx.add_project = lambda f: added.append(f)
        added.clear()
        async with maude.MaudeApp(select=str(fresh)).run_test(size=(140, 40)) as pilot:  # quit without opening
            await pilot.pause()
            await pilot.press("q"); await pilot.pause()
        assert not added, added
        mx.remove_project, saved = (lambda f: None), mx.remove_project
        try:
            async with maude.MaudeApp(select=str(fresh)).run_test(size=(140, 40)) as pilot:
                app = pilot.app
                await pilot.pause()
                await wait_table(pilot)
                await wait_until(pilot, lambda: app._selected_project() == Path(want))
                assert app._selected_project() == Path(want)
                app._on_confirm_delete(True); await pilot.pause()
                await wait_until(pilot, lambda: not app.query_one("#win-warning").display)
                assert not app.query_one("#win-warning").display, "bar must go with the deleted row"
                await wait_until(pilot, lambda: all(mx.project_key(str(r.value)) != mx.project_key(want) for r in app.query_one("#projects-table").rows))
                assert all(mx.project_key(str(r.value)) != mx.project_key(want) for r in app.query_one("#projects-table").rows)
        finally:
            mx.remove_project = saved
        # registry delete denied: the row stays, so the bar and _extra stay too
        def denied(f): raise OSError("denied")
        mx.remove_project, saved = denied, mx.remove_project
        try:
            async with maude.MaudeApp(select=str(fresh)).run_test(size=(140, 40)) as pilot:
                app = pilot.app
                await pilot.pause()
                await wait_table(pilot)
                await wait_until(pilot, lambda: app._bar_on and app._extra)
                app._on_confirm_delete(True); await pilot.pause(); await pilot.pause()
                assert app.query_one("#win-warning").display and app._bar_on and app._extra, "bar must stay"
                assert any(mx.project_key(str(r.value)) == mx.project_key(want) for r in app.query_one("#projects-table").rows)
        finally:
            mx.remove_project = saved
        # opening another row, or a share folder given as select=, never writes the Projects key
        added.clear()
        async with maude.MaudeApp(select=str(fresh)).run_test(size=(140, 40)) as pilot:
            app = pilot.app
            await pilot.pause()
            await wait_table(pilot)
            app.suspend = contextlib.nullcontext
            app._launch_project_now(Path(os.path.realpath(out1)))
            assert not added, added
        async with maude.MaudeApp(select=str(proj)).run_test(size=(140, 40)) as pilot:
            app = pilot.app
            await pilot.pause()
            app.suspend = contextlib.nullcontext
            app._launch_project_now(proj)
            assert not added, added  # share folder: listed anyway, never registered
        if os.name == "nt":  # a drive root (Explorer on a drive background) is listed and selected
            root = os.path.splitdrive(os.getcwd())[0] + "\\"
            async with maude.MaudeApp(select=root).run_test(size=(140, 40)) as pilot:
                app = pilot.app
                await pilot.pause(); await pilot.pause()
                table = await wait_table(pilot)
                sel_key = lambda: table.coordinate_to_cell_key(Coordinate(table.cursor_row, 0)).row_key.value
                await wait_until(pilot, lambda: mx.project_key(sel_key()) == mx.project_key(root))
                key = sel_key()
                assert mx.project_key(key) == mx.project_key(root), (key, root)
                await wait_until(pilot, lambda: "Press Enter" in str(app.query_one("#win-warning").render()))
                assert "Press Enter" in str(app.query_one("#win-warning").render())
        async with maude.MaudeApp(select=str(Path(d) / "nonexistent")).run_test(size=(140, 40)) as pilot:
            await pilot.pause()
            await wait_table(pilot)
            await wait_until(pilot, lambda: "full Windows user rights" in str(pilot.app.query_one("#win-warning").render()))
            bar = str(pilot.app.query_one("#win-warning").render())
            assert "Press Enter" not in bar and "full Windows user rights" in bar, bar
    try:
        asyncio.run(check_bar())
    finally:
        maude.open_project = orig_open
    # Picker state lives in <home>/.maude/maude-model|maude-tool (all platforms): loaded at startup, written on change.
    sd = home / ".maude"; mf, tf = sd / "maude-model", sd / "maude-tool"
    sd.mkdir(exist_ok=True); mf.write_text("sonnet,high\n"); tf.write_text("Kiro CLI")   # maude-model is Claude Code's
    (sd / "agent-models.json").write_text('{"Kiro CLI": "claude-sonnet-5.5"}')                # Kiro's own model
    maude.save_settings(dict(MARK))  # every agent usable: the clicks below need Claude/Codex
    (home / ".maude-model").write_text("haiku")  # legacy file must lose against the new file
    async def check_files():
        from textual.widgets import RadioButton, Static
        async with maude.MaudeApp().run_test(size=(120, 35)) as pilot:
            app = pilot.app
            await pilot.pause()
            back = lambda l: next((a for a in maude.AGENTS if maude.agent_display(a) == l), l)
            lit = lambda sel: [back(str(b.label)) for b in app.query_one(sel).query(RadioButton) if b.value]
            await wait_until(pilot, lambda: lit("#model-select") == ["sonnet"] and lit("#agent-select") == ["Claude Code"])
            await wait_until(pilot, lambda: all(app.query_one(i).region.height > 0 for i in ("#model-select", "#agent-select", "#provider-select", "#fresh-context", "#maude-version")))
            assert lit("#model-select") == ["sonnet"] and lit("#agent-select") == ["Claude Code"], (lit("#model-select"), lit("#agent-select"))
            assert len(app.query("#effort-select")) == 0
            side = app.query_one("#sidebar").region
            for i in ("#model-select", "#agent-select", "#provider-select", "#fresh-context", "#maude-version"):
                r = app.query_one(i).region
                assert r.height > 0 and r.y >= side.y and r.bottom <= side.bottom and r.right <= side.right, (i, r, side)
            from textual.widgets import Checkbox
            fresh = app.query_one("#fresh-context", Checkbox)
            assert str(fresh.label) == "Clear History" and not app.query_one("#perplexity").display and not app.query_one("#autostart").display
            assert fresh.region.height == 1
            tips = str(app.query_one("#tips", Static).render())
            assert "Alt+V" in tips and "Paste image" in tips and "drop" not in tips, tips
            assert maude.read_tool() == "Kiro CLI"  # the global file is only the last used agent; a project without a record shows Claude Code
            await pilot.click(app.query_one("#agent-select").query(RadioButton)[6]); await pilot.pause()   # pick Kiro by hand
            await wait_until(pilot, lambda: tf.read_text().strip() == "Kiro CLI" and lit("#model-select") == ["sonnet"])
            await pilot.click(app.query_one("#model-select").query(RadioButton)[4]); await pilot.pause()   # Kiro: haiku
            await wait_until(pilot, lambda: maude.read_agent_models().get("Kiro CLI") == "claude-haiku-5.5")
            assert mf.read_text().strip() == "sonnet,high", mf.read_text().strip()                # maude-model stays Claude Code's, old suffix kept
            await pilot.click(app.query_one("#agent-select").query(RadioButton)[2]); await pilot.pause()   # Codex
            await wait_until(pilot, lambda: tf.read_text().strip() == "Codex")
            assert mf.read_text().strip() == "sonnet,high" and app._model == "auto", (tf.read_text().strip(), mf.read_text().strip())
            await pilot.click(app.query_one("#agent-select").query(RadioButton)[6]); await pilot.pause()   # back to Kiro: remembered haiku
            await wait_until(pilot, lambda: tf.read_text().strip() == "Kiro CLI" and app._model == "claude-haiku-5.5")
            assert "Codex" not in maude.read_agent_models() or maude.read_agent_models()["Codex"] == "auto"
    asyncio.run(check_files())
    maude.save_settings(dict(MARK))
    assert (home / ".maude-model").read_text() == "haiku"  # the legacy file was never touched while the new one existed
    # Legacy files: moved once into ~/.maude, then deleted. Bad values: defaults.
    mf.unlink(); tf.unlink()
    assert maude.read_model() == "haiku" and mf.read_text() == "haiku" and not (home / ".maude-model").exists()
    (home / ".maude-tool").write_text("Crush\n")
    assert maude.read_tool() == "Crush" and tf.read_text().strip() == "Crush" and not (home / ".maude-tool").exists()
    tf.write_text("Bogus"); assert maude.read_tool() == "Claude Code"
    mf.write_text("sonnet,bogus"); assert maude.read_model_effort() == ("sonnet", "")
    mf.write_text("opus,max"); assert maude.read_model_effort() == ("opus", "max")
    mf.write_text("bad model!,high"); assert maude.read_model_effort() == ("opus", "high")
    mf.write_text("gpt-6.2-sol,high"); assert maude.read_model_effort() == ("opus", "high")   # maude-model is Claude Code only
    mf.write_text(",high"); assert maude.read_model_effort() == ("auto", "high")             # empty field = Claude Code auto
    mf.unlink(); tf.unlink()
    assert maude.read_model_effort() == ("opus", "") and maude.read_tool() == "Claude Code"   # nothing saved: opus (H1)
    assert maude.maude_dir() == sd and sd.is_dir()

    # Three modes: Windows mode with a sandbox (caption) and without one (no caption); the logo is red in both.
    reds = {f"bold {c}" for c in maude._LOGO_GRADIENT_WIN}
    async def check_caption(has_sb):
        maude.HAS_SANDBOX = has_sb
        try:
            logo = maude.make_gradient_logo()
            assert (maude.WIN_CAPTION in logo.plain) == has_sb, logo.plain
            assert logo.spans, logo.spans
            assert all(str(s.style) in reds or str(s.style) == "dim #e05252" for s in logo.spans), logo.spans
            async with maude.MaudeApp(select=str(fresh)).run_test(size=(140, 40)) as pilot:
                app = pilot.app
                await pilot.pause()
                from textual.geometry import Region
                lg = await wait_query(pilot, lambda: app, "#logo")
                await wait_until(pilot, lambda: lg.size.height >= 6)
                shown_of = lambda: "".join("".join(s.text for s in ln) for ln in lg.render_lines(Region(0, 0, lg.size.width, lg.size.height)))
                await wait_until(pilot, lambda: (maude.WIN_CAPTION in shown_of()) == has_sb)
                shown = shown_of()
                assert (maude.WIN_CAPTION in shown) == has_sb, shown
                await wait_table(pilot)
                await wait_until(pilot, lambda: "full Windows user rights" in str(app.query_one("#win-warning").render()))
                warn = str(app.query_one("#win-warning").render())
                assert "full Windows user rights" in warn and str(fresh.name) in warn, warn
                assert ("OUTSIDE the sandbox" in warn) == has_sb, warn
                table = app.query_one("#projects-table")
                feats = [str(table.get_row_at(i)[2]) for i in range(table.row_count)]
                assert any("No Sandbox" in f for f in feats) == has_sb, feats
        finally:
            maude.HAS_SANDBOX = True
    asyncio.run(check_caption(True))
    asyncio.run(check_caption(False))

    # Open project: native claude, continue first, no bypass flag, cwd = project.
    mx.offer_git = lambda: None  # never look for git, or offer to install MinGit, on the real system
    mx.offer_gh = lambda: None
    calls = []
    mx.find_claude = lambda up: "C:/c.exe"
    mx._run = lambda cmd, **kw: calls.append((cmd, kw.get("cwd"))) or 0
    cwd0 = os.getcwd()
    mx.has_claude_sessions = lambda *a, **k: True  # saved sessions: --continue is used
    OP(proj, "sonnet", fresh=False)
    assert os.getcwd() == cwd0  # TUI must not hold the project folder
    OP(proj, "sonnet", fresh=True)
    assert calls == [(["C:/c.exe", "--model", "sonnet", "--permission-mode", "auto", "--continue"], str(proj)),
                     (["C:/c.exe", "--model", "sonnet", "--permission-mode", "auto"], str(proj))], calls
    calls.clear()
    OP(proj, "sonnet", fresh=False)
    assert not any("skip" in a or "bypass" in a or "--effort" in a for c, _ in calls for a in c)
    calls.clear()
    OP(proj, "auto", fresh=False)  # auto: no --model flag at all
    assert calls == [(["C:/c.exe", "--permission-mode", "auto", "--continue"], str(proj))], calls
    calls.clear()
    mx.has_claude_sessions = lambda *a, **k: False  # no saved session: no --continue, claude starts once
    OP(proj, "sonnet", fresh=False)
    assert calls == [(["C:/c.exe", "--model", "sonnet", "--permission-mode", "auto"], str(proj))], calls
    # retry rules with a failing agent: no sessions = exactly one run; sessions = --continue, then one retry without it
    import builtins; _real_in0, pauses0 = builtins.input, []; builtins.input = lambda q="": pauses0.append(q) or ""
    real_run = mx._run
    mx._run = lambda cmd, **kw: calls.append((cmd, kw.get("cwd"))) or 1
    calls.clear()
    OP(proj, "sonnet", fresh=False)
    assert calls == [(["C:/c.exe", "--model", "sonnet", "--permission-mode", "auto"], str(proj))], calls
    mx.has_claude_sessions = lambda *a, **k: True
    calls.clear()
    OP(proj, "sonnet", fresh=False)
    assert calls == [(["C:/c.exe", "--model", "sonnet", "--permission-mode", "auto", "--continue"], str(proj)),
                     (["C:/c.exe", "--model", "sonnet", "--permission-mode", "auto"], str(proj))], calls
    mx._run = real_run
    import builtins; builtins.input = _real_in0
    assert pauses0 and "exited with code 1" in pauses0[0], pauses0   # Claude's last error is shown, not painted over
    # the session check gets the env Claude runs with (the launch env, so a CLAUDE_CONFIG_DIR of it is honoured)
    seen = []
    mx.has_claude_sessions = lambda folder, env=None: seen.append(env) or True
    os.environ["CLAUDE_CONFIG_DIR"] = "X:/cfg"
    try:
        calls.clear()
        OP(proj, "sonnet", fresh=False)
    finally:
        del os.environ["CLAUDE_CONFIG_DIR"]
    assert seen and isinstance(seen[0], dict) and seen[0].get("CLAUDE_CONFIG_DIR") == "X:/cfg", seen
    mx.has_claude_sessions = lambda *a, **k: True
    calls.clear()
    # Settings on Windows: the button opens the screen, Save writes <home>/.maude/clauderc (never ~/.azure),
    # and the saved env reaches Claude Code and the other tools.
    rc_file = home / ".maude" / "clauderc"
    assert maude.clauderc_path() == rc_file
    async def check_creds():
        async with maude.MaudeApp().run_test(size=(140, 45)) as pilot:
            app = pilot.app
            await pilot.pause()
            app.query_one("#btn-creds").press(); await pilot.pause()
            await wait_until(pilot, lambda: isinstance(app.screen, maude.CredsEntryScreen))
            assert isinstance(app.screen, maude.CredsEntryScreen), app.screen
            await wait_ui_ready(pilot, app.screen)
            await pilot.pause()  # let the first render settle (a click within milliseconds of opening is not a human click)
            # slow CI runners: children can mount after the screen is pushed
            await wait_ui_ready(pilot, app.screen)
            await press_platform(pilot, app.screen, "foundry")
            (await wait_query(pilot, lambda: app.screen, "#creds-foundry-url")).value = "https://u.example/anthropic"
            (await wait_query(pilot, lambda: app.screen, "#creds-foundry-key")).value = "kk"
            (await wait_query(pilot, lambda: app.screen, "#btn-creds-save")).press(); await pilot.pause(); await pilot.pause()
            await wait_until(pilot, lambda: len(app.screen_stack) == 1)
            assert len(app.screen_stack) == 1, app.screen_stack
    saved_env = dict(os.environ)
    try:
        asyncio.run(check_creds())
    finally:
        os.environ.clear(); os.environ.update(saved_env)  # the screen also updates this process's env
    assert rc_file.is_file() and not (home / ".azure").exists()
    assert "export ANTHROPIC_FOUNDRY_BASE_URL='https://u.example/anthropic'" in rc_file.read_text(), rc_file.read_text()
    maude.have_claude_login = lambda: False
    envs, old_run, old_ensure = [], mx._run, mx.ensure_tool
    mx._run = lambda cmd, **kw: envs.append((cmd[0], kw.get("env"))) or 0
    maude.save_settings({**maude.load_settings(), "usage": {"agents": {"Claude Code": {"home": True, "work": True}}}})  # Foundry is a Work platform
    OP(proj, "sonnet", fresh=True, tag="work", provider="foundry")  # Claude Code through run_windows
    assert envs[-1][0] == "C:/c.exe" and envs[-1][1]["ANTHROPIC_BASE_URL"] == "https://u.example/anthropic", envs
    assert envs[-1][1]["ANTHROPIC_API_KEY"] == "sk-ant-dummy" and "PATH" in {k.upper() for k in envs[-1][1]}, envs
    mx.ensure_tool = lambda tool, *a, **k: "C:/" + tool.replace(" ", "") + ".exe"
    envs.clear()
    OP(proj, "opus", tool="Kiro CLI", tag="work")      # Kiro has only its own login: no Foundry key reaches it
    assert envs and "ANTHROPIC_FOUNDRY_API_KEY" not in envs[-1][1] and not any(k.startswith("ANTHROPIC_FOUNDRY") for k in envs[-1][1]), envs
    # Binaries line up with the installers, and every agent that may run outside the sandbox can be installed.
    assert maude.pplx_prefix() == [sys.executable, str(maude.pplx_tui_path())] and maude.pplx_tui_path().is_file()  # Perplexity CLI is not installed by mx
    for ag in (x for x in maude.AGENTS if x != maude.PPLX_AGENT):
        label = maude.INSTALL_LABEL.get(ag, ag)
        assert label in mx.TOOL_INSTALL, (ag, label)
        assert mx.TOOL_INSTALL[label][0] == maude.AGENT_BIN[ag], (ag, mx.TOOL_INSTALL[label], maude.AGENT_BIN[ag])
    for ag in ("Kiro CLI", "GitHub Copilot CLI"):
        assert maude.INSTALL_LABEL.get(ag, ag) in mx.TOOL_INSTALL and (maude.INSTALL_LABEL.get(ag, ag) in mx.NATIVE_INSTALL
                                                                      or ag), ag
    # Missing binary: the install is OFFERED (ensure_tool) when an entry exists; the hint is only for a truly
    # missing binary without an installer. An agent that is on the PATH just runs.
    import builtins, io, contextlib
    asked0, had = [], mx.TOOL_INSTALL.pop("Codex", None)
    real_input, real_find = builtins.input, mx.find_tool
    builtins.input = lambda q="": asked0.append(q) or ""
    try:
        envs.clear()
        mx.find_tool = lambda b, *a, **k: None              # nothing on the PATH
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            OP(proj, "auto", tool="Codex")  # no installer entry, not found: hint, nothing runs
        assert envs == [] and asked0 and "Codex" in buf.getvalue() and "codex" in buf.getvalue(), (envs, asked0, buf.getvalue())
        mx.find_tool = lambda b, *a, **k: "C:/found/" + b + ".exe"   # no installer entry, but on the PATH: runs
        envs.clear(); asked0.clear()
        OP(proj, "auto", tool="Codex", fresh=True)
        assert envs and envs[-1][0] == "C:/found/codex.exe" and not asked0, (envs, asked0)
    finally:
        builtins.input, mx.find_tool = real_input, real_find
        if had is not None:
            mx.TOOL_INSTALL["Codex"] = had
    offered = []
    mx.ensure_tool = lambda tool, *a, **k: offered.append(tool) or "C:/" + tool.replace(" ", "") + ".exe"
    envs.clear()
    OP(proj, "auto", tool="GitHub Copilot CLI", fresh=True)   # install label differs from the agent name
    assert offered == ["Copilot CLI"] and envs[-1][0] == "C:/CopilotCLI.exe", (offered, envs)
    # A failing agent: a model was passed -> no silent retry, the exit code is shown ("try Model: auto");
    # no model + resume flag -> one retry without it.
    maude.record_agent_update("Codex")  # a real codex on the host PATH must not bring up the update question
    rc_seq, shown, runs = [], [], []
    mx._run = lambda cmd, **kw: runs.append(cmd) or rc_seq.pop(0)
    real_input = builtins.input; builtins.input = lambda q="": shown.append(q) or ""
    try:
        rc_seq[:] = [3, 3]                                   # resume run fails, the fresh retry (same model) fails too
        OP(proj, "claude-opus-5.5", tool="Kiro CLI")
        assert [r[1:] for r in runs] == [["chat", "--model", "claude-opus-5.5", "--resume"],
                                         ["chat", "--model", "claude-opus-5.5"]], runs
        assert len(shown) == 1 and "exited with code 3" in shown[0], shown
        assert "try Model: auto" in shown[0], shown
        runs.clear(); shown.clear(); rc_seq[:] = [3, 0]                # a model was passed, the retry succeeds: no pause
        OP(proj, "claude-opus-5.5", tool="Kiro CLI")
        assert len(runs) == 2 and not shown, (runs, shown)
        runs.clear(); shown.clear(); rc_seq[:] = [1, 0]
        OP(proj, "auto", tool="Codex")
        assert [r[1:] for r in runs] == [["resume", "--last"], []] and not shown, (runs, shown)  # retried fresh, ok
        runs.clear(); shown.clear(); rc_seq[:] = [1, 2]
        OP(proj, "auto", tool="Codex")
        assert len(runs) == 2 and shown and "exited with code 2" in shown[0] and "try Model" not in shown[0], (runs, shown)
        runs.clear(); shown.clear(); rc_seq[:] = [0]
        OP(proj, "auto", tool="Codex", fresh=True)
        assert len(runs) == 1 and not shown, (runs, shown)
        for code in (130, 0xC000013A, -2, -15):                        # a deliberate quit: no retry, no pause
            runs.clear(); shown.clear(); rc_seq[:] = [code]
            OP(proj, "gpt-6.2-sol", tool="Codex")
            assert len(runs) == 1 and not shown, (code, runs, shown)
    finally:
        builtins.input = real_input
    mx._run = lambda cmd, **kw: envs.append((cmd[0], kw.get("env"))) or 0
    mcp = []
    real_run = subprocess.run
    subprocess.run = lambda cmd, **kw: mcp.append((cmd, kw.get("env"))) or subprocess.CompletedProcess(cmd, 0, "", "")
    try:
        maude._claude_mcp("get", "x", capture=True)
    finally:
        subprocess.run = real_run
    assert mcp and isinstance(mcp[0][1], dict) and not [k for k in mcp[0][1] if k.startswith(("ANTHROPIC_FOUNDRY", "AWS_ACCESS"))], mcp   # claude mcp needs no platform key
    # No saved credentials: the child env is None (inherit), as before.
    rc_file.unlink()
    assert maude._child_env() is None
    mx._run, mx.ensure_tool = old_run, old_ensure
    # Rapid mode switching on the Settings screen (no pauses): no crash, exactly one pane visible.
    async def check_rapid():
        async with maude.MaudeApp().run_test(size=(140, 45)) as pilot:
            app = pilot.app
            await pilot.pause()
            app.query_one("#btn-creds").press(); await pilot.pause()
            await wait_until(pilot, lambda: isinstance(app.screen, maude.CredsEntryScreen))
            scr = app.screen
            assert isinstance(scr, maude.CredsEntryScreen)
            await wait_ui_ready(pilot, scr)
            tabs = ("workhome", "keys", "custom", "paste")
            for b in [f"#btn-creds-mode-{t}" for t in tabs] + ["#btn-creds-cancel"]:
                await wait_query(pilot, lambda: scr, b)  # all children mounted before the rapid presses
            calls = []
            real_switch = scr._switch_mode
            scr._switch_mode = lambda m: (calls.append(m), real_switch(m))[1]
            for _ in range(6):
                for t in ("keys", "custom", "paste", "keys"):
                    scr.query_one(f"#btn-creds-mode-{t}").press()  # no pause between presses
            # (the buttons' own message pumps run concurrently, so which press lands last is not fixed)
            body = ("#creds-text", "#creds-aws-key", "#creds-foundry-url", "#creds-oc-url")
            shown = lambda: "keys" if scr.mode in maude.KEY_PLATFORMS else scr.mode
            one_visible = lambda: all(scr.query_one(f"#creds-pane-{t}").display == (t == shown()) for t in tabs)
            await wait_until(pilot, lambda: len(calls) >= 24, timeout=10.0)  # every queued press handled
            await pilot.pause()
            assert len(calls) >= 24, len(calls)
            assert all(len(scr.query(sel)) == 1 for sel in body), "all mode bodies stay mounted"
            assert one_visible(), "exactly one mode body visible"
            scr.query_one("#btn-creds-cancel").press(); await pilot.pause()
            await wait_until(pilot, lambda: len(app.screen_stack) == 1)
    asyncio.run(check_rapid())
    # Deterministic regression: a late RowHighlighted after the app has exited (screens torn down) must not raise.
    async def check_bar_after_exit():
        async with maude.MaudeApp(select=str(fresh)).run_test(size=(140, 40)) as pilot:
            app = pilot.app
            await pilot.pause()
            await wait_until(pilot, lambda: app._bar_on and app._select)
            assert app._bar_on and app._select
        for key in (None, str(fresh), maude.SEP_KEY):  # called AFTER the run_test block has exited
            app._update_bar(key)
    asyncio.run(check_bar_after_exit())
    # Text left in a pane that is no longer shown is never saved: type into Paste, switch to Foundry, Save.
    async def check_hidden_pane():
        async with maude.MaudeApp().run_test(size=(140, 45)) as pilot:
            app = pilot.app
            await pilot.pause()
            app.query_one("#btn-creds").press(); await pilot.pause()
            await wait_until(pilot, lambda: isinstance(app.screen, maude.CredsEntryScreen))
            scr = app.screen
            assert isinstance(scr, maude.CredsEntryScreen)
            await wait_ui_ready(pilot, scr)
            await pilot.pause()
            (await wait_query(pilot, lambda: scr, "#creds-text")).text = "export ANTHROPIC_API_KEY=sk-ant-hidden-pane\n"
            (await wait_query(pilot, lambda: scr, "#creds-aws-key")).value = "AKIAHIDDENPANE"
            await press_platform(pilot, scr, "foundry")
            assert not scr.query_one("#creds-pane-paste").display
            (await wait_query(pilot, lambda: scr, "#creds-foundry-url")).value = "https://v.example/anthropic"
            (await wait_query(pilot, lambda: scr, "#creds-foundry-key")).value = "fk"
            (await wait_query(pilot, lambda: scr, "#btn-creds-save")).press(); await pilot.pause(); await pilot.pause()
            await wait_until(pilot, lambda: len(app.screen_stack) == 1)
            assert len(app.screen_stack) == 1, app.screen_stack
    saved_env = dict(os.environ)
    try:
        asyncio.run(check_hidden_pane())
    finally:
        os.environ.clear(); os.environ.update(saved_env)
    hp = rc_file.read_text()
    assert "ANTHROPIC_FOUNDRY_BASE_URL='https://v.example/anthropic'" in hp, hp
    assert "hidden-pane" not in hp and "HIDDENPANE" not in hp, hp  # the Paste and Bedrock panes were not the active mode
    assert not (home / ".aws" / "credentials").exists() or "HIDDENPANE" not in (home / ".aws" / "credentials").read_text()
    rc_file.unlink()
    # Settings screen (formerly Set Creds): label, native-only checkbox (persisted + re-greys the Agent column),
    # Anthropic pane (key active/inactive), Custom tab, and nothing from hidden panes is saved.
    from textual.widgets import RadioButton, Checkbox, Button
    oc_cfg = home / ".config" / "opencode" / "opencode.json"
    oc_cfg.parent.mkdir(parents=True)
    oc_cfg.write_text('{"model": "zai-coding-plan/glm-5.2", "theme": "t", "//": "managed by maude - x", '
                      '"provider": {"zai-coding-plan": {"options": {"apiKey": "{env:ZHIPU_API_KEY}"}}}}')
    settings_file = home / ".maude" / "settings.json"

    async def open_settings(pilot):
        app = pilot.app
        await wait_table(pilot)
        btn = app.query_one("#btn-creds")
        assert str(btn.label) == "Settings", btn.label
        btn.press(); await pilot.pause()
        await wait_until(pilot, lambda: isinstance(app.screen, maude.CredsEntryScreen))
        assert isinstance(app.screen, maude.CredsEntryScreen), app.screen
        await pilot.pause()
        await wait_query(pilot, lambda: app.screen, "#btn-creds-save")
        await wait_ui_ready(pilot, app.screen)
        return app.screen

    async def press_mode(pilot, scr, mode):
        if mode in maude.KEY_PLATFORMS:
            await press_platform(pilot, scr, mode)
        else:
            (await wait_query(pilot, lambda: scr, "#btn-creds-mode-" + mode)).press(); await pilot.pause()
            await wait_until(pilot, lambda: scr.query_one("#creds-pane-" + mode).display)
        shown = "keys" if mode in maude.KEY_PLATFORMS else mode
        for t in ("workhome", "keys", "custom", "paste"):
            assert scr.query_one("#creds-pane-" + t).display == (t == shown), (t, mode)
        for m in maude.KEY_PLATFORMS:
            assert scr.query_one("#creds-pane-" + m).display == (m == scr.platform), (m, mode)
        # the screen moves focus to the pane's first field after the refresh: let that settle before the test focuses things
        await wait_until(pilot, lambda: scr.focused is not None and "#" + str(scr.focused.id) == scr._FOCUS[mode])

    async def save_and_close(pilot, scr):
        scr.query_one("#btn-creds-save").press(); await pilot.pause()
        await wait_until(pilot, lambda: len(pilot.app.screen_stack) == 1)
        assert len(pilot.app.screen_stack) == 1, (pilot.app.screen_stack, "mode=" + scr.mode, "status=" + str(scr.query_one("#creds-status").render()),
                                                    "focus=" + str(scr.focused), "rc=" + (rc_file.read_text() if rc_file.exists() else "-"))

    async def check_settings_screen():
        disabled = lambda a: [next((x for x in maude.AGENTS if maude.agent_display(x) == str(b.label)), str(b.label)) for b in a.query_one("#agent-select").query(RadioButton) if b.disabled]
        akey_file, okey_file = home / ".maude" / "anthropic-key", home / ".maude" / "opencode-key"
        maude.save_settings(dict(MARK))
        async with maude.MaudeApp().run_test(size=(140, 50)) as pilot:
            app = pilot.app
            scr = await open_settings(pilot)
            assert str((await wait_query(pilot, lambda: scr, "#creds-title")).render()) == "Settings"
            # Work/Home is the first tab and is selected; 8 agents + 10 platforms with the default ticks
            assert [str(b.label) for b in scr.query_one("#creds-tabs").query(Button)] == ["Work/Home", "Keys/Auth", "Custom", "Paste"]
            assert scr.mode == "workhome" and scr.query_one("#creds-pane-workhome").display
            assert len(scr.query("#creds-native-only")) == 0
            assert len(scr.query("#creds-pane-workhome Checkbox")) == 42  # the split switch, 40 ticks and the Kiro box
            tick = lambda sec, key, mode: scr.query_one("#" + scr._usage_box(sec, key, mode), Checkbox)
            for sec, rows in (("agents", maude.USAGE_AGENTS), ("platforms", maude.USAGE_PLATFORMS)):
                assert len(rows) == (9 if sec == "agents" else 11)
                for key, _ in rows:
                    work = key in maude.USAGE_WORK_BY_DEFAULT[sec]
                    hm = (not work) or key in maude.USAGE_HOME_TOO[sec]
                    if key in maude.USAGE_OFF_BY_DEFAULT[sec]:
                        hm = work = False
                    assert (tick(sec, key, "home").value, tick(sec, key, "work").value) == (hm, work), (sec, key)
            assert tick("agents", "Claude Code", "home").value and tick("agents", "Claude Code", "work").value
            assert (tick("agents", "Perplexity CLI", "home").value, tick("agents", "Perplexity CLI", "work").value) == (False, True)
            wh_labels = [str(l.render()) for l in scr.query("#creds-pane-workhome Label")]
            assert "Kiro CLI" in wh_labels and "Perplexity CLI" in wh_labels and "Kiro" not in wh_labels, wh_labels
            # Save with nothing changed writes no "usage"
            await save_and_close(pilot, scr)
            assert "usage" not in maude.load_settings()
            # Codex ticked for Work, OpenAI not: Save still saves and warns
            scr = await open_settings(pilot)
            tick("agents", "Codex", "work").value = True
            tick("platforms", "bedrock", "work").value = False  # Codex also uses Bedrock and Foundry
            tick("platforms", "foundry", "work").value = False
            await save_and_close(pilot, scr)
            want = "Codex is ticked for Work, but none of its platforms are: tick AWS Bedrock, Azure Foundry, OpenAI or Custom for Work."
            await wait_until(pilot, lambda: any(want in n.message for n in app._notifications))
            assert any(want in n.message and n.severity == "warning" for n in app._notifications), list(app._notifications)
            assert maude.load_usage()["agents"]["Codex"]["work"] is True
            assert json.loads((share / ".maude" / "usage.json").read_text())["agents"]["Codex"]["work"] is True, "Save must write the shared ticks"
            maude.save_settings(dict(MARK))
            scr = await open_settings(pilot)
            # Anthropic: Claude Login button, masked key field, "Use this API key" unchecked
            await press_mode(pilot, scr, "anthropic")
            assert str(scr.query_one("#btn-creds-login", Button).label) == "Claude Login"
            assert scr.query_one("#creds-anthropic-key").password is True
            assert scr.query_one("#creds-anthropic-use", Checkbox).value is False
            assert "even if you are logged in" in str(scr.query_one("#creds-pane-anthropic").query("Label").last().render())
            await press_mode(pilot, scr, "custom")
            for i in ("#creds-custom-type", "#creds-oc-url", "#creds-oc-model", "#creds-oc-key"):
                assert await wait_until(pilot, lambda: scr.query_one(i).region.height > 0), i
            assert scr.query_one("#creds-oc-key").password is True
            # M3: Save with nothing changed in the Anthropic pane touches no key file
            await press_mode(pilot, scr, "anthropic")
            await save_and_close(pilot, scr)
            assert not akey_file.exists() and not rc_file.exists(), "an unchanged Anthropic pane must not write"
            scr = await open_settings(pilot)
            tick = lambda sec, key, mode: scr.query_one("#" + scr._usage_box(sec, key, mode), Checkbox)
            tick("agents", "Kiro CLI", "home").value = True
            tick("platforms", "bedrock", "work").value = False
            await press_mode(pilot, scr, "anthropic")
            # text typed in panes that are not the active mode is never saved
            (await wait_query(pilot, lambda: scr, "#creds-oc-url")).value = "https://hidden.example/v1"
            scr.query_one("#creds-oc-model").value = "hidden-model"
            scr.query_one("#creds-oc-key").value = "oc-hidden-key"
            scr.query_one("#creds-text").text = "export ANTHROPIC_API_KEY=sk-ant-hidden-paste\n"
            scr.query_one("#creds-anthropic-key").value = "sk-ant-test1"
            scr.query_one("#creds-anthropic-use", Checkbox).value = True
            # ... except the plain API keys: every typed one is saved
            scr.query_one("#creds-key-openai").value = "sk-oa-1"
            scr.query_one("#creds-key-xai").value = "xai-1"
            await save_and_close(pilot, scr)
        keys = home / ".maude" / "keys"
        assert (keys / "openai").read_text() == "sk-oa-1" and (keys / "xai").read_text() == "xai-1"
        assert sorted(f.name for f in keys.iterdir()) == ["openai", "xai"]
        if os.name == "posix":
            assert keys.stat().st_mode & 0o777 == 0o700 and (keys / "openai").stat().st_mode & 0o777 == 0o600
        u = maude.load_usage()
        assert u["agents"]["Kiro CLI"] == {"home": True, "work": True} and u["platforms"]["bedrock"] == {"home": False, "work": False}
        assert "sk-oa-1" not in settings_file.read_text()
        assert maude.load_settings()["native_only_approved"] is True, "the old restriction key stays"
        maude.save_settings({**maude.load_settings(), "native_only_approved": False})
        sj = settings_file.read_text()
        assert maude.load_settings()["anthropic_key_active"] is True, sj
        assert akey_file.read_text() == "sk-ant-test1" and "sk-ant-test1" not in sj, "the key lives in its own file"
        assert not rc_file.exists(), "natively the active key is injected, never written to the clauderc"
        assert not any(s in sj + akey_file.read_text() + oc_cfg.read_text() for s in
                       ("hidden-paste", "oc-hidden-key", "hidden.example", "hidden-model")), "hidden panes were saved"
        assert not okey_file.exists()
        assert maude.plat_claude_env().get("ANTHROPIC_API_KEY") == "sk-ant-test1"   # wins even over a claude login
        # Second run: state is shown; deactivating keeps the key file and injects nothing
        async with maude.MaudeApp().run_test(size=(140, 50)) as pilot:
            app = pilot.app
            scr = await open_settings(pilot)
            assert scr.query_one("#use-agents-kiro-cli-home", Checkbox).value is True  # the saved tick is shown
            await press_mode(pilot, scr, "anthropic")
            use = scr.query_one("#creds-anthropic-use", Checkbox)
            assert use.value is True and scr.query_one("#creds-anthropic-key").value == ""  # the key is never shown
            use.value = False
            await save_and_close(pilot, scr)
        assert akey_file.read_text() == "sk-ant-test1" and maude.load_settings()["anthropic_key_active"] is False
        assert maude.plat_claude_env() == {} and maude._child_env() is None
        # Activating again with an empty field reuses the stored key; the OpenCode pane merges non-destructively
        async with maude.MaudeApp().run_test(size=(140, 50)) as pilot:
            app = pilot.app
            scr = await open_settings(pilot)
            await press_mode(pilot, scr, "anthropic")
            scr.query_one("#creds-anthropic-use", Checkbox).value = True
            await save_and_close(pilot, scr)
            assert maude.plat_claude_env().get("ANTHROPIC_API_KEY") == "sk-ant-test1", maude.plat_claude_env()
            scr = await open_settings(pilot)
            await press_mode(pilot, scr, "custom")
            scr.query_one("#creds-oc-model").value = "qwen3-coder"
            scr.query_one("#creds-oc-key").value = "oc-secret"
            for bad in ("ftp://nope", "http://h.example/v1", "https://u:p@h.example/v1", "https://h.example/{env:X}"):
                scr.query_one("#creds-oc-url").value = bad        # invalid: stays open with an error, saves nothing
                scr.query_one("#creds-status").update("")
                scr.query_one("#btn-creds-save").press(); await pilot.pause()
                await wait_until(pilot, lambda: str(scr.query_one("#creds-status").render()) != "")
                assert isinstance(app.screen, maude.CredsEntryScreen) and str(scr.query_one("#creds-status").render()), bad
                assert not okey_file.exists() and "maude-custom" not in oc_cfg.read_text(), bad
            scr.query_one("#creds-oc-url").value = "https://llm.example/v1"
            scr.query_one("#creds-oc-model").value = "bad#model"   # a # in the model name is rejected
            scr.query_one("#creds-status").update("")
            scr.query_one("#btn-creds-save").press(); await pilot.pause()
            await wait_until(pilot, lambda: str(scr.query_one("#creds-status").render()) != "")
            assert isinstance(app.screen, maude.CredsEntryScreen) and not okey_file.exists() and "maude-custom" not in oc_cfg.read_text()
            scr.query_one("#creds-oc-model").value = "qwen3-coder"
            await save_and_close(pilot, scr)
        assert maude.load_settings()["custom"] == {"type": "openai", "url": "https://llm.example/v1", "model": "qwen3-coder"}
        # Anthropic type: stored only, own key file, opencode.json and opencode-key untouched
        oc_before = oc_cfg.read_text()
        async with maude.MaudeApp().run_test(size=(140, 50)) as pilot:
            scr = await open_settings(pilot)
            await press_mode(pilot, scr, "custom")
            scr.query_one("#creds-custom-anthropic", RadioButton).value = True
            scr.query_one("#creds-oc-url").value = "https://ant.example/v1"
            scr.query_one("#creds-oc-model").value = ""
            scr.query_one("#creds-oc-key").value = "ant-custom-key"
            await save_and_close(pilot, scr)
            # OpenAI type without a model while OpenCode has a provider: refused, the old key stays
            scr = await open_settings(pilot)
            await press_mode(pilot, scr, "custom")
            assert scr.query_one("#creds-custom-anthropic", RadioButton).value
            assert scr.query_one("#creds-oc-url").value == "https://ant.example/v1"
            scr.query_one("#creds-custom-openai", RadioButton).value = True
            scr.query_one("#creds-oc-key").value = "must-not-be-stored"
            scr.query_one("#btn-creds-save").press(); await pilot.pause()
            await wait_until(pilot, lambda: "Remove first" in str(scr.query_one("#creds-status").render()))
            assert "Remove first" in str(scr.query_one("#creds-status").render())
            scr.query_one("#btn-creds-cancel").press(); await pilot.pause()
            await wait_until(pilot, lambda: len(app.screen_stack) == 1)
        akc = home / ".maude" / "keys" / "custom-anthropic"
        assert akc.read_text() == "ant-custom-key" and oc_cfg.read_text() == oc_before
        assert maude.load_settings()["custom"] == {"type": "anthropic", "url": "https://ant.example/v1", "model": ""}
        akc.unlink()
        maude.save_settings({**maude.load_settings(), "custom": {"type": "openai", "url": "https://llm.example/v1", "model": "qwen3-coder"}})
        assert okey_file.read_text() == "oc-secret" and not rc_file.exists()
        # A commented opencode.json is refused with a message, the key file is not written, and nothing is half-saved
        keep = oc_cfg.read_text()
        oc_cfg.write_text('{ // my notes\n "theme": "t" }')
        okey_file.unlink()
        async with maude.MaudeApp().run_test(size=(140, 50)) as pilot:
            app = pilot.app
            scr = await open_settings(pilot)
            await press_mode(pilot, scr, "custom")
            scr.query_one("#creds-oc-url").value = "https://llm.example/v1"
            scr.query_one("#creds-oc-model").value = "m"
            scr.query_one("#creds-oc-key").value = "oc-secret2"
            scr.query_one("#btn-creds-save").press(); await pilot.pause()
            await wait_until(pilot, lambda: "comments" in str(scr.query_one("#creds-status").render()))
            assert isinstance(app.screen, maude.CredsEntryScreen) and "comments" in str(scr.query_one("#creds-status").render())
            assert not okey_file.exists() and oc_cfg.read_text().startswith("{ // my notes")
            scr.query_one("#btn-creds-cancel").press(); await pilot.pause()
            await wait_until(pilot, lambda: len(app.screen_stack) == 1)
        oc_cfg.write_text(keep)
        okey_file.write_text("oc-secret")
        # The Remove button deletes the custom provider and the key file
        async with maude.MaudeApp().run_test(size=(140, 50)) as pilot:
            app = pilot.app
            scr = await open_settings(pilot)
            await press_mode(pilot, scr, "custom")
            assert scr.query_one("#creds-oc-url").value == "https://llm.example/v1" and scr.query_one("#creds-oc-model").value == "qwen3-coder"
            scr.query_one("#btn-oc-remove").press(); await pilot.pause(); await pilot.pause()
            await wait_until(pilot, lambda: not okey_file.exists())
            assert not okey_file.exists() and scr.query_one("#creds-oc-url").value == ""
            rm = _json.loads(oc_cfg.read_text())
            assert "maude-custom" not in rm["provider"] and rm["model"] == "zai-coding-plan/glm-5.2", rm  # the previous model is back
            scr.query_one("#btn-creds-cancel").press(); await pilot.pause()
            await wait_until(pilot, lambda: len(app.screen_stack) == 1)
        # Put the custom provider back for the final checks below
        maude.merge_opencode_config("https://llm.example/v1", "qwen3-coder", True)
        maude.write_secret(okey_file, "oc-secret")
        # Reach: at 80x24 and 100x30 every pane's fields and buttons can be focused and shown inside the body
        for size in ((80, 24), (100, 30)):
            async with maude.MaudeApp().run_test(size=size) as pilot:
                app = pilot.app
                scr = await open_settings(pilot)
                body = scr.query_one("#creds-body")
                for tab in ("workhome", "custom", "paste") + maude.KEY_PLATFORMS:
                    b = scr.query_one("#btn-creds-mode-" + ("keys" if tab in maude.KEY_PLATFORMS else tab))
                    assert b.region.x >= 0 and b.region.right <= size[0] and b.region.bottom <= size[1], (size, tab, b.region)
                    await press_mode(pilot, scr, tab)
                    widgets = list(scr.query_one("#creds-pane-" + tab).query("Input, TextArea, Button, Checkbox, RadioSet"))
                    if tab in maude.KEY_PLATFORMS:
                        widgets.append(scr.query_one("#creds-platform"))
                    assert widgets, tab
                    for w in widgets:
                        w.focus()
                        ok = await wait_until(pilot, lambda: scr.focused is w and w.region.height > 0 and w.region.overlaps(body.region))
                        assert ok, (size, tab, w.id, w.region, body.region, body.scroll_y, body.max_scroll_y, body.virtual_size, scr.focused)
                    first = scr.query_one(scr._FOCUS[tab])
                    first.focus()
                    if tab != "paste":  # the paste area is taller than the body at 24 rows: it scrolls
                        assert await wait_until(pilot, lambda: body.region.contains_region(first.region)), (size, tab, first.region, body.region)
                for sel in ("#btn-creds-save", "#btn-creds-cancel"):
                    w = scr.query_one(sel); w.focus(); await pilot.pause()
                    assert w.region.height > 0 and w.region.bottom <= size[1] and w.region.right <= size[0], (size, sel, w.region)
                st = scr.query_one("#creds-status")
                assert st.region.height >= 1 and st.region.right <= size[0] and st.region.bottom <= size[1], (size, st.region)
                scr.query_one("#btn-creds-cancel").press(); await pilot.pause()
                await wait_until(pilot, lambda: len(app.screen_stack) == 1)
    # After a switch the first field of the shown pane must be fully in view (80x24 scrolls the body)
    async def check_switch_visible():
        async with maude.MaudeApp().run_test(size=(80, 24)) as pilot:
            scr = await open_settings(pilot)
            async def settled(sel):
                w = scr.query_one(sel)
                ok = await wait_until(pilot, lambda: scr.can_view_entire(w) and scr.focused is w)
                assert ok, (sel, w.region, scr.query_one("#creds-body").region, scr.query_one("#creds-body").scroll_y)
            for start in ("xai", "foundry", "bedrock", "paste"):
                await press_mode(pilot, scr, start)
                await press_mode(pilot, scr, "anthropic")
                await settled("#creds-anthropic-key")
            for plat in ("bedrock", "kiro", "foundry", "fireworks", "google", "openai", "openrouter", "perplexity", "xai"):
                await press_mode(pilot, scr, plat)
                await settled(scr._FOCUS[plat])
            await press_mode(pilot, scr, "paste")
            await press_mode(pilot, scr, "workhome")
            await settled(scr._FOCUS["workhome"])
            body = scr.query_one("#creds-body")
            assert await wait_until(pilot, lambda: body.scroll_y == 0), (body.scroll_y, body.max_scroll_y, body.region, scr.query_one("#use-agents-antigravity-home").region)  # the header row of the table is visible
            scr.query_one("#btn-creds-cancel").press(); await pilot.pause()
    import json as _json
    saved_env = dict(os.environ)
    try:
        asyncio.run(check_settings_screen())
        asyncio.run(check_switch_visible())
    finally:
        os.environ.clear(); os.environ.update(saved_env)
    import json as _json
    oc = _json.loads(oc_cfg.read_text())
    assert oc["theme"] == "t" and "//" not in oc and oc["model"] == "maude-custom/qwen3-coder", oc
    assert oc["provider"]["zai-coding-plan"]["options"]["apiKey"] == "{env:ZHIPU_API_KEY}", oc
    mc = oc["provider"]["maude-custom"]
    assert mc["npm"] == "@ai-sdk/openai-compatible" and mc["options"] == {"baseURL": "https://llm.example/v1", "apiKey": "{file:~/.maude/opencode-key}"}, mc
    assert "qwen3-coder" in mc["models"] and "oc-secret" not in oc_cfg.read_text()
    assert (oc_cfg.parent / "opencode.json.maude-bak").is_file()
    assert (home / ".maude" / "opencode-key").read_text() == "oc-secret"
    (home / ".maude" / "opencode-key").unlink(); (home / ".maude" / "anthropic-key").unlink()
    # "Default to AWS Bedrock": only a flip of the box during this Save parks clauderc and switches the key off
    inactive_file = home / ".maude" / "clauderc.inactive"
    async def check_default_bedrock():
        akey_file = home / ".maude" / "anthropic-key"
        (home / ".aws").mkdir(exist_ok=True)
        (home / ".aws" / "credentials").write_text("[bedrock]\naws_access_key_id = A\n")
        maude.merge_clauderc({"ANTHROPIC_FOUNDRY_API_KEY": "fk", "CLAUDE_CODE_USE_FOUNDRY": "1"})
        maude.write_secret(akey_file, "sk-ant-b1")
        s = maude.load_settings(); s["anthropic_key_active"] = True; s["native_only_approved"] = True; maude.save_settings(s)
        # 0) BOTH files present when the screen opens (a stale clauderc.inactive next to an active Foundry setup): the
        #    box reads unchecked, and an unflipped Paste Save leaves clauderc, clauderc.inactive and the env untouched
        maude.write_clauderc({"CLAUDE_CODE_USE_BEDROCK": "1", "AWS_REGION": "us-west-2"}, inactive_file)
        flags = ("CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_FOUNDRY")
        env_before = {k: os.environ.get(k) for k in flags}
        rc_before, inactive_before = rc_file.read_text(), inactive_file.read_text()
        async with maude.MaudeApp().run_test(size=(140, 50)) as pilot:
            scr = await open_settings(pilot)
            cb = await wait_query(pilot, lambda: scr, "#creds-default-bedrock")
            await wait_until(pilot, lambda: cb.display)
            assert cb.display and cb.value is False and scr._default_bedrock_initial is False, (cb.display, cb.value)
            await save_and_close(pilot, scr)
        assert "CLAUDE_CODE_USE_FOUNDRY" in rc_file.read_text()  # the Foundry setup stays active
        assert rc_file.read_text() == rc_before and inactive_file.read_text() == inactive_before, "an unflipped Save must change no file"
        assert {k: os.environ.get(k) for k in flags} == env_before, "an unflipped Save must not change the environment"
        inactive_file.unlink()
        async with maude.MaudeApp().run_test(size=(140, 50)) as pilot:   # 1) box shown, not flipped: a plain Save keeps the key
            scr = await open_settings(pilot)
            cb = await wait_query(pilot, lambda: scr, "#creds-default-bedrock")
            await wait_until(pilot, lambda: cb.display and scr._default_bedrock_initial == cb.value)
            assert cb.display and cb.value is False and scr._default_bedrock_initial is False, (cb.display, cb.value)
            await save_and_close(pilot, scr)
        assert maude.load_settings()["anthropic_key_active"] is True and rc_file.exists() and not inactive_file.exists()
        async with maude.MaudeApp().run_test(size=(140, 50)) as pilot:   # 2) flipped to Bedrock: key off, clauderc parked, key kept
            scr = await open_settings(pilot)
            cb = await wait_query(pilot, lambda: scr, "#creds-default-bedrock")
            await wait_until(pilot, lambda: cb.display and scr._default_bedrock_initial == cb.value)
            cb.value = True
            await save_and_close(pilot, scr)
        assert maude.load_settings()["anthropic_key_active"] is False and akey_file.read_text() == "sk-ant-b1"
        assert inactive_file.exists() and not rc_file.exists() and maude.plat_claude_env().get("ANTHROPIC_API_KEY") != "sk-ant-b1"
        async with maude.MaudeApp().run_test(size=(140, 50)) as pilot:   # 3) shown as Bedrock; activate the key (box untouched)
            scr = await open_settings(pilot)
            cb = await wait_query(pilot, lambda: scr, "#creds-default-bedrock")
            await wait_until(pilot, lambda: cb.display and scr._default_bedrock_initial == cb.value)
            assert cb.display and cb.value is True and scr._default_bedrock_initial is True, (cb.display, cb.value)
            await press_mode(pilot, scr, "anthropic")
            scr.query_one("#creds-anthropic-use", Checkbox).value = True
            await save_and_close(pilot, scr)
        assert maude.load_settings()["anthropic_key_active"] is True and inactive_file.exists()
        async with maude.MaudeApp().run_test(size=(140, 50)) as pilot:   # 4) a Paste Save with the box still unflipped keeps the key
            scr = await open_settings(pilot)
            cb4 = await wait_query(pilot, lambda: scr, "#creds-default-bedrock")
            await wait_until(pilot, lambda: cb4.display and cb4.value is True and scr._default_bedrock_initial is True)
            await save_and_close(pilot, scr)
        assert maude.load_settings()["anthropic_key_active"] is True and inactive_file.exists() and not rc_file.exists()
    # Sandbox: API key mode works like on Windows/macOS (field and box enabled, no note), and the sandbox-only
    # "skip permission prompts" box (Claude Code bypassPermissions) is there, off by default, next to the Kiro box,
    # and when saved also merges permissions.defaultMode into ~/.claude/settings.json (other keys kept).
    async def check_sandbox_settings():
        akey_file, azure_rc = home / ".maude" / "anthropic-key", home / ".azure" / "clauderc"
        claude_settings = home / ".claude" / "settings.json"
        claude_settings.parent.mkdir(exist_ok=True)
        claude_settings.write_text(json.dumps({"statusLine": {"type": "command"}, "permissions": {"defaultMode": "auto"}}))
        s = maude.load_settings(); s["anthropic_key_active"] = True; maude.save_settings(s)
        maude.write_secret(akey_file, "sk-ant-stale")
        async with maude.MaudeApp().run_test(size=(140, 50)) as pilot:
            app = pilot.app
            await wait_table(pilot)
            maude.IS_WIN = False
            try:
                app.push_screen(maude.CredsEntryScreen())
                await wait_until(pilot, lambda: isinstance(app.screen, maude.CredsEntryScreen))
                scr = app.screen
                await wait_query(pilot, lambda: scr, "#btn-creds-save")
                await wait_ui_ready(pilot, scr)
                assert scr.mode == "workhome" and len(scr.query("#creds-pane-workhome Checkbox")) == 43
                byp = scr.query_one("#creds-bypass", Checkbox)
                assert byp.value is False and "Kiro" not in str(byp.label) and "Claude Code (bypassPermissions)" in str(byp.label)
                kiro = scr.query_one("#creds-kiro", Checkbox)
                assert kiro.value is False and "permissions.yaml" in str(kiro.label) and not scr.query("#creds-kiro-warn")
                byp.value = True
                await press_mode(pilot, scr, "anthropic")
                key, use = scr.query_one("#creds-anthropic-key"), scr.query_one("#creds-anthropic-use", Checkbox)
                assert not key.disabled and not use.disabled and use.value is True, (key.disabled, use.disabled, use.value)
                assert not scr.query("#creds-anthropic-note")
                assert not scr.query_one("#btn-creds-login", Button).disabled
                use.value = False
                scr.query_one("#btn-creds-save").press(); await pilot.pause()
                await wait_until(pilot, lambda: len(app.screen_stack) == 1)
                assert len(app.screen_stack) == 1, (app.screen_stack, str(scr.query_one("#creds-status").render()))
            finally:
                maude.IS_WIN = True
        assert maude.load_settings().get("anthropic_key_active") is False and akey_file.read_text() == "sk-ant-stale"
        assert maude.load_settings()["claude_bypass"] is True and maude.load_settings().get("kiro_allow_all") is False
        assert not (home / ".kiro").exists(), "the Claude box alone never writes the Kiro file"
        assert json.loads(claude_settings.read_text()) == {"statusLine": {"type": "command"},
                                                           "permissions": {"defaultMode": "bypassPermissions"}}
        assert not azure_rc.exists() and not rc_file.exists()
        # the Kiro box is there natively too: ticking it writes the managed file and warns, unticking removes it
        kf = home / ".kiro" / "settings" / "permissions.yaml"
        async with maude.MaudeApp().run_test(size=(140, 50)) as pilot:
            scr = await open_settings(pilot)
            assert not scr.query("#creds-bypass") and len(scr.query("#creds-pane-workhome Checkbox")) == 42
            scr.query_one("#creds-kiro", Checkbox).value = True
            scr.query_one("#btn-creds-save").press(); await pilot.pause()
            await wait_until(pilot, lambda: len(pilot.app.screen_stack) == 1)
            assert kf.read_text() == maude.KIRO_RULES and maude.load_settings().get("kiro_allow_all") is True
            assert "--trust-all-tools" in maude.tool_command("Kiro CLI", "auto", False, True)
            assert not maude.claude_bypass_on(maude.load_settings(), "windows"), "Claude bypass is never native"
            scr = await open_settings(pilot)
            assert scr.query_one("#creds-kiro", Checkbox).value is True
            scr.query_one("#creds-kiro", Checkbox).value = False
            scr.query_one("#btn-creds-save").press(); await pilot.pause()
            await wait_until(pilot, lambda: len(pilot.app.screen_stack) == 1)
            assert not kf.exists() and maude.load_settings().get("kiro_allow_all") is False
        akey_file.unlink()
        s = maude.load_settings(); s.pop("anthropic_key_active", None); s.pop("claude_bypass", None); maude.save_settings(s)
        claude_settings.unlink()
    asyncio.run(check_sandbox_settings())
    saved_env = dict(os.environ)
    try:
        asyncio.run(check_default_bedrock())
    finally:
        os.environ.clear(); os.environ.update(saved_env)
        for f in (home / ".aws" / "credentials", rc_file, inactive_file, home / ".maude" / "anthropic-key"):
            if f.exists():
                f.unlink()
        s = maude.load_settings(); s.pop("anthropic_key_active", None); maude.save_settings(s)
    # Parked on Bedrock (only clauderc.inactive), box shown checked and NOT flipped: a Save from Paste, Bedrock or Foundry
    # re-creates the active clauderc, which must be parked again (merged) so Bedrock stays effective and the box checked.
    async def check_parked_unflipped():
        azure = home / ".azure"
        (home / ".aws").mkdir(exist_ok=True)
        (home / ".aws" / "credentials").write_text("[bedrock]\naws_access_key_id = A\n")
        (home / ".aws" / "config").write_text("[profile bedrock]\nregion = us-west-2\n")
        s = maude.load_settings(); s["native_only_approved"] = True; maude.save_settings(s)

        async def run_case(mode, sandbox):
            rcp = (azure / "clauderc") if sandbox else rc_file
            inp = rcp.with_name("clauderc.inactive")
            for f in (rc_file, inactive_file, azure / "clauderc", azure / "clauderc.inactive"):
                if f.exists():
                    f.unlink()
            maude.write_clauderc({"CLAUDE_CODE_USE_BEDROCK": "1", "AWS_REGION": "us-west-2", "ANTHROPIC_FOUNDRY_API_KEY": "oldfk"}, inp)
            async with maude.MaudeApp().run_test(size=(140, 50)) as pilot:
                app = pilot.app
                await wait_table(pilot)
                try:
                    if sandbox:
                        maude.IS_WIN = False
                        app.push_screen(maude.CredsEntryScreen())
                        await wait_until(pilot, lambda: isinstance(app.screen, maude.CredsEntryScreen))
                        scr = app.screen
                        await wait_query(pilot, lambda: scr, "#btn-creds-save")
                        await wait_ui_ready(pilot, scr)
                    else:
                        scr = await open_settings(pilot)
                    cb = await wait_query(pilot, lambda: scr, "#creds-default-bedrock")
                    await wait_until(pilot, lambda: cb.display and cb.value is True and scr._parked_at_open)
                    assert cb.value is True and scr._parked_at_open and scr._default_bedrock_initial, (mode, sandbox)
                    pastes = {"paste": "export AWS_REGION=eu-west-1\n",
                              "paste_foundry": "export CLAUDE_CODE_USE_FOUNDRY=1\nexport ANTHROPIC_FOUNDRY_BASE_URL=https://p.example/anthropic\nexport ANTHROPIC_FOUNDRY_API_KEY=pk\n",
                              "paste_other": "export OPENAI_API_KEY=oa\n", "paste_key": "export ANTHROPIC_API_KEY=sk-ant-pasted\n"}
                    if mode in pastes:
                        await press_mode(pilot, scr, "paste")
                        scr.query_one("#creds-text").text = pastes[mode]
                    elif mode == "bedrock":
                        await press_mode(pilot, scr, "bedrock")
                        scr.query_one("#creds-aws-key").value = "AKIAXX"; scr.query_one("#creds-aws-secret").value = "sec"
                    else:
                        await press_mode(pilot, scr, "foundry")
                        scr.query_one("#creds-foundry-url").value = "https://new.example/anthropic"; scr.query_one("#creds-foundry-key").value = "newfk"
                    scr.query_one("#btn-creds-save").press(); await pilot.pause()
                    await wait_until(pilot, lambda: len(app.screen_stack) == 1)
                    assert len(app.screen_stack) == 1, (mode, sandbox, str(scr.query_one("#creds-status").render()))
                    # ended parked: no active file, the saved values merged into the parked one, the reader says Bedrock
                    assert not rcp.exists() and inp.exists(), (mode, sandbox, rcp.exists(), inp.exists())
                    parked = maude.read_clauderc(inp)
                    assert parked.get("CLAUDE_CODE_USE_BEDROCK") == "1" and maude.bedrock_parked_state() is True, (mode, sandbox, parked)
                    if mode == "paste":
                        assert parked.get("AWS_REGION") == "eu-west-1", parked
                    elif mode == "paste_foundry":
                        assert parked.get("CLAUDE_CODE_USE_FOUNDRY") == "1" and parked.get("ANTHROPIC_FOUNDRY_API_KEY") == "pk", parked
                    elif mode == "paste_other":
                        assert parked.get("OPENAI_API_KEY") == "oa", parked   # everything pasted goes dormant with the rest
                    elif mode == "paste_key":
                        assert parked.get("ANTHROPIC_API_KEY") == "sk-ant-pasted", parked
                    elif mode == "bedrock":
                        assert parked.get("AWS_ACCESS_KEY_ID") == "AKIAXX", parked
                    else:
                        assert parked.get("ANTHROPIC_FOUNDRY_API_KEY") == "newfk", parked
                    if mode == "paste_key":   # the pasted selector is not kept alive in this process once it is parked
                        assert os.environ.get("ANTHROPIC_API_KEY") != "sk-ant-pasted", "pasted key still in os.environ"
                    if mode.startswith("paste") or mode == "foundry":   # the user is told the saved values are dormant
                        await wait_until(pilot, lambda: any("Bedrock stays the default" in n.message for n in app._notifications))
                        assert any("Bedrock stays the default" in n.message for n in app._notifications), (mode, list(app._notifications))
                    if not sandbox:  # Bedrock is what Claude Code gets, not "no backend" and not the Foundry endpoint
                        e = maude.plat_claude_env()
                        assert e.get("CLAUDE_CODE_USE_BEDROCK") == "1" and e.get("ANTHROPIC_BASE_URL") != "https://new.example/anthropic", (mode, e)
                finally:
                    maude.IS_WIN = True
            if not sandbox:  # reopening: still shown as the Bedrock default
                async with maude.MaudeApp().run_test(size=(140, 50)) as pilot:
                    scr = await open_settings(pilot)
                    cb = await wait_query(pilot, lambda: scr, "#creds-default-bedrock")
                    await wait_until(pilot, lambda: cb.display and cb.value is True)
                    assert cb.value is True and scr._parked_at_open, mode
                    scr.query_one("#btn-creds-cancel").press(); await pilot.pause()
                    await wait_until(pilot, lambda: len(pilot.app.screen_stack) == 1)

        for mode in ("paste", "paste_foundry", "paste_other", "paste_key", "bedrock", "foundry"):
            await run_case(mode, False)
        await run_case("paste", True)     # the same with the sandbox paths (~/.azure/clauderc)
        await run_case("foundry", True)
    saved_env = dict(os.environ)
    try:
        asyncio.run(check_parked_unflipped())
    finally:
        os.environ.clear(); os.environ.update(saved_env)
        for f in (home / ".aws" / "credentials", home / ".aws" / "config", rc_file, inactive_file,
                  home / ".azure" / "clauderc", home / ".azure" / "clauderc.inactive"):
            if f.exists():
                f.unlink()
    # Both files present when the screen opens, box NOT flipped, an empty Save: nothing may change. And the box flip is
    # applied from the Anthropic and OpenCode panes too (it used to be dropped there).
    async def check_unflipped_and_flip_panes():
        (home / ".aws").mkdir(exist_ok=True)
        (home / ".aws" / "credentials").write_text("[bedrock]\naws_access_key_id = A\n")
        (home / ".aws" / "config").write_text("[profile bedrock]\nregion = us-west-2\n")
        s = maude.load_settings(); s["native_only_approved"] = True; s.pop("anthropic_key_active", None); maude.save_settings(s)
        flags = ("CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_FOUNDRY")
        parked_vals = {"CLAUDE_CODE_USE_BEDROCK": "1", "AWS_REGION": "us-west-2", "ANTHROPIC_FOUNDRY_API_KEY": "oldfk"}

        def reset_files():
            for f in (rc_file, inactive_file):
                if f.exists():
                    f.unlink()

        async def empty_save(active_vals, expect_checked, expect_parked_at_open, paste=""):
            reset_files()
            maude.write_clauderc(parked_vals, inactive_file)
            maude.write_clauderc(active_vals, rc_file)
            before = (rc_file.read_text(), inactive_file.read_text(), {k: os.environ.get(k) for k in flags})
            async with maude.MaudeApp().run_test(size=(140, 50)) as pilot:
                scr = await open_settings(pilot)
                cb = await wait_query(pilot, lambda: scr, "#creds-default-bedrock")
                await wait_until(pilot, lambda: cb.display and cb.value is expect_checked)
                assert cb.value is expect_checked and scr._parked_at_open is expect_parked_at_open, (active_vals, cb.value, scr._parked_at_open)
                if paste:
                    await press_mode(pilot, scr, "paste")
                    scr.query_one("#creds-text").text = paste
                await save_and_close(pilot, scr)
            after = (rc_file.read_text(), inactive_file.read_text(), {k: os.environ.get(k) for k in flags})
            assert after == before, ("an empty Save changed something", active_vals, before, after)

        await empty_save({"ANTHROPIC_BASE_URL": "https://my.proxy/v1", "ANTHROPIC_API_KEY": "k"}, False, False)  # custom endpoint is active
        await empty_save({"ANTHROPIC_API_KEY": "sk-ant-direct"}, False, False)                                   # a direct key is active
        await empty_save({"AWS_REGION": "eu-west-1"}, True, True)                                                # only a non-backend variable
        # a Paste whose content equals the active file changes nothing, so nothing is re-parked
        await empty_save({"AWS_REGION": "eu-west-1"}, True, True, paste="export AWS_REGION=eu-west-1\n")
        # Bedrock flag + key in the active file: Bedrock wins (it drops the key), still parked, an empty Save changes nothing
        await empty_save({"CLAUDE_CODE_USE_BEDROCK": "1", "ANTHROPIC_API_KEY": "sk-ant-x"}, True, True)
        # flip on the Anthropic pane: Foundry active (no .inactive), box unchecked -> tick it, Save -> parked, key switched off
        reset_files()
        maude.write_clauderc({"CLAUDE_CODE_USE_FOUNDRY": "1", "ANTHROPIC_FOUNDRY_API_KEY": "fk", "CLAUDE_CODE_USE_BEDROCK": "0"}, rc_file)
        maude.write_secret(home / ".maude" / "anthropic-key", "sk-ant-flip")
        s = maude.load_settings(); s["anthropic_key_active"] = False; maude.save_settings(s)
        async with maude.MaudeApp().run_test(size=(140, 50)) as pilot:
            app = pilot.app
            scr = await open_settings(pilot)
            cb = await wait_query(pilot, lambda: scr, "#creds-default-bedrock")
            await wait_until(pilot, lambda: cb.display)
            assert cb.value is False
            await press_mode(pilot, scr, "anthropic")
            scr.query_one("#creds-anthropic-use", Checkbox).value = True    # tick "Use this API key" AND flip to Bedrock
            cb.value = True
            await save_and_close(pilot, scr)
            await wait_until(pilot, lambda: any("API key is saved but not in use" in n.message for n in app._notifications))
            assert any("Bedrock is the default; the API key is saved but not in use" in n.message for n in app._notifications), list(app._notifications)
        assert inactive_file.exists() and not rc_file.exists(), "the flip from the Anthropic pane was dropped"
        assert maude.load_settings().get("anthropic_key_active") is False and (home / ".maude" / "anthropic-key").read_text() == "sk-ant-flip"
        # flip on the Custom tab: parked (box checked) -> untick it, Save with empty OpenCode fields -> restored
        async with maude.MaudeApp().run_test(size=(140, 50)) as pilot:
            scr = await open_settings(pilot)
            cb = await wait_query(pilot, lambda: scr, "#creds-default-bedrock")
            await wait_until(pilot, lambda: cb.display and cb.value is True)
            await press_mode(pilot, scr, "custom")
            for i in ("#creds-oc-url", "#creds-oc-model", "#creds-oc-key"):
                scr.query_one(i).value = ""
            cb.value = False
            await save_and_close(pilot, scr)
        assert rc_file.exists() and not inactive_file.exists(), "the flip from the Custom tab was dropped"
        assert "CLAUDE_CODE_USE_FOUNDRY" in rc_file.read_text()
        # The same flips with the sandbox flags (paths under ~/.azure; only this screen runs as the sandbox)
        azure = home / ".azure"
        arc, ain = azure / "clauderc", azure / "clauderc.inactive"

        async def sandbox_flip(pane, to_checked):
            for f in (rc_file, inactive_file, arc, ain):
                if f.exists():
                    f.unlink()
            for k in flags:
                os.environ.pop(k, None)
            if to_checked:   # Foundry active, no .inactive: tick the box
                maude.write_clauderc({"CLAUDE_CODE_USE_FOUNDRY": "1", "ANTHROPIC_FOUNDRY_API_KEY": "fk"}, arc)
            else:            # parked: untick the box
                maude.write_clauderc(parked_vals, ain)
            async with maude.MaudeApp().run_test(size=(140, 50)) as pilot:
                app = pilot.app
                await wait_table(pilot)
                maude.IS_WIN = False
                try:
                    app.push_screen(maude.CredsEntryScreen())
                    await wait_until(pilot, lambda: isinstance(app.screen, maude.CredsEntryScreen))
                    scr = app.screen
                    await wait_query(pilot, lambda: scr, "#btn-creds-save")
                    cb = await wait_query(pilot, lambda: scr, "#creds-default-bedrock")
                    await wait_until(pilot, lambda: cb.display and cb.value is (not to_checked))
                    await press_mode(pilot, scr, pane)
                    cb.value = to_checked
                    scr.query_one("#btn-creds-save").press(); await pilot.pause()
                    await wait_until(pilot, lambda: len(app.screen_stack) == 1)
                    assert len(app.screen_stack) == 1, (pane, to_checked, str(scr.query_one("#creds-status").render()))
                    if to_checked:
                        assert ain.exists() and not arc.exists(), (pane, "the sandbox flip to Bedrock was dropped")
                    else:
                        assert arc.exists() and not ain.exists(), (pane, "the sandbox flip to Foundry was dropped")
                finally:
                    maude.IS_WIN = True

        await sandbox_flip("anthropic", True)
        await sandbox_flip("custom", True)
        await sandbox_flip("anthropic", False)
        await sandbox_flip("custom", False)
        # L1: the park fails after the box was flipped to Bedrock -> the Anthropic key must stay ON, error shown
        for f in (rc_file, inactive_file):
            if f.exists():
                f.unlink()
        maude.write_clauderc({"CLAUDE_CODE_USE_FOUNDRY": "1", "ANTHROPIC_FOUNDRY_API_KEY": "fk",
                              "ANTHROPIC_BASE_URL": "https://l1.example/v1"}, rc_file)
        os.environ["ANTHROPIC_BASE_URL"] = "https://l1.example/v1"   # Maude's copy: must survive a failed park
        os.environ.pop("CLAUDE_CODE_USE_BEDROCK", None)
        env_before = dict(os.environ)
        maude.write_secret(home / ".maude" / "anthropic-key", "sk-ant-keep")
        s = maude.load_settings(); s["anthropic_key_active"] = True; maude.save_settings(s)
        real_park = maude.park_clauderc

        def failing_park(park):
            raise OSError("boom-park")
        maude.park_clauderc = failing_park
        try:
            async with maude.MaudeApp().run_test(size=(140, 50)) as pilot:
                scr = await open_settings(pilot)
                cb = await wait_query(pilot, lambda: scr, "#creds-default-bedrock")
                await wait_until(pilot, lambda: cb.display)
                cb.value = True
                scr.query_one("#btn-creds-save").press(); await pilot.pause()
                await wait_until(pilot, lambda: "boom-park" in str(scr.query_one("#creds-status").render()))
                assert "boom-park" in str(scr.query_one("#creds-status").render()), "no error shown for the failed park"
                assert len(pilot.app.screen_stack) == 2, "the modal must stay open after a failed park"
                assert maude.load_settings().get("anthropic_key_active") is True, "a failed park switched the key off"
                assert rc_file.exists() and not inactive_file.exists()
                assert dict(os.environ) == env_before, "a failed park changed os.environ"
        finally:
            maude.park_clauderc = real_park
            os.environ.pop("ANTHROPIC_BASE_URL", None)
        # N9: the park works but switching the key off fails -> _PartialSave message, no "Could not save" prefix
        for f in (rc_file, inactive_file):
            if f.exists():
                f.unlink()
        maude.write_clauderc({"CLAUDE_CODE_USE_FOUNDRY": "1", "ANTHROPIC_FOUNDRY_API_KEY": "fk"}, rc_file)
        s = maude.load_settings(); s["anthropic_key_active"] = True; maude.save_settings(s)
        real_apply = maude.apply_anthropic_key

        def failing_apply(k, a):
            raise OSError("boom-key")
        maude.apply_anthropic_key = failing_apply
        try:
            async with maude.MaudeApp().run_test(size=(140, 50)) as pilot:
                scr = await open_settings(pilot)
                cb = await wait_query(pilot, lambda: scr, "#creds-default-bedrock")
                await wait_until(pilot, lambda: cb.display)
                cb.value = True
                scr.query_one("#btn-creds-save").press(); await pilot.pause()
                await wait_until(pilot, lambda: "boom-key" in str(scr.query_one("#creds-status").render()))
                st = str(scr.query_one("#creds-status").render())
                assert "still in use" in st and "Could not save" not in st, st
                assert inactive_file.exists() and not rc_file.exists(), "the park should have been applied"
                assert maude.load_settings().get("anthropic_key_active") is True
                assert len(pilot.app.screen_stack) == 2
        finally:
            maude.apply_anthropic_key = real_apply
        # a duplicate of the saved key in the parked file is dropped on the flip (N2), the rest of it is kept
        for f in (rc_file, inactive_file):
            if f.exists():
                f.unlink()
        for v in flags:   # the env the earlier park left behind would make the box start checked
            os.environ.pop(v, None)
        maude.write_clauderc({"CLAUDE_CODE_USE_FOUNDRY": "1", "ANTHROPIC_FOUNDRY_API_KEY": "fk", "ANTHROPIC_API_KEY": "sk-ant-keep"}, rc_file)
        s = maude.load_settings(); s["anthropic_key_active"] = True; maude.save_settings(s)
        async with maude.MaudeApp().run_test(size=(140, 50)) as pilot:
            scr = await open_settings(pilot)
            cb = await wait_query(pilot, lambda: scr, "#creds-default-bedrock")
            await wait_until(pilot, lambda: cb.display)
            cb.value = True
            await save_and_close(pilot, scr)
        pv = maude.read_clauderc(inactive_file)
        assert "ANTHROPIC_API_KEY" not in pv and pv.get("CLAUDE_CODE_USE_FOUNDRY") == "1", (pv, inactive_file.exists(), rc_file.exists(), inactive_file)
        assert maude.load_settings().get("anthropic_key_active") is False
        # _park_for_bedrock: pops Maude's copy of a parked selector, keeps one the user's environment had at startup
        for f in (rc_file, inactive_file):
            if f.exists():
                f.unlink()
        maude.write_clauderc({"ANTHROPIC_BASE_URL": "https://maude.example", "ANTHROPIC_API_KEY": "kk", "AWS_REGION": "r"}, rc_file)
        os.environ["ANTHROPIC_BASE_URL"] = "https://maude.example"
        os.environ["ANTHROPIC_API_KEY"] = "kk"
        real_amb = maude._AMBIENT_AT_START
        maude._AMBIENT_AT_START = {"ANTHROPIC_API_KEY": "kk"}   # the user had this one before Maude started
        try:
            maude.CredsEntryScreen._park_for_bedrock()
        finally:
            maude._AMBIENT_AT_START = real_amb
        assert "ANTHROPIC_BASE_URL" not in os.environ, "Maude's own copy should be popped"
        assert os.environ.get("ANTHROPIC_API_KEY") == "kk", "the user's own value must stay"
        assert inactive_file.exists() and not rc_file.exists()
        os.environ.pop("ANTHROPIC_API_KEY", None)
        # S1: the reload exit (42) leaves the snapshot of the user's own selectors for the reloaded process
        os.environ.pop(maude._AMBIENT_ENV_VAR, None)
        real_amb = maude._AMBIENT_AT_START
        maude._AMBIENT_AT_START = {"ANTHROPIC_BASE_URL": "https://users.example"}
        try:
            async with maude.MaudeApp().run_test(size=(140, 50)) as pilot:
                app = pilot.app
                await wait_table(pilot)
                exits = []
                app.exit = lambda *a, **k: exits.append(a[0] if a else None)
                app.push_screen = lambda screen, cb=None: cb(True)   # "Update Maude" finished with Reload
                assert maude._AMBIENT_ENV_VAR not in os.environ
                app.btn_update()
                assert exits == [42], exits
                assert json.loads(os.environ[maude._AMBIENT_ENV_VAR]) == {"ANTHROPIC_BASE_URL": "https://users.example"}
            assert maude._load_ambient_snapshot(dict(os.environ)) == {"ANTHROPIC_BASE_URL": "https://users.example"}
        finally:
            maude._AMBIENT_AT_START = real_amb
            os.environ.pop(maude._AMBIENT_ENV_VAR, None)
        # L2: everything applied, then the native-only step fails -> the message says what was saved and what was not
        for f in (rc_file, inactive_file):
            if f.exists():
                f.unlink()
        s = maude.load_settings(); s["anthropic_key_active"] = False; maude.save_settings(s)
        maude.write_clauderc({"CLAUDE_CODE_USE_FOUNDRY": "1", "ANTHROPIC_FOUNDRY_API_KEY": "fk"}, rc_file)
        for v in flags:
            os.environ.pop(v, None)
        real_save = maude.save_settings
        maude.save_settings = lambda d: False
        try:
            async with maude.MaudeApp().run_test(size=(140, 50)) as pilot:
                scr = await open_settings(pilot)
                cb = await wait_query(pilot, lambda: scr, "#creds-default-bedrock")
                await wait_until(pilot, lambda: cb.display)
                cb.value = True
                scr.query_one("#use-agents-crush-work", Checkbox).value = True
                scr.query_one("#btn-creds-save").press(); await pilot.pause()
                await wait_until(pilot, lambda: "were saved" in str(scr.query_one("#creds-status").render()))
                st = str(scr.query_one("#creds-status").render())
                assert "other changes were saved" in st and "Work/Home ticks" in st, st
                assert inactive_file.exists() and not rc_file.exists(), "the Bedrock flip should have been applied"
                assert len(pilot.app.screen_stack) == 2
        finally:
            maude.save_settings = real_save
    saved_env = dict(os.environ)
    try:
        asyncio.run(check_unflipped_and_flip_panes())
    finally:
        os.environ.clear(); os.environ.update(saved_env)
        for f in (home / ".aws" / "credentials", home / ".aws" / "config", rc_file, inactive_file, home / ".maude" / "anthropic-key"):
            if f.exists():
                f.unlink()
        s = maude.load_settings(); s.pop("anthropic_key_active", None); maude.save_settings(s)
    # Setup Git(hub) and To Github are on natively: the wizard opens with the native titles, the push screen
    # opens (hint while gh is not authenticated), and nothing talks to GitHub or the real ~/.ssh.
    old_pt, old_auth = maude.plat_tool, maude.gh_is_authed
    maude.plat_tool = lambda n: "C:/fake/" + n + ".exe"   # git and gh "installed": no offer, no suspend
    maude.gh_is_authed = lambda: False
    async def check_git_screens():
        async with maude.MaudeApp().run_test(size=(140, 45)) as pilot:
            app = pilot.app
            await pilot.pause()
            await wait_table(pilot)
            app.query_one("#btn-github").press(); await pilot.pause(); await pilot.pause()
            await wait_until(pilot, lambda: isinstance(app.screen, maude.GitSetupWizard))
            assert isinstance(app.screen, maude.GitSetupWizard), app.screen
            from textual.widgets import Label
            title = await wait_query(pilot, lambda: app.screen, "#wiz-title")
            await wait_until(pilot, lambda: "Step 1 of 4" in str(title.render()))
            assert "Step 1 of 4" in str(app.screen.query_one("#wiz-title", Label).render())
            assert maude.GitSetupWizard.NATIVE_STEP_TITLES[3].endswith("Git Config & Signing")
            assert "Keychain" not in app.screen._title(3)
            (await wait_query(pilot, lambda: app.screen, "#wiz-cancel")).press(); await pilot.pause(); await pilot.pause()
            await wait_until(pilot, lambda: len(app.screen_stack) == 1)
            assert len(app.screen_stack) == 1, app.screen_stack
            table = await wait_table(pilot)
            table.move_cursor(row=table.row_count - 1); await pilot.pause()
            (await wait_query(pilot, lambda: app, "#btn-togithub")).press(); await pilot.pause(); await pilot.pause()
            await wait_until(pilot, lambda: isinstance(app.screen, maude.PushToGithubScreen))
            assert isinstance(app.screen, maude.PushToGithubScreen), app.screen
            help_ = await wait_query(pilot, lambda: app.screen, "#push-help")
            await wait_until(pilot, lambda: "not authenticated" in str(help_.render()))
            assert "not authenticated" in str(app.screen.query_one("#push-help", Label).render())
            (await wait_query(pilot, lambda: app.screen, "#btn-push-cancel")).press(); await pilot.pause()
            await wait_until(pilot, lambda: len(app.screen_stack) == 1)
            assert len(app.screen_stack) == 1, app.screen_stack
    try:
        asyncio.run(check_git_screens())
    finally:
        maude.plat_tool, maude.gh_is_authed = old_pt, old_auth
    # Native credential gate: `claude auth status` runs off the UI thread; only an explicit "not logged in" shows
    # the screen, and Cancel still opens the project.
    import time as _time
    old_cfg, old_status, old_open = maude.credentials_configured, maude.claude_login_status, maude.MaudeApp._launch_project_now
    maude.credentials_configured = lambda: False
    def slow_status(*a, **k):
        _time.sleep(0.4)
        return False
    maude.claude_login_status = slow_status
    async def check_gate():
        opened = []
        async with maude.MaudeApp().run_test(size=(140, 45)) as pilot:
            app = pilot.app
            await pilot.pause()
            app._launch_project_now = lambda path, fresh=None: opened.append(path)
            t0 = _time.perf_counter()
            app._launch_project(proj)
            assert _time.perf_counter() - t0 < 0.2, "the UI thread must not wait for claude auth status"
            assert not opened
            await wait_until(pilot, lambda: isinstance(app.screen, maude.CredsEntryScreen))
            assert isinstance(app.screen, maude.CredsEntryScreen), app.screen
            # slow CI runners: the screen is pushed before its children are mounted
            await wait_ui_ready(pilot, app.screen)
            (await wait_query(pilot, lambda: app.screen, "#btn-creds-cancel")).press(); await pilot.pause(); await pilot.pause()
            await wait_until(pilot, lambda: opened)
            assert opened == [proj], opened  # Cancel on Windows/macOS still opens the project
            await wait_until(pilot, lambda: len(app.screen_stack) == 1)
            maude.claude_login_status = lambda *a, **k: None  # unknown answer: no screen at all
            opened.clear()
            app._launch_project(proj)
            await wait_until(pilot, lambda: opened)
            await pilot.pause()
            assert opened == [proj] and len(app.screen_stack) == 1, (opened, app.screen_stack)
    maude.save_settings(dict(MARK))  # the gate is about Claude Code, which the default restriction switches off here
    maude.save_tool("Claude Code")
    maude.save_project(proj, tag="home", agent="Claude Code", provider="login", model="opus")  # tagged: no Home/Work question
    try:
        asyncio.run(check_gate())
    finally:
        maude.save_settings(dict(MARK))
        maude.credentials_configured, maude.claude_login_status = old_cfg, old_status    # Missing non-Claude tool: install offered (declined here), nothing is run, TUI gets control back.
    calls.clear()
    asked = []
    mx.find_tool = lambda b, *a, **k: None
    import builtins; builtins.input = lambda q="": asked.append(q) or "n"
    OP(proj, "opus", tool="OpenCode", provider="openai")   # (the OpenAI key was saved by the Settings test)
    assert calls == [] and any("Install Bun now" in q for q in asked), (calls, asked)
    # M2: a model label that looks like markup never crashes compose or the Model column (labels are rich Text).
    from textual.widgets import RadioButton as _RB, Checkbox as _CB
    real_am = maude.agent_models
    maude.agent_models = lambda a, cfg=None, provider="", custom_model="": [("auto", "auto"), ("[/x]", "m1"), ("[b]y", "m2")]
    async def check_markup():
        async with maude.MaudeApp().run_test(size=(120, 35)) as pilot:
            app = pilot.app
            shown = lambda: [str(b.label) for b in app.query_one("#model-select").query(_RB) if b.display]
            await wait_until(pilot, lambda: shown() == ["auto", "[/x]", "[b]y"])
            assert shown() == ["auto", "[/x]", "[b]y"], shown()
    try:
        asyncio.run(check_markup())
    finally:
        maude.agent_models = real_am
    assert maude._clean_label("[/x]") == "" and maude._clean_label("ok") == "ok"
    # M3: the sidebar scrolls instead of clipping. At 80x24, 100x30 and 120x30 every picker, every button and the
    # toggles can be reached with the keyboard (Tab, arrows) and with the mouse (after scrolling).
    maude.save_settings(dict(MARK)); maude.save_tool("Kiro CLI")
    async def check_reach(size):
        async with maude.MaudeApp().run_test(size=size) as pilot:
            app = pilot.app
            await pilot.pause()
            sb = app.query_one("#sidebar")
            await wait_until(pilot, lambda: sb.virtual_size.height > 0 and app.query_one("#fresh-context").region.height > 0)
            assert sb.styles.overflow_y == "auto", sb.styles.overflow_y
            assert sb.max_scroll_x == 0, (size, "no horizontal clipping", sb.virtual_size, sb.size)
            def visible(w):
                return w.region.height > 0 and w.region.y >= sb.region.y and w.region.bottom <= sb.region.bottom
            # focusing a widget scrolls it into view
            for sel in ("#agent-select", "#provider-select", "#model-select", "#fresh-context"):
                w = app.query_one(sel); w.focus(); await pilot.pause()
                await wait_until(pilot, lambda: visible(w))
                assert visible(w), (size, sel, w.region, sb.region, sb.scroll_y)
            # arrows inside the radio sets move the cursor onto buttons that are scrolled into view
            for sel in ("#agent-select", "#provider-select", "#model-select"):
                rs = app.query_one(sel); rs.focus(); await pilot.pause()
                for _ in range(len([b for b in rs.query(_RB) if b.display])):
                    await pilot.press("down"); await pilot.pause()
                    cur = rs._nodes[rs._selected]
                    await wait_until(pilot, lambda: visible(cur))
                    assert visible(cur), (size, sel, cur.label, cur.region, sb.region)
            # Tab walks the whole sidebar; each focused widget in it is visible; Perplexity MCP is reached
            app.query_one("#projects-table").focus(); await pilot.pause()
            seen = []
            for _ in range(14):
                await pilot.press("tab"); await pilot.pause()
                f = app.focused
                if f is not None and sb in f.ancestors:
                    await wait_until(pilot, lambda: visible(f))
                    assert visible(f), (size, f.id, f.region, sb.region)
                    seen.append(f.id)
            assert {"agent-select", "provider-select", "model-select", "fresh-context"} <= set(seen), (size, seen)
            # mouse: scroll to the bottom, click a toggle that was clipped, scroll back, click an agent
            sb.scroll_end(animate=False); await pilot.pause()
            cb = app.query_one("#fresh-context", _CB)
            await wait_until(pilot, lambda: visible(cb))
            await pilot.click("#fresh-context"); await pilot.pause()
            await wait_until(pilot, lambda: cb.value)
            assert cb.value, (size, "click on a scrolled toggle")
            await pilot.click("#fresh-context"); await pilot.pause()
            await wait_until(pilot, lambda: not cb.value)
            sb.scroll_home(animate=False); await pilot.pause()
            # an agent the tag of the highlighted project allows (Kiro is Work only), other than the one shown
            tgt = next(a for a in maude.allowed_agents(app._tag, app._usage, app._custom) if a != app._tool)
            btn = app.query_one("#agent-select").query(_RB)[maude.AGENTS.index(tgt)]
            btn.scroll_visible(animate=False); await pilot.pause()  # one more row above Codex: at 80x24 it starts below the sidebar
            await wait_until(pilot, lambda: visible(btn))
            assert visible(btn), (size, btn.region, sb.region)
            await pilot.click(btn); await pilot.pause()
            await wait_until(pilot, lambda: app._tool == tgt)
            assert app._tool == tgt, (app._tool, tgt, app._tag)
    for size in ((80, 24), (100, 30), (120, 30), (120, 35)):
        asyncio.run(check_reach(size))
    # M4: the weekly agent update question is a Yes/No dialog before the TUI suspends. Yes is focused (Enter = Yes),
    # Escape = No; both record the time and tell open_project; not due -> no dialog.
    import contextlib, time
    maude.save_settings(dict(MARK)); maude.save_tool("Codex")
    assert "Codex" in mx.TOOL_INSTALL
    real_find, real_open = mx.find_tool, maude.open_project
    mx.find_tool = lambda b, *a, **k: "C:\\fake\\" + b  # the agent is installed
    got = []
    maude.open_project = lambda *a, **k: got.append(k.get("update_answer"))
    async def check_update_dialog(due, key, want_answer):
        maude.AGENT_UPDATES_FILE.unlink(missing_ok=True)
        if not due:
            maude.record_agent_update("Codex")
        got.clear()
        async with maude.MaudeApp().run_test(size=(140, 40)) as pilot:
            app = pilot.app
            await pilot.pause()
            await wait_table(pilot, 1)
            app.suspend = contextlib.nullcontext
            app._tool = "Codex"  # a project without a record shows Claude Code now, not the last global agent
            app._launch_project_now(proj)
            if not due:
                await wait_until(pilot, lambda: got)
                assert got == [None] and len(app.screen_stack) == 1, (got, app.screen_stack)
                return
            await wait_until(pilot, lambda: isinstance(app.screen, maude.AgentUpdateScreen))
            assert isinstance(app.screen, maude.AgentUpdateScreen) and not got, (app.screen, got)
            await wait_until(pilot, lambda: app.focused is not None and app.focused.id == "btn-yes")
            assert app.focused is not None and app.focused.id == "btn-yes", app.focused
            assert app.screen.query_one("#confirm-box").region.x > 0, "dialog must be centered"
            assert "Check for a Codex update? (never checked)" in str(app.screen.query_one("#confirm-title").render())
            await pilot.press(key); await pilot.pause()
            await wait_until(pilot, lambda: got)
            assert got == [want_answer] and len(app.screen_stack) == 1, (got, app.screen_stack)
            assert abs(maude.read_agent_updates().get("Codex", 0) - time.time()) < 60, maude.read_agent_updates()
    try:
        asyncio.run(check_update_dialog(True, "enter", True))
        asyncio.run(check_update_dialog(True, "escape", False))
        asyncio.run(check_update_dialog(False, "enter", None))
    finally:
        mx.find_tool, maude.open_project = real_find, real_open
        maude.AGENT_UPDATES_FILE.unlink(missing_ok=True)
    # Home/Work flow: one-time notice, New project dialog, change tag with t, the tag in the Features column.
    from textual.widgets import RadioSet, Input
    maude.save_settings({}); maude.save_tool("Claude Code")          # no markers: the migration and the notice run once
    real_login, maude.have_claude_login = maude.have_claude_login, lambda: True   # backend = claude.ai login -> Home
    async def check_tags():
        async with maude.MaudeApp().run_test(size=(140, 40)) as pilot:
            app = pilot.app
            await wait_until(pilot, lambda: isinstance(app.screen, maude.NoticeScreen))
            assert isinstance(app.screen, maude.NoticeScreen), app.screen
            (await wait_query(pilot, lambda: app.screen, "#btn-ok")).press()
            await wait_until(pilot, lambda: len(app.screen_stack) == 1)
            table = await wait_table(pilot, 3)
            assert maude.load_settings().get("workhome_notice") == 1 and maude.load_settings().get("projects_migrated") == 1
            tags = lambda: [str(table.get_row_at(i)[2]) for i in range(table.row_count) if list(table.rows)[i].value != "__sep__"]
            await wait_until(pilot, lambda: not any("Untagged" in t for t in tags()))
            assert all(t.endswith("Home") for t in tags()), tags()                     # existing projects were tagged, nobody asked
            # New project: Create stays disabled until Home or Work is chosen
            app.query_one("#btn-new").press()
            await wait_until(pilot, lambda: isinstance(app.screen, maude.NewProjectScreen))
            scr = app.screen
            scr.query_one("#new-input", Input).value = "tagtest"
            await pilot.pause()
            rs = scr.query_one("#new-tag", RadioSet)
            assert rs.pressed_index == -1 and scr.query_one("#btn-create").disabled
            list(rs.query("RadioButton"))[0].value = True   # a reserved Windows name is refused, the dialog stays open
            scr.query_one("#new-input", Input).value = "nul"
            await pilot.pause()
            scr.query_one("#btn-create").press()
            await pilot.pause()
            assert app.screen is scr and "nul" not in os.listdir(maude.PROJECTS_DIR)  # not .exists(): Windows answers True for the NUL device
            scr.query_one("#btn-cancel").press()
            await wait_until(pilot, lambda: len(app.screen_stack) == 1)
            # t on a project opens the tag dialog; Cancel changes nothing, Work sets it
            path = next(p for p in (proj,) if p.is_dir())
            app._select_project(path); await pilot.pause()
            await wait_until(pilot, lambda: app._selected_project() == path)
            before = maude.project_tag(path)
            await pilot.press("t")
            await wait_until(pilot, lambda: isinstance(app.screen, maude.HomeWorkScreen))
            app.screen.query_one("#btn-no").press()
            await wait_until(pilot, lambda: len(app.screen_stack) == 1)
            assert maude.project_tag(path) == before
            await pilot.press("t")
            await wait_until(pilot, lambda: isinstance(app.screen, maude.HomeWorkScreen))
            app.screen.query_one("#btn-work").press()
            await wait_until(pilot, lambda: maude.project_tag(path) == "work")
            assert maude.project_tag(path) == "work"
        async with maude.MaudeApp().run_test(size=(140, 40)) as pilot:   # second start: no notice again
            await wait_table(pilot, 3)
            await pilot.pause()
            assert len(pilot.app.screen_stack) == 1, pilot.app.screen_stack
    try:
        asyncio.run(check_tags())
    finally:
        maude.have_claude_login = real_login
    maude.save_settings(dict(MARK)); maude.save_tool("Claude Code")
    # Review blocker: after `t` (Work -> Home) the snapped choice is saved, so Open launches (no endless "not allowed" notice).
    maude.save_settings({**MARK, "usage": {"agents": {"Claude Code": {"home": True, "work": True}}}})
    maude.write_clauderc({"CLAUDE_CODE_USE_FOUNDRY": "1", "ANTHROPIC_FOUNDRY_BASE_URL": "https://f.example/anthropic",
                          "ANTHROPIC_FOUNDRY_API_KEY": "kk"})
    maude.save_project(proj, tag="work", agent="Claude Code", provider="foundry", model="opus")
    maude.creds_gate_precheck = lambda: False
    async def check_t_then_open():
        opened = []
        async with maude.MaudeApp().run_test(size=(140, 40)) as pilot:
            app = pilot.app
            table = await wait_table(pilot, 2)
            app._launch_project_now = lambda path, fresh=None: opened.append(path)
            app._select_project(proj)
            await wait_until(pilot, lambda: app._selected_project() == proj and app._provider == "foundry")
            assert app._provider == "foundry" and app._tag == "work", (app._provider, app._tag)
            await pilot.press("t")
            await wait_until(pilot, lambda: isinstance(app.screen, maude.HomeWorkScreen))
            (await wait_query(pilot, lambda: app.screen, "#btn-home")).press()
            await wait_until(pilot, lambda: maude.project_tag(proj) == "home")
            await wait_until(pilot, lambda: maude.load_projects()[maude._project_key(proj)].get("provider") == "anthropic")
            rec = maude.load_projects()[maude._project_key(proj)]
            assert rec["provider"] == "anthropic" and rec["agent"] == "Claude Code", rec          # the snapped choice is stored
            app._launch_project(proj)
            await wait_until(pilot, lambda: opened)
            assert opened == [proj] and len(app.screen_stack) == 1, (opened, app.screen_stack)   # Open launches
            # a Settings tick change snaps and stores the same way
            maude.save_settings({**maude.load_settings(), "usage": {"agents": {"Claude Code": {"home": True, "work": True}},
                                                                      "platforms": {"anthropic": {"home": False, "work": True}}}})
            opened.clear()
            app.apply_policy()
            await wait_until(pilot, lambda: not maude.valid_choice("home", "Claude Code", "anthropic", maude.load_usage(), maude.load_custom())[1] == "anthropic")
            rec = maude.load_projects()[maude._project_key(proj)]
            assert (rec["agent"], rec["provider"]) == (app._tool, app._provider) and (app._tool, app._provider) != ("Claude Code", "anthropic"), (rec, app._tool, app._provider)
            app._launch_project(proj)
            await pilot.pause()
            assert not [n for n in app._notifications if "not allowed for Home any more" in n.message], list(app._notifications)
    try:
        asyncio.run(check_t_then_open())
    finally:
        del maude.creds_gate_precheck
        maude.save_settings(dict(MARK))
        rc_file.unlink(missing_ok=True)
    # Review: a project that was NOT highlighted when the ticks changed: the first Open snaps and says so, the second launches.
    proj2 = proj.parent / "second"; proj2.mkdir(exist_ok=True)
    maude.save_settings({**MARK, "usage": {"agents": {"Claude Code": {"home": True, "work": True}}}})
    maude.write_clauderc({"CLAUDE_CODE_USE_FOUNDRY": "1", "ANTHROPIC_FOUNDRY_BASE_URL": "https://f.example/anthropic",
                          "ANTHROPIC_FOUNDRY_API_KEY": "kk", "CLAUDE_CODE_USE_BEDROCK": "1"})
    for pp in (proj, proj2):
        maude.save_project(pp, tag="work", agent="Claude Code", provider="foundry", model="opus")
    maude.creds_gate_precheck = lambda: False
    async def check_open_loop():
        opened = []
        async with maude.MaudeApp().run_test(size=(140, 40)) as pilot:
            app = pilot.app
            await wait_table(pilot, 2)
            app._launch_project_now = lambda path, fresh=None: opened.append(path)
            app._select_project(proj)
            await wait_until(pilot, lambda: app._selected_project() == proj and app._provider == "foundry")
            maude.save_settings({**maude.load_settings(), "usage": {"agents": {"Claude Code": {"home": True, "work": True}},
                                                                      "platforms": {"foundry": {"home": False, "work": False}}}})
            app.apply_policy()
            await pilot.pause()
            app._select_project(proj2)
            await wait_until(pilot, lambda: app._selected_project() == proj2)
            app._launch_project(proj2)
            await pilot.pause()
            assert not opened and any("not allowed for Work any more" in n.message for n in app._notifications), (opened, list(app._notifications))
            app._launch_project(proj2)
            await wait_until(pilot, lambda: opened)
            assert opened == [proj2], opened
    try:
        asyncio.run(check_open_loop())
    finally:
        del maude.creds_gate_precheck
        maude.save_settings(dict(MARK))
        rc_file.unlink(missing_ok=True)
    # Last launched: picker changes are not stored; Open launches the SHOWN choice and stores it (open_project).
    from textual.widgets import RadioButton
    pa, pb = proj, proj2
    maude.save_settings({**MARK, "usage": {"agents": {"Claude Code": {"home": True, "work": True}}}})
    for pp in (pa, pb):
        maude.save_project(pp, tag="home", agent="Claude Code", provider="login", model="opus")
    maude.creds_gate_precheck = lambda: False
    real_open2, real_oc, real_lb = maude.open_project, maude._open_claude, maude.launch_block
    maude._open_claude = lambda *a, **k: None   # nothing is started
    maude.launch_block = lambda *a, **k: ("", "")
    rec_of = lambda p: maude.load_projects()[maude._project_key(p)]
    async def check_last_launched():
        cwd0 = os.getcwd()
        async with maude.MaudeApp().run_test(size=(140, 40)) as pilot:
            app = pilot.app
            await wait_table(pilot, 2)
            app._select_project(pa)
            await wait_until(pilot, lambda: app._selected_project() == pa and app._model == "opus")
            other = next(i for _, i in app._model_entries if i not in ("opus",))
            btns = list(app.query_one("#model-select").query(RadioButton))
            await pilot.click(btns[[i for _, i in app._model_entries].index(other)]); await pilot.pause()
            assert await wait_until(pilot, lambda: app._model == other), (app._model, other)
            assert rec_of(pa)["model"] == "opus", rec_of(pa)          # a picker change is not stored
            app._select_project(pb)
            await wait_until(pilot, lambda: app._selected_project() == pb)
            app._select_project(pa)
            await wait_until(pilot, lambda: app._selected_project() == pa and app._model == "opus")
            assert app._model == "opus", app._model                    # back on A: the last launched choice
            btns = list(app.query_one("#model-select").query(RadioButton))
            await pilot.click(btns[[i for _, i in app._model_entries].index(other)]); await pilot.pause()
            assert await wait_until(pilot, lambda: app._model == other), (app._model, other)
            app._run_project = lambda path, fresh, ua: maude.open_project(  # no suspend() in a test; same call as the real one
                path, app._model, fresh=fresh, tool=app._tool, provider=app._provider, tag=maude.project_tag(path), update_answer=ua)
            app._launch_project(pa)                                    # Open launches the shown pickers
            await wait_until(pilot, lambda: rec_of(pa)["model"] == other)
            assert rec_of(pa)["model"] == other and rec_of(pb)["model"] == "opus", (rec_of(pa), rec_of(pb))
        os.chdir(cwd0)
    try:
        asyncio.run(check_last_launched())
    finally:
        maude.open_project, maude._open_claude, maude.launch_block = real_open2, real_oc, real_lb
        del maude.creds_gate_precheck
        maude.save_settings(dict(MARK))
    # First viable default: a project without a stored agent never gets the global last agent; a Foundry or Bedrock
    # backend stays first; a stored record is shown as it is.
    pn1, pn2 = proj.parent / "norec1", proj.parent / "norec2"
    for pp in (pn1, pn2):
        pp.mkdir(exist_ok=True)
    maude.save_settings({**MARK, "usage": {"agents": {"Claude Code": {"home": True, "work": True}}}})
    maude.save_tool("Kiro CLI")
    async def check_default_backend(rcvars, be):
        rc_file.unlink(missing_ok=True); maude.forget_project(pn1); maude.forget_project(pn2)
        maude.write_clauderc(rcvars)
        maude.save_project(pn2, tag="work")                                   # tagged, no agent
        async with maude.MaudeApp().run_test(size=(140, 40)) as pilot:
            app = pilot.app
            await wait_table(pilot, 2)
            for pp, tg in ((pn1, None), (pn2, "work")):
                app._select_project(pp)
                first = "foundry"   # default ticks: Claude Code + Foundry for Work and untagged   # the first allowed provider of the Provider column, whatever backend is in use
                await wait_until(pilot, lambda: app._selected_project() == pp and app._provider == first and app._tag == tg)
                assert (app._tool, app._provider, app._tag) == ("Claude Code", first, tg), (pp.name, app._tool, app._provider, app._tag)
            maude.save_project(pn2, agent="Claude Code", provider=be, model="opus")
            app._select_project(pn1); await wait_until(pilot, lambda: app._selected_project() == pn1)
            app._select_project(pn2)
            await wait_until(pilot, lambda: app._selected_project() == pn2 and app._provider == be)
            assert (app._tool, app._provider) == ("Claude Code", be), (app._tool, app._provider)   # the stored record
            # a blocked stored record shows the first VIABLE choice: the detected backend (Work), Own login (Home)
            maude.save_project(pn2, tag="work", agent="Claude Code", provider="xai", model="opus")   # Claude Code cannot use xai
            app._select_project(pn1); await wait_until(pilot, lambda: app._selected_project() == pn1)
            app._select_project(pn2)
            await wait_until(pilot, lambda: app._selected_project() == pn2 and app._provider == be)
            assert (app._tool, app._provider) == ("Claude Code", be), ("blocked Work record", app._tool, app._provider)
            for ag, pv in (("Claude Code", "foundry"), ("Codex", "xai")):   # Home does not allow Foundry; Codex cannot use xai
                maude.save_project(pn1, tag="home", agent=ag, provider=pv, model="auto")
                app._select_project(pn2); await wait_until(pilot, lambda: app._selected_project() == pn2)
                app._select_project(pn1)
                await wait_until(pilot, lambda: app._selected_project() == pn1 and app._tag == "home" and app._tool == ag and app._provider == ("anthropic" if ag == "Claude Code" else "openai"))
                assert (app._tool, app._provider) == (ag, "anthropic" if ag == "Claude Code" else "openai"), ("blocked Home record", ag, app._tool, app._provider)
    try:
        asyncio.run(check_default_backend({"CLAUDE_CODE_USE_FOUNDRY": "1", "ANTHROPIC_FOUNDRY_BASE_URL": "https://f.example/anthropic",
                                           "ANTHROPIC_FOUNDRY_API_KEY": "kk"}, "foundry"))
        asyncio.run(check_default_backend({"CLAUDE_CODE_USE_BEDROCK": "1"}, "bedrock"))
    finally:
        maude.forget_project(pn1); maude.forget_project(pn2)
        rc_file.unlink(missing_ok=True)
        maude.save_tool("Claude Code"); maude.save_settings(dict(MARK))
    # Kiro box with a permissions.yaml of the user: nothing is written, the tick is not stored.
    async def check_kiro_user_file():
        kf = home / ".kiro" / "settings" / "permissions.yaml"
        kf.parent.mkdir(parents=True, exist_ok=True)
        kf.write_text("rules:\n  - capability: read\n    effect: allow\n")
        mine = kf.read_text()
        async with maude.MaudeApp().run_test(size=(140, 45)) as pilot:
            app = pilot.app
            maude.IS_WIN = False  # the box exists in the sandbox view only
            try:
                scr = await open_settings(pilot)
                scr.query_one("#creds-kiro", Checkbox).value = True
                scr.query_one("#btn-creds-save").press(); await pilot.pause()
                await wait_until(pilot, lambda: len(app.screen_stack) == 1)
            finally:
                maude.IS_WIN = True
        assert kf.read_text() == mine and maude.load_settings().get("kiro_allow_all") is not True, maude.load_settings()
        kf.unlink()
    asyncio.run(check_kiro_user_file())
    maude.save_settings(dict(MARK)); maude.save_tool("Claude Code")
    # Project context menu (right click, m) and Rename.
    maude.save_settings({**MARK, "usage": {"agents": {"Claude Code": {"home": True, "work": True}}}})
    pm1, pm2 = proj.parent / "menu1", proj.parent / "menu2"
    pm1.mkdir(exist_ok=True); pm2.mkdir(exist_ok=True)
    maude.save_project(pm1, tag="home", agent="Claude Code", provider="login", model="opus")
    maude.creds_gate_precheck = lambda: False
    async def check_menu():
        opened = []
        async with maude.MaudeApp().run_test(size=(140, 40)) as pilot:
            app = pilot.app
            table = await wait_table(pilot, 5)
            app._launch_project_now = lambda path, fresh=None: opened.append(path)
            row_of = lambda p: [k.value for k in table.rows].index(str(p))
            menu = lambda: isinstance(app.screen, maude.ProjectMenuScreen)
            async def right_click(p):
                await pilot.click("#projects-table", offset=(5, row_of(p) + 2), button=3)
                await wait_until(pilot, menu)
                assert menu(), app.screen
            async def choose(oid):
                ol = app.screen.query_one("#pmenu")
                ol.highlighted = ol.get_option_index(oid)
                ol.action_select()
                await pilot.pause()
            # right click selects the row and opens the menu; a second right click on the highlighted row must not open the project
            await right_click(pm2)
            assert app._selected_project() == pm2
            assert [o.id for o in app.screen.query_one("#pmenu").options] == ["open", "home", "work", "rename", "delete"], "untagged: no Remove flag"
            await pilot.press("escape"); await wait_until(pilot, lambda: len(app.screen_stack) == 1)
            await right_click(pm2)
            await pilot.pause(0.3)
            assert not opened, opened
            await choose("work")
            await wait_until(pilot, lambda: maude.project_tag(pm2) == "work")
            assert maude.project_tag(pm2) == "work" and maude.load_projects()[maude._project_key(pm2)].get("agent"), maude.load_projects()
            # m opens it by keyboard; Remove flag drops the tag only
            await wait_until(pilot, lambda: len(app.screen_stack) == 1)
            await pilot.press("m"); await wait_until(pilot, menu)
            assert "unflag" in [o.id for o in app.screen.query_one("#pmenu").options]
            await choose("unflag")
            await wait_until(pilot, lambda: maude.project_tag(pm2) is None)
            rec = maude.load_projects()[maude._project_key(pm2)]
            assert maude.project_tag(pm2) is None and rec.get("agent") == "Claude Code" and rec.get("provider") == "foundry" and "tag" not in rec, rec  # Work with nothing known: first allowed agent and its first allowed provider, never the global last agent
            # Rename: bad names keep the dialog open, a good one moves the folder, the Claude history dir, the record
            maude.save_project(pm2, tag="work")
            enc = lambda p: __import__("re").sub(r"[^A-Za-z0-9]", "-", str(p))
            ch = home / ".claude" / "projects"
            (ch / enc(pm2)).mkdir(parents=True); (ch / enc(pm2) / "s.jsonl").write_text("{}")
            await wait_until(pilot, lambda: len(app.screen_stack) == 1)
            await right_click(pm2); await choose("rename")
            await wait_until(pilot, lambda: isinstance(app.screen, maude.RenameProjectScreen))
            scr = app.screen
            scr.query_one("#new-input").value = "menu1"
            scr.query_one("#btn-rename").press(); await pilot.pause()
            assert isinstance(app.screen, maude.RenameProjectScreen) and "exists" in str(scr.query_one("#rename-err").render()), "clash must keep the dialog open"
            scr.query_one("#new-input").value = "menu renamed"
            scr.query_one("#btn-rename").press()
            await wait_until(pilot, lambda: len(app.screen_stack) == 1)
            await wait_until(pilot, lambda: any("Renamed to" in x.message for x in app._notifications))
            toasts = [n.message for n in app._notifications]  # copy now: the 12 s toast can expire during the waits below
            new = proj.parent / "menu-renamed"
            await wait_until(pilot, lambda: new.is_dir())
            assert new.is_dir() and not pm2.exists()
            assert (ch / enc(new) / "s.jsonl").exists() and not (ch / enc(pm2)).exists()
            assert maude.project_tag(new) == "work" and maude.project_tag(pm2) is None
            await wait_until(pilot, lambda: app._selected_project() == new)
            assert app._selected_project() == new and not opened
            assert any("Other agents start a new session" in m for m in toasts), toasts
    try:
        asyncio.run(check_menu())
    finally:
        del maude.creds_gate_precheck
        maude.save_settings(dict(MARK))
    # A picker change for the highlighted project survives a repeated highlight of the same row (click in any
    # column, double-click, Enter) until another project is highlighted; Open, Enter and double-click launch the shown pickers.
    from textual.widgets import RadioButton
    pk_a, pk_b = proj.parent / "keep1", proj.parent / "keep2"
    for pp in (pk_a, pk_b):
        pp.mkdir(exist_ok=True)
    maude.save_settings({**MARK, "usage": {"agents": {"Claude Code": {"home": True, "work": True}, "Codex": {"home": True, "work": True}},
                                           "platforms": {"anthropic": {"home": True, "work": True}, "openai": {"home": True, "work": True}}}})
    maude.save_project(pk_a, tag="home", agent="Claude Code", provider="login", model="opus")
    maude.save_project(pk_b, tag="home", agent="Codex", provider="login", model="")
    maude.creds_gate_precheck = lambda: False
    real_lb2 = maude.launch_block
    maude.launch_block = lambda *a, **k: ("", "")
    async def check_picker_keep(how):
        launched = []
        async with maude.MaudeApp().run_test(size=(140, 40)) as pilot:
            app = pilot.app
            table = await wait_table(pilot, 3)
            app._launch_project_now = lambda path, fresh=None: launched.append((path, app._tool, app._provider))
            row_of = lambda p: [k.value for k in table.rows].index(str(p))
            app._select_project(pk_a)
            await wait_until(pilot, lambda: app._selected_project() == pk_a and app._tool == "Claude Code")
            btns = list(app.query_one("#agent-select").query(RadioButton))
            await pilot.click(btns[2]); await pilot.pause()                       # Codex
            assert await wait_until(pilot, lambda: app._tool == "Codex"), app._tool
            if how == "double":
                await pilot.click("#projects-table", offset=(5, row_of(pk_a) + 2), times=2)
            elif how == "click":
                await pilot.click("#projects-table", offset=(5, row_of(pk_a) + 2))
                await pilot.click("#projects-table", offset=(5, row_of(pk_a) + 2))
            elif how == "enter":
                table.focus(); await pilot.press("enter")
            elif how == "column":  # another column of the same row moves the cell cursor: a repeated RowHighlighted
                await pilot.click("#projects-table", offset=(table.size.width - 4, row_of(pk_a) + 2), times=2)
            await wait_until(pilot, lambda: launched, 2.0)
            await pilot.pause(0.3)
            assert app._tool == "Codex", (how, "shown agent flipped back", app._tool)
            assert launched and launched[-1][1] == "Codex", (how, launched)
            app._select_project(pk_b)                                              # another project: its own choice
            await wait_until(pilot, lambda: app._selected_project() == pk_b and app._tool == "Codex")
            app._select_project(pk_a)
            await wait_until(pilot, lambda: app._selected_project() == pk_a and app._tool == "Claude Code")
            assert app._tool == "Claude Code", app._tool                           # back on A: its saved choice
    try:
        for how in ("double", "click", "enter", "column") * 3:
            asyncio.run(check_picker_keep(how))
    finally:
        maude.launch_block = real_lb2
        del maude.creds_gate_precheck
        maude.save_settings(dict(MARK))
    # PICKS: a pick the user made for a project stays shown and is what launches until the USER moves to another project
    # (Settings closed, key saved, table rebuilt, refused open); only new ticks can snap it, with the warning.
    import contextlib
    pc = [proj.parent / n for n in ("pick1", "pick2", "pick3")]
    for pp in pc:
        pp.mkdir(exist_ok=True)
    PICK_USAGE = {**MARK, "usage": {"agents": {"Claude Code": {"home": True, "work": True}}}}
    def pick_reset():
        maude.save_settings(dict(PICK_USAGE))
        maude.platform_key_file("xai").unlink(missing_ok=True)
        for i, pp in enumerate(pc):  # fixed times: the first one (saved: Claude Code) is the lowest row; equal times on Windows made it random
            os.utime(pp, (1.7e9 + i, 1.7e9 + i))
            maude.save_project(pp, tag="home", agent="Claude Code", provider="login", model="opus")
        maude.save_project(pc[1], tag="home", agent="Codex", provider="login", model="auto")
    async def pick_session(body, real_block=True):
        launched = []
        real_lb3 = maude.launch_block
        if not real_block:
            maude.launch_block = lambda *a, **k: ("", "")
        maude.creds_gate_precheck = lambda: False
        try:
            async with maude.MaudeApp().run_test(size=(140, 40)) as pilot:
                app = pilot.app
                table = await wait_table(pilot, 4)
                app.suspend = lambda: contextlib.nullcontext()
                app._launch_project_now = lambda path, fresh=None: launched.append((app._tool, app._provider))
                rows = [k.value for k in table.rows]
                P = max(pc, key=lambda x: rows.index(str(x)))     # the lowest row: never row 0
                Q = next(x for x in pc if x != P)
                assert rows.index(str(P)) > 0
                async def go(path):
                    app._select_project(path)
                    await wait_until(pilot, lambda: app._selected_project() == path)
                    await pilot.pause(0.2)
                async def pick(agent, provider=None):
                    btns = list(app.query_one("#agent-select").query(RadioButton))
                    await pilot.click(btns[maude.AGENTS.index(agent)]); await pilot.pause()
                    assert await wait_until(pilot, lambda: app._tool == agent), (agent, app._tool)
                    if provider:
                        pb = list(app.query_one("#provider-select").query(RadioButton))
                        await pilot.click(pb[maude.PROVIDER_IDS.index(provider)]); await pilot.pause()
                        assert await wait_until(pilot, lambda: app._provider == provider), (provider, app._provider)
                async def click_row(path, times=1):
                    await pilot.click("#projects-table", offset=(5, [k.value for k in table.rows].index(str(path)) + 2), times=times)
                async def close_settings():
                    await wait_until(pilot, lambda: len(app.screen_stack) == 2)
                    await pilot.press("escape")
                    await wait_until(pilot, lambda: len(app.screen_stack) == 1)
                    await pilot.pause(0.3)
                await body(pilot, app, table, P, Q, launched, go, pick, click_row, close_settings)
        finally:
            maude.launch_block = real_lb3
            del maude.creds_gate_precheck
    async def pick_t1(pilot, app, table, P, Q, launched, go, pick, click_row, close_settings):
        await go(P); await pick("OpenCode", "xai")                     # no xAI key saved
        await click_row(P); await close_settings()                     # refused: Settings opens on the key page, Escape
        assert (app._tool, app._provider) == ("OpenCode", "xai"), ("t1 after Escape", app._tool, app._provider)
        assert not launched, launched
        kf = maude.platform_key_file("xai"); kf.parent.mkdir(parents=True, exist_ok=True); kf.write_text("k-fake\n"); kf.chmod(0o600)
        await click_row(P, times=2)
        await wait_until(pilot, lambda: launched, 3.0)
        assert launched and launched[-1] == ("OpenCode", "xai"), ("t1 launched", launched, app._tool)
    async def pick_t2(pilot, app, table, P, Q, launched, go, pick, click_row, close_settings):
        await go(P); await pick("Codex")
        app.query_one("#btn-creds").press(); await close_settings()
        assert app._tool == "Codex", ("t2 shown", app._tool)
        app.query_one("#btn-creds").press(); await close_settings()
        app._launch_project(P); await wait_until(pilot, lambda: launched, 3.0)
        assert launched and launched[-1][0] == "Codex", ("t2 launched", launched)
    async def pick_t3(pilot, app, table, P, Q, launched, go, pick, click_row, close_settings):
        app._launch_project_now = maude.MaudeApp._launch_project_now.__get__(app)   # the real one: it reaches open_project
        real_op = maude.open_project
        maude.open_project = lambda *a, **k: "xai"                      # refused: nothing saved, Settings page
        try:
            await go(P); await pick("OpenCode", "xai")
            await click_row(P); await close_settings()
        finally:
            maude.open_project = real_op
        assert (app._tool, app._provider) == ("OpenCode", "xai"), ("t3 shown", app._tool, app._provider)
        assert maude.load_projects()[maude._project_key(P)]["agent"] == "Claude Code", "an unlaunched pick must not be saved"
    async def pick_t4(pilot, app, table, P, Q, launched, go, pick, click_row, close_settings):
        await go(P); await pick("OpenCode", "xai")
        await go(Q)
        assert app._tool == maude.load_projects()[maude._project_key(Q)]["agent"], ("t4 other project", app._tool)
        await go(P)
        assert app._tool == "Claude Code", ("t4 back on the first: its saved choice", app._tool)
    async def pick_t5(pilot, app, table, P, Q, launched, go, pick, click_row, close_settings):
        await go(P); await pick("Codex")
        maude.save_settings({**PICK_USAGE, "usage": {"agents": {"Claude Code": {"home": True, "work": True}, "Codex": {"home": False, "work": False}}}})
        app.apply_policy(); await pilot.pause(0.3)
        assert app._tool != "Codex", ("t5 snapped", app._tool)
        assert any("not allowed" in n.message for n in app._notifications), [n.message for n in app._notifications]
        assert maude.load_projects()[maude._project_key(P)]["agent"] == "Claude Code"
        app._launch_project(P); await wait_until(pilot, lambda: launched, 3.0)
        assert launched and launched[-1][0] != "Codex", ("t5 launched", launched)
    async def pick_t6(pilot, app, table, P, Q, launched, go, pick, click_row, close_settings):  # delete + re-create: the old pick is gone
        await go(P); await pick("OpenCode", "xai")
        shutil.rmtree(P)  # in the mkdtemp share; the first round left a .git
        maude.forget_project(P)
        app._refresh_table(); await pilot.pause(0.3)
        assert getattr(app, "_picked", None) is None, app._picked
        app._on_new_project((P.name, "home")); await pilot.pause(0.5)
        want = maude.default_choice("home", maude.load_usage(), maude.load_custom())
        assert (app._tool, app._provider) == want and launched and launched[-1] == want, ("t6", want, app._tool, app._provider, launched)
    async def pick_t7(pilot, app, table, P, Q, launched, go, pick, click_row, close_settings):  # rename keeps the pick
        await go(P); await pick("OpenCode", "xai")
        app._on_rename(P, "pick renamed"); await pilot.pause(0.5)
        N = P.parent / "pick-renamed"
        assert app._selected_project() == N and (app._tool, app._provider) == ("OpenCode", "xai"), ("t7", app._selected_project(), app._tool, app._provider)
        assert getattr(app, "_picked", None) == N
        N.rename(P); maude.forget_project(N)
    try:
        for fn, rb in ((pick_t1, True), (pick_t2, False), (pick_t3, False), (pick_t4, True), (pick_t5, False), (pick_t6, False), (pick_t7, False)):
            for _ in range(2):
                pick_reset()
                asyncio.run(pick_session(fn, rb))
    finally:
        maude.platform_key_file("xai").unlink(missing_ok=True)
        for pp in pc:
            maude.forget_project(pp)
        maude.save_settings(dict(MARK))
    # The Claude login of the Settings screen runs in the folder of the project being opened (none: unchanged).
    async def check_login_cwd():
        import contextlib
        calls = []
        real_run, real_prc, real_cls = maude.subprocess.run, maude.plat_real_claude, maude.claude_login_status
        maude.claude_login_status = lambda *a, **k: None
        maude.subprocess.run = lambda argv, **k: calls.append((argv, k.get("cwd"))) or subprocess.CompletedProcess(argv, 0)
        maude.plat_real_claude = lambda: "claude-fake"
        try:
            async with maude.MaudeApp().run_test(size=(140, 40)) as pilot:
                app = pilot.app
                await wait_table(pilot, 1)
                app.suspend = lambda: contextlib.nullcontext()
                for pj, want in ((pk_a, str(pk_a)), (None, None), (Path(d) / "nonexistent", None)):
                    scr = maude.CredsEntryScreen("anthropic", pj)
                    app.push_screen(scr)
                    await wait_ui_ready(pilot, scr)
                    calls.clear(); scr.claude_login()
                    assert calls and calls[0][0][1] == "/login" and calls[0][1] == want, (pj, calls)
                    app.pop_screen(); await pilot.pause()
        finally:
            maude.subprocess.run, maude.plat_real_claude, maude.claude_login_status = real_run, real_prc, real_cls
    asyncio.run(check_login_cwd())
    async def check_login_default():  # a claude.ai login and no key: a project with no stored agent shows Anthropic, login or not
        cred, kf = home / ".claude" / ".credentials.json", maude.anthropic_key_file()
        cred.parent.mkdir(parents=True, exist_ok=True)
        try:
            async with maude.MaudeApp().run_test(size=(140, 40)) as pilot:
                app = pilot.app
                await wait_table(pilot, 1)
                maude.forget_project(proj); maude.save_project(proj, tag="home")
                cred.unlink(missing_ok=True); kf.unlink(missing_ok=True)
                app._apply_project(str(proj)); await pilot.pause(0.2)
                assert (app._tool, app._provider) == ("Claude Code", "anthropic"), ("no login", app._tool, app._provider)
                cred.write_text('{"claudeAiOauth": {"accessToken": "t", "expiresAt": %d}}' % ((time.time() + 3600) * 1000))
                app.apply_policy(); await pilot.pause(0.2)  # what closing Settings after a login does
                assert (app._tool, app._provider) == ("Claude Code", "anthropic"), ("login only: still Anthropic", app._tool, app._provider)
        finally:
            cred.unlink(missing_ok=True); maude.forget_project(proj)
    asyncio.run(check_login_default())
    async def check_split_off():
        """Home and Work not separate (the real default): nothing asks, nothing says Home/Work, one tick column."""
        maude.save_settings({**MARK, "usage": {"split": False}})
        pj, pu = Path(maude.PROJECTS_DIR) / "splitoff", Path(maude.PROJECTS_DIR) / "splitoff2"
        pj.mkdir(exist_ok=True); pu.mkdir(exist_ok=True)
        maude.save_project(pj, tag="home", agent="Claude Code", provider="foundry", model="opus")
        maude.forget_project(pu)
        opened = []
        maude.write_clauderc({"CLAUDE_CODE_USE_FOUNDRY": "1", "ANTHROPIC_FOUNDRY_BASE_URL": "https://f.example/anthropic",
                              "ANTHROPIC_FOUNDRY_API_KEY": "kk"})  # the default choice for a project with nothing stored: Foundry
        maude.creds_gate_precheck = lambda: False
        async with maude.MaudeApp().run_test(size=(80, 24)) as pilot:
            app = pilot.app
            table = await wait_table(pilot, 2)
            await pilot.pause()
            assert len(app.screen_stack) == 1, app.screen_stack  # no one-time Home/Work notice
            cells = [str(table.get_row_at(i)[2]) for i in range(table.row_count) if list(table.rows)[i].value != "__sep__"]
            assert not any("Home" in c or "Untagged" in c for c in cells), cells
            # New project: no Home/Work choice, Create is on as soon as the dialog is open
            app.query_one("#btn-new").press()
            await wait_until(pilot, lambda: isinstance(app.screen, maude.NewProjectScreen))
            assert len(app.screen.query("#new-tag")) == 0 and not app.screen.query_one("#btn-create").disabled
            app.screen.query_one("#btn-cancel").press()
            await wait_until(pilot, lambda: len(app.screen_stack) == 1)
            # t does nothing but say so
            app._select_project(pj); await pilot.pause()
            await pilot.press("t"); await pilot.pause()
            assert len(app.screen_stack) == 1 and maude.project_tag(pj) == "home"
            assert [e[0] for e in maude.ProjectMenuScreen("x", "home", True, None, False)._entries()] == ["open", "rename", "delete"]
            # an untagged project opens at once (no Home/Work question)
            app._launch_project_now = lambda path, fresh=None: opened.append(path)
            app._select_project(pu); await pilot.pause()
            app._launch_project(pu)
            await wait_until(pilot, lambda: opened)
            assert opened == [pu] and len(app.screen_stack) == 1, (opened, app.screen_stack)
            assert maude.project_tag(pu) is None
            # Settings: the switch is the first widget, reachable by Tab and the mouse; one column "Allowed"
            scr = await open_settings(pilot)
            sw = scr.query_one("#use-split", Checkbox)
            assert sw.value is False and scr.focused is sw and scr.can_view_entire(sw), (scr.focused, sw.region)
            assert str(sw.label) == "Allow different settings for work and home projects"
            assert [str(l.render()) for l in scr.query(".use-head-home")] == ["Allowed"] * 2
            assert not any(w.display for w in scr.query(".use-work"))
            await pilot.press("tab"); await pilot.pause()
            assert scr.focused is not sw  # Tab moves on to the first tick
            await pilot.press("shift+tab"); await pilot.pause()
            assert scr.focused is sw
            await pilot.click("#use-split"); await pilot.pause()
            await wait_until(pilot, lambda: sw.value)
            assert sw.value and all(w.display for w in scr.query(".use-work"))
            assert [str(l.render()) for l in scr.query(".use-head-home")] == ["Home"] * 2
            scr.query_one("#btn-creds-save").press()
            await wait_until(pilot, lambda: len(app.screen_stack) == 1)
            assert maude.load_usage()["split"] is True
            assert maude.project_tag(pj) == "home"  # tags are never touched by the switch
            assert (await wait_until(pilot, lambda: "Home" in "".join(str(table.get_row_at(i)[2]) for i in range(table.row_count))))
    try:
        asyncio.run(check_split_off())
    finally:
        del maude.creds_gate_precheck
        rc_file.unlink(missing_ok=True)
    async def check_split_off_save():
        """Split off: one tick sets Home and Work; a row nobody touched keeps its two stored values."""
        maude.save_settings({**MARK, "usage": {"split": False, "agents": {"Kiro CLI": {"home": False, "work": True},
                                                                         "Codex": {"home": True, "work": False}}}})
        async with maude.MaudeApp().run_test(size=(120, 40)) as pilot:
            scr = await open_settings(pilot)
            tk = lambda k: scr.query_one("#" + scr._usage_box("agents", k, "home"), Checkbox)
            assert tk("Codex").value and tk("Kiro-CLI".replace("-", " ")).value  # one column = Home or Work ticked
            tk("Codex").value = False
            scr.query_one("#btn-creds-save").press()
            await wait_until(pilot, lambda: len(pilot.app.screen_stack) == 1)
        u = maude.load_usage()
        assert u["split"] is False and u["agents"]["Codex"] == {"home": False, "work": False}, u["agents"]["Codex"]
        assert u["agents"]["Kiro CLI"] == {"home": False, "work": True}, u["agents"]["Kiro CLI"]
    asyncio.run(check_split_off_save())
    async def check_split_toggle_boxes():
        """Switching inside Settings resets the boxes to the stored ticks of the new mode."""
        maude.save_settings({**MARK, "usage": {"split": False}})
        async with maude.MaudeApp().run_test(size=(120, 40)) as pilot:
            scr = await open_settings(pilot)
            box = lambda m: scr.query_one("#" + scr._usage_box("platforms", "bedrock", m), Checkbox)
            assert box("home").value is True  # Bedrock is Work only: the Allowed column shows the union
            scr.query_one("#use-split", Checkbox).value = True
            await wait_until(pilot, lambda: box("home").value is False)
            assert (box("home").value, box("work").value) == (False, True)
            box("work").value = False  # an edit of the Work box, then back to one column: dropped, not applied to both
            scr.query_one("#use-split", Checkbox).value = False
            await wait_until(pilot, lambda: box("work").value is True)
            assert box("home").value is True
            scr.query_one("#use-split", Checkbox).value = True
            await wait_until(pilot, lambda: box("home").value is False)
            scr.query_one("#btn-creds-save").press()
            await wait_until(pilot, lambda: len(pilot.app.screen_stack) == 1)
        u = maude.load_usage()
        assert u["split"] is True and u["platforms"]["bedrock"] == {"home": False, "work": True}, u["platforms"]["bedrock"]
    asyncio.run(check_split_toggle_boxes())
    async def check_split_on_migrates():
        """Turning the switch on tags the untagged projects at once."""
        maude.save_settings({"workhome_notice": 1, "usage": {"split": False}})
        pu = Path(maude.PROJECTS_DIR) / "splitmig"; pu.mkdir(exist_ok=True); maude.forget_project(pu)
        maude.write_clauderc({"CLAUDE_CODE_USE_FOUNDRY": "1", "ANTHROPIC_FOUNDRY_BASE_URL": "https://f.example/anthropic",
                              "ANTHROPIC_FOUNDRY_API_KEY": "kk"})
        real_detect = maude.detect_claude_backend
        maude.detect_claude_backend = lambda *a, **k: "foundry"  # what this check tests is the trigger, not the detection
        try:
            async with maude.MaudeApp().run_test(size=(120, 40)) as pilot:
                scr = await open_settings(pilot)
                assert maude.project_tag(pu) is None
                scr.query_one("#use-split", Checkbox).value = True
                await wait_until(pilot, lambda: scr._box_split)
                scr.query_one("#btn-creds-save").press()
                await wait_until(pilot, lambda: maude.project_tag(pu) is not None)
                assert maude.project_tag(pu) == "work", maude.project_tag(pu)
        finally:
            maude.detect_claude_backend = real_detect
            rc_file.unlink(missing_ok=True); maude.forget_project(pu)
    asyncio.run(check_split_on_migrates())
    maude.save_settings(dict(MARK))
    maude.forget_project(Path(maude.PROJECTS_DIR) / "splitoff")
    print("win_tui_smoke ok")
finally:
    os.chdir(LIGHT)
    shutil.rmtree(d, ignore_errors=True)
