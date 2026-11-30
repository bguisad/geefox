!ifndef BUILD_UNINSTALLER
  ; Hook PAGE_INSTALL_MODE leave so fresh installs default to D:\Program Files\<App>
  ; when D:\ is an accessible fixed local drive, falling back to electron-builder's C: default otherwise.
  !define MUI_PAGE_CUSTOMFUNCTION_LEAVE geefoxInstallModePageLeave

  !macro customHeader
    Var geefoxDefaultDirApplied

    Function geefoxApplyPreferredInstallDir
      Push $0
      Push $1

      ; Respect explicit /D= command-line override.
      !insertmacro GetDParameter $0
      ${If} $0 != ""
        Goto done
      ${EndIf}

      ; Preserve existing installation location on upgrade / reinstall.
      ${If} $installMode == "all"
        ${If} $perMachineInstallationFolder != ""
          Goto done
        ${EndIf}
      ${Else}
        ${If} $perUserInstallationFolder != ""
          Goto done
        ${EndIf}
      ${EndIf}

      ; Use D:\Program Files\<App> only when D:\ is an accessible local fixed drive (DRIVE_FIXED == 3).
      ; Excludes missing D:\ (1), removable USB (2), network drive (4), and CD-ROM (5),
      ; falling back to electron-builder's standard C: location.
      System::Call 'kernel32::GetDriveTypeW(w "D:\")i.r0'
      ${If} $0 == 3
        System::Call 'kernel32::GetFileAttributesW(w "D:\")i.r1'
        ${If} $1 != -1
          StrCpy $INSTDIR "D:\Program Files\${APP_FILENAME}"
        ${EndIf}
      ${EndIf}

      done:
      Pop $1
      Pop $0
    FunctionEnd

    Function geefoxInstallModePageLeave
      StrCpy $geefoxDefaultDirApplied "1"
      Call geefoxApplyPreferredInstallDir
    FunctionEnd

    ; Covers paths that skip PAGE_INSTALL_MODE (e.g. UAC-elevated AllUsers inner process, /allusers, /currentuser).
    Function .onVerifyInstDir
      ${If} $geefoxDefaultDirApplied != "1"
        StrCpy $geefoxDefaultDirApplied "1"
        Call geefoxApplyPreferredInstallDir
        Push $0
        Push $1
        FindWindow $0 "#32770" "" $HWNDPARENT
        GetDlgItem $1 $0 1019
        ${If} $1 != 0
          SendMessage $1 ${WM_SETTEXT} 0 "STR:$INSTDIR"
        ${EndIf}
        Pop $1
        Pop $0
      ${EndIf}
    FunctionEnd
  !macroend

  !macro customInit
    Call geefoxApplyPreferredInstallDir
  !macroend
!endif
