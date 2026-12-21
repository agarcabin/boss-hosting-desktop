; In-place upgrades for double-click as well as /P /UPDATE.
!macro NSIS_HOOK_PREFINISHPAGE
  !define MUI_CUSTOMFUNCTION_GUIINIT CheckInPlaceUpgrade
  Var InteractiveUpgrade
  Function CheckInPlaceUpgrade
    ReadRegStr $ExistingVersion SHCTX "${UNINSTKEY}" "DisplayVersion"
    ${If} $ExistingVersion != ""
    ${AndIf} $PreviousInstallDir != ""
    ${AndIf} $INSTDIR == $PreviousInstallDir
    ${AndIf} ${FileExists} "$INSTDIR\${MAINBINARYNAME}.exe"
      nsis_tauri_utils::SemverCompare "${VERSION}" $ExistingVersion
      Pop $VersionCompareResult
      ${If} $VersionCompareResult = 1
      ${OrIf} $VersionCompareResult = 0
        StrCpy $UpdateMode 1
        ${If} $PassiveMode != 1
          StrCpy $InteractiveUpgrade 1
          StrCpy $PassiveMode 1
        ${EndIf}
      ${EndIf}
    ${EndIf}
  FunctionEnd
!macroend

!macro NSIS_HOOK_PREINSTALL
  ; Restore interactive running-app checks and the finish page.
  ${If} $InteractiveUpgrade = 1
    StrCpy $PassiveMode 0
  ${EndIf}
!macroend
