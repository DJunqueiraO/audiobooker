On Error Resume Next

Set sapi = CreateObject("SAPI.SpVoice")
If Err.Number <> 0 Then Fail "Cannot create SAPI.SpVoice (" & Hex(Err.Number) & ")."

Set voices = sapi.GetVoices()
If Err.Number <> 0 Then Fail "Cannot enumerate SAPI voices (" & Hex(Err.Number) & ")."

found = False
For i = 0 To voices.Count - 1
  Set token = voices.Item(i)
  description = token.GetDescription()
  If InStr(1, description, "IVONA", vbTextCompare) > 0 And InStr(1, description, "Ricardo", vbTextCompare) > 0 Then
    Set sapi.Voice = token
    If Err.Number <> 0 Then Fail "Cannot select IVONA Ricardo (" & Hex(Err.Number) & ")."
    found = True
    Exit For
  End If
Next

If Not found Then Fail "IVONA Ricardo is not registered in the selected Wine prefix."

action = WScript.Arguments(0)
If action = "probe" Then
  WScript.Echo "IVONA_READY"
  WScript.Quit 0
End If
If action <> "synthesize" Then Fail "Unknown bridge action."

Set stream = CreateObject("SAPI.SpFileStream")
If Err.Number <> 0 Then Fail "Cannot create SAPI.SpFileStream (" & Hex(Err.Number) & ")."
stream.Format.Type = 22
stream.Open WScript.Arguments(2), 3, False
If Err.Number <> 0 Then Fail "Cannot open the WAV output stream (" & Hex(Err.Number) & ")."

Set sapi.AudioOutputStream = stream
If Err.Number <> 0 Then Fail "Cannot attach the WAV output stream (" & Hex(Err.Number) & ")."
sapi.Rate = CInt(WScript.Arguments(3))

Set fileSystem = CreateObject("Scripting.FileSystemObject")
Set inputFile = fileSystem.OpenTextFile(WScript.Arguments(1), 1, False, -1)
If Err.Number <> 0 Then Fail "Cannot open the UTF-16 narration text (" & Hex(Err.Number) & ")."
text = inputFile.ReadAll()
inputFile.Close

sapi.Speak text, 0
If Err.Number <> 0 Then Fail "IVONA speech synthesis failed (" & Hex(Err.Number) & ")."
stream.Close
If Err.Number <> 0 Then Fail "Cannot finish the WAV output stream (" & Hex(Err.Number) & ")."
WScript.Echo "IVONA_SYNTHESIZED"
WScript.Quit 0

Sub Fail(message)
  WScript.Echo "IVONA_ERROR=" & message
  WScript.Quit 1
End Sub
