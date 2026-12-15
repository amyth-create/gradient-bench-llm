using System;
using System.Collections.Generic;
using System.Globalization;
using System.Linq;
using System.Text.RegularExpressions;
using Thermo.Chromeleon.Sdk.Interfaces.Data.InstrumentMethodScript;

namespace ChromeleonBridge
{
    /// <summary>
    /// Reads an instrument method script, and rewrites the three things a campaign varies:
    /// the %B timetable, the %B the column is equilibrated at, and the column temperature.
    ///
    /// Everything else in the template stays as the analyst built it: flow, pressure limits,
    /// detector settings, the ready-wait before the injection, the injection itself.
    /// </summary>
    internal static class MethodEditor
    {
        private const double Eps = 1e-6;
        private const double Tick = 0.001;               // min; Chromeleon keeps method times to hundredths of a second
        private const double Close = 0.006;              // what counts as the value that was asked for, read back

        // ── reading ─────────────────────────────────────────────────────────
        public static string PathOf(IStep step)
        {
            try { if (step.Symbol != null) return step.Symbol.Path; }
            catch (Exception) { /* an unresolved symbol */ }
            return null;
        }

        public static string ValueOf(IStep step)
        {
            try
            {
                var p = step.Parameters.FirstOrDefault();
                return p == null || p.Expression == null ? null : p.Expression.ToString(ExpressionFormatOptions.None);
            }
            catch (Exception) { return null; }
        }

        private static bool Same(string a, string b)
        {
            return a != null && b != null && string.Equals(a.Trim(), b.Trim(), StringComparison.OrdinalIgnoreCase);
        }

        private static object Minutes(MethodTime t)
        {
            return t.IsInitial || !t.IsValid ? null : (object)Math.Round(t.Minutes, 4);
        }

        public static List<object> Describe(IScript script)
        {
            var stages = new List<object>();
            foreach (var stage in script.Stages)
            {
                var steps = new List<object>();
                foreach (var ts in stage.TimeSteps)
                    steps.Add(new Dictionary<string, object> { { "time_min", Minutes(ts.Time) }, { "steps", DescribeSteps(ts.Steps) } });
                stages.Add(new Dictionary<string, object>
                {
                    { "name", stage.Name }, { "time_min", Minutes(stage.Time) }, { "duration_min", Minutes(stage.Duration) },
                    { "timetable", stage.IsTimeTableSection }, { "time_steps", steps },
                });
            }
            return stages;
        }

        private static List<object> DescribeSteps(IEnumerable<IStep> steps)
        {
            var list = new List<object>();
            foreach (var s in steps)
            {
                var d = new Dictionary<string, object>
                {
                    { "type", s.StepType.ToString() }, { "path", PathOf(s) ?? s.DisplayName }, { "value", ValueOf(s) },
                };
                if (s.Disabled) d["disabled"] = true;
                if (!string.IsNullOrEmpty(s.Comment)) d["comment"] = s.Comment;
                if (s.Steps != null && s.Steps.Count > 0) d["steps"] = DescribeSteps(s.Steps);
                list.Add(d);
            }
            return list;
        }

        // ── writing ─────────────────────────────────────────────────────────
        public sealed class Node
        {
            public double TimeMin;
            public double PctB;
        }

        public sealed class Plan
        {
            public string PctBPath;            // e.g. PumpModule.Pump.%B.Value
            public string TemperaturePath;     // e.g. ColumnOven.Temperature.Nominal
            public string PumpPrefix;          // steps under this prefix are the pump's timetable; default: PctBPath less two segments
            public List<Node> Nodes = new List<Node>();   // the whole pump programme, first node at 0 min
            public double TemperatureC;
        }

        /// <summary>Apply the plan and return what the script holds afterwards, read back from it.</summary>
        public static Dictionary<string, object> Apply(IScript script, Plan plan)
        {
            if (script.ScriptType != ScriptType.SeparationMethod)
                throw new BridgeException("the template is not a separation (injection) method");
            if (plan.Nodes.Count < 2) throw new BridgeException("the pump programme needs at least two nodes");
            if (Math.Abs(plan.Nodes[0].TimeMin) > Eps) throw new BridgeException("the first node of the pump programme must be at 0 min");
            for (int i = 1; i < plan.Nodes.Count; i++)
                if (plan.Nodes[i].TimeMin < plan.Nodes[i - 1].TimeMin + Tick)
                    throw new BridgeException("the nodes of the pump programme must be in time order and at least 0.001 min apart");
            foreach (var n in plan.Nodes)
                if (n.PctB < -Eps || n.PctB > 100 + Eps) throw new BridgeException("%B must lie between 0 and 100");

            string prefix = plan.PumpPrefix;
            if (string.IsNullOrEmpty(prefix))
            {
                // The pump is everything before the %B segment: PumpModule.Pump.%B.Value and Pump_1.%B both work.
                var parts = plan.PctBPath.Split('.');
                int at = Array.FindIndex(parts, x => x.StartsWith("%B", StringComparison.OrdinalIgnoreCase));
                if (at < 0 && parts.Length >= 3) at = parts.Length - 2;      // a pump that names its channel differently
                if (at < 1) throw new BridgeException("\"" + plan.PctBPath + "\" does not look like a pump %B property (expected e.g. PumpModule.Pump.%B.Value)");
                prefix = string.Join(".", parts.Take(at)) + ".";
            }
            if (!prefix.EndsWith(".")) prefix += ".";

            if (!script.Stages.Contains(SeparationMethodStage.Run)) throw new BridgeException("the template has no Run stage");
            if (!script.Stages.Contains(SeparationMethodStage.StopRun)) throw new BridgeException("the template has no StopRun stage");
            var run = script.Stages[SeparationMethodStage.Run];
            var stop = script.Stages[SeparationMethodStage.StopRun];
            double end = plan.Nodes[plan.Nodes.Count - 1].TimeMin;

            // What Chromeleon already objects to in the template is the template's business, not this edit's.
            var template = new List<string>();
            CollectErrors(script, template);

            // 1. What the pump is told at one time step: the template's own set (flow, %B, %C, %D, curve), in its wording.
            var group = new List<KeyValuePair<string, string>>();
            foreach (var ts in run.TimeSteps)
            {
                if (!ts.Steps.Any(s => Same(PathOf(s), plan.PctBPath))) continue;
                foreach (var s in ts.Steps)
                    if (IsPumpStep(s, prefix)) group.Add(new KeyValuePair<string, string>(PathOf(s), ValueOf(s)));
                break;
            }
            if (group.Count == 0)
                throw new BridgeException("the Run stage of the template sets no \"" + plan.PctBPath + "\". Build the template as a gradient method "
                                          + "(any two-point gradient will do), or correct the %B symbol path in the campaign's instrument settings.");

            // 2. Nothing else may be scheduled after the new end of the run: it would be cut off, or stretch the run.
            var late = new List<string>();
            foreach (var ts in run.TimeSteps)
                if (!ts.Time.IsInitial && ts.Time.Minutes > end + Eps)
                    foreach (var s in ts.Steps)
                        if (!IsPumpStep(s, prefix)) late.Add(string.Format(CultureInfo.InvariantCulture, "{0} at {1:0.###} min", PathOf(s) ?? s.DisplayName, ts.Time.Minutes));
            if (late.Count > 0)
                throw new BridgeException(string.Format(CultureInfo.InvariantCulture,
                    "the template schedules steps after {0:0.###} min, the end of this run. Remove them from the template or allow longer runs.", end), late);

            // 3. Take the old timetable out.
            for (int i = run.TimeSteps.Count - 1; i >= 0; i--)
            {
                var ts = run.TimeSteps[i];
                foreach (var s in ts.Steps.ToList())
                    if (IsPumpStep(s, prefix)) s.Remove();
                if (i > 0 && ts.Steps.Count == 0) run.TimeSteps.RemoveAt(i);
            }

            // 4. A longer run: move the end first, so the new time steps have somewhere to go.
            double oldStop = stop.Time.IsInitial ? 0.0 : stop.Time.Minutes;
            if (end > oldStop + Eps) stop.Time = MethodTime.FromMinutes(end);

            // 5. Put the new timetable in.
            var factory = script.ElementFactory;
            foreach (var n in plan.Nodes)
            {
                var ts = run.TimeSteps.GetOrInsertTimeStep(MethodTime.FromMinutes(n.TimeMin));
                foreach (var g in group)
                {
                    var step = string.IsNullOrEmpty(g.Value) ? factory.CreateStep(g.Key) : factory.CreateStep(g.Key, g.Value);
                    ts.Steps.Add(step);
                    if (Same(g.Key, plan.PctBPath)) SetNumber(step, n.PctB, plan.PctBPath);
                }
            }

            // 6. A shorter run: now that nothing is left beyond it, move the end back.
            if (end < oldStop - Eps) stop.Time = MethodTime.FromMinutes(end);

            // 7. The column is equilibrated at the composition the gradient starts from.
            int before = 0;
            foreach (var stage in script.Stages)
            {
                if (stage.Name == SeparationMethodStage.Run) break;
                foreach (var ts in stage.TimeSteps)
                    foreach (var s in Flatten(ts.Steps))
                        if (Same(PathOf(s), plan.PctBPath)) { SetNumber(s, plan.Nodes[0].PctB, plan.PctBPath); before++; }
            }

            // 8. The column temperature, wherever the template sets it.
            int temps = 0;
            foreach (var stage in script.Stages)
                foreach (var ts in stage.TimeSteps)
                    foreach (var s in Flatten(ts.Steps))
                        if (Same(PathOf(s), plan.TemperaturePath)) { SetNumber(s, plan.TemperatureC, plan.TemperaturePath); temps++; }
            if (temps == 0)
                throw new BridgeException("the template never sets \"" + plan.TemperaturePath + "\". Add the column temperature to the template, "
                                          + "or correct the temperature symbol path in the campaign's instrument settings.");

            // 9. Chromeleon's own verdict on the edited script.
            var errors = new List<string>();
            CollectErrors(script, errors);
            var fresh = errors.Distinct().Except(template).ToList();
            if (fresh.Count > 0) throw new BridgeException("Chromeleon reports errors in the edited method; nothing was queued.", fresh);

            // 10. Read back what is now in the script, and refuse anything that is not what was asked for.
            var readback = new List<object>();
            var got = new List<Node>();
            foreach (var ts in run.TimeSteps)
                foreach (var s in ts.Steps)
                    if (Same(PathOf(s), plan.PctBPath))
                    {
                        double t = ts.Time.IsInitial ? 0.0 : ts.Time.Minutes;
                        double b = s.ValueAsDouble ?? double.NaN;
                        got.Add(new Node { TimeMin = t, PctB = b });
                        readback.Add(new Dictionary<string, object> { { "time_min", Math.Round(t, 4) }, { "pct_b", b } });
                    }
            bool same = got.Count == plan.Nodes.Count;
            for (int i = 0; same && i < got.Count; i++)
                same = Math.Abs(got[i].TimeMin - plan.Nodes[i].TimeMin) < Close && Math.Abs(got[i].PctB - plan.Nodes[i].PctB) < Close;
            if (!same)
                throw new BridgeException("the method read back from Chromeleon is not the method that was asked for; nothing was queued.",
                    got.Select(n => string.Format(CultureInfo.InvariantCulture, "{0:0.###} min {1:0.###} %B", n.TimeMin, n.PctB)));

            return new Dictionary<string, object>
            {
                { "gradient", readback }, { "temperature_c", plan.TemperatureC }, { "stop_min", Minutes(stop.Time) },
                { "pump_steps_per_node", group.Select(g => g.Key).ToList() },
                { "pct_b_steps_before_run", before }, { "temperature_steps", temps },
                { "template_errors", template.Distinct().ToList() },
            };
        }

        private static bool IsPumpStep(IStep s, string prefix)
        {
            if (s.StepType != StepType.PropertyStep) return false;
            var p = PathOf(s);
            return p != null && p.StartsWith(prefix, StringComparison.OrdinalIgnoreCase);
        }

        private static IEnumerable<IStep> Flatten(IEnumerable<IStep> steps)
        {
            foreach (var s in steps)
            {
                yield return s;
                if (s.Steps != null)
                    foreach (var c in Flatten(s.Steps)) yield return c;
            }
        }

        private static void CollectErrors(IScriptElement element, List<string> errors)
        {
            foreach (var e in element.GetErrors())
                errors.Add((e.ScriptElement != null ? e.ScriptElement.DisplayName + ": " : "") + e.ErrorMessage);
            foreach (var child in element.Elements) CollectErrors(child, errors);
        }

        /// <summary>Set a numeric step value and confirm it took. The unit is the one the template already uses.</summary>
        private static void SetNumber(IStep step, double value, string what)
        {
            string old = ValueOf(step) ?? "";
            string last = null;
            try
            {
                step.ValueAsDouble = value;
                if (step.ValueAsDouble.HasValue && Math.Abs(step.ValueAsDouble.Value - value) < Close) return;
            }
            catch (Exception e) { last = e.Message; }

            var expr = step.Parameters.FirstOrDefault() == null ? null : step.Parameters.First().Expression;
            if (expr != null)
            {
                string num = value.ToString("0.0###", CultureInfo.InvariantCulture);
                string unit = Regex.Match(old, @"\[[^\]]*\]\s*$").Value.Trim();
                foreach (var candidate in unit.Length > 0 ? new[] { num + " " + unit, num } : new[] { num })
                {
                    var r = expr.TrySet(candidate, ExpressionParseOptions.None);
                    if (r != null && r.IsValid && step.ValueAsDouble.HasValue && Math.Abs(step.ValueAsDouble.Value - value) < Close) return;
                    if (r != null && !r.IsValid) last = r.ErrorMessage;
                }
            }
            throw new BridgeException(string.Format(CultureInfo.InvariantCulture, "could not set {0} to {1:0.###} (it was \"{2}\"){3}",
                what, value, old, last == null ? "" : ": " + last));
        }
    }
}
