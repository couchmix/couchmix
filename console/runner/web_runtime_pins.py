"""Web runtime selected by this OS slot. Bump only with a tested Couchmix release."""

REPO = "couchmix/couchmix"
RELEASE = "web-runtime-v1"
ELECTRON_VERSION = "44.5.1"
OS_ABI = "trixie"
ASSETS = {
    "arm64": {
        "asset": "couchmix-web-runtime-arm64.tar.zst",
        "sha256": "27425d06be7184132decc88408012eed1b64580c0f9358f142a61b66f74bc582",
        "size": 106172780,
        "unpacked_size": 301015738
    },
    "amd64": {
        "asset": "couchmix-web-runtime-amd64.tar.zst",
        "sha256": "3535428542904294c09be34cb32e3b7ae6276bd38dd83e3b7395ceb94540a3ff",
        "size": 109277007,
        "unpacked_size": 307727154
    }
}
