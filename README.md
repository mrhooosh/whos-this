# Who's this?

**by MR_hooosh**

[![CI](../../actions/workflows/ci.yml/badge.svg)](../../actions/workflows/ci.yml)
![100% offline](https://img.shields.io/badge/runs-100%25%20offline-0A84FF)
![macOS · Windows · Linux](https://img.shields.io/badge/macOS%20%C2%B7%20Windows%20%C2%B7%20Linux-supported-5E5CE6)
[![MIT](https://img.shields.io/badge/license-MIT-30D158)](LICENSE)

Find every photo of one person across a huge event shoot.

![Find a person — drop a photo of someone's face](docs/screenshots/search.png)

Drop in a photo of someone's face and it returns every frame they
appear in — then hands you the full-resolution originals as a ZIP or copies
them straight into a client folder.

Runs on **macOS and Windows**. Everything happens on your own machine — no
uploads, no cloud, no internet after the one-time model download. Your clients'
faces never leave the computer.

Drop in a photo and you watch the system work: the face is scanned and its
real 106-point landmark mesh is traced live, then a neural field lights up as
it sweeps the library, then the matches land.

<table>
  <tr>
    <td><img src="docs/screenshots/library-indexing.png" alt="Library — indexing a wedding shoot, with the neural field running"></td>
    <td><img src="docs/screenshots/contact-sheet.png" alt="Contact sheet — watermarked proof pages built from a folder"></td>
  </tr>
  <tr>
    <td align="center"><sub>Indexing a shoot — faces are grouped into people when it finishes</sub></td>
    <td align="center"><sub>Watermarked contact sheets, ready to send</sub></td>
  </tr>
</table>

<p align="center"><img src="docs/screenshots/library-light.png" width="720" alt="Library in light mode with the system check"><br><sub>Follows your system's light or dark mode</sub></p>

**What it does**

- **Find a person** — one photo in, every frame they appear in out, best match first.
- **Two people together** — only the frames with both of them.
- **People wall** — everyone at the event grouped automatically; name them, merge
  duplicates, fix mistakes. Names are kept when you regroup.
- **Best shots** — sort by the sharpest face, flag blurry frames, fold bursts down
  to their best frame.
- **Watch folders** — new photos dropped in during a shoot are searchable within a
  minute, no button to press.
- **Deliver** — ZIP, copy to a folder, one folder per person, watermarked contact
  sheets, or people's names as **Lightroom keywords**.
- **System check** — tells you if your graphics card is actually being used, and
  how to fix it when it isn't.

---

## Start it

| | |
|---|---|
| **macOS** | double-click **`START.command`** |
| **Windows** | double-click **`START.bat`** |

That is the whole thing. The launcher checks for Python and **offers to install
it if it is missing**, builds the environment on first run, downloads the face
models (~280 MB, once), starts the server and opens
<http://127.0.0.1:8000> in your browser. Leave the window open while you work;
press `Ctrl+C` in it to stop.

Nothing has to be installed by hand. On Windows it uses `winget` when
available and otherwise downloads the official installer from python.org and
runs it per-user, so no administrator rights are needed. On macOS it uses
Homebrew when available, otherwise the python.org package — that one is a
system install, so macOS asks for your password.

**First-launch notes**

- **macOS, "unidentified developer"** — right-click the file → **Open** →
  **Open**. Once only.
- **macOS, "you do not have appropriate access privileges"** — the file lost
  its executable bit in transfer; see
  [Sending it to someone else](#sending-it-to-someone-else).
- **Windows, "Windows protected your PC"** — click **More info** → **Run
  anyway**. That warning appears for any unsigned script.

From a terminal, `./start.sh` (macOS/Linux) does the same job.

---

## Using it

**1 — Index your event** (*Library* tab)

Drag the event folder from Finder or File Explorer onto the *Photo folders*
panel (or use **Add folder…** / paste a path), then press **Index**. It walks every
subfolder, finds each face and stores a mathematical fingerprint of it.

You only do this once per event. Adding more photos later? Run it again —
unchanged files are skipped instantly, so a second pass over 10,000 photos
takes seconds.

**2 — Find someone** (*Find a person* tab)

Drag in any photo of them — a phone snapshot they sent, or one of your own
frames. You get every photo they appear in, ranked, best match first.

- If the photo has several people, click the face you want.
- Add two or three photos of the same person for better results with profiles
  and awkward angles.
- **Match strictness** slider: drag left for more photos, right for only
  certain ones.

**3 — Deliver**

Every result starts ticked. Untick anything you don't want, then either
**Download ZIP** or **Copy to folder…** to drop the originals into a client
folder. Full resolution, untouched — Who's this? only ever reads your photos.

**People tab** — every time a folder is indexed (by you or by the folder
watcher), everyone at the event is grouped into people automatically; *Regroup*
rebuilds the groups by hand if you ever want to. Useful when a guest can't send you a photo of
themselves: show them the wall of faces and let them point at their own.

**Fixing the groups.** Click a name to type the person's real name. Same person
split into two groups? Tick both and press **Merge**. A wrong face in
someone's photos? Open them and press **not them** on that photo. When you add
more photos and group again, names you typed carry over to the new groups.

Then **Export every person into their own folder** delivers the whole event in
one press: `persons/Person-01/`, `persons/Person-02/`… each holding that
person's full-resolution photos.

The photos are **hard-linked, not duplicated** — they open, copy and zip
exactly like ordinary files, but take no extra disk space. That matters more
than it sounds: everyone in a group shot pulls that frame into their folder, so
real copies of a 208-photo event turned 3.7 GB into 6 GB and filled the disk.
Linking made the same delivery cost nothing.

**Two people at once** — if the photo you drop in has several faces, the app
asks which one you mean. Tap two, and *Photos with both* returns only the
frames containing both of them — the shot of the pair, not their solo frames.
Made for doubles races and couples.

**Best shots** — above the results, choose **Order: Sharpest face first** to
put the frames where *that person* is in focus at the top, and tick **Hide
bursts** to fold frames taken within two seconds of each other down to the
best one (`best of 5`). Out-of-focus faces get a `blurry` tag. Photos indexed
before this feature need one re-index (*Library → Re-process files*) to get a
focus score.

**Watch folders** — tick *Watch these folders* in the Library tab. While the
app is open it checks your indexed folders every 30 seconds and indexes new or
changed photos by itself. Made for shooting and delivering at the same time:
card dumps or tethered shots become searchable within a minute. It only looks
at your disk — no network involved.

**Lightroom keywords** — on the People page, *Write names as Lightroom
keywords* puts every named person into an XMP sidecar next to the photo
(`IMG_0001.xmp` beside `IMG_0001.CR3`). Lightroom Classic, Bridge, Capture One,
darktable and digiKam read them; the names appear under `People|…` in the
keyword list. Your photos are not modified, and sidecars made by other
programs (Lightroom keeps your edits in them) are never overwritten. Lightroom
ignores sidecars for JPEGs — for those, *Download people.csv* gives you every
photo with the people in it as a spreadsheet.

---

## Speed and accuracy on real photos

Measured on this Mac against the 179-photo shoot in `asset/`:

| | |
|---|---|
| Indexing | **~10 photos/sec** → 10,000 photos in about 16 min |
| Search | **~2 ms** — instant, however big the library |
| Index size | ~5 MB per 179 photos → ~280 MB for 10,000 |

Accuracy over 189 faces / 24 people (33,356 face pairs):

| | similarity score |
|---|---|
| Same person | min **0.506**, median 0.860 |
| Different person | max **0.366**, median 0.036 |

There is an empty gap between 0.37 and 0.50, so anywhere in **0.40–0.45** gave
100% recall with **zero** false matches. The default sits lower, at 0.35 —
missing a client's photo is the problem being solved here, and a stray extra
face is obvious at a glance and takes one click to drop.

The score on each result tells you which is which:

- **green (0.55+)** — certain, same person
- **amber (0.35–0.55)** — confident, worth a glance
- **grey (below 0.35)** — only shown if you loosen the slider

It matches the same person across black-and-white conversions, hard side
lighting, tilted heads and closed eyes — all verified on your photos.

---

## Slow? Start here

Run the **System check** (Library tab, or click the status bar when it says
*GPU off*). It tells you in plain words what the app is running on and what to
fix. The usual culprits, most common first:

1. **The graphics card isn't used.** On Windows the app uses DirectML, which
   works on any NVIDIA, AMD or Intel GPU. If the status bar says `CPU`, the
   check shows why. `START.bat` repairs the most common cause on its own — two
   versions of ONNX Runtime installed at once — and updating the graphics
   driver fixes most of the rest.
2. **Photos on a slow drive.** USB hard disks and network shares are read far
   slower than the internal SSD. Copy the event to the computer first.
3. **Antivirus.** On Windows, real-time protection scans every photo as it is
   read. Adding the photo folder and the app folder to *Windows Security →
   Virus & threat protection → Exclusions* often doubles indexing speed.
4. **Old Python.** On Python 3.9 an older, slower face engine is installed.
   The launcher offers to upgrade when a newer Python is present.

To measure it, run the benchmark on 40 of your own photos — it times each
step and names the slowest:

```bash
.venv/bin/python ff.py bench ~/Events/Wedding-2026        # macOS / Linux
.venv\Scripts\python ff.py bench D:\Events\Wedding-2026   # Windows
```

While indexing, the Library tab also shows the slowest step live.

---

## Command line

The web app is the easy path; everything also works from a terminal.

```bash
./ff.py index ~/Events/Wedding-2026      # build or update the index
./ff.py search bride.jpg --copy-to ~/Desktop/bride-photos
./ff.py serve                            # start the web app
./ff.py sheet ~/Events/Wedding-2026      # watermarked contact sheet (JPG pages)
./ff.py cluster                          # regroup faces into people (index does it too)
./ff.py stats                            # what's indexed
./ff.py doctor                           # check this machine's setup
./ff.py bench ~/Events/Wedding-2026      # time each indexing step
```

`search` accepts `--threshold` (default 0.35) and `--limit`.

---

## Crowd shots and small faces

By default one detection pass covers the whole frame, which reliably finds
faces down to roughly 100 px in the original file — every main subject, and
most of the people behind them.

For receptions and dance floors where you also want the small faces in the
background, index with a tiled pass:

```bash
./ff.py index ~/Events/Reception --tiles 2
```

On a dense test frame this found **47 faces versus 38** without it — about 24%
more — for a bit over twice the indexing time. `--tiles 3` costs more again and
found nothing extra, so `2` is the setting worth using.

Group shots are cheap either way: a frame with 38 faces in it is embedded in
about 0.2 s.

A face has to be big enough to be recognisable: someone 30 px across in the
original is detectable but their fingerprint is unreliable. The *Ignore faces
smaller than* slider filters those out when they add noise.

---

## Contact sheets for client selection

Lay a folder of photos out in a watermarked grid, filename under every frame,
so a client can pick their shots and send the filenames back.

You get **one JPG per page**, 20 photos to a page. Page 21 starts a new JPG,
and so on.

**In the app:** the *Contact sheet* tab — choose the folder, set the watermark
and heading, press **Build contact sheet**. The finished pages appear as
thumbnails; click one to view it full size, or take the lot as a ZIP.

**From a terminal:**

```bash
./ff.py sheet ~/Events/Hyrox-2026 --title "HYROX 2026"
```

Pages are rendered at print resolution rather than screen size, so the client
can zoom in far enough to actually judge a frame. On A4 at the default 400 dpi
each page is 3308 x 4676 px, and each of its 20 photos still carries about
715 px across.

| option | default | notes |
|---|---|---|
| `--cols` / `--rows` | 4 / 5 | 20 photos per page |
| `--dpi` | 400 | 300 for smaller files, 500 for maximum detail |
| `--page` | a4 | also `letter`, `a3`, `tabloid` |
| `--watermark` | `TEST` | any short text; `--no-watermark` to omit |
| `--wm-opacity` | 70 | 0-255 |
| `--pdf` | off | one multi-page PDF instead of JPG pages |
| `--split` | 0 | pages per PDF — splits a big event into parts (PDF only) |
| `--title` | — | heading printed on every page |
| `--no-captions` | off | hides the filenames |
| `--no-recursive` | off | ignore subfolders |

Rough sizes: a 2,000-photo event is ~100 pages, about 1 MB per JPG page at
400 dpi. `--dpi 300` cuts roughly a third off if that is too much to send.

The watermark is tiled rather than stamped once, so a single frame cannot be
cropped out of a screenshot cleanly. Filenames are printed under each photo
because that is what the client quotes back to you.


---

## Sending it to someone else

Compress the folder first: right-click it in Finder and choose **Compress**,
then send the `.zip`.

That matters. Copying the loose folder — AirDrop, a shared drive, email, or
anything that passes through Windows — strips the executable permission from
`START.command`, and macOS then refuses to open it with:

> The file "START.command" could not be executed because you do not have
> appropriate access privileges.

Zipping preserves the permission. If it has already been lost, the person can
restore it in one step:

1. Open **Terminal**
2. Type `chmod +x ` — with a trailing space, don't press Enter yet
3. Drag `START.command` from Finder into the Terminal window
4. Press **Enter**

Double-clicking works from then on. (To run it just once without fixing
anything, do the same with `bash ` instead of `chmod +x `.)

Two folders are worth deleting before you send it, though the launcher copes
either way:

- **`.venv/`** — tied to the Mac that built it, and rebuilt automatically on
  the other machine.
- **`data/`** — your index, full of absolute paths to *your* photos. It is
  useless elsewhere and the recipient should index their own folders.

The other Mac needs Python 3.10 or newer. The launcher picks the newest one it
finds; if only macOS's built-in Python 3.9 is available it still runs, but the
face engine is pinned to an older release and indexing is slower.


---

## Notes

- **Formats** — JPEG, PNG, HEIC/HEIF, WebP, TIFF, BMP, and camera RAW
  (CR2/CR3, NEF, ARW, RAF, ORF, RW2, PEF, DNG and friends). RAW files are read
  through their embedded preview, which is the same picture and far quicker
  than developing the sensor data — a full demosaic of 10,000 frames would
  take hours. Files that can't be read are counted as failed and skipped.
- **Rotation** — EXIF orientation is honoured, so portrait frames work.
- **Your originals are never modified.** Who's this? reads them and writes only
  to `data/` (its index, thumbnails and face crops, all inside
  `data/index.db`). Export copies files, never moves them. The one exception
  you opt into: *Write names as Lightroom keywords* adds `.xmp` sidecar files
  next to the photos.
- **Starting over** — delete the `data/` folder and re-index.
- **Backups** — `data/index.db` holds the whole index; back it up to avoid
  re-indexing a large event.

### Tuning

Environment variables, if you need them:

| variable | default | meaning |
|---|---|---|
| `FF_PORT` | 8000 | web app port |
| `FF_DET_TILES` | 0 | tiled detection (0 off, 2 recommended for crowds) |
| `FF_WORK_LONG_EDGE` | 1920 | working resolution; raise for small faces |
| `FF_LOADER_THREADS` | cores − 2 (2–8) | JPEG decode threads |
| `FF_CPU_THREADS` | cores ÷ 2 | model threads when running on the CPU |
| `FF_WATCH_INTERVAL` | 30 | seconds between watch-folder checks |
| `FF_DATA_DIR` | `./data` | where the index lives |

### How it works

InsightFace `buffalo_l` — an SCRFD detector locates faces, then ArcFace
(`w600k_r50`) turns each into a 512-number fingerprint where the same person's
face always lands close by. Fingerprints live in SQLite; a search is one matrix
multiply over the whole library, which is why it stays instant at 10,000+
photos.

The models run through ONNX Runtime on whatever the machine offers:

| Machine | Backend | Notes |
|---|---|---|
| Apple Silicon Mac | CoreML | ~3× faster than CPU here |
| Windows with any GPU | DirectML | NVIDIA, AMD or Intel — including laptop integrated graphics |
| NVIDIA with CUDA installed | CUDA | preferred automatically when present |
| Anything else | CPU | always works, just slower |

DirectML is the Windows default because it needs no CUDA toolkit, no cuDNN and
no extra driver — it runs on any Direct3D 12 GPU, which covers essentially
every Windows machine of the last decade. `requirements.txt` installs
`onnxruntime-directml` on Windows and plain `onnxruntime` elsewhere. Because
`insightface` also pulls in plain `onnxruntime`, a Windows install ends up with
both, and the CPU build tends to win. `START.bat` fixes this on its own the first
time it runs; if you installed by hand, run
`.venv\Scripts\python -m pip uninstall -y onnxruntime onnxruntime-directml`
and then `.venv\Scripts\python -m pip install onnxruntime-directml`.

**The status bar names the backend in use.** If it says `CPU` on a machine with
a graphics card, the GPU was not picked up — worth checking before blaming the
speed. NVIDIA owners who prefer CUDA can `pip install onnxruntime-gpu` into
`.venv`; it is detected and preferred automatically.

An accelerator that builds a session and then fails at run time — both CoreML
and DirectML can, depending on driver and model — is caught by a warm-up probe
at startup and falls back to CPU, rather than dying part-way through indexing
an event.

The face scan is not a decoration: the mesh traced over your photo is the
model's real 106-point landmark read of that face, Delaunay-triangulated into
a wireframe. It runs only on the photo you search with, never during
indexing, so it costs nothing on a 10,000-photo pass.

The reveal is paced to about five seconds so each stage is readable. The
matching itself takes ~2 ms; the pacing is presentation, and it is skipped
entirely for anyone whose system asks for reduced motion.

---

## Contributing

Bug reports and ideas are welcome — the issue form asks for the System check
report, which answers most questions up front. Please never attach photos of
real people.

The tests run in a few seconds and need no face models (a stand-in engine is
used), so anyone can run them:

```bash
python -m pip install -r requirements-dev.txt
python -m pytest
```

The interface is plain HTML/JS with no build step. Its Liquid Glass layer —
buttons, fields, switches, sliders and the section picker — comes from
[Glisse](https://github.com/0kzh/glisse) (MIT) and is prebuilt into
`facefinder/web/glass.js`, so running the app never needs Node. Only if you
change `ui/src/bridge.jsx`, rebuild it (Node 18+):

```bash
cd ui && npm install && npm run build
```

GitHub Actions runs them on Windows, macOS and Linux for every push, and
checks that the real dependencies still install on Windows and macOS.

## License

The code is [MIT](LICENSE). The face models are not part of this repository:
they are InsightFace's `buffalo_l`, downloaded on first run, and InsightFace
releases them for **non-commercial research use**. Check
[their terms](https://github.com/deepinsight/insightface) before using this in
paid work.

---

<p align="center"><b>Who's this?</b> — designed &amp; built by <b>MR_hooosh</b></p>
