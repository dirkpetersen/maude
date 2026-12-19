package main

import (
	"fmt"
	"image/color"
	"strconv"
	"strings"
	"time"

	"charm.land/lipgloss/v2"
	"github.com/charmbracelet/x/ansi"
)

// ---- palette (SPEC.md) ----
const (
	cBg     = "#14171a"
	cPanel  = "#1b1f23"
	cLine   = "#2c3238"
	cText   = "#e6e1dc"
	cQuiet  = "#8b9097"
	cGreen  = "#5ccda2"
	cRose   = "#d4899a"
	cWarn   = "#e0b265"
	cErr    = "#e06c6c"
	cSel    = "#2a3639" // selected row, derived from panel
	cHover  = "#20262a" // hover row
	cFlash  = "#35504a" // selection flash, decays to cSel
	cDimTxt = "#5a5f66" // not allowed
	cDlg    = "#1f2429" // dialog surface
	cField  = "#14171a"
)

var logoTop, logoBot = "#7de8b0", "#2a8c7a"

// dimK darkens every color while a dialog is open (set only during render).
var dimK float64

func rgb(h string) (float64, float64, float64) {
	v, _ := strconv.ParseUint(h[1:], 16, 32)
	return float64(v >> 16 & 255), float64(v >> 8 & 255), float64(v & 255)
}

func mix(a, b string, t float64) string {
	ar, ag, ab := rgb(a)
	br, bg, bb := rgb(b)
	f := func(x, y float64) int { return int(x + (y-x)*t + 0.5) }
	return fmt.Sprintf("#%02x%02x%02x", f(ar, br), f(ag, bg), f(ab, bb))
}

func C(h string) color.Color {
	if dimK > 0 {
		h = mix(h, "#000000", dimK)
	}
	return lipgloss.Color(h)
}

// ln builds one terminal line out of styled segments and tracks its width.
type ln struct {
	b strings.Builder
	w int
}

func (l *ln) add(text, fg, bg string, bold bool) *ln {
	if text == "" {
		return l
	}
	s := lipgloss.NewStyle().Foreground(C(fg)).Background(C(bg))
	if bold {
		s = s.Bold(true)
	}
	l.b.WriteString(s.Render(text))
	l.w += lipgloss.Width(text)
	return l
}

func (l *ln) raw(s string) *ln { l.b.WriteString(s); l.w += lipgloss.Width(s); return l }

func (l *ln) padTo(w int, bg string) *ln {
	if l.w < w {
		l.add(strings.Repeat(" ", w-l.w), cText, bg, false)
	}
	return l
}
func (l *ln) String() string { return l.b.String() }

func clip(s string, w int) string {
	if w <= 0 {
		return ""
	}
	r := []rune(s)
	if len(r) <= w {
		return s
	}
	return string(r[:w-1]) + "…"
}

// ---- layout ----

type rect struct{ x, y, w, h int }

func (r rect) in(x, y int) bool { return x >= r.x && x < r.x+r.w && y >= r.y && y < r.y+r.h }

type layout struct {
	headTop, headH int
	bodyY, bodyH   int
	panel          [4]rect // 0 table, 1 agent, 2 provider, 3 model
}

func (m *model) lay() layout {
	var L layout
	L.headH = 1
	if m.h >= 30 {
		L.headH = 6
		if m.h >= 32 {
			L.headTop, L.headH = 1, 7
		}
	}
	L.bodyY = L.headH
	L.bodyH = m.h - L.headH - 1
	if L.bodyH < 3 {
		L.bodyH = 3
	}
	lw := 38
	if m.w < 100 {
		lw = 30
	}
	if m.w < 64 {
		lw = 24
	}
	hs := [3]int{10, 6, 7}
	mins := [3]int{5, 4, 4}
	sum := func() int { return hs[0] + hs[1] + hs[2] }
	for sum() > L.bodyH {
		best, bd := -1, 0
		for i := range hs {
			if hs[i]-mins[i] > bd {
				best, bd = i, hs[i]-mins[i]
			}
		}
		if best < 0 {
			break
		}
		hs[best]--
	}
	for i := 0; sum() < L.bodyH; i++ {
		hs[[]int{0, 2, 1}[i%3]]++
	}
	y := L.bodyY
	for i := 0; i < 3; i++ {
		L.panel[i+1] = rect{1, y, lw, hs[i]}
		y += hs[i]
	}
	tx := 1 + lw + 1
	L.panel[0] = rect{tx, L.bodyY, m.w - 1 - tx, L.bodyH}
	return L
}

// ---- panels ----

func thumb(n, vis, off int) (int, int) { // start, length of the scrollbar thumb
	if n <= vis || vis <= 0 {
		return 0, 0
	}
	tl := vis * vis / n
	if tl < 1 {
		tl = 1
	}
	ts := 0
	if n > vis {
		ts = off * (vis - tl) / (n - vis)
	}
	return ts, tl
}

// panel draws a rounded box with the title in the top border.
func panel(rc rect, title, sub string, focused bool, rows []string, n, off int) []string {
	bc, tc := cLine, cQuiet
	if focused {
		bc, tc = cGreen, cGreen
	}
	iw := rc.w - 2
	out := make([]string, 0, rc.h)
	top := &ln{}
	top.add("╭─ ", bc, cPanel, false).add(title, tc, cPanel, focused)
	top.add(" ", bc, cPanel, false)
	subw := 0
	if sub != "" {
		subw = lipgloss.Width(sub) + 2
	}
	fill := rc.w - 1 - top.w - subw
	if fill < 0 {
		fill = 0
	}
	top.add(strings.Repeat("─", fill), bc, cPanel, false)
	if sub != "" {
		top.add(" ", bc, cPanel, false).add(sub, cQuiet, cPanel, false).add(" ", bc, cPanel, false)
	}
	top.add("╮", bc, cPanel, false)
	out = append(out, top.String())
	ih := rc.h - 2
	ts, tl := thumb(n, ih, off)
	for i := 0; i < ih; i++ {
		l := &ln{}
		edge := "│"
		ec := bc
		if tl > 0 && i >= ts && i < ts+tl {
			edge, ec = "┃", cQuiet
			if focused {
				ec = cGreen
			}
		}
		row := ""
		if i < len(rows) {
			row = rows[i]
		}
		l.add("│", bc, cPanel, false).raw(row)
		l.w = 1 + iw
		l.add(edge, ec, cPanel, false)
		out = append(out, l.String())
	}
	bot := &ln{}
	bot.add("╰"+strings.Repeat("─", iw)+"╯", bc, cPanel, false)
	out = append(out, bot.String())
	return out
}

func (m *model) items(r int) (labels []string, ok []bool, sel int) {
	p := m.cur()
	if p == nil {
		return nil, nil, -1
	}
	switch r {
	case 1:
		for i, a := range agents {
			labels = append(labels, a.name)
			ok = append(ok, allowed(i, p.tag))
		}
		return labels, ok, p.agent
	case 2:
		labels, sel = agents[p.agent].provs, p.prov
	case 3:
		labels, sel = agents[p.agent].models, p.model
	}
	for range labels {
		ok = append(ok, true)
	}
	return
}

func maxOff(n, vis int) int {
	if n > vis {
		return n - vis
	}
	return 0
}
func clampI(v, lo, hi int) int {
	if v > hi {
		v = hi
	}
	if v < lo {
		v = lo
	}
	return v
}

func (m *model) rowBg(region, idx int, selected bool) string {
	switch {
	case selected && (m.focus == region || region == 0):
		if m.flash() > 0 && region == m.flashR {
			return mix(cSel, cFlash, m.flash())
		}
		return cSel
	case selected:
		return mix(cPanel, cSel, 0.6)
	case m.hoverR == region && m.hoverI == idx && m.dlg == 0 && !m.launching:
		return cHover
	}
	return cPanel
}

func (m *model) listPanel(r int, rc rect, title string) []string {
	labels, ok, sel := m.items(r)
	iw, ih := rc.w-2, rc.h-2
	off := clampI(m.off[r], 0, maxOff(len(labels), ih))
	var rows []string
	for i := off; i < len(labels) && i < off+ih; i++ {
		bg := m.rowBg(r, i, i == sel)
		l := &ln{}
		dot, dc := "○", cDimTxt
		fg := cText
		if i == sel {
			dot, dc = "●", cGreen
		} else if !ok[i] {
			fg = cDimTxt
		} else {
			dc = cQuiet
		}
		l.add(" ", cText, bg, false).add(dot, dc, bg, false).add(" ", cText, bg, false)
		l.add(clip(labels[i], iw-3), fg, bg, i == sel && m.focus == r)
		if !ok[i] && iw-l.w > 12 {
			l.padTo(iw-10, bg).add("Home only", cDimTxt, bg, false)
		}
		l.padTo(iw, bg)
		rows = append(rows, l.String())
	}
	for len(rows) < ih {
		rows = append(rows, (&ln{}).padTo(iw, cPanel).String())
	}
	return panel(rc, title, "", m.focus == r, rows, len(labels), off)
}

func (m *model) tablePanel(rc rect) []string {
	iw, ih := rc.w-2, rc.h-2
	nw := iw - 24
	showOpened := nw >= 8
	if !showOpened {
		nw = iw - 11
	}
	if nw > 36 {
		nw = 36
	}
	vis := ih - 2
	off := clampI(m.off[0], 0, maxOff(len(m.vis), vis))
	var rows []string
	hd := &ln{}
	hd.add("  ", cText, cPanel, false).add(padR("Name", nw), cQuiet, cPanel, false)
	if showOpened {
		hd.add(" "+padR("Last opened", 12), cQuiet, cPanel, false)
	}
	hd.add(" "+padR("Tag", 4)+" ", cQuiet, cPanel, false).add("GH", cQuiet, cPanel, false).padTo(iw, cPanel)
	rows = append(rows, hd.String())
	rows = append(rows, (&ln{}).add(strings.Repeat("─", iw), cLine, cPanel, false).String())
	if len(m.vis) == 0 {
		l := &ln{}
		l.add("  No project matches \""+m.query+"\"", cQuiet, cPanel, false).padTo(iw, cPanel)
		rows = append(rows, l.String())
	}
	for i := off; i < len(m.vis) && i < off+vis; i++ {
		p := m.projects[m.vis[i]]
		selected := i == m.sel
		bg := m.rowBg(0, i, selected)
		l := &ln{}
		if selected {
			bar := cGreen
			if m.focus != 0 {
				bar = mix(cGreen, cPanel, 0.45)
			}
			l.add("▌", bar, bg, false)
		} else {
			l.add(" ", cText, bg, false)
		}
		l.add(" ", cText, bg, false)
		l.add(padR(clip(p.name, nw), nw), cText, bg, selected)
		if showOpened {
			l.add(" "+padR(p.opened, 12), cQuiet, bg, false)
		}
		tc := cGreen
		if p.tag == "Home" {
			tc = cRose
		}
		l.add(" ", cText, bg, false).add(padR(p.tag, 4), tc, bg, false).add(" ", cText, bg, false)
		if p.gh {
			l.add("GH", cText, bg, false)
		} else {
			l.add("· ", cDimTxt, bg, false)
		}
		l.padTo(iw, bg)
		rows = append(rows, l.String())
	}
	for len(rows) < ih {
		rows = append(rows, (&ln{}).padTo(iw, cPanel).String())
	}
	sub := strconv.Itoa(len(m.projects))
	if m.query != "" {
		sub = fmt.Sprintf("%d of %s", len(m.vis), sub)
	}
	// the scrollbar only covers the rows, so shift it below the header
	out := panel(rc, "Projects", sub, m.focus == 0, rows, 0, 0)
	if n := len(m.vis); n > vis {
		ts, tl := thumb(n, vis, off)
		ec := cQuiet
		if m.focus == 0 {
			ec = cGreen
		}
		for i := ts; i < ts+tl; i++ {
			l := &ln{}
			l.raw(ansi.Truncate(out[3+i], rc.w-1, "")).add("┃", ec, cPanel, false)
			out[3+i] = l.String()
		}
	}
	return out
}

func padR(s string, w int) string {
	if n := lipgloss.Width(s); n < w {
		return s + strings.Repeat(" ", w-n)
	}
	return s
}

// ---- header / footer ----

// Pixel font, 10 rows high, packed into 5 terminal rows with half blocks.
var pixGlyphs = [][10]string{
	{"##.......##", "###.....###", "####...####", "##.##.##.##", "##..###..##", "##...#...##", "##.......##", "##.......##", "##.......##", "##.......##"},
	{"", "", "", ".#####.", "##...##", ".....##", ".######", "##...##", "##...##", ".######"},
	{"", "", "", "##...##", "##...##", "##...##", "##...##", "##...##", "###.###", ".#####."},
	{".....##", ".....##", ".....##", ".######", "##...##", "##...##", "##...##", "##...##", "##...##", ".######"},
	{"", "", "", ".#####.", "##...##", "##...##", "#######", "##.....", "###..##", ".#####."},
}

var logoRows = func() [5]string {
	var out [5]string
	for r := 0; r < 5; r++ {
		var sb strings.Builder
		for gi, g := range pixGlyphs {
			wd := 0
			for _, row := range g {
				wd = max(wd, len(row))
			}
			at := func(row, c int) bool { return c < len(g[row]) && g[row][c] == '#' }
			for c := 0; c < wd; c++ {
				t, b := at(2*r, c), at(2*r+1, c)
				switch {
				case t && b:
					sb.WriteString("█")
				case t:
					sb.WriteString("▀")
				case b:
					sb.WriteString("▄")
				default:
					sb.WriteString(" ")
				}
			}
			if gi < len(pixGlyphs)-1 {
				sb.WriteString("  ")
			}
		}
		out[r] = sb.String()
	}
	return out
}()

func (m *model) header(L layout) []string {
	var out []string
	status := func(i int) (string, int) {
		l := &ln{}
		switch i {
		case 0:
			l.add("●", cGreen, cBg, false).add(" Sandbox running", cText, cBg, false)
		case 1:
			l.add("Claude login ok", cQuiet, cBg, false)
		}
		return l.String(), l.w
	}
	if L.headH == 1 {
		l := &ln{}
		l.add("  ", cText, cBg, false)
		for i, ch := range "Maude" {
			l.add(string(ch), mix(logoTop, logoBot, float64(i)/4), cBg, true)
		}
		s1, w1 := status(0)
		s2, w2 := status(1)
		gap := m.w - l.w - w1 - w2 - 5
		if gap < 2 {
			s2, w2 = "", -3
			gap = m.w - l.w - w1 - 2
		}
		l.padTo(l.w+gap, cBg)
		l.raw(s1)
		if w2 >= 0 {
			l.add("  ", cText, cBg, false).raw(s2)
		}
		l.padTo(m.w, cBg)
		return []string{l.String()}
	}
	for i := 0; i < L.headH; i++ {
		r := i - L.headTop
		l := &ln{}
		if r >= 0 && r < 5 {
			l.add("  ", cText, cBg, false)
			col := mix(logoTop, logoBot, float64(r)/4)
			l.add(logoRows[r], col, cBg, false)
			if r == 1 || r == 2 {
				s, w := status(r - 1)
				l.padTo(m.w-2-w, cBg).raw(s)
			}
		}
		l.padTo(m.w, cBg)
		out = append(out, l.String())
	}
	return out
}

func (m *model) footer() string {
	l := &ln{}
	hint := func(k, d string) {
		l.add(k, cGreen, cPanel, true).add(" "+d+"  ", cQuiet, cPanel, false)
	}
	l.add(" ", cText, cPanel, false)
	switch {
	case m.launching:
		hint("Esc", "cancel")
		hint("q", "quit")
	case m.dlg != 0:
		hint("Tab", "next")
		hint("Enter", "confirm")
		hint("Esc", "cancel")
	case m.filtering:
		l.add("/ ", cGreen, cPanel, true).raw(m.filter.View())
		l.add("   ", cText, cPanel, false)
		hint("Enter", "keep")
		hint("Esc", "clear")
	default:
		hint("Enter", "open")
		hint("n", "new")
		hint("/", "search")
		hint("s", "settings")
		hint("Tab", "panels")
		hint("q", "quit")
		if m.query != "" {
			l.add("filter: "+m.query, cWarn, cPanel, false)
		}
	}
	if m.toast != "" {
		t := &ln{}
		t.add(" ● ", cGreen, cPanel, false).add(m.toast+" ", cText, cPanel, false)
		l.padTo(m.w-t.w-1, cPanel).raw(t.String()).add(" ", cText, cPanel, false)
	}
	l.padTo(m.w, cPanel)
	return l.String()
}

// ---- frame ----

func (m *model) base() []string {
	L := m.lay()
	lines := m.header(L)
	cols := [4][]string{}
	cols[0] = m.tablePanel(L.panel[0])
	for i, t := range []string{"Agent", "Provider", "Model"} {
		cols[i+1] = m.listPanel(i+1, L.panel[i+1], t)
	}
	left := append(append(append([]string{}, cols[1]...), cols[2]...), cols[3]...)
	for y := 0; y < L.bodyH; y++ {
		l := &ln{}
		l.add(" ", cText, cBg, false)
		if y < len(left) {
			l.raw(left[y])
		} else {
			l.add(strings.Repeat(" ", L.panel[1].w), cText, cBg, false)
		}
		l.add(" ", cText, cBg, false)
		if y < len(cols[0]) {
			l.raw(cols[0][y])
		}
		l.padTo(m.w, cBg)
		lines = append(lines, l.String())
	}
	lines = append(lines, m.footer())
	return lines
}

// render returns the whole frame as one string of exactly m.h lines.
func (m *model) render() string {
	k := 0.0
	switch {
	case m.dlg != 0:
		k = 0.55 * m.dlgProgress()
	case m.launching:
		k = 0.4
	}
	dimK = k
	lines := m.base()
	dimK = 0
	var over []string
	var ox, oy int
	switch {
	case m.dlg == 1:
		over, _ = m.newDialog()
	case m.dlg == 2:
		over, _ = m.settingsDialog()
	case m.launching:
		over = m.launchBox()
	}
	frame := strings.Join(lines, "\n")
	if over != nil {
		bw, bh := lipgloss.Width(over[0]), len(over)
		ox, oy = (m.w-bw)/2, (m.h-bh)/2
		if m.dlg != 0 {
			oy -= int((1 - m.dlgProgress()) * 3)
		}
		frame = lipgloss.NewCompositor(
			lipgloss.NewLayer(frame),
			lipgloss.NewLayer(strings.Join(over, "\n")).X(ox).Y(oy).Z(1),
		).Render()
	}
	return frame
}

func (m *model) dlgProgress() float64 {
	if m.dlgStart.IsZero() {
		return 1
	}
	t := float64(time.Since(m.dlgStart)) / float64(160*time.Millisecond)
	if t >= 1 {
		return 1
	}
	return 1 - (1-t)*(1-t)*(1-t)
}

func (m *model) flash() float64 {
	if m.flashStart.IsZero() {
		return 0
	}
	t := float64(time.Since(m.flashStart)) / float64(160*time.Millisecond)
	if t >= 1 {
		return 0
	}
	return 1 - t
}

// box draws a dialog frame around inner lines (each already iw wide).
func box(title string, w int, inner []string, bc string) []string {
	out := []string{}
	top := &ln{}
	top.add("╭─ ", bc, cDlg, false).add(title, cText, cDlg, true).add(" ", bc, cDlg, false)
	top.add(strings.Repeat("─", w-1-top.w), bc, cDlg, false).add("╮", bc, cDlg, false)
	out = append(out, top.String())
	for _, s := range inner {
		l := &ln{}
		l.add("│", bc, cDlg, false).raw(s).add("│", bc, cDlg, false)
		out = append(out, l.String())
	}
	out = append(out, (&ln{}).add("╰"+strings.Repeat("─", w-2)+"╯", bc, cDlg, false).String())
	return out
}

func button(label string, focused, enabled bool, danger bool) *ln {
	l := &ln{}
	switch {
	case !enabled:
		l.add(" "+label+" ", cDimTxt, "#252a2f", false)
	case focused && danger:
		l.add(" "+label+" ", cBg, cRose, true)
	case focused:
		l.add(" "+label+" ", cBg, cGreen, true)
	case danger:
		l.add(" "+label+" ", cText, cLine, false)
	default:
		l.add(" "+label+" ", cGreen, cLine, false)
	}
	return l
}

type hit struct {
	rc    rect // relative to the dialog box
	focus int
	val   int
}

func (m *model) fieldLine(in string, w int, focused bool) *ln {
	l := &ln{}
	bar := cLine
	if focused {
		bar = cGreen
	}
	l.add("▌", bar, cField, false).add(" ", cText, cField, false).raw(in)
	l.padTo(w, cField)
	return l
}

func (m *model) newDialog() ([]string, []hit) {
	const w = 52
	iw := w - 2
	var hits []hit
	var in []string
	blank := func() { in = append(in, (&ln{}).padTo(iw, cDlg).String()) }
	push := func(l *ln) { in = append(in, l.padTo(iw, cDlg).String()) }
	blank()
	push((&ln{}).add("  Name", cQuiet, cDlg, false))
	f := &ln{}
	f.add("  ", cText, cDlg, false)
	fw := iw - 4
	hits = append(hits, hit{rect{3, len(in) + 1, fw, 1}, 0, 0})
	f.raw(m.fieldLine(m.nameIn.View(), fw, m.nf == 0).String())
	push(f)
	blank()
	c := &ln{}
	c.add("  Tag   ", cQuiet, cDlg, false)
	for i, t := range []string{"Home", "Work"} {
		dot, dc := "( )", cQuiet
		if m.tag == t {
			dot, dc = "(●)", cGreen
		}
		bg := cDlg
		if m.nf == 1 {
			bg = cSel
		}
		x0 := c.w + 1
		c.add(" ", cText, cDlg, false)
		c.add(" "+dot+" ", dc, bg, false).add(t+" ", cText, bg, m.tag == t)
		hits = append(hits, hit{rect{x0, len(in) + 1, c.w - x0 + 1, 1}, 1, i})
		c.add(" ", cText, cDlg, false)
	}
	push(c)
	blank()
	b := &ln{}
	ok := m.nameIn.Value() != "" && m.tag != ""
	b.add("  ", cText, cDlg, false)
	b.padTo(iw-25, cDlg)
	x := b.w + 1
	b.raw(button("Create", m.nf == 2, ok, false).String()).add("  ", cText, cDlg, false)
	hits = append(hits, hit{rect{x, len(in) + 1, 8, 1}, 2, 0})
	x = b.w + 1
	b.raw(button("Cancel", m.nf == 3, true, true).String())
	hits = append(hits, hit{rect{x, len(in) + 1, 8, 1}, 3, 0})
	push(b)
	blank()
	return box("New project", w, in, mix(cLine, cGreen, 0.55)), hits
}

func (m *model) settingsDialog() ([]string, []hit) {
	const w = 56
	iw := w - 2
	var hits []hit
	var in []string
	blank := func() { in = append(in, (&ln{}).padTo(iw, cDlg).String()) }
	push := func(l *ln) { in = append(in, l.padTo(iw, cDlg).String()) }
	blank()
	labels := []string{"Clear history on open", "Skip permission prompts", "Start the TUI at login"}
	for i, t := range labels {
		bg := cDlg
		if m.sf == i {
			bg = cSel
		}
		l := &ln{}
		l.add("  ", cText, cDlg, false)
		x0 := l.w + 1
		l.add(" [", cQuiet, bg, false)
		if m.checks[i] {
			l.add("x", cGreen, bg, true)
		} else {
			l.add(" ", cText, bg, false)
		}
		l.add("] ", cQuiet, bg, false).add(padR(t, 30), cText, bg, false)
		hits = append(hits, hit{rect{x0, len(in) + 1, l.w - x0 + 1, 1}, i, 0})
		push(l)
	}
	blank()
	push((&ln{}).add("  API key (fake, never stored)", cQuiet, cDlg, false))
	f := &ln{}
	f.add("  ", cText, cDlg, false)
	fw := iw - 4
	hits = append(hits, hit{rect{3, len(in) + 1, fw, 1}, 3, 0})
	f.raw(m.fieldLine(m.keyIn.View(), fw, m.sf == 3).String())
	push(f)
	blank()
	b := &ln{}
	b.padTo(iw-25, cDlg)
	x := b.w + 1
	b.raw(button("Save", m.sf == 4, true, false).String()).add("    ", cText, cDlg, false)
	hits = append(hits, hit{rect{x, len(in) + 1, 6, 1}, 4, 0})
	x = b.w + 1
	b.raw(button("Cancel", m.sf == 5, true, true).String())
	hits = append(hits, hit{rect{x, len(in) + 1, 8, 1}, 5, 0})
	push(b)
	blank()
	return box("Settings", w, in, mix(cLine, cGreen, 0.55)), hits
}

func (m *model) launchBox() []string {
	const w = 50
	iw := w - 2
	var in []string
	row := func(l *ln) { in = append(in, l.padTo(iw, cDlg).String()) }
	row(&ln{})
	l := &ln{}
	l.add("  ", cText, cDlg, false).raw(m.sp.View()).add(" Starting "+m.launchAgent+" in ", cText, cDlg, false)
	l.add(clip(m.launchName, 20), cGreen, cDlg, true)
	row(l)
	row(&ln{})
	p := float64(time.Since(m.launchStart)) / float64(launchTime)
	if m.launchStart.IsZero() {
		p = 1
	}
	n := clampI(int(p*float64(iw-4)), 0, iw-4)
	b := &ln{}
	b.add("  ", cText, cDlg, false).add(strings.Repeat("━", n), cGreen, cDlg, false).add(strings.Repeat("━", iw-4-n), cLine, cDlg, false)
	row(b)
	row(&ln{})
	return box(m.launchAgent, w, in, mix(cLine, cGreen, 0.55))
}
