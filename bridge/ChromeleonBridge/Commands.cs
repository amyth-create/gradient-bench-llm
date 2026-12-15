using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Security;
using System.Text;
using System.Threading;
using System.Transactions;
using Thermo.Chromeleon.Sdk.Common;
using Thermo.Chromeleon.Sdk.Interfaces.Data;
using Thermo.Chromeleon.Sdk.Interfaces.Data.InstrumentMethodScript;
using Thermo.Chromeleon.Sdk.Interfaces.Instruments;
using Thermo.Chromeleon.Sdk.Interfaces.Instruments.Common;
using Thermo.Chromeleon.Sdk.Interfaces.Instruments.Queue;
using Thermo.Chromeleon.Sdk.Interfaces.UserManagement;

namespace ChromeleonBridge
{
    internal static class Commands
    {
        private const int ConnectTimeoutSeconds = 120;

        public static Dictionary<string, object> Run(string command, Req req)
        {
            using (new CmSdkScope())
            {
                Logon();
                switch (command)
                {
                    case "info": return Info();
                    case "describe": return Describe(req);
                    case "preflight": return Preflight(req);
                    case "submit": return Submit(req);
                    case "status": return Status(req);
                    case "export": return Export(req);
                    case "abort": return Abort(req);
                    default: throw new BridgeException("unknown command \"" + command + "\"");
                }
            }
        }

        // ── the session ─────────────────────────────────────────────────────
        private static void Logon()
        {
            var logon = CmSdk.Logon;
            if (logon.IsLoggedOn) return;
            string user = Environment.GetEnvironmentVariable("CHROMELEON_USER");
            string password = Environment.GetEnvironmentVariable("CHROMELEON_PASSWORD") ?? "";
            string roleName = Environment.GetEnvironmentVariable("CHROMELEON_ROLE");
            bool noDialog = (Environment.GetEnvironmentVariable("CHROMELEON_NO_DIALOG") ?? "") == "1";

            if (!logon.IsUserModeEnabled)
            {
                logon.DoLogon();                       // user management is off: a default logon, no dialog
            }
            else if (string.IsNullOrWhiteSpace(user))
            {
                if (noDialog)
                    throw new BridgeException("Chromeleon user management is on. Set CHROMELEON_USER, CHROMELEON_PASSWORD and, if the user has "
                                              + "more than one role, CHROMELEON_ROLE for the process that starts the bridge.");
                logon.DoLogon();                       // opens Chromeleon's own logon dialog
            }
            else
            {
                var roles = logon.GetRoles(user).ToList();
                IRole role;
                if (!string.IsNullOrWhiteSpace(roleName))
                {
                    role = roles.FirstOrDefault(r => string.Equals(r.Name, roleName.Trim(), StringComparison.OrdinalIgnoreCase));
                    if (role == null)
                        throw new BridgeException("Chromeleon user \"" + user + "\" has no role \"" + roleName + "\".", roles.Select(r => r.Name));
                }
                else if (roles.Count == 1) role = roles[0];
                else if (roles.Count == 0) throw new BridgeException("Chromeleon knows no roles for user \"" + user + "\". Check CHROMELEON_USER.");
                else throw new BridgeException("Chromeleon user \"" + user + "\" has several roles. Set CHROMELEON_ROLE to one of them.", roles.Select(r => r.Name));

                using (var secure = new SecureString())
                {
                    foreach (char c in password) secure.AppendChar(c);
                    secure.MakeReadOnly();
                    logon.DoSilentLogon(user, secure, role);
                }
            }
            if (!logon.IsLoggedOn) throw new BridgeException("the logon to Chromeleon did not succeed");
        }

        private static bool SameUri(Uri a, Uri b)
        {
            if (a == null || b == null) return false;
            return string.Equals(a.AbsoluteUri.TrimEnd('/'), b.AbsoluteUri.TrimEnd('/'), StringComparison.OrdinalIgnoreCase);
        }

        private static Uri ToUri(string text, string what)
        {
            Uri u;
            if (!Uri.TryCreate(text, UriKind.Absolute, out u))
                throw new BridgeException("\"" + text + "\" is not a Chromeleon URL (" + what + "). It looks like chrom://server/vault/folder/name.ext; "
                                          + "copy it from the item's properties in the Chromeleon Console.");
            return u;
        }

        private static T Item<T>(string url, string what) where T : class, IDataItem
        {
            T item;
            if (!CmSdk.GetItemFactory().TryGetItem(ToUri(url, what), out item) || item == null)
                throw new BridgeException("Chromeleon has no " + what + " at " + url);
            return item;
        }

        /// <summary>Instrument access starts in the background: wait for it, briefly if it has not begun.</summary>
        private static IInstrumentAccess Access()
        {
            var access = CmSdk.GetInstrumentAccess();
            for (int i = 0; i < 300 && access.Status == AccessStatus.Initializing; i++) Thread.Sleep(100);
            for (int i = 0; i < 50 && access.Status == AccessStatus.Uninitialized; i++) Thread.Sleep(100);
            for (int i = 0; i < 300 && access.Status == AccessStatus.Initializing; i++) Thread.Sleep(100);
            if (access.Status == AccessStatus.InitializationFailed)
                throw new BridgeException("Chromeleon's instrument access did not initialise. Is the Chromeleon Instrument Controller service running?");
            return access;
        }

        private static IInstrument FindInstrument(string spec)
        {
            var access = Access();

            IInstrument found;
            Uri uri;
            if (Uri.TryCreate(spec, UriKind.Absolute, out uri) && access.TryFindInstrument(uri, out found) && found != null) return found;

            var matches = access.Instruments
                .Where(x => string.Equals(x.Name, spec, StringComparison.OrdinalIgnoreCase) || string.Equals(x.UniqueName, spec, StringComparison.OrdinalIgnoreCase))
                .ToList();
            var known = access.Instruments.Select(x => x.UniqueName + "  " + x.ApplicationUri.AbsoluteUri).ToList();
            if (matches.Count == 1) return matches[0];
            if (matches.Count > 1) throw new BridgeException("more than one instrument is called \"" + spec + "\". Use its URL instead.", known);
            throw new BridgeException("Chromeleon knows no instrument \"" + spec + "\".", known);
        }

        private static void EnsureConnected(IInstrument inst)
        {
            if (inst.Connection == Progress.Completed) return;
            var task = inst.ConnectAsync();
            if (!task.Wait(TimeSpan.FromSeconds(ConnectTimeoutSeconds)))
                throw new BridgeException("the instrument \"" + inst.Name + "\" did not connect within " + ConnectTimeoutSeconds + " s");
            if (task.Result != Progress.Completed)
                throw new BridgeException("the instrument \"" + inst.Name + "\" could not be connected: " + (string.IsNullOrEmpty(inst.Error) ? task.Result.ToString() : inst.Error));
        }

        private static Dictionary<string, object> InstrumentState(IInstrument inst)
        {
            var d = new Dictionary<string, object>
            {
                { "name", inst.Name }, { "unique_name", inst.UniqueName }, { "url", inst.ApplicationUri.AbsoluteUri },
                { "server", inst.ServerName }, { "connection", inst.Connection.ToString() },
            };
            if (inst.Connection != Progress.Completed) return d;
            d["run_state"] = inst.RunState.ToString();
            d["controlled"] = inst.Controlled;
            d["user_with_control"] = inst.UserWithControl;
            d["user_can_take_control"] = inst.UserCanTakeControl;
            return d;
        }

        /// <summary>No longer running. Not the same as harmless: Chromeleon can start a cancelled or failed sequence again.</summary>
        private static readonly SequenceQueueItemState[] Ended =
        {
            SequenceQueueItemState.Finished, SequenceQueueItemState.Failed, SequenceQueueItemState.Cancelled,
            SequenceQueueItemState.DownloadFailed, SequenceQueueItemState.UploadFailed,
        };

        /// <summary>The sequence is being run, or is the one the queue is about to run.</summary>
        private static bool Active(ISequenceQueueItem it)
        {
            var st = it.RunState;
            return it.IsRunning || st == SequenceQueueItemState.Running || st == SequenceQueueItemState.RunningWakeUp
                   || st == SequenceQueueItemState.RunningSmartStartup || st == SequenceQueueItemState.PendingStartAfterDownload
                   || st == SequenceQueueItemState.WaitingForStart || st == SequenceQueueItemState.Paused;
        }

        private static List<Uri> Uris(IEnumerable<string> texts)
        {
            var list = new List<Uri>();
            foreach (var t in texts)
            {
                Uri u;
                if (Uri.TryCreate(t, UriKind.Absolute, out u)) list.Add(u);
            }
            return list;
        }

        /// <summary>
        /// Everything that must hold for this bridge to start the queue: nobody else has control, nothing is running, and
        /// the queue holds nothing that a start would run except what is ours. Called before anything is created and again
        /// immediately before control is taken, because minutes can pass in between.
        /// </summary>
        private static void Guard(IInstrument inst, Req req, List<Uri> mine, Uri ours)
        {
            var q = inst.QueueControl;
            string holder = inst.UserWithControl;
            if (!string.IsNullOrEmpty(holder) && !string.Equals(holder, CmSdk.Logon.LoggedOnUserName, StringComparison.OrdinalIgnoreCase)
                && !req.Flag("take_control_from_others"))
                throw new BridgeException("\"" + holder + "\" has control of the instrument. Ask them to release control in Chromeleon.");
            if (inst.RunState != InstrumentRunState.Idle && inst.RunState != InstrumentRunState.MonitoringBaseline)
                throw new BridgeException("the instrument is busy (" + inst.RunState + ").");
            if (q.QueueState != SequenceQueueState.Idle)
                throw new BridgeException("the instrument's queue is " + q.QueueState.ToString().ToLowerInvariant() + ".");
            var waiting = new List<string>();
            foreach (var it in q.QueueItems.ToList())
            {
                if (it.RunState == SequenceQueueItemState.Finished) continue;
                if (ours != null && SameUri(it.SequenceUri, ours)) continue;
                if (Ended.Contains(it.RunState) && mine.Any(u => SameUri(it.SequenceUri, u))) continue;   // ours from earlier: removed before the start
                waiting.Add((it.SequenceUri == null ? "?" : it.SequenceUri.AbsoluteUri) + " (" + it.RunState + ")");
            }
            if (waiting.Count > 0)
                throw new BridgeException("other sequences are in the instrument's queue, and starting the queue could run them. "
                                          + "Clear the queue in Chromeleon first.", waiting);
        }

        private static Dictionary<string, object> QueueState(IInstrument inst)
        {
            var q = inst.QueueControl;
            var items = new List<object>();
            foreach (var it in q.QueueItems)
                items.Add(new Dictionary<string, object>
                {
                    { "sequence_url", it.SequenceUri == null ? null : it.SequenceUri.AbsoluteUri }, { "state", it.RunState.ToString() },
                    { "running", it.IsRunning }, { "over", it.RunState == SequenceQueueItemState.Finished },
                    { "ended", Ended.Contains(it.RunState) },
                });
            return new Dictionary<string, object>
            {
                { "state", q.QueueState.ToString() }, { "items", items },
                { "current_injection_url", q.CurrentInjectionUri == null ? null : q.CurrentInjectionUri.AbsoluteUri },
            };
        }

        private static List<object> ReadyItems(IReadyCheckResults results)
        {
            var list = new List<object>();
            if (results == null || results.Items == null) return list;
            foreach (var it in results.Items)
                list.Add(new Dictionary<string, object> { { "level", it.Level.ToString() }, { "message", it.Message }, { "device", it.DeviceName } });
            return list;
        }

        private static List<string> ReadyErrors(IReadyCheckResults results, AuditLevel from)
        {
            var list = new List<string>();
            if (results == null || results.Items == null) return list;
            foreach (var it in results.Items)
                if (it.Level >= from) list.Add((string.IsNullOrEmpty(it.DeviceName) ? "" : it.DeviceName + ": ") + it.Message);
            return list;
        }

        // ── info ────────────────────────────────────────────────────────────
        private static Dictionary<string, object> Info()
        {
            var logon = CmSdk.Logon;
            var res = new Dictionary<string, object>
            {
                { "user", logon.LoggedOnUserName }, { "user_management", logon.IsUserModeEnabled },
                { "chromeleon_bin", CmSdkScope.GetChromeleonBinPath() }, { "bitness", IntPtr.Size * 8 },
                { "sdk", typeof(CmSdk).Assembly.GetName().Version.ToString() },
            };
            var access = Access();
            var instruments = new List<object>();
            foreach (var inst in access.Instruments)
            {
                try { instruments.Add(InstrumentState(inst)); }
                catch (Exception e) { instruments.Add(new Dictionary<string, object> { { "name", inst.Name }, { "error", e.Message } }); }
            }
            res["instruments"] = instruments;

            var vaults = new List<object>();
            try
            {
                foreach (var server in CmSdk.GetItemFactory().DataVaultServers)
                    foreach (var vault in server.DataVaults)
                        vaults.Add(new Dictionary<string, object> { { "name", vault.Name }, { "url", vault.Url.AbsoluteUri }, { "connected", vault.IsConnected } });
            }
            catch (Exception e) { res["vaults_error"] = e.Message; }
            res["vaults"] = vaults;
            return res;
        }

        // ── describe ────────────────────────────────────────────────────────
        private static Dictionary<string, object> DescribeMethod(IInstrumentMethod method)
        {
            return new Dictionary<string, object>
            {
                { "name", method.Name }, { "url", method.Url.AbsoluteUri }, { "instrument", method.Instrument }, { "server", method.Server },
                { "script_type", method.Script.ScriptType.ToString() }, { "stages", MethodEditor.Describe(method.Script) },
            };
        }

        private static Dictionary<string, object> Describe(Req req)
        {
            return new Dictionary<string, object> { { "method", DescribeMethod(Item<IInstrumentMethod>(req.Need("method"), "instrument method")) } };
        }

        // ── preflight ───────────────────────────────────────────────────────
        private static Dictionary<string, object> Preflight(Req req)
        {
            var res = new Dictionary<string, object> { { "user", CmSdk.Logon.LoggedOnUserName } };
            var inst = FindInstrument(req.Need("instrument"));
            EnsureConnected(inst);
            res["instrument"] = InstrumentState(inst);
            res["queue"] = QueueState(inst);
            if (req.Has("template_method"))
                res["method"] = DescribeMethod(Item<IInstrumentMethod>(req.Str("template_method"), "instrument method"));
            if (req.Has("folder")) res["folder"] = ParentInfo(req.Str("folder"));
            if (req.Has("watch"))
            {
                var online = new Dictionary<string, object>();
                foreach (var path in req.Strs("watch"))
                {
                    string value;
                    online[path] = inst.TryGetPropertyValue(path, PropertyValueFormatOption.None, out value) ? value : null;
                }
                res["online"] = online;
            }
            return res;
        }

        private static Dictionary<string, object> ParentInfo(string url)
        {
            IFolder folder;
            IDataVault vault;
            Parent(url, out folder, out vault);
            IDataItem item = (IDataItem)folder ?? vault;
            return new Dictionary<string, object> { { "name", item.Name }, { "url", item.Url.AbsoluteUri }, { "read_only", item.IsReadOnly } };
        }

        private static void Parent(string url, out IFolder folder, out IDataVault vault)
        {
            var factory = CmSdk.GetItemFactory();
            var uri = ToUri(url, "folder");
            vault = null;
            if (factory.TryGetItem(uri, out folder) && folder != null) return;
            folder = null;
            if (factory.TryGetItem(uri, out vault) && vault != null) return;
            throw new BridgeException("Chromeleon has no folder or data vault at " + url);
        }

        // ── submit ──────────────────────────────────────────────────────────
        private static Dictionary<string, object> Submit(Req req)
        {
            var factory = CmSdk.GetItemFactory();
            bool start = req.Flag("start", true);
            var inst = FindInstrument(req.Need("instrument"));
            EnsureConnected(inst);
            var q = inst.QueueControl;

            // The guards come before anything is created. Nothing exists yet, so a refusal here leaves no trace.
            var mine = Uris(req.Strs("mine"));           // sequences this campaign queued earlier
            if (start) Guard(inst, req, mine, null);

            var symbols = req.Obj("symbols");
            var plan = new MethodEditor.Plan
            {
                PctBPath = symbols.Need("pct_b"), TemperaturePath = symbols.Need("temperature"), PumpPrefix = symbols.Str("pump_prefix"),
                TemperatureC = req.NeedNum("temperature_c"),
            };
            foreach (var n in req.Objs("program"))
                plan.Nodes.Add(new MethodEditor.Node { TimeMin = n.NeedNum("time_min"), PctB = n.NeedNum("pct_b") });

            string sequenceName = req.Need("sequence_name");
            string methodName = req.Str("method_name", sequenceName);
            var injection = req.Obj("injection");
            var warnings = new List<string>();
            var res = new Dictionary<string, object>();

            ISequence seq;
            IInstrumentMethod method;
            IInjection inj;
            using (var scope = new TransactionScope(TransactionScopeOption.RequiresNew, TimeSpan.MaxValue))
            {
                IFolder folder;
                IDataVault vault;
                Parent(req.Need("folder"), out folder, out vault);
                seq = folder != null ? factory.CreateSequence(sequenceName, folder) : factory.CreateSequence(sequenceName, vault);
                try { seq.Instrument = inst.Name; seq.Server = inst.ServerName; }
                catch (Exception e) { warnings.Add("the sequence could not be associated with the instrument: " + e.Message); }
                if (req.Has("description")) seq.Description = req.Str("description");

                var template = Item<IInstrumentMethod>(req.Need("template_method"), "instrument method");
                method = template.CopyTo(seq, methodName, CopyOptions.CurrentVersion) as IInstrumentMethod;
                if (method == null) throw new BridgeException("the template could not be copied into the new sequence");
                res["applied"] = MethodEditor.Apply(method.Script, plan);

                string processingName = null;
                if (req.Has("processing_method"))
                {
                    var pm = Item<IProcessingMethod>(req.Str("processing_method"), "processing method");
                    var copy = pm.CopyTo(seq, CopyOptions.CurrentVersion);
                    processingName = copy == null ? pm.Name : copy.Name;
                }

                inj = factory.CreateInjection(injection.Str("name", sequenceName), seq);
                inj.InstrumentMethodName.Value = method.Name;
                if (processingName != null) inj.ProcessingMethodName.Value = processingName;
                if (injection.Has("volume")) inj.InjectionVolume.Value = injection.NeedNum("volume");
                if (injection.Has("position")) inj.Position.Value = injection.Str("position");
                if (injection.Has("comment")) inj.Comment.Value = injection.Str("comment");

                try
                {
                    var check = inst.CheckMethod(method, MethodCheckOption.SemanticCheck);
                    res["method_check"] = ReadyItems(check);
                    var errors = ReadyErrors(check, AuditLevel.Error);
                    if (errors.Count > 0)
                        throw new BridgeException("Chromeleon's check of the edited method found errors. Nothing was created.", errors);
                }
                catch (BridgeException) { throw; }
                catch (Exception e) { warnings.Add("the method could not be checked before queueing (" + e.Message + "); the queue's own ready check still applies"); }

                scope.Complete();
            }

            res["sequence_url"] = seq.Url.AbsoluteUri;
            res["injection_url"] = inj.Url.AbsoluteUri;
            res["method_url"] = method.Url.AbsoluteUri;
            res["warnings"] = warnings;
            res["started"] = false;
            if (!start) return res;

            // Creating and editing took time. Look again, right before control is taken (TakeControl forces it from another user).
            try { Guard(inst, req, mine, null); }
            catch (BridgeException e)
            {
                res["ok"] = false;
                res["kind"] = "busy";
                res["error"] = "The instrument was taken while the sequence was being prepared: " + e.Message + " The sequence was created but is not queued.";
                if (e.Details.Count > 0) res["details"] = e.Details;
                return res;
            }

            try
            {
                inst.TakeControl();
                // Our own cancelled or failed sequences from earlier runs must not be started again by this start.
                for (int i = q.QueueItems.Count - 1; i >= 0; i--)
                {
                    var it = q.QueueItems[i];
                    if (!it.IsRunning && Ended.Contains(it.RunState) && mine.Any(u => SameUri(it.SequenceUri, u)))
                    {
                        try { q.RemoveItem(i); }
                        catch (Exception e) { warnings.Add("an earlier sequence could not be taken off the queue: " + e.Message); }
                    }
                }
                q.AddItem(seq.Url);
                try { Guard(inst, req, new List<Uri>(), seq.Url); }      // nothing but ours (and finished ones) may be in the queue now
                catch (BridgeException e)
                {
                    RemoveFromQueue(q, seq.Url);
                    res["ok"] = false;
                    res["kind"] = "busy";
                    res["error"] = "The queue changed while the sequence was being added: " + e.Message + " The sequence was created but is not queued.";
                    if (e.Details.Count > 0) res["details"] = e.Details;
                    return res;
                }
                var ready = req.Flag("force") ? q.ForceQueueStart() : q.CheckAndStartQueue();
                res["ready_check"] = ReadyItems(ready);
                res["started"] = ready != null && ready.StartedSequenceQueue;
                if (!(bool)res["started"])
                {
                    RemoveFromQueue(q, seq.Url);
                    res["ok"] = false;
                    res["kind"] = "ready_check";
                    res["error"] = "Chromeleon's ready check did not let the queue start (it does not start on a warning either). "
                                   + "The sequence was created but is not queued.";
                    res["details"] = ReadyErrors(ready, AuditLevel.Warning);
                }
            }
            catch (Exception e)
            {
                try { RemoveFromQueue(q, seq.Url); } catch (Exception) { /* best effort */ }
                res["ok"] = false;
                res["kind"] = "queue";
                res["error"] = "The sequence was created but could not be queued and started: " + e.Message;
            }
            if (req.Flag("release_control"))
            {
                try { inst.ReleaseControl(); } catch (Exception e) { warnings.Add("control was not released: " + e.Message); }
            }
            return res;
        }

        private static int RemoveFromQueue(IQueueControl q, Uri sequence)
        {
            int removed = 0;
            for (int i = q.QueueItems.Count - 1; i >= 0; i--)
            {
                var it = q.QueueItems[i];
                if (SameUri(it.SequenceUri, sequence) && !it.IsRunning) { q.RemoveItem(i); removed++; }
            }
            return removed;
        }

        // ── status ──────────────────────────────────────────────────────────
        private static Dictionary<string, object> Status(Req req)
        {
            var res = new Dictionary<string, object>();
            var sequenceUri = ToUri(req.Need("sequence_url"), "sequence");

            // The queue is asked FIRST and the injection LAST. Connecting takes seconds; read the other way round, a run
            // that finishes in between shows a finished queue item beside a stale "running" injection.
            bool queued = false, itemActive = false;
            var itemState = SequenceQueueItemState.Pending;
            if (req.Has("instrument"))
            {
                var inst = FindInstrument(req.Str("instrument"));
                EnsureConnected(inst);
                res["instrument"] = InstrumentState(inst);
                res["queue"] = QueueState(inst);
                var item = inst.QueueControl.QueueItems.ToList().FirstOrDefault(it => SameUri(it.SequenceUri, sequenceUri));
                if (item != null)
                {
                    queued = true;
                    itemState = item.RunState;
                    itemActive = Active(item);
                    res["queue_item_state"] = itemState.ToString();
                }

                var online = new Dictionary<string, object>();
                foreach (var path in req.Strs("watch"))
                {
                    string value;
                    online[path] = inst.TryGetPropertyValue(path, PropertyValueFormatOption.None, out value) ? value : null;
                }
                res["online"] = online;

                try
                {
                    var trail = inst.OnlineAuditTrail;
                    var messages = new List<object>();
                    for (int i = Math.Max(0, trail.Count - 300); i < trail.Count; i++)
                        if (trail[i].Level >= AuditLevel.Warning) messages.Add(Message(trail[i]));
                    res["instrument_messages"] = messages.Skip(Math.Max(0, messages.Count - 12)).ToList();
                }
                catch (Exception) { /* the online audit trail is a convenience */ }
            }

            var seq = Item<ISequence>(req.Need("sequence_url"), "sequence");
            var inj = seq.Injections.FirstOrDefault();
            if (inj == null) throw new BridgeException("the sequence holds no injection");
            var injStatus = inj.Status;
            if (queued && itemState == SequenceQueueItemState.Finished && injStatus != InjectionStatus.Finished)
            {
                try                                       // the queue says done: make sure the injection is read fresh
                {
                    seq.Reload();
                    inj = seq.Injections.FirstOrDefault() ?? inj;
                    injStatus = inj.Status;
                }
                catch (Exception) { /* judged on what was read */ }
            }
            var injection = new Dictionary<string, object>
            {
                { "name", inj.Name }, { "url", inj.Url.AbsoluteUri }, { "status", injStatus.ToString() },
                { "inject_time", inj.InjectTime.HasValue ? (object)inj.InjectTime.Value : null },
            };
            try { injection["channels"] = inj.Signals.Select(s => s.Name).ToList(); }
            catch (Exception) { injection["channels"] = new List<string>(); }
            res["injection"] = injection;

            string state;
            if (queued && itemState == SequenceQueueItemState.Cancelled) state = "cancelled";                 // stopped by a user
            else if (queued && (itemState == SequenceQueueItemState.Failed || itemState == SequenceQueueItemState.DownloadFailed
                                || itemState == SequenceQueueItemState.UploadFailed)) state = "failed";
            else if (queued && itemState == SequenceQueueItemState.Uploading) state = "uploading";
            else if (injStatus == InjectionStatus.Finished) state = "finished";
            else if (queued && itemState == SequenceQueueItemState.Finished) state = "ended";                 // believed on the second look
            else if (injStatus == InjectionStatus.Interrupted && !itemActive) state = "failed";
            else if (injStatus == InjectionStatus.Running || injStatus == InjectionStatus.Preparing || itemActive) state = "running";
            else if (queued) state = "queued";
            else state = "not_queued";
            res["state"] = state;

            if (state == "failed" || state == "cancelled" || state == "finished")
            {
                try
                {
                    var messages = new List<object>();
                    if (inj.AuditTrail != null)
                        foreach (var m in inj.AuditTrail.Messages)
                            if (m.Level >= AuditLevel.Warning) messages.Add(Message(m));
                    res["run_messages"] = messages.Skip(Math.Max(0, messages.Count - 20)).ToList();
                }
                catch (Exception) { /* the injection's audit trail is a convenience */ }
            }
            return res;
        }

        private static Dictionary<string, object> Message(IAuditTrailMessage m)
        {
            return new Dictionary<string, object>
            {
                { "time", m.Time }, { "level", m.Level.ToString() }, { "device", m.Device }, { "message", m.Message },
                { "retention_min", m.RetentionTime.HasValue ? (object)m.RetentionTime.Value : null },
            };
        }

        // ── export ──────────────────────────────────────────────────────────
        private static Dictionary<string, object> Export(Req req)
        {
            var seq = Item<ISequence>(req.Need("sequence_url"), "sequence");
            var inj = seq.Injections.FirstOrDefault();
            if (inj == null) throw new BridgeException("the sequence holds no injection");
            if (inj.Status != InjectionStatus.Finished && !req.Flag("allow_unfinished"))
                throw new BridgeException("the injection is " + inj.Status.ToString().ToLowerInvariant() + ", not finished; there is no complete trace to export");

            var signals = inj.Signals.ToList();
            var names = signals.Select(s => s.Name).ToList();
            if (signals.Count == 0) throw new BridgeException("the injection recorded no signal. Does the template switch acquisition on for a detector channel?");
            string wanted = req.Str("channel") ?? (string.IsNullOrEmpty(seq.DefaultChannel) ? null : seq.DefaultChannel);
            ISignal signal;
            if (wanted != null)
            {
                signal = signals.FirstOrDefault(s => string.Equals(s.Name, wanted, StringComparison.OrdinalIgnoreCase)
                                                     || (s.Metadata != null && string.Equals(s.Metadata.ChannelName, wanted, StringComparison.OrdinalIgnoreCase)));
                if (signal == null)
                {
                    var e = new BridgeException("the injection has no channel \"" + wanted + "\".", names);
                    e.Extra["channels"] = names;
                    throw e;
                }
            }
            else if (signals.Count == 1) signal = signals[0];
            else
            {
                var e = new BridgeException("the injection recorded several channels. Name the one to read in the campaign's instrument settings.", names);
                e.Extra["channels"] = names;
                throw e;
            }

            var meta = signal.Metadata;
            string timeUnit = meta == null || meta.TimeAxis == null ? "min" : (meta.TimeAxis.Unit ?? "min").Trim();
            string signalUnit = meta == null || meta.SignalAxis == null ? "" : (meta.SignalAxis.Unit ?? "").Trim();
            string channelName = meta == null || string.IsNullOrEmpty(meta.ChannelName) ? signal.Name : meta.ChannelName;
            string detector = meta == null ? null : meta.DetectorDevice;
            double scale = 1.0;
            string tu = timeUnit.ToLowerInvariant();
            if (tu == "s" || tu == "sec" || tu == "seconds") { scale = 1.0 / 60.0; timeUnit = "min"; }
            else if (tu == "" || tu == "min" || tu == "minutes") timeUnit = "min";

            string outPath = req.Need("out");
            var inv = CultureInfo.InvariantCulture;
            int count = 0, skipped = 0;
            double first = double.NaN, last = double.NaN, lo = double.PositiveInfinity, hi = double.NegativeInfinity;
            using (var w = new StreamWriter(outPath, false, new UTF8Encoding(false)))
            {
                w.NewLine = "\n";
                w.WriteLine("Chromeleon export (ChromeleonBridge " + Program.Version + ")");
                w.WriteLine("Sequence\t" + seq.Name);
                w.WriteLine("Injection\t" + inj.Name);
                if (inj.InjectTime.HasValue) w.WriteLine("Injected\t" + inj.InjectTime.Value.ToString("o", inv));
                w.WriteLine("Instrument method\t" + inj.InstrumentMethodName.Value);
                w.WriteLine("Channel\t" + channelName);
                if (!string.IsNullOrEmpty(detector)) w.WriteLine("Detector\t" + detector);
                foreach (var line in req.Strs("header"))
                    w.WriteLine(line.Replace("\r", " ").Replace("\n", " "));
                w.WriteLine("Time unit\t" + timeUnit);
                w.WriteLine("Signal unit\t" + signalUnit);
                w.WriteLine();
                w.WriteLine("Time (" + timeUnit + ")\tValue" + (signalUnit.Length > 0 ? " (" + signalUnit + ")" : ""));
                foreach (var p in signal.DataPoints)
                {
                    double x = p.X * scale, y = p.Y;
                    if (double.IsNaN(x) || double.IsInfinity(x) || double.IsNaN(y) || double.IsInfinity(y)) { skipped++; continue; }
                    w.Write(x.ToString("0.000000", inv));
                    w.Write('\t');
                    w.WriteLine(y.ToString("0.000000", inv));
                    if (count == 0) first = x;
                    last = x;
                    if (y < lo) lo = y;
                    if (y > hi) hi = y;
                    count++;
                }
            }
            if (count < 2)
            {
                File.Delete(outPath);
                throw new BridgeException("the channel \"" + signal.Name + "\" holds no data points");
            }
            return new Dictionary<string, object>
            {
                { "out", outPath }, { "channel", signal.Name }, { "channels", names }, { "points", count },
                { "t_start_min", first }, { "t_end_min", last }, { "y_min", lo }, { "y_max", hi },
                { "time_unit", timeUnit }, { "signal_unit", signalUnit }, { "injection_status", inj.Status.ToString() },
                { "skipped_points", skipped },
            };
        }

        // ── abort ───────────────────────────────────────────────────────────
        private static Dictionary<string, object> Abort(Req req)
        {
            var inst = FindInstrument(req.Need("instrument"));
            EnsureConnected(inst);
            var sequence = ToUri(req.Need("sequence_url"), "sequence");
            var q = inst.QueueControl;
            var res = new Dictionary<string, object> { { "stopped", false }, { "removed", 0 } };

            var item = q.QueueItems.ToList().FirstOrDefault(it => SameUri(it.SequenceUri, sequence));
            if (item == null)
            {
                // Not in the queue. That is only "nothing to stop" if its injection is not running either.
                ISequence seq;
                if (CmSdk.GetItemFactory().TryGetItem(sequence, out seq) && seq != null)
                {
                    var inj = seq.Injections.FirstOrDefault();
                    if (inj != null && (inj.Status == InjectionStatus.Running || inj.Status == InjectionStatus.Preparing))
                        throw new BridgeException("the sequence is not in the instrument's queue as this program sees it, but its injection is "
                                                  + inj.Status.ToString().ToLowerInvariant() + ". Nothing was stopped; stop it in Chromeleon.");
                }
                res["note"] = "the sequence was not in the instrument's queue";
                return res;
            }

            if (!Ended.Contains(item.RunState))
            {
                // Stopping it, or taking it off the queue, needs control, and TakeControl would force it from another user.
                string holder = inst.UserWithControl;
                if (!string.IsNullOrEmpty(holder) && !string.Equals(holder, CmSdk.Logon.LoggedOnUserName, StringComparison.OrdinalIgnoreCase)
                    && !req.Flag("take_control_from_others"))
                    throw new BridgeException("\"" + holder + "\" has control of the instrument, so the run was not stopped from here. "
                                              + "Stop it in Chromeleon, or ask them to release control.");
                inst.TakeControl();
                // Only THIS sequence is stopped, and only when it is the one the queue is running or about to run.
                if (Active(item))
                {
                    StopOption option = (req.Str("option", "immediately").ToLowerInvariant() == "after_injection") ? StopOption.AfterInjection : StopOption.Immediately;
                    q.StopQueue(option);
                    res["stopped"] = true;
                    res["option"] = option.ToString();
                    for (int i = 0; i < 100 && q.QueueState != SequenceQueueState.Idle && option == StopOption.Immediately; i++) Thread.Sleep(200);
                }
            }

            string removeProblem = null;
            try { res["removed"] = RemoveFromQueue(q, sequence); }
            catch (Exception e) { removeProblem = e.Message; }
            res["queue"] = QueueState(inst);

            // Believe it only when the queue shows it: the sequence is gone, or it is there and has ended.
            var left = q.QueueItems.ToList().FirstOrDefault(it => SameUri(it.SequenceUri, sequence));
            if (left != null && !Ended.Contains(left.RunState))
                throw new BridgeException("the sequence is still in the instrument's queue (" + left.RunState + ") and could run. "
                                          + "Stop it and remove it in Chromeleon." + (removeProblem == null ? "" : " " + removeProblem));
            if (left != null) res["note"] = "the sequence has ended but could not be taken off the queue" + (removeProblem == null ? "" : ": " + removeProblem);
            return res;
        }
    }
}
