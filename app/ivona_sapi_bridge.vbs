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
If action = "serve" Then
  Set fileSystem = CreateObject("Scripting.FileSystemObject")
  inputDirectory = WScript.Arguments(1)
  outputDirectory = WScript.Arguments(2)
  requestPath = WScript.Arguments(3)
  stopPath = WScript.Arguments(4)
  WScript.Echo "IVONA_SERVER_READY"

  Do
    If fileSystem.FileExists(stopPath) Then Exit Do
    If fileSystem.FileExists(requestPath) Then
      Set requestFile = fileSystem.OpenTextFile(requestPath, 1, False, -2)
      request = requestFile.ReadAll()
      requestFile.Close
      fileSystem.DeleteFile requestPath, True
      requestParts = Split(request, "|")
      requestId = requestParts(0)
      sapi.Rate = CInt(requestParts(1))
      inputPath = fileSystem.BuildPath(inputDirectory, requestId & ".txt")
      outputPath = fileSystem.BuildPath(outputDirectory, requestId & ".wav")
      temporaryPath = fileSystem.BuildPath(outputDirectory, requestId & ".tmp.wav")

      Set inputFile = fileSystem.OpenTextFile(inputPath, 1, False, -1)
      If Err.Number <> 0 Then Fail "Cannot open a narration text (" & Hex(Err.Number) & ")."
      text = inputFile.ReadAll()
      inputFile.Close

      Set stream = CreateObject("SAPI.SpFileStream")
      If Err.Number <> 0 Then Fail "Cannot create SAPI.SpFileStream (" & Hex(Err.Number) & ")."
      stream.Format.Type = 22
      stream.Open temporaryPath, 3, False
      If Err.Number <> 0 Then Fail "Cannot open the WAV output stream (" & Hex(Err.Number) & ")."
      Set sapi.AudioOutputStream = stream
      If Err.Number <> 0 Then Fail "Cannot attach the WAV output stream (" & Hex(Err.Number) & ")."
      Err.Clear
      sapi.Speak text, 0
      If Err.Number <> 0 Then Fail "IVONA speech synthesis failed (" & Hex(Err.Number) & ")."
      stream.Close
      If Err.Number <> 0 Then Fail "Cannot finish the WAV output stream (" & Hex(Err.Number) & ")."
      fileSystem.MoveFile temporaryPath, outputPath
      Set doneFile = fileSystem.CreateTextFile(outputPath & ".done", True)
      doneFile.Close
    Else
      WScript.Sleep 50
    End If
  Loop

  WScript.Echo "IVONA_SERVER_STOPPED"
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
