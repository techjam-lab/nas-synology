"""photosync: keep a Synology NAS photo folder and Google Photos in step.

Two jobs:
  * a one-time upload of a nested NAS photo folder into Google Photos albums,
    spread over several days to stay inside the Google Photos API quota;
  * a daily fetch of scheduled Google Takeout exports from Google Drive, which
    files new photos into album folders on the NAS.
"""

__version__ = "0.1.0"
