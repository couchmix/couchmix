"""Web runtime selected by this OS slot. Bump only with a tested Couchmix release."""

REPO = "couchmix/couchmix"
RELEASE = "web-runtime-v2"
ELECTRON_VERSION = "44.5.1"
OS_ABI = "trixie"
ASSETS = {
    "arm64": {
        "asset": "couchmix-web-runtime-arm64.tar.zst",
        "sha256": "461c75799f039e419c364742553f5db07095e01962b5190a4dfbf57b2d926394",
        "size": 106181022,
        "unpacked_size": 301035942
    },
    "amd64": {
        "asset": "couchmix-web-runtime-amd64.tar.zst",
        "sha256": "066527aa11069fc5c4e97382b12654c9cd1af8a8bfcdc851ba598a5e27085303",
        "size": 109281550,
        "unpacked_size": 307747358
    }
}
