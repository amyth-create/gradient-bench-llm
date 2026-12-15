# ChromeleonBridge

A small Windows program that lets Gradient LLM drive a Thermo Scientific HPLC through
Chromeleon 7. It is the only code in this repository that touches the Chromeleon SDK.

```
gradient_llm (Python)  ──request.json──▶  ChromeleonBridge.exe  ──SDK──▶  Chromeleon 7  ──▶  HPLC
                       ◀─response.json──
```

One command, one process, one answer: `ChromeleonBridge.exe <command> request.json response.json`.
Nothing stays connected between calls. A run belongs to Chromeleon's instrument controller, so
it carries on if this app, or the bridge, is closed, and the app finds it again from the
sequence URL it kept in the campaign's `state.json`.

**Status: compiles, not yet run.** The code builds with 0 errors and 0 warnings against
`Thermo.Chromeleon.Sdk.dll` 7.2.10, and every SDK member it uses was checked against that
assembly. It has not been run against a Chromeleon installation or an instrument. Work
through the [first-run checklist](#first-run-checklist) on the bench PC before trusting it.

## What you need

- The PC that runs the Chromeleon 7 client, with the **SDK licence** (the SDK refuses to
  start without it).
- The .NET SDK (6 or later) to build, from <https://dotnet.microsoft.com/download>. The
  program itself targets .NET Framework 4.8, which Windows 10/11 already has.

## Build

In a terminal on the Chromeleon PC:

```powershell
cd bridge\ChromeleonBridge
dotnet build -c Release
```

The project looks for `Thermo.Chromeleon.Sdk.dll` in `C:\Program Files\Thermo\Chromeleon\bin`
and then in `C:\Program Files (x86)\Thermo\Chromeleon\bin`. If Chromeleon is installed
somewhere else:

```powershell
dotnet build -c Release -p:ChromeleonBin="D:\Thermo\Chromeleon\bin"
```

The result is `bridge\ChromeleonBridge\bin\Release\ChromeleonBridge.exe`, which is where
Gradient LLM looks for it. To keep it elsewhere, set `CHROMELEON_BRIDGE` in `.env`.

The bridge is built 32-bit (x86) by default: the Chromeleon 7.2 SDK checks at start-up that
its host is an x86 process. If the first SDK command fails with "could not load file or
assembly" and mentions an incorrect format, or with an architecture message, your
Chromeleon is 64-bit: rebuild with `-p:PlatformTarget=x64`. `ChromeleonBridge.exe version`
prints the bitness it runs as.

The SDK assembly is Thermo's and is copied next to the exe by the build. `bin/` and `obj/`
are in `.gitignore`; do not commit them.

## Logon

Set in `.env` beside the model's settings, or in the environment. Never in a campaign folder.

| variable | when |
|---|---|
| `CHROMELEON_USER` | Chromeleon's user management is on |
| `CHROMELEON_PASSWORD` | same |
| `CHROMELEON_ROLE` | the user has more than one role |

With user management off, leave all three empty. The app always sets
`CHROMELEON_NO_DIALOG=1`, so a missing logon is an error message and not an invisible
dialog. Run the bridge by hand without that variable and Chromeleon's own logon dialog opens.

Use a Chromeleon user whose role may create sequences in one folder and control one
instrument, and nothing more.

## The template method

Every run is a copy of one instrument method, the template, made by you in Chromeleon's
method editor for your column and your instrument. The bridge changes four things in the
copy and nothing else:

1. The pump's property steps in the **Run** stage. The template's own set at its first
   gradient time step (flow, %B, %C, %D, curve; whatever your pump has) is repeated at every
   node of the new programme, with %B replaced. Flow therefore stays what the template says.
2. The %B steps in stages **before Run** (equilibration), set to the first node's %B.
3. The oven set point, wherever its symbol appears.
4. The time of the **StopRun** stage, moved to the end of the new programme.

Flow, pressure limits, the ready-wait, equilibration time, autosampler and detector settings,
and acquisition on/off are the template's. So the template must:

- be a gradient method for the instrument named in the settings, with a Run stage that
  sets %B (a two-point gradient is enough);
- set the column oven temperature;
- switch acquisition on at injection and off in StopRun, not at a fixed time inside Run. The
  bridge refuses a template that schedules anything other than the pump after the new end
  of the programme, and says which step.

The symbol names (`PumpModule.Pump.%B.Value`, `ColumnOven.Temperature.Nominal`, …) depend on
how the instrument was configured. They are not assumed: **Check the instrument** on the
Setup tab reads the template and offers the ones it finds.

## What the bridge will not do

- Start a queue that is not idle, or that holds any sequence a start could run other than
  the one it just added. Finished sequences are ignored; cancelled and failed ones are not,
  because Chromeleon can start those again. The campaign's own cancelled or failed
  sequences from earlier runs are taken off the queue first (the app sends their URLs as
  `mine`); anyone else's make it refuse.
- Take control from another user, to start or to stop. `TakeControl` in the SDK forces
  control, so the holder is checked first, and checked again right before control is taken,
  because creating and editing the method takes time.
- Start past a failed ready check. It uses `CheckAndStartQueue`, which does not start on a
  **warning** either. The messages come back to the page and the sequence that was created
  is taken off the queue again. If a harmless standing warning blocks every start, clear it
  in Chromeleon; the `force` flag of `submit` exists for a request made by hand and the app
  never sends it.
- Stop a run that is not the sequence it is asked about, or say "stopped" on faith. `abort`
  stops the queue only when that sequence is the one running or about to run, and answers
  `ok` only when the queue then shows the sequence gone or ended.
- Leave a method it could not verify: after editing, the %B nodes are read back from the
  script and compared with what was asked, any error Chromeleon reports that the template
  did not already have is a refusal, and Chromeleon's own check of the method runs before
  anything is saved.

## Commands

All take `request.json` and write `response.json` (also printed). The response always has
`ok`; on failure `error`, `kind` and usually `details`. Exit code 0 when `ok`, 1 when not,
2 for bad usage.

| command | request | answer |
|---|---|---|
| `version` | none | bridge version and bitness; does not load the SDK |
| `info` | none | logged-on user, SDK version, instruments, data vaults |
| `describe` | `method` | every stage, time step and symbol of an instrument method |
| `preflight` | `instrument`, optional `template_method`, `folder`, `watch` | instrument and queue state, the template described |
| `submit` | `instrument`, `folder`, `template_method`, `sequence_name`, `symbols{pct_b,temperature}`, `program[{time_min,pct_b}]`, `temperature_c`, `injection{name,volume,position}`, optional `processing_method`, `mine`, `start` | `sequence_url`, `injection_url`, `method_url`, `applied`, `ready_check`, `started` |
| `status` | `sequence_url`, optional `instrument`, `watch` | `state`: `queued`, `running`, `uploading`, `finished`, `failed`, `cancelled`, `ended` (queue done, injection not: believed on the second look), `not_queued` |
| `export` | `sequence_url`, `out`, optional `channel`, `header` | writes the trace as text: header lines, then `time<TAB>signal` |
| `abort` | `instrument`, `sequence_url` | `stopped`, `removed`; `ok` only when the queue shows it gone or ended |

By hand, to see what Chromeleon offers and what a method contains:

```powershell
cd bridge\ChromeleonBridge\bin\Release
.\ChromeleonBridge.exe info
'{"method": "chrom://MYPC/ChromeleonLocal/Templates/Scout.instmeth"}' | Set-Content req.json
.\ChromeleonBridge.exe describe req.json
```

An item's URL is in its properties in the Chromeleon Console.

## First-run checklist

In this order, with water/organic and no column you care about until step 6. Each step
names the behaviour that could not be verified without an instrument.

| # | do | it shows |
|---|---|---|
| 1 | `ChromeleonBridge.exe version`, then `info` | the exe starts, the SDK loads (bitness, licence), the logon works, your instrument and vault are listed |
| 2 | `describe` on your template | the stage names and symbol paths the bridge will look for; `Symbol.Path` is in the form the settings need |
| 3 | In the app: Setup → through Chromeleon → fill in → **Check the instrument** | all checks pass; the gradient and temperature read from the template match what you see in the method editor |
| 4 | `submit` by hand with `"start": false` (request below) | a sequence appears in the folder with one injection and a method copy. **Open the copy in Chromeleon's method editor**: gradient table, oven temperature and stop time must be what was asked, flow unchanged, and the editor must show no errors |
| 5 | Repeat step 4 with a programme longer, then shorter, than the template's | StopRun moves both ways; nothing is left scheduled after the end |
| 6 | In the app: one run with the column in, short gradient | the ready check passes, the queue starts, the page shows queued → running → trace collected; close and reopen the app mid-run and it still collects the trace. While it runs, call `status` by hand: `queue.items[].sequence_url` must be the same text as the `sequence_url` you sent, or the bridge will not recognise its own run |
| 7 | Start a run and press **Stop this run** | pump programme and acquisition stop, the sequence leaves the queue, other queued sequences (none should exist) are untouched. Then start the next run: the stopped sequence must not run again |
| 8 | Compare the collected `traces/runNN.txt` with Chromeleon's own export of the same channel | same time axis in minutes, same signal |

Request for step 4, adjusted to your names:

```json
{
  "instrument": "UltiMate3000_1",
  "folder": "chrom://MYPC/ChromeleonLocal/GradientLLM",
  "template_method": "chrom://MYPC/ChromeleonLocal/Templates/Scout.instmeth",
  "sequence_name": "bridge-test-01",
  "method_name": "test01",
  "symbols": {"pct_b": "PumpModule.Pump.%B.Value", "temperature": "ColumnOven.Temperature.Nominal"},
  "program": [{"time_min": 0, "pct_b": 5}, {"time_min": 10, "pct_b": 95}, {"time_min": 12, "pct_b": 95}],
  "temperature_c": 35,
  "injection": {"name": "test01", "volume": 5, "position": "RA1"},
  "start": false
}
```

Points most likely to need a code change after the first run, with where to look:

| if | look at |
|---|---|
| a value is written without its unit, or the editor shows an expression error | `MethodEditor.SetNumber` |
| a time step past the old end cannot be inserted | the StopRun ordering in `MethodEditor.Apply` (steps 4 and 6) |
| the method check throws on a method not yet saved | `Commands.Submit`, the `CheckMethod` block (it already degrades to a warning) |
| `status` says `not_queued` straight after a finished run | fine: the injection's own status decides, the queue item is only a hint |
| the sequence cannot be bound to the instrument | `seq.Instrument` / `seq.Server` in `Commands.Submit` |
| `status` or `abort` cannot find a sequence that is plainly in the queue | `Commands.SameUri`: the queue may spell the URL differently from the vault |
| the first node lands in a stage before Run, or the read-back refuses a correct method | `GetOrInsertTimeStep` in `MethodEditor.Apply` step 5: the SDK may look up times across the whole method |
| every start is refused with "other sequences are in the queue" although only old cancelled ones are there | `Commands.Guard`: it assumes cancelled and failed sequences can be restarted |
| a call returns its answer but the app reports a timeout | the process did not exit: `Environment.Exit` at the end of `Program.Main` |
| the %B of a PostRun stage should follow the method | `MethodEditor.Apply` step 7 only sets %B in stages before Run |

## Files

```
ChromeleonBridge/
  ChromeleonBridge.csproj   net48, references the SDK from the Chromeleon bin folder
  app.config                the URI settings the SDK needs for chrom:// URLs
  Program.cs                arguments in, JSON out, exit code; every failure becomes {ok:false}
  Commands.cs               logon, instrument lookup, and the seven commands
  MethodEditor.cs           the only code that edits an instrument method
  Json.cs                   request getters and JSON writing
```
