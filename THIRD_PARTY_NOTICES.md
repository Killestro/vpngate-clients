# Third-party notices

VPnGate's own code is MIT licensed (see [LICENSE](LICENSE)). The built Windows
app bundles the components below; their licenses apply to those parts.

## Bundled in the built app

| Component | License | What it is |
|---|---|---|
| [Python](https://www.python.org/) 3.x runtime | PSF License Agreement 2.0 | The interpreter the app is frozen with. `python.exe`'s license text is available at <https://docs.python.org/3/license.html> |
| [PyInstaller](https://pyinstaller.org/) bootloader | GPL 2.0 **with the bootloader exception**, which explicitly permits distributing bundled applications under any license | The launcher that unpacks and starts the app |
| [pywebview](https://pywebview.flowrl.com/) | BSD 3-Clause | Hosts the HTML UI in a native window |
| [pythonnet](https://pythonnet.github.io/) / [clr-loader](https://github.com/pythonnet/clr-loader) | MIT | Bridges to the .NET WebView2 control |
| [Microsoft Edge WebView2](https://developer.microsoft.com/microsoft-edge/webview2/) | Microsoft software license terms; the Evergreen runtime is installed by Microsoft, and `WebView2Loader.dll` is redistributable under the SDK terms | Renders the interface |
| [flag-icons](https://github.com/lipis/flag-icons) country flags | MIT | The 252 flag PNGs in `vpngate/web/flags/`, resized from the project's 4:3 artwork and bundled locally. They are flag images, not project branding |

The generated `vpngate/icon.ico` and `vpngate/icon-active.ico` are produced by
`packaging/make_icon.py` for this project and carry no third-party artwork.

## Not bundled

| Component | Why it is not here |
|---|---|
| [SoftEther VPN Client](https://www.softether.org/) 4.44 build 9807 (Apache License 2.0) | VPnGate drives an existing installation through its `vpncmd.exe`. It is not copied, modified or redistributed; the user installs it from the VPN Gate download page |
| [VPN Gate](https://www.vpngate.net/en/) relay list | Fetched at runtime from the public CSV feed and host table, cached locally, never redistributed with the app |

## Prior art

The `reference/` folder in a working copy holds cloned third-party projects used
for research. Nothing from it is compiled, imported or copied into `vpngate/`;
two of those projects are GPL-licensed and were read for behaviour only. See
[reference/README.md](reference/README.md).
