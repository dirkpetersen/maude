#!/usr/bin/env python3
"""Perplexity CLI for Maude: a small chat TUI (Textual) for the Perplexity Sonar chat API.

Started by Maude as `python3 perplexity-tui.py [--model M] [--continue]`. The API key is read only from the
environment variable PERPLEXITY_API_KEY (Maude sets it from ~/.maude/keys/perplexity). It is never printed.
Commands: /search <query> (runs `pplx search web`), /clear, /model <id>, /help. Escape or Ctrl+C quits.
shortcut: no streaming (one request, the whole answer), add stream=true when long answers feel slow.
shortcut: `pplx` has no chat command (checked: only search, content, auth, update), so chat uses the HTTP API.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

API_URL = "https://api.perplexity.ai/chat/completions"
KEY_ENV = "PERPLEXITY_API_KEY"
DEFAULT_MODEL = "sonar"
MODEL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,79}")
HELP = "Commands: /search <query>  /clear  /model <id>  /help.  Escape or Ctrl+C quits."


class ChatError(Exception):
    """A failure with a one-line message that is safe to show (the key is removed)."""


def one_line(text: str, key: str = "", limit: int = 200) -> str:
    text = " ".join(str(text).split())
    if key:
        text = text.replace(key, "***")
    return text[:limit]


def build_body(model: str, history: list) -> dict:
    return {"model": model, "messages": history}


def http_post(body: dict, key: str, timeout: int = 300) -> dict:
    req = urllib.request.Request(
        API_URL, json.dumps(body).encode(),
        {"Authorization": "Bearer " + key, "Content-Type": "application/json", "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read())


def parse_answer(obj) -> tuple:
    """(text, [(title, url), ...]) of a chat completion. Sources come from search_results, else citations, else
    url_citation annotations."""
    if isinstance(obj, dict) and "output" in obj and "choices" not in obj:  # Agent API shape (Sonar is rerouted to it)
        text = obj.get("output_text")
        if not isinstance(text, str):
            text = "".join(c.get("text", "") for it in obj.get("output") or [] if isinstance(it, dict) and it.get("type") == "message"
                           for c in it.get("content") or [] if isinstance(c, dict) and isinstance(c.get("text"), str))
        found = [(str(r.get("title") or r["url"]), r["url"]) for it in obj.get("output") or []
                 if isinstance(it, dict) and it.get("type") == "search_results"
                 for r in it.get("results") or [] if isinstance(r, dict) and isinstance(r.get("url"), str)]
        if text:
            return text, found
    try:
        msg = obj["choices"][0]["message"]
        text = msg["content"]
    except (KeyError, IndexError, TypeError):
        raise ChatError("unexpected answer from the API") from None
    if not isinstance(text, str):
        raise ChatError("unexpected answer from the API")
    found = []
    for r in obj.get("search_results") or []:
        if isinstance(r, dict) and isinstance(r.get("url"), str):
            found.append((str(r.get("title") or r["url"]), r["url"]))
    if not found:
        for u in obj.get("citations") or []:
            if isinstance(u, str):
                found.append((u, u))
    if not found:
        for a in msg.get("annotations") or []:
            if isinstance(a, dict) and isinstance(a.get("url"), str):
                found.append((str(a.get("title") or a["url"]), a["url"]))
    return text, found


def with_sources(text: str, sources: list) -> str:
    if not sources:
        return text
    rows = ["%d. [%s](%s)" % (i, re.sub(r"[\[\]\n]", " ", t).strip(), u) for i, (t, u) in enumerate(sources, 1)]
    return text + "\n\n**Sources**\n\n" + "\n".join(rows)


def run_search(query: str, which=shutil.which, run=subprocess.run) -> str:
    """`pplx search web <query>` as Markdown. Raises ChatError."""
    exe = which("pplx")
    if not exe:
        raise ChatError("pplx is not installed" + (" (run 'maude update')" if sys.platform == "linux" else ""))
    if not query or query.startswith("-"):
        raise ChatError("usage: /search <query>")
    try:
        r = run([exe, "search", "web", query], capture_output=True, text=True, timeout=90, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as err:
        raise ChatError("pplx failed: " + one_line(err)) from None
    if r.returncode:
        last = (r.stderr or "").strip().splitlines()
        raise ChatError("pplx failed: " + one_line(last[-1] if last else "exit %s" % r.returncode))
    try:
        hits = json.loads(r.stdout)["hits"]
        return "\n\n".join("**%s**  \n%s  \n%s" % (h.get("title", ""), h.get("url", ""), h.get("snippet", ""))
                           for h in hits[:10]) or "No results."
    except (ValueError, KeyError, TypeError, AttributeError):
        raise ChatError("pplx gave an answer that is not search results") from None


def history_file(cwd: str, base: Path | None = None) -> Path:
    base = base or Path.home() / ".maude" / "perplexity"
    return base / (hashlib.sha256(os.path.realpath(cwd).encode()).hexdigest()[:16] + ".json")


def load_history(path: Path) -> list:
    """The saved messages of a folder; anything wrong gives []. Never raises."""
    try:
        msgs = json.loads(path.read_text(encoding="utf-8"))["messages"]
        return [{"role": m["role"], "content": m["content"]} for m in msgs
                if m["role"] in ("user", "assistant") and isinstance(m["content"], str)]
    except (OSError, ValueError, KeyError, TypeError):
        return []


def save_history(path: Path, history: list) -> None:
    """Atomic write, folder 0700, file 0600."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        os.chmod(path.parent, 0o700)
    except OSError:
        pass
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump({"version": 1, "messages": history}, f)
    os.replace(tmp, path)


class Session:
    def __init__(self, model: str, key: str, hist_path: Path | None = None, history: list | None = None,
                 post=http_post, search=run_search):
        self.model, self.key, self.hist_path = model, key, hist_path
        self.history = list(history or [])
        self.post, self.search = post, search

    def _save(self) -> None:
        if self.hist_path:
            try:
                save_history(self.hist_path, self.history)
            except OSError:
                pass  # a chat that cannot be saved still works

    def ask(self, text: str) -> str:
        self.history.append({"role": "user", "content": text})
        try:
            answer, sources = parse_answer(self.post(build_body(self.model, self.history), self.key))
        except urllib.error.HTTPError as err:
            self.history.pop()
            detail = ""
            try:
                detail = json.loads(err.read())["error"]["message"]
            except Exception:
                detail = err.reason if isinstance(err.reason, str) else ""
            raise ChatError(one_line("HTTP %s %s" % (err.code, detail), self.key)) from None
        except ChatError:
            self.history.pop()
            raise
        except (OSError, ValueError) as err:  # URLError, timeout, bad JSON
            self.history.pop()
            raise ChatError(one_line("request failed: %s" % err, self.key)) from None
        self.history.append({"role": "assistant", "content": answer})
        self._save()
        return with_sources(answer, sources)

    def handle(self, line: str) -> str:
        """Markdown to show for one input line. Errors come back as a one-line text, never raise."""
        line = line.strip()
        cmd, _, arg = line.partition(" ")
        arg = arg.strip()
        try:
            if cmd == "/clear":
                self.history = []
                self._save()
                return "Conversation cleared."
            if cmd == "/model":
                if not MODEL_RE.fullmatch(arg):
                    return "Model now: %s. Usage: /model <id>" % self.model
                self.model = arg
                return "Model: " + arg
            if cmd == "/search":
                return self.search(arg)
            if cmd == "/help":
                return HELP
            if cmd.startswith("/") and cmd != "/":
                return "Unknown command. " + HELP
            return self.ask(line) if line else ""
        except ChatError as err:
            return "Error: " + str(err)


def run_tui(sess: Session) -> None:
    from textual.app import App
    from textual.binding import Binding
    from textual.containers import VerticalScroll
    from textual.widgets import Footer, Input, Markdown, Static

    class PerplexityApp(App):
        BINDINGS = [Binding("escape", "quit", "Quit"), Binding("ctrl+c", "quit", "Quit", priority=True)]
        CSS = "#log{height:1fr} Markdown{margin:0 1} .you{color:$accent;margin:1 1 0 1}"

        def compose(self):
            yield VerticalScroll(id="log")
            yield Input(placeholder="Ask Perplexity (/help for commands)", id="ask")
            yield Footer()

        def on_mount(self) -> None:
            self.title = "Perplexity (%s)" % sess.model
            self.query_one("#ask").focus()
            if sess.history:
                self._add(Markdown("Earlier conversation loaded (%d messages). /clear starts again." % len(sess.history)))

        def _add(self, w) -> None:
            log = self.query_one("#log")
            log.mount(w)
            log.scroll_end(animate=False)

        def on_input_submitted(self, ev: Input.Submitted) -> None:
            line = ev.value.strip()
            ev.input.value = ""
            if not line:
                return
            self._add(Static("> " + line, classes="you", markup=False))
            ev.input.disabled = True
            self.run_worker(lambda: self.call_from_thread(self._done, sess.handle(line)), thread=True)

        def _done(self, md: str) -> None:
            self.title = "Perplexity (%s)" % sess.model
            if md:
                self._add(Markdown(md))
            inp = self.query_one("#ask")
            inp.disabled = False
            inp.focus()

    PerplexityApp().run()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="perplexity-tui", description="Chat with Perplexity (Sonar).")
    ap.add_argument("--model", default=DEFAULT_MODEL)
    ap.add_argument("--continue", dest="cont", action="store_true", help="reload the last chat of this folder")
    args = ap.parse_args(argv)
    key = os.environ.get(KEY_ENV, "").strip()
    if not key:
        print("No Perplexity key. Add it in Maude: Settings > Keys/Auth > Perplexity.", file=sys.stderr)
        return 2
    if not MODEL_RE.fullmatch(args.model):
        print("Not a valid model id.", file=sys.stderr)
        return 2
    path = history_file(os.getcwd())
    sess = Session(args.model, key, path, load_history(path) if args.cont else [])
    try:
        run_tui(sess)
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
