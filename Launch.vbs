Set fso = CreateObject("Scripting.FileSystemObject")
root = fso.GetParentFolderName(WScript.ScriptFullName)
Set shell = CreateObject("WScript.Shell")
shell.CurrentDirectory = root
localAppData = shell.ExpandEnvironmentStrings("%LOCALAPPDATA%")

pythonExe = ""
candidates = Array( _
    root & "\.venv\Scripts\pythonw.exe", _
    localAppData & "\Programs\Python\Python311\pythonw.exe", _
    localAppData & "\Programs\Python\Python312\pythonw.exe" _
)
For Each c In candidates
    If fso.FileExists(c) Then
        pythonExe = """" & c & """"
        Exit For
    End If
Next

If pythonExe = "" Then
    pythonExe = "pythonw"
End If

shell.Run pythonExe & " -m backend.launcher", 0, False
