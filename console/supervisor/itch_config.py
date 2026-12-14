"""Public itch.io device authorization settings for the console image."""

# Approved client 52aefcf0ac545f58f5906298b2ce0a0c. Leave empty until live checks pass.
CLIENT_ID = ""
REDIRECT_URI = "urn:itchio:poll"
SCOPES = "profile:me profile:owned game:view:uploads"

# Enable paid checkout only after the live authorization and purchase checks.
BUY_INSTALL = False
