"""Public OAuth registration shared by the image and the static site build."""

# Set only to the registered public client ID. Empty disables new connections.
CLIENT_ID = ""
REDIRECT_URI = "https://couchmix.gg/link/itch/"
SCOPES = "profile:me profile:owned game:view:uploads"

# Enable paid checkout only after the live authorization and purchase checks.
BUY_INSTALL = False
