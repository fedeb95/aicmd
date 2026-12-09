# aicmd

Small Unix-style AI commands for modest hardware. Each command is one prompt sent to an
OpenAI-compatible server; text comes from a file or stdin, the answer streams to stdout.

Tested on an Intel Celeron J4125 (4 cores, no AVX, 8 GB RAM, no GPU).

## Commands

```bash
aicmd summarize notes.txt                    # or: cat notes.txt | aicmd summarize
aicmd rewrite "formal email" draft.txt
aicmd translate --to English letter.txt
aicmd describe photo.jpg                     # or: -p "how many cows are there?"
cat error.log | aicmd ask "what went wrong?"
aicmd recipe "eggs, tomato, basil, pasta" -p 2 --time "under 20 minutes"
aicmd models                                 # models offered by the local server
```

Options on every command: `-m/--model` (local: `fast`, `smart`, `vision`), `-r/--remote`
(use OpenRouter instead of the local server), `--max-tokens`, `--timeout`; on text commands,
`--cut` (see below).

### Long input

The local models read about 4,000 tokens at a time (roughly 10-16 KB of text), and slowly:
a full context takes about 3 minutes with `fast`. Longer input is split at paragraph or
line breaks into parts that fit, and handled the way each command needs:

| command | long input |
|---|---|
| `translate`, `rewrite` | each part in turn; the results are printed in order, so nothing is lost |
| `summarize` | each part is summarized, then the summaries are summarized |
| `ask` | the question is asked of each part; each answer is printed as soon as it is ready, under the line range it covers |

Progress and a time estimate go to stderr. Reading costs about 3 minutes per part with
`fast`, so a 200 KB log takes an hour or more. For long input, filter it first, use `--remote`,
or add `--cut` to read only the part that fits: the start of the text, or the end for `ask`,
where piped text is usually a log whose latest lines matter most.

```bash
journalctl -p err -b | aicmd ask "what went wrong?"     # errors since boot: one part, ~1.5 min
journalctl -b | aicmd ask "any errors?" --cut           # only the latest lines
journalctl -b | aicmd ask "any errors?" -r              # all of it, on OpenRouter
```

An empty pipe is an error, so a chain such as `... | aicmd ask "x" | aicmd ask "y"` stops
when an earlier command fails instead of asking the question without its context.

## Quick setup

Requirements: Linux x86_64 with systemd, `curl`, `tar`, Python 3.10+ with `venv`,
about 2.5 GB of free disk and 2 GB of free RAM.

```bash
git clone git@github.com:fedeb95/aicmd.git && cd aicmd
./setup.sh
```

The script, safe to re-run:

1. installs aicmd in `./venv` and links the command into `~/.local/bin`;
2. downloads the prebuilt llama.cpp release (`b9811`, CPU build) into `~/.local/share/llama/`;
3. downloads the three models below into `~/models` (about 2.2 GB);
4. writes `~/.config/llama/models.ini` and the systemd user service `llama-server`,
   backing up any older version of either file;
5. starts the service (it also starts at every login) and waits until it answers.

Then try `echo 'Buongiorno a tutti' | aicmd translate --to English`, or open the chat page
at http://localhost:8080.

Options, as environment variables:

```bash
MODELS="fast vision" ./setup.sh              # install only some models
LLAMA_DIR=~/llama-b9811 ./setup.sh           # reuse a llama.cpp folder you already have
MODELS_DIR=/data/models PORT=8081 ./setup.sh
SKIP_SERVICE=1 ./setup.sh                    # files only, do not touch systemd
```

## The server

aicmd talks to `http://localhost:8080/v1`: llama.cpp's `llama-server` in router mode. It
offers three models but keeps only one in memory, loading the one each request asks for
(switching takes a few seconds) and freeing RAM after 10 idle minutes.

| Name     | Model                        | Speed on J4125 (read / write, tok/s) | Use for                     |
|----------|------------------------------|--------------------------------------|-----------------------------|
| `fast`   | Qwen2.5-0.5B-Instruct Q8_0   | 23 / 10.5                            | default, quick tasks        |
| `smart`  | Qwen2.5-1.5B-Instruct Q4_0   | 11 / 5.5                             | `-m smart` when fast is weak |
| `vision` | SmolVLM-500M-Instruct Q8_0   | about 20 s per image                 | `describe`                  |

The same server gives a chat page with image upload at http://localhost:8080, so aicmd
has no UI of its own.

Managing it:

```bash
systemctl --user status llama-server         # is it running?
systemctl --user restart llama-server        # after editing ~/.config/llama/models.ini
journalctl --user -u llama-server -f         # logs
systemctl --user disable --now llama-server  # stop it and don't start at login
```

To add a model, put the GGUF file in `~/models`, add a section to `models.ini` and
restart; then use it with `aicmd ... -m <section-name>`. On CPUs without AVX prefer
Q4_0 or Q8_0 files: Q4_K_M measured about 2x slower here.

### Manual setup

What `setup.sh` does, by hand:

```bash
# aicmd
python3 -m venv venv && ./venv/bin/pip install -e .
ln -s "$PWD/venv/bin/aicmd" ~/.local/bin/aicmd

# llama-server
mkdir -p ~/.local/share/llama && cd ~/.local/share/llama
curl -LO https://github.com/ggml-org/llama.cpp/releases/download/b9811/llama-b9811-bin-ubuntu-x64.tar.gz
tar xzf llama-b9811-bin-ubuntu-x64.tar.gz

# models
mkdir -p ~/models && cd ~/models
curl -LO https://huggingface.co/Qwen/Qwen2.5-0.5B-Instruct-GGUF/resolve/main/qwen2.5-0.5b-instruct-q8_0.gguf
curl -LO https://huggingface.co/Qwen/Qwen2.5-1.5B-Instruct-GGUF/resolve/main/qwen2.5-1.5b-instruct-q4_0.gguf
curl -LO https://huggingface.co/ggml-org/SmolVLM-500M-Instruct-GGUF/resolve/main/SmolVLM-500M-Instruct-Q8_0.gguf
curl -LO https://huggingface.co/ggml-org/SmolVLM-500M-Instruct-GGUF/resolve/main/mmproj-SmolVLM-500M-Instruct-Q8_0.gguf
```

`~/.config/llama/models.ini` (use absolute paths):

```ini
version = 1

[*]
c = 4096
np = 1
t = 4                     ; number of CPU cores
sleep-idle-seconds = 600

[fast]
model = /home/you/models/qwen2.5-0.5b-instruct-q8_0.gguf
load-on-startup = true

[smart]
model = /home/you/models/qwen2.5-1.5b-instruct-q4_0.gguf

[vision]
model = /home/you/models/SmolVLM-500M-Instruct-Q8_0.gguf
mmproj = /home/you/models/mmproj-SmolVLM-500M-Instruct-Q8_0.gguf
```

`~/.config/systemd/user/llama-server.service`:

```ini
[Unit]
Description=Local LLM server for aicmd (llama.cpp router)

[Service]
Environment=LD_LIBRARY_PATH=%h/.local/share/llama/llama-b9811
ExecStart=%h/.local/share/llama/llama-b9811/llama-server --host 127.0.0.1 --port 8080 --models-preset %h/.config/llama/models.ini --models-max 1
Nice=10
Restart=on-failure

[Install]
WantedBy=default.target
```

```bash
systemctl --user daemon-reload && systemctl --user enable --now llama-server
```

### Other servers

Any OpenAI-compatible server works. For Ollama set `url: http://localhost:11434/v1` and
`model: <an Ollama model name>` in `~/.aicmd.yaml`.

## Configuration

`~/.aicmd.yaml`; every key is optional and can also be set as `AICMD_<KEY>`:

```yaml
url: http://localhost:8080/v1
model: fast
vision_model: vision
remote_url: https://openrouter.ai/api/v1
remote_model: openrouter/free
openrouter_key: sk-or-...      # needed only for --remote
timeout: 600
```

## Tests

```bash
./venv/bin/pip install -e '.[test]' && ./venv/bin/pytest tests
```

The tests use a fake server, so they need no model.
