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
(use OpenRouter instead of the local server), `--max-tokens`, `--timeout`.

## Install

```bash
python3 -m venv venv && ./venv/bin/pip install -e .
ln -s "$PWD/venv/bin/aicmd" ~/.local/bin/aicmd
```

## Server

aicmd expects a local server at `http://localhost:8080/v1`. The reference setup is
llama.cpp's `llama-server` in router mode, run as a systemd user service, with three
models in `~/.config/llama/models.ini`:

| Name     | Model                        | Speed on J4125 (read / write, tok/s) |
|----------|------------------------------|--------------------------------------|
| `fast`   | Qwen2.5-0.5B-Instruct Q8_0   | 23 / 10.5                            |
| `smart`  | Qwen2.5-1.5B-Instruct Q4_0   | 11 / 5.5                             |
| `vision` | SmolVLM-500M-Instruct Q8_0   | about 20 s per image                 |

The same server gives a chat page with image upload at http://localhost:8080, so aicmd
has no UI of its own. Ollama works too: set `url: http://localhost:11434/v1`.

On CPUs without AVX prefer Q4_0 or Q8_0 files: Q4_K_M measured about 2x slower here.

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
