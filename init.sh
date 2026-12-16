#!/usr/bin/env bash
# Scout one-time setup for macOS and Linux:   ./init.sh
#
# Installs everything Scout uses, skipping whatever you already have:
#   Homebrew (macOS) · Python 3.10+ · Python packages (.venv) · Ollama + models
#   sized to your RAM · Tectonic (PDFs) · a browser for filling applications ·
#   JobSpy (optional) · config.yaml
# Then checks itself. Safe to run again any time (after a git pull, for example).
#
#   ./init.sh --yes    don't ask, install everything except optional extras
#   ./init.sh --no-ai  skip Ollama and the models (scoring still works)
set -euo pipefail
cd "$(dirname "$0")"

YES=0; NO_AI=0
for a in "$@"; do case "$a" in --yes|-y) YES=1 ;; --no-ai) NO_AI=1 ;; esac; done

bold=$'\e[1m'; dim=$'\e[2m'; green=$'\e[32m'; yellow=$'\e[33m'; red=$'\e[31m'; off=$'\e[0m'
step() { printf "\n${bold}▸ %s${off}\n" "$1"; }
ok()   { printf "  ${green}✓${off} %s\n" "$1"; }
warn() { printf "  ${yellow}!${off} %s\n" "$1"; }
fail() { printf "  ${red}✗${off} %s\n" "$1"; }
ask()  { # ask "question" default(y|n)
  local q="$1" d="${2:-y}" r
  if [[ $YES == 1 ]]; then [[ $d == y ]]; return; fi
  read -r -p "  $q [$( [[ $d == y ]] && echo Y/n || echo y/N )] " r || true
  r="${r:-$d}"; [[ "$r" =~ ^[Yy] ]]
}
have() { command -v "$1" >/dev/null 2>&1; }

OS="$(uname)"
printf "${bold}Scout setup${off} ${dim}(%s, %s)${off}\n" "$OS" "$(uname -m)"

# ---------- Homebrew (macOS) ----------
if [[ "$OS" == "Darwin" ]]; then
  step "Homebrew"
  if ! have brew; then
    for b in /opt/homebrew/bin/brew /usr/local/bin/brew; do [[ -x $b ]] && eval "$($b shellenv)"; done
  fi
  if have brew; then ok "installed"
  elif ask "Homebrew installs the other tools. Install it now? (asks for your Mac password)" y; then
    /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
    for b in /opt/homebrew/bin/brew /usr/local/bin/brew; do [[ -x $b ]] && eval "$($b shellenv)"; done
    have brew && ok "installed" || warn "Homebrew didn't install; tools below will be skipped"
  else warn "skipped; you'll need to install Ollama and Tectonic yourself"; fi
fi

# ---------- Python ----------
step "Python 3.10+"
py_ok() { "$1" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' 2>/dev/null; }
PY=""
for c in python3.13 python3.12 python3.11 python3.10 python3; do
  if have "$c" && py_ok "$c"; then PY="$(command -v "$c")"; break; fi
done
if [[ -z "$PY" ]]; then
  if [[ "$OS" == "Darwin" ]] && have brew && ask "Install Python 3.12 with Homebrew?" y; then
    brew install python@3.12 && PY="$(brew --prefix)/bin/python3.12"
  else
    fail "Python 3.10 or newer is needed: https://www.python.org/downloads/ (Linux: sudo apt install python3 python3-venv)"; exit 1
  fi
fi
ok "$("$PY" --version) at $PY"

# ---------- Python packages ----------
step "Python packages"
if [[ ! -x .venv/bin/python ]] || ! py_ok .venv/bin/python; then
  rm -rf .venv; "$PY" -m venv .venv || { fail "couldn't create .venv (Linux: sudo apt install python3-venv)"; exit 1; }
fi
.venv/bin/python -m pip install -q --upgrade pip
.venv/bin/python -m pip install -q -r requirements.txt
touch .venv/.installed
ok "installed into .venv ($(.venv/bin/python -m pip list 2>/dev/null | wc -l | tr -d ' ') packages)"

# ---------- Ollama + models ----------
MODEL="qwen2.5:7b"
if [[ "$OS" == "Darwin" ]]; then RAM_GB=$(( $(sysctl -n hw.memsize) / 1073741824 ));
else RAM_GB=$(( $(awk '/MemTotal/ {print $2}' /proc/meminfo) / 1048576 )); fi
[[ "$RAM_GB" -lt 16 ]] && MODEL="qwen2.5:3b"
if [[ $NO_AI == 0 ]]; then
  step "Local AI (Ollama)"
  if ! have ollama; then
    if [[ "$OS" == "Darwin" ]] && have brew && ask "Install Ollama (free, runs AI on this computer)?" y; then
      brew install ollama || warn "couldn't install Ollama"
    elif [[ "$OS" == "Linux" ]] && ask "Install Ollama with its official script?" y; then
      curl -fsSL https://ollama.com/install.sh | sh || warn "couldn't install Ollama"
    fi
  fi
  if have ollama; then
    ok "installed"
    if ! curl -s -m 2 http://localhost:11434/api/tags >/dev/null; then
      if [[ "$OS" == "Darwin" ]] && have brew; then brew services start ollama >/dev/null 2>&1 || (ollama serve >/dev/null 2>&1 &)
      else (ollama serve >/dev/null 2>&1 &); fi
      for _ in 1 2 3 4 5 6 7 8 9 10; do curl -s -m 1 http://localhost:11434/api/tags >/dev/null && break; sleep 1; done
    fi
    curl -s -m 2 http://localhost:11434/api/tags >/dev/null && ok "running" || warn "not running; start it with: ollama serve"
    ollama list 2>/dev/null | grep -q "nomic-embed-text" && ok "nomic-embed-text ready" || {
      echo "  downloading nomic-embed-text (about 270 MB)..."; ollama pull nomic-embed-text && ok "nomic-embed-text ready"; }
    if ollama list 2>/dev/null | grep -q "^${MODEL}"; then ok "$MODEL ready"
    elif ask "Download $MODEL for deep scores, tailoring and form answers? (${RAM_GB} GB RAM here; $( [[ $MODEL == qwen2.5:7b ]] && echo 'about 4.7 GB' || echo 'about 1.9 GB'))" y; then
      ollama pull "$MODEL" && ok "$MODEL ready"
    else warn "skipped $MODEL; deep scores and rewording will be off"; fi
  else
    warn "no Ollama; Scout still scores jobs, just without the AI parts"
  fi
fi

# ---------- Tectonic ----------
step "Tectonic (builds your tailored PDFs)"
if have tectonic || [[ -x "$HOME/.local/bin/tectonic" ]]; then ok "installed"
elif [[ "$OS" == "Darwin" ]] && have brew && ask "Install Tectonic?" y; then
  { brew install tectonic && ok "installed"; } || warn "couldn't install Tectonic; you'll get .tex files instead of PDFs"
elif [[ "$OS" == "Linux" ]] && ask "Install Tectonic to ~/.local/bin?" y; then
  { mkdir -p "$HOME/.local/bin" && (cd "$HOME/.local/bin" && curl --proto '=https' --tlsv1.2 -fsSL https://drop-sh.fullyjustified.net | sh) \
    && ok "installed (make sure ~/.local/bin is on your PATH)"; } || warn "couldn't install Tectonic; you'll get .tex files instead of PDFs"
else warn "skipped; you'll get .tex files instead of PDFs"; fi

# ---------- browser ----------
step "Browser for filling applications"
if [[ -d "/Applications/Google Chrome.app" ]] || have google-chrome || have google-chrome-stable; then ok "using your Google Chrome"
elif [[ -f .venv/.chromium ]]; then ok "Playwright Chromium installed"
else
  echo "  no Chrome found; downloading Playwright's Chromium (about 150 MB)..."
  { .venv/bin/python -m playwright install chromium && touch .venv/.chromium && ok "Playwright Chromium installed"; } \
    || warn "couldn't download Chromium; install Google Chrome instead"
fi

# ---------- optional: JobSpy ----------
step "Optional: Indeed, LinkedIn, Glassdoor, ZipRecruiter, Google Jobs (JobSpy)"
if .venv/bin/python -c "import jobspy" 2>/dev/null; then ok "installed (turn it on in Settings)"
elif [[ $YES == 0 ]] && ask "Install JobSpy? It scrapes those sites, which is against their terms and can get blocked." n; then
  .venv/bin/python -m pip install -q python-jobspy && ok "installed; turn it on in Settings"
else ok "skipped (you can run ./init.sh again later)"; fi

# ---------- optional: Monid ----------
step "Optional: free people search for hiring contacts (Monid)"
if have monid; then ok "installed (turn it on in Settings, step 9)"
elif ! have npm; then ok "skipped (needs Node.js; Scout works fine without it)"
elif [[ $YES == 0 ]] && ask "Install Monid? It finds people at a job's company from LinkedIn data. Needs a free account at app.monid.ai." n; then
  npm install -g @monid-ai/cli && ok "installed; run 'monid keys add -k YOUR_KEY -l main', then turn it on in Settings, step 9" || warn "couldn't install Monid; Scout works fine without it"
else ok "skipped (you can run ./init.sh again later)"; fi

# ---------- config.yaml ----------
step "Settings"
if [[ -f config.yaml ]]; then ok "config.yaml already exists (kept as is)"
else
  .venv/bin/python -m jobhunt init >/dev/null
  [[ "$MODEL" == "qwen2.5:3b" ]] && sed -i.tmp 's/model: qwen2.5:7b/model: qwen2.5:3b/' config.yaml && rm -f config.yaml.tmp
  # use your resume if there's exactly one next to this script
  shopt -s nullglob nocaseglob; found=(resume*.pdf resume*.tex resume*.md cv*.pdf); shopt -u nullglob nocaseglob
  if [[ ${#found[@]} == 1 ]]; then
    sed -i.tmp "s|^resume: .*|resume: ${found[0]}|" config.yaml && rm -f config.yaml.tmp; ok "created config.yaml using ${found[0]}"
  else ok "created config.yaml; the dashboard will ask for your resume"; fi
fi

# ---------- self-check ----------
step "Self-check"
if .venv/bin/python -m pytest -q -p no:cacheprovider >/tmp/jobhunt-check.log 2>&1; then
  ok "$(tail -1 /tmp/jobhunt-check.log)"
else
  warn "some checks failed; details in /tmp/jobhunt-check.log"; tail -5 /tmp/jobhunt-check.log | sed 's/^/    /'
fi
date +%s > .venv/.init-done

printf "\n${green}${bold}All set.${off} Start Scout with ${bold}./start.sh${off}  ${dim}(or ./start.sh --on-boot to start it whenever you log in). Use ./start.sh every time after this too.${off}\n"
