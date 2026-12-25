; Orca Editor setup for Windows x64. Built by scripts/build_windows_setup.py.
; Unpacks the release bundle, then runs its Install-Orca.ps1, which downloads
; and verifies the pinned dependencies. Per-user: never asks for admin rights.
Unicode true
ManifestDPIAware true
SetCompressor /SOLID lzma
RequestExecutionLevel user

!include MUI2.nsh
!include LogicLib.nsh
!include FileFunc.nsh
!include WinVer.nsh
!include x64.nsh

!define UNINSTALL_KEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\OrcaEditor-${INSTALL_DIR}"
!define OWNER_STAMP "Orca Editor / Windows x64 / ${VERSION}"
!define PROJECTS "$PROFILE\Orca Projects"
; Sysnative reaches 64-bit PowerShell from this 32-bit setup program.
!define POWERSHELL "$WINDIR\Sysnative\WindowsPowerShell\v1.0\powershell.exe"

Name "Orca Editor"
OutFile "${OUTFILE}"
InstallDir "$LOCALAPPDATA\OrcaEditor\${INSTALL_DIR}"
BrandingText "Orca Editor ${VERSION}"
ShowInstDetails show
ShowUninstDetails show
VIProductVersion "${VERSION_NUMERIC}"
VIAddVersionKey "ProductName" "Orca Editor"
VIAddVersionKey "FileDescription" "Orca Editor Setup"
VIAddVersionKey "FileVersion" "${VERSION_NUMERIC}"
VIAddVersionKey "ProductVersion" "${VERSION}"
VIAddVersionKey "LegalCopyright" "See the bundled license files"

!define MUI_ICON "${ICON}"
!define MUI_UNICON "${ICON}"
!define MUI_ABORTWARNING
!define MUI_WELCOMEPAGE_TITLE "Install Orca Editor"
!define MUI_WELCOMEPAGE_TEXT "This installs Orca Editor for your Windows account. You do not need admin rights or any other program.$\r$\n$\r$\nSetup downloads the video tools Orca uses, so stay connected to the internet. This can take several minutes.$\r$\n$\r$\nYour projects are kept in the Orca Projects folder in your user folder."
!define MUI_COMPONENTSPAGE_SMALLDESC
!define MUI_FINISHPAGE_NOAUTOCLOSE
!define MUI_FINISHPAGE_TITLE "Orca Editor is ready"
!define MUI_FINISHPAGE_TEXT "You can open Orca Editor from the Start menu at any time."
!define MUI_FINISHPAGE_RUN "$INSTDIR\OrcaEditor.exe"
!define MUI_FINISHPAGE_RUN_TEXT "Open Orca Editor now"
!define MUI_UNCONFIRMPAGE_TEXT_TOP "This removes Orca Editor and the tools it downloaded. Your videos and projects are kept."

!insertmacro MUI_PAGE_WELCOME
!define MUI_PAGE_CUSTOMFUNCTION_LEAVE CheckSpace
!insertmacro MUI_PAGE_COMPONENTS
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "English"

; Save the details list, so a failed setup leaves something to send for help.
Function SaveLog
  Push $0
  Push $1
  Push $2
  Push $3
  Push $4
  Push $5
  FindWindow $0 "#32770" "" $HWNDPARENT
  GetDlgItem $0 $0 1016
  ${If} $0 != 0
    FileOpen $5 "$LOCALAPPDATA\OrcaEditor\setup-log.txt" w
    ${If} $5 != ""
      FileWriteWord $5 0xFEFF
      SendMessage $0 0x1004 0 0 $1 ; LVM_GETITEMCOUNT
      System::Alloc ${NSIS_MAX_STRLEN}
      Pop $3
      StrCpy $2 0
      ${While} $2 < $1
        System::Call "*(i, i, i, i, i, p, i, i, i) p (0, 0, 0, 0, 0, r3, ${NSIS_MAX_STRLEN}) .r4"
        System::Call "user32::SendMessageW(p r0, i 0x1073, p r2, p r4)" ; LVM_GETITEMTEXTW
        System::Free $4
        System::Call "*$3(&w${NSIS_MAX_STRLEN} .r4)"
        FileWriteUTF16LE $5 "$4$\r$\n"
        IntOp $2 $2 + 1
      ${EndWhile}
      System::Free $3
      FileClose $5
    ${EndIf}
  ${EndIf}
  Pop $5
  Pop $4
  Pop $3
  Pop $2
  Pop $1
  Pop $0
FunctionEnd

; The downloads have no overall percentage, so show movement instead of a stuck bar.
!macro ProgressMarquee on
  FindWindow $0 "#32770" "" $HWNDPARENT
  GetDlgItem $0 $0 1004
  System::Call "user32::GetWindowLongW(p r0, i -16) i .r1"
  !if ${on} == 1
    IntOp $1 $1 | 0x8
  !else
    IntOp $1 $1 & 0xFFFFFFF7
  !endif
  System::Call "user32::SetWindowLongW(p r0, i -16, i r1)"
  SendMessage $0 0x40A ${on} 40
!macroend

Function .onInit
  ${IfNot} ${RunningX64}
  ${OrIfNot} ${AtLeastWin10}
    MessageBox MB_ICONSTOP "Orca Editor needs 64-bit Windows 10 or 11." /SD IDOK
    Abort
  ${EndIf}
  System::Call 'kernel32::CreateMutexW(p 0, i 0, w "OrcaEditorSetup") p .r1 ?e'
  Pop $0
  ${If} $0 = 183
    MessageBox MB_ICONEXCLAMATION "Orca Editor Setup is already running." /SD IDOK
    Abort
  ${EndIf}
FunctionEnd

Section "Orca Editor" SEC_APP
  SectionIn RO
  AddSize ${APP_KB}
SectionEnd

Section /o "Text and shape layers" SEC_GRAPHICS
  AddSize ${GRAPHICS_KB}
SectionEnd

Section /o "Desktop shortcut" SEC_DESKTOP
SectionEnd

Function CheckSpace
  ${If} ${FileExists} "$INSTDIR\INSTALL-COMPLETE.json"
    Return
  ${EndIf}
  StrCpy $2 ${REQUIRED_MB}
  ${If} ${SectionIsSelected} ${SEC_GRAPHICS}
    IntOp $2 $2 + ${GRAPHICS_REQUIRED_MB}
  ${EndIf}
  ${GetRoot} "$LOCALAPPDATA" $0
  ${DriveSpace} "$0\" "/D=F /S=M" $1
  ${If} $1 < $2
    MessageBox MB_ICONSTOP "Orca Editor needs $2 MB of free space on drive $0 while it installs. Only $1 MB is free." /SD IDOK
    SetErrorLevel 2
    Abort
  ${EndIf}
FunctionEnd

Section "-Install"
  ${If} ${Silent}
    Call CheckSpace ; Silent setups skip the page that checks this.
  ${EndIf}
  InitPluginsDir
  SetOutPath "$PLUGINSDIR\orca"
  File /r "${BUNDLE}/*"
  SetOutPath "$TEMP"

  StrCpy $2 ""
  ${If} ${SectionIsSelected} ${SEC_GRAPHICS}
    StrCpy $2 " -Graphics"
  ${EndIf}
  !insertmacro ProgressMarquee 1
  DetailPrint "Downloading and installing. This can take several minutes."
  nsExec::ExecToLog '"${POWERSHELL}" -NoLogo -NoProfile -NonInteractive -ExecutionPolicy RemoteSigned -File "$PLUGINSDIR\orca\Install-Orca.ps1" -Yes -ProjectsRoot "${PROJECTS}"$2'
  Pop $3
  !insertmacro ProgressMarquee 0
  ${If} $3 != 0
  ${OrIfNot} ${FileExists} "$INSTDIR\OrcaEditor.exe"
    CreateDirectory "$LOCALAPPDATA\OrcaEditor"
    Call SaveLog
    SetErrorLevel 2
    ; Other programs can use up the drive after CheckSpace has passed.
    ${GetRoot} "$LOCALAPPDATA" $0
    ${DriveSpace} "$0\" "/D=F /S=M" $1
    ${If} $1 < 500
      MessageBox MB_ICONSTOP "Orca Editor could not be installed because drive $0 is almost full ($1 MB free).$\r$\n$\r$\nFree some space, then run Setup again. It continues where it stopped.$\r$\n$\r$\nDetails: $LOCALAPPDATA\OrcaEditor\setup-log.txt" /SD IDOK
      Abort "Setup did not finish: the drive is almost full."
    ${EndIf}
    MessageBox MB_ICONSTOP "Orca Editor could not be installed.$\r$\n$\r$\nCheck your internet connection, then run Setup again. It continues where it stopped.$\r$\n$\r$\nDetails: $LOCALAPPDATA\OrcaEditor\setup-log.txt" /SD IDOK
    Abort "Setup did not finish."
  ${EndIf}

  WriteUninstaller "$INSTDIR\Uninstall.exe"
  SetOutPath "$INSTDIR" ; Becomes the shortcuts' working folder.
  CreateShortcut "$SMPROGRAMS\Orca Editor.lnk" "$INSTDIR\OrcaEditor.exe"
  ${If} ${SectionIsSelected} ${SEC_DESKTOP}
    CreateShortcut "$DESKTOP\Orca Editor.lnk" "$INSTDIR\OrcaEditor.exe"
  ${EndIf}
  WriteRegStr HKCU "${UNINSTALL_KEY}" "DisplayName" "Orca Editor"
  WriteRegStr HKCU "${UNINSTALL_KEY}" "DisplayVersion" "${VERSION}"
  WriteRegStr HKCU "${UNINSTALL_KEY}" "DisplayIcon" "$INSTDIR\OrcaEditor.exe"
  WriteRegStr HKCU "${UNINSTALL_KEY}" "Publisher" "Orca Editor"
  WriteRegStr HKCU "${UNINSTALL_KEY}" "InstallLocation" "$INSTDIR"
  WriteRegStr HKCU "${UNINSTALL_KEY}" "UninstallString" '"$INSTDIR\Uninstall.exe"'
  WriteRegStr HKCU "${UNINSTALL_KEY}" "QuietUninstallString" '"$INSTDIR\Uninstall.exe" /S'
  WriteRegDWORD HKCU "${UNINSTALL_KEY}" "NoModify" 1
  WriteRegDWORD HKCU "${UNINSTALL_KEY}" "NoRepair" 1
  ${GetSize} "$INSTDIR" "/S=0K" $0 $1 $2
  WriteRegDWORD HKCU "${UNINSTALL_KEY}" "EstimatedSize" $0
  DetailPrint "Orca Editor is installed."
SectionEnd

!insertmacro MUI_FUNCTION_DESCRIPTION_BEGIN
  !insertmacro MUI_DESCRIPTION_TEXT ${SEC_APP} "The editor and the video tools it needs."
  !insertmacro MUI_DESCRIPTION_TEXT ${SEC_GRAPHICS} "Optional. Downloads Chromium, which draws text and shape layers in the background. Captions do not need it."
  !insertmacro MUI_DESCRIPTION_TEXT ${SEC_DESKTOP} "Adds an Orca Editor icon to your desktop."
!insertmacro MUI_FUNCTION_DESCRIPTION_END

Section "Uninstall"
  ; Only ever remove a folder that this version's setup marked as its own.
  ClearErrors
  FileOpen $0 "$INSTDIR\INSTALLING.txt" r
  ${If} ${Errors}
    Goto not_ours
  ${EndIf}
  FileRead $0 $1
  FileClose $0
  ${If} $1 != "${OWNER_STAMP}"
    Goto not_ours
  ${EndIf}

  ; Renaming fails while anything inside is running, before a single file is lost.
  SetOutPath "$TEMP"
  retry:
  ClearErrors
  Rename "$INSTDIR" "$INSTDIR-removing"
  ${If} ${Errors}
    MessageBox MB_RETRYCANCEL|MB_ICONEXCLAMATION "Orca Editor is still open. Close it, then choose Retry." /SD IDCANCEL IDRETRY retry
    SetErrorLevel 2
    Abort "Nothing was removed."
  ${EndIf}
  DetailPrint "Removing files. This can take a minute."
  ; rd with a \\?\ path also handles npm paths longer than 260 characters.
  nsExec::ExecToLog '"$WINDIR\Sysnative\cmd.exe" /d /c rd /s /q "\\?\$INSTDIR-removing"'
  Pop $0
  Delete "$SMPROGRAMS\Orca Editor.lnk"
  Delete "$DESKTOP\Orca Editor.lnk"
  DeleteRegKey HKCU "${UNINSTALL_KEY}"
  Delete "$LOCALAPPDATA\OrcaEditor\setup-log.txt"
  RMDir "$LOCALAPPDATA\OrcaEditor" ; Only if empty.
  DetailPrint "Your projects are still in ${PROJECTS}"
  Goto done

  not_ours:
  MessageBox MB_ICONSTOP "This folder is not an Orca Editor ${VERSION} installation, so nothing was removed:$\r$\n$INSTDIR" /SD IDOK
  SetErrorLevel 2
  Abort "Nothing was removed."
  done:
SectionEnd
