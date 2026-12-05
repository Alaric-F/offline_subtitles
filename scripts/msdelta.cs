using System;
using System.ComponentModel;
using System.IO;
using System.Runtime.InteropServices;

public static class OfflineSubtitlesDelta
{
    public static void ReplaceFile(string sourcePath, string targetPath)
    {
        // Windows PowerShell converts a $null string argument to an empty string.
        // Pass the genuine null backup path inside managed code instead.
        File.Replace(sourcePath, targetPath, null);
    }

    private const long RawFileType = 1;
    // The WinSDK default limit is 32 MiB. The application EXEs exceed it.
    private const long IgnoreFileSizeLimit = 0x00020000;

    [StructLayout(LayoutKind.Sequential)]
    private struct DeltaInput
    {
        public IntPtr Start;
        public UIntPtr Size;
        [MarshalAs(UnmanagedType.Bool)]
        public bool Editable;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct DeltaOutput
    {
        public IntPtr Start;
        public UIntPtr Size;
    }

    [DllImport("msdelta.dll", ExactSpelling = true, SetLastError = true)]
    [DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static extern bool CreateDeltaB(
        long fileTypeSet, long setFlags, long resetFlags,
        DeltaInput source, DeltaInput target,
        DeltaInput sourceOptions, DeltaInput targetOptions, DeltaInput globalOptions,
        IntPtr targetFileTime, uint hashAlgorithm, out DeltaOutput delta);

    [DllImport("msdelta.dll", ExactSpelling = true, SetLastError = true)]
    [DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static extern bool ApplyDeltaB(
        long applyFlags, DeltaInput source, DeltaInput delta, out DeltaOutput target);

    [DllImport("msdelta.dll", ExactSpelling = true, SetLastError = true)]
    [DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static extern bool DeltaFree(IntPtr memory);

    private sealed class InputBuffer : IDisposable
    {
        private GCHandle pin;
        public readonly DeltaInput Value;

        public InputBuffer(string path)
        {
            byte[] bytes = File.ReadAllBytes(path);
            pin = GCHandle.Alloc(bytes, GCHandleType.Pinned);
            try
            {
                Value = new DeltaInput
                {
                    Start = bytes.Length == 0 ? IntPtr.Zero : pin.AddrOfPinnedObject(),
                    Size = new UIntPtr((uint)bytes.Length),
                    Editable = false
                };
            }
            catch
            {
                pin.Free();
                throw;
            }
        }

        public void Dispose()
        {
            if (pin.IsAllocated)
                pin.Free();
        }
    }

    private static void CheckOutput(string path)
    {
        if (Environment.OSVersion.Platform != PlatformID.Win32NT)
            throw new PlatformNotSupportedException("Windows msdelta.dll is required.");
        if (File.Exists(path) || Directory.Exists(path))
            throw new IOException("Refusing to overwrite delta output: " + path);
    }

    private static void WriteOutput(DeltaOutput output, string path)
    {
        ulong length = output.Size.ToUInt64();
        if (length > Int32.MaxValue)
            throw new IOException("The delta output exceeds the supported 2 GiB buffer limit.");
        if (length != 0 && output.Start == IntPtr.Zero)
            throw new IOException("Windows returned an invalid delta output buffer.");
        byte[] bytes = new byte[(int)length];
        if (bytes.Length != 0)
            Marshal.Copy(output.Start, bytes, 0, bytes.Length);
        bool created = false;
        try
        {
            using (FileStream stream = new FileStream(path, FileMode.CreateNew, FileAccess.Write, FileShare.None))
            {
                created = true;
                stream.Write(bytes, 0, bytes.Length);
                stream.Flush(true);
            }
        }
        catch
        {
            if (created)
                File.Delete(path);
            throw;
        }
    }

    public static void Create(string sourcePath, string targetPath, string deltaPath)
    {
        CheckOutput(deltaPath);
        using (InputBuffer source = new InputBuffer(sourcePath))
        using (InputBuffer target = new InputBuffer(targetPath))
        {
            DeltaOutput output = new DeltaOutput();
            try
            {
                DeltaInput empty = new DeltaInput();
                if (!CreateDeltaB(RawFileType, IgnoreFileSizeLimit, 0,
                    source.Value, target.Value, empty, empty, empty,
                    IntPtr.Zero, 0, out output))
                    throw new Win32Exception(Marshal.GetLastWin32Error(), "Windows CreateDeltaB failed.");
                WriteOutput(output, deltaPath);
            }
            finally
            {
                if (output.Start != IntPtr.Zero)
                    DeltaFree(output.Start);
            }
        }
    }

    public static void Apply(string sourcePath, string deltaPath, string targetPath)
    {
        CheckOutput(targetPath);
        using (InputBuffer source = new InputBuffer(sourcePath))
        using (InputBuffer delta = new InputBuffer(deltaPath))
        {
            DeltaOutput output = new DeltaOutput();
            try
            {
                if (!ApplyDeltaB(0, source.Value, delta.Value, out output))
                    throw new Win32Exception(Marshal.GetLastWin32Error(), "Windows ApplyDeltaB failed.");
                WriteOutput(output, targetPath);
            }
            finally
            {
                if (output.Start != IntPtr.Zero)
                    DeltaFree(output.Start);
            }
        }
    }
}
