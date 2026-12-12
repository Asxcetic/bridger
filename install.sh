#!/usr/bin/env bash
# Bridger One-Command Local Installer & Setup Wizard Launcher
# Usage: ./install.sh [--yes] [--agent agy|claude|codex|opencode] [--reply-mode email|both|drive]

set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SCRIPTS_DIR="$REPO_DIR/bridger/skills/bridger/scripts"
AUTO_YES=0
AGENT_BIN="agy"
REPLY_MODE="email"

while [[ $# -gt 0 ]]; do
  case "$1" in
    -y|--yes)
      AUTO_YES=1
      shift
      ;;
    --agent)
      AGENT_BIN="${2:-agy}"
      shift 2
      ;;
    --reply-mode)
      REPLY_MODE="${2:-email}"
      shift 2
      ;;
    -h|--help)
      cat <<'EOF'
Usage: ./install.sh [--yes] [--agent agy|claude|codex|opencode] [--reply-mode email|both|drive]

Installs Bridger scripts into ~/.antigem_bridge/, wires autostart hooks,
starts the local Setup & Health Wizard at http://127.0.0.1:8788/setup,
and runs a diagnostic check.
EOF
      exit 0
      ;;
    *)
      echo "Unknown option: $1" >&2
      exit 2
      ;;
  esac
done

MISSING_PKGS=()
command -v python3 >/dev/null 2>&1 || MISSING_PKGS+=("python")
command -v rclone >/dev/null 2>&1 || MISSING_PKGS+=("rclone")
command -v tmux >/dev/null 2>&1 || MISSING_PKGS+=("tmux")

if [[ ${#MISSING_PKGS[@]} -gt 0 ]]; then
  echo "Bridger needs these packages:"
  for pkg in "${MISSING_PKGS[@]}"; do
    case "$pkg" in
      python) echo "  - python3: runs the Bridger Setup Wizard, UI server, and Gmail helper" ;;
      rclone) echo "  - rclone: syncs AntiGem_Bridge/ with your Google Drive" ;;
      tmux)   echo "  - tmux: keeps the Bridger watcher running in the background" ;;
    esac
  done
  if command -v pkg >/dev/null 2>&1; then
    if [[ "$AUTO_YES" -eq 1 ]]; then
      pkg install -y "${MISSING_PKGS[@]}"
    else
      read -r -p "Install missing Termux packages with 'pkg install -y ${MISSING_PKGS[*]}'? [y/N] " ans
      if [[ "${ans,,}" == "y" || "${ans,,}" == "yes" ]]; then
        pkg install -y "${MISSING_PKGS[@]}"
      else
        echo "Skipped package installation. Install them manually and re-run ./install.sh."
        exit 1
      fi
    fi
  else
    echo "Please install: ${MISSING_PKGS[*]} using your OS package manager, then re-run ./install.sh."
    exit 1
  fi
fi

python3 "$SCRIPTS_DIR/bridger_setup.py" install \
  --source-dir "$SCRIPTS_DIR" \
  --agent "$AGENT_BIN" \
  --reply-mode "$REPLY_MODE"

echo ""
echo "Open the Bridger Setup Wizard in your browser:"
echo "  http://127.0.0.1:8788/setup"
echo ""
python3 "$SCRIPTS_DIR/bridger_setup.py" doctor --no-live-drive || true
