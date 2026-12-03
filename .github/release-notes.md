**Tissue box cover lids have been removed.** Tissue box covers are back to simple, clean open-bottom covers without internal catches or extra rim depth. The web version has this update too: <https://rickusinggithub.github.io/vaseinator/>.

### Download & run (Windows)
1. Download **Vaseinator.exe** below and run it. It is one file: nothing to unzip or install. SHA256SUMS.txt holds its checksum.
2. The app isn't code-signed, so Windows SmartScreen may say "Windows protected your PC". Click **More info → Run anyway**.

No Python needed. To run from source on any OS, see the README. Or just use it in your browser: <https://rickusinggithub.github.io/vaseinator/>.

### Changed in 1.18.0
- **Removed tissue box cover lids:** Removed lid generation, **Save a lid for it…** / **Save the lid for printing…** actions, and the **Lid grip** / **Lid open in the middle** settings from both the Windows app and the web version.
- **Cleaner tissue box covers:** Removed the internal rim catches and extra lid depth/side room from tissue box cover geometry. Covers now sit directly over the box of tissues with 2 mm clearance on each side and 3 mm over the top, and decorative wall holes can run right up to the configured rim margin.
- **Compatibility:** Existing `.vase` design files that contain older `lid_grip` / `lid_open` fields still open cleanly.

Vaseinator is free. If it has made you something you like, you can [buy me a coffee](https://ko-fi.com/rickapps).
