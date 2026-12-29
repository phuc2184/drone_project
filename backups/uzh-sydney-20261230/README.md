# UAV simulation source snapshot · 2026-12-30

This is a partial source archive. It preserves the available Sydney 2C starter kit, UZH helper scripts and selected older Vision17 sources. It does not establish that a Sydney flight has succeeded. The parent commit preserves the repository's existing files.

| Path | Contents |
| --- | --- |
| Sydney2C_CHG-2C91A7.zip | Original 12-file starter package, including its offline checks and historical instructions |
| Vision17-source.zip | 56 files selected from the earlier vision17_fix archive, including the passive X500 reference model, launcher, Python and C++ code |
| helpers/ | Five historical desktop scripts for the UZH menu, image export, X11, Gazebo home and submodules |

The working tree on the desktop, full Sydney world, Docker images, trained weights, runtime data, logs and video are outside this snapshot. Local changes may supersede the historical helpers. Verify the hashes and review code before using any helper. Do not apply historical patches to a working environment automatically.

## Integrity check

Run the following from the directory containing this README in a separate checkout.

```bash
sha256sum -c SHA256SUMS
unzip -t Sydney2C_CHG-2C91A7.zip
unzip -t Vision17-source.zip
```
