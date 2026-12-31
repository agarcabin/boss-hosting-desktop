; The product is current-user x64. Double click is always interactive.
; /P /UPDATE /R remains available to the in-app updater.
Var IsUpgrade
Var LaunchCheckbox
Var LaunchAfterUpgrade
Var ShortcutCheckbox
Var ShortcutAfterUpgrade
Var SavedUpdateMode
Var Stage
Var PauseButton
Var CancelButton
Var WasPaused
Var RollbackFailed
Var SetupMutex

Function DetectUpgrade
  System::Call 'kernel32::CreateMutexW(p 0,i 0,w "Local\BossHostingDesktop.Setup") p.r0 ?e'
  Pop $1
  StrCpy $SetupMutex $0
  ${If} $1 = 183
    MessageBox MB_ICONEXCLAMATION "安装程序已在运行。" /SD IDOK
    Abort
  ${EndIf}
  StrCpy $IsUpgrade 0
  ReadRegStr $ExistingVersion SHCTX "${UNINSTKEY}" "DisplayVersion"
  ${If} $ExistingVersion != ""
  ${AndIf} $PreviousInstallDir != ""
  ${AndIf} $INSTDIR == $PreviousInstallDir
  ${AndIf} ${FileExists} "$INSTDIR\${MAINBINARYNAME}.exe"
    StrCpy $IsUpgrade 1
  ${EndIf}
FunctionEnd

Function SkipForUpgrade
  Call SkipIfPassive
  ${IfThen} $IsUpgrade = 1 ${|} Abort ${|}
FunctionEnd

Function ConfirmUpgrade
  Call SkipIfPassive
  ${IfThen} $IsUpgrade != 1 ${|} Abort ${|}
  nsDialogs::Create 1018
  Pop $0
  ${If} $0 == error
    MessageBox MB_ICONSTOP "无法显示安装确认页，请重新打开安装包。"
    Quit
  ${EndIf}
  GetDlgItem $1 $HWNDPARENT 1
  ${If} $ExistingVersion == "${VERSION}"
    !insertmacro MUI_HEADER_TEXT "修复${PRODUCTNAME}" "将重新安装当前版本。"
    SendMessage $1 ${WM_SETTEXT} 0 "STR:立即修复"
  ${Else}
    !insertmacro MUI_HEADER_TEXT "升级${PRODUCTNAME}" "将直接更新现有安装，无需卸载。"
    SendMessage $1 ${WM_SETTEXT} 0 "STR:立即升级"
  ${EndIf}
  ${NSD_CreateLabel} 4u 10u 290u 16u "当前版本    $ExistingVersion        安装版本    ${VERSION}"
  Pop $0
  ${NSD_CreateLabel} 4u 34u 290u 12u "安装位置"
  Pop $0
  ${NSD_CreateLabel} 4u 48u 290u 38u "$INSTDIR"
  Pop $0
  ${NSD_CreateLabel} 4u 84u 290u 32u "保留本机配置和记录。请先退出托管平台。解包时可以暂停或取消，最后替换文件时请勿关闭安装程序。"
  Pop $0
  ${NSD_CreateCheckbox} 4u 120u 156u 14u "完成后立即启动${PRODUCTNAME}"
  Pop $LaunchCheckbox
  ${NSD_Check} $LaunchCheckbox
  ${NSD_CreateCheckbox} 164u 120u 130u 14u "创建桌面快捷方式"
  Pop $ShortcutCheckbox
  ${If} $NoShortcutMode != 1
    ${NSD_Check} $ShortcutCheckbox
  ${EndIf}
  nsDialogs::Show
FunctionEnd

Function ConfirmUpgradeLeave
  ${NSD_GetState} $LaunchCheckbox $LaunchAfterUpgrade
  ${NSD_GetState} $ShortcutCheckbox $ShortcutAfterUpgrade
FunctionEnd

Function CheckDestination
  ; Never replace a similarly named tree in an unrelated directory.
  ${If} $IsUpgrade != 1
    ${If} ${FileExists} "$INSTDIR\engine"
    ${OrIf} ${FileExists} "$INSTDIR\runtime\python"
    ${OrIf} ${FileExists} "$INSTDIR\uninstall.exe"
    ${OrIf} ${FileExists} "$INSTDIR\${MAINBINARYNAME}.exe"
      MessageBox MB_ICONSTOP "此目录有同名文件，无法确认归属。请重新运行安装包并选择空目录。" /SD IDOK
      Abort
    ${EndIf}
  ${EndIf}
FunctionEnd

Function EnsureRuntime
  ReadRegDWORD $0 HKLM "SOFTWARE\Microsoft\VisualStudio\14.0\VC\Runtimes\x64" "Installed"
  ReadRegDWORD $1 HKLM "SOFTWARE\Microsoft\VisualStudio\14.0\VC\Runtimes\x64" "Minor"
  ${If} $0 = 1
  ${AndIf} $1 >= 38
    Return
  ${EndIf}
  DetailPrint "正在安装 Microsoft Visual C++ 运行库…"
  InitPluginsDir
  File "/oname=$PLUGINSDIR\vc_redist.x64.exe" "${TAURIDIR}\..\..\..\dist\windows-prereqs\vc_redist.x64.exe"
  ClearErrors
  ExecWait '"$PLUGINSDIR\vc_redist.x64.exe" /install /passive /norestart' $0
  IfErrors failed
  ${If} $0 = 3010
    SetRebootFlag true
  ${ElseIf} $0 != 0
    Goto failed
  ${EndIf}
  Return
  failed:
  MessageBox MB_ICONSTOP "Visual C++ 运行库安装失败（$0）。请允许系统安装运行库后重试。" /SD IDOK
  Abort
FunctionEnd

; Native auto-checkboxes styled as buttons. The UI thread remembers clicks
; even when the extraction thread is busy decompressing a large file.
!macro StageButton nativeId newId caption handle original
  ; Use controls owned by NSIS's GUI thread. Give them private IDs so
  ; WM_COMMAND cannot accidentally trigger navigation during extraction.
  GetDlgItem ${handle} $HWNDPARENT ${nativeId}
  System::Call 'user32::GetWindowTextW(p ${handle},w .r0,i 128)'
  StrCpy ${original} $0
  System::Call 'user32::SetWindowLongW(p ${handle},i -12,i ${newId})'
  ; BM_SETSTYLE only changes BS_TYPEMASK. Set BS_PUSHLIKE explicitly.
  System::Call 'user32::GetWindowLongW(p ${handle},i -16)i.r0'
  IntOp $0 $0 | 0x1000
  System::Call 'user32::SetWindowLongW(p ${handle},i -16,i r0)'
  SendMessage ${handle} 0x00F4 3 1
  ShowWindow ${handle} 5
  SendMessage ${handle} ${WM_SETTEXT} 0 "STR:${caption}"
  EnableWindow ${handle} 1
!macroend
Var NextText
Var CancelText
!macro ResetButton id handle caption
  EnableWindow ${handle} 0
  SendMessage ${handle} ${BM_SETCHECK} 0 0
  System::Call 'user32::GetWindowLongW(p ${handle},i -16)i.r0'
  IntOp $0 $0 & 0xFFFFEFFF
  System::Call 'user32::SetWindowLongW(p ${handle},i -16,i r0)'
  SendMessage ${handle} 0x00F4 0 1
  SendMessage ${handle} ${WM_SETTEXT} 0 "STR:${caption}"
  System::Call 'user32::SetWindowLongW(p ${handle},i -12,i ${id})'
!macroend

Function BeginStaging
  ClearErrors
  GetTempFileName $Stage "$INSTDIR"
  IfErrors failed
  Delete "$Stage"
  IfErrors failed
  CreateDirectory "$Stage"
  IfErrors failed
  SetOutPath "$Stage"
  IfErrors failed
  ${IfNot} ${Silent}
  ${AndIf} $PassiveMode != 1
    !insertmacro StageButton 1 1701 "暂停" $PauseButton $NextText
    !insertmacro StageButton 2 1702 "取消" $CancelButton $CancelText
  ${EndIf}
  ClearErrors
  Return
  failed:
  StrCpy $Stage ""
  Abort "无法创建安装临时目录，请检查磁盘空间和目录权限。"
FunctionEnd

Function EndControls
  ${If} $PauseButton != ""
    !insertmacro ResetButton 1 $PauseButton $NextText
    !insertmacro ResetButton 2 $CancelButton $CancelText
    StrCpy $PauseButton ""
  ${EndIf}
FunctionEnd

Function CleanupStage
  Call EndControls
  SetOutPath "$INSTDIR"
  ${If} $Stage != ""
    RMDir /r "$Stage"
    StrCpy $Stage ""
  ${EndIf}
FunctionEnd

Function .onInstFailed
  Call CleanupStage
FunctionEnd

Function Checkpoint
  IfErrors failed
  ${If} $PauseButton == ""
    Return
  ${EndIf}
  poll:
  SendMessage $CancelButton ${BM_GETCHECK} 0 0 $0
  ${If} $0 = 1
    SendMessage $CancelButton ${BM_SETCHECK} 0 0
    MessageBox MB_YESNO|MB_DEFBUTTON2|MB_ICONQUESTION "取消安装？已解包的临时文件将被清理。" IDNO poll
    Call CleanupStage
    SetErrorLevel 1
    Quit
  ${EndIf}
  SendMessage $PauseButton ${BM_GETCHECK} 0 0 $0
  ${If} $0 = 1
    ${If} $WasPaused != 1
      SendMessage $PauseButton ${WM_SETTEXT} 0 "STR:继续"
      StrCpy $WasPaused 1
    ${EndIf}
    Sleep 100
    Goto poll
  ${EndIf}
  ${If} $WasPaused = 1
    SendMessage $PauseButton ${WM_SETTEXT} 0 "STR:暂停"
    StrCpy $WasPaused 0
  ${EndIf}
  ClearErrors
  Return
  failed:
  Call CleanupStage
  Abort "文件解包失败，请确认磁盘空间后重试。"
FunctionEnd

; All renames are within the target volume. Before changing the installed
; files, validate the complete host/engine pair using the host itself.
!macro ReplaceUnit path backup
  ${If} ${FileExists} "$INSTDIR\${path}"
    ClearErrors
    Rename "$INSTDIR\${path}" "$Stage\${backup}"
    IfErrors rollback
  ${EndIf}
  ClearErrors
  Rename "$Stage\${path}" "$INSTDIR\${path}"
  IfErrors rollback
!macroend

!macro RestoreUnit path backup
  ; Missing from stage means we moved that new unit into place.
  ${IfNot} ${FileExists} "$Stage\${path}"
    ClearErrors
    Rename "$INSTDIR\${path}" "$Stage\${path}"
    IfErrors 0 +2
    StrCpy $RollbackFailed 1
  ${EndIf}
  ${If} ${FileExists} "$Stage\${backup}"
    ClearErrors
    Rename "$Stage\${backup}" "$INSTDIR\${path}"
    IfErrors 0 +2
    StrCpy $RollbackFailed 1
  ${EndIf}
!macroend

Function CommitStaging
  IfFileExists "$Stage\runtime\vdd\parsec-vdd-0.41.0.0.exe" +2 0
  Goto invalid
  DetailPrint "正在校验程序与托管内核…"
  ClearErrors
  ExecWait '"$Stage\${MAINBINARYNAME}.exe" --verify-installed-pair' $0
  IfErrors invalid
  StrCmp $0 0 +2
  Goto invalid
  Call Checkpoint
  Call EndControls
  SetOutPath "$INSTDIR"
  DetailPrint "正在替换程序文件，请勿关闭…"
  CreateDirectory "$INSTDIR\runtime"
  IfErrors invalid
  !insertmacro ReplaceUnit "${MAINBINARYNAME}.exe" "old-host"
  !insertmacro ReplaceUnit "engine" "old-engine"
  !insertmacro ReplaceUnit "runtime\python" "old-python"
  !insertmacro ReplaceUnit "runtime\vdd" "old-vdd"
  !insertmacro ReplaceUnit "uninstall.exe" "old-uninstall"
  Call CleanupStage
  Return
  invalid:
  Call CleanupStage
  Abort "安装文件校验或准备失败，原安装未更改。"
  rollback:
  StrCpy $RollbackFailed 0
  !insertmacro RestoreUnit "uninstall.exe" "old-uninstall"
  !insertmacro RestoreUnit "runtime\vdd" "old-vdd"
  !insertmacro RestoreUnit "runtime\python" "old-python"
  !insertmacro RestoreUnit "engine" "old-engine"
  !insertmacro RestoreUnit "${MAINBINARYNAME}.exe" "old-host"
  ${If} $RollbackFailed = 1
    StrCpy $0 $Stage
    StrCpy $Stage ""
    MessageBox MB_ICONSTOP "未能完全还原，请保留备份目录并联系支持：$0" /SD IDOK
    Abort
  ${EndIf}
  Call CleanupStage
  Abort "无法替换程序文件，已还原。请退出托管平台后重试。"
FunctionEnd
