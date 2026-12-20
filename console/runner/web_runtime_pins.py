"""Web runtime selected by this OS slot. Bump only with a tested Couchmix release."""

REPO = "couchmix/couchmix"
RELEASE = "web-runtime-v1"
ELECTRON_VERSION = "44.5.1"
OS_ABI = "trixie"
ASSETS = {
    "arm64": {
        "asset": "couchmix-web-runtime-arm64.tar.zst",
        "sha256": "2997db7b71941dfaa80b552a453c31edf68b84c0afdebf0ceed7a26dd92e2d3d",
        "size": 106190869,
        "unpacked_size": 301031311
    },
    "amd64": {
        "asset": "couchmix-web-runtime-amd64.tar.zst",
        "sha256": "01e342c46ec9c4f27240f6ca924d94b64a6eedeacfe715eca74a4250f9537a86",
        "size": 109282071,
        "unpacked_size": 307742727
    }
}
