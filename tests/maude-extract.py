"""Test helper: run code against the pure parts of light/maude.py without importing it (textual may be absent).
Usage: python3 -I tests/maude-extract.py light/maude.py 'python code; the value of the last expression is printed'
Only the top-level names listed in WANT are executed (the state, model-list, settings and command helpers)."""
import __future__
import ast
import datetime
import hashlib
import json
import ntpath
import os
import re
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
import urllib.request
from pathlib import Path

WANT = {
    "DISABLE_FLAGS", "PERPLEXITY_FLAGS", "NOUPDATE_FLAGS", "flag_on", "content_mtime", "_MTIMES", "DATES_FILE", "_DATES_LOCK", "_read_dates", "save_dates", "move_date", "KIRO_MIN_VERSION", "kiro_version", "kiro_min_check",
    "MODEL_AUTO", "DEFAULT_MODEL", "STATE_DIR", "MODEL_FILE", "OLD_MODEL_FILE", "AGENTS", "AI_TOOLS", "AGENT_DISPLAY", "agent_display", "DEFAULT_TOOL",
    "TOOL_FILE", "OLD_TOOL_FILE", "AGENT_MODELS_FILE", "NATIVE_APPROVED_AGENTS", "FALLBACK_AGENT", "SETTINGS_FILE",
    "SETTINGS_DEFAULTS", "EFFORTS", "DEFAULT_EFFORT", "EFFORT_LABELS", "EFFORT_AGENTS", "RESUME_FALLBACK_AGENTS",
    "MODEL_ID_RE", "MODEL_SLOTS", "UPDATE_URL", "UPDATE_HOUR", "MODELS_URL", "MODELS_DEFAULT_FILE", "MODELS_USER_FILE",
    "MODELS_STAMP", "MODELS_FALLBACK_JSON", "AGENT_BINARIES", "AGENT_BIN", "PPLX_AGENT", "PPLX_SCRIPT", "PPLX_URL", "valid_pplx_tui", "fetch_pplx_tui", "INSTALL_LABEL", "CLAUDE_ALIASES", "CLAUDE_ID_RE",
    "LABEL_MAX", "CONFIG_VERSION", "claude_model_ok", "model_ok", "default_model", "agent_retry_fresh",
    "tool_model_passed", "agent_exit_note", "_clean_label", "initial_selection", "_parse_settings", "recall_model",
    "remember_model", "NORMAL_QUIT_CODES", "agent_quit_normally",
    "current_platform", "is_native", "read_tool", "save_tool", "valid_model_id", "effort_for", "effort_args", "tool_command", "parse_model_pref",
    "format_model_pref", "_model_entries", "parse_models_config", "validate_models_bytes", "_read_json",
    "load_models_config", "agent_models", "provider_models", "PROVIDER_MODEL_AGENTS", "resolve_model", "maybe_update_models", "updates_off", "load_settings", "save_settings",
    "agent_allowed", "restrict_agent", "read_agent_models", "save_agent_model", "maude_dir",
    "_decode_state", "_migrate_state", "_read_state", "_write_state", "read_model_effort", "_save_model_effort",
    "AGENT_UPDATES_FILE", "AGENT_UPDATE_SECS", "agent_update_due", "agent_update_prompt", "read_agent_updates",
    "record_agent_update", "offer_agent_update", "agent_update_question", "AGENT_LIB", "sandbox_install_agent", "sandbox_agent_run", "sandbox_agent_path", "LOCAL_BIN_AGENTS", "NPM_PACKAGES", "_SHADOW_SAID", "_warn_shadow",
    "USAGE_MODES", "KEY_ONLY_PLATFORMS", "USAGE_AGENTS", "USAGE_PLATFORMS", "USAGE_WORK_BY_DEFAULT", "USAGE_HOME_TOO", "USAGE_OFF_BY_DEFAULT", "usage_defaults", "load_usage", "split_on", "eff_tag", "default_choice", "PROVIDER_IDS", "PROVIDER_LABELS", "launch_keep", "feature_cell", "plat_projects_dir", "PROJECTS_DIR", "usage_share_file", "write_usage_share", "seed_usage_share", "seed_share", "agent_allowed_in", "platform_allowed_in", "_pkey", "_write_private", "PROJECTS_FILE", "PROJECT_FIELDS", "AGENT_PROVIDERS", "LOGIN_PLATFORM", "PLATFORM_LOGIN", "norm_provider", "CUSTOM_FIT", "PLATFORM_ENV", "ALWAYS_SCRUB_ENV", "_BEDROCK_PROFILE_RE", "_project_record", "_project_key", "load_projects", "_load_local_projects", "_store_projects", "TAGS_SHARE", "USAGE_SHARE", "SHARE_DIR", "_share_dir_linked", "_read_share_json", "_share_tags", "_share_key", "_sync_share_tags", "seed_tags_share", "SHARE_TAGS_OK", "clear_project_tag", "move_project_record", "save_project", "forget_project", "project_tag", "provider_block", "tick_warning", "tick_warnings", "allowed_providers", "allowed_agents", "valid_choice", "scrub_env", "detect_claude_backend", "SPLIT_MARK", "mark_split_used", "clear_all_tags", "_untagged", "_write_projects",
    "KEY_VAR", "opencode_url_error", "CUSTOM_TYPES", "OC_PROVIDER_ID", "CUSTOM_PROVIDER_ID", "CUSTOM_KEY_VAR", "CRUSH_BASE_URL", "CRUSH_TYPE", "_custom_parts", "_anthropic_base", "_model_pick", "opencode_launch", "crush_launch", "_toml_str", "CODEX_CLOUD", "CODEX_BEDROCK_ID", "CODEX_FOUNDRY_KEY_VAR", "_BEDROCK_PROFILE_RE", "foundry_openai_url", "codex_launch", "grok_launch", "provider_models",
    "slugify", "clear_project_tag", "claude_projects_dir", "claude_history_names", "move_claude_history", "move_project_record", "pplx_history_file", "move_pplx_history", "valid_project_name", "WIN_RESERVED_RE", "_leave_cwd", "rename_project",
    "KIRO_WSL_URL", "KIRO_WSL_SHA256", "kiro_wsl_script", "kiro_login",
    "BACKUP_TOOL", "BACKUP_MARKER", "backup_after_agent", "WSL_MOVE_TIMEOUT", "WSL_MOVE_CODE", "wsl_move_history", "finish_claude_swap", "read_model", "read_effort", "save_model", "save_effort", "replace_retry", "_mac_has_claude_sessions",
    "soft_delete", "KEYCHAIN_BEGIN", "KEYCHAIN_END", "KEYCHAIN_BLOCK", "KEYCHAIN_LEGACY_MARKER", "_strip_sentinel_block",
    "_strip_legacy_keychain_block", "_bash_ok", "_strip_orphan_fi_before_keychain", "_normalise_keychain_pipeline",
    "_read_bashrc", "_write_bashrc", "fix_bashrc_orphan_fi", "add_keychain_to_bashrc", "stop_kanna",
    "_win_local", "_git_config_path", "_read_small", "_SMALL_FILE_MAX", "_GIT_SECTION", "_git_config_value",
    "parse_git_origin_url", "git_origin_from_config", "git_remote_origin_url",
}
src = open(sys.argv[1], encoding="utf-8").read()
ns = {"ntpath": ntpath, "stat": stat, "hashlib": hashlib, "os": os, "re": re, "json": json, "time": time, "tempfile": tempfile, "shutil": shutil, "signal": signal, "shlex": shlex, "threading": threading,
      "subprocess": subprocess, "urllib": urllib, "datetime": datetime.datetime, "Path": Path,
      "unicodedata": unicodedata, "sys": sys, "IS_WIN": False, "IS_MAC": False, "NATIVE": False}
flags = __future__.annotations.compiler_flag
for n in ast.parse(src).body:
    names = {t.id for t in getattr(n, "targets", []) if isinstance(t, ast.Name)} | {getattr(n, "name", "")}
    if names & WANT:
        exec(compile(ast.Module([n], []), "maude.py", "exec", flags=flags), ns)
tree = ast.parse(sys.argv[2])
last = tree.body.pop() if tree.body and isinstance(tree.body[-1], ast.Expr) else None
exec(compile(tree, "test", "exec"), ns)
if last is not None:
    print(eval(compile(ast.Expression(last.value), "test", "eval"), ns))
