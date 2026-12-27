// Stand-ins for the few WMI types vBuilder uses. Every query returns one "VelocioComm"
// device, so vBuilder believes its USB driver is installed and does not try to add it.
using System;
using System.Collections; using System.Reflection;
[assembly: AssemblyVersion("4.0.0.0")]
namespace System.Management {
 public class ManagementBaseObject : System.ComponentModel.Component { public object GetPropertyValue(string n){return "VelocioComm";} public object this[string n]{get{return "none";}} }
 public class ManagementObject : ManagementBaseObject {}
 public class ManagementObjectCollection { public ManagementObjectEnumerator GetEnumerator(){return new ManagementObjectEnumerator();}
  public class ManagementObjectEnumerator : IDisposable, IEnumerator { int i=0; public bool MoveNext(){return i++==0;} public ManagementBaseObject Current{get{return new ManagementObject();}} object IEnumerator.Current{get{return Current;}} public void Reset(){} public void Dispose(){} } }
 public class ManagementObjectSearcher : System.ComponentModel.Component { public ManagementObjectSearcher(string q){} public ManagementObjectCollection Get(){return new ManagementObjectCollection();} }
}
