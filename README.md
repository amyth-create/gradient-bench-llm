# Gradient Bench LLM

**Closed-loop HPLC gradient method development, driven by a language model.** The app
proposes a gradient method, you run it on the instrument and upload the detector export,
and the model reads the export itself, says what it sees, and proposes the next method.

It is the sibling of [Gradient Bench](https://github.com/amyth-create/gradient-bench), with
the optimiser swapped out. Gradient Bench picks peaks, scores them with a CRF and fits a
Gaussian process to the scores. Gradient Bench LLM has **no peak picker and no CRF**: the export
goes to the model as the data system wrote it, and the model is told that it is developing
an LC method and that the objective is to maximise separation.

![The Run tab](docs/screenshots/01-run.png)

*(Screenshots are from the offline demo, which is why the banner says a stand-in is
answering.)*

---

## The loop

Every cycle is the same four moves.

1. **Get the method.** The model proposes a gradient timetable and a column temperature
   inside the limits you set, with its reason and what it expects to see. You can also
   enter a method of your own: a scouting gradient you already ran, one from the literature.
2. **Run it** on the instrument, unchanged.
3. **Upload the trace**, the ASCII export of the data system. It is copied into the
   campaign folder untouched and sent to the model in full, together with the export of
   the best run so far. The model reports the peaks it sees, the regions it cannot
   resolve, and whether the new run is the better separation.
4. **Check the reading and record.** The model's apexes are drawn on the chromatogram and
   its unresolved regions are shaded, next to the best run's trace. You confirm the verdict
   or overrule it, add a note if something needs saying, and record.

What is recorded is your decision. The best run is the one the model is shown in full and
builds on, so a wrong verdict left standing would steer the rest of the campaign.

## How the model is asked

Two questions, each a single request built from the campaign folder and nothing else:

| request | what it carries | what comes back |
|---|---|---|
| **read** | the campaign facts, the log of every run, the export of the best run, the export of the new run | summary, peak apexes with a state each (resolved / partly / fused), unresolved regions, and a verdict against the best run: better, worse or tie |
| **propose** | the campaign facts, the limits, the log of every run, the exports of the best run and of the latest run | gradient nodes, temperature, rationale, expectation |

- **Exports go in whole.** A file under the per-trace allowance (150 000 tokens by default)
  is sent exactly as written. A longer one is thinned by averaging neighbouring samples
  until it fits, under a first line that tells the model so. A numeric export runs at about
  1.6 characters per token; a 28 min run at 1 Hz is about 30 000 tokens.
- **Older runs are carried as the model's own reading of them** plus your notes, because
  forty verbatim exports do not fit in one request and would be paid for again every turn.
  At most two exports travel in a request.
- **There is no chat history.** Every request is rebuilt from the files in the campaign
  folder, so a campaign can be closed, copied to another machine and continued, and the
  Conversation tab shows everything the model was told.
- **Answers are structured.** Each request asks for a JSON object under a strict schema, so
  a reply is the shape the loop expects or an error, never prose to scrape.
- **The objective is stated in words**, in `gradient_llm/prompts/system.txt`: more
  components as their own peaks first, then deeper valleys, fewer unresolved regions,
  sharper peaks, and only then a shorter run. A campaign copies that file into its own
  folder when it is created and keeps using its copy.

A proposal outside the limits, or equal to a method already run, is never shown to you. It
goes back to the model with the reason, up to three times.

![The Conversation tab](docs/screenshots/02-conversation.png)

---

## Install

Python 3.10 or newer and about 100 MB of disk. No torch, no database, no Node.

### Windows

The PC beside an HPLC usually is one, so this is the path to expect. You need two things
first:

- **Python** from [python.org](https://www.python.org/downloads/windows/). In the installer,
  tick **Add python.exe to PATH**.
- **Git for Windows** from [git-scm.com](https://git-scm.com/download/win). The repository
  is private, so the first `git clone` opens a browser window to sign in to GitHub.
  Without Git, sign in on github.com, use **Code → Download ZIP** and unpack it instead.

Then, in **PowerShell**:

```powershell
git clone https://github.com/amyth-create/gradient-bench-llm.git
cd gradient-bench-llm
py -3 -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
copy .env.example .env
notepad .env
```

The last line opens the settings file. Fill in the endpoint, the deployment name and the
key as described under [The model](#the-model), save, and close Notepad. Then check the
install and start the app:

```powershell
python -m gradient_llm.scripts.check_llm
python -m pytest gradient_llm/tests -q
python -m gradient_llm.api.app
```

The first prints a last line starting with `OK`, the second ends in `103 passed`. The third
prints the address to open in a browser on the same PC, **http://127.0.0.1:5052**, and
keeps running; stop it with Ctrl+C.

On later days, three lines start it again:

```powershell
cd gradient-bench-llm
.venv\Scripts\Activate.ps1
python -m gradient_llm.api.app
```

If something does not work:

| what you see | what to do |
|---|---|
| `py` is not recognised | Use `python -m venv .venv` instead. This is usually a Microsoft Store install of Python rather than one from python.org. |
| `Activate.ps1 cannot be loaded because running scripts is disabled` | That is the execution policy, not the install. `Set-ExecutionPolicy -Scope Process -ExecutionPolicy RemoteSigned` clears it for the current window only and needs no administrator. |
| You are in `cmd.exe`, not PowerShell | The activation line is `.venv\Scripts\activate.bat`. Everything else is the same. |
| The page says **model not set up** | `.env` is missing or a value in it is empty. It must be called exactly `.env` and sit in the `gradient-bench-llm` folder; if it was saved as `.env.txt`, rename it. |
| `check_llm` says the key was refused, or the deployment was not found | The message names the variable to look at. The endpoint normally ends in `/openai/v1`, and the deployment is the name shown in the Azure portal, not the model's name. |
| `check_llm` cannot reach the deployment | The lab network may send web traffic through a proxy. Ask IT for the address and run `$env:HTTPS_PROXY="http://<proxy>:<port>"` in the same window before starting the app. |
| The browser refuses the page after you chose another port | Chrome and Edge block a few ports outright, 5060 and 5061 among them. Use the default 5052 or another port such as 8000. |

**Keep `runs.csv` closed in Excel while you record.** Windows will not let a file be
replaced while another program holds it open. The run is still recorded (the record is
`runs.json`), but `runs.csv` stays one run behind until it has been closed and the next
run is recorded. Open it whenever you like; close it before you press Record.

### macOS / Linux

```bash
git clone https://github.com/amyth-create/gradient-bench-llm.git
cd gradient-bench-llm
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env               # then fill it in
```

Once the environment is active, every command below is the same on every platform.

### The model

One Azure OpenAI deployment, named in `.env` in this folder. The file is not in the
repository (it holds a key); the install steps above make it by copying `.env.example`.
Fill in:

```
AZURE_ENDPOINT=https://<resource>.openai.azure.com/openai/v1
AZURE_DEPLOYMENT=<deployment name>
AZURE_API_KEY=<key>
AZURE_API_VERSION=            # classic endpoint only
```

`.env` is in `.gitignore`. The key stays in that file: it is not written to a campaign
folder and not sent to the page. To keep the file elsewhere, point `GRADIENT_LLM_ENV_FILE`
at it. Check it with:

```bash
python -m gradient_llm.scripts.check_llm
```

or with **Check connection** on the Setup tab. The file is read on every request, so
filling it in needs no restart. To see what the deployment is good for, not only whether
it answers, run the [benchmark](#benchmark-the-deployment-first). Without a key the app still opens campaigns, takes your
own methods and traces, and records your verdicts; only the model's two steps wait.

### Run it

```bash
python -m gradient_llm.api.app                         # http://127.0.0.1:5052
python -m gradient_llm.api.app --port 8000
python -m gradient_llm.api.app --open /path/to/a/campaign
python -m gradient_llm.api.app --demo                  # no key, no tokens: see below
```

`--demo` puts a stand-in behind the model's two steps so the screens can be clicked
through offline. It is not a model: proposals are a fixed walk through the limits and
readings are a count of local maxima. The page says so on every screen while it is on.

The frontend is pre-built into `gradient_llm/api/static/`. To change the interface:

```bash
cd frontend && npm install && npm run build            # builds into ../gradient_llm/api/static
npm run dev                                            # dev server, proxies /api to :5052
```

---

## Benchmark the deployment first

A campaign trusts the model with three things: reading an export, saying which of two runs
is the better separation, and proposing the next method. On your sample nobody knows the
right answer to any of them, so a weak deployment only shows itself runs later, in
instrument time. The benchmark asks the same three things where the answers are known.

It is the first card on the Run tab of a new campaign (**Benchmark the deployment**), it
stays on the Setup tab afterwards, and it runs from the command line:

```bash
python -m gradient_llm.scripts.benchmark                 # the deployment in .env
python -m gradient_llm.scripts.benchmark --effort medium
```

**What it sends.** 18 requests, built by the same code and under the same JSON schemas as a
campaign's, with the campaign's own prompt and model settings:

| part | requests | what is scored |
|---|---|---|
| **read** | 6 exports, from every peak on its own to a crowded two-minute gradient | the peaks it names against the peaks that are there; its count; peaks it invents, the injection disturbance among them |
| **compare** | 8 pairs: 4 where the difference is plain, 3 that differ by one or two peaks, and one method injected twice | whether its verdict is the right one; the second injection should be "no difference" |
| **propose** | 4 runs to improve on | whether the method is inside the limits at the first attempt, and whether it is a better separation than the run shown |

About 290 000 tokens in and one to four minutes. The first request goes out alone: if the
deployment cannot answer it (a wrong key, a deployment that does not take a JSON schema, an
output allowance too small for its reasoning), the run stops there and says why. That makes
it the deployment check as well.

**Where the answers come from.** The chromatograms are simulated from the compound library
of the [HPLC Simulator](https://github.com/pgboswell/hplc-simulator): the measured retention
of 21 compounds on a Waters BEH C18 column and 22 on an Agilent Zorbax SB-C18, run through a
linear-solvent-strength model of a 100 x 2.1 mm column, with detector noise, a baseline that
rises with %B and an injection disturbance added. Ten methods were taken from a grid of
22 080 per column. Since every band's position and width is known, so is the truth:

- a **peak** is named when the model gives an apex within a peak width of one that stands
  on its own in the noise-free signal. One it does not name, but that lies in a stretch it
  reported as unresolved, is caution and not a miss: the prompt tells the model not to
  count what it cannot count with confidence;
- a **count** is right anywhere between the peaks that stand on their own (less those it
  declared unresolved) and the bands a reader could defend counting, so a shoulder may be
  counted or not;
- a **verdict** is right when it agrees with the order the objective gives the two runs
  (more peaks of their own, then deeper valleys); the pairs were chosen so both agree;
- a **proposal** is better when the simulator, run at the proposed method, gives a
  separation ahead of the run the model was shown.

No other model and no peak picker is in the scoring.

**What comes back.** Each part is graded strong, usable or weak, and the three make a
level:

| level | when | |
|---|---|---|
| **Ready** | all three strong | |
| **Usable with care** | nothing weak in reading or comparing | the result names what to watch |
| **Not recommended** | reading or comparing is weak | try a higher reasoning effort or another deployment |
| **Did not finish** | the first request, or a third of them, failed | the deployment check failed; the reason is shown |

with the numbers behind it, a sentence per part on what to expect at the bench, and the time
and tokens a read and a proposal took. Every task can be opened: the export is drawn with
what the simulator put in it marked under the axis and the model's reading on top. The grade
boundaries (for example, strong reading means nine peaks in ten named, nearly all the
rest declared unresolved, a defensible count on four exports in five, and no more than one
invented peak per two exports) are in `gradient_llm/benchmark/bench.py`; they are
judgement, not statistics.

**What four deployments scored.** One run each on 1 December 2026, as deployed (no
reasoning effort set), with the app's prompt and default settings. The page shows a new
result next to these.

| deployment | level | peaks named of 230 | left unresolved | missed | not there | verdicts right of 7 | same run twice | better methods of 4 | reading a pair |
|---|---|---:|---:|---:|---:|---:|---|---:|---:|
| gpt-6-astra | Ready | 220 | 10 | 0 | 0 | 7 | no difference | 3 | 15 s |
| gpt-6-luna | Usable with care | 217 | 5 | 8 | 0 | 7 | no difference | 3 | 47 s |
| gpt-5.4 | Usable with care | 171 | 52 | 7 | 2 | 7 | no difference | 3 | 8 s |
| gpt-4o | Not recommended | 45 | 46 | 139 | 69 | 4 | "better" | 3 | 6 s |

Reading is what tells them apart, then comparing: gpt-4o invents peaks, counts the
injection disturbance on five exports and calls a repeat injection an improvement. The
proposing part did not separate these four at all (each improved on the same three runs and
failed on the same fourth), so read it as a check that proposals are usable, not as a
ranking. A run was about 282 000 tokens in and one to four minutes.

The result is written to `benchmark.json` in the campaign folder and, keyed by deployment,
model settings and prompt, to `~/.gradient_llm/benchmarks`, so the next campaign on the
same deployment starts with it and nothing is paid twice. Change the deployment, the
reasoning effort or the prompt and the page says the result no longer applies. The
benchmark's tokens are not counted in the campaign's.

**What it cannot tell you.** The simulated peaks are Gaussian on a clean baseline, and the
benchmark campaign is one linear segment of at most 10 minutes. A deployment that struggles
here will struggle more on a real export. One that does well here can still misread a
crowded real sample, which is why step 4 of the loop stays. And four single proposals say
whether the model moves in the right direction, not how many runs a whole campaign takes.

## Your first campaign

Press **New campaign**. The wizard asks for:

- **The folder** the campaign is created in.
- **What the campaign is**: sample, column, mobile phases, flow rate, detector, instrument,
  and whatever you run around the gradient (injection, wash, re-equilibration). The model
  has never seen your bench, and this text is all it knows about the chemistry. It is sent
  word for word with every request.
- **What you know and what you want**, in your own words: how many components you expect,
  which peak is the solvent front, the pressure limit, the region you care about. The
  model is told to trust this over its own guesses. You can keep adding to it on the Setup
  tab, and each run takes a note of its own.
- **The limits on the method**, fixed for the life of the campaign:

  | limit | default | |
  |---|---|---|
  | starting %B | 2 – 40 | |
  | final %B | 10 – 100 | %B may hold or rise along the gradient, never fall |
  | gradient length | 10 – 30 min | the time of the last node |
  | column temperature | 25 – 60 °C | set both ends equal for a fixed oven |
  | segments | up to 3 | 1 is a plain ramp; more allows holds, steps and bent gradients |

  Values are keyed in steps of 1 %B, 0.5 min and 1 °C.
- **The plan**: the run budget (25 methods by default), the tokens-per-trace allowance, and
  the reasoning effort if your deployment needs it stated.

The model is told how many runs are left and plans around it. The budget can be extended
later, and the campaign finished or reopened, each with a reason that goes on the record.

## Connecting the instrument (Chromeleon 7)

By default the app is manual: it shows the method, you run it, you upload the export. With
a Thermo Scientific HPLC under Chromeleon 7 and an SDK licence, the app can do step 2
itself: create the sequence, start it, watch it, and collect the trace.

```
Run tab ─ approve ─▶ loop.submit_run ─▶ ChromeleonBridge.exe submit ─▶ Chromeleon queue ─▶ HPLC
Run tab ◀─ trace ─── loop.poll ◀────── ChromeleonBridge.exe status / export ◀──────────────┘
```

1. **Build the bridge** on the Chromeleon PC: `cd bridge\ChromeleonBridge` then
   `dotnet build -c Release`. Details, the logon variables and the first-run checklist are
   in [`bridge/README.md`](bridge/README.md). Run this app on the same PC.
2. **Make a template** instrument method in Chromeleon for your column: flow, pressure
   limits, equilibration, detector, acquisition. Each run is a copy of it in which only %B
   over time, the oven temperature and the stop time are replaced.
3. **Setup tab → The instrument → through Chromeleon.** Fill in the instrument, the folder
   for new sequences and the template's URL, press **Check the instrument**, and take the
   %B and temperature symbols it finds in the template. Injection volume, vial position,
   detector channel and an optional wash (%B, ramp, hold) are set here too.
4. **Run tab.** Step 2 now shows the whole pump programme (gradient, then wash) and a
   **Send run N to the instrument…** button, then **Inject run N now**. Nothing is injected
   without that second click on that one run.

What holds, whatever the model proposes:

| rule | where |
|---|---|
| Only a method inside the campaign's limits is injected; the gate is run again right before the instrument | `loop.submit_run` |
| One injection per approval, of the run the page was showing | `/api/instrument/submit` needs `approved` and the run number |
| What is about to be injected is written to `state.json` before Chromeleon is asked | `loop.submit_run` |
| Chromeleon's ready check decides whether the queue starts; it is never forced (a warning stops it too) | `Commands.Submit` |
| Nobody else's control, queue or sequence is touched; this is checked again right before control is taken | `Commands.Guard`, `Commands.Abort` |
| "Stopped" is only said when the queue shows the sequence gone or ended | `Commands.Abort` |
| A run in flight is stopped before its method can be discarded | `loop.discard` |
| If the bridge does not answer, the app says it does not know, and asks you to look before sending again | state `unknown` |
| A lost connection never blocks a campaign: **Stop watching** lets go of the run without touching the instrument, and the file drop takes the export | `loop.detach_run`, `loop.add_upload` |
| A poll, a stop and a start cannot overwrite each other's view of the run | `loop._RUN_LOCK` |

A run survives closing the app: Chromeleon owns it, and the sequence URL is in `state.json`.
The page asks about it every 15 s while it is open and collects the trace when the
injection is finished. A recorded run keeps how it was injected (`instrument` in
`runs.json`: sequence, programme, times).

A collected export carries the whole pump programme in its header, the wash marked, so the
model knows where the gradient ends and the wash begins. Tell it about the re-equilibration
and anything else the template fixes in *Fixed parts of the method*.

**Not yet run on an instrument.** The bridge compiles against the Chromeleon 7.2.10 SDK and
the Python side is tested against a simulated instrument and a stand-in for the bridge, but
no part of this has driven a real HPLC. The first-run checklist in `bridge/README.md` lists
the eight things to confirm on the bench, in order.

To try the screens with no instrument: start with `--demo` and choose *on a simulated
instrument* on the Setup tab. Traces are computed from the pump programme and say
SIMULATED in their first line.

## A campaign is a folder

```
<wherever you chose>/<campaign-name>/
    campaign.json        facts, limits, settings, budget, the best run, every event
    system_prompt.txt    the instructions this campaign's requests start with
    runs.json            the record: method, rationale, reading, verdict, notes
    runs.csv             the same record, flat, rewritten on every run (opens in Excel)
    state.json           the run in flight (and where it is on the instrument), so closing the laptop loses nothing
    traces/run01.txt     every uploaded export, byte for byte
    transcript.jsonl     every request and answer, with tokens and seconds
    benchmark.json       the deployment benchmark, if it was run from this campaign
```

All plain text. Writes go through a temporary file and a rename. A discarded run's export
is moved to `traces/discarded/`, not deleted: it was bench time.

## What it costs

Measured on one deployment with two real exports (1 665 and 3 231 lines): proposing
took 6 to 8 s, reading a single trace 27 s and 30 000 input tokens, reading a pair 19 s and
86 000 input tokens. A run costs one read and one propose, so a 25-run campaign of such
traces is in the region of 3 to 4 million input tokens. The token count and model time are
in the header and on the Conversation tab as the campaign goes.

## What is not here

Things Gradient Bench does that this app does not, deliberately or not yet:

- **One vendor.** The instrument seam (`gradient_llm/instrument/base.py`, five functions)
  has one real driver, Chromeleon 7. Other data systems still go through the file drop.
- **No instrument check or drift chart.** Gradient Bench re-runs one fixed method and
  charts its CRF. Without a score there is nothing to chart, so nothing here tells
  instrument drift from chemistry. Re-run a known method yourself if the column is ageing.
- **No replicates and no noise estimate.** One injection per method.
- **No numeric objective.** The verdict is a comparison of two traces, by the model, that
  you confirm. The peak counts on the Results tab are the model's reading, not a
  measurement.
- **The model is not always right about a trace.** On clean mixtures its reading matches a
  peak table; on a sample with many fused peaks it miscounts and misjudges close pairs more
  often. That is why step 4 exists.

## What is in here

```
gradient_llm/
  core/
    method.py        what a method is, the limits, the one feasibility gate
    trace.py         read any ASCII export, thin it when too long, thin it for drawing
    prompts.py       the two requests and their JSON schemas
    llm.py           .env settings, the client, one structured call
    demo.py          the offline stand-in behind --demo
  benchmark/
    sim.py           the simulated instrument: retention, the export, the truth
    bench.py         the 18 requests, the scoring, the grades and what they mean
    data/            the compounds, the ten methods with their truth, the exports (NOTICE.md: source and licence)
  prompts/system.txt the instructions: the objective, how to read an export, how to work
  instrument/
    base.py          the five things an instrument does, the campaign's settings for one
    chromeleon.py    Chromeleon 7: starts the bridge, one question per process
    simulated.py     no instrument: for the tests and --demo
  store/campaign.py  a campaign is a folder
  loop.py            THE ENGINE: propose / inject or upload / read / record, and every rule
  jobs.py            background threads the page polls
  api/app.py         Flask routes, a thin translation over loop and store
  scripts/           check_llm.py, benchmark.py, build_benchmark.py (rebuilds benchmark/data)
  tests/             103 tests, all offline (test_instrument.py: programme, settings, loop with an instrument, bridge client)
bridge/ChromeleonBridge/    the C# program that talks to the Chromeleon SDK (Windows, built on the bench PC)
frontend/            React source (Vite); the design system is Gradient Bench's
```

## Tests

```bash
python -m pytest gradient_llm/tests -q                 # 103 passed
```

No test calls a deployment or an instrument. A scripted stand-in sits behind the seam the
loop calls the model through, a simulated instrument behind the seam it calls the
instrument through, and the chromatograms are synthetic. The benchmark is tested with an
oracle that answers from the simulator's truth, which must score full marks.
