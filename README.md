# aicmd

AI commands that run on your own computer, even an old or cheap one: no GPU, no cloud
account, no data leaving the machine. Use them in the terminal, or from the right-click
menu of your file manager.

```bash
aicmd summarize report.pdf
aicmd proofread letter.docx
echo "Buongiorno a tutti" | aicmd translate --to English
journalctl -p err -b | aicmd ask "what went wrong?"
aicmd describe photo.jpg
```

Each command sends one request to a small language model running locally, and prints the
answer as it is written. Text comes from a file or from a pipe, so aicmd fits in ordinary
shell pipelines. When a task is too hard or too long for a small local model, `-r` sends
it to a free online model instead.

aicmd is built and tested on an Intel Celeron J4125: 4 cores, no AVX, 8 GB of RAM, no GPU.
Faster machines simply get faster answers.

## Install

You need Linux on a 64-bit Intel or AMD processor, with systemd (most distributions),
`curl`, `tar` and Python 3.10 or newer with `venv`. Plan for about 2.5 GB of disk space
and 2 GB of free RAM.

```bash
git clone https://github.com/fedeb95/aicmd.git
cd aicmd
./setup.sh
```

The setup takes a few minutes, most of it downloading about 1.9 GB of models. It installs
the `aicmd` command and a small background service, `llama-server`, which runs the models
and starts by itself at every login. It is safe to run again: it skips what is already
done. See [What setup.sh does](#what-setupsh-does) for the details.

When it ends, try:

```bash
echo "Buongiorno a tutti" | aicmd translate --to English
```

If the shell says `aicmd: command not found`, add `~/.local/bin` to your `PATH` (setup
prints a note when it is missing), then open a new terminal.

You also get a chat page in the browser, with image upload, at http://localhost:8080, and
on a desktop an "AI chat" entry in the applications menu that opens it.

## From the file manager

Setup adds an **AI** menu to the file manager: right-click a file, then **Scripts > AI**
(GNOME Files, Nemo, Caja) or **AI** (Dolphin), and pick what to do:

| Entry | What it does |
|---|---|
| Summarize | summarizes the file |
| Translate… | asks for the language (your system's language is suggested), then translates |
| Proofread | corrects spelling and grammar, showing removed words struck out in red and new ones in green |
| Rewrite… | asks how (formal, shorter, a bullet list…), then rewrites |
| Explain | explains the file: a script, a configuration file, an error log |
| Ask about it… | asks for your question, then answers it about the file |
| Describe image | describes a picture |

The answer appears in a small window as it is written, with **Copy** and **Save…**
buttons; for Proofread they copy or save the corrected text, for Summarize the final
summary. The status line shows how long it has been working and about how long is left.
Long files are read in parts: a progress bar shows which part it is on, Summarize shows
each part's summary as soon as it is ready, and **Read only part of it (faster)** gives a
quicker answer from the beginning of the file (the end, for Ask) instead of all of it.
See [Long input](#long-input).

On a computer set to Italian, the menu and the window are in Italian (**Riassumi**,
**Traduci…**, **Correggi**…), and Translate suggests `italiano`. Everywhere else they are in
English. The menu takes its language when it is added: after changing the system's
language, run `aicmd desktop install` again.

To add the entries by hand, or to take them away: `aicmd desktop install`,
`aicmd desktop remove` (it removes only what it added).

The window needs Python's tkinter: it is included on Arch and Manjaro; on Debian and
Ubuntu install `python3-tk`, on Fedora `python3-tkinter`. The menu entries are for Linux
for now; the window itself is plain Python and should work elsewhere too.

## Commands

| Command | What it does | Example |
|---|---|---|
| `summarize` | summarizes a text in a few sentences | `aicmd summarize notes.txt` |
| `proofread` | corrects spelling and grammar, and shows what changed | `aicmd proofread letter.docx` |
| `translate` | translates a text | `aicmd translate --to Italian letter.txt` |
| `rewrite` | rewrites a text in another style | `aicmd rewrite "formal email" draft.txt` |
| `ask` | answers a question, about piped text if any | `cat error.log \| aicmd ask "what went wrong?"` |
| `explain` | explains a command, an error, a term, a file | `aicmd explain "chmod +x run.sh"` |
| `describe` | describes an image, or answers about it | `aicmd describe photo.jpg -p "how many cows?"` |
| `speak` | reads text aloud, or saves it as an audio file | `aicmd speak book.epub -c 3 -o ch3.mp3` |
| `voices` | lists the voices for `speak`, or downloads more | `aicmd voices add en_GB-alan-medium` |
| `chapters` | lists the chapters of an EPUB book | `aicmd chapters book.epub` |
| `text` | prints the plain text of a file or of some chapters | `aicmd text book.epub -c 3` |
| `models` | lists the local models | `aicmd models` |
| `desktop` | adds or removes the file manager entries | `aicmd desktop install` |
| `window` | runs a command on a file and shows the answer in a window | `aicmd window summarize report.pdf` |

You can add commands of your own, each a prompt in `~/.aicmd.yaml`: see
[Custom commands](#custom-commands).

Text commands read a file if you give one, or else what is piped in:
`cat notes.txt | aicmd summarize` is the same as `aicmd summarize notes.txt`. The answer
goes to standard output, so it can be saved or piped on:
`aicmd translate --to English it.txt > en.txt`.

Files can be plain text, PDF, Word (`.docx`), LibreOffice (`.odt`), web pages (`.html`) or
EPUB books (`.epub`, footnotes left out).
PDF needs the `pdftotext` program (package `poppler-utils`, or `poppler` on Arch), and works
only on PDFs that contain text, not on scanned pages.

`proofread` shows the corrections inline on a terminal, and prints only the corrected text
when its output goes to a file or a pipe: `aicmd proofread draft.txt > fixed.txt`. Use
`--diff` or `--text` to choose. It uses the `smart` model unless you pick another: `fast`
also "corrects" words that were right.

Answers come in the language of your text or question: aicmd recognizes it and tells the
model which one to use, since small models tend to drift into English otherwise. English
and Italian are the supported languages, the ones aicmd is tested in and has voices for.
Spanish, French, German and Portuguese are recognized too, but the small models are weaker
in them. Use `--lang` (on `explain`) to choose.

Run `aicmd <command> --help` for all its options. The common ones:

| Option | Meaning |
|---|---|
| `-m fast`, `-m smart` | which local model to use (`fast` is the default) |
| `-r`, `--remote` | use a free online model instead (see [Online models](#online-models-optional)) |
| `--max-tokens N` | maximum length of the answer |
| `--timeout S` | seconds to wait before giving up |
| `--cut` | text commands: for long input, read only the part that fits (see [Long input](#long-input)) |
| `--lang Italian` | `explain`: the answer language (default: the language of the text) |


## Books and audio

`speak` reads text aloud with [Piper](https://github.com/OHF-Voice/piper1-gpl), a speech
synthesizer that runs on the CPU, also without AVX. It works one paragraph at a time:
playback starts at once while the next paragraphs are made. On the J4125 a medium voice
speaks about 3.5 times faster than real time, so a 35-minute chapter is saved in about
10 minutes. The voice follows the language of the text: `en_US-lessac-medium` for English,
`it_IT-ugo-medium` for Italian (see [Voices](#voices)).

```bash
aicmd chapters book.epub                      # chapters, words, minutes when read aloud
aicmd speak book.epub -c 8                    # read chapter 8 aloud
aicmd speak book.epub -c 8 -o ch08.mp3        # save it (.mp3, .opus, .ogg, .m4a, .flac, .wav)
aicmd speak book.epub -c 8 -p 12-             # from paragraph 12 (also -p 12, -p 12-14, -p 3,7)
aicmd text book.epub -c 8 -n                  # the chapter with its paragraphs numbered
aicmd text book.epub -c 8 | aicmd summarize   # other commands work on chapters through a pipe

# a podcast episode: a short spoken introduction, then the chapter
{ aicmd text book.epub -c 8 | aicmd summarize --cut; echo; aicmd text book.epub -c 8; } | aicmd speak -o ep08.mp3

# every chapter, one file each
for n in $(seq 8 21); do aicmd speak book.epub -c $n -o "ch$(printf %02d $n).mp3"; done
```

While speaking, the status line shows the paragraph being played: if one sounds wrong,
`-p` makes it again (`-p 12 -o fix.mp3`), or starts again there (`-p 12-`). The numbers are
the same that `aicmd text -n` prints. `--speed` sets the pace (e.g. `0.9`, `1.1`). The chapter's title
is stored in the audio file.

`ffmpeg` is needed for every format except `.wav`; playing needs `paplay`, `pw-play` or
`aplay` (aicmd uses `paplay` when PulseAudio, or PipeWire's PulseAudio layer, is running).

### Voices

Setup downloads two voices, about 60 MB each, into `~/models/voices`: `en_US-lessac-medium`
reads English text, `it_IT-ugo-medium` Italian text. `aicmd voices` lists the voices and
what each one reads:

```bash
aicmd voices                                   # installed voices, and the default ones missing
aicmd voices add en_GB-alan-medium             # download another (official Piper voices by name)
aicmd speak story.txt --voice alan             # use it once (part of the name is enough)
```

Listen to the voices at <https://rhasspy.github.io/piper-samples> before you choose. A text in
another language is read by an installed voice for that language if there is one, otherwise
by the English voice, with a warning. To change the voice for a language, or to use one
voice for everything, set it in `~/.aicmd.yaml`:

```yaml
voices:
  it: it_IT-paola-medium     # Italian text; English keeps en_US-lessac-medium
  es: es_ES-davefx-medium    # Spanish text
```

`voice: it_IT-ugo-medium` instead makes one voice read every text, whatever its language.

Any Piper voice works: copy its `.onnx` and `.onnx.json` files into the folder, or give the
`.onnx` file's path to `--voice`. aicmd does not download voices by itself, only when you
run `aicmd voices add` (or setup).

## What to expect

Small models are fast enough to be useful on weak hardware, but they make mistakes. On the
J4125, with a short text:

| Model | Typical wait | Good at | Weak at |
|---|---|---|---|
| `fast` (default) | 3-40 s | translating into English, rewriting, answering questions about a given text or log, explaining common commands and errors | keeping summaries short, translating into other languages, proofreading (changes correct words), general knowledge, rare details |
| `smart` (`-m smart`) | 10-70 s | all of the above, plus translating into other languages, proofreading and general knowledge | keeping summaries short; still invents details now and then |
| image model (used by `describe`) | about 20 s per image | saying what is in a photo, reading large text in it | small details |
| online (`-r`) | 2-5 s | almost everything | needs internet; your text goes to an outside service |

A rule of thumb: start with the default; if the answer is wrong or in the wrong language,
add `-m smart`; if it matters and the text is not private, add `-r`. Check facts in any
answer before relying on them.

The first request after a pause can take a few extra seconds, while the model loads.

## Long input

The local models read about 4,000 tokens at a time, roughly 10-16 KB of text. aicmd reads
anything longer in parts, in the way each command needs:

| Command | Long input |
|---|---|
| `translate`, `rewrite` | each part in turn, printed in order, so the whole text comes out |
| `summarize` | each part is summarized, then the summaries are summarized; on a terminal (or with `--parts`) each part's summary is printed as soon as it is ready, so you can start reading while it works |
| `ask`, `explain` | each part gets its own answer, printed as soon as it is ready under the lines it covers |

On the J4125 the `fast` model reads about 30 tokens a second, and writes more slowly the
more it has just read (about 15 tokens a second after a short prompt, 2-5 after a long one).
So a 40 KB PDF takes 5-8 minutes to summarize, and a large file can take an hour. Parts are
kept to about 2,500 tokens, so the first results show up within a couple of minutes.

aicmd tells you what to expect: before a long job, how many parts and about how long; during
it, which part it is on and how long is left; and before a single long request, how long
the reading will take. The times come from what the models actually did on your computer
in earlier runs (kept in `~/.cache/aicmd/speed.json`), so there is no estimate on the very
first run. The window from the right-click menu shows the same as a progress bar, and
offers a **Read only part of it (faster)** button, which is the same as `--cut`.

To be quicker:

```bash
journalctl -p err -b | aicmd ask "what went wrong?"   # filter first: errors only, one part
journalctl -b | aicmd ask "any errors?" --cut         # read only what fits: the latest lines
journalctl -b | aicmd ask "any errors?" -r            # all of it, online, in seconds
```

`--cut` keeps the start of the text, or the end for `ask`, since the latest lines of a log
usually matter most.

## Custom commands

A custom command is a prompt with a name, kept in `~/.aicmd.yaml` under `commands:`. It
works like the built-in commands: it reads a file or a pipe, answers in the language of the
text, reads long input in parts, and takes `-m`, `-r`, `--max-tokens` and `--timeout`
(and `--cut`, when it reads a file or a pipe). `aicmd --help` lists custom commands under their own heading.

```yaml
commands:
  recipe:
    help: Propose one recipe from the given ingredients
    prompt: >
      You are a chef. Propose exactly one recipe that uses only these ingredients
      (plus water, salt, pepper and oil). Answer concisely: title, quantities, steps.
    input: argument
    temperature: 0.5
    max_tokens: 600
  commit-msg:
    prompt: Write a one-line git commit message for this diff.
    lang: English
  todo:
    prompt: List every task or deadline in the following text, one per line.
    long_input: answers
```

```bash
aicmd recipe "uova, pomodori, basilico, pasta"
git diff --staged | aicmd commit-msg
aicmd todo minutes.docx
```

| Setting | Meaning | Default |
|---|---|---|
| `prompt` | the instruction; the text goes to the model as a separate message | required |
| `help` | the line shown in `aicmd --help` | the prompt's first line |
| `input` | `text`: a file, or what is piped in; `argument`: the text typed after the command; `none`: no input, the prompt alone | `text` |
| `lang` | `auto`: answer in the language of the input; a language name such as `English`; `none`: say nothing about language | `auto` |
| `long_input` | input too long for the model: `parts`: each part in turn, the results printed in order (like `translate`); `answers`: one answer per part, headed by its lines (like `ask`); `condense`: the results of the parts are joined and done again (like `summarize`); `cut`: only the start that fits | `parts` |
| `model` | the local model to use, e.g. `smart` (`-m` overrides it) | `fast` |
| `temperature` | 0 for steady answers, up to 1 or so for varied ones | `0.2` |
| `max_tokens` | maximum length of the answer (`--max-tokens` overrides it) | `512` |

Write the prompt as an instruction about "the following text": small models follow that
best, with the text kept apart from it. Command names use lowercase letters, digits, `-`
and `_`, and cannot be those of built-in commands. aicmd warns about a custom command that
is not right and skips it; the others still work. Custom commands are not in the
right-click menu.

To run your own code before or after the model, use the shell:
`pdftotext -layout bill.pdf - | aicmd mycommand | tee answer.txt`.

## Online models (optional)

`-r` sends the request to [OpenRouter](https://openrouter.ai), which offers some models
for free. To use it, create an account, make a key at https://openrouter.ai/keys, and put
it in `~/.aicmd.yaml`:

```yaml
openrouter_key: sk-or-...
```

Free models have usage limits, and whatever you send leaves your computer: don't use `-r`
on private text.

## Troubleshooting

| Problem | What to do |
|---|---|
| `aicmd: command not found` | add `~/.local/bin` to your `PATH`, open a new terminal |
| `cannot reach http://localhost:8080/...` | start the server: `systemctl --user start llama-server` |
| `no answer within 600s` | use `--cut`, `-r`, or a longer `--timeout` |
| the answer is wrong or in the wrong language | try `-m smart`, or `-r` |
| `nothing came through the pipe` | the command before aicmd in the pipe printed nothing, or failed |
| everything else is slow while aicmd runs | expected: the model uses the CPU fully, at low priority |
| `reading PDF files needs pdftotext` | install `poppler-utils` (or `poppler` on Arch) |
| `... has no text layer (a scanned PDF?)` | the PDF is made of images of pages; aicmd cannot read those yet |
| no AI entry in the right-click menu | run `aicmd desktop install`; in GNOME Files the entries are under **Scripts** |
| the AI window does not open | run the same thing in a terminal, e.g. `aicmd window summarize file.txt`, to see the error; usually tkinter is missing (see [From the file manager](#from-the-file-manager)) |

The server's own log: `journalctl --user -u llama-server -f`.

## The server

The models run inside `llama-server`, from [llama.cpp](https://github.com/ggml-org/llama.cpp).
`setup.sh` installs it as a systemd *user* service: it runs as you, without root, starts
at every login, and is managed with `systemctl --user`.

### What it costs

The server offers three models but keeps at most one in memory. It loads a model when a
request asks for it, which takes a few seconds, and after 10 minutes without requests puts
it to sleep, giving back almost all its memory. Measured on the J4125:

| State | RAM |
|---|---|
| `fast` in use | about 0.5 GB |
| `smart` in use | about 1.2 GB |
| idle for 10 minutes (model asleep) | about 0.1 GB |
| no model loaded | about 35 MB |

`fast` is loaded right away when the server starts, so the first command after login
doesn't wait for it. While it answers, the server keeps the CPU busy, but at low priority
(`nice` 10): other programs come first, they just get less CPU.

| Name | Model | Speed on J4125 (read / write, tokens per second) |
|---|---|---|
| `fast` | Qwen2.5-0.5B-Instruct Q4_0 | 33 / 15 |
| `smart` | Qwen2.5-1.5B-Instruct Q4_0 | 11 / 5.6 |
| `vision` | SmolVLM-500M-Instruct Q8_0 | about 20 s per image |

### Starting and stopping

| To... | Run |
|---|---|
| see if it is running, and its latest messages | `systemctl --user status llama-server` |
| stop it now (it starts again at the next login) | `systemctl --user stop llama-server` |
| start it again | `systemctl --user start llama-server` |
| restart it, after changing its settings | `systemctl --user restart llama-server` |
| stop it and no longer start it at login | `systemctl --user disable --now llama-server` |
| start it now and at every login again | `systemctl --user enable --now llama-server` |
| follow its log | `journalctl --user -u llama-server -f` |
| free the model's memory now, without stopping it (name the loaded model) | `curl -X POST localhost:8080/models/unload -d '{"model":"fast"}'` |

Usually there is no need to stop it: after 10 idle minutes it gives the memory back by
itself. Stop it if you need all the RAM right now, or disable it if you use aicmd only now
and then, and start it by hand when you do. When it is not running, aicmd says so:

```
aicmd: cannot reach http://localhost:8080/v1/chat/completions. Is the server running? (systemctl --user start llama-server)
```

### Changing its settings

The settings are in `~/.config/llama/models.ini`; restart the service after editing it.
The `[*]` section applies to every model:

| Setting | Meaning |
|---|---|
| `c = 4096` | context: how many tokens a model reads at once. More means fewer parts for long input, but more RAM and slower reading |
| `t = 4` | CPU threads, normally the number of cores |
| `sleep-idle-seconds = 600` | put the model to sleep, freeing its memory, after this many idle seconds |
| `cache-ram = 256` | MB of RAM kept for reusing recent prompts. llama-server's default, 8192, is more than an 8 GB machine has, and reading long input in parts could fill it |
| `load-on-startup = true` | (in a model's section) load this model when the server starts |

The port is set in the service file, `~/.config/systemd/user/llama-server.service`; after
changing it run `systemctl --user daemon-reload`, restart, and set `url` in
`~/.aicmd.yaml` (see [Configuration](#configuration)). Running `setup.sh` again rewrites
both files, keeping a backup of your version.

### Adding a model

Put its GGUF file in `~/models`, add a section for it to `~/.config/llama/models.ini`,
restart the service, and use it with `-m <section name>`:

```ini
[tiny]
model = /home/you/models/some-model-q8_0.gguf
```

On processors without AVX, prefer Q4_0 or Q8_0 files: Q4_K_M ran about twice as slow here.

### What setup.sh does

1. installs aicmd in `./venv`, with Piper for `speak`, and links the command into `~/.local/bin`;
2. downloads the prebuilt llama.cpp release `b9811` (CPU build) into `~/.local/share/llama/`;
3. downloads the three models into `~/models`, and the voices `en_US-lessac-medium` and
   `it_IT-ugo-medium` (about 60 MB each) into `~/models/voices`;
4. writes `~/.config/llama/models.ini` and the service `~/.config/systemd/user/llama-server.service`,
   first backing up any different version of either file;
5. on a desktop, adds the right-click menu entries and the "AI chat" launcher
   (`aicmd desktop install`);
6. starts the service, enables it at login, and waits until it answers.

Options, as environment variables:

```bash
MODELS="fast vision" ./setup.sh              # install only some models
LLAMA_DIR=~/llama-b9811 ./setup.sh           # reuse a llama.cpp folder you already have
MODELS_DIR=/data/models PORT=8081 ./setup.sh # other model folder or port
SKIP_SERVICE=1 ./setup.sh                    # files only, don't touch systemd
SKIP_DESKTOP=1 ./setup.sh                    # no right-click menu entries or launcher
SKIP_SPEECH=1 ./setup.sh                     # no Piper and no voices (no aicmd speak)
VOICES="en_GB-alan-medium it_IT-paola-medium" ./setup.sh  # other voices (VOICES="" for none)
```

### Manual setup

The same steps by hand:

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
curl -L -o qwen2.5-0.5b-instruct-q4_0.gguf https://huggingface.co/bartowski/Qwen2.5-0.5B-Instruct-GGUF/resolve/main/Qwen2.5-0.5B-Instruct-Q4_0.gguf
curl -LO https://huggingface.co/Qwen/Qwen2.5-1.5B-Instruct-GGUF/resolve/main/qwen2.5-1.5b-instruct-q4_0.gguf
curl -LO https://huggingface.co/ggml-org/SmolVLM-500M-Instruct-GGUF/resolve/main/SmolVLM-500M-Instruct-Q8_0.gguf
curl -LO https://huggingface.co/ggml-org/SmolVLM-500M-Instruct-GGUF/resolve/main/mmproj-SmolVLM-500M-Instruct-Q8_0.gguf
```

`~/.config/llama/models.ini` (with absolute paths):

```ini
version = 1

[*]
c = 4096
np = 1
t = 4                     ; number of CPU cores
sleep-idle-seconds = 600
cache-ram = 256           ; MB of RAM for reusing recent prompts (default 8192)

[fast]
model = /home/you/models/qwen2.5-0.5b-instruct-q4_0.gguf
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

Any OpenAI-compatible server works. For Ollama, set `url: http://localhost:11434/v1` and
`model: <an Ollama model name>` in `~/.aicmd.yaml`.

## Configuration

`~/.aicmd.yaml`. Every key is optional and can also be set as an environment variable,
`AICMD_<KEY>`. The defaults:

```yaml
url: http://localhost:8080/v1
model: fast
vision_model: vision
remote_url: https://openrouter.ai/api/v1
remote_model: openrouter/free
openrouter_key:                # needed only for -r
timeout: 600
voices:                        # for speak: the voice for each language of text
  en: en_US-lessac-medium      #   (and for languages with no voice)
  it: it_IT-ugo-medium
voice:                         # one voice for every text instead: a name in voices_dir, or an .onnx path
voices_dir: ~/models/voices    # set it if you ran setup with another MODELS_DIR
```

`voices:` keeps the languages you leave out, so `voices: {it: it_IT-paola-medium}` changes
only the Italian voice. `commands:` holds your own commands; see
[Custom commands](#custom-commands). Neither can be set as an environment variable.

## Uninstall

```bash
aicmd desktop remove
systemctl --user disable --now llama-server
rm ~/.config/systemd/user/llama-server.service ~/.config/llama/models.ini ~/.local/bin/aicmd
rm -r ~/.local/share/llama
```

Then delete the model files setup downloaded into `~/models`, the aicmd folder, and
`~/.aicmd.yaml` if you created one.

## Development

```bash
./venv/bin/pip install -e '.[test]' && ./venv/bin/pytest tests   # fake server, no model needed
./venv/bin/python bench/bench.py                                 # quality and speed, real models
```

`bench/bench.py` runs every command on fixed cases, checks the answers automatically and
times them; add `--remote` to compare with the online model. Results go to `bench/results/`.
