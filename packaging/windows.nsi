; The Windows installer: makensis -DVERSION=1.2.3 packaging/windows.nsi
; It installs for one person, so it needs no administrator.
Unicode true
SetCompressor /SOLID lzma
RequestExecutionLevel user
ManifestDPIAware true

!include FileFunc.nsh
!include MUI2.nsh
!define REGISTRY "Software\Microsoft\Windows\CurrentVersion\Uninstall\Helios"

Name "Helios"
BrandingText "Helios ${VERSION}"
OutFile "..\dist\Helios-${VERSION}-x64-setup.exe"
VIProductVersion "${VERSION}.0"
VIAddVersionKey ProductName "Helios"
VIAddVersionKey ProductVersion "${VERSION}"
VIAddVersionKey FileVersion "${VERSION}"
VIAddVersionKey FileDescription "Helios installer"
VIAddVersionKey LegalCopyright "MIT License"

!define MUI_ICON "..\build\helios\Helios.ico"
!define MUI_UNICON "..\build\helios\Helios.ico"
!define MUI_FINISHPAGE_RUN "$INSTDIR\Helios.exe"
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "English"

; Both sections empty this folder, so nobody gets to choose another one.
!macro FOLDER
  StrCpy $INSTDIR "$LOCALAPPDATA\Programs\Helios"
!macroend

; Windows refuses to write to a program that is running, and the message bus that
; Helios starts there ends a few seconds after it.
!macro CLOSED
  retry:
  StrCpy $1 0
  wait:
  IfFileExists "$INSTDIR\Helios.exe" 0 closed
  ClearErrors
  FileOpen $0 "$INSTDIR\Helios.exe" a
  FileClose $0
  FileOpen $0 "$INSTDIR\gdbus.exe" a
  FileClose $0
  IfErrors 0 closed
  Sleep 1000
  IntOp $1 $1 + 1
  IntCmp $1 6 0 wait
  MessageBox MB_RETRYCANCEL|MB_ICONEXCLAMATION "Helios is still in use. Close it, then try again." /SD IDCANCEL IDRETRY retry
  SetErrorLevel 2
  Abort "Helios is still in use."
  closed:
!macroend

Function .onInit
  !insertmacro FOLDER
FunctionEnd

Function un.onInit
  !insertmacro FOLDER
FunctionEnd

Section
  ; Another program can be called Helios too, and this empties the folder.
  ReadRegStr $0 HKCU "${REGISTRY}" Publisher
  StrCmp $0 "NorviTech" ours
  RMDir "$INSTDIR"  ; if it is empty
  IfFileExists "$INSTDIR\*.*" 0 ours
  MessageBox MB_OK|MB_ICONSTOP "Another program is in $INSTDIR, so Helios cannot be installed there." /SD IDOK
  SetErrorLevel 2
  Abort "Another program is in $INSTDIR."
  ours:
  !insertmacro CLOSED
  WriteRegStr HKCU "${REGISTRY}" Publisher "NorviTech"
  RMDir /r "$INSTDIR"
  SetOutPath "$INSTDIR"
  File /r "..\dist\Helios\*.*"
  WriteUninstaller "$INSTDIR\uninstall.exe"
  CreateShortCut "$SMPROGRAMS\Helios.lnk" "$INSTDIR\Helios.exe"
  WriteRegStr HKCU "${REGISTRY}" DisplayName "Helios"
  WriteRegStr HKCU "${REGISTRY}" DisplayVersion "${VERSION}"
  WriteRegStr HKCU "${REGISTRY}" DisplayIcon "$INSTDIR\Helios.exe"
  WriteRegStr HKCU "${REGISTRY}" URLInfoAbout "https://norvitech.com/helios/"
  WriteRegStr HKCU "${REGISTRY}" InstallLocation "$INSTDIR"
  WriteRegStr HKCU "${REGISTRY}" UninstallString '"$INSTDIR\uninstall.exe"'
  WriteRegStr HKCU "${REGISTRY}" QuietUninstallString '"$INSTDIR\uninstall.exe" /S'
  WriteRegDWORD HKCU "${REGISTRY}" NoModify 1
  WriteRegDWORD HKCU "${REGISTRY}" NoRepair 1
  ${GetSize} "$INSTDIR" "/S=0K" $0 $1 $2
  WriteRegDWORD HKCU "${REGISTRY}" EstimatedSize $0
SectionEnd

; Conversations and settings stay: they are in the person's own folders.
Section Uninstall
  !insertmacro CLOSED
  Delete "$SMPROGRAMS\Helios.lnk"
  RMDir /r "$INSTDIR"
  ; If something is left there, the next installation has to know that it is ours.
  IfFileExists "$INSTDIR\*.*" +2
  DeleteRegKey HKCU "${REGISTRY}"
SectionEnd
