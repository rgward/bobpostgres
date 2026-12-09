@echo off
pwsh -NoLogo -NoProfile -NonInteractive -File "%~dp0fake-az.ps1" %*
