"""Web runtime selected by this OS slot. Bump only with a tested Couchmix release."""

REPO = "couchmix/couchmix"
RELEASE = "web-runtime-v3"
ELECTRON_VERSION = "44.5.1"
OS_ABI = "trixie"
ASSETS = {
    "arm64": {
        "asset": "couchmix-web-runtime-arm64.tar.zst",
        "sha256": "b5599d562aede2077bb4fd37e953a0d8dca33b5d1be18f3131f3f7146cd8bd6a",
        "size": 106184713,
        "unpacked_size": 301036305
    },
    "amd64": {
        "asset": "couchmix-web-runtime-amd64.tar.zst",
        "sha256": "b8b8cc912de2e8e5b15fb392b822521a87eb32b33939a32febe27e690904e044",
        "size": 109303178,
        "unpacked_size": 307747721
    }
}
