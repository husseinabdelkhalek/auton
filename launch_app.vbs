Set fso = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")
baseDir = fso.GetParentFolderName(WScript.ScriptFullName)
pyw = baseDir & "\.venv\Scripts\pythonw.exe"
shell.CurrentDirectory = baseDir
shell.Run """" & pyw & """ -m desktop_controller.ui", 0, False
