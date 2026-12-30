; Electron 45+ on Windows: sandboxed child processes use a restricted token.
; If the install folder inherits a stray AppContainer package ACE (common under
; %LOCALAPPDATA% installs), Windows denies the sandbox read access to the folder
; and Electron aborts at startup with:
;   "Sandboxed processes cannot read ... its ACL has an entry for an AppContainer
;    package SID but none for ALL APPLICATION PACKAGES"
; Granting ALL APPLICATION PACKAGES read/execute on the install root matches the
; default ACL of Program Files and keeps the sandbox enabled (upstream Electron
; install_dir_access.cc check, Electron 45).
; Kept under scripts/ (not build/): the repository .gitignore ignores build/,
; and build/ is regenerated, so the installer include must live in tracked sources.
!macro customInstall
  nsExec::ExecToLog 'icacls "$INSTDIR" /grant "*S-1-15-2-1:(OI)(CI)(RX)"'
!macroend
