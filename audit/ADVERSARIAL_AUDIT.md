# MagicFlow — Adversarial Audit

**Target:** `main` @ `514f865` (released image `aiulian25/magicflow:2.0.0`, rev `1a75758`)
**Date:** 2026-12-01 · **Branch:** `audit/adversarial-2026-12`
**Method:** source review plus independent probes against a disposable container
(`magicflow:audit`, `--memory 4g --pids-limit 512`, loopback port 3890). No production
data touched; the operator's own running instance was not used.

Reproduction scripts live in `audit/probes/`. Every "Confirmed" finding below was
executed against a running build, not inferred from reading.

---

> **Resolution (2026-12-01).** All eleven findings are fixed on branch
> `audit/adversarial-2026-12`. Every fix was verified by re-running the probe
> that demonstrated the defect, and the full suite was run after each one.
> Final state: **299 tests pass** (273 media + 101 node UI + 73 api + 10
> fidelity + 10 syntax, overlapping), deployment lifecycle green, **0 fixable
> HIGH/CRITICAL CVEs** (was 23).
>
> Two findings were re-graded on evidence gathered during the fix:
> **F8** was listed as *suspected, Low* and proved **confirmed and severe** —
> 162 of 200 concurrent registrations were lost. **F7** needed more than the
> recommended pin bump: the flagged base-image packages are never touched by
> `apt-get install`, so the build now resolves the upgrade and the install in
> one `dist-upgrade` pass, which is what makes bumping the pin effective at all.
>
> Not done, deliberately, with reasons: the tmpfs for `/tmp` suggested under
> F3 — sizing it below the 1 GiB upload budget breaks legitimate large
> uploads and sizing it above trades a disk limit for a memory one, while the
> streaming limiter bounds the body directly. F1's "delete the `Origin ==
> Host` fallback" — kept, but gated behind `_host_is_trusted`, which is
> equivalent once the host must already be ours. F6's "keep encoder stderr out
> of the response" — the message is usually the actionable part, so it is
> returned with internal paths redacted instead. F11's `USER appuser` — not
> feasible, since the entrypoint needs root to initialise bind-mount
> ownership; the documented alternative (a startup refusal) was taken.

## Summary

| # | Severity | Status | Finding |
|---|---|---|---|
| F1 | **High** | Confirmed | Cross-origin write protection is bypassable by DNS rebinding; no `Host` allow-list |
| F2 | **High** | Confirmed | Three media routes run outside the job slot → unbounded parallel ImageMagick |
| F3 | **Medium** | Confirmed | Chunked uploads bypass the request-size guard → unauthenticated disk exhaustion |
| F4 | **Medium** | Confirmed | APNG detection reads only the first 64 KiB → silent, unreported frame loss |
| F5 | **Medium** | Confirmed | `sanitize_filename` breaks its own length cap → HTTP 500 + path disclosure |
| F6 | **Low–Med** | Confirmed | Blanket `except Exception` puts raw internal state into HTTP responses |
| F7 | **Medium** | Confirmed | Pinned apt snapshot cannot receive security updates; 23 fixable HIGH CVEs, 3 in ghostscript |
| F8 | Low | Suspected | Temp-registry read-modify-write race across thread/event-loop boundary |
| F9 | Low | Confirmed | No `fsync` anywhere — `os.replace` gives atomicity, not durability |
| F10 | Low | Latent | `build_concat_list` quotes paths without escaping |
| F11 | Low | Confirmed | Image has no `USER`; only the entrypoint drops privileges |

A **Verified Clean** section at the end records what I attacked and could *not* break.
That list matters as much as the findings: several obvious attack classes are genuinely
well defended here, and a fixing agent should not churn them.

### The one-paragraph version

The codebase is, on the whole, carefully built — path handling, the ImageMagick policy,
parameter validation and subprocess discipline are all better than typical. The real
weaknesses are at the **edges of the concurrency and trust models**: the single-job
limit that the whole resource design rests on is silently not enforced on three routes,
and the same-origin check rests on comparing two headers that an attacker controls.
Both are *design* gaps rather than coding slips, and in both cases **the existing test
suite asserts the vulnerable behaviour is correct**, which is why neither was caught.

---

## F1 — Cross-origin write protection is bypassable by DNS rebinding

**Severity:** High · **Confidence:** Confirmed (executed) · **Class:** Security / trust boundary

**Location**
- `app/main.py:830-841` — `_origin_is_trusted`
- `app/main.py:862-874` — `block_cross_origin_writes`
- `tests/test_download_lifecycle.py:216-221` — the test that locks the behaviour in

**Problem**

`_origin_is_trusted` decides a request is same-site when the `Origin` header's netloc
equals the `Host` header:

```python
origin_netloc = urlsplit(origin).netloc.lower()
return bool(origin_netloc) and origin_netloc == (host or "").strip().lower()
```

Both headers come from the client. The check therefore proves only that the client is
*self-consistent*, not that it is the user's own page. There is no allow-list of
acceptable `Host` values anywhere in the application — I confirmed `GET /` answers 200
for `Host: evil.example`.

This is the textbook DNS-rebinding setup against a local unauthenticated service. An
attacker serves `evil.example` with a very short TTL, the user loads the page, the name
is re-resolved to `127.0.0.1`, and the page's own `fetch()` calls now reach MagicFlow
carrying `Origin: http://evil.example:3876` and `Host: evil.example:3876` — a matching
pair, so the middleware admits them.

**Reproducible evidence**

```bash
B=http://127.0.0.1:3890
REV=$(curl -s $B/settings | python3 -c 'import json,sys;print(json.load(sys.stdin)["revision"])')
# A: foreign Origin, real Host  -> correctly refused
curl -s -o /dev/null -w '%{http_code}\n' -X PUT $B/settings -H 'Content-Type: application/json' \
  -H "If-Match: $REV" -H 'Origin: http://evil.example' --data '{"setting-quality":77}'
# B: foreign Origin, SAME foreign Host -> admitted
curl -s -o /dev/null -w '%{http_code}\n' -X PUT $B/settings -H 'Content-Type: application/json' \
  -H "If-Match: $REV" -H 'Origin: http://evil.example' -H 'Host: evil.example' --data '{"setting-quality":77}'
```

Measured:

```
A. foreign Origin, real Host (must be 403)       -> HTTP 403
B. foreign Origin, SAME foreign Host (rebinding) -> HTTP 200   <-- bypass
C. Origin: null (sandboxed iframe)               -> HTTP 403
D. no Origin at all (curl/script)                -> HTTP 200   (documented design)
GET / with Host: evil.example                    -> HTTP 200   (no Host validation at all)
```

Reads were never origin-checked by design, so the exfiltration half needs no bypass:
`GET /files` with a foreign `Host` returned the full library listing including every
filename and recipe.

**Why the test suite missed it**

`tests/test_download_lifecycle.py:216` asserts exactly the attacker's request shape is
*correct*:

```python
def test_proxy_host_is_trusted_when_origin_matches_it(self):
    """Behind a reverse proxy, Origin and Host both carry the public name."""
    proxy_host = "magicflow.example.com"
    status, _ = request(f"/files/{KEPT_NAME}", method="DELETE",
                        origin=f"https://{proxy_host}", host=proxy_host)
    self.assertEqual(status, 200)
```

The reverse-proxy scenario is legitimate, but the server cannot distinguish it from a
rebinding attacker, because in both cases the client supplies both headers. The test
helper even accepts a `host=` argument, yet no test pairs a *foreign* Origin with a
matching foreign Host. The suite gives false confidence that cross-origin writes are
blocked.

**Real-world consequence**

Any website the user visits can, after a rebind, enumerate the library (`GET /files`),
download every output (`GET /download/...`), delete all of it (`POST /files/delete`,
which accepts 500 names per call), overwrite saved settings and presets, and queue
conversions. The app is unauthenticated, so there is no session to steal — the loss is
the user's stored media and the machine's CPU.

**Recommended solution**

Do not infer trust from `Origin == Host`. Validate `Host` against an explicit allow-list
and keep the existing escape hatch for proxies:

1. Accept a request when the `Host` header's hostname is a loopback literal
   (`localhost`, `127.0.0.1`, `[::1]`, `*.localhost`), **or**
2. when the origin is listed in `MAGICFLOW_ALLOWED_ORIGINS` (which already exists for
   exactly the reverse-proxy case, and is already tested at
   `test_allowed_origins_override_covers_host_rewriting_proxies`).

Then delete the `origin_netloc == host` fallback. Reverse-proxy deployments keep working
by setting `MAGICFLOW_ALLOWED_ORIGINS`, which the README already documents. Replace
`test_proxy_host_is_trusted_when_origin_matches_it` with a test asserting that a matched
foreign Origin/Host pair is **refused** unless allow-listed.

Consider also rejecting unknown `Host` values outright (including on GET), which closes
the read side of rebinding too.

---

## F2 — Three media routes run outside the job slot

**Severity:** High · **Confidence:** Confirmed (measured) · **Class:** Concurrency / resource exhaustion

**Location**
- `app/main.py:2536-2537` — `POST /inspect`, no `@with_job_slot`
- `app/main.py:3292-3293` — `GET /thumb/{filename}`, no `@with_job_slot`
- `app/main.py:1499-1500` — `POST /files/archive`, no `@with_job_slot`
- `app/main.py:179` — `MAX_CONCURRENT_JOBS = 1`
- `tests/test_job_lifecycle.py:434` — the test that locks the behaviour in

**Problem**

The entire resource model is built on one sentence at `main.py:176-179`: *"letting
several conversions run at once on a small self-hosted box makes all of them slower and
can exhaust it. One job runs at a time."* The ImageMagick policy grants each process up
to **2 GiB** of memory on that assumption.

Three routes that spawn ImageMagick/ffmpeg do not take the slot. Sync (`def`) handlers
run in Starlette's thread pool, which I measured at **40 threads** in this build, so up
to 40 of them proceed in parallel.

`GET /thumb` is the worst of the three: being a GET it is also exempt from the
origin middleware (`SAFE_METHODS`, `main.py:818`), so **any web page can trigger it
cross-origin with plain `<img src>` tags** — no rebinding required. Each call snapshots
the full source file into scratch (`_snapshot_output`, `main.py:3305`) and then runs a
full ImageMagick render.

**Reproducible evidence**

`audit/probes/slot.py` — unslotted vs slotted, same shape of work:

```
one  GET /thumb (cold)                 : 0.13s
7 concurrent GET /thumb (cold)         : 0.23s   codes=[200]
  -> serialized would be ~0.9s; parallel ~0.1s          ** parallel **

one  GET /compare-preview              : 0.35s
7 concurrent GET /compare-preview      : 1.73s   codes=[200, 503]
  -> serialized would be ~2.4s; parallel ~0.3s          ** serialized, sheds with 503 **
```

`audit/probes/thumbflood.py` plus an in-container process sampler, 24–33 concurrent
cold `GET /thumb` against 3500×3500 sources:

```
peak concurrent ImageMagick/ffmpeg processes : 25        (MAX_CONCURRENT_JOBS = 1)
peak container memory                        : 2903 MiB  (of a 4096 MiB limit)
peak /data/tmp scratch                       : 968 MB
```

25 concurrent media processes against a declared limit of 1, reaching 71 % of the
memory cap from 33 requests. The ceiling is the thread pool (40) and the policy's
per-process 2 GiB, not anything the application enforces.

**Why the test suite missed it**

This is not a forgotten decorator — it is a deliberate decision with an unexamined
consequence. `tests/test_job_lifecycle.py:434` asserts it:

```python
def test_a_thumbnail_does_not_wait_behind_an_encode(self):
    """Browsing the library stays usable while a conversion runs: only the
    four producers take the job slot."""
    ...
    self.assertLess(latency, RESPONSIVE_S, f"/thumb waited {latency:.2f}s")
```

The goal is right — the library should stay browsable during an encode. What is missing
is any *upper* bound once the slot is skipped. The test pins responsiveness and nothing
pins concurrency.

**Real-world consequence**

Unauthenticated memory and disk exhaustion, reachable cross-origin for `/thumb`. A page
with a few dozen `<img src="http://127.0.0.1:3876/thumb/...">` tags drives the container
into its memory cap; past the cap the OOM killer takes the container down, losing any
conversion in flight. Even short of OOM, 25 competing ImageMagick processes make the
user's own conversions crawl — the exact outcome `MAX_CONCURRENT_JOBS` exists to prevent.

Note the attacker needs filenames for `/thumb`; `GET /files` is unauthenticated and not
origin-checked, so that is one request away.

**Recommended solution**

Do not put these routes under the single job slot — that would break the intended UX
and the test above. Add a **second, wider but bounded** semaphore for probe-class work:

1. Introduce `MAX_CONCURRENT_PROBES` (2–4 is enough to keep browsing responsive) and a
   `probe_slot()` context manager that rejects with 503 past a short queue, mirroring
   `job_slot`'s shedding.
2. Apply it to `/inspect`, `/thumb` and `/files/archive`.
3. Keep `test_a_thumbnail_does_not_wait_behind_an_encode` passing (a thumbnail must still
   not wait on an *encode*) and add a test asserting that N concurrent `/thumb` requests
   never produce more than `MAX_CONCURRENT_PROBES` concurrent child processes.
4. Separately, cap the thumbnail source size or reuse the pixel budget before
   `_snapshot_output` copies a large file into scratch.

---

## F3 — Chunked uploads bypass the request-size guard

**Severity:** Medium · **Confidence:** Confirmed (executed) · **Class:** Resource exhaustion

**Location:** `app/main.py:844-859` — `reject_oversize_requests`

**Problem**

The middleware refuses a body only when `Content-Length` declares one over the limit:

```python
declared = request.headers.get("content-length")
if declared and declared.isdigit() and int(declared) > MAX_REQUEST_BYTES:
```

A `Transfer-Encoding: chunked` request declares no length and is waved through. The
docstring acknowledges this and argues *"the per-file and per-job quotas still apply
once the parser has it"* — but that is the flaw, not the mitigation. Those quotas run on
`UploadFile.size` **after** python-multipart has already spooled the entire body to
disk, which is precisely what the middleware exists to prevent.

**Reproducible evidence** (`audit/probes/chunked2.py`)

```
== A. declared Content-Length above the limit ==
   declared 3 GiB  ->  HTTP/1.1 413 Request Entity Too Large

== B. same volume, chunked (no Content-Length) ==
   streamed     64 MB   container disk +   64 MB   (no refusal)
   streamed    128 MB   container disk +  128 MB   (no refusal)
   streamed    192 MB   container disk +  192 MB   (no refusal)
   streamed    256 MB   container disk +  253 MB   (no refusal)
   streamed 300 MB with NO Content-Length and was never refused.
```

1:1 disk consumption, unbounded, from a single connection. I stopped at 300 MB for
safety; nothing in the code would have stopped it. Disk is reclaimed when the connection
aborts, so this is a sustained-pressure DoS rather than permanent damage.

The production `docker-compose.yml` sets no `read_only` and no tmpfs for `/tmp`
(`mem_limit` and `pids_limit` only, lines 37-38), so the spool lands on the container's
writable layer — i.e. the host disk.

**Real-world consequence**

An unauthenticated client fills the host filesystem. MagicFlow's own
`_require_free_space` then refuses every legitimate job, and on a self-hosted box a full
root filesystem degrades every other service on the machine. Reachable from any script;
reachable cross-origin only via F1, since this is a POST.

**Recommended solution**

Bound the body as it is read rather than trusting a declared length:

1. Reject a request that has neither `Content-Length` nor a body under the cap — wrap
   `request.stream()` in a counting iterator that aborts past `MAX_REQUEST_BYTES`, or
2. set python-multipart's `max_part_size` / Starlette's form limits so the parser itself
   stops, and
3. give `/tmp` a sized `tmpfs` in `docker-compose.yml` so a spool can never consume host
   disk, with a `read_only: true` root filesystem for defence in depth.

Add a regression test that streams a chunked body past the cap and asserts a 413.

---

## F4 — APNG detection reads only the first 64 KiB, silently losing frames

**Severity:** Medium · **Confidence:** Confirmed (executed, end-to-end) · **Class:** Correctness / data integrity

**Location**
- `app/utils.py:136` — `APNG_DETECTION_BYTES = 64 * 1024`
- `app/utils.py:139-154` — `is_apng`
- `app/main.py:1972` — `_needs_canonical_decode`, which dispatches on it

**Problem**

`is_apng` reads 64 KiB and looks for `acTL`:

```python
with open(path, "rb") as handle:
    head = handle.read(APNG_DETECTION_BYTES)
```

The justification in the comment is *"the chunks before it are small, so a short read
settles it"*. The PNG specification requires `acTL` to precede `IDAT`, but places **no
limit on the size of the chunks before it** — an embedded ICC profile (`iCCP`), XMP
packet (`iTXt`) or EXIF block (`eXIf`) routinely exceeds 64 KiB. When `acTL` falls
beyond the window, the file is treated as a still and only its first frame is converted.

No error is raised. The user receives a one-frame result and is told nothing.

This directly contradicts the module's own stated contract two lines above
(`utils.py:128-130`): *"Only the bytes are trusted here: dispatching on the extension is
what made the same file decode to three frames or one depending on what it was called."*
The dispatch is no longer on the extension, but the same symptom returns — now keyed on
metadata size.

**Reproducible evidence**

Two APNGs, byte-identical animation (2 frames declared in `acTL`), differing only in the
size of one `iTXt` chunk placed before `acTL`, both POSTed to `/explode`:

```
acTL early (2 KB of metadata)      file=  2 KB -> 2 frame(s) extracted ['frame_00000.png', 'frame_00001.png']
acTL late (70 KB of metadata)      file= 70 KB -> 1 frame(s) extracted ['frame_00000.png']
```

Helper-level confirmation (`audit/probes/pure.py`, run inside the container against the
shipped `utils`):

```
acTL at ~   0 KB offset -> is_apng=True
acTL at ~  60 KB offset -> is_apng=True
acTL at ~  70 KB offset -> is_apng=False  <-- animation NOT detected
acTL at ~ 200 KB offset -> is_apng=False  <-- animation NOT detected
```

**Real-world consequence**

Silent data loss on real files. APNGs exported with a colour profile or XMP metadata —
common from Photoshop, GIMP and camera pipelines — are flattened to their first frame
with no warning, in both Extract and Combine. The user discovers it only by inspecting
the output.

**Recommended solution**

Stop guessing from a fixed window. Walk the PNG chunk structure properly: read the
8-byte signature, then iterate `(length, type)` headers, seeking past each payload,
stopping at the first `acTL` (→ animated) or the first `IDAT` (→ still). That is a
bounded number of small reads regardless of file size and is exact. Cap the iteration
count to stay safe on malformed input.

Add a regression test using the two fixtures above (the generator is in
`audit/probes/pure.py`) asserting that both decode to 2 frames.

---

## F5 — `sanitize_filename` breaks its own length cap; reachable via `custom_name`

**Severity:** Medium · **Confidence:** Confirmed (executed) · **Class:** Error handling / input validation

**Location**
- `app/utils.py:224-234` — `sanitize_filename`, specifically lines 231-233
- `app/main.py:1722` (and `2813`, `3045`) — `custom_name` handling
- `app/main.py:1855-1856` — the blanket handler that turns it into a 500

**Problem**

The docstring promises `max 200 chars`. The truncation does this:

```python
if len(name) > 200:
    suffix = Path(name).suffix
    name = name[: 200 - len(suffix)] + suffix
```

When the suffix is longer than 200 characters, `200 - len(suffix)` is **negative**, so
`name[:negative]` slices from the *end* instead of truncating, and the result is longer
than the input:

```
long stem, short suffix  in= 304 -> out= 200  ok
short stem, LONG suffix  in= 261 -> out= 461  OVER CAP
no suffix at all         in= 400 -> out= 200  ok
```

Most call sites are protected by accident: `validate_file` enforces the extension
allow-list first, so an uploaded filename can only carry a short suffix. **`custom_name`
is not extension-gated**, which makes it the reachable path. ext4 caps a filename at 255
bytes, so `os.link` fails with `ENAMETOOLONG`.

**Reproducible evidence**

```python
custom_name = 'x'*60 + '.' + 'y'*300
# sanitize_filename -> 561 chars -> stem 260 chars -> output name 264 chars (> 255)
```

```
POST /convert  format=gif  keep_output=true  custom_name=<above>
HTTP 500: {"detail":"[Errno 36] File name too long: '/proc/1/fd/15/98831486-989e-41e2-8e1e-082e8045b568.gif' -> 'xxxx…"}
```

Two defects in one response: a user-input error returned as 500 instead of 400, and the
internal staging path leaked to the client (see F6).

I verified the failure leaves **no** debris — staging empty, 0 input dirs, 0 job scratch
— so the `finally` cleanup is sound.

**Real-world consequence**

Low direct impact (self-inflicted 500 on a silly name), but it is a correctness defect
in a function whose entire job is to make untrusted names safe, and it is the kind of
helper that gets reused later in a context where the extension allow-list does not run
first. Fix it in the helper, not at the call site.

**Recommended solution**

```python
if len(name) > 200:
    suffix = Path(name).suffix
    if len(suffix) > 200:          # a "suffix" that long is not an extension
        suffix = ""
    name = name[: 200 - len(suffix)] + suffix
```

Add an `assert len(sanitize_filename(x)) <= 200` property test over adversarial inputs
(long suffix, no suffix, all-dots, empty). Separately, validate `custom_name` length at
the route boundary and return 400.

---

## F6 — Raw exception text is returned to the client

**Severity:** Low–Medium · **Confidence:** Confirmed (F5 evidence) · **Class:** Information disclosure

**Location**
- `app/main.py:1855-1856` (`/convert`), and the same pattern in the other producers
- `app/main.py:1873-1881` — `_run_or_500`, which puts subprocess **stderr** in the detail
- `app/main.py:685` — `f"Could not build the archive: {error}"`

**Problem**

```python
except Exception as exc:
    raise HTTPException(status_code=500, detail=str(exc))
```

Any unanticipated exception is reflected verbatim. The F5 reproduction leaked
`/proc/1/fd/15/98831486-989e-41e2-8e1e-082e8045b568.gif`, disclosing the service PID, an
open descriptor number and the internal staging UUID.

`_run_or_500` is documented as deliberately returning encoder stderr, which contains
absolute scratch paths. **I could not trigger that one**: the pre-flight probes
(`_require_measurable`) catch malformed input first — a PNG with a valid header and a
corrupt IDAT returned a clean `400` with no paths. I am therefore recording the
`_run_or_500` path as *suspected*, and only the blanket handler as confirmed.

**Real-world consequence**

Reconnaissance rather than direct compromise: internal paths, UUIDs and tool versions
help an attacker chain other issues. On a local-only tool this is minor on its own; it
matters more given F1 makes these responses reachable cross-origin.

**Recommended solution**

Log the exception server-side with full detail; return a generic message and a
correlation id to the client. Convert the known-user-error cases (`OSError` from a bad
name, `ValueError` from a bad parameter) into explicit 400s with curated messages. Keep
encoder stderr in the logs, not the response.

---

## F7 — The pinned apt snapshot cannot receive security updates

**Severity:** Medium · **Confidence:** Confirmed (scanned) · **Class:** Dependency management

**Location:** `Dockerfile:23` — `snapshot.debian.org/archive/debian/20261102T000000Z`

**Problem**

The reproducible-build design pins every Debian package to a snapshot dated
**2 November 2026**. That is excellent for reproducibility and bad for patching:
rebuilding the image does not pick up security fixes. The date must be bumped by hand,
and nothing in CI reports when fixable CVEs appear against the pinned set.

At the 2.0.0 release this cost nothing — the scan showed **0 fixable** HIGH/CRITICAL.
One month later, the same image has:

```
trivy HIGH/CRITICAL with a published fix : 23
total HIGH/CRITICAL (incl. unfixable)    : 504   {HIGH: 487, CRITICAL: 17}
```

The fixable set includes, among others:

| Package | Installed | Fixed in | CVE |
|---|---|---|---|
| ghostscript / libgs10 / libgs-common | `10.0.0~dfsg-11+deb12u8` | `…u9` | CVE-2026-101258, CVE-2026-103226, CVE-2026-125396 |
| zlib1g | `1:1.2.13.dfsg-1` | `…+deb12u1` | CVE-2026-85091 |
| libzstd1 | `1.5.4+dfsg2-5` | `…+deb12u1` | CVE-2026-124851 |
| libpam-modules (×4) | `1.5.2-6+deb12u2` | `…u3` | CVE-2025-6020 |
| libcups2 | `2.4.2-3+deb12u9` | `…u10` | CVE-2026-34980, CVE-2026-55453 |
| librsvg2-2 | `2.54.7+dfsg-1~deb12u1` | `…u2` | CVE-2026-96889 |
| apt / libapt-pkg6.0 | `2.6.1` | `2.6.2` | CVE-2026-109518 |

**The three ghostscript CVEs matter most.** Ghostscript is the one delegate the hardened
ImageMagick policy grants `execute` rights to (`app/imagemagick-policy.xml:7`), and it is
reachable from untrusted input: any user can upload a PDF to `/explode` or re-convert a
stored PDF, which rasterizes it through `gs`. `zlib1g` is likewise reachable from every
PNG decode. These are not dormant base-image CVEs; they sit directly on the input path.

**Real-world consequence**

The shipped image is a month behind on patches for the exact components that process
attacker-supplied bytes, and the architecture guarantees it keeps drifting until someone
notices.

**Recommended solution**

1. Bump the snapshot date and rebuild; re-scan to confirm the fixable count returns to 0.
2. Make the drift visible: add a scheduled CI job that runs
   `trivy image --ignore-unfixed --severity HIGH,CRITICAL --exit-code 1` against the
   published tag, so a fixable CVE opens an alert instead of waiting for the next release.
3. Record the snapshot date in the release manifest and surface it in `/config`, so an
   operator can see how old their package set is.
4. Document a patch-release path that bumps only the snapshot date.

---

## F8 — Temp-registry read-modify-write race *(suspected — not reproduced)*

**Severity:** Low · **Confidence:** Suspected, by inspection only · **Class:** Concurrency / data integrity

**Location:** `app/main.py:1130-1136` (`_register_temp_output`), `1436-1444`
(`release_temp_file`), `1164-1185` (`_sweep_tmp_outputs`)

**Problem**

`_register_temp_output` is read-modify-write with no lock:

```python
entries = _read_temp_registry()
entries[output_name] = {"expires": time.time() + ttl_s}
_write_temp_registry(entries)
```

The producers (`/convert`, `/convert-image`, `/reconvert`) are sync handlers running in
**worker threads**; `release_temp_file` and `list_files` are `async def` running on the
**event loop**. Those are different execution contexts with no shared lock, so the two
can interleave. The job slot does not help — it serializes producers against each other,
not against the event loop.

Interleaving a registration with a release can drop one update. If the registration is
lost, a "don't keep" output is never swept and never releasable, so it silently becomes
a permanent library file — the opposite of what the user asked for.

**Honesty note:** I did not reproduce this. The window is narrow (two file writes),
and each individual handler is internally atomic with respect to its own context. I am
reporting it as a code-inspection finding, not a demonstrated failure. A fixing agent
should confirm it before investing in a fix.

**Recommended solution**

Guard the registry with a `threading.Lock` held across read-modify-write, or move the
registry behind a single-threaded accessor. Verify with a test that hammers
`/convert keep_output=false` concurrently with `DELETE /files/temp/...` and asserts the
registry and the directory agree afterwards.

---

## F9 — No `fsync`: writes are atomic but not durable

**Severity:** Low · **Confidence:** Confirmed (static) · **Class:** Data integrity

**Location:** `app/main.py:523-552` (`_atomic_output_text`), `1083-1085` (settings),
`_write_recipe`, `_write_temp_registry`. `grep -c fsync app/main.py` → **0**.

**Problem**

Every "atomic" write is `write` → `os.replace`. `os.replace` guarantees the *rename* is
atomic; it does not guarantee the data reached stable storage. After a power loss the
renamed file can be present but empty. ext4's `data=ordered` heuristics usually paper
over this, but it is not a guarantee and does not hold across all filesystems or
`data=writeback`.

Affected: `settings.json` (plus its backup), recipe sidecars, the temp registry.

**Real-world consequence**

A host that loses power mid-write can come back with empty settings. The code handles
that reasonably — `_read_settings_document` raises a clear 503 pointing at
`settings.backup.json` — so the blast radius is small. Recipes degrade to `null`, which
the code already treats as a non-event.

**Recommended solution**

In the write helpers: `handle.flush()`, `os.fsync(handle.fileno())`, then `os.replace`,
then `fsync` the containing directory fd (the helpers already hold one). Worth doing for
`settings.json` at minimum; recipes and the registry are cheap enough to do too.

---

## F10 — `build_concat_list` quotes paths without escaping *(latent)*

**Severity:** Low · **Confidence:** Latent — not currently reachable · **Class:** Injection (defensive)

**Location:** `app/utils.py:307-319`

**Problem**

```python
lines.append(f"file '{path}'")
```

ffmpeg's concat demuxer treats `'` as a quote character. A path containing a single
quote produces a malformed line:

```
"file '/tmp/it's/f.png'"
```

**Not currently exploitable.** Every path reaching this function is generated by the
application (a job UUID directory plus `frame_%05d.png`), and `sanitize_filename` would
strip a quote anyway. I am recording it because the function takes a `list[str]` with no
stated constraint, and the concat list is fed to a subprocess with `-safe 0`.

**Recommended solution**

Escape per ffmpeg's rules (`'` → `'\''`) or assert the path matches
`^[A-Za-z0-9/._-]+$` before writing the line, so a future caller cannot break it quietly.

---

## F11 — Image has no `USER`; only the entrypoint drops privileges

**Severity:** Low · **Confidence:** Confirmed · **Class:** Deployment hardening

**Location:** `Dockerfile` (no `USER` directive), `entrypoint.sh:26-30`

**Problem**

Privilege dropping happens inside `entrypoint.sh` via `setpriv`. I confirmed the service
itself is correctly unprivileged:

```
/proc/1  ->  Uid: 1000 1000 1000 1000   CapEff: 0000000000000000
```

But the image's default user is root, so anything that bypasses the entrypoint runs as
root: `docker exec <container> …` (confirmed — returns `uid 0`), and any
`--entrypoint`/`command` override.

**Real-world consequence**

Narrow. It needs daemon access, which already implies host root. The concern is
defence-in-depth and the risk that a future compose change overrides the entrypoint and
silently runs the service as root.

**Recommended solution**

The entrypoint must stay root to initialise bind-mount ownership, so this is a genuine
trade-off rather than an oversight. Mitigate by adding `USER appuser` *after* the
entrypoint has done its work where feasible, or document the constraint and add a startup
assertion that the service process is not uid 0 unless `MAGICFLOW_FIX_OWNERSHIP=1`.

---

## Verified Clean

I attacked these and could not break them. They should not be churned by a fixing agent.

| Area | What I tried | Result |
|---|---|---|
| **Path traversal** | `../settings.json`, `..%2Fsettings.json`, `.recipes`, `.staging`, `.temp-outputs.json` against `/reconvert`, `/thumb`, `/download` | All 400/404. No escape. `sanitize_filename`'s leading-dot strip plus `Path(name).name != name` is effective |
| **Symlink / TOCTOU on the library** | Reviewed `_open_output`, `_atomic_output_text`, `_unlink_output`, `_publish_output` | Consistently `O_NOFOLLOW` + `dir_fd`-anchored + `S_ISREG` checks; `os.link` gives atomic exclusive create with no check-then-write gap. Genuinely well built |
| **ImageMagick coder abuse** | Policy inspection | Fragment is inserted *inside* `</policymap>` with a build-time assertion (`Dockerfile:60`), deny-all-then-allow, `@*` path rights denied, delegates limited to gs/dng. MSL/MVG/SVG/URL/EPS all denied. A build-time smoke test proves PDF works and EPS is refused |
| **Command injection** | Reviewed every `build_*_command` | All list-argument, never `shell=True`. `background` is regex-gated to `[a-zA-Z0-9#]{1,30}`, which blocks `xc:`/`@file` coder prefixes |
| **ffmpeg protocol abuse** | Reviewed `_run_subprocess` | `-protocol_whitelist file,pipe` and a `-format_whitelist` are injected for every ffmpeg/ffprobe call |
| **Transform parameter bounds** | `_validate_transform_params` | Every numeric parameter bounded; `rotate`/`dither`/`resize_mode` enumerated |
| **Frame-selection arithmetic** | `/explode` start/end/step | `start < 0`, `end < start`, `step` outside 1–100 all rejected — negative-slice semantics unreachable |
| **File-descriptor leaks** | 200 mixed concurrent requests across `/files`, `/thumb`, `/download`, `/config` | 13 fds before, 13 after |
| **Failed-job cleanup** | Forced a 500 mid-publish (F5) | No staging file, 0 input dirs, 0 job scratch left behind |
| **Job slot correctness** | 7 concurrent `/compare-preview` | Correctly serialized, correctly shed excess with 503 |
| **Quality→CRF mapping** | All 100 values, both codecs | Monotonic, no inversions; anchors reproduce documented defaults |
| **`/convert` input collisions** | `my file.png` vs `my_file.png` both sanitize to `my_file.png` | **Not** a bug — inputs are written as `{i:03d}_{safe_name}`, so uniqueness holds. Worth noting I expected a bug here and did not find one |
| **Settings If-Match race** | Reviewed `put_settings` | `async def` with no `await` between the revision check and the write, so the event loop cannot interleave two PUTs. Safe as written — but fragile: adding any `await` in that span would introduce a lost-update race. Worth a comment in the code |
| **Privilege drop** | `/proc/1/status` | uid 1000, gid 999, `CapEff: 0` |

---

## Suggested fix order

1. **F1** — trust boundary; smallest change, largest risk reduction. Blocks the whole
   rebinding class and makes F2/F3 harder to reach.
2. **F2** — bounded probe semaphore. The resource model is currently unenforced.
3. **F7** — bump the snapshot; the ghostscript CVEs are on the untrusted-input path.
4. **F3** — stream-bounded body limit plus a tmpfs for `/tmp`.
5. **F4** — proper PNG chunk walk; silent data loss deserves priority despite its grade.
6. **F5, F6** — helper fix and error hygiene; small and self-contained.
7. **F8–F11** — confirm F8 first; the rest are hardening.

For F1 and F2, **the existing tests must be changed, not just added to** — both currently
assert the vulnerable behaviour is correct, so a fix will fail the suite until
`test_proxy_host_is_trusted_when_origin_matches_it` and the concurrency expectation
around `test_a_thumbnail_does_not_wait_behind_an_encode` are revised.
