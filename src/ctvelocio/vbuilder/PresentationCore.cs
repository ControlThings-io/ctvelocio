// Stand-in for the one PresentationCore type vBuilder uses: no key is ever pressed.
using System.Reflection;[assembly:AssemblyVersion("4.0.0.0")] namespace System.Windows.Input{public static class Keyboard{public static bool IsKeyDown(Key k){return false;}}}
