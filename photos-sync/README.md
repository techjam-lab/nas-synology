# photosync

Keeps a Synology NAS photo folder and Google Photos in step, from a container on the NAS.

1. **One-time upload.** Uploads a nested photo folder into Google Photos, one album per event folder. It spreads the
   work over several nights to stay inside the Google Photos API quota.
2. **Nightly fetch.** Picks up scheduled Google Takeout exports of Google Photos from Google Drive and files new photos
   into album folders on the NAS. It then deletes the export from Drive.

Google Photos stays the place where albums are made; the NAS keeps a full copy in folders.

## How it works

| Command | What it does | Writes to the photo folder? | Google requests |
|---|---|---|---|
| `plan` | Walks the photo folder and writes `album-plan.csv`: one row per folder with photos, with album name, count, size and `upload`/`skip` | No | 0 |
| `fix-dates` | Writes the date (and place) from Takeout `.json` sidecars into photos that have none | Yes (tags only, only where missing) | 0 |
| `upload` | Uploads the next pending photos per the plan, as many as fit in today's request budget | No | up to the budget |
| `fetch` | Files new Takeout exports from Drive into album folders, then deletes them from Drive | Yes (new files only) | Drive API only |
| `status` | Pending uploads, requests used today, exports seen, last nightly run | No | 0 |
| `daemon` | The container's default command: runs `fetch` and `upload` nightly at `run_at`, if switched on | | |

Each command except `daemon` and `status` takes `--dry-run`, which reports and writes nothing (`fetch --dry-run`
downloads and unpacks into the work folder, but files nothing and deletes nothing). Reports are CSV files in the state
folder.

### Album names

| Folder | Album |
|---|---|
| `2018/Oslo/` and anything below it | **Oslo 2018** (no second year: `2024/Vienna 2024` stays **Vienna 2024**) |
| `2018/` (photos loose in a year folder) | none: library only |
| `Photos from 2019/` (a Takeout year folder) | none: library only |
| `Vienna 2024/` and anything below it | **Vienna 2024** |
| folders in `exclude_folders` | never uploaded |

Names are tidied (`Sam_s 17th` becomes `Sam's 17th`). Edit `album-plan.csv` to rename an album, merge folders
(give them the same album name) or set `skip`. Running `plan` again keeps your edits and adds new folders.

### Staying inside the quota

Google allows 10,000 Photos API requests per project per day, reset at midnight Pacific time. `upload` counts an
estimate per Pacific day (1 per file, 1 per batch of `rclone_transfers` files, 1 per new album, plus 10) and stops at
`daily_request_budget`. Only files that rclone reports as copied are marked done, so a run can stop at any point and
the next carries on. About 7,500 photos fit in a day.

### Filing Takeout exports

- An export is one or more `takeout-<time>-NNN.zip` (or `.tgz`) parts in Drive's `Takeout` folder. It is processed once
  its newest part is `export_min_age_hours` old, all parts together.
- An album folder goes back to its folder from the plan (`Oslo 2018` to `2018/Oslo`), else `<Event> <Year>` goes
  to `<Year>/<Event>`, else to a top-level folder with the album name.
- `Photos from <Year>` goes to `<Year>/`, except photos already filed from an album of the same export.
- A photo already anywhere in the photo folder (same name and size) is skipped. A different photo with the same name is
  kept as `name (2).jpg` (or skipped: `on_name_conflict = "skip"`).
- Nothing on the NAS is overwritten or deleted. The export is deleted from Drive (not to the bin) only after everything
  was filed.

## Limits

- Since 31 March 2025 an app can only add to albums it created and can only read what it uploaded. photosync therefore
  always makes new albums; an album you made in the Google Photos app with the same name stays separate.
- Albums and photos cannot be deleted through the API. Remove them in the Google Photos app.
- Google Photos stores identical files once, so a photo in two folders is uploaded once and shows in both albums.
- Dates are written into JPEG, HEIC, PNG, WebP, TIFF and camera raw files, and into MP4/MOV videos. AVI, MKV, WMV, MPG,
  BMP and GIF get no date (listed as `unsupported` in the report). GPS is written into photos only.
- The duplicate check in `fetch` compares name and size. If Google returns a photo with different bytes from the NAS
  copy, it would be filed again. Check the first `fetch --dry-run` report.

## Set up

### 1. Google Cloud project (browser)

1. At console.cloud.google.com, make a project.
2. APIs & Services, then Library: enable **Photos Library API** and **Google Drive API**.
3. OAuth consent screen: user type **Internal** (Google Workspace; tokens then do not expire after 7 days). For a
   personal account choose External and publish the app, or the sign-in expires weekly.
4. Credentials, then Create credentials, then OAuth client ID: type **Desktop app**. Keep the client ID and secret.

### 2. rclone sign-ins (on a computer with a browser, rclone 1.70 or newer)

```bash
./setup-rclone.sh path/to/config/rclone.conf
```

The script asks for the client ID and secret, writes both remotes, and opens the browser once for each sign-in.
By hand instead, with `rclone config --config ./rclone.conf`:

- New remote `gphotos`, storage **Google Photos**, your client ID and secret, `read_only = false`, auto config: yes.
  Sign in and allow.
- New remote `gdrive`, storage **Google Drive**, your client ID and secret, scope **drive** (full access is needed to
  read and delete the Takeout files), auto config: yes. Sign in and allow.

`rclone.conf` holds the sign-in tokens. Treat it like a password.

### 3. NAS folder

Make a shared-folder path such as `docker/photosync` that the photo folder's owner can read and write, and copy into
it: `Dockerfile`, `docker-compose.yml`, `docker/`, `photosync/`, plus

- `.env` (from `.env.example`: the owner's uid, group 100, the photo folder path);
- `config/photosync.toml` (from `config.example.toml`) and `config/rclone.conf`;
- empty folders `state/` and `work/`.

### 4. Container Manager

Project, Create, path to the folder above, use the existing `docker-compose.yml` (the file name Container Manager looks for), build. The container starts with both
nightly jobs off and only waits, so its terminal can be used for the commands below.

### 5. First run, in order

Open the container's terminal (Container Manager, Container, `photosync`, Details, Terminal, Create) and run:

```bash
python -m photosync plan --show          # then edit /state/album-plan.csv
python -m photosync fix-dates --dry-run  # read /state/fix-dates-dry-run.csv
python -m photosync fix-dates
python -m photosync upload --dry-run
python -m photosync upload --max-files 20   # check the albums in Google Photos
python -m photosync status
```

Then set `run_upload_in_daemon = true` in `config/photosync.toml`. The setting is read before each night's run, with
no restart needed. Check `status` each morning.

### 6. Takeout

Once the upload is done: at takeout.google.com select only **Google Photos**, destination **Add to Drive**, frequency
**every 2 months for 1 year**, `.zip`, 50 GB parts. When the first export is in Drive:

```bash
python -m photosync fetch --dry-run      # read /state/fetch-reports/<export>-dry-run.csv
python -m photosync fetch
```

Then set `run_fetch_in_daemon = true`. Renew the Takeout schedule once a year.

## Development

Python 3.11 or newer, standard library only. Tests use a stand-in rclone (local folders as the remotes) and a stand-in
exiftool, so they touch nothing outside a temporary folder:

```bash
python3 -m unittest discover -s tests -t tests
```

The test with the real exiftool runs only where exiftool is installed.
