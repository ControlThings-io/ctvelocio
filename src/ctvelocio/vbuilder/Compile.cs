// Runs the compiler inside vBuilder.exe without its user interface:
//   mono Compile.exe vBuilder.exe PROJECT.vio [MODULE:HEX_REPLY ...]
// and leaves PROJECT.vCompiled beside the project. vBuilder.exe is changed only in
// memory. Each problem is printed as "ERROR: text" and gives exit status 1.
using System;
using System.Collections;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Reflection;
using System.Threading;
using System.Windows.Forms;
using Mono.Cecil;
using Mono.Cecil.Cil;

public class Problem : Exception { public Problem(string text) : base(text) {} }

// Methods that the patched vBuilder calls in place of its own choices.
public static class Hooks {
    public static readonly List<string> Problems = new List<string>();

    // A message box would wait for ever. vBuilder shows one only when it gives up or
    // warns that the firmware cannot run the program, so treat each as a failure.
    public static DialogResult Show(string text) { Problems.Add(text); return DialogResult.Cancel; }
    public static DialogResult Show(string text, string title) { return Show(text); }
    public static DialogResult Show(string text, string title, MessageBoxButtons b) { return Show(text); }
    public static DialogResult Show(string text, string title, MessageBoxButtons b, MessageBoxIcon i) { return Show(text); }
    public static DialogResult Show(string text, string title, MessageBoxButtons b, MessageBoxIcon i, MessageBoxDefaultButton d) { return Show(text); }
    public static DialogResult Show(IWin32Window w, string text, string title, MessageBoxButtons b) { return Show(text); }
    public static DialogResult Show(IWin32Window w, string text, string title, MessageBoxButtons b, MessageBoxIcon i) { return Show(text); }

    // vBuilder silently ignores errors while loading files, leaving a partial project.
    public static void Swallowed(object error) {
        Problems.Add("Could not load the project: " + ((Exception)error).Message);
    }

    // .NET 4.0's List.Sort. The order it gives equal items decides where vBuilder
    // places I/O tags, and Mono's own sort orders them differently.
    public static void Sort<T>(List<T> list, Comparison<T> compare) {
        var items = list.ToArray();
        if (items.Length > 1) QuickSort(items, 0, items.Length - 1, compare);
        list.Clear();
        list.AddRange(items);
    }
    static void Swap<T>(T[] k, int a, int b) { var t = k[a]; k[a] = k[b]; k[b] = t; }
    static void SwapIfGreater<T>(T[] k, Comparison<T> c, int a, int b) {
        if (a != b && c(k[a], k[b]) > 0) Swap(k, a, b);
    }
    static void QuickSort<T>(T[] k, int left, int right, Comparison<T> c) {
        do {
            int i = left, j = right, middle = i + ((j - i) >> 1);
            SwapIfGreater(k, c, i, middle);
            SwapIfGreater(k, c, i, j);
            SwapIfGreater(k, c, middle, j);
            T pivot = k[middle];
            do {
                while (c(k[i], pivot) < 0) i++;
                while (c(pivot, k[j]) < 0) j--;
                if (i > j) break;
                if (i < j) Swap(k, i, j);
                i++; j--;
            } while (i <= j);
            if (j - left <= right - i) { if (left < j) QuickSort(k, left, j, c); left = i; }
            else { if (i < right) QuickSort(k, i, right, c); right = j; }
        } while (left < right);
    }
}

static class Program {
    const BindingFlags All = BindingFlags.Instance | BindingFlags.Static | BindingFlags.Public | BindingFlags.NonPublic;
    static Assembly vbuilder;

    static Type Kind(string name) { return vbuilder.GetType("Velocio." + name, true); }
    static object Get(object o, string name) {
        var field = o.GetType().GetField(name, All);
        return field != null ? field.GetValue(o) : o.GetType().GetProperty(name, All).GetValue(o, null);
    }
    static void Set(object o, string name, object value) { o.GetType().GetField(name, All).SetValue(o, value); }
    static object Call(Type type, object o, string name, params object[] args) {
        return type.GetMethod(name, All).Invoke(o, args);
    }

    static byte[] Patch(string path) {
        var resolver = new DefaultAssemblyResolver();
        resolver.AddSearchDirectory(AppDomain.CurrentDomain.BaseDirectory);
        resolver.AddSearchDirectory(Path.GetDirectoryName(typeof(object).Assembly.Location));
        var module = ModuleDefinition.ReadModule(path, new ReaderParameters { AssemblyResolver = resolver });
        int separators = 0, sorts = 0, handlers = 0;
        var sort = module.ImportReference(typeof(Hooks).GetMethod("Sort"));
        var swallowed = module.ImportReference(typeof(Hooks).GetMethod("Swallowed"));
        foreach (var type in module.GetTypes())
        foreach (var method in type.Methods.Where(m => m.HasBody)) {
            if (type.FullName == "Velocio.Open" && method.Name == "openVioFile")
                foreach (var handler in method.Body.ExceptionHandlers)
                    if (handler.HandlerType == ExceptionHandlerType.Catch && handler.HandlerStart.OpCode == OpCodes.Pop) {
                        handler.HandlerStart.OpCode = OpCodes.Call;
                        handler.HandlerStart.Operand = swallowed;
                        handlers++;
                    }
            foreach (var i in method.Body.Instructions) {
                if (i.OpCode == OpCodes.Ldstr && (string)i.Operand == "\\") { i.Operand = "/"; separators++; }
                var target = i.Operand as MethodReference;
                if (target == null) continue;
                var owner = target.DeclaringType.FullName;
                if (owner == "System.Windows.Forms.MessageBox" && target.Name == "Show") {
                    var hook = typeof(Hooks).GetMethods().FirstOrDefault(m => m.Name == "Show" &&
                        m.GetParameters().Select(p => p.ParameterType.FullName)
                         .SequenceEqual(target.Parameters.Select(p => p.ParameterType.FullName)));
                    if (hook == null) throw new Problem("Unsupported vBuilder.exe: unknown " + target.FullName);
                    i.Operand = module.ImportReference(hook);
                } else if (owner == "System.IO.Ports.SerialPort" && target.Name == "Open") {
                    i.OpCode = OpCodes.Pop;  // Never touch a serial port.
                    i.Operand = null;
                } else if (target.Name == "Sort" && target.DeclaringType is GenericInstanceType &&
                           target.Parameters.Count == 1 && target.Parameters[0].ParameterType.Name == "Comparison`1") {
                    var hook = new GenericInstanceMethod(sort);
                    hook.GenericArguments.Add(((GenericInstanceType)target.DeclaringType).GenericArguments[0]);
                    i.OpCode = OpCodes.Call;
                    i.Operand = hook;
                    sorts++;
                }
            }
        }
        if (separators == 0 || sorts != 1 || handlers == 0)
            throw new Problem("Unsupported vBuilder.exe build. Version 1.9.0.0 is supported.");
        var output = new MemoryStream();
        module.Write(output);
        return output.ToArray();
    }

    static byte[] FromHex(string text) {
        return Enumerable.Range(0, text.Length / 2).Select(i => Convert.ToByte(text.Substring(i * 2, 2), 16)).ToArray();
    }

    // vBuilder's checks before programming (processReadModuleDefinition).
    static void ApplyHardware(object form, IEnumerable<string> scan) {
        var leaves = (ArrayList)Get(form, "alLeafs");
        var replies = scan.Select(s => s.Split(':')).ToDictionary(p => int.Parse(p[0]), p => FromHex(p[1]));
        bool old = false;
        for (int n = 0; n < leaves.Count; n++) {
            var button = Get(leaves[n], "ioButton");
            if (button == null) continue;
            if (!replies.ContainsKey(n)) throw new Problem("Module " + n + " was not read from the PLC");
            var reply = replies[n];
            Func<int, object> word = i => (ushort)(reply[i] * 256 + reply[i + 1]);
            var found = Call(button.GetType(), null, "ReadModuleDefinitionFromDetails",
                word(11), word(13), word(15), word(17), n == 0, word(19), word(21), word(23), word(25), button);
            string wanted = ((string)Get(button, "TitleForDisplay") ?? "").Trim();
            string actual = ((string)Get(found, "TitleForDisplay") ?? "").Trim();
            if (wanted != actual)
                throw new Problem("Module " + n + ": the project is for " + wanted + " but the PLC is " +
                    (actual == "" ? "unknown" : actual.Replace("\n", " ")));
            var version = (ushort)Get(found, "SWver");
            if (version < 35) throw new Problem("Module " + n + ": firmware is too old for vBuilder. Version 2.03 or later is needed.");
            if (version < 50 && UsesExtraSteppers(form, button, leaves[n], n))
                throw new Problem("Module " + n + ": using multiple motors needs firmware 3.02 or later.");
            if (version < 55) old = true;
            Set(button, "SWver", version);
        }
        Set(form, "bBefore0x37", old);
    }

    static bool UsesExtraSteppers(object form, object button, object leaf, int number) {
        if (number != 0 && !(bool)Get(leaf, "embedSub")) return false;
        var sub = ((IDictionary)Get(form, "dictESubs"))[Get(button, "sESub")];
        if (sub == null) return false;
        var linked = ((ArrayList)Get(((ArrayList)Get(sub, "alSWTKs"))[0], "alLinkedSubs"))[0];
        var tags = (IDictionary)Get(Get(Get(linked, "myF2"), "dictTagsSoftwareLocal"), "dict");
        return tags.Values.Cast<object>().Any(tag => (int)Get(tag, "iPin") != -1 &&
            new[] { "stepperOut2", "stepperOut3" }.Contains(Get(tag, "myMotorControlPinType").ToString()));
    }

    static void StopOnProblems() {
        if (Hooks.Problems.Count > 0) throw new Problem(string.Join("\n", Hooks.Problems));
    }

    static void Compile(string[] args) {
        vbuilder = Assembly.Load(Patch(args[0]));
        var project = new FileInfo(args[1]);
        var type = Kind("Form1");
        var form = Activator.CreateInstance(type, new object[] { "" });
        Hooks.Problems.Clear();  // Complaints about vBuilder's own settings do not matter.
        Set(form, "sProjectDirectory", project.DirectoryName);
        Call(Kind("Open"), null, "openVioFile", project, form);
        StopOnProblems();
        if (Get(form, "ladderProject") == null) throw new Problem("The main program file is missing or unreadable");
        foreach (var warning in (ArrayList)Get(form, "alWarnings"))
            if (Get(warning, "myType").ToString() == "error") Hooks.Problems.Add((string)Get(warning, "sError"));
        StopOnProblems();
        if (args.Length > 2) ApplyHardware(form, args.Skip(2));
        Call(type, form, "updateRuntimePlayStopDropDowns");
        Set(form, "sProjectDirectory", project.DirectoryName);
        Set(form, "sProjectName", project.Name);
        Set(form, "bProgramToPLC", false);
        Call(type, form, "programPressed");
        StopOnProblems();
    }

    [STAThread]
    static void Main(string[] args) {
        Thread.CurrentThread.CurrentCulture = CultureInfo.GetCultureInfo("en-US");
        int status = 1;
        try { Compile(args); status = 0; }
        catch (Exception error) {
            while (error is TargetInvocationException && error.InnerException != null) error = error.InnerException;
            var text = error is Problem ? error.Message : "vBuilder failed: " + error.GetType().Name + ": " + error.Message;
            foreach (var problem in Hooks.Problems) if (!text.Contains(problem)) text = problem + "\n" + text;
            foreach (var line in text.Split('\n')) Console.WriteLine("ERROR: " + line);
            if (!(error is Problem)) Console.WriteLine(error);
        }
        Console.Out.Flush();
        Environment.Exit(status);  // vBuilder leaves timers and threads behind.
    }
}
