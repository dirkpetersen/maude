# Start screen: two samples, Rust and Go

Throwaway samples that compare Rust (Ratatui) and Go (Bubble Tea) for the terminal screen of Maude.
Both follow the same design, see [SPEC.md](SPEC.md). All data is fake. They are not part of Maude and are not shipped.

**Decision: Rust.** Proposal: the look of the Go sample is the model: its logo, the highlighted choice in each list and the
filled button. See [ROADMAP.md](../../ROADMAP.md).

| | Rust | Go |
|---|---|---|
| Start screen | ![Rust start screen](screenshots/rust-120x36.png) | ![Go start screen](screenshots/go-120x36.png) |
| New project | ![Rust dialog](screenshots/rust-dialog.png) | ![Go dialog](screenshots/go-dialog.png) |
| Code | 808 lines | about 1,490 lines |
| Program size | 0.8 MB | 4.7 MB |
| Full build | about 20 s | about 11 s |
| Built by hand | text fields, dialogs, checkboxes, mouse clicks | checkboxes, mouse clicks |

The screenshots are drawn from the text output of the programs, not taken in Windows Terminal.

Build and run (`q` quits):

```bash
(cd rust && cargo build --release)      # the program is in rust/target/release/
(cd go && CGO_ENABLED=0 go build -trimpath -ldflags "-s -w" -o maude-sample-go . && ./maude-sample-go)
```
