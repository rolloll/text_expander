' 콘솔 창 없이 Text Expander를 백그라운드로 실행한다.
' 이 파일 바로가기를 시작프로그램(shell:startup)에 넣으면 부팅 시 자동 실행.
Set sh = CreateObject("WScript.Shell")
sh.CurrentDirectory = CreateObject("Scripting.FileSystemObject").GetParentFolderName(WScript.ScriptFullName)
sh.Run "pythonw app.py", 0, False
