param([string]$Request, [switch]$ValidateOnly)
$ErrorActionPreference = 'Stop'
$env:PSModulePath = Join-Path $PSHOME 'Modules'
Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public static class AudioHubRename {
    [StructLayout(LayoutKind.Sequential)] public struct Key { public Guid Format; public uint Id; }
    [StructLayout(LayoutKind.Explicit, Size=24)] public struct Value {
        [FieldOffset(0)] public ushort Type;
        [FieldOffset(8)] public IntPtr Text;
    }
    [ComImport, Guid("BCDE0395-E52F-467C-8E3D-C4579291692E")] private class Enumerator { }
    [ComImport, Guid("A95664D2-9614-4F35-A746-DE8DB63617E6"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    private interface IEnum {
        [PreserveSig] int EnumAudioEndpoints(int flow, uint mask, out IntPtr devices);
        [PreserveSig] int GetDefaultAudioEndpoint(int flow, int role, out IDevice device);
        [PreserveSig] int GetDevice([MarshalAs(UnmanagedType.LPWStr)] string id, out IDevice device);
    }
    [ComImport, Guid("D666063F-1587-4E43-81F1-B948E807363F"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    private interface IDevice {
        [PreserveSig] int Activate(ref Guid iid, uint context, IntPtr variant, out IntPtr value);
        [PreserveSig] int OpenPropertyStore(uint access, out IStore store);
        [PreserveSig] int GetId(out IntPtr value);
        [PreserveSig] int GetState(out uint value);
    }
    [ComImport, Guid("886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    private interface IStore {
        [PreserveSig] int GetCount(out uint count);
        [PreserveSig] int GetAt(uint index, out Key key);
        [PreserveSig] int GetValue(ref Key key, out Value value);
        [PreserveSig] int SetValue(ref Key key, ref Value value);
        [PreserveSig] int Commit();
    }
    [DllImport("ole32.dll")] private static extern int PropVariantClear(ref Value value);
    public static string Rename(string id, string name) {
        if (IntPtr.Size != 8) throw new Exception("Richiesto Windows x64.");
        if (String.IsNullOrWhiteSpace(name) || name.Length > 80) throw new Exception("Nome non valido.");
        if (id == null || !id.StartsWith("{0.0.1.") || id.Length > 200) throw new Exception("Richiesto un dispositivo di registrazione.");
        IEnum enumerator = (IEnum)(object)new Enumerator();
        IDevice device = null; IStore store = null;
        Value value = new Value();
        try {
            Marshal.ThrowExceptionForHR(enumerator.GetDevice(id, out device));
            Marshal.ThrowExceptionForHR(device.OpenPropertyStore(2, out store));
            Key key = new Key { Format = new Guid("B3F8FA53-0004-438E-9003-51A46E139BFC"), Id = 6 };
            value.Type = 31;
            value.Text = Marshal.StringToCoTaskMemUni(name.Trim());
            Marshal.ThrowExceptionForHR(store.SetValue(ref key, ref value));
            Marshal.ThrowExceptionForHR(store.Commit());
            Value read;
            Marshal.ThrowExceptionForHR(store.GetValue(ref key, out read));
            try { return Marshal.PtrToStringUni(read.Text); }
            finally { PropVariantClear(ref read); }
        } finally {
            PropVariantClear(ref value);
            if (store != null) Marshal.ReleaseComObject(store);
            if (device != null) Marshal.ReleaseComObject(device);
            Marshal.ReleaseComObject(enumerator);
        }
    }
}
'@
if ($ValidateOnly) { Write-Output 'Rename helper compilation: OK'; exit 0 }
$responsePath = [IO.Path]::ChangeExtension([IO.Path]::GetFullPath($Request), '.result.json')
try {
    $configuration = Get-Content -LiteralPath $Request -Raw -Encoding UTF8 | ConvertFrom-Json
    $actual = [AudioHubRename]::Rename([string]$configuration.deviceId, [string]$configuration.name)
    @{ok=$true;name=$actual} | ConvertTo-Json -Compress | Set-Content -LiteralPath $responsePath -Encoding UTF8
} catch {
    @{ok=$false;error=$_.Exception.Message} | ConvertTo-Json -Compress | Set-Content -LiteralPath $responsePath -Encoding UTF8
    exit 1
}
