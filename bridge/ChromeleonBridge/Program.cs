using System;
using System.Collections.Generic;
using System.IO;
using System.Reflection;
using System.Runtime.CompilerServices;
using System.Text;

namespace ChromeleonBridge
{
    /// <summary>
    /// ChromeleonBridge.exe &lt;command&gt; [request.json] [response.json]
    ///
    /// One command per process. The request is a JSON object in a file; the answer is a JSON
    /// object written to the response file (and to standard output), always with "ok".
    /// The exit code is 0 when ok is true and 1 when it is not.
    ///
    ///     version     the bridge itself; does not touch Chromeleon
    ///     info        who is logged on, which instruments exist
    ///     describe    the script of an instrument method, stage by stage
    ///     preflight   is the instrument free, does the template hold what a run needs
    ///     submit      build a one-injection sequence from the template, queue it, start it
    ///     status      where that run is
    ///     export      write the detector trace of the finished run as text
    ///     abort       stop the run, or take it off the queue
    ///
    /// Credentials never travel in the request file. With Chromeleon user management on, set
    /// CHROMELEON_USER, CHROMELEON_PASSWORD and (if the user has more than one) CHROMELEON_ROLE
    /// in the environment of the process that starts the bridge.
    /// </summary>
    internal static class Program
    {
        public static string Version
        {
            get { return Assembly.GetExecutingAssembly().GetName().Version.ToString(3); }
        }

        [STAThread]
        private static int Main(string[] args)
        {
            Console.OutputEncoding = new UTF8Encoding(false);
            string command = args.Length > 0 ? args[0].Trim().ToLowerInvariant() : "";
            string requestPath = args.Length > 1 ? args[1] : null;
            string responsePath = args.Length > 2 ? args[2] : null;
            Dictionary<string, object> result;
            try
            {
                if (command == "" || command == "help" || command == "--help" || command == "-h")
                {
                    Console.Error.WriteLine("usage: ChromeleonBridge <version|info|describe|preflight|submit|status|export|abort> [request.json] [response.json]");
                    return 2;
                }
                if (Array.IndexOf(new[] { "version", "info", "describe", "preflight", "submit", "status", "export", "abort" }, command) < 0)
                {
                    Console.Error.WriteLine("unknown command \"" + command + "\". usage: ChromeleonBridge <version|info|describe|preflight|submit|status|export|abort> [request.json] [response.json]");
                    return 2;
                }
                if (command == "version")
                    result = new Dictionary<string, object> { { "bridge", Version }, { "bitness", IntPtr.Size * 8 } };
                else
                    result = RunWithSdk(command, Req.Load(requestPath));
                if (!result.ContainsKey("ok")) result["ok"] = true;
            }
            catch (BridgeException e)
            {
                result = new Dictionary<string, object> { { "ok", false }, { "kind", "bridge" }, { "error", e.Message } };
                if (e.Details.Count > 0) result["details"] = e.Details;
                foreach (var kv in e.Extra) result[kv.Key] = kv.Value;
            }
            catch (Exception e)
            {
                var root = e;
                while ((root is TargetInvocationException || root is AggregateException) && root.InnerException != null) root = root.InnerException;
                string message = root.Message;
                if (root is FileNotFoundException || root is FileLoadException || root is BadImageFormatException || root is TypeLoadException)
                    message = "Chromeleon's SDK could not be loaded (" + root.Message + "). The bridge must run on a PC with the Chromeleon client "
                              + "installed, built against that installation and with the same bitness (this process is " + (IntPtr.Size * 8) + "-bit).";
                result = new Dictionary<string, object>
                {
                    { "ok", false }, { "kind", root.GetType().Name }, { "error", message }, { "trace", e.ToString() },
                };
            }
            result["command"] = command;
            result["bridge"] = Version;
            string json = Json.Write(result);
            if (!string.IsNullOrEmpty(responsePath)) File.WriteAllText(responsePath, json, new UTF8Encoding(false));
            Console.Out.WriteLine(json);
            Console.Out.Flush();
            int code = Equals(result["ok"], true) ? 0 : 1;
            if (command != "version") Environment.Exit(code);   // the answer is written: do not let an SDK thread keep the process open
            return code;
        }

        /// <summary>Kept out of Main so that a missing SDK assembly fails here, inside the try, with a message.</summary>
        [MethodImpl(MethodImplOptions.NoInlining)]
        private static Dictionary<string, object> RunWithSdk(string command, Req req)
        {
            return Commands.Run(command, req);
        }
    }
}
