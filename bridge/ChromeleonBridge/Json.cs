using System;
using System.Collections;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Text;
using System.Web.Script.Serialization;

namespace ChromeleonBridge
{
    /// <summary>An error the caller can act on. The message is shown to the analyst as it is.</summary>
    internal sealed class BridgeException : Exception
    {
        public readonly List<string> Details = new List<string>();
        public readonly Dictionary<string, object> Extra = new Dictionary<string, object>();
        public BridgeException(string message) : base(message) { }
        public BridgeException(string message, IEnumerable<string> details) : base(message)
        {
            if (details != null) Details.AddRange(details);
        }
    }

    /// <summary>The request file: one JSON object, read with typed getters that say which field is wrong.</summary>
    internal sealed class Req
    {
        private readonly Dictionary<string, object> _d;
        public Req(Dictionary<string, object> d) { _d = d ?? new Dictionary<string, object>(); }

        public static Req Load(string path)
        {
            if (string.IsNullOrEmpty(path) || path == "-") return new Req(null);
            var text = File.ReadAllText(path, Encoding.UTF8);
            var o = new JavaScriptSerializer { MaxJsonLength = int.MaxValue }.DeserializeObject(text) as Dictionary<string, object>;
            if (o == null) throw new BridgeException("the request file must hold one JSON object");
            return new Req(o);
        }

        public bool Has(string k) { object v; return _d.TryGetValue(k, out v) && v != null && !(v is string s && s.Trim().Length == 0); }

        public string Str(string k, string fallback = null)
        {
            object v;
            if (!_d.TryGetValue(k, out v) || v == null) return fallback;
            var s = Convert.ToString(v, CultureInfo.InvariantCulture).Trim();
            return s.Length == 0 ? fallback : s;
        }

        public string Need(string k)
        {
            var s = Str(k);
            if (s == null) throw new BridgeException("the request is missing \"" + k + "\"");
            return s;
        }

        public double Num(string k, double fallback)
        {
            object v;
            if (!_d.TryGetValue(k, out v) || v == null) return fallback;
            return ToDouble(v, k);
        }

        public double NeedNum(string k)
        {
            object v;
            if (!_d.TryGetValue(k, out v) || v == null) throw new BridgeException("the request is missing \"" + k + "\"");
            return ToDouble(v, k);
        }

        public bool Flag(string k, bool fallback = false)
        {
            object v;
            if (!_d.TryGetValue(k, out v) || v == null) return fallback;
            if (v is bool) return (bool)v;
            var s = Convert.ToString(v, CultureInfo.InvariantCulture).Trim().ToLowerInvariant();
            return s == "1" || s == "true" || s == "yes";
        }

        public Req Obj(string k)
        {
            object v;
            _d.TryGetValue(k, out v);
            return new Req(v as Dictionary<string, object>);
        }

        public List<Req> Objs(string k)
        {
            var list = new List<Req>();
            object v;
            if (_d.TryGetValue(k, out v) && v is IEnumerable && !(v is string))
                foreach (var item in (IEnumerable)v) list.Add(new Req(item as Dictionary<string, object>));
            return list;
        }

        public List<string> Strs(string k)
        {
            var list = new List<string>();
            object v;
            if (_d.TryGetValue(k, out v) && v is IEnumerable && !(v is string))
                foreach (var item in (IEnumerable)v)
                    if (item != null) list.Add(Convert.ToString(item, CultureInfo.InvariantCulture));
            return list;
        }

        public static double ToDouble(object v, string what)
        {
            try
            {
                var d = v is string ? double.Parse((string)v, CultureInfo.InvariantCulture) : Convert.ToDouble(v, CultureInfo.InvariantCulture);
                if (double.IsNaN(d) || double.IsInfinity(d)) throw new FormatException();
                return d;
            }
            catch (Exception)
            {
                throw new BridgeException("\"" + what + "\" must be a number, got " + Convert.ToString(v, CultureInfo.InvariantCulture));
            }
        }
    }

    internal static class Json
    {
        public static string Write(object o)
        {
            return new JavaScriptSerializer { MaxJsonLength = int.MaxValue }.Serialize(Clean(o));
        }

        /// <summary>JSON has no NaN or Infinity; a time before the clock runs is written as null.</summary>
        private static object Clean(object o)
        {
            if (o is double)
            {
                var d = (double)o;
                return double.IsNaN(d) || double.IsInfinity(d) ? null : o;
            }
            var dict = o as IDictionary<string, object>;
            if (dict != null)
            {
                var r = new Dictionary<string, object>();
                foreach (var kv in dict) r[kv.Key] = Clean(kv.Value);
                return r;
            }
            if (o is string || o == null) return o;
            var seq = o as IEnumerable;
            if (seq != null)
            {
                var r = new List<object>();
                foreach (var x in seq) r.Add(Clean(x));
                return r;
            }
            if (o is Enum) return o.ToString();
            if (o is Uri) return ((Uri)o).AbsoluteUri;
            if (o is DateTimeOffset) return ((DateTimeOffset)o).ToString("o", CultureInfo.InvariantCulture);
            return o;
        }
    }
}
