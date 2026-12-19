package main

// Fake data only. Nothing here is read from or written to disk.

type project struct {
	name   string
	opened string
	tag    string // "Home" or "Work"
	gh     bool
	agent  int
	prov   int
	model  int
}

type agentDef struct {
	name   string
	provs  []string
	models []string
	home   bool // Home only (not allowed for Work projects)
}

var agents = []agentDef{
	{"Claude Code", []string{"Anthropic", "AWS Bedrock", "Azure Foundry", "Own login"}, []string{"auto", "opus", "sonnet", "haiku", "fable"}, false},
	{"Codex", []string{"OpenAI", "Azure Foundry", "Own login"}, []string{"auto", "gpt-5.5", "gpt-5-codex", "o4-mini"}, false},
	{"Crush", []string{"Anthropic", "OpenRouter", "Fireworks", "Own login"}, []string{"auto", "sonnet", "glm-5", "qwen3-coder"}, true},
	{"GitHub Copilot", []string{"Own login"}, []string{"auto", "gpt-5", "sonnet"}, false},
	{"Grok", []string{"xAI", "Own login"}, []string{"auto", "grok-4", "grok-code"}, false},
	{"Kiro CLI", []string{"AWS Kiro", "Own login"}, []string{"auto"}, false},
	{"OpenCode", []string{"OpenRouter", "Anthropic", "OpenAI", "Own login"}, []string{"auto", "glm-5", "kimi-k2", "sonnet"}, true},
	{"Perplexity", []string{"Perplexity"}, []string{"auto", "sonar", "sonar-pro", "sonar-reasoning"}, false},
}

func allowed(agent int, tag string) bool { return !(agents[agent].home && tag == "Work") }

func fakeProjects() []project {
	return []project{
		{"banana", "2 hours ago", "Home", true, 0, 0, 1},
		{"orchard-api", "5 hours ago", "Work", true, 0, 2, 2},
		{"tideline", "yesterday", "Home", false, 1, 0, 1},
		{"quartz-notes", "yesterday", "Home", true, 2, 1, 2},
		{"ledger-sync", "2 days ago", "Work", true, 0, 1, 1},
		{"night-owl", "3 days ago", "Home", false, 6, 0, 1},
		{"harvest-moon", "4 days ago", "Home", true, 0, 3, 3},
		{"grid-planner", "5 days ago", "Work", true, 1, 1, 2},
		{"paper-planes", "1 week ago", "Home", false, 3, 0, 0},
		{"copper-docs", "1 week ago", "Work", true, 0, 2, 4},
		{"lantern", "2 weeks ago", "Home", true, 4, 0, 1},
		{"saltmarsh", "3 weeks ago", "Home", false, 7, 0, 2},
		{"kiln-ui", "1 month ago", "Work", true, 5, 0, 0},
		{"old-sandbox", "2 months ago", "Home", false, 0, 3, 0},
	}
}
