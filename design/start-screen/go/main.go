package main

import (
	"fmt"
	"os"
	"strings"
	"time"

	"charm.land/bubbles/v2/spinner"
	"charm.land/bubbles/v2/textinput"
	tea "charm.land/bubbletea/v2"
	"charm.land/lipgloss/v2"
)

const launchTime = 1500 * time.Millisecond

type (
	animMsg  time.Time
	toastMsg int
)

type model struct {
	w, h     int
	projects []project
	vis      []int
	sel      int
	off      [4]int
	focus    int

	filter    textinput.Model
	filtering bool
	query     string

	hoverR, hoverI int
	flashStart     time.Time
	flashR         int
	animOn         bool
	lastClick      time.Time
	lastR, lastI   int

	dlg      int // 0 none, 1 new project, 2 settings
	dlgStart time.Time
	nameIn   textinput.Model
	tag      string
	nf       int
	checks   [3]bool
	keyIn    textinput.Model
	sf       int

	launching               bool
	launchStart             time.Time
	launchName, launchAgent string
	sp                      spinner.Model

	toast   string
	toastID int
}

func input(placeholder string) textinput.Model {
	t := textinput.New()
	t.Prompt = ""
	t.Placeholder = placeholder
	st := textinput.DefaultDarkStyles()
	txt := lipgloss.NewStyle().Foreground(lipgloss.Color(cText)).Background(lipgloss.Color(cField))
	st.Focused.Text, st.Blurred.Text = txt, txt
	st.Focused.Placeholder = lipgloss.NewStyle().Foreground(lipgloss.Color(cDimTxt)).Background(lipgloss.Color(cField))
	st.Blurred.Placeholder = st.Focused.Placeholder
	st.Cursor.Color = lipgloss.Color(cGreen)
	st.Cursor.Blink = false
	t.SetStyles(st)
	return t
}

func newModel() *model {
	m := &model{projects: fakeProjects(), hoverR: -1, hoverI: -1, lastR: -1}
	m.filter = input("type to filter")
	m.filter.SetStyles(func() textinput.Styles {
		s := textinput.DefaultDarkStyles()
		bg := lipgloss.NewStyle().Foreground(lipgloss.Color(cText)).Background(lipgloss.Color(cPanel))
		s.Focused.Text, s.Blurred.Text = bg, bg
		s.Focused.Placeholder = lipgloss.NewStyle().Foreground(lipgloss.Color(cDimTxt)).Background(lipgloss.Color(cPanel))
		s.Cursor.Color = lipgloss.Color(cGreen)
		s.Cursor.Blink = false
		return s
	}())
	m.filter.SetWidth(24)
	m.nameIn = input("e.g. banana")
	m.nameIn.SetWidth(40)
	m.nameIn.CharLimit = 32
	m.keyIn = input("sk-ant-...")
	m.keyIn.SetWidth(40)
	m.keyIn.EchoMode = textinput.EchoPassword
	m.keyIn.EchoCharacter = '•'
	m.sp = spinner.New(spinner.WithSpinner(spinner.MiniDot), spinner.WithStyle(lipgloss.NewStyle().Foreground(lipgloss.Color(cGreen)).Background(lipgloss.Color(cDlg))))
	m.checks = [3]bool{true, false, true}
	m.refilter(-1)
	return m
}

func (m *model) Init() tea.Cmd { return nil }

func (m *model) cur() *project {
	if m.sel < 0 || m.sel >= len(m.vis) {
		return nil
	}
	return &m.projects[m.vis[m.sel]]
}

// refilter rebuilds the visible list and keeps the given project (index into projects) selected.
func (m *model) refilter(keep int) {
	if keep < 0 && m.sel >= 0 && m.sel < len(m.vis) {
		keep = m.vis[m.sel]
	}
	m.vis = m.vis[:0]
	q := strings.ToLower(m.query)
	for i, p := range m.projects {
		if strings.Contains(strings.ToLower(p.name), q) {
			m.vis = append(m.vis, i)
		}
	}
	m.sel = 0
	for i, v := range m.vis {
		if v == keep {
			m.sel = i
		}
	}
	m.ensure(0)
}

func (m *model) visRows(r int) int {
	L := m.lay()
	if r == 0 {
		return L.panel[0].h - 4
	}
	return L.panel[r].h - 2
}

func (m *model) count(r int) int {
	if r == 0 {
		return len(m.vis)
	}
	l, _, _ := m.items(r)
	return len(l)
}

// ensure scrolls panel r so that its selected entry is visible.
func (m *model) ensure(r int) {
	vr := m.visRows(r)
	sel := m.sel
	if r > 0 {
		_, _, sel = m.items(r)
	}
	if sel < 0 {
		return
	}
	if sel < m.off[r] {
		m.off[r] = sel
	}
	if sel >= m.off[r]+vr {
		m.off[r] = sel - vr + 1
	}
	m.off[r] = clampI(m.off[r], 0, maxOff(m.count(r), vr))
}

func (m *model) startAnim() tea.Cmd {
	if m.animOn {
		return nil
	}
	m.animOn = true
	return tea.Tick(16*time.Millisecond, func(t time.Time) tea.Msg { return animMsg(t) })
}

func (m *model) setToast(s string) tea.Cmd {
	m.toast = s
	m.toastID++
	id := m.toastID
	return tea.Tick(3*time.Second, func(time.Time) tea.Msg { return toastMsg(id) })
}

func (m *model) move(r, d int) {
	if r == 0 {
		n := clampI(m.sel+d, 0, len(m.vis)-1)
		if n != m.sel && len(m.vis) > 0 {
			m.sel = n
			m.flashStart, m.flashR = time.Now(), 0
		}
		m.ensure(0)
		return
	}
	p := m.cur()
	if p == nil {
		return
	}
	labels, ok, sel := m.items(r)
	for i := sel + d; i >= 0 && i < len(labels); i += d {
		if ok[i] {
			m.choose(r, i)
			return
		}
	}
}

func (m *model) choose(r, i int) {
	p := m.cur()
	labels, ok, sel := m.items(r)
	if p == nil || i < 0 || i >= len(labels) || !ok[i] || i == sel {
		return
	}
	switch r {
	case 1:
		p.agent, p.prov, p.model = i, 0, 0
	case 2:
		p.prov = i
	case 3:
		p.model = i
	}
	m.flashStart, m.flashR = time.Now(), r
	for k := 1; k <= 3; k++ {
		m.ensure(k)
	}
}

func (m *model) open() tea.Cmd {
	p := m.cur()
	if p == nil {
		return nil
	}
	m.launching, m.launchStart = true, time.Now()
	m.launchName, m.launchAgent = p.name, agents[p.agent].name
	return tea.Batch(m.startAnim(), m.sp.Tick)
}

func (m *model) openDialog(k int) tea.Cmd {
	m.dlg, m.dlgStart = k, time.Now()
	if k == 1 {
		m.nameIn.Reset()
		m.tag, m.nf = "", 0
		m.keyIn.Blur()
		return tea.Batch(m.nameIn.Focus(), m.startAnim())
	}
	m.sf = 0
	m.keyIn.Blur()
	return m.startAnim()
}

func (m *model) setFocusField(k int) tea.Cmd {
	m.nameIn.Blur()
	m.keyIn.Blur()
	if m.dlg == 1 {
		m.nf = k
		if k == 0 {
			return m.nameIn.Focus()
		}
	} else {
		m.sf = k
		if k == 3 {
			return m.keyIn.Focus()
		}
	}
	return nil
}

func (m *model) create() tea.Cmd {
	name := m.nameIn.Value()
	if name == "" || m.tag == "" {
		return nil
	}
	m.projects = append([]project{{name, "just now", m.tag, false, 0, 0, 0}}, m.projects...)
	m.query, m.filtering = "", false
	m.filter.Reset()
	m.dlg = 0
	m.refilter(0)
	m.off[0] = 0
	m.focus = 0
	m.flashStart, m.flashR = time.Now(), 0
	return tea.Batch(m.setToast("created "+name), m.startAnim())
}

func (m *model) Update(msg tea.Msg) (tea.Model, tea.Cmd) {
	switch msg := msg.(type) {
	case tea.WindowSizeMsg:
		m.w, m.h = msg.Width, msg.Height
		for r := 0; r < 4; r++ {
			m.ensure(r)
		}
	case animMsg:
		m.animOn = false
		if m.launching && time.Since(m.launchStart) >= launchTime {
			m.launching = false
			return m, m.setToast(m.launchName + " closed")
		}
		if m.launching || m.flash() > 0 || (m.dlg != 0 && m.dlgProgress() < 1) {
			return m, m.startAnim()
		}
	case toastMsg:
		if int(msg) == m.toastID {
			m.toast = ""
		}
	case spinner.TickMsg:
		var c tea.Cmd
		m.sp, c = m.sp.Update(msg)
		if m.launching {
			return m, c
		}
	case tea.KeyPressMsg:
		return m.key(msg)
	case tea.MouseMsg:
		return m.mouse(msg)
	default:
		// cursor blink and other widget messages
		if m.dlg == 1 {
			var c tea.Cmd
			m.nameIn, c = m.nameIn.Update(msg)
			return m, c
		}
	}
	return m, nil
}

func (m *model) key(msg tea.KeyPressMsg) (tea.Model, tea.Cmd) {
	k := msg.String()
	if k == "ctrl+c" {
		return m, tea.Quit
	}
	if m.launching {
		switch k {
		case "q":
			return m, tea.Quit
		case "esc":
			m.launching = false
		}
		return m, nil
	}
	if m.dlg != 0 {
		return m.dialogKey(msg)
	}
	if m.filtering {
		switch k {
		case "esc":
			m.filtering, m.query = false, ""
			m.filter.Reset()
			m.filter.Blur()
			m.refilter(-1)
		case "enter":
			m.filtering = false
			m.filter.Blur()
		case "up", "down":
			m.move(0, map[string]int{"up": -1, "down": 1}[k])
		default:
			var c tea.Cmd
			m.filter, c = m.filter.Update(msg)
			m.query = m.filter.Value()
			m.refilter(-1)
			return m, c
		}
		return m, nil
	}
	switch k {
	case "q":
		return m, tea.Quit
	case "!":
		if os.Getenv("MAUDE_PANIC_TEST") == "1" {
			panic("deliberate test panic")
		}
	case "tab":
		m.focus = (m.focus + 1) % 4
	case "shift+tab":
		m.focus = (m.focus + 3) % 4
	case "up", "k":
		m.move(m.focus, -1)
	case "down", "j":
		m.move(m.focus, 1)
	case "pgup":
		m.move(m.focus, -m.visRows(m.focus))
	case "pgdown":
		m.move(m.focus, m.visRows(m.focus))
	case "home":
		m.move(m.focus, -1000)
	case "end":
		m.move(m.focus, 1000)
	case "enter":
		return m, m.open()
	case "n":
		return m, m.openDialog(1)
	case "s":
		return m, m.openDialog(2)
	case "/":
		m.filtering = true
		return m, tea.Batch(m.filter.Focus(), m.startAnim())
	case "esc":
		if m.query != "" {
			m.query = ""
			m.filter.Reset()
			m.refilter(-1)
		}
	}
	return m, m.startAnim()
}

func (m *model) dialogKey(msg tea.KeyPressMsg) (tea.Model, tea.Cmd) {
	k := msg.String()
	n, f := 4, &m.nf
	if m.dlg == 2 {
		n, f = 6, &m.sf
	}
	switch k {
	case "esc":
		m.dlg = 0
		return m, nil
	case "tab", "down":
		return m, m.setFocusField((*f + 1) % n)
	case "shift+tab", "up":
		return m, m.setFocusField((*f + n - 1) % n)
	}
	if m.dlg == 1 {
		switch *f {
		case 0:
			if k == "enter" {
				return m, m.setFocusField(1)
			}
			if k == "space" || k == " " {
				msg = tea.KeyPressMsg{Code: '-', Text: "-"}
			}
			var c tea.Cmd
			m.nameIn, c = m.nameIn.Update(msg)
			return m, c
		case 1:
			switch k {
			case "left", "h":
				m.tag = "Home"
			case "right", "l":
				m.tag = "Work"
			case "space", " ":
				m.tag = map[string]string{"": "Home", "Home": "Work", "Work": "Home"}[m.tag]
			case "enter":
				return m, m.setFocusField(2)
			}
		case 2:
			if k == "enter" || k == "space" || k == " " {
				return m, m.create()
			}
		case 3:
			if k == "enter" || k == "space" || k == " " {
				m.dlg = 0
			}
		}
		return m, nil
	}
	switch {
	case *f < 3:
		if k == "space" || k == " " || k == "enter" {
			m.checks[*f] = !m.checks[*f]
		}
	case *f == 3:
		if k == "enter" {
			return m, m.setFocusField(4)
		}
		var c tea.Cmd
		m.keyIn, c = m.keyIn.Update(msg)
		return m, c
	case *f == 4:
		if k == "enter" || k == "space" || k == " " {
			m.dlg = 0
			return m, m.setToast("settings saved")
		}
	case *f == 5:
		if k == "enter" || k == "space" || k == " " {
			m.dlg = 0
		}
	}
	return m, nil
}

// locate maps a cell to (panel, row index); row is -1 for borders and headers.
func (m *model) locate(x, y int) (int, int) {
	L := m.lay()
	for r := 0; r < 4; r++ {
		rc := L.panel[r]
		if !rc.in(x, y) {
			continue
		}
		top := rc.y + 1
		if r == 0 {
			top += 2
		}
		if y < top || y >= rc.y+rc.h-1 || x == rc.x || x == rc.x+rc.w-1 {
			return r, -1
		}
		i := m.off[r] + y - top
		if i >= m.count(r) {
			i = -1
		}
		return r, i
	}
	return -1, -1
}

func (m *model) dialogBox() (rect, []hit) {
	var over []string
	var hits []hit
	if m.dlg == 1 {
		over, hits = m.newDialog()
	} else {
		over, hits = m.settingsDialog()
	}
	bw, bh := lipgloss.Width(over[0]), len(over)
	return rect{(m.w - bw) / 2, (m.h - bh) / 2, bw, bh}, hits
}

func (m *model) mouse(msg tea.MouseMsg) (tea.Model, tea.Cmd) {
	ms := msg.Mouse()
	if m.launching {
		return m, nil
	}
	if m.dlg != 0 {
		if _, ok := msg.(tea.MouseClickMsg); !ok || ms.Button != tea.MouseLeft {
			return m, nil
		}
		bx, hits := m.dialogBox()
		for _, h := range hits {
			if !(rect{bx.x + h.rc.x, bx.y + h.rc.y, h.rc.w, h.rc.h}).in(ms.X, ms.Y) {
				continue
			}
			c := m.setFocusField(h.focus)
			if m.dlg == 1 {
				switch h.focus {
				case 1:
					m.tag = []string{"Home", "Work"}[h.val]
				case 2:
					return m, tea.Batch(c, m.create())
				case 3:
					m.dlg = 0
				}
			} else {
				switch {
				case h.focus < 3:
					m.checks[h.focus] = !m.checks[h.focus]
				case h.focus == 4:
					m.dlg = 0
					return m, m.setToast("settings saved")
				case h.focus == 5:
					m.dlg = 0
				}
			}
			return m, c
		}
		return m, nil
	}
	switch msg.(type) {
	case tea.MouseMotionMsg:
		m.hoverR, m.hoverI = m.locate(ms.X, ms.Y)
	case tea.MouseWheelMsg:
		r, _ := m.locate(ms.X, ms.Y)
		if r < 0 {
			break
		}
		d := 1
		if r == 0 {
			d = 2
		}
		if ms.Button == tea.MouseWheelUp {
			d = -d
		}
		m.off[r] = clampI(m.off[r]+d, 0, maxOff(m.count(r), m.visRows(r)))
		m.hoverR, m.hoverI = m.locate(ms.X, ms.Y)
	case tea.MouseClickMsg:
		if ms.Button != tea.MouseLeft {
			break
		}
		r, i := m.locate(ms.X, ms.Y)
		if r < 0 {
			break
		}
		m.focus = r
		if i < 0 {
			break
		}
		double := r == m.lastR && i == m.lastI && time.Since(m.lastClick) < 450*time.Millisecond
		m.lastClick, m.lastR, m.lastI = time.Now(), r, i
		if r == 0 {
			if i != m.sel {
				m.flashStart, m.flashR = time.Now(), 0
			}
			m.sel = i
			m.ensure(0)
			if double {
				m.lastR = -1
				return m, m.open()
			}
		} else {
			m.choose(r, i)
		}
		return m, m.startAnim()
	}
	return m, nil
}

func (m *model) View() tea.View {
	if m.w == 0 {
		return tea.NewView("")
	}
	v := tea.NewView(m.render())
	v.AltScreen = true
	v.MouseMode = tea.MouseModeAllMotion
	v.WindowTitle = "Maude (Go sample)"
	return v
}

func main() {
	args := os.Args[1:]
	snap, dialog := "", false
	for i := 0; i < len(args); i++ {
		switch args[i] {
		case "--snapshot":
			if i+1 < len(args) {
				snap = args[i+1]
				i++
			}
		case "--dialog":
			dialog = true
		}
	}
	if snap != "" {
		var w, h int
		if _, err := fmt.Sscanf(snap, "%dx%d", &w, &h); err != nil || w < 20 || h < 8 {
			fmt.Fprintln(os.Stderr, "usage: --snapshot WxH [--dialog]")
			os.Exit(2)
		}
		m := newModel()
		m.w, m.h = w, h
		if dialog {
			m.dlg = 1
			m.nameIn.SetValue("harbor-lights")
			m.tag, m.nf = "Home", 2
			m.nameIn.Blur()
		}
		fmt.Print(strings.ReplaceAll(m.render(), "\n", "\x1b[0m\n") + "\x1b[0m\n")
		return
	}
	if _, err := tea.NewProgram(newModel()).Run(); err != nil {
		fmt.Fprintln(os.Stderr, "error:", err)
		os.Exit(1)
	}
}
