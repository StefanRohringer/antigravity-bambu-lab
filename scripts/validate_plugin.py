#!/usr/bin/env python3
"""Strict offline validator for Antigravity native plugins (`https://antigravity.google/schemas/v1/plugin.json`).

Mirrors `agy plugin validate [--strict] [--json] <plugin-dir>` using only the Python 3.10+ standard library.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import sys
from typing import Any
import xml.etree.ElementTree as ET

sys.dont_write_bytecode = True
os.environ.setdefault("PYTHONDONTWRITEBYTECODE", "1")

OFFICIAL_PLUGIN_SCHEMA = "https://antigravity.google/schemas/v1/plugin.json"
ALLOWED_MANIFEST_KEYS = frozenset(
    {
        "$schema",
        "name",
        "displayName",
        "description",
        "version",
        "disabled",
        "logo",
        "suggestedPrompts",
        "skills",
        "author",
        "homepage",
        "repository",
        "license",
        "keywords",
        "extensions",
    }
)
ALLOWED_AUTHOR_KEYS = frozenset({"name", "email", "url"})
KEBAB_NAME_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
AGENT_NAME_RE = re.compile(r"^[a-z0-9]+([-_][a-z0-9]+)*$")
SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?$")
FORBIDDEN_BRAND_PREFIXES = ("antigravity", "gemini", "claude", "cursor")
FORBIDDEN_DISPLAY_SUFFIXES = (" plugin", " mcp")
TOOL_HOOK_EVENTS = frozenset({"PreToolUse", "PostToolUse"})
FLAT_HOOK_EVENTS = frozenset({"SessionStart", "PreInvocation", "PostInvocation", "Stop"})
ALLOWED_AGENT_MODELS = frozenset({"inherit", "flash_lite", "flash", "pro"})
ALLOWED_EXEC_POLICIES = frozenset({"off", "auto", "eager", "sandbox"})
ALLOWED_RULE_TRIGGERS = frozenset({"always_on", "model_decision", "glob", "manual"})
MARKDOWN_REL_LINK_RE = re.compile(r"\[[^\]]+\]\(([^)#\s]+)\)")
HOOK_REL_SCRIPT_RE = re.compile(r"\./scripts/[A-Za-z0-9_./-]+")


def _parse_frontmatter(text: str) -> tuple[dict[str, Any] | None, str, list[str]]:
    """Minimal pure-stdlib YAML frontmatter parser supporting scalars, folded `>-`/`|`, and `- item` lists."""
    if not text.startswith("---\n"):
        return None, text, ["Missing opening YAML frontmatter delimiter '---'"]
    parts = text.split("\n---\n", 1)
    if len(parts) != 2:
        return None, text, ["Missing closing YAML frontmatter delimiter '---'"]

    raw_yaml = parts[0][4:]
    body = parts[1]
    data: dict[str, Any] = {}
    errors: list[str] = []
    lines = raw_yaml.splitlines()
    idx = 0
    while idx < len(lines):
        line = lines[idx]
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            idx += 1
            continue
        if line.startswith((" ", "\t")) or ":" not in line:
            errors.append(f"Unexpected YAML frontmatter line: {line!r}")
            idx += 1
            continue
        key, raw_val = line.split(":", 1)
        key = key.strip()
        val_str = raw_val.strip()

        if val_str in (">-", ">", "|-", "|"):
            folded = val_str.startswith(">")
            block_lines: list[str] = []
            idx += 1
            while idx < len(lines):
                nxt = lines[idx]
                if nxt.startswith((" ", "\t")) or not nxt.strip():
                    block_lines.append(nxt.strip() if folded else nxt.lstrip(" "))
                    idx += 1
                else:
                    break
            joined = (" ".join(x for x in block_lines if x) if folded else "\n".join(block_lines)).strip()
            data[key] = joined
            continue

        if val_str == "":
            items: list[str] = []
            idx += 1
            while idx < len(lines):
                nxt = lines[idx]
                nxt_strip = nxt.strip()
                if not nxt_strip or nxt_strip.startswith("#"):
                    idx += 1
                    continue
                if nxt.startswith((" ", "\t")) and nxt_strip.startswith("- "):
                    item_val = nxt_strip[2:].strip().strip("\"'")
                    items.append(item_val)
                    idx += 1
                else:
                    break
            data[key] = items
            continue

        if val_str.startswith("[") and val_str.endswith("]"):
            inner = val_str[1:-1].strip()
            data[key] = [x.strip().strip("\"'") for x in inner.split(",") if x.strip()] if inner else []
        elif val_str.lower() in ("true", "false"):
            data[key] = val_str.lower() == "true"
        elif (val_str.startswith('"') and val_str.endswith('"')) or (
            val_str.startswith("'") and val_str.endswith("'")
        ):
            data[key] = val_str[1:-1]
        else:
            data[key] = val_str
        idx += 1

    return data, body, errors


def validate_plugin_dir(plugin_dir: Path) -> dict[str, Any]:
    findings: list[dict[str, str]] = []

    def add_finding(severity: str, file_rel: str, message: str) -> None:
        findings.append({"severity": severity, "file": file_rel, "message": message})

    root = plugin_dir.resolve()
    if not root.is_dir():
        add_finding("error", ".", f"Plugin directory does not exist: {root}")
        return _build_report(findings, manifest_rel="plugin.json", plugin_name="", version="")

    agy_manifest = root / ".antigravity-plugin" / "plugin.json"
    root_manifest = root / "plugin.json"
    if agy_manifest.is_file():
        manifest_path = agy_manifest
        manifest_rel = ".antigravity-plugin/plugin.json"
        if root_manifest.is_file():
            add_finding("warning", "plugin.json", "Root plugin.json is shadowed by .antigravity-plugin/plugin.json.")
    elif root_manifest.is_file():
        manifest_path = root_manifest
        manifest_rel = "plugin.json"
    else:
        add_finding("error", "plugin.json", "Missing required plugin.json manifest.")
        return _build_report(findings, manifest_rel="plugin.json", plugin_name="", version="")

    allowed_root_entries = {
        "plugin.json",
        ".antigravity-plugin",
        "README.md",
        "LICENSE",
        "mcp_config.json",
        "hooks.json",
        "auth.json",
        "assets",
        "scripts",
        "skills",
        "agents",
        "rules",
        "themes",
        "sidecars",
    }
    for entry in sorted(root.iterdir(), key=lambda p: p.name):
        if entry.name not in allowed_root_entries:
            add_finding(
                "warning",
                entry.name,
                f"{entry.name!r} is not part of the official Antigravity plugin root layout and is ignored by the loader.",
            )
    if (root / "hooks" / "hooks.json").exists():
        add_finding("warning", "hooks/hooks.json", "hooks/hooks.json is ignored; place hooks.json at the plugin root.")

    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except Exception as exc:
        add_finding("error", manifest_rel, f"Invalid JSON in {manifest_rel}: {exc}")
        return _build_report(findings, manifest_rel=manifest_rel, plugin_name="", version="")

    if not isinstance(manifest, dict):
        add_finding("error", manifest_rel, "plugin.json root must be a JSON object.")
        return _build_report(findings, manifest_rel=manifest_rel, plugin_name="", version="")

    unknown_keys = sorted(set(manifest.keys()) - ALLOWED_MANIFEST_KEYS)
    for uk in unknown_keys:
        add_finding(
            "error",
            manifest_rel,
            f"Unknown property {uk!r} violates additionalProperties: false in {OFFICIAL_PLUGIN_SCHEMA}.",
        )

    schema_url = manifest.get("$schema")
    if schema_url != OFFICIAL_PLUGIN_SCHEMA:
        add_finding("warning", manifest_rel, f"Expected $schema {OFFICIAL_PLUGIN_SCHEMA!r}, got {schema_url!r}.")

    name = manifest.get("name")
    plugin_name = name if isinstance(name, str) else ""
    if not isinstance(name, str) or not KEBAB_NAME_RE.fullmatch(name):
        add_finding("error", manifest_rel, "Required 'name' must be lowercase kebab-case (^[a-z0-9]+(-[a-z0-9]+)*$).")
    else:
        for pref in FORBIDDEN_BRAND_PREFIXES:
            if name == pref or name.startswith(f"{pref}-"):
                add_finding("warning", manifest_rel, f"Plugin name {name!r} must not lead with {pref!r}.")

    display_name = manifest.get("displayName")
    if not isinstance(display_name, str) or not display_name.strip():
        add_finding("warning", manifest_rel, "Missing 'displayName' (required for Antigravity Marketplace).")
    else:
        dn_low = display_name.strip().lower()
        for pref in FORBIDDEN_BRAND_PREFIXES:
            if dn_low.startswith(pref):
                add_finding("warning", manifest_rel, f"displayName {display_name!r} must not lead with {pref.title()!r}.")
        if dn_low.startswith("bambu lab"):
            add_finding(
                "warning",
                manifest_rel,
                f"displayName {display_name!r} should not lead with 'Bambu Lab' (use '... for Bambu Lab' per trademark compatibility rules).",
            )
        for suf in FORBIDDEN_DISPLAY_SUFFIXES:
            if dn_low.endswith(suf):
                add_finding("warning", manifest_rel, f"displayName {display_name!r} should omit trailing {suf.strip()!r}.")

    version = manifest.get("version")
    version_str = version if isinstance(version, str) else ""
    if not isinstance(version, str) or not SEMVER_RE.fullmatch(version):
        add_finding("warning", manifest_rel, f"Expected Semantic Versioning 'version' (MAJOR.MINOR.PATCH), got {version!r}.")
    else:
        ver_file = root / "VERSION"
        if ver_file.is_file():
            file_ver = ver_file.read_text(encoding="utf-8").strip()
            if file_ver != version:
                add_finding("error", "VERSION", f"VERSION file ({file_ver!r}) does not match plugin.json ({version!r}).")

    desc = manifest.get("description")
    if not isinstance(desc, str) or not desc.strip():
        add_finding("warning", manifest_rel, "Missing 'description' (required for Antigravity Marketplace).")
    else:
        d_len = len(desc.strip())
        if d_len > 220 or d_len < 30:
            add_finding("warning", manifest_rel, f"description length ({d_len} chars) should be concise (120-160 recommended).")
        elif not (120 <= d_len <= 160):
            add_finding("note", manifest_rel, f"description length is {d_len} chars (120-160 chars recommended for Marketplace cards).")

    logo = manifest.get("logo")
    if not isinstance(logo, str) or not logo.strip():
        add_finding("warning", manifest_rel, "Missing 'logo' path (required for Antigravity Marketplace).")
    else:
        logo_path = (root / logo).resolve()
        if not str(logo_path).startswith(str(root)) or not logo_path.is_file():
            add_finding("warning", manifest_rel, f"Logo file {logo!r} does not exist inside plugin root.")
        elif logo_path.suffix.lower() == ".svg":
            _validate_svg_logo(logo_path, logo, add_finding)

    prompts = manifest.get("suggestedPrompts")
    if prompts is not None:
        if not isinstance(prompts, list) or len(prompts) > 3 or not all(isinstance(p, str) and p.strip() for p in prompts):
            add_finding("error", manifest_rel, "'suggestedPrompts' must be an array of 1-3 non-empty strings (maxItems: 3).")

    author = manifest.get("author")
    if author is None:
        add_finding("warning", manifest_rel, "Missing 'author' attribution (required for Antigravity Marketplace).")
    elif isinstance(author, dict):
        extra_author = sorted(set(author.keys()) - ALLOWED_AUTHOR_KEYS)
        for ea in extra_author:
            add_finding("error", manifest_rel, f"Unknown author property {ea!r} violates schema.")
        if not isinstance(author.get("name"), str) or not author["name"].strip():
            add_finding("warning", manifest_rel, "author.name should be a non-empty string.")
        if "url" in author and (not isinstance(author["url"], str) or not author["url"].startswith("https://")):
            add_finding("warning", manifest_rel, "author.url must use https://.")
    elif not isinstance(author, str) or not author.strip():
        add_finding("error", manifest_rel, "'author' must be a string or {name, email, url} object.")

    for url_field in ("homepage", "repository"):
        if url_field in manifest:
            u_val = manifest[url_field]
            if not isinstance(u_val, str) or not u_val.startswith("https://"):
                add_finding("warning", manifest_rel, f"{url_field!r} must be an https:// URL.")

    if "license" not in manifest or not isinstance(manifest["license"], str) or not manifest["license"].strip():
        add_finding("warning", manifest_rel, "Recommended SPDX 'license' identifier is missing.")

    if "keywords" in manifest:
        kws = manifest["keywords"]
        if not isinstance(kws, list) or not all(isinstance(k, str) and k.strip() for k in kws):
            add_finding("error", manifest_rel, "'keywords' must be an array of non-empty strings.")
        elif any(k != k.lower() for k in kws):
            add_finding("warning", manifest_rel, "'keywords' should all be lowercase.")

    if "extensions" in manifest:
        ext = manifest["extensions"]
        if not isinstance(ext, dict) or not all(isinstance(v, dict) for v in ext.values()):
            add_finding("error", manifest_rel, "'extensions' must be an object mapping namespace keys to objects.")

    if not (root / "README.md").is_file() and not (root / ".antigravity-plugin" / "README.md").is_file():
        add_finding("warning", "README.md", "Recommended pre-install README.md is missing.")

    # Validate mcp_config.json
    mcp_path = root / "mcp_config.json"
    if mcp_path.is_file():
        _validate_mcp_config(root, mcp_path, add_finding)

    # Validate hooks.json
    hooks_path = root / "hooks.json"
    if hooks_path.is_file():
        _validate_hooks_json(root, hooks_path, add_finding)

    # Validate skills/*/SKILL.md
    skills_dir = root / "skills"
    if skills_dir.is_dir():
        for skill_sub in sorted(p for p in skills_dir.iterdir() if p.is_dir()):
            _validate_skill_dir(root, skill_sub, add_finding)

    # Validate agents/*.md
    agents_dir = root / "agents"
    if agents_dir.is_dir():
        for agent_md in sorted(agents_dir.glob("*.md")):
            _validate_agent_md(root, agent_md, add_finding)

    # Validate rules/
    rules_dir = root / "rules"
    if rules_dir.is_dir():
        _validate_rules_dir(root, rules_dir, add_finding)

    # Validate 0755 executable bits on helper scripts and zero bytecode pollution
    _validate_executables_and_hygiene(root, add_finding)

    return _build_report(findings, manifest_rel=manifest_rel, plugin_name=plugin_name, version=version_str)


def _validate_svg_logo(logo_path: Path, logo_rel: str, add_finding: Any) -> None:
    try:
        tree = ET.fromstring(logo_path.read_text(encoding="utf-8"))
    except Exception as exc:
        add_finding("error", logo_rel, f"Invalid SVG XML: {exc}")
        return
    if not tree.tag.endswith("svg"):
        add_finding("error", logo_rel, "Root XML element of SVG logo must be <svg>.")
        return
    vb = tree.attrib.get("viewBox", "")
    vb_parts = vb.replace(",", " ").split()
    if len(vb_parts) == 4:
        try:
            w = float(vb_parts[2])
            h = float(vb_parts[3])
            if abs(w - h) > 0.01 or w < 128:
                add_finding("warning", logo_rel, f"SVG viewBox ({vb}) should be 1:1 square and >= 128x128.")
        except ValueError:
            add_finding("warning", logo_rel, f"Unable to parse numeric viewBox dimensions: {vb!r}.")
    else:
        add_finding("warning", logo_rel, "SVG logo should declare a 1:1 square viewBox='0 0 128 128'.")

    for elem in tree.iter():
        local_tag = elem.tag.split("}")[-1].lower()
        if local_tag == "script":
            add_finding("error", logo_rel, "SVG logo must not contain <script> tags.")
        for attr_k, attr_v in elem.attrib.items():
            if attr_k.lower().startswith("on"):
                add_finding("error", logo_rel, f"SVG logo contains forbidden event attribute {attr_k!r}.")
            if attr_k.endswith("href") and attr_v.lower().startswith(("http://", "https://", "javascript:")):
                add_finding("error", logo_rel, f"SVG logo contains external or script href {attr_v!r}.")


def _validate_mcp_config(root: Path, mcp_path: Path, add_finding: Any) -> None:
    try:
        cfg = json.loads(mcp_path.read_text(encoding="utf-8"))
    except Exception as exc:
        add_finding("error", "mcp_config.json", f"Invalid JSON: {exc}")
        return
    if not isinstance(cfg, dict) or not isinstance(cfg.get("mcpServers"), dict):
        add_finding("error", "mcp_config.json", "mcp_config.json must define an 'mcpServers' object.")
        return
    if "variables" in cfg:
        add_finding(
            "error",
            "mcp_config.json",
            "'variables' must be scoped inside mcpServers.<server>.variables, not at the root of mcp_config.json.",
        )
    for srv_name, srv in cfg["mcpServers"].items():
        if not isinstance(srv, dict):
            add_finding("error", "mcp_config.json", f"Server {srv_name!r} must be a JSON object.")
            continue
        env_map = srv.get("env")
        if isinstance(env_map, dict):
            for reserved in ("PLUGIN_ROOT", "PLUGIN_DATA"):
                if reserved in env_map:
                    add_finding(
                        "warning",
                        "mcp_config.json",
                        f"Server {srv_name!r} duplicates automatically exported {reserved!r} in 'env'.",
                    )
        args = srv.get("args", [])
        if isinstance(args, list):
            for arg in args:
                if isinstance(arg, str) and arg.startswith("${PLUGIN_ROOT}/"):
                    rel_script = arg[len("${PLUGIN_ROOT}/") :]
                    if not (root / rel_script).exists():
                        add_finding(
                            "error",
                            "mcp_config.json",
                            f"Server {srv_name!r} references missing path '${{PLUGIN_ROOT}}/{rel_script}'.",
                        )
        if srv.get("variables"):
            add_finding(
                "note",
                "mcp_config.json",
                f"Server {srv_name!r} declares MCP 'variables'; plugin installs disabled until configured.",
            )


def _validate_hooks_json(root: Path, hooks_path: Path, add_finding: Any) -> None:
    try:
        doc = json.loads(hooks_path.read_text(encoding="utf-8"))
    except Exception as exc:
        add_finding("error", "hooks.json", f"Invalid JSON: {exc}")
        return
    if not isinstance(doc, dict) or not doc:
        add_finding("error", "hooks.json", "hooks.json must contain at least one named hook group object.")
        return
    for group_name, group in doc.items():
        if not isinstance(group, dict):
            add_finding("error", "hooks.json", f"Hook group {group_name!r} must be a JSON object.")
            continue
        if "enabled" in group and not isinstance(group["enabled"], bool):
            add_finding("error", "hooks.json", f"Hook group {group_name!r} 'enabled' must be a boolean.")
        for key, val in group.items():
            if key == "enabled":
                continue
            if key in TOOL_HOOK_EVENTS:
                if not isinstance(val, list):
                    add_finding("error", "hooks.json", f"{group_name}.{key} must be an array of matcher rules.")
                    continue
                for rule in val:
                    if not isinstance(rule, dict) or "matcher" not in rule or not isinstance(rule.get("hooks"), list):
                        add_finding("error", "hooks.json", f"{group_name}.{key} entries require 'matcher' and 'hooks'.")
                        continue
                    try:
                        re.compile(str(rule["matcher"]))
                    except re.error as exc:
                        add_finding("error", "hooks.json", f"Invalid regex in {group_name}.{key} matcher: {exc}")
                    for h in rule["hooks"]:
                        _check_hook_handler(root, f"{group_name}.{key}", h, add_finding)
            elif key in FLAT_HOOK_EVENTS:
                if not isinstance(val, list):
                    add_finding("error", "hooks.json", f"{group_name}.{key} must be a flat array of handler objects.")
                    continue
                for h in val:
                    if isinstance(h, dict) and "hooks" in h and "matcher" in h:
                        add_finding(
                            "error",
                            "hooks.json",
                            f"{group_name}.{key} must use a flat handler array without 'matcher'/'hooks' wrapper.",
                        )
                    else:
                        _check_hook_handler(root, f"{group_name}.{key}", h, add_finding)
            else:
                add_finding("warning", "hooks.json", f"Unrecognized hook event {key!r} in group {group_name!r}.")


def _check_hook_handler(root: Path, ctx: str, handler: Any, add_finding: Any) -> None:
    if not isinstance(handler, dict) or handler.get("type") != "command" or not isinstance(handler.get("command"), str):
        add_finding("error", "hooks.json", f"Handler in {ctx} must have type='command' and string 'command'.")
        return
    cmd = handler["command"]
    if "${PLUGIN_ROOT}" in cmd:
        add_finding(
            "warning",
            "hooks.json",
            f"Handler in {ctx} references '${{PLUGIN_ROOT}}'; native hooks execute with cwd=<plugin-root> and should use relative './scripts/...' paths.",
        )
    for rel_match in HOOK_REL_SCRIPT_RE.findall(cmd):
        rel_clean = rel_match[2:]  # strip leading ./
        if not (root / rel_clean).is_file():
            add_finding("error", "hooks.json", f"Handler in {ctx} references missing relative script {rel_match!r}.")


def _validate_skill_dir(root: Path, skill_dir: Path, add_finding: Any) -> None:
    rel_file = f"skills/{skill_dir.name}/SKILL.md"
    skill_md = skill_dir / "SKILL.md"
    if not skill_md.is_file():
        add_finding("error", rel_file, f"Skill directory {skill_dir.name!r} is missing SKILL.md.")
        return
    fm, body, errs = _parse_frontmatter(skill_md.read_text(encoding="utf-8"))
    for e in errs:
        add_finding("error", rel_file, e)
    if fm is None:
        return
    s_name = fm.get("name")
    if not isinstance(s_name, str) or not KEBAB_NAME_RE.fullmatch(s_name) or len(s_name) > 64:
        add_finding("error", rel_file, f"Skill frontmatter 'name' ({s_name!r}) must be lowercase kebab-case (1-64 chars).")
    elif s_name != skill_dir.name:
        add_finding(
            "error",
            rel_file,
            f"Skill frontmatter name {s_name!r} must match parent directory name {skill_dir.name!r}.",
        )
    s_desc = fm.get("description")
    if not isinstance(s_desc, str) or not (1 <= len(s_desc.strip()) <= 1024):
        add_finding("error", rel_file, "Skill frontmatter 'description' is required and must be 1-1024 characters.")
    if not body.strip():
        add_finding("warning", rel_file, "Skill markdown body is empty.")

    for target in MARKDOWN_REL_LINK_RE.findall(body):
        if target.startswith(("http://", "https://", "mailto:", "antigravity://", "ui://")):
            continue
        resolved = (skill_dir / target).resolve()
        if not resolved.exists():
            add_finding("error", rel_file, f"Broken relative link {target!r} in {rel_file}.")


def _validate_agent_md(root: Path, agent_md: Path, add_finding: Any) -> None:
    rel_file = f"agents/{agent_md.name}"
    fm, body, errs = _parse_frontmatter(agent_md.read_text(encoding="utf-8"))
    for e in errs:
        add_finding("error", rel_file, e)
    if fm is None:
        return
    a_name = fm.get("name")
    if not isinstance(a_name, str) or not AGENT_NAME_RE.fullmatch(a_name):
        add_finding("error", rel_file, f"Agent frontmatter 'name' ({a_name!r}) must be lowercase kebab-case.")
    a_desc = fm.get("description")
    if not isinstance(a_desc, str) or not a_desc.strip():
        add_finding("error", rel_file, "Agent frontmatter 'description' is required.")
    if "model" in fm and fm["model"] not in ALLOWED_AGENT_MODELS:
        add_finding("error", rel_file, f"Unsupported agent 'model' {fm['model']!r}.")
    if "commandExecutionPolicy" in fm and fm["commandExecutionPolicy"] not in ALLOWED_EXEC_POLICIES:
        add_finding("error", rel_file, f"Unsupported 'commandExecutionPolicy' {fm['commandExecutionPolicy']!r}.")
    for bool_key in ("mainAgent", "subagent", "inheritMcp", "inheritCustomizations"):
        if bool_key in fm and not isinstance(fm[bool_key], bool):
            add_finding("error", rel_file, f"Agent field {bool_key!r} must be a boolean.")
    if "skills" in fm:
        if not isinstance(fm["skills"], list):
            add_finding("error", rel_file, "Agent 'skills' field must be a YAML list of skill paths.")
        else:
            for sp in fm["skills"]:
                sp_dir = root / str(sp)
                if not (sp_dir / "SKILL.md").is_file():
                    add_finding("error", rel_file, f"Agent references missing skill path {sp!r}.")
    if not body.strip():
        add_finding("warning", rel_file, "Agent system prompt body is empty.")


def _validate_rules_dir(root: Path, rules_dir: Path, add_finding: Any) -> None:
    for rule_md in sorted(rules_dir.glob("*.md")):
        rel_file = f"rules/{rule_md.name}"
        raw_bytes = rule_md.read_bytes()
        if len(raw_bytes) >= 24_000:
            add_finding("warning", rel_file, f"{rel_file} ({len(raw_bytes)} bytes) exceeds 24,000-byte context budget.")
        text = raw_bytes.decode("utf-8")
        if rule_md.name in ("AGENTS.md", "GEMINI.md"):
            if not text.strip():
                add_finding("error", rel_file, f"{rel_file} must not be empty.")
            continue

        fm, body, errs = _parse_frontmatter(text)
        for e in errs:
            add_finding("error", rel_file, e)
        if fm is None:
            continue
        trigger = fm.get("trigger")
        if trigger not in ALLOWED_RULE_TRIGGERS:
            add_finding("error", rel_file, f"Rule 'trigger' must be one of {sorted(ALLOWED_RULE_TRIGGERS)}, got {trigger!r}.")
        if trigger == "glob":
            globs_val = fm.get("globs")
            if isinstance(globs_val, list):
                add_finding(
                    "error",
                    rel_file,
                    "Rule 'globs' must be a comma-separated string (\"**/*.stl, **/*.3mf\"), NOT a YAML array.",
                )
            elif not isinstance(globs_val, str) or not globs_val.strip():
                add_finding("error", rel_file, "Glob-triggered rule requires a non-empty comma-separated 'globs' string.")
        if trigger == "model_decision":
            r_desc = fm.get("description")
            if not isinstance(r_desc, str) or not r_desc.strip():
                add_finding("error", rel_file, "model_decision rule requires a non-empty 'description'.")
        if not body.strip():
            add_finding("warning", rel_file, "Rule markdown body is empty.")


def _validate_executables_and_hygiene(root: Path, add_finding: Any) -> None:
    script_candidates: list[Path] = []
    top_scripts = root / "scripts"
    if top_scripts.is_dir():
        for p in sorted(top_scripts.iterdir()):
            if p.is_file() and p.suffix in (".py", ".sh") and p.name != "__init__.py":
                script_candidates.append(p)
    skills_dir = root / "skills"
    if skills_dir.is_dir():
        for p in sorted(skills_dir.glob("*/scripts/*")):
            if p.is_file() and p.suffix in (".py", ".sh") and p.name != "__init__.py":
                script_candidates.append(p)

    for sp in script_candidates:
        rel = str(sp.relative_to(root))
        if os.name != "nt" and not os.access(sp, os.X_OK):
            add_finding("warning", rel, f"Helper executable {rel!r} should have 0755 executable permissions.")

    for pyc in sorted(root.rglob("__pycache__")):
        add_finding("error", str(pyc.relative_to(root)), "Bytecode __pycache__ directory must not be bundled in plugin root.")
    for pyc_file in sorted(list(root.rglob("*.pyc")) + list(root.rglob("*.pyo"))):
        add_finding("error", str(pyc_file.relative_to(root)), "Compiled bytecode file must not be bundled in plugin root.")


def _build_report(
    findings: list[dict[str, str]],
    *,
    manifest_rel: str,
    plugin_name: str,
    version: str,
) -> dict[str, Any]:
    counts = {"error": 0, "warning": 0, "note": 0}
    for f in findings:
        sev = f["severity"]
        counts[sev] = counts.get(sev, 0) + 1
    return {
        "valid": counts["error"] == 0,
        "strict_valid": counts["error"] == 0 and counts["warning"] == 0,
        "manifest": manifest_rel,
        "plugin_name": plugin_name,
        "version": version,
        "counts": counts,
        "findings": findings,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="validate_plugin.py",
        description="Validate an Antigravity plugin directory against the official v1 schema and pre-publish checklist.",
    )
    parser.add_argument(
        "plugin_dir",
        nargs="?",
        default=str(Path(__file__).resolve().parents[1] / "plugins" / "bambu-lab"),
        help="Path to plugin root directory (defaults to plugins/bambu-lab).",
    )
    parser.add_argument("--strict", action="store_true", help="Fail (exit 1) on warnings as well as errors.")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Emit validation report as JSON.")
    args = parser.parse_args(argv)

    report = validate_plugin_dir(Path(args.plugin_dir))
    passed = report["strict_valid"] if args.strict else report["valid"]

    if args.as_json:
        sys.stdout.write(json.dumps(report, indent=2) + "\n")
    else:
        status = "PASSED" if passed else "FAILED"
        mode = "strict" if args.strict else "standard"
        sys.stdout.write(
            f"[{status}] Antigravity plugin validation ({mode}): "
            f"{report['plugin_name'] or '<unknown>'} v{report['version'] or '?'} "
            f"({report['counts']['error']} errors, {report['counts']['warning']} warnings, {report['counts']['note']} notes)\n"
        )
        for item in report["findings"]:
            sys.stdout.write(f"  - [{item['severity'].upper()}] {item['file']}: {item['message']}\n")

    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
