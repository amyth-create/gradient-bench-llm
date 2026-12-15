# Where the benchmark data comes from

The compounds behind the benchmark's chromatograms are from the compound library of the
**HPLC Simulator** (P. G. Boswell, D. R. Stoll, P. W. Carr et al., *J. Chem. Educ.* 2013,
90, 198-202, https://doi.org/10.1021/ed300117b; source
https://github.com/pgboswell/hplc-simulator, `public/assets/simulator/compounds.js`).
The library is licensed **CC BY-NC-SA 3.0 US**
(https://creativecommons.org/licenses/by-nc-sa/3.0/us/): attribution, non-commercial,
share-alike. Everything in this folder is derived from it and carries the same licence;
keep this notice with it.

What was done to the library data:

- Each compound's measured retention surface, `log10 k = (w + m T) + (v + n T) phi`
  (acetonitrile), was fitted to `log10 k = log_kw + dH (1/T_ref - 1/T) - S phi` over the
  method box. `hplcsim.json` holds the three fitted numbers per compound for 21 compounds
  on Waters Acquity BEH C18 and 22 on Agilent Zorbax SB-C18, a response factor per compound
  drawn once at random (the library has none), and a simulated instrument: 100 x 2.1 mm
  column, 0.5 mL/min, dead time 0.45 min, dwell time 0.2 min, 15 000 plates.
- `items.json` holds ten methods taken from a grid of 22 080 per column, the retention table
  of each, and what is true of each chromatogram (which bands stand as peaks of their own).
- `traces/*.txt` are those ten runs as a detector would export them: the bands, a baseline
  that rises with %B, an injection disturbance at the dead time, and white noise.

`python -m gradient_llm.scripts.build_benchmark --source <hackathon repository>` rebuilds
all three from the fitted sets and their grid tables. The simulation is of real compounds
but it is not a measurement: no file here came off an instrument.

`reference.json` is not derived from the library: it is the benchmark's result on four
Azure OpenAI deployments (1 December 2026, one run each, as deployed), written by hand
from the output of `python -m gradient_llm.scripts.benchmark --json`. It names the data
it was measured on and is ignored when `items.json` is rebuilt to something else, so
measure again after a rebuild.
