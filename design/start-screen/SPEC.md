# Maude start screen: one design, two samples (Rust and Go)

Throwaway samples to compare the look and feel. No real functions: all data is fake and in the code.
Both samples must follow this page exactly. Use the full strength of your library to make it look and feel good.

## Colors (true color)
- Background #14171a, raised panel #1b1f23, line #2c3238
- Text #e6e1dc, quiet text #8b9097
- Main accent green #5ccda2, logo gradient top to bottom #7de8b0 -> #2a8c7a
- Second accent dusty rose #d4899a (Home tag, focus of a danger button)
- Warning #e0b265, error #e06c6c

## Screen (full screen, resizes live, good from 80x24 to 200x60)
1. Header, left: the word "Maude" as a 5-line block logo with the gradient. Right: "Sandbox running" with a green dot,
   under it "Claude login ok" in quiet text. Below 30 rows: a one-line header instead of the logo.
2. Left column, 38 wide: three panels under each other, rounded borders, title in the border.
   - Agent: Claude Code, Codex, Crush, GitHub Copilot, Grok, Kiro CLI, OpenCode, Perplexity
   - Provider: Anthropic, AWS Bedrock, Azure Foundry, Own login (changes with the agent)
   - Model: auto, opus, sonnet, haiku, fable (changes with the agent)
   One choice per panel, marked with a filled dot in green. Not allowed entries are dim and cannot be chosen
   (Crush and OpenCode for a Work project).
3. Right, the rest: Projects table with 14 fake projects: name, last opened ("2 hours ago"), tag (Home / Work),
   GitHub mark. The selected row has a green bar at the left edge and a raised background. Scrolls.
   Highlighting a project shows its saved agent, provider and model on the left.
   Below 100 columns: the columns stack or the left column gets narrower, nothing is cut off badly.
4. Footer: key hints, for example `Enter open  n new  / search  s settings  q quit`, keys in green.

## Behavior
- Keyboard: Tab / Shift+Tab between panels, arrows inside, Enter opens, `/` filters projects while typing, Esc clears.
- Mouse: click selects, double click opens, wheel scrolls the panel under the mouse, hover lightly raises a row.
- The focused panel has a green border, the others a quiet line.
- `n`: dialog in the middle, background dimmed: name field with cursor, Home / Work choice, Create / Cancel.
  Create is dim until a name and a choice exist. Create adds the project on top of the list.
- Enter on a project: a small "Starting Claude Code in <project>" panel with a spinner for 1.5 seconds, then back with
  a short message bottom right ("banana closed") that goes away after 3 seconds.
- `s`: settings dialog with three checkboxes and one text field that hides its text (fake API key).
- Motion: short and calm (under 200 ms), for example the selection bar or the dialog. Never in the way.
- `q` or Ctrl+C: quit at once, terminal fully restored. Also restored after a crash.

## Must
- One static-as-possible release binary. Starts in under 100 ms.
- `--snapshot WxH` prints one frame with ANSI colors to stdout and exits (for screenshots); `--snapshot WxH --dialog`
  the same with the New project dialog open.
- No network, no files read or written, no real agent started.
