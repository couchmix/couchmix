"""Public itch.io device authorization settings for the console image."""

# Public OAuth client ID approved for itch.io's device authorization grant.
CLIENT_ID = "52aefcf0ac545f58f5906298b2ce0a0c"
REDIRECT_URI = "urn:itchio:poll"
SCOPES = "profile:me profile:owned game:view:uploads"

# Enable paid checkout through itch.io.
BUY_INSTALL = True
