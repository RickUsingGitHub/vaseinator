**Matching lids for vases — slip-fit or screw-on.** Turn any open-top vase into a lidded jar or canister: choose a slip-fit lid that matches any rim cross-section, or a screw-on lid with support-free 3D-printable threads. The web version has this update too: <https://rickusinggithub.github.io/vaseinator/>.

### Download & run (Windows)
1. Download **Vaseinator.exe** below and run it. It is one file: nothing to unzip or install. SHA256SUMS.txt holds its checksum.
2. The app isn't code-signed, so Windows SmartScreen may say "Windows protected your PC". Click **More info → Run anyway**.

No Python needed. To run from source on any OS, see the README. Or just use it in your browser: <https://rickusinggithub.github.io/vaseinator/>.

### Changed in 1.19.0
- **Matching slip-fit lids:** Matches any vase rim cross-section (round, polygon, star, flower, drawn outline, or low-poly) with a hollow inner lip and configurable radial clearance. Printed upside down beside the vase with no supports, and mirrored so flipping it onto asymmetric rims aligns cleanly.
- **Screw-on threaded lids:** Adds a support-free tapered shoulder and circular right-hand trapezoidal threaded neck to the vase, paired with a matching internally threaded lid (and optional vertical grip ribs) printed upside down beside the vase.
- **Simple & Advanced controls:** Pick **No lid**, **Slip-fit**, or **Screw-on** directly in Simple mode, or tune lid lip/thread height, top thickness, fit clearance, thread pitch, and grip ribs under **Advanced ▸ Lid** in both the Windows app and the web version.
- **Ready-to-slice exports:** 3MF exports include the lid as its own named part (`<name> lid`) positioned beside the vase and centered on the bed; STL exports combine both watertight meshes.

Vaseinator is free. If it has made you something you like, you can [buy me a coffee](https://ko-fi.com/rickapps).
