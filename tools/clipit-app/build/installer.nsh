; Start ClipIt at login.
; The app's settings toggle (Electron's setLoginItemSettings) reads and writes the same value "ClipIt",
; so the toggle shows what the installer registered. perMachine is false, so HKCU is enough.

!macro customInstall
  ${if} ${isUpdated}
    ; An update keeps the user's choice: only refresh the path of an existing entry,
    ; so a toggle turned off stays off and a moved install does not leave a stale path.
    ReadRegStr $0 HKCU "Software\Microsoft\Windows\CurrentVersion\Run" "ClipIt"
    ${if} $0 != ""
      WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Run" "ClipIt" '"$INSTDIR\${APP_EXECUTABLE_FILENAME}"'
    ${endIf}
  ${else}
    WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Run" "ClipIt" '"$INSTDIR\${APP_EXECUTABLE_FILENAME}"'
    ; Drop a "disabled" left by the Task Manager's startup list.
    DeleteRegValue HKCU "Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run" "ClipIt"
  ${endIf}
!macroend

!macro customUnInstall
  ; An update also runs the old uninstaller; removing the value then would undo the user's choice.
  ${ifNot} ${isUpdated}
    DeleteRegValue HKCU "Software\Microsoft\Windows\CurrentVersion\Run" "ClipIt"
    DeleteRegValue HKCU "Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run" "ClipIt"
  ${endIf}
!macroend
