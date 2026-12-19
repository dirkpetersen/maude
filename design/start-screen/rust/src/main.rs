// Throwaway Maude start screen sample (ratatui). All data is fake. No files, no network.
use std::io::{self, Write};
use std::time::{Duration, Instant};

use ratatui::backend::TestBackend;
use ratatui::buffer::Buffer;
use ratatui::crossterm::event::{
    self, DisableMouseCapture, EnableMouseCapture, Event, KeyCode, KeyEvent, KeyEventKind,
    KeyModifiers, MouseButton, MouseEvent, MouseEventKind,
};
use ratatui::crossterm::execute;
use ratatui::prelude::*;
use ratatui::widgets::{Block, BorderType, Borders, Clear, Paragraph, Scrollbar, ScrollbarOrientation, ScrollbarState};

// ---- palette ----
const BG: Color = Color::Rgb(0x14, 0x17, 0x1a);
const PANEL: Color = Color::Rgb(0x1b, 0x1f, 0x23);
const LINE: Color = Color::Rgb(0x2c, 0x32, 0x38);
const TEXT: Color = Color::Rgb(0xe6, 0xe1, 0xdc);
const QUIET: Color = Color::Rgb(0x8b, 0x90, 0x97);
const DIM: Color = Color::Rgb(0x55, 0x5b, 0x62);
const GREEN: Color = Color::Rgb(0x5c, 0xcd, 0xa2);
const ROSE: Color = Color::Rgb(0xd4, 0x89, 0x9a);
const WARN: Color = Color::Rgb(0xe0, 0xb2, 0x65);
const SEL_BG: Color = Color::Rgb(0x26, 0x2d, 0x33);
const HOVER_BG: Color = Color::Rgb(0x20, 0x26, 0x2b);
const FIELD: Color = Color::Rgb(0x23, 0x29, 0x30);
const SHADE: Color = Color::Rgb(0x0a, 0x0c, 0x0e);
const LOGO_TOP: (u8, u8, u8) = (0x7d, 0xe8, 0xb0);
const LOGO_BOT: (u8, u8, u8) = (0x2a, 0x8c, 0x7a);

// ---- fake data ----
const AGENTS: [&str; 8] = ["Claude Code", "Codex", "Crush", "GitHub Copilot", "Grok", "Kiro CLI", "OpenCode", "Perplexity"];
const PROVIDERS: [&[&str]; 8] = [
    &["Anthropic", "AWS Bedrock", "Azure Foundry", "Own login"],
    &["Azure Foundry", "OpenAI", "Own login"],
    &["Anthropic", "OpenAI", "OpenRouter", "Own login"],
    &["GitHub login"],
    &["xAI", "OpenRouter", "Own login"],
    &["AWS Kiro", "Own login"],
    &["Anthropic", "OpenAI", "OpenRouter", "Own login"],
    &["Perplexity API"],
];
const MODELS: [&[&str]; 8] = [
    &["auto", "opus", "sonnet", "haiku", "fable"],
    &["auto", "gpt-5.5", "gpt-5-mini", "o4"],
    &["auto", "opus", "sonnet", "gpt-5.5"],
    &["auto", "gpt-5.5", "sonnet"],
    &["auto", "grok-4", "grok-4-fast", "grok-code"],
    &["auto", "sonnet", "haiku"],
    &["auto", "glm-5.1", "sonnet", "gpt-5.5"],
    &["auto", "sonar", "sonar-pro", "sonar-deep-research"],
];
const WORK_BLOCKED: [usize; 2] = [2, 6]; // Crush, OpenCode

#[derive(Clone, Copy, PartialEq, Eq)]
enum Tag { Home, Work }
impl Tag {
    fn label(self) -> &'static str { if self == Tag::Home { "Home" } else { "Work" } }
}

struct Project { name: String, opened: String, tag: Tag, gh: bool, agent: usize, prov: usize, model: usize }

fn fake_projects() -> Vec<Project> {
    use Tag::*;
    let d: [(&str, &str, Tag, bool, usize, usize, usize); 14] = [
        ("banana", "2 hours ago", Home, true, 0, 0, 1),
        ("maude-light", "yesterday", Work, true, 0, 2, 1),
        ("kanna-ui", "3 days ago", Home, true, 1, 1, 1),
        ("web-term", "4 days ago", Work, true, 0, 1, 2),
        ("appmotel", "last week", Work, true, 5, 0, 1),
        ("mom-rs", "last week", Home, false, 2, 1, 2),
        ("openpilot-notes", "2 weeks ago", Home, true, 6, 0, 1),
        ("dotfiles", "2 weeks ago", Home, true, 0, 3, 0),
        ("sandbox-lab", "3 weeks ago", Work, false, 4, 0, 1),
        ("tiny-tracker", "3 weeks ago", Home, false, 3, 0, 0),
        ("recipe-book", "last month", Home, false, 7, 0, 2),
        ("climbing-log", "last month", Home, true, 2, 0, 1),
        ("garden-bot", "2 months ago", Home, false, 6, 1, 2),
        ("invoice-tool", "3 months ago", Work, true, 1, 0, 0),
    ];
    d.iter().map(|&(n, o, t, g, a, p, m)| Project { name: n.into(), opened: o.into(), tag: t, gh: g, agent: a, prov: p, model: m }).collect()
}

// ---- small helpers ----
fn rgb(c: Color) -> (u8, u8, u8) { if let Color::Rgb(r, g, b) = c { (r, g, b) } else { (0, 0, 0) } }
fn lerp(a: Color, b: Color, t: f32) -> Color {
    if !matches!(a, Color::Rgb(..)) { return b; }
    let (a, b, t) = (rgb(a), rgb(b), t.clamp(0.0, 1.0));
    let m = |x: u8, y: u8| (x as f32 + (y as f32 - x as f32) * t).round() as u8;
    Color::Rgb(m(a.0, b.0), m(a.1, b.1), m(a.2, b.2))
}
fn ease(t: f32) -> f32 { let t = t.clamp(0.0, 1.0); 1.0 - (1.0 - t) * (1.0 - t) }
fn blend_rect(buf: &mut Buffer, r: Rect, to: Color, t: f32) {
    let r = r.intersection(buf.area);
    for y in r.top()..r.bottom() {
        for x in r.left()..r.right() {
            if let Some(c) = buf.cell_mut((x, y)) {
                c.fg = lerp(c.fg, to, t);
                c.bg = lerp(c.bg, to, t);
            }
        }
    }
}
fn fit(s: &str, w: usize) -> String {
    let n = s.chars().count();
    if n <= w { format!("{s}{}", " ".repeat(w - n)) }
    else if w == 0 { String::new() }
    else { format!("{}…", s.chars().take(w - 1).collect::<String>()) }
}
fn centered(area: Rect, w: u16, h: u16) -> Rect {
    let w = w.min(area.width); let h = h.min(area.height);
    Rect::new(area.x + (area.width - w) / 2, area.y + (area.height - h) / 2, w, h)
}
fn contains(r: Rect, x: u16, y: u16) -> bool { x >= r.x && x < r.right() && y >= r.y && y < r.bottom() }
fn secs(a: Instant, b: Instant) -> f32 { b.saturating_duration_since(a).as_secs_f32() }
fn hints(items: &[(&str, &str)]) -> Line<'static> {
    let mut v = vec![Span::raw(" ")];
    for (k, d) in items {
        v.push(Span::styled(k.to_string(), Style::new().fg(GREEN).bold()));
        v.push(Span::styled(format!(" {d}  "), Style::new().fg(QUIET)));
    }
    Line::from(v)
}

// ---- text field ----
#[derive(Default, Clone)]
struct Field { text: Vec<char>, cur: usize }
impl Field {
    fn key(&mut self, k: KeyEvent, hyphen: bool) {
        match k.code {
            KeyCode::Char('u') if k.modifiers.contains(KeyModifiers::CONTROL) => { self.text.clear(); self.cur = 0; }
            KeyCode::Char(c) if !k.modifiers.contains(KeyModifiers::CONTROL) && self.text.len() < 40 => {
                let c = if hyphen && c == ' ' { '-' } else { c };
                self.text.insert(self.cur, c); self.cur += 1;
            }
            KeyCode::Backspace if self.cur > 0 => { self.cur -= 1; self.text.remove(self.cur); }
            KeyCode::Delete if self.cur < self.text.len() => { self.text.remove(self.cur); }
            KeyCode::Left => self.cur = self.cur.saturating_sub(1),
            KeyCode::Right => self.cur = (self.cur + 1).min(self.text.len()),
            KeyCode::Home => self.cur = 0,
            KeyCode::End => self.cur = self.text.len(),
            _ => {}
        }
    }
    fn string(&self) -> String { self.text.iter().collect() }
}

// ---- state ----
#[derive(Clone, Copy, PartialEq, Eq)]
enum Hit { Pick(usize, usize), Proj(usize), NewName, NewTag(Tag), NewCreate, NewCancel, SetCheck(usize), SetKey, SetSave, SetCancel }

struct NewDlg { name: Field, tag: Option<Tag>, stop: usize, since: Instant }
struct SetDlg { checks: [bool; 3], key: Field, stop: usize, since: Instant }
enum Modal { None, New(NewDlg), Settings(SetDlg), Starting { name: String, agent: &'static str, since: Instant } }

struct App {
    projects: Vec<Project>,
    sel: usize,
    proj_off: usize,
    pick_off: [usize; 3],
    follow: [bool; 4],
    focus: usize, // 0 agent, 1 provider, 2 model, 3 projects
    filter: String,
    searching: bool,
    modal: Modal,
    toast: Option<(String, Instant)>,
    hits: Vec<(Rect, Hit)>,
    panel_rects: [Rect; 4],
    hover: Option<Hit>,
    last_click: Option<(Instant, Hit)>,
    sel_changed: Instant,
    quit: bool,
    now: Instant,
    panic_test: bool,
}

impl App {
    fn new() -> Self {
        let now = Instant::now();
        App {
            projects: fake_projects(), sel: 0, proj_off: 0, pick_off: [0; 3], follow: [true; 4], focus: 3,
            filter: String::new(), searching: false, modal: Modal::None, toast: None, hits: vec![],
            panel_rects: [Rect::default(); 4], hover: None, last_click: None,
            sel_changed: now - Duration::from_secs(1), quit: false, now, panic_test: false,
        }
    }
    fn view(&self) -> Vec<usize> {
        let f = self.filter.to_lowercase();
        (0..self.projects.len()).filter(|&i| self.projects[i].name.to_lowercase().contains(&f)).collect()
    }
    fn cur(&self) -> Option<usize> { self.view().get(self.sel).copied() }
    fn allowed(agent: usize, tag: Tag) -> bool { !(tag == Tag::Work && WORK_BLOCKED.contains(&agent)) }
    fn select(&mut self, vi: usize) {
        let n = self.view().len();
        if n == 0 { return; }
        let vi = vi.min(n - 1);
        if vi != self.sel { self.sel_changed = self.now; }
        self.sel = vi; self.follow[3] = true;
        self.follow[0] = true; self.follow[1] = true; self.follow[2] = true; self.pick_off = [0; 3];
    }
    fn pick_len(&self, panel: usize) -> usize {
        let a = self.cur().map(|i| self.projects[i].agent).unwrap_or(0);
        match panel { 0 => AGENTS.len(), 1 => PROVIDERS[a].len(), _ => MODELS[a].len() }
    }
    fn pick_value(&self, panel: usize) -> usize {
        self.cur().map(|i| { let p = &self.projects[i]; [p.agent, p.prov, p.model][panel] }).unwrap_or(0)
    }
    fn set_pick(&mut self, panel: usize, idx: usize) {
        let Some(pi) = self.cur() else { return };
        let tag = self.projects[pi].tag;
        if idx >= self.pick_len(panel) { return; }
        let p = &mut self.projects[pi];
        match panel {
            0 => { if !Self::allowed(idx, tag) { return; } if p.agent != idx { p.agent = idx; p.prov = 0; p.model = 0; } }
            1 => p.prov = idx,
            _ => p.model = idx,
        }
        self.follow[panel] = true;
        if panel == 0 { self.follow[1] = true; self.follow[2] = true; self.pick_off = [self.pick_off[0], 0, 0]; }
    }
    fn step_pick(&mut self, panel: usize, dir: i32) {
        let tag = self.cur().map(|i| self.projects[i].tag).unwrap_or(Tag::Home);
        let n = self.pick_len(panel) as i32;
        let mut i = self.pick_value(panel) as i32 + dir;
        while i >= 0 && i < n {
            if panel != 0 || Self::allowed(i as usize, tag) { self.set_pick(panel, i as usize); return; }
            i += dir;
        }
    }
    fn open(&mut self) {
        if let Some(pi) = self.cur() {
            let p = &self.projects[pi];
            self.modal = Modal::Starting { name: p.name.clone(), agent: AGENTS[p.agent], since: self.now };
        }
    }
    fn tick(&mut self) {
        if let Modal::Starting { name, since, .. } = &self.modal {
            if secs(*since, self.now) >= 1.5 {
                let name = name.clone();
                self.modal = Modal::None;
                if let Some(pos) = self.projects.iter().position(|p| p.name == name) {
                    let mut p = self.projects.remove(pos);
                    p.opened = "just now".into();
                    self.projects.insert(0, p);
                }
                self.filter.clear(); self.searching = false;
                self.sel = 0; self.sel_changed = self.now; self.follow = [true; 4];
                self.toast = Some((format!("{name} closed"), self.now));
            }
        }
        if let Some((_, t)) = &self.toast { if secs(*t, self.now) >= 3.0 { self.toast = None; } }
    }
    fn animating(&self) -> bool {
        let recent = |t: Instant| secs(t, self.now) < 0.25;
        matches!(self.modal, Modal::Starting { .. }) || recent(self.sel_changed)
            || match &self.modal { Modal::New(d) => recent(d.since), Modal::Settings(d) => recent(d.since), _ => false }
    }
    fn set_filter(&mut self) { self.sel = 0; self.proj_off = 0; self.follow = [true; 4]; self.sel_changed = self.now; }
}

// ---- drawing ----
const LOGO: [[&str; 5]; 5] = [
    ["█   █", "██ ██", "█ █ █", "█   █", "█   █"],
    [" ███ ", "    █", " ████", "█   █", " ████"],
    ["█   █", "█   █", "█   █", "█   █", " ███ "],
    ["    █", " ████", "█   █", "█   █", " ████"],
    [" ███ ", "█   █", "█████", "█    ", " ████"],
];

fn draw_header(f: &mut Frame, area: Rect, tall: bool, top: u16) {
    let status = vec![
        Line::from(vec![Span::styled("● ", Style::new().fg(GREEN)), Span::styled("Sandbox running", Style::new().fg(TEXT))]),
        Line::from(Span::styled("Claude login ok", Style::new().fg(QUIET))),
    ];
    if tall {
        let mut lines = vec![];
        for row in 0..5 {
            let c = lerp(Color::Rgb(LOGO_TOP.0, LOGO_TOP.1, LOGO_TOP.2), Color::Rgb(LOGO_BOT.0, LOGO_BOT.1, LOGO_BOT.2), row as f32 / 4.0);
            let s: Vec<&str> = LOGO.iter().map(|l| l[row]).collect();
            lines.push(Line::from(Span::styled(s.join("  "), Style::new().fg(c))));
        }
        f.render_widget(Paragraph::new(lines), Rect::new(area.x + 1, area.y + top, area.width.saturating_sub(1), 5));
        f.render_widget(Paragraph::new(status).alignment(Alignment::Right), Rect::new(area.x, area.y + 1 + top, area.width, 2));
    } else {
        f.render_widget(Paragraph::new(Line::from(vec![Span::styled(" Maude", Style::new().fg(GREEN).bold())])), area);
        let one = Line::from(vec![Span::styled("● ", Style::new().fg(GREEN)), Span::styled("Sandbox running", Style::new().fg(TEXT)),
            Span::styled("  Claude login ok", Style::new().fg(QUIET))]);
        f.render_widget(Paragraph::new(one).alignment(Alignment::Right), area);
    }
}

fn panel_block(title: &str, focused: bool) -> Block<'static> {
    let (bc, tc) = if focused { (GREEN, GREEN) } else { (LINE, QUIET) };
    Block::new().borders(Borders::ALL).border_type(BorderType::Rounded)
        .border_style(Style::new().fg(bc)).style(Style::new().bg(PANEL).fg(TEXT))
        .title(Span::styled(format!(" {title} "), Style::new().fg(tc).add_modifier(if focused { Modifier::BOLD } else { Modifier::empty() })))
}

fn render_block(f: &mut Frame, b: Block, rect: Rect, clear: bool) {
    // a rounded block fills its corner cells with its bg; give them back the old bg
    let r = rect.intersection(f.area());
    if r.width < 2 || r.height < 2 { f.render_widget(b, rect); return; }
    let pts = [(r.x, r.y), (r.right() - 1, r.y), (r.x, r.bottom() - 1), (r.right() - 1, r.bottom() - 1)];
    let old: Vec<Color> = pts.iter().map(|&p| f.buffer_mut()[p].bg).collect();
    if clear { f.render_widget(Clear, rect); }
    f.render_widget(b, rect);
    for (p, c) in pts.iter().zip(old) { f.buffer_mut()[*p].bg = c; }
}

fn draw_picker(f: &mut Frame, app: &mut App, idx: usize, rect: Rect, title: &str) {
    app.panel_rects[idx] = rect;
    let focused = app.focus == idx;
    let block = panel_block(title, focused);
    let inner = block.inner(rect);
    render_block(f, block, rect, false);
    let a = app.cur().map(|i| app.projects[i].agent).unwrap_or(0);
    let tag = app.cur().map(|i| app.projects[i].tag).unwrap_or(Tag::Home);
    let labels: Vec<&str> = match idx { 0 => AGENTS.to_vec(), 1 => PROVIDERS[a].to_vec(), _ => MODELS[a].to_vec() };
    let sel = app.pick_value(idx);
    let h = inner.height as usize;
    if app.follow[idx] {
        let off = &mut app.pick_off[idx];
        if sel < *off { *off = sel } else if h > 0 && sel >= *off + h { *off = sel + 1 - h }
        app.follow[idx] = false;
    }
    app.pick_off[idx] = app.pick_off[idx].min(labels.len().saturating_sub(h));
    let off = app.pick_off[idx];
    for (n, i) in (off..labels.len()).take(h).enumerate() {
        let row = Rect::new(inner.x, inner.y + n as u16, inner.width, 1);
        let allowed = idx != 0 || App::allowed(i, tag);
        let is_sel = i == sel;
        app.hits.push((row, Hit::Pick(idx, i)));
        let hovered = app.hover == Some(Hit::Pick(idx, i)) && allowed;
        let bg = if is_sel && focused { SEL_BG } else if hovered { HOVER_BG } else { PANEL };
        let (mark, mc) = if is_sel { ("●", GREEN) } else if allowed { ("○", DIM) } else { ("○", LINE) };
        let tc = if !allowed { DIM } else if is_sel { TEXT } else { QUIET };
        let w = inner.width as usize;
        let hint = if allowed { "" } else { "Home only" };
        let lw = w.saturating_sub(4 + hint.len() + 1);
        let mut spans = vec![Span::styled(" ", Style::new()), Span::styled(mark, Style::new().fg(mc)), Span::raw(" "),
            Span::styled(fit(labels[i], lw), Style::new().fg(tc).add_modifier(if is_sel { Modifier::BOLD } else { Modifier::empty() }))];
        if !hint.is_empty() { spans.push(Span::styled(format!(" {hint}"), Style::new().fg(DIM).italic())); }
        f.render_widget(Paragraph::new(Line::from(spans)).style(Style::new().bg(bg)), row);
    }
    let buf = f.buffer_mut();
    if off > 0 { buf.set_string(rect.right().saturating_sub(3), rect.y, "▴", Style::new().fg(QUIET).bg(BG)); }
    if off + h < labels.len() { buf.set_string(rect.right().saturating_sub(3), rect.bottom() - 1, "▾", Style::new().fg(QUIET).bg(BG)); }
}

fn draw_projects(f: &mut Frame, app: &mut App, rect: Rect) {
    app.panel_rects[3] = rect;
    let focused = app.focus == 3;
    let view = app.view();
    let mut block = panel_block("Projects", focused)
        .title_top(Line::from(Span::styled(format!(" {} ", view.len()), Style::new().fg(QUIET))).right_aligned());
    if app.searching || !app.filter.is_empty() {
        let cur = if app.searching { Span::styled("▏", Style::new().fg(GREEN)) } else { Span::raw("") };
        block = block.title_bottom(Line::from(vec![Span::styled(" / ", Style::new().fg(GREEN).bold()),
            Span::styled(app.filter.clone(), Style::new().fg(TEXT)), cur, Span::raw(" ")]));
    }
    let inner = block.inner(rect);
    render_block(f, block, rect, false);
    if inner.height < 2 { return; }
    let iw = inner.width as usize;
    let show_open = iw >= 44;
    let fixed = 1 + 2 + 6 + 2 + 3 + 1 + if show_open { 2 + 12 } else { 0 };
    let nw = iw.saturating_sub(fixed + 1).max(4).min(30);
    // header row
    let mut hs = vec![Span::raw(" "), Span::styled(fit("Name", nw + 1), Style::new().fg(QUIET))];
    if show_open { hs.push(Span::styled(format!("  {}", fit("Last opened", 12)), Style::new().fg(QUIET))); }
    hs.push(Span::styled(format!("  {}  {}", fit("Tag", 6), "Git"), Style::new().fg(QUIET)));
    f.render_widget(Paragraph::new(Line::from(hs)), Rect::new(inner.x, inner.y, inner.width, 1));
    let h = (inner.height - 1) as usize;
    if app.follow[3] {
        if app.sel < app.proj_off { app.proj_off = app.sel } else if h > 0 && app.sel >= app.proj_off + h { app.proj_off = app.sel + 1 - h }
        app.follow[3] = false;
    }
    app.proj_off = app.proj_off.min(view.len().saturating_sub(h));
    if view.is_empty() {
        f.render_widget(Paragraph::new(Span::styled("  No project matches", Style::new().fg(QUIET).italic())), Rect::new(inner.x, inner.y + 2, inner.width, 1));
    }
    let anim = ease(secs(app.sel_changed, app.now) / 0.14);
    for (n, vi) in (app.proj_off..view.len()).take(h).enumerate() {
        let p = &app.projects[view[vi]];
        let row = Rect::new(inner.x, inner.y + 1 + n as u16, inner.width, 1);
        app.hits.push((row, Hit::Proj(vi)));
        let is_sel = vi == app.sel;
        let hovered = app.hover == Some(Hit::Proj(vi));
        let bg = if is_sel { lerp(PANEL, SEL_BG, anim) } else if hovered { HOVER_BG } else { PANEL };
        let bar = if is_sel { lerp(PANEL, if focused { GREEN } else { lerp(GREEN, PANEL, 0.5) }, anim) } else { bg };
        let tag_c = if p.tag == Tag::Home { ROSE } else { TEXT };
        let mut sp = vec![
            Span::styled(if is_sel { "▌" } else { " " }, Style::new().fg(bar).bg(bg)),
            Span::styled(fit(&p.name, nw + 1), Style::new().fg(TEXT).add_modifier(if is_sel { Modifier::BOLD } else { Modifier::empty() })),
        ];
        if show_open { sp.push(Span::styled(format!("  {}", fit(&p.opened, 12)), Style::new().fg(QUIET))); }
        sp.push(Span::styled(format!("  {}", fit(p.tag.label(), 6)), Style::new().fg(tag_c)));
        sp.push(Span::styled("  ", Style::new()));
        sp.push(if p.gh { Span::styled(" ●", Style::new().fg(GREEN)) } else { Span::styled(" –", Style::new().fg(DIM)) });
        f.render_widget(Paragraph::new(Line::from(sp)).style(Style::new().bg(bg)), row);
    }
    if view.len() > h {
        let mut st = ScrollbarState::new(view.len().saturating_sub(h)).position(app.proj_off);
        f.render_stateful_widget(
            Scrollbar::new(ScrollbarOrientation::VerticalRight).begin_symbol(None).end_symbol(None)
                .track_symbol(None).thumb_symbol("┃").thumb_style(Style::new().fg(if focused { GREEN } else { QUIET })),
            rect.inner(Margin { vertical: 1, horizontal: 0 }), &mut st);
    }
}

fn draw_field(f: &mut Frame, app: &mut App, rect: Rect, fld: &Field, focused: bool, masked: bool, placeholder: &str, hit: Hit) {
    app.hits.push((rect, hit));
    let w = rect.width.saturating_sub(3) as usize;
    let chars: Vec<char> = if masked { fld.text.iter().map(|_| '•').collect() } else { fld.text.clone() };
    let start = if fld.cur + 1 > w { fld.cur + 1 - w } else { 0 };
    let mut sp = vec![Span::styled(if focused { "▎" } else { " " }, Style::new().fg(GREEN)), Span::raw(" ")];
    let vis: Vec<char> = chars.iter().skip(start).take(w).copied().collect();
    let c = fld.cur - start;
    let before: String = vis.iter().take(c).collect();
    sp.push(Span::styled(before, Style::new().fg(TEXT)));
    if focused {
        let ch = vis.get(c).copied().unwrap_or(' ');
        sp.push(Span::styled(ch.to_string(), Style::new().fg(FIELD).bg(GREEN)));
        sp.push(Span::styled(vis.iter().skip(c + 1).collect::<String>(), Style::new().fg(TEXT)));
    } else if vis.is_empty() {
        sp.push(Span::styled(placeholder.to_string(), Style::new().fg(DIM)));
    }
    if focused && vis.is_empty() { sp.push(Span::styled(format!(" {placeholder}"), Style::new().fg(DIM))); }
    f.render_widget(Paragraph::new(Line::from(sp)).style(Style::new().bg(FIELD)), rect);
}

fn draw_button(f: &mut Frame, app: &mut App, rect: Rect, label: &str, focused: bool, enabled: bool, hit: Hit) {
    app.hits.push((rect, hit));
    let hov = app.hover == Some(hit) && enabled;
    let st = if !enabled { Style::new().fg(DIM).bg(PANEL) }
        else if focused { Style::new().fg(BG).bg(GREEN).bold() }
        else if hov { Style::new().fg(GREEN).bg(SEL_BG) }
        else { Style::new().fg(GREEN).bg(FIELD) };
    f.render_widget(Paragraph::new(format!(" {label} ")).alignment(Alignment::Center).style(st), rect);
}

fn dialog_frame(f: &mut Frame, area: Rect, title: &str) -> Rect {
    let b = Block::new().borders(Borders::ALL).border_type(BorderType::Rounded).border_style(Style::new().fg(GREEN))
        .style(Style::new().bg(PANEL).fg(TEXT)).padding(Padding::new(2, 2, 1, 0))
        .title(Span::styled(format!(" {title} "), Style::new().fg(GREEN).bold()));
    let inner = b.inner(area);
    render_block(f, b, area, true);
    inner
}
use ratatui::widgets::Padding;

fn label(f: &mut Frame, x: u16, y: u16, w: u16, s: &str) {
    f.render_widget(Paragraph::new(Span::styled(s.to_string(), Style::new().fg(QUIET))), Rect::new(x, y, w, 1));
}

fn draw_new(f: &mut Frame, app: &mut App, area: Rect) {
    let Modal::New(d) = &app.modal else { return };
    let (name, tag, stop, since) = (d.name.clone(), d.tag, d.stop, d.since);
    let valid = !name.text.is_empty() && tag.is_some();
    let rect = centered(area, 52, 13);
    let inner = dialog_frame(f, rect, "New project");
    let (x, w) = (inner.x, inner.width);
    label(f, x, inner.y, w, "Name");
    draw_field(f, app, Rect::new(x, inner.y + 1, w, 1), &name, stop == 0, false, "my-project", Hit::NewName);
    label(f, x, inner.y + 3, w, "Tag");
    for (i, t) in [Tag::Home, Tag::Work].into_iter().enumerate() {
        let r = Rect::new(x + i as u16 * 12, inner.y + 4, 10, 1);
        app.hits.push((r, Hit::NewTag(t)));
        let on = tag == Some(t);
        let mc = if t == Tag::Home { ROSE } else { GREEN };
        let bg = if stop == 1 && on { SEL_BG } else if app.hover == Some(Hit::NewTag(t)) { HOVER_BG } else { PANEL };
        let line = Line::from(vec![Span::styled(if on { " ● " } else { " ○ " }, Style::new().fg(if on { mc } else { DIM })),
            Span::styled(fit(t.label(), 6), Style::new().fg(if on { TEXT } else { QUIET }).add_modifier(if on { Modifier::BOLD } else { Modifier::empty() }))]);
        f.render_widget(Paragraph::new(line).style(Style::new().bg(bg)), r);
    }
    label(f, x, inner.y + 6, w, "Spaces become hyphens. Pick Home or Work.");
    let by = inner.y + 8;
    let (cw, xw) = (10u16, 10u16);
    draw_button(f, app, Rect::new(x + w.saturating_sub(cw + xw + 2), by, cw, 1), "Create", stop == 2, valid, Hit::NewCreate);
    draw_button(f, app, Rect::new(x + w.saturating_sub(xw), by, xw, 1), "Cancel", stop == 3, true, Hit::NewCancel);
    fade_in(f, rect, since, app.now);
}

fn draw_settings(f: &mut Frame, app: &mut App, area: Rect) {
    let Modal::Settings(d) = &app.modal else { return };
    let (checks, key, stop, since) = (d.checks, d.key.clone(), d.stop, d.since);
    let rect = centered(area, 56, 15);
    let inner = dialog_frame(f, rect, "Settings");
    let (x, w) = (inner.x, inner.width);
    let names = ["Start Maude when the terminal opens", "Skip permission prompts", "Check for updates every day"];
    for i in 0..3 {
        let r = Rect::new(x, inner.y + i as u16, w, 1);
        app.hits.push((r, Hit::SetCheck(i)));
        let bg = if stop == i { SEL_BG } else if app.hover == Some(Hit::SetCheck(i)) { HOVER_BG } else { PANEL };
        let line = Line::from(vec![
            Span::styled(if checks[i] { " [✓] " } else { " [ ] " }, Style::new().fg(if checks[i] { GREEN } else { DIM })),
            Span::styled(names[i], Style::new().fg(if i == 1 && checks[i] { WARN } else { TEXT })),
        ]);
        f.render_widget(Paragraph::new(line).style(Style::new().bg(bg)), r);
    }
    label(f, x, inner.y + 4, w, "API key (hidden, fake)");
    draw_field(f, app, Rect::new(x, inner.y + 5, w, 1), &key, stop == 3, true, "sk-ant-...", Hit::SetKey);
    label(f, x, inner.y + 7, w, "Nothing is saved. This is a sample.");
    let by = inner.y + 9;
    draw_button(f, app, Rect::new(x + w.saturating_sub(22), by, 10, 1), "Save", stop == 4, true, Hit::SetSave);
    draw_button(f, app, Rect::new(x + w.saturating_sub(10), by, 10, 1), "Cancel", stop == 5, true, Hit::SetCancel);
    fade_in(f, rect, since, app.now);
}

fn fade_in(f: &mut Frame, rect: Rect, since: Instant, now: Instant) {
    let t = ease(secs(since, now) / 0.16);
    if t < 1.0 { blend_rect(f.buffer_mut(), rect, SHADE, 1.0 - t); }
}

fn ui(f: &mut Frame, app: &mut App) {
    let area = f.area();
    f.render_widget(Block::new().style(Style::new().bg(BG).fg(TEXT)), area);
    app.hits.clear();
    let tall = area.height >= 30;
    let m = Rect::new(1, 0, area.width.saturating_sub(2), area.height);
    let top = (area.height >= 34) as u16;
    let hh = if tall { 6 + top } else { 1 };
    let [hdr, body, foot] = Layout::vertical([Constraint::Length(hh), Constraint::Min(0), Constraint::Length(1)]).areas(m);
    draw_header(f, hdr, tall, top);

    let lw = (if area.width >= 100 { 38 } else { 30 }).min(body.width / 2);
    let [left, _gap, right] = Layout::horizontal([Constraint::Length(lw), Constraint::Length(1), Constraint::Min(0)]).areas(body);
    let agent_h = 10u16.min(left.height.saturating_sub(13)).max(4);
    draw_picker(f, app, 0, Rect::new(left.x, left.y, lw, agent_h.min(left.height)), "Agent");
    let py = left.y + agent_h;
    draw_picker(f, app, 1, Rect::new(left.x, py, lw, 6.min(left.bottom().saturating_sub(py))), "Provider");
    let my = py + 6;
    draw_picker(f, app, 2, Rect::new(left.x, my, lw, 7.min(left.bottom().saturating_sub(my))), "Model");
    draw_projects(f, app, right);

    // footer
    let fl = match &app.modal {
        Modal::New(_) => hints(&[("Tab", "next"), ("←→", "tag"), ("Enter", "ok"), ("Esc", "cancel")]),
        Modal::Settings(_) => hints(&[("Tab", "next"), ("Space", "toggle"), ("Enter", "save"), ("Esc", "cancel")]),
        Modal::Starting { .. } => hints(&[("Esc", "cancel")]),
        Modal::None if app.searching => hints(&[("type", "to filter"), ("Enter", "keep"), ("Esc", "clear")]),
        Modal::None => hints(&[("Enter", "open"), ("n", "new"), ("/", "search"), ("s", "settings"), ("Tab", "panel"), ("q", "quit")]),
    };
    f.render_widget(Paragraph::new(fl), foot);

    // toast
    if let Some((msg, _)) = &app.toast {
        let w = (msg.chars().count() + 6) as u16;
        let r = Rect::new(body.right().saturating_sub(w + 2), body.bottom().saturating_sub(4), w, 3).intersection(area);
        let b = Block::new().borders(Borders::ALL).border_type(BorderType::Rounded).border_style(Style::new().fg(GREEN)).style(Style::new().bg(PANEL));
        let inner = b.inner(r);
        render_block(f, b, r, true);
        f.render_widget(Paragraph::new(Line::from(vec![Span::styled("✓ ", Style::new().fg(GREEN)), Span::styled(msg.clone(), Style::new().fg(TEXT))])), inner);
    }

    // modals: dim the background, then draw
    let since = match &app.modal { Modal::New(d) => Some(d.since), Modal::Settings(d) => Some(d.since), Modal::Starting { since, .. } => Some(*since), Modal::None => None };
    if let Some(since) = since {
        blend_rect(f.buffer_mut(), area, SHADE, 0.6 * ease(secs(since, app.now) / 0.16));
        app.hits.clear();
        match &app.modal {
            Modal::New(_) => draw_new(f, app, area),
            Modal::Settings(_) => draw_settings(f, app, area),
            Modal::Starting { name, agent, since } => {
                let frames = ['⠋', '⠙', '⠹', '⠸', '⠼', '⠴', '⠦', '⠧', '⠇', '⠏'];
                let sp = frames[(secs(*since, app.now) * 12.5) as usize % frames.len()];
                let txt = format!("Starting {agent} in {name}");
                let r = centered(area, (txt.chars().count() + 10) as u16, 5);
                let b = Block::new().borders(Borders::ALL).border_type(BorderType::Rounded).border_style(Style::new().fg(GREEN)).style(Style::new().bg(PANEL));
                let inner = b.inner(r);
                render_block(f, b, r, true);
                let line = Line::from(vec![Span::styled(format!("{sp} "), Style::new().fg(GREEN).bold()), Span::styled(txt, Style::new().fg(TEXT))]);
                f.render_widget(Paragraph::new(line).alignment(Alignment::Center), Rect::new(inner.x, inner.y + 1, inner.width, 1));
                fade_in(f, r, *since, app.now);
            }
            Modal::None => {}
        }
    }
}

// ---- input ----
fn new_dialog(app: &mut App) { app.modal = Modal::New(NewDlg { name: Field::default(), tag: None, stop: 0, since: app.now }); }

fn create_project(app: &mut App) {
    let Modal::New(d) = &app.modal else { return };
    let (Some(tag), false) = (d.tag, d.name.text.is_empty()) else { return };
    let name = d.name.string();
    app.projects.insert(0, Project { name: name.clone(), opened: "just now".into(), tag, gh: false, agent: 0, prov: 0, model: 0 });
    app.modal = Modal::None;
    app.filter.clear(); app.searching = false; app.sel = 0; app.sel_changed = app.now; app.follow = [true; 4];
    app.toast = Some((format!("Created {name}"), app.now));
}

fn key_new(app: &mut App, k: KeyEvent) {
    let Modal::New(d) = &mut app.modal else { return };
    let valid = !d.name.text.is_empty() && d.tag.is_some();
    let next = |s: usize, dir: i32, valid: bool| { let mut s = s as i32; loop { s = (s + dir).rem_euclid(4); if s != 2 || valid { return s as usize } } };
    match k.code {
        KeyCode::Esc => { app.modal = Modal::None; return; }
        KeyCode::Tab => { d.stop = next(d.stop, 1, valid); return; }
        KeyCode::BackTab => { d.stop = next(d.stop, -1, valid); return; }
        _ => {}
    }
    match d.stop {
        0 => if k.code == KeyCode::Enter { d.stop = 1 } else { d.name.key(k, true) },
        1 => match k.code {
            KeyCode::Left | KeyCode::Char('h') => d.tag = Some(Tag::Home),
            KeyCode::Right | KeyCode::Char('w') | KeyCode::Char('l') => d.tag = Some(Tag::Work),
            KeyCode::Char(' ') => d.tag = Some(if d.tag == Some(Tag::Home) { Tag::Work } else { Tag::Home }),
            KeyCode::Enter => { if valid { create_project(app) } else { d.stop = 0 } }
            _ => {}
        },
        2 => if matches!(k.code, KeyCode::Enter | KeyCode::Char(' ')) { create_project(app) },
        _ => if matches!(k.code, KeyCode::Enter | KeyCode::Char(' ')) { app.modal = Modal::None },
    }
}

fn key_settings(app: &mut App, k: KeyEvent) {
    let Modal::Settings(d) = &mut app.modal else { return };
    match k.code {
        KeyCode::Esc => { app.modal = Modal::None; return; }
        KeyCode::Tab | KeyCode::Down if d.stop != 3 || k.code == KeyCode::Tab => { d.stop = (d.stop + 1) % 6; return; }
        KeyCode::BackTab => { d.stop = (d.stop + 5) % 6; return; }
        KeyCode::Up if d.stop < 3 => { d.stop = (d.stop + 5) % 6; return; }
        _ => {}
    }
    match d.stop {
        0..=2 => match k.code {
            KeyCode::Char(' ') => d.checks[d.stop] = !d.checks[d.stop],
            KeyCode::Enter => save_settings(app),
            _ => {}
        },
        3 => if k.code == KeyCode::Enter { save_settings(app) } else { d.key.key(k, false) },
        4 => if matches!(k.code, KeyCode::Enter | KeyCode::Char(' ')) { save_settings(app) },
        _ => if matches!(k.code, KeyCode::Enter | KeyCode::Char(' ')) { app.modal = Modal::None },
    }
}
fn save_settings(app: &mut App) { app.modal = Modal::None; app.toast = Some(("Settings saved".into(), app.now)); }

fn nav_projects(app: &mut App, delta: i32) {
    let n = app.view().len() as i32;
    if n == 0 { return; }
    app.select((app.sel as i32 + delta).clamp(0, n - 1) as usize);
}

fn handle_key(app: &mut App, k: KeyEvent) {
    if k.kind != KeyEventKind::Press { return; }
    if k.code == KeyCode::Char('c') && k.modifiers.contains(KeyModifiers::CONTROL) { app.quit = true; return; }
    match &app.modal {
        Modal::Starting { .. } => { if k.code == KeyCode::Esc { app.modal = Modal::None; } return; }
        Modal::New(_) => return key_new(app, k),
        Modal::Settings(_) => return key_settings(app, k),
        Modal::None => {}
    }
    if app.searching {
        match k.code {
            KeyCode::Esc => { app.filter.clear(); app.searching = false; app.set_filter(); }
            KeyCode::Enter => app.searching = false,
            KeyCode::Backspace => { app.filter.pop(); app.set_filter(); }
            KeyCode::Down => nav_projects(app, 1),
            KeyCode::Up => nav_projects(app, -1),
            KeyCode::Char(c) if !k.modifiers.contains(KeyModifiers::CONTROL) => { app.filter.push(c); app.set_filter(); }
            _ => {}
        }
        return;
    }
    let page = (app.panel_rects[3].height as i32 - 3).max(1);
    match k.code {
        KeyCode::Char('q') => app.quit = true,
        KeyCode::Char('P') if app.panic_test => panic!("panic test"),
        KeyCode::Char('n') => new_dialog(app),
        KeyCode::Char('s') => app.modal = Modal::Settings(SetDlg { checks: [true, false, true], key: Field::default(), stop: 0, since: app.now }),
        KeyCode::Char('/') => { app.searching = true; app.focus = 3; }
        KeyCode::Esc => if !app.filter.is_empty() { app.filter.clear(); app.set_filter(); },
        KeyCode::Enter => app.open(),
        KeyCode::Tab => app.focus = (app.focus + 1) % 4,
        KeyCode::BackTab => app.focus = (app.focus + 3) % 4,
        KeyCode::Right | KeyCode::Char('l') if app.focus < 3 => app.focus = 3,
        KeyCode::Left | KeyCode::Char('h') if app.focus == 3 => app.focus = 0,
        KeyCode::Up | KeyCode::Char('k') => if app.focus == 3 { nav_projects(app, -1) } else { app.step_pick(app.focus, -1) },
        KeyCode::Down | KeyCode::Char('j') => if app.focus == 3 { nav_projects(app, 1) } else { app.step_pick(app.focus, 1) },
        KeyCode::PageUp if app.focus == 3 => nav_projects(app, -page),
        KeyCode::PageDown if app.focus == 3 => nav_projects(app, page),
        KeyCode::Home if app.focus == 3 => nav_projects(app, i32::MIN / 2),
        KeyCode::End if app.focus == 3 => nav_projects(app, i32::MAX / 2),
        _ => {}
    }
}

fn hit_at(app: &App, x: u16, y: u16) -> Option<Hit> {
    app.hits.iter().rev().find(|(r, _)| contains(*r, x, y)).map(|(_, h)| *h)
}

fn handle_mouse(app: &mut App, m: MouseEvent) {
    let (x, y) = (m.column, m.row);
    match m.kind {
        MouseEventKind::Moved | MouseEventKind::Drag(_) => app.hover = hit_at(app, x, y),
        MouseEventKind::Down(MouseButton::Left) => {
            let Some(h) = hit_at(app, x, y) else { return };
            let dbl = matches!(app.last_click, Some((t, lh)) if lh == h && secs(t, app.now) < 0.4);
            app.last_click = Some((app.now, h));
            match h {
                Hit::Pick(p, i) => { app.focus = p; app.set_pick(p, i); }
                Hit::Proj(vi) => { app.focus = 3; app.select(vi); if dbl { app.open(); app.last_click = None; } }
                Hit::NewName => if let Modal::New(d) = &mut app.modal { d.stop = 0 },
                Hit::NewTag(t) => if let Modal::New(d) = &mut app.modal { d.tag = Some(t); d.stop = 1 },
                Hit::NewCreate => create_project(app),
                Hit::NewCancel => app.modal = Modal::None,
                Hit::SetCheck(i) => if let Modal::Settings(d) = &mut app.modal { d.checks[i] = !d.checks[i]; d.stop = i },
                Hit::SetKey => if let Modal::Settings(d) = &mut app.modal { d.stop = 3 },
                Hit::SetSave => save_settings(app),
                Hit::SetCancel => app.modal = Modal::None,
            }
        }
        MouseEventKind::ScrollUp | MouseEventKind::ScrollDown => {
            if !matches!(app.modal, Modal::None) { return; }
            let dir: i32 = if m.kind == MouseEventKind::ScrollUp { -1 } else { 1 };
            if let Some(p) = (0..4).find(|&p| contains(app.panel_rects[p], x, y)) {
                let r = app.panel_rects[p];
                let h = r.height.saturating_sub(if p == 3 { 3 } else { 2 }) as usize;
                let len = if p == 3 { app.view().len() } else { app.pick_len(p) };
                let max = len.saturating_sub(h) as i32;
                let (cur, step) = if p == 3 { (app.proj_off as i32, 3) } else { (app.pick_off[p] as i32, 1) };
                let new = (cur + dir * step).clamp(0, max) as usize;
                if p == 3 { app.proj_off = new } else { app.pick_off[p] = new }
            }
            app.hover = hit_at(app, x, y);
        }
        _ => {}
    }
}

// ---- snapshot and main ----
fn ansi(buf: &Buffer) -> String {
    use std::fmt::Write as _;
    let mut out = String::new();
    let col = |c: Color, bgnd: bool| -> String {
        match c { Color::Rgb(r, g, b) => format!("{};2;{r};{g};{b}", if bgnd { 48 } else { 38 }), _ => (if bgnd { "49" } else { "39" }).into() }
    };
    for y in 0..buf.area.height {
        let mut last = String::new();
        let mut skip = 0usize;
        for x in 0..buf.area.width {
            if skip > 0 { skip -= 1; continue; }
            let c = &buf[(x, y)];
            let mut sgr = format!("0;{};{}", col(c.fg, false), col(c.bg, true));
            let md = c.modifier;
            if md.contains(Modifier::BOLD) { sgr.push_str(";1"); }
            if md.contains(Modifier::ITALIC) { sgr.push_str(";3"); }
            if md.contains(Modifier::UNDERLINED) { sgr.push_str(";4"); }
            if sgr != last { let _ = write!(out, "\x1b[{sgr}m"); last = sgr; }
            out.push_str(c.symbol());
            skip = unicode_width::UnicodeWidthStr::width(c.symbol()).saturating_sub(1);
        }
        out.push_str("\x1b[0m\n");
    }
    out
}

fn snapshot(w: u16, h: u16, dialog: bool) -> io::Result<()> {
    let mut term = Terminal::new(TestBackend::new(w, h)).unwrap();
    let mut app = App::new();
    if dialog {
        let mut d = NewDlg { name: Field::default(), tag: Some(Tag::Home), stop: 0, since: app.now - Duration::from_secs(1) };
        for c in "my-new-app".chars() { d.name.text.push(c); } d.name.cur = d.name.text.len();
        app.modal = Modal::New(d);
    }
    term.draw(|f| ui(f, &mut app)).unwrap();
    io::stdout().write_all(ansi(term.backend().buffer()).as_bytes())
}

fn main() -> io::Result<()> {
    let args: Vec<String> = std::env::args().collect();
    if let Some(i) = args.iter().position(|a| a == "--snapshot") {
        let (w, h) = args.get(i + 1).and_then(|s| s.split_once('x')).and_then(|(a, b)| Some((a.parse().ok()?, b.parse().ok()?))).unwrap_or((120, 36));
        return snapshot(w, h, args.iter().any(|a| a == "--dialog"));
    }
    let mut term = ratatui::init();
    execute!(io::stdout(), EnableMouseCapture)?;
    let prev = std::panic::take_hook();
    std::panic::set_hook(Box::new(move |i| { let _ = execute!(io::stdout(), DisableMouseCapture); prev(i); }));
    let mut app = App::new();
    app.panic_test = args.iter().any(|a| a == "--panic-test");
    let res = (|| -> io::Result<()> {
        loop {
            app.now = Instant::now();
            app.tick();
            term.draw(|f| ui(f, &mut app))?;
            if app.quit { return Ok(()); }
            let wait = if app.animating() { 16 } else { 100 };
            if event::poll(Duration::from_millis(wait))? {
                loop {
                    app.now = Instant::now();
                    match event::read()? {
                        Event::Key(k) => handle_key(&mut app, k),
                        Event::Mouse(m) => handle_mouse(&mut app, m),
                        _ => {}
                    }
                    if app.quit || !event::poll(Duration::ZERO)? { break; }
                }
            }
        }
    })();
    let _ = execute!(io::stdout(), DisableMouseCapture);
    ratatui::restore();
    res
}
