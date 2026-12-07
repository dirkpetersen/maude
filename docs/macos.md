# Maude on macOS

!!! warning "Not tested on a real Mac yet"
    The macOS code is ready but nobody has run it on a real Mac. Expect errors. There is no installer yet.
    On macOS, Maude has no sandbox. The AI agents have your full user rights.

## Start Maude on a clean Mac

1. Open Terminal. Install the Apple Command Line Tools. They give you `python3` and `git`.

    ```bash
    xcode-select --install
    ```

2. Install the Python package that draws the screen.

    ```bash
    python3 -m pip install --user 'textual>=8.2.4,<9'
    ```

3. Download Maude.

    ```bash
    mkdir -p ~/.local/bin
    curl -fsSL -o ~/.local/bin/maude.py https://raw.githubusercontent.com/dirkpetersen/maude/main/light/maude.py
    ```

4. Start Maude.

    ```bash
    python3 ~/.local/bin/maude.py
    ```

## Updates

Use the **Update Maude** button in Maude. It downloads a new `maude.py` to the same place, checks it, and
then updates Claude Code. It does not replace a `maude.py` inside a git checkout. Use `git pull` there.

## Tips

- The terminal can use the right mouse click for its own menu. In that case select a project and press `m` to open the project menu.
- Install the AI agents when Maude asks. Maude shows the command first and never uses `sudo`.
- AWS Kiro and the Kiro "allow all actions" box work only in the Maude sandbox. They are not offered on macOS.
