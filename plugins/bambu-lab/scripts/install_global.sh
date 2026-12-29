#!/usr/bin/env bash
# Install or update the `bambu-lab` Antigravity plugin into Antigravity's global discovery directory
# (~/.gemini/config/plugins/bambu-lab) or a custom target directory (Linux & macOS Bash 3.2+ compatible).
set -euo pipefail

usage() {
  cat <<'EOF'
Usage: install_global.sh [OPTIONS]

Options:
  --target-dir <dir>  Target installation directory (default: ~/.gemini/config/plugins/bambu-lab)
  --data-dir <dir>    Optional ${PLUGIN_DATA} directory for --bootstrap / --verify
                      (default: $PLUGIN_DATA or ~/.local/share/antigravity-bambu-lab)
  --bootstrap, --bootstrap-venv
                      Provision ${PLUGIN_DATA}/venv immediately with runtime CAD/mesh/slicer packages
  --verify            Run offline post-install manifest, safety-hook, MCP, bridge, and bytecode checks
  --dry-run           Validate paths and print planned actions without modifying the filesystem
  -V, --version       Print plugin version and exit
  -h, --help          Show this help message
EOF
}

# Dereference symlinked ${BASH_SOURCE[0]} using a Bash 3.2 / macOS BSD-compatible loop (no GNU readlink -f).
resolve_script_source_dir() {
  local source_path="${BASH_SOURCE[0]}"
  local source_dir=""
  local link_target=""
  local hops=0
  while [ -L "${source_path}" ]; do
    hops=$((hops + 1))
    if [ "${hops}" -gt 25 ]; then
      echo "ERROR: Symlink loop detected while resolving installer path '${BASH_SOURCE[0]}'." >&2
      exit 2
    fi
    source_dir="$(cd -P "$(dirname "${source_path}")" && pwd -P)"
    link_target="$(readlink "${source_path}")"
    if [[ "${link_target}" == /* ]]; then
      source_path="${link_target}"
    else
      source_path="${source_dir}/${link_target}"
    fi
  done
  cd -P "$(dirname "${source_path}")" && pwd -P
}

# Canonicalize a target path WITHOUT creating directories on disk (safe before --dry-run and delete guards).
canonicalize_nonexistent_path() {
  local raw_input="$1"
  local hop_depth="${2:-0}"
  if [ "${hop_depth}" -gt 25 ]; then
    echo "ERROR: Symlink loop detected while canonicalizing path '${raw_input}'." >&2
    return 2
  fi

  # Expand leading ~ against $HOME if set
  if [[ "${raw_input}" == "~" ]]; then
    if [[ -z "${HOME:-}" ]]; then
      echo "ERROR: Cannot expand '~' when HOME is unset." >&2
      return 2
    fi
    raw_input="${HOME}"
  elif [[ "${raw_input}" == "~/"* ]]; then
    if [[ -z "${HOME:-}" ]]; then
      echo "ERROR: Cannot expand '~/' when HOME is unset." >&2
      return 2
    fi
    raw_input="${HOME}/${raw_input#~/}"
  fi

  local abs_path=""
  if [[ "${raw_input}" == /* ]]; then
    abs_path="${raw_input}"
  else
    abs_path="$(pwd -P)/${raw_input}"
  fi

  # Lexically normalize '.', '..', and repeated slashes into norm_parts array
  local IFS='/'
  local raw_parts=()
  read -r -a raw_parts <<< "${abs_path}"
  local norm_parts=()
  local part=""
  local n_len=0
  for part in ${raw_parts[@]+"${raw_parts[@]}"}; do
    if [[ -z "${part}" || "${part}" == "." ]]; then
      continue
    elif [[ "${part}" == ".." ]]; then
      n_len="${#norm_parts[@]}"
      if [ "${n_len}" -gt 0 ]; then
        unset "norm_parts[$((n_len - 1))]"
        norm_parts=(${norm_parts[@]+"${norm_parts[@]}"})
      fi
    else
      norm_parts+=("${part}")
    fi
  done

  local total="${#norm_parts[@]}"
  if [ "${total}" -eq 0 ]; then
    printf '/\n'
    return 0
  fi

  # Walk from deepest prefix upward to find the deepest existing filesystem entry
  local split_idx="${total}"
  local probe=""
  local i=0
  while [ "${split_idx}" -gt 0 ]; do
    probe=""
    i=0
    while [ "${i}" -lt "${split_idx}" ]; do
      probe="${probe}/${norm_parts[${i}]}"
      i=$((i + 1))
    done
    if [[ -e "${probe}" || -L "${probe}" ]]; then
      break
    fi
    split_idx=$((split_idx - 1))
  done

  local resolved_base="/"
  if [ "${split_idx}" -gt 0 ]; then
    if [ -L "${probe}" ]; then
      local link_dest=""
      link_dest="$(readlink "${probe}")"
      local link_parent=""
      link_parent="$(cd -P "$(dirname "${probe}")" && pwd -P)"
      local combined_target=""
      if [[ "${link_dest}" == /* ]]; then
        combined_target="${link_dest}"
      else
        combined_target="${link_parent}/${link_dest}"
      fi
      i="${split_idx}"
      while [ "${i}" -lt "${total}" ]; do
        combined_target="${combined_target}/${norm_parts[${i}]}"
        i=$((i + 1))
      done
      canonicalize_nonexistent_path "${combined_target}" "$((hop_depth + 1))"
      return $?
    elif [ -d "${probe}" ]; then
      resolved_base="$(cd -P "${probe}" && pwd -P)"
    else
      local file_parent=""
      file_parent="$(cd -P "$(dirname "${probe}")" && pwd -P)"
      if [[ "${file_parent}" == "/" ]]; then
        resolved_base="/$(basename "${probe}")"
      else
        resolved_base="${file_parent}/$(basename "${probe}")"
      fi
    fi
  fi

  local out="${resolved_base}"
  i="${split_idx}"
  while [ "${i}" -lt "${total}" ]; do
    if [[ "${out}" == "/" ]]; then
      out="/${norm_parts[${i}]}"
    else
      out="${out}/${norm_parts[${i}]}"
    fi
    i=$((i + 1))
  done
  printf '%s\n' "${out}"
}

TARGET_DIR=""
TARGET_DIR_EXPLICIT=0
DATA_DIR=""
DRY_RUN=0
BOOTSTRAP_VENV=0
VERIFY_INSTALL=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --target-dir)
      if [[ $# -lt 2 || -z "${2:-}" || "${2:-}" == --* ]]; then
        echo "ERROR: --target-dir requires a non-empty directory path argument." >&2
        usage >&2
        exit 2
      fi
      TARGET_DIR="$2"
      TARGET_DIR_EXPLICIT=1
      shift 2
      ;;
    --target-dir=*)
      TARGET_DIR="${1#*=}"
      TARGET_DIR_EXPLICIT=1
      if [[ -z "${TARGET_DIR// /}" ]]; then
        echo "ERROR: --target-dir requires a non-empty directory path argument." >&2
        usage >&2
        exit 2
      fi
      shift
      ;;
    --data-dir)
      if [[ $# -lt 2 || -z "${2:-}" || "${2:-}" == --* ]]; then
        echo "ERROR: --data-dir requires a non-empty directory path argument." >&2
        usage >&2
        exit 2
      fi
      DATA_DIR="$2"
      shift 2
      ;;
    --data-dir=*)
      DATA_DIR="${1#*=}"
      if [[ -z "${DATA_DIR// /}" ]]; then
        echo "ERROR: --data-dir requires a non-empty directory path argument." >&2
        usage >&2
        exit 2
      fi
      shift
      ;;
    --bootstrap|--bootstrap-venv)
      BOOTSTRAP_VENV=1
      shift
      ;;
    --verify)
      VERIFY_INSTALL=1
      shift
      ;;
    --dry-run)
      DRY_RUN=1
      shift
      ;;
    -V|--version)
      _sdir="$(resolve_script_source_dir)"
      _psrc="$(cd -P "${_sdir}/.." && pwd -P)"
      _pver="1.1.0"
      if [[ -f "${_psrc}/VERSION" ]]; then
        IFS= read -r _pver < "${_psrc}/VERSION" || true
        _pver="${_pver//[[:space:]]/}"
      fi
      printf 'bambu-lab %s\n' "${_pver:-1.1.0}"
      exit 0
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "ERROR: Unknown option '$1'." >&2
      usage >&2
      exit 2
      ;;
  esac
done

if [[ "${TARGET_DIR_EXPLICIT}" -eq 0 ]]; then
  if [[ -z "${HOME:-}" || -z "${HOME// /}" ]]; then
    echo "ERROR: HOME is unset; pass --target-dir <dir> explicitly." >&2
    exit 2
  fi
  TARGET_DIR="${HOME}/.gemini/config/plugins/bambu-lab"
fi

if [[ -z "${TARGET_DIR// /}" ]]; then
  echo "ERROR: Target installation directory must not be empty or whitespace." >&2
  exit 2
fi

SCRIPT_DIR="$(resolve_script_source_dir)"
PLUGIN_SRC="$(cd -P "${SCRIPT_DIR}/.." && pwd -P)"
TARGET_CANON="$(canonicalize_nonexistent_path "${TARGET_DIR}")"

HOME_CANON=""
if [[ -n "${HOME:-}" && -n "${HOME// /}" ]]; then
  HOME_CANON="$(canonicalize_nonexistent_path "${HOME}")"
fi

# Destructive-delete safety guards (checked BEFORE --dry-run, mkdir -p, rsync --delete, or rm -rf)
if [[ "${TARGET_CANON}" == "/" ]]; then
  echo "ERROR: Refusing unsafe --target-dir resolving to filesystem root '/'." >&2
  exit 2
fi

if [[ -n "${HOME_CANON}" ]]; then
  if [[ "${TARGET_CANON}" == "${HOME_CANON}" \
     || "${TARGET_CANON}" == "${HOME_CANON}/.gemini" \
     || "${TARGET_CANON}" == "${HOME_CANON}/.gemini/config" \
     || "${TARGET_CANON}" == "${HOME_CANON}/.gemini/config/plugins" ]]; then
    echo "ERROR: Refusing unsafe --target-dir '${TARGET_CANON}' (matches HOME or shared Antigravity config parent directory)." >&2
    exit 2
  fi
fi

if [[ "${TARGET_CANON}" == "${PLUGIN_SRC}" ]]; then
  echo "ERROR: Refusing --target-dir '${TARGET_CANON}' equal to plugin source tree '${PLUGIN_SRC}'." >&2
  exit 2
fi

if [[ "${TARGET_CANON}" == "${PLUGIN_SRC}/"* ]]; then
  echo "ERROR: Refusing --target-dir '${TARGET_CANON}' inside plugin source tree '${PLUGIN_SRC}'." >&2
  exit 2
fi

if [[ "${PLUGIN_SRC}" == "${TARGET_CANON}/"* ]]; then
  echo "ERROR: Refusing --target-dir '${TARGET_CANON}' because it is an ancestor directory containing '${PLUGIN_SRC}'." >&2
  exit 2
fi

if [[ -e "${TARGET_DIR}" && ! -d "${TARGET_DIR}" ]] || [[ -e "${TARGET_CANON}" && ! -d "${TARGET_CANON}" ]]; then
  echo "ERROR: Refusing --target-dir '${TARGET_DIR}' because it exists as a non-directory file." >&2
  exit 2
fi

DATA_CANON=""
if [[ -n "${DATA_DIR}" ]]; then
  DATA_CANON="$(canonicalize_nonexistent_path "${DATA_DIR}")"
  if [[ "${DATA_CANON}" == "/" \
     || "${DATA_CANON}" == "${PLUGIN_SRC}" \
     || "${DATA_CANON}" == "${PLUGIN_SRC}/"* \
     || "${DATA_CANON}" == "${TARGET_CANON}" \
     || "${DATA_CANON}" == "${TARGET_CANON}/"* ]]; then
    echo "ERROR: Refusing --data-dir '${DATA_CANON}' overlapping root, plugin source, or target plugin directory." >&2
    exit 2
  fi
fi

REQUIRED_ITEMS=(
  "plugin.json"
  "VERSION"
  "mcp_config.json"
  "hooks.json"
  "README.md"
  "requirements.txt"
  "LICENSE"
  "assets/logo.svg"
  "agents/bambu-print-engineer.md"
  "agents/bambu-safety-auditor.md"
  "rules/AGENTS.md"
  "rules/bambu-3d-files.md"
  "scripts/bambu_mcp_server.py"
  "scripts/pre_print_safety_hook.py"
  "scripts/validate_plugin.py"
  "skills/bambu-design-to-print/SKILL.md"
  "skills/bambu-design-to-print/references/approval-gates.md"
  "skills/bambu-dfm-and-slicing/SKILL.md"
  "skills/bambu-printer-connect/SKILL.md"
  "skills/bambu-printer-connect/scripts/bambu_local_bridge.py"
)

for rel in "${REQUIRED_ITEMS[@]}"; do
  if [[ ! -e "${PLUGIN_SRC}/${rel}" ]]; then
    echo "ERROR: Required plugin file missing from source tree: ${PLUGIN_SRC}/${rel}" >&2
    exit 1
  fi
done

if [[ "${DRY_RUN}" -eq 1 ]]; then
  echo "[DRY-RUN] Would install bambu-lab plugin from '${PLUGIN_SRC}' -> '${TARGET_CANON}'"
  echo "[DRY-RUN] Included trees: plugin.json, VERSION, mcp_config.json, hooks.json, README.md, requirements.txt, LICENSE, assets/, agents/, rules/, scripts/, skills/"
  echo "[DRY-RUN] Excluded artifacts: .DS_Store, ._*, .git, .secret_store.lock, .store.lock, __pycache__, *.pyc, *.pyo, .pytest_cache, .ruff_cache, .mypy_cache, secrets/, receipts/, work/, druckdateien/, venv/, printers.json, print_history.jsonl"
  if [[ "${BOOTSTRAP_VENV}" -eq 1 ]]; then
    echo "[DRY-RUN] Would bootstrap runtime venv via bambu_setup_environment(install_missing_python_deps=true)${DATA_CANON:+ using --data-dir '${DATA_CANON}'}"
  fi
  if [[ "${VERIFY_INSTALL}" -eq 1 ]]; then
    echo "[DRY-RUN] Would run post-install verification checks on '${TARGET_CANON}'${DATA_CANON:+ using --data-dir '${DATA_CANON}'}"
  fi
  exit 0
fi

# Suppress macOS AppleDouble (._*) extended-attribute archive members in bsdtar / openrsync
export COPYFILE_DISABLE=1
export COPY_EXTENDED_ATTRIBUTES_DISABLE=1

mkdir -p "${TARGET_CANON}"

if command -v rsync >/dev/null 2>&1; then
  rsync -a --delete \
    --exclude='.DS_Store' \
    --exclude='._*' \
    --exclude='.git' \
    --exclude='.git/' \
    --exclude='.secret_store.lock' \
    --exclude='.store.lock' \
    --exclude='__pycache__' \
    --exclude='__pycache__/' \
    --exclude='*.pyc' \
    --exclude='*.pyo' \
    --exclude='.pytest_cache' \
    --exclude='.pytest_cache/' \
    --exclude='.ruff_cache' \
    --exclude='.ruff_cache/' \
    --exclude='.mypy_cache' \
    --exclude='.mypy_cache/' \
    --exclude='secrets' \
    --exclude='secrets/' \
    --exclude='receipts' \
    --exclude='receipts/' \
    --exclude='work' \
    --exclude='work/' \
    --exclude='druckdateien' \
    --exclude='druckdateien/' \
    --exclude='venv' \
    --exclude='venv/' \
    --exclude='printers.json' \
    --exclude='print_history.jsonl' \
    "${PLUGIN_SRC}/" "${TARGET_CANON}/"
else
  # Pure POSIX tar pipeline fallback excluding all 18 runtime, VCS, macOS, & bytecode patterns
  find "${TARGET_CANON}" -mindepth 1 -maxdepth 1 -exec rm -rf {} +
  (
    cd "${PLUGIN_SRC}"
    tar -cf - \
      --exclude='.DS_Store' \
      --exclude='./.DS_Store' \
      --exclude='._*' \
      --exclude='./._*' \
      --exclude='.git' \
      --exclude='./.git' \
      --exclude='.secret_store.lock' \
      --exclude='./.secret_store.lock' \
      --exclude='.store.lock' \
      --exclude='./.store.lock' \
      --exclude='__pycache__' \
      --exclude='./__pycache__' \
      --exclude='*.pyc' \
      --exclude='*.pyo' \
      --exclude='.pytest_cache' \
      --exclude='./.pytest_cache' \
      --exclude='.ruff_cache' \
      --exclude='./.ruff_cache' \
      --exclude='.mypy_cache' \
      --exclude='./.mypy_cache' \
      --exclude='secrets' \
      --exclude='./secrets' \
      --exclude='receipts' \
      --exclude='./receipts' \
      --exclude='work' \
      --exclude='./work' \
      --exclude='druckdateien' \
      --exclude='./druckdateien' \
      --exclude='venv' \
      --exclude='./venv' \
      --exclude='printers.json' \
      --exclude='./printers.json' \
      --exclude='print_history.jsonl' \
      --exclude='./print_history.jsonl' \
      .
  ) | (
    cd "${TARGET_CANON}"
    tar -xf -
  )
fi

# Belt-and-suspenders scrub in case pre-existing AppleDouble or bytecode files were unpacked on exotic tar versions
find "${TARGET_CANON}" \( -name '__pycache__' -o -name '*.pyc' -o -name '*.pyo' -o -name '.DS_Store' -o -name '._*' \) -exec rm -rf {} + 2>/dev/null || true

chmod 755 \
  "${TARGET_CANON}/scripts/bambu_mcp_server.py" \
  "${TARGET_CANON}/scripts/pre_print_safety_hook.py" \
  "${TARGET_CANON}/scripts/validate_plugin.py" \
  "${TARGET_CANON}/scripts/install_global.sh" \
  "${TARGET_CANON}/skills/bambu-printer-connect/scripts/bambu_local_bridge.py"

resolve_installer_python() {
  if [[ -n "${BAMBU_PYTHON:-}" && -x "${BAMBU_PYTHON}" ]]; then
    printf '%s\n' "${BAMBU_PYTHON}"
    return 0
  fi
  local search_path="/opt/homebrew/bin:/usr/local/bin${HOME:+:${HOME}/.local/bin}${PATH:+:${PATH}}"
  local found=""
  found="$(PATH="${search_path}" command -v python3 2>/dev/null || true)"
  if [[ -n "${found}" && -x "${found}" ]]; then
    printf '%s\n' "${found}"
    return 0
  fi
  echo "ERROR: python3 runtime not found on PATH (/opt/homebrew/bin, /usr/local/bin, ~/.local/bin, PATH)." >&2
  return 1
}

if [[ "${BOOTSTRAP_VENV}" -eq 1 ]]; then
  PYTHON_BIN="$(resolve_installer_python)"
  DATA_ARGS=()
  if [[ -n "${DATA_CANON}" ]]; then
    DATA_ARGS=(--data-dir "${DATA_CANON}")
  fi
  echo "Bootstrapping Bambu Lab Python runtime environment..."
  BOOT_JSON="$(
    PLUGIN_ROOT="${TARGET_CANON}" PYTHONDONTWRITEBYTECODE=1 \
      "${PYTHON_BIN}" -B "${TARGET_CANON}/scripts/bambu_mcp_server.py" \
      ${DATA_ARGS[@]+"${DATA_ARGS[@]}"} \
      --cli bambu_setup_environment \
      --args-json '{"install_missing_python_deps": true}'
  )"
  PYTHONDONTWRITEBYTECODE=1 "${PYTHON_BIN}" -B -c '
import json, sys
doc = json.loads(sys.argv[1].strip().splitlines()[-1])
if not doc.get("ok") or not doc.get("result", {}).get("ready"):
    err = doc.get("message") or doc.get("result", {}).get("venv", {}).get("error") or "unknown bootstrap failure"
    sys.stderr.write(f"ERROR: Runtime venv bootstrap did not reach ready=true: {err}\n")
    sys.exit(1)
' "${BOOT_JSON}"
fi

if [[ "${VERIFY_INSTALL}" -eq 1 ]]; then
  PYTHON_BIN="$(resolve_installer_python)"
  for rel in "${REQUIRED_ITEMS[@]}"; do
    if [[ ! -e "${TARGET_CANON}/${rel}" ]]; then
      echo "ERROR: Verification failed — missing installed item '${TARGET_CANON}/${rel}'." >&2
      exit 1
    fi
  done
  for exec_rel in \
    "scripts/bambu_mcp_server.py" \
    "scripts/pre_print_safety_hook.py" \
    "scripts/validate_plugin.py" \
    "scripts/install_global.sh" \
    "skills/bambu-printer-connect/scripts/bambu_local_bridge.py"; do
    if [[ ! -x "${TARGET_CANON}/${exec_rel}" ]]; then
      echo "ERROR: Verification failed — script not executable: '${TARGET_CANON}/${exec_rel}'." >&2
      exit 1
    fi
  done

  PYTHONDONTWRITEBYTECODE=1 "${PYTHON_BIN}" -B "${TARGET_CANON}/scripts/validate_plugin.py" --strict "${TARGET_CANON}"

  PYTHONDONTWRITEBYTECODE=1 "${PYTHON_BIN}" -B -c '
import json, os, subprocess, sys
from pathlib import Path

target = Path(sys.argv[1])
data_canon = sys.argv[2]
require_ready = sys.argv[3] == "1"
py_bin = sys.argv[4]

base_env = dict(os.environ)
base_env["PLUGIN_ROOT"] = str(target)
base_env["PYTHONDONTWRITEBYTECODE"] = "1"
if data_canon:
    base_env["PLUGIN_DATA"] = data_canon

# 1. Verify root hooks.json fail-closed command (emergency stop -> allow, unverified start -> deny)
hooks_doc = json.loads((target / "hooks.json").read_text(encoding="utf-8"))
hook_cmd = next(iter(hooks_doc.values()))["PreToolUse"][0]["hooks"][0]["command"]

stop_proc = subprocess.run(
    ["sh", "-c", hook_cmd],
    input=json.dumps({"hookEventName": "PreToolUse", "toolCall": {"id": "v1", "name": "bambu_control_print", "args": {"action": "stop"}}}),
    capture_output=True,
    text=True,
    cwd=str(target),
    env=base_env,
    timeout=10,
    check=False,
)
if stop_proc.returncode != 0 or json.loads(stop_proc.stdout.strip()).get("decision") != "allow":
    raise SystemExit(f"Verification failed on hooks.json emergency stop: rc={stop_proc.returncode}, out={stop_proc.stdout!r}")

deny_proc = subprocess.run(
    ["sh", "-c", hook_cmd],
    input=json.dumps({"hookEventName": "PreToolUse", "toolCall": {"id": "v2", "name": "bambu_start_print", "args": {"slice_sha256": "0" * 64}}}),
    capture_output=True,
    text=True,
    cwd=str(target),
    env=base_env,
    timeout=10,
    check=False,
)
if deny_proc.returncode != 0 or json.loads(deny_proc.stdout.strip()).get("decision") != "deny":
    raise SystemExit(f"Verification failed on hooks.json unverified start: rc={deny_proc.returncode}, out={deny_proc.stdout!r}")

# 2. Verify --cli bambu_setup_environment
mcp_script = target / "scripts" / "bambu_mcp_server.py"
cli_cmd = [py_bin, "-B", str(mcp_script)]
if data_canon:
    cli_cmd.extend(["--data-dir", data_canon])
cli_cmd.extend(["--cli", "bambu_setup_environment", "--args-json", "{\"install_missing_python_deps\": false}"])
cli_proc = subprocess.run(cli_cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, env=base_env, timeout=30, check=False)
if cli_proc.returncode != 0:
    raise SystemExit(f"Verification failed on --cli bambu_setup_environment: rc={cli_proc.returncode}, err={cli_proc.stderr!r}, out={cli_proc.stdout!r}")
cli_doc = json.loads(cli_proc.stdout.strip().splitlines()[-1])
if not cli_doc.get("ok"):
    raise SystemExit(f"Verification failed: bambu_setup_environment ok!=True: {cli_doc!r}")
if require_ready and not cli_doc.get("result", {}).get("ready"):
    raise SystemExit(f"Verification failed: expected ready==True after --bootstrap-venv: {cli_doc!r}")

# 3. Verify MCP JSON-RPC 2.0 stdio initialize + tools/list (14 canonical tools, matching plugin.json SemVer)
expected_ver = json.loads((target / "plugin.json").read_text(encoding="utf-8")).get("version", "")
if not expected_ver:
    raise SystemExit("Verification failed: plugin.json missing version field")
ver_file = target / "VERSION"
if ver_file.is_file():
    v_txt = ver_file.read_text(encoding="utf-8").strip()
    if v_txt != expected_ver:
        raise SystemExit(f"Verification failed: VERSION ({v_txt}) != plugin.json ({expected_ver})")
stdio_cmd = [py_bin, "-B", str(mcp_script)]
if data_canon:
    stdio_cmd.extend(["--data-dir", data_canon])
rpc_in = "\n".join([
    json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "verify", "version": expected_ver}}}),
    json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}),
]) + "\n"
stdio_proc = subprocess.run(stdio_cmd, input=rpc_in, capture_output=True, text=True, env=base_env, timeout=30, check=False)
if stdio_proc.returncode != 0:
    raise SystemExit(f"Verification failed on MCP stdio probe: rc={stdio_proc.returncode}, err={stdio_proc.stderr!r}")
rpc_lines = [json.loads(ln) for ln in stdio_proc.stdout.splitlines() if ln.strip()]
if len(rpc_lines) != 2:
    raise SystemExit(f"Verification failed: expected 2 JSON-RPC responses, got {len(rpc_lines)}")
if rpc_lines[0].get("result", {}).get("serverInfo", {}).get("version") != expected_ver:
    raise SystemExit(f"Verification failed: unexpected serverInfo (expected {expected_ver}): {rpc_lines[0]!r}")
if len(rpc_lines[1].get("result", {}).get("tools", [])) != 14:
    raise SystemExit("Verification failed: expected 14 MCP tools in tools/list")

# 4. Verify standalone bambu_local_bridge.py --help
bridge_script = target / "skills" / "bambu-printer-connect" / "scripts" / "bambu_local_bridge.py"
br_proc = subprocess.run([py_bin, "-B", str(bridge_script), "--help"], stdin=subprocess.DEVNULL, capture_output=True, text=True, env=base_env, timeout=15, check=False)
if br_proc.returncode != 0:
    raise SystemExit(f"Verification failed on bambu_local_bridge.py --help: rc={br_proc.returncode}, err={br_proc.stderr!r}")
' "${TARGET_CANON}" "${DATA_CANON}" "${BOOTSTRAP_VENV}" "${PYTHON_BIN}"

  POLLUTED="$(find "${TARGET_CANON}" \( -name '__pycache__' -o -name '*.pyc' -o -name '*.pyo' \) -print)"
  if [[ -n "${POLLUTED}" ]]; then
    echo "ERROR: Verification failed — bytecode pollution detected inside installed plugin root:" >&2
    printf '%s\n' "${POLLUTED}" >&2
    exit 1
  fi
  echo "Verified bambu-lab installation cleanly at: ${TARGET_CANON}"
fi

INSTALLED_VER="1.1.0"
if [[ -f "${PLUGIN_SRC}/VERSION" ]]; then
  IFS= read -r INSTALLED_VER < "${PLUGIN_SRC}/VERSION" || true
  INSTALLED_VER="${INSTALLED_VER//[[:space:]]/}"
fi
echo "Installed bambu-lab v${INSTALLED_VER:-1.1.0} plugin cleanly to: ${TARGET_CANON}"
