#!/usr/bin/env bash
# Set up aicmd and a local llama-server (router mode, models "fast", "smart", "vision")
# running as a systemd user service. Safe to re-run: existing downloads are kept and
# changed config files are backed up first.
#
# Environment overrides:
#   LLAMA_VERSION  llama.cpp release tag            (default b9811, the tested one)
#   LLAMA_DIR      where llama-server lives          (default ~/.local/share/llama/llama-$LLAMA_VERSION)
#                  point it at an existing folder to reuse it
#   MODELS_DIR     where the GGUF files go           (default ~/models)
#   MODELS         which models to install           (default "fast smart vision")
#   VOICES         Piper voices for `aicmd speak`    (default "it_IT-ugo-medium"; "" for none)
#   PORT           server port                       (default 8080)
#   SKIP_SERVICE=1 install files only, do not touch systemd
#   SKIP_SPEECH=1  do not install Piper and its voices (no `aicmd speak`)
#   SKIP_DESKTOP=1 do not add the right-click menu entries and the "AI chat" launcher
set -euo pipefail

LLAMA_VERSION=${LLAMA_VERSION:-b9811}
LLAMA_DIR=${LLAMA_DIR:-$HOME/.local/share/llama/llama-$LLAMA_VERSION}
MODELS_DIR=${MODELS_DIR:-$HOME/models}
MODELS=${MODELS:-fast smart vision}
VOICES=${VOICES-it_IT-ugo-medium}
PORT=${PORT:-8080}
REPO_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
CONFIG_DIR=$HOME/.config/llama
UNIT_DIR=$HOME/.config/systemd/user
HF=https://huggingface.co
CHANGED=0

step() { printf '\n==> %s\n' "$*"; }
die()  { printf 'error: %s\n' "$*" >&2; exit 1; }

# Write $2 to file $1; if the file exists with different content, keep a backup.
write_file() {
    local path=$1 content=$2
    mkdir -p "$(dirname "$path")"
    if [[ -f $path ]] && [[ $(cat "$path") == "$content" ]]; then
        echo "unchanged: $path"; return
    fi
    if [[ -f $path ]]; then
        cp "$path" "$path.bak-$(date +%Y%m%d-%H%M%S)"
        echo "backed up old $path"
    fi
    printf '%s\n' "$content" > "$path"
    echo "wrote: $path"
    CHANGED=1
}

download() {  # url dest
    local url=$1 dest=$2
    if [[ -s $dest ]]; then echo "already present: $dest"; return; fi
    echo "downloading $(basename "$dest")..."
    curl -fL --retry 3 -C - --progress-bar -o "$dest.part" "$url"
    mv "$dest.part" "$dest"
}

# ── checks ──────────────────────────────────────────────────────────────────
step "Checking the system"
[[ $(uname -s) == Linux && $(uname -m) == x86_64 ]] || die "this script supports Linux x86_64 only"
for cmd in curl tar python3; do command -v $cmd >/dev/null || die "missing command: $cmd"; done
python3 -c 'import sys; sys.exit(sys.version_info < (3, 10))' || die "Python 3.10 or newer is needed"
python3 -c 'import venv, ensurepip' 2>/dev/null || die "Python venv support is missing (Debian/Ubuntu: apt install python3-venv)"
grep -qw avx /proc/cpuinfo || echo "note: no AVX on this CPU; expect a few tokens per second (it still works)"

# ── aicmd ───────────────────────────────────────────────────────────────────
step "Installing aicmd"
[[ -x $REPO_DIR/venv/bin/python ]] || python3 -m venv "$REPO_DIR/venv"
if [[ ${SKIP_SPEECH:-0} == 1 ]]; then extras=""; else extras="[speech]"; fi
"$REPO_DIR/venv/bin/pip" install -q --disable-pip-version-check -e "$REPO_DIR$extras"
mkdir -p "$HOME/.local/bin"
ln -sf "$REPO_DIR/venv/bin/aicmd" "$HOME/.local/bin/aicmd"
echo "aicmd -> $HOME/.local/bin/aicmd"
case ":$PATH:" in *":$HOME/.local/bin:"*) ;; *) echo "note: add ~/.local/bin to your PATH" ;; esac

if [[ ${SKIP_DESKTOP:-} != 1 && -n ${XDG_CURRENT_DESKTOP:-}${DISPLAY:-}${WAYLAND_DISPLAY:-} ]]; then
    step "Right-click menu and AI chat launcher"
    "$REPO_DIR/venv/bin/aicmd" desktop install
    "$REPO_DIR/venv/bin/python" -c "import tkinter" 2>/dev/null \
        || echo "note: the result window needs tkinter: install python3-tk (Debian, Ubuntu) or python3-tkinter (Fedora)"
    command -v pdftotext >/dev/null \
        || echo "note: to read PDF files, install poppler-utils (Debian, Ubuntu, Fedora) or poppler (Arch)"
fi

# ── llama-server ────────────────────────────────────────────────────────────
step "Installing llama-server $LLAMA_VERSION"
if [[ -x $LLAMA_DIR/llama-server ]]; then
    echo "already present: $LLAMA_DIR"
else
    tmp=$(mktemp -d)
    trap 'rm -rf "$tmp"' EXIT
    download "https://github.com/ggml-org/llama.cpp/releases/download/$LLAMA_VERSION/llama-$LLAMA_VERSION-bin-ubuntu-x64.tar.gz" "$tmp/llama.tar.gz"
    tar xzf "$tmp/llama.tar.gz" -C "$tmp"
    mkdir -p "$(dirname "$LLAMA_DIR")"
    mv "$tmp/llama-$LLAMA_VERSION" "$LLAMA_DIR"
fi
LD_LIBRARY_PATH=$LLAMA_DIR "$LLAMA_DIR/llama-server" --version 2>&1 | head -1

# ── models ──────────────────────────────────────────────────────────────────
step "Downloading models into $MODELS_DIR"
mkdir -p "$MODELS_DIR"
preset=$'version = 1\n\n[*]\nc = 4096\nnp = 1\nt = '"$(nproc)"$'\nsleep-idle-seconds = 600\ncache-ram = 256'
for m in $MODELS; do
    case $m in
    fast)
        download "$HF/bartowski/Qwen2.5-0.5B-Instruct-GGUF/resolve/main/Qwen2.5-0.5B-Instruct-Q4_0.gguf" "$MODELS_DIR/qwen2.5-0.5b-instruct-q4_0.gguf"
        preset+=$'\n\n; quick everyday tasks\n[fast]\nmodel = '"$MODELS_DIR/qwen2.5-0.5b-instruct-q4_0.gguf"$'\nload-on-startup = true' ;;
    smart)
        download "$HF/Qwen/Qwen2.5-1.5B-Instruct-GGUF/resolve/main/qwen2.5-1.5b-instruct-q4_0.gguf" "$MODELS_DIR/qwen2.5-1.5b-instruct-q4_0.gguf"
        preset+=$'\n\n; better quality, about 2x slower\n[smart]\nmodel = '"$MODELS_DIR/qwen2.5-1.5b-instruct-q4_0.gguf" ;;
    vision)
        download "$HF/ggml-org/SmolVLM-500M-Instruct-GGUF/resolve/main/SmolVLM-500M-Instruct-Q8_0.gguf" "$MODELS_DIR/SmolVLM-500M-Instruct-Q8_0.gguf"
        download "$HF/ggml-org/SmolVLM-500M-Instruct-GGUF/resolve/main/mmproj-SmolVLM-500M-Instruct-Q8_0.gguf" "$MODELS_DIR/mmproj-SmolVLM-500M-Instruct-Q8_0.gguf"
        preset+=$'\n\n; image description\n[vision]\nmodel = '"$MODELS_DIR/SmolVLM-500M-Instruct-Q8_0.gguf"$'\nmmproj = '"$MODELS_DIR/mmproj-SmolVLM-500M-Instruct-Q8_0.gguf" ;;
    *) die "unknown model '$m' (choose from: fast smart vision)" ;;
    esac
done

# ── voices ──────────────────────────────────────────────────────────────────
if [[ ${SKIP_SPEECH:-0} != 1 && -n $VOICES ]]; then
    step "Downloading voices into $MODELS_DIR/voices"
    mkdir -p "$MODELS_DIR/voices"
    for v in $VOICES; do
        case $v in
        it_IT-ugo-medium) src="$HF/Einrich99/PiperTTS-UGO-Italian/resolve/main/medium/it_IT-ugo-medium" ;;
        *_*-*-*) lang=${v%%-*}; rest=${v#*-}; name=${rest%-*}; quality=${rest##*-}
                 src="$HF/rhasspy/piper-voices/resolve/main/${lang%%_*}/$lang/$name/$quality/$v" ;;  # official voices
        *) die "unknown voice '$v' (use a Piper voice name such as it_IT-ugo-medium or it_IT-paola-medium)" ;;
        esac
        download "$src.onnx" "$MODELS_DIR/voices/$v.onnx"
        download "$src.onnx.json" "$MODELS_DIR/voices/$v.onnx.json"
    done
fi

# ── service ─────────────────────────────────────────────────────────────────
step "Configuring the llama-server service"
write_file "$CONFIG_DIR/models.ini" "$preset"
write_file "$UNIT_DIR/llama-server.service" "[Unit]
Description=Local LLM server for aicmd (llama.cpp router)

[Service]
Environment=LD_LIBRARY_PATH=$LLAMA_DIR
ExecStart=$LLAMA_DIR/llama-server --host 127.0.0.1 --port $PORT --models-preset $CONFIG_DIR/models.ini --models-max 1
Nice=10
Restart=on-failure

[Install]
WantedBy=default.target"

if [[ $PORT != 8080 ]]; then
    echo "note: set 'url: http://localhost:$PORT/v1' in ~/.aicmd.yaml"
fi

if [[ ${SKIP_SERVICE:-} == 1 ]]; then
    step "Done (service not started: SKIP_SERVICE=1)"
    exit 0
fi

systemctl --user daemon-reload
systemctl --user enable llama-server.service >/dev/null
if [[ $CHANGED == 1 ]] || ! systemctl --user is-active --quiet llama-server.service; then
    systemctl --user restart llama-server.service
fi
printf 'waiting for the server'
for _ in $(seq 60); do
    if curl -sf "http://127.0.0.1:$PORT/v1/models" >/dev/null; then
        printf ' ready\n'
        step "Done"
        echo "Chat page: http://localhost:$PORT"
        echo "Try:       echo 'Buongiorno a tutti' | aicmd translate --to English"
        exit 0
    fi
    printf '.'; sleep 1
done
echo
die "the server did not start; see: journalctl --user -u llama-server -n 50"
