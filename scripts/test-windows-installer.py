"""Exercise the actual NSIS controls and swaps against disposable files, without
registering an app, touching shortcuts or starting the installed client.
Run on Windows with Tauri's makensis.exe or NSIS on PATH.
"""
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory


def smoke(root: Path) -> None:
    nsis = shutil.which("makensis") or Path(os.environ["LOCALAPPDATA"], "NSIS", "makensis.exe")

    def compile_nsi(name, source):
        script = root / (name + ".nsi")
        script.write_text(source, encoding="utf-8-sig")
        subprocess.run([str(nsis), "/V1", str(script)], check=True)

    compile_nsi("stub", r'''Unicode true
RequestExecutionLevel user
SilentInstall silent
OutFile stub.exe
Section
 SetErrorLevel 0
SectionEnd
''')
    hooks = (Path(__file__).resolve().parents[1] / "apps/desktop/src-tauri/upgrade.nsh").read_text(encoding="utf8")
    # Simulate confirmation of Cancel without prompting the user.
    hooks = hooks.replace(next(x for x in hooks.splitlines() if 'IDNO poll' in x),'    Sleep 5')
    hooks = hooks.replace('  poll:', r'''  poll:
  ${If} $TestCase == "pause"
    SendMessage $PauseButton ${BM_GETCHECK} 0 0 $R1
    ${If} $R1 = 1
      IntOp $R2 $R2 + 1
      ${If} $R2 = 3
        System::Call 'user32::GetWindowTextW(p $PauseButton,w .r0,i 128)'
        FileOpen $1 "$EXEDIR\caption" w
        FileWriteUTF16LE $1 "$0"
        FileClose $1
        SendMessage $PauseButton 0xF5 0 0
      ${EndIf}
    ${EndIf}
  ${EndIf}''')
    hooks = hooks.replace(next(x for x in hooks.splitlines() if '  Abort "无法替换' in x),'  SetErrorLevel 42\n  Quit')
    hooks = hooks.replace(next(x for x in hooks.splitlines() if '  File "/oname=$PLUGINSDIR' in x),'  Return')
    hooks = hooks.replace('  nsDialogs::Show','''  GetFunctionAddress $8 VerifyPage
  nsDialogs::CreateTimer $8 150
  nsDialogs::Show''')
    (root / 'hooks.nsh').write_text(hooks,encoding='utf-8-sig')
    template = (Path(__file__).resolve().parents[1] / "apps/desktop/src-tauri/installer.nsi").read_text(encoding="utf8")
    success = template[template.index("Function .onInstSuccess"):template.index("Function un.onInit")]
    compile_nsi("test", r'''Unicode true
RequestExecutionLevel user
OutFile test.exe
!include MUI2.nsh
!include FileFunc.nsh
!define PRODUCTNAME "TEST"
!define VERSION "1.6.17"
!define MAINBINARYNAME "testhost"
!define UNINSTKEY "Software\HostingTestDummy"
Var PassiveMode
Var NoShortcutMode
Var ExistingVersion
Var PreviousInstallDir
Var TestCase
Var LaunchArgs
!include "hooks.nsh"
!define MUI_CUSTOMFUNCTION_GUIINIT MoveTest
Page custom ConfirmUpgrade ConfirmUpgradeLeave
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_LANGUAGE "SimpChinese"
Function SkipIfPassive
FunctionEnd
Function RunMainBinary
 FileOpen $1 "$EXEDIR\launch" a
 FileSeek $1 0 END
 FileWrite $1 "run($LaunchArgs)"
 FileClose $1
FunctionEnd
Function VerifyPage
 GetFunctionAddress $8 VerifyPage
 nsDialogs::KillTimer $8
 ${If} $TestCase == "optout"
   SendMessage $LaunchCheckbox 0xF5 0 0
 ${EndIf}
 GetDlgItem $1 $HWNDPARENT 1
 System::Call 'user32::GetWindowTextW(p r1,w .r0,i 128)'
 FileOpen $1 "$EXEDIR\upgrade-label" w
 FileWriteUTF16LE $1 "$0"
 FileClose $1
 System::Call 'user32::PostMessageW(p $HWNDPARENT,i 0x111,i 1,p 0)'
FunctionEnd
Function .onInit
  ${GetParameters} $TestCase
  ${If} $TestCase == "upgrade"
  ${OrIf} $TestCase == "optout"
    StrCpy $ExistingVersion "1.6.16"
    StrCpy $IsUpgrade 1
  ${EndIf}
  ${GetOptions} $TestCase "/P" $0
  ${IfNot} ${Errors}
    StrCpy $PassiveMode 1
  ${EndIf}
  ${GetOptions} $TestCase "/UPDATE" $0
  ${IfNot} ${Errors}
    StrCpy $SavedUpdateMode 1
  ${EndIf}
  StrCpy $INSTDIR "$EXEDIR\$TestCase"
FunctionEnd
Function MoveTest
 System::Call 'user32::SetWindowPos(p $HWNDPARENT,p 0,i -20000,i -20000,i 0,i 0,i 0x15)'
FunctionEnd
Section
  ${If} ${Silent}
    Return
  ${EndIf}
  SetOutPath "$INSTDIR"
  ShowWindow $HWNDPARENT 0
  Call BeginStaging
  File /oname=testhost.exe stub.exe
  File /oname=uninstall.exe stub.exe
  CreateDirectory "$Stage\engine"
  CreateDirectory "$Stage\runtime\python"
  CreateDirectory "$Stage\runtime\vdd"
  File /oname=runtime\vdd\parsec-vdd-0.41.0.0.exe stub.exe
  File /oname=engine\new stub.exe
  File /oname=runtime\python\new stub.exe
  Call Checkpoint
  ${If} $TestCase == "cancel"
    SendMessage $PauseButton 0xF5 0 0
    SendMessage $PauseButton ${BM_GETCHECK} 0 0 $2
    SendMessage $CancelButton 0xF5 0 0
    SendMessage $CancelButton ${BM_GETCHECK} 0 0 $3
    FileOpen $1 "$EXEDIR\buttons" w
    System::Call 'user32::GetWindowLongW(p $PauseButton,i -16)i.r4'
    System::Call 'user32::GetWindowLongW(p $CancelButton,i -16)i.r5'
    FileWrite $1 "$2-$3-$4-$5"
    FileClose $1
    Call Checkpoint
    Quit
  ${EndIf}
  ${If} $TestCase == "pause"
    SendMessage $PauseButton 0xF5 0 0
    Call Checkpoint
  ${EndIf}
  ${If} $TestCase == "lock"
    System::Call 'kernel32::CreateFileW(w "$INSTDIR\uninstall.exe",i 0x80000000,i 0,p 0,i 3,i 0,p 0)p.r8'
  ${EndIf}
  Call CommitStaging
  SetErrorLevel 0
  SetAutoClose true
SectionEnd
''' + success)

    marker = root / "launch"
    for flags, expected in [
        ("/S", ""), ("/S /UPDATE", ""), ("/S /P", ""),
        ("/S /UPDATE /P", "run()"), ("/S /UPDATE /P /R", "run()"),
        ("/S /R /ARGS demo", "run(demo)"),
    ]:
        subprocess.run([str(root / "test.exe"), *flags.split()], timeout=15, check=True)
        assert (marker.read_text() if marker.exists() else "") == expected, flags
        marker.unlink(missing_ok=True)
        print(flags, "OK")

    previous = ["testhost.exe", "uninstall.exe", "engine/old", "runtime/python/old", "runtime/vdd/old"]
    installed = ["testhost.exe", "uninstall.exe", "engine/new", "runtime/python/new", "runtime/vdd/parsec-vdd-0.41.0.0.exe"]
    for mode in ("cancel", "install", "upgrade", "optout", "lock", "pause"):
        destination = root / mode
        destination.mkdir()
        if mode != "install":
            for name in [*previous, "runtime/other", "keep.ini"]:
                if mode == "upgrade" and name == "runtime/vdd/old":
                    continue  # Upgrade from a package without VDD.
                path = destination / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("prior")
        result = subprocess.run([str(root / "test.exe"), mode], timeout=15)
        assert result.returncode == {"cancel": 1, "lock": 42}.get(mode, 0), (mode, result.returncode)
        assert (marker.read_text() if marker.exists() else "") == ("run()" if mode == "upgrade" else ""), mode
        marker.unlink(missing_ok=True)
        if mode == "cancel":
            pause, cancel, *styles = (root / "buttons").read_text().split("-")
            assert pause == cancel == "1"
            # WS_VISIBLE, !WS_DISABLED, BS_PUSHLIKE and BS_AUTOCHECKBOX.
            assert len(styles) == 2 and all(int(s) & 0x1800100F == 0x10001003 for s in styles)
        if mode == "upgrade":
            assert (root / "upgrade-label").read_text(encoding="utf-16le") == "立即升级"
        if mode == "pause":
            assert (root / "caption").read_text(encoding="utf-16le") == "继续"
        if mode in ("cancel", "lock"):
            assert not (destination / installed[-1]).exists()
            assert all((destination / name).read_text() == "prior" for name in previous)
        else:
            expected = (root / "stub.exe").read_bytes()
            assert all((destination / name).read_bytes() == expected for name in installed)
        if mode != "install":
            assert (destination / "keep.ini").read_text() == (destination / "runtime/other").read_text() == "prior"
        assert not list(destination.glob("*.tmp"))
        print(mode, "OK")


if __name__ == "__main__":
    with TemporaryDirectory(prefix="boss-setup-test-") as folder:
        smoke(Path(folder))
