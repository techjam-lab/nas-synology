"""Download a pinned rclone release, check its SHA-256, install it to /usr/local/bin.

Used only while building the image: python get_rclone.py <version> <sha256 of the linux-amd64 zip>
"""

import hashlib
import io
import os
import platform
import sys
import urllib.request
import zipfile

version, expected = sys.argv[1], sys.argv[2].lower()
if platform.machine() not in ("x86_64", "AMD64"):
    sys.exit(f"this image pins the linux-amd64 rclone build; machine is {platform.machine()}")
name = f"rclone-v{version}-linux-amd64"
url = f"https://downloads.rclone.org/v{version}/{name}.zip"
# downloads.rclone.org refuses Python's default "Python-urllib" user agent (HTTP 403).
request = urllib.request.Request(url, headers={"User-Agent": "photosync-image-build (rclone download)"})
data = urllib.request.urlopen(request, timeout=120).read()
actual = hashlib.sha256(data).hexdigest()
if actual != expected:
    sys.exit(f"checksum mismatch for {url}: expected {expected}, got {actual}")
with zipfile.ZipFile(io.BytesIO(data)) as zf:
    binary = zf.read(f"{name}/rclone")
with open("/usr/local/bin/rclone", "wb") as fh:
    fh.write(binary)
os.chmod("/usr/local/bin/rclone", 0o755)
print(f"installed rclone {version} ({actual})")
