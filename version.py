"""
The version label shown on the bot's home page and written to the log at start-up.

You do NOT have to edit this file on each deploy. Render gives every deploy its own commit id (RENDER_GIT_COMMIT), and the label
is built from it automatically, for example  2026-12-12-a1b2c3d . A new deploy therefore always shows a new label.
RELEASE below is only a human-friendly note; change it (optional) when you want to mark a bigger milestone.
"""
import os

RELEASE = "2026-12-12"
_commit = os.getenv("RENDER_GIT_COMMIT", "").strip()[:7]
VERSION = f"{RELEASE}-{_commit}" if _commit else f"{RELEASE}-local"
