# Poster Alchemy

Poster Alchemy is a browser-based application for creating, organizing, archiving, and presenting scientific and educational posters. It combines a rich poster editor, conference and collection management, downloadable rendering, and searchable storage in a single web app.

For a detailed feature inventory, see [FEATURES.md](FEATURES.md). For search and retrieval details, see [SEARCH.md](SEARCH.md). For the route inventory and authoring flow, see [specs/endpoints.md](specs/endpoints.md).

## What the project does

- Manages account access for authors and administrators.
- Supports poster authoring with a layout-driven editor.
- Stores poster content, attachments, metadata, and conference associations.
- Renders posters for browser viewing and PDF download.
- Organizes posters into conferences, archives, and browseable listings.
- Provides search and autocomplete using PostgreSQL full-text search and vector embeddings.

## Main capabilities

- Text, math, image, table and graph content blocks.
- Poster layouts with drag-and-drop positioning and resizing
- Conference hosting and poster collection workflows
- Attachment upload and viewing
- Download-ready PDF output
- Optional AI-assisted features for extraction and enrichment

When selecting a conference, explicitly stated special poster requirements are
classified under `conference.details.special_features` as allowed, required,
or prohibited. Unspecified features are not classified. These classifications
are stored for later use; they do not yet disable poster content or guarantee
conference compliance.

Wikkit opens as a fixed panel on the right. Use its close button to collapse it
and the wizard-hat Wikkit tab at the right edge to reopen it. Page content and the poster
editor viewport resize with the panel.
Wikkit's chat log is cleared on page load by default, while the panel state is
restored for the current tab. Pages can retain the log by setting
`clear_chat=False` when rendering the standard page template, or
`data-clear-chat="false"` on the body.

## Tech stack

- Python 3.14
- aiohttp and aiohttp-jinja2
- PostgreSQL with asyncpg
- pgvector
- Playwright for PDF generation
- Stripe for payment-related routes

## Repository layout

- [app.py](app.py): application entrypoint, startup logic, and shared helpers
- [blueprints/](blueprints/): route modules for the main web areas
- [templates/](templates/): HTML templates
- [static/js/render.js](static/js/render.js): editor and renderer behavior
- [static/css/](static/css/): layout and styling assets
- [schema/schema.sql](schema/schema.sql): PostgreSQL schema and search functions
- [specs/](specs/): layout and size definitions used by the renderer
- [extract3/pdfplumber_pdf_reader.py](extract3/pdfplumber_pdf_reader.py): PDFPlumber-based text/image/table extractor

## Prerequisites

- Python 3.14
- PostgreSQL 14 or newer, with the pgvector extension
- A database role that can create tables, indexes, functions, and types

Application logs include a timestamp and default to `INFO`. Set `LOG_LEVEL` (for
example, `warning`) to change their level. The Docker startup command also uses
it for Uvicorn logs.

Homebrew's pgvector is built only for PostgreSQL 17 and 18. For PostgreSQL 14,
build it from source and load the schema:

```sh
git clone --branch v0.8.2 --depth 1 https://github.com/pgvector/pgvector.git
cd pgvector
make PG_CONFIG=/opt/homebrew/opt/postgresql@14/bin/pg_config PG_SYSROOT="$(xcrun --show-sdk-path)"
make install PG_CONFIG=/opt/homebrew/opt/postgresql@14/bin/pg_config PG_SYSROOT="$(xcrun --show-sdk-path)"
createdb presto
psql -d presto -v ON_ERROR_STOP=1 --single-transaction -f schema/schema.sql
```

The schema objects must be owned by the role in `DATABASE_URL`. The schema is
for initializing the maintained local database, not for upgrading older schemas.

For an existing database, apply each feature migration explicitly. Remove
obsolete source-analysis columns and install the poster thumbnail and image
assessment features with:

```sh
psql -d presto -v ON_ERROR_STOP=1 --single-transaction -f schema/source-analysis-cleanup.sql
psql -d presto -v ON_ERROR_STOP=1 --single-transaction -f schema/source-thumbnail.sql
psql -d presto -v ON_ERROR_STOP=1 --single-transaction -f schema/image-assessment.sql
psql -d presto -v ON_ERROR_STOP=1 --single-transaction -f schema/source-image-classification.sql
psql -d presto -v ON_ERROR_STOP=1 --single-transaction -f schema/auto-fit.sql
psql -d presto -v ON_ERROR_STOP=1 --single-transaction -f schema/poster-attributes.sql
psql -d presto -v ON_ERROR_STOP=1 --single-transaction -f schema/graphic-placements.sql
psql -d presto -v ON_ERROR_STOP=1 --single-transaction -f schema/source-complexity.sql
psql -d presto -v ON_ERROR_STOP=1 --single-transaction -f schema/source-dpi.sql
psql -d presto -v ON_ERROR_STOP=1 --single-transaction -f schema/section-alias.sql
psql -d presto -v ON_ERROR_STOP=1 --single-transaction -f schema/section-qrcode.sql
psql -d presto -v ON_ERROR_STOP=1 --single-transaction -f schema/poster-downloads-cleanup.sql
psql -d presto -v ON_ERROR_STOP=1 --single-transaction -f schema/download-cooldown.sql
psql -d presto -v ON_ERROR_STOP=1 --single-transaction -f schema/sharing.sql
psql -d presto -v ON_ERROR_STOP=1 --single-transaction -f schema/review-resumption-cleanup.sql
psql -d presto -v ON_ERROR_STOP=1 --single-transaction -f schema/section-original.sql
```

The poster-attributes migration moves poster-wide editor settings from the
owner's `userposter.settings` into `poster.attributes` and removes those
duplicate keys from all user rows. Poster attributes are shared by all users
with access to that poster. It also initializes missing spacing and margin
attributes for existing posters; new posters receive the same defaults.

The QR-code section migration renames the legacy `future plans` enum value.
Apply it before deploying code that uses the `qrcode` section name. The poster
downloads cleanup removes the obsolete counter; individual downloads remain
recorded. The download cooldown migration adds the per-poster wait. The review
resumption cleanup repoints posters saved at the removed `/content/review` page
to `/content/evaluate`.

The section-original migration captures each existing non-whitespace section's
current content; earlier versions cannot be recovered by this migration. For new
or empty sections, `section.original` records the first non-whitespace stored
content, including HTML or graphics, and remains unchanged by subsequent edits.

After the feature migrations, add the foreign-key and query indexes without
wrapping the migration in a transaction:

```sh
psql -d presto -v ON_ERROR_STOP=1 -f schema/query-indexes.sql
```

The migration uses `CREATE INDEX CONCURRENTLY` so existing tables remain writable.
Runtime memory tables receive owner-column indexes when `KVStore` initializes;
the account table initializer also maintains its case-insensitive lookup indexes.
The lookup indexes are non-unique and do not change account uniqueness rules.
If an interrupted concurrent build leaves an invalid index, resolve it before
rerunning: `IF NOT EXISTS` does not repair invalid indexes.

Apply the graphic placements migration before deploying the updated editor. It
converts legacy placements in sections and auto-fit history to left, center, or
right; active auto-fit requests may need to be retried.

### Poster dimensions

On the dimensions page, choose units and orientation to browse sizes from
`stipulations/sizes.json`. Metric sizes are also available in millimeters
(10 mm per cm). Select a size or set the conference maximum, then use Continue
in Wikkit's log to proceed to template selection. You can also enter height x
width in Wikkit. Dimensions are checked against the poster and conference rules.
From the editor's Dimensions button, the page outlines the current size, units,
and orientation, including square sizes, and offers Return to Poster on the page
and in Wikkit. A successful change returns to the editor; the setup flow continues
to content upload. On the template page, no design is selected initially.
Select one to reveal Continue in Wikkit's log, or use Return on the page when
editing, to save it and proceed.
If the conference requires abstracts, only layouts with an abstract are offered.
If it explicitly allows abstracts, both sets are offered with a discouragement notice;
otherwise only layouts without abstracts are offered.
Template previews show sample content at a standard size for the poster's
orientation. They are rendered once at server start-up, so restart the server after
changing a layout template. Section labels are enlarged and use discretionary soft
hyphens to wrap at syllable boundaries in narrow sections.

The editor balances authors across the available header lines when the layout or
author font size changes.

Section headings can be renamed in content review or the layout editor. Names
are saved per poster, must not be blank, and appear in poster previews.

My posters shows thumbnails for both drafts and purchased posters in either
display mode. Click a purchased poster to open its read-only viewer, with the
site menubar, a scrollable poster, Zoom controls, and Back to posters. The
separate Print button still downloads its printable PDF.
Thumbnails refresh from the saved editor layout when My posters opens,
including shared and purchased posters, saved font sizes, and pane sizing.
The list shows each poster's assigned conference. For an editable draft with no
conference, **Set** asks Wikkit to find one; select a result and confirm with
**OK**, or choose **Cancel** to leave the poster unchanged.

### Poster auto-fit

`autoposter.autofit(pid, uid=uid)` runs the POLO native layout optimizer on an
isolated, authorized print preview. It searches pane sizing, supported section
boundaries, fonts, and graphic dimensions, without rewriting scientific text or
changing graphic placement. Feasible results are saved atomically; changed,
purchased, or noneditable posters are rejected. Infeasible results include
violations and have no patch or saved changes.

`autoposter.autoposter(pid, uid=uid)` first inserts suitable Results/Methods
graphics on that same preview, then optimizes and saves them with the layout.
Its snapshot includes upscaled sources created by that run, while other poster
changes during preparation or optimization invalidate the result.
Graphic selection halves the physical size until the first illegible size or
the minimum printed height (`GRAPHIC_MINIMUM_HEIGHT` pixels at
`PRINTED_IMAGE_DENSITY` DPI), retaining the last legible size. Graphics that
cannot fit at the minimum height are excluded.
It returns whether a feasible poster was saved. Server logs identify each
suitable graphic and its selection status, and record the selected graphic's
placement scores, recommendation, and fitted width (or failure).
After graphic assessments finish, Evaluate offers Continue to Optimization,
including when graphics are already evaluated or no graphics exist.
When `ENABLE_POLO` is `false` (case-insensitive), Evaluate skips
optimization and offers Continue to Poster, which opens the poster editor. If
unset or any other value, the optimization step remains enabled.
The dedicated `/content/optimize` page calls `autoposter()` through the
NDJSON endpoint `POST /content/optimize/{pid}`, then opens the poster layout editor.
Optimization errors offer both a retry and Continue to Poster for manual editing;
an infeasible result leaves the saved poster
unchanged and displays a warning before the layout editor.
Wikkit addresses the user by name and announces the major spell **Imagio Ipsum
altiore** on the optimization page. Live milestones describe preview preparation,
graphic selection, legibility checks, layout search, and validation/saving, with
a summary of the steps still to come. The final details show unmet constraints,
the number of layouts evaluated, and why the search stopped; errors identify
the failed stage and an actionable reason when available. Interrupted optimization
is not automatically restarted. Navigation preserves `from=template`.

The default policy uses 60% minimum section occupancy and POLO's 75-125% font
range. Graphic minimum widths are measured with the existing vision-legibility
check at physical print size; fixed QR codes and equations retain their sizes.
Resizable graphics are bounded by the poster dimensions, and legibility probes
stay within the 16-million-pixel simulation limit. If no tested size is legible
and a larger fitting size exceeds that limit, optimization reports the limit
rather than assuming the graphic is illegible.
Calls may supply `NativeSettings` and `Options` for explicit limits and budgets.
Searches default to 350 evaluations and a 120-second preview deadline.
The toolbar Auto-fit button calls `autofit` through `POST /magic/{pid}/optimize`.
It saves pending text, cancels background text-fit work without undoing applied
revisions, and prevents editing during optimization. Pending or failed sizing
and font saves must finish first. A successful optimization reloads the editor
to adopt the saved layout; failures and infeasible results leave editing
available without reloading. Ordinary editor changes do not trigger POLO.
Before toolbar optimization, Wikkit addresses the user by name and announces
**Imagio cantio perspicuitas** instead. Both announcements explain that the spell
ensures an effective, engaging poster, may take several minutes, and asks the
user to be patient and keep the browser window open while Wikkit works.

For HTML inspection, open `/layout/edit?suppress=true` (or `suppress=yes`) to
disable layout profiling, its warnings, and auto-fit until the page is reloaded
without that parameter. Content editing and saving remain available.

After profiling, the editor queues overflowing editable sections one at a time
and caches suggestions without changing the poster. The section context menu
applies a ready suggestion or moves a pending section to the front of the queue.
Background suggestions do not trigger a leave-page warning; unsaved text or
text saves still in progress do.
The section context menu requests these text-fit suggestions. If a section has
changed since its suggestion was made, the editor asks before overwriting it.
Literature Cited, Acknowledgements, and Additional Information are still checked
for overflow, but are never queued for auto-fit. Their Auto-fit, Resize graphics,
and Adjust text content actions ask the author to adjust the section manually.
After a suggestion is applied, that chosen revision is kept while remaining
suggestions are canceled and the updated poster is profiled again.

Overflow and oversized-graphic warnings use bright red outlines; underflow
warnings use yellow outlines. Flagged graphics also receive a pale red tint.
These editor-only indicators disappear when the next profile clears the warning.

An edit cancels the active queue and clears pending work. Applications from that
queue are undone newest-first before profiling and building a new queue. The
editor asks separately before undoing an application whose section has since
been edited. Declining preserves that section. Purchased posters cannot be changed.

Section text fitting uses `gpt-4o-mini` for shortening and clarity evaluation
(`OPENAI_API_KEY` required). It measures each candidate in Playwright and accepts
only non-overflowing revisions with a `good` or `excellent` clarity rating and no more
than `AUTOFIT_MINIMUM_WORD_PERCENTAGE` percent unused vertical space (default 15,
valid range 0-100). Each section has at most 12 fitting attempts; an impossible
fit retains its prior text and Wikkit suggests alternatives.
If a fitting revision receives a `fair` or `poor` clarity rating, auto-fit checks
other fitting candidates and uses any remaining attempts to generate alternatives
at the fitting target; it never accepts a revision below the clarity threshold.
Word targets guide the model rather than determining acceptance: a slightly
longer summary is still measured and clarity-checked. Output that does not
shorten the source is retried with a smaller target within the same attempt
limit; empty or excessively large output and changed formulas remain errors.

Sections with one inserted graphic are fitted as a whole: auto-fit searches the
graphic's width together with the text length, keeping the user's placement
(float left, float right, or centered) and the 2rem graphic margins in
`static/css/graphics.css`. The result must not overflow and must leave no more
than `AUTOFIT_MAXIMUM_EMPTY_PERCENTAGE` percent of the section empty (default 40);
among fitting candidates it prefers the original text, a larger graphic, and
occupancy near `AUTOFIT_TARGET_OCCUPIED_PERCENTAGE` (default 82). A graphic is
never shrunk below the size whose shorter side subtends `GRAPHIC_MIN_VISUAL_ANGLE`
degrees (default 5) at `GRAPHIC_VIEWING_DISTANCE` inches (default 36), about
3.1 printed inches; enlargement stops at `GRAPHICS_SAFE_DPI` unless that minimum
requires more. Sections with several graphics, or whose container cannot hold a
discernible graphic, are left for manual adjustment. Text-only sections that are
more than the maximum empty percentage use a longer cached sizing when one fits,
otherwise the original section text, shortened again only as needed; new content
is never invented. Profiles list these sections in `sparse_sections`, and they
join the auto-fit queue with `overflowing_sections`.

The repeatable [auto-fit migration](schema/auto-fit.sql) must be applied before
deployment, using a database role that owns the table. It also upgrades an empty
legacy `sizings` table; existing metadata-only rows must be backfilled or archived
first. Reapply it to existing auto-fit installations to make fitting applications
cascade when their sizing is deleted, so auto-fit history cannot block poster
deletion. When the migration is applied by another role, grant the application's
database role `SELECT`, `INSERT`, and `UPDATE` on `sizings`, `fitting_runs`, and
`fitting_applications`, and `USAGE` on the `sizings_sizing_id_seq` and
`fitting_applications_application_id_seq` sequences.
`sizings` stores accepted revision HTML, actual word counts,
full-length source text, source hashes, and timestamped versions. Each accepted
adjustment has its own sizing ID, even when its source and length match an
earlier adjustment. The endpoint returns these IDs and source hashes by section
in `sizings`. Repeated
auto-fit uses the preserved source, while edited text starts a new source lineage.
Cached revisions are rendered and evaluated again before reuse. A suggestion is
stored only if the saved poster, sections, and layout settings remain unchanged
and its queue has not been cancelled. The queue-aware JSON endpoints are
`POST /magic/{pid}/auto-fit/start`, `POST /magic/{pid}/auto-fit` with `run_id`,
`POST /magic/{pid}/auto-fit/apply`, and `POST /magic/{pid}/auto-fit/cancel`.
The original auto-fit endpoint without `run_id` still applies revisions directly.
Application and rollback compare saved section contents under a database lock.
Pending editor changes are saved before rollback or application.
Content flushing waits for follow-up saves, and a failed cancellation is reported
without blocking subsequent cancellation attempts. Gutter resizing saves on
release rather than during a held drag, so intermediate positions do not trigger
new profiling and auto-fit queues.

The graphics evaluation page reuses current assessments for Materials and Methods
and Results. It screens graphics before reporting the evaluation count and
estimated time. Only pending graphics that pass both thresholds are sent for
evaluation; rejected graphics are shown
as unsuitable without an assessment. When finished, it offers to continue on the
page and in Wikkit; either proceeds to optimization or the poster editor.
`/content/evaluate` is its own resumption page: returning after
an interruption reuses current assessments and finishes the remaining graphics.
Each image evaluation is recorded in `assessment` for its Materials and Methods
and Results sections, including criteria, supported elements, limitations, and
suggested improvements, linked to the image source; the conference is optional.
Interrupted connections are retried automatically twice before offering a manual
retry; saved assessments are reused on each attempt.
Raster source images and extracted raster assets are scored using blurred Canny
edge density with an area penalty; the score is stored in `source.complexity`.
During `/content/extract`, uploaded and document-extracted raster images are
trimmed to their nontransparent content, or, if opaque, to content differing
from a color shared by at least three corners (20 levels of per-channel
tolerance). Uniform or fully transparent images remain unchanged. Uploaded
images are replaced by the cropped version; SVG assets remain vector and are
not cropped. Already-extracted sources are not reprocessed.
Known horizontal image density is stored in `source.dpi` in dots per inch:
uploads use embedded metadata, and extracted PDF regions use their effective
render density. Density is nullable for images without a known physical size
and for vector sources. The migration does not backfill existing sources or
recalculate their stored scores.
`IMAGE_COMPLEXITY_THRESHOLD` defaults to `0.5` and
`IMAGE_COMPLEXITY_PENALTY_POWER` defaults to `0.15`; scores strictly above the
threshold are omitted from the editor's suggested graphics. Threshold changes
apply immediately to stored scores; penalty-power changes affect newly processed
images. Existing placed graphics remain editable.
Saving or resizing a placed graphic checks poster ownership and section/type
restrictions, not its current assessment rating; text saves can make assessments
stale. The Materials and Methods/Results insertion picker also accepts a
previously suitable assessment, with an out-of-date notice when the poster has
changed. The evaluation page still requires current assessments.
Known-density raster images are downsampled, never upsampled, to
`IMAGE_COMPLEXITY_REFERENCE_DPI` (default `144`) before complexity scoring.
Images without known density retain their original pixels.
Legibility uses the image density to infer physical width; absent density falls
back to `DIAGRAM_LEGIBILITY_DISPLAY_DPI` (default `96`). Extracted images with
known physical size are evaluated at their source width multiplied by
`DIAGRAM_LEGIBILITY_SOURCE_MAGNIFICATION` (default `1.5`).
During poster evaluation, images with legibility scores below
`DIAGRAM_LEGIBILITY_THRESHOLD` (default `0.95`) are also marked unsuitable, with
the score and threshold shown as the reason. Complexity remains a maximum-score
check: scores above `IMAGE_COMPLEXITY_THRESHOLD` make the image unsuitable.
Classified charts are normalized and stored as PNG images. For a classified
math-expression image, each extracted LaTeX expression is stored in `source.text`
on its own child source record, while the original image remains available.
For arXiv papers, formulas use the paper's own LaTeX instead (see
`arxiv_latex.py`). A PDF is recognized by an arXiv download's filename
(`2611.17820v1.pdf`) or the `arXiv:` stamp on its first page. Its source is
downloaded from `https://arxiv.org/e-print/<id>`, display equations are read
with the paper's macros expanded, and each is matched to the formula region
whose printed glyphs it resembles (a region may be a whole equation or one row
of an aligned one). Matches that MathJax renders cleanly are stored as
`arxiv-math-expression-1.tex` children of the formula image, take precedence over
LaTeX from image evaluation, and keep the image classified as a math expression.
Anything else (no source, no match) falls back to evaluation as before. Set
`ARXIV_LATEX=false` to turn this off.
Extracted and saved formulas are rendered with MathJax in source listings, the
Source graphics panel during section review, and
poster content; editing and saving poster sections preserves the original LaTeX.
Overflowing math graphics smoothly return to their top-left scroll position
after five seconds without further scrolling. The return uses a 600ms animation
with jQuery-style swing easing; interacting with the graphic interrupts it.

In the layout editor, select a section and use Image to choose from that
poster's sources. Methods and Results offer supported graphics rated at least
`significantly` in either assessed section, ordered by type and section
assessment; over-complex raster images are omitted. Abstract, Introduction, and
Conclusion offer math expressions. Literature Cited, Acknowledgements, and
the QR-code input do not accept graphics. Additional Information accepts a
single locally generated QR code; replacing it updates the stored source and
section together.

Click an inserted graphic to show its resize handles and Move control. Drag the
graphic itself or its Move control to position it in the text, and use the
alignment controls to choose left, center, or right. Placement uses document
flow and floats rather than anchoring to the physical section boundary.
Raster graphics warn when their effective resolution drops
below 150 DPI. Selected graphics can be cut or copied and pasted into another
compatible section of the same poster. Charts currently use their stored PNGs,
not reconstructed Chart.js data. Auto-fit can arrange one graphic per section;
sections with multiple graphics require manual adjustment.

The current draft's stored PNG thumbnail appears in both List and Large
thumbnails views. Opening the poster list refreshes it when the poster or its
sources are newer. Thumbnails preserve the saved poster aspect ratio inside a
640 x 640 PNG on a contrasting gray background, without stretching or cropping.
Both display modes use square thumbnail containers. Previews include wrapping
author lists and themed section borders.

Printable PDFs restore the selected template's saved geometry and manual gutter
adjustments, including column, row, and section sizes. They retain the editor's
font set, font sizing, and Google Fonts stylesheet; export requires access to
Google Fonts and reports a rendering error rather than downloading a PDF with
failed font loads. The selected dimensions are the trim size; PDFs include a
quarter-inch bleed on every side, crop marks outside the bleed, and PDF trim and
bleed boxes. Artwork extends into the bleed and will be cut at the crop marks.
Print saves the draft and opens `/account/download` for purchase confirmation.
Choose an active global plan or a plan for the selected poster's conference on
`/wikkit/pricing`; eligible users can apply a
valid coupon. Plan checkout is a **test placeholder** and collects no payment.
It grants poster credits, one of which is consumed when a draft is purchased.
Purchased posters remain downloadable while retained on the server.
Existing databases must apply `schema/pricing.sql` and
`schema/plan-checkout-payload.sql` through the migration runner.
`POST /system/unprint` with `{}` reverses the selected owned poster's purchase,
restores its credit, and retains download history and cooldowns.
After each download, the same poster has a random cooldown of 1 through
`PRINT_INTERVAL` minutes (default 1). Wikkit reports the remaining wait and,
when `PRINT_INTERVAL` is below `PRINT_INTERVAL_THRESHOLD` (default 3), the
ready time in UTC. Apply `schema/download-cooldown.sql` before deploying this
change; existing download records do not impose a new cooldown.

- Poppler (`pdftocairo`) for importing vector figures from PDFs
- Playwright browser binaries installed

# To Do's

Create a .env file in the project root:

```env
APPLICATION_NAME="Poster Alchemy"
DATABASE_URL=postgresql://localhost/poster
SECRET_KEY=replace-with-a-random-secret
SHARING_ENCRYPTION_KEY=
PUBLIC_BASE_URL=
MAIL_BACKEND=console
MAIL_FROM=wikkit@localhost
SMTP_HOST=localhost
SMTP_PORT=25
SMTP_USERNAME=
SMTP_PASSWORD=
SMTP_SECURITY=none
MULTIPLE_SERVERS=FALSE
MULTIUSER_TIMEOUT=300
MEMORYSTORE_REDIS_URL=
SESSION_BACKEND=redis
REDIS_URL=redis://localhost:6379/0
SERVER_HOST=0.0.0.0
SERVER_PORT=8000
SESSION_MAX_AGE=600
POSTER_UPLOAD_MAX_MB=32

# Optional AI features
OPENAI_API_KEY=
OPENAI_POSTER_MODEL=gpt-4.1
OPENAI_EMBEDDING_MODEL=text-embedding-3-small

# Optional autocomplete tuning
AUTOCOMPLETE_VECTOR_CANDIDATE_MULTIPLIER=5
AUTOCOMPLETE_VECTOR_CANDIDATE_MIN=25
AUTOCOMPLETE_MERGE_METHOD=rrf
AUTOCOMPLETE_MERGE_RRF_K=60
AUTOCOMPLETE_MERGE_FTS_WEIGHT=1
AUTOCOMPLETE_MERGE_VECTOR_WEIGHT=1
```

`MAIL_BACKEND=console` logs messages instead of sending them. To deliver email,
configure `MAIL_BACKEND=smtp`, `MAIL_FROM`, and the SMTP settings; `SMTP_SECURITY`
accepts `none`, `starttls`, or `ssl`. Set `PUBLIC_BASE_URL` to the public
application URL for links in outbound email. `SHARING_ENCRYPTION_KEY` is
a Fernet key. Generate one with
`bin/python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())'`
and keep it in the untracked `.env` file or your deployment's secret manager.
All application instances must use the same key. Changing it invalidates
outstanding invitation links; never put the actual key in the tracked `ENV` template.

For local account testing without email delivery, set `MAIL_BACKEND=console` and
explicitly enable `SYSTEM_VERIFY_ENABLED=true`. After registering, open
`http://localhost:8000/system/verify?username=USERNAME` in the same browser
(adjust the port as needed). This confirms a pending account and signs it in.
The route requires a direct localhost connection and server-side sessions; it
is disabled by default. Never enable it in production: anyone with local access
can verify and sign in as a pending account.

## Shared posters and edit leases

Apply `schema/sharing.sql` before deploying shared-poster support. It preserves
existing sharing timestamps, adds invitation messages and editor privileges,
and installs the shared authorization predicate.

Owners manage access at `/posters/sharing?pid=PID`, also available through Share
on the poster list and editor toolbar. Invitations accept multiple addresses,
a message, an expiration time, and view/edit privileges. `/posters/share`
creates and emails one encrypted invitation per recipient. The link opens
`/poster/share`, which requires the invited, email-verified account. New users
register and confirm their address before acceptance. Invitation expiration
does not expire accepted access. Drag recipients between the two sorted lists
(or use their move buttons) to change view/edit privileges.

Shared drafts do not count toward the recipient's one-owned-draft limit.
Purchased posters remain read-only. Only owners can manage sharing, delete,
purchase, reverse purchases, or download the print-ready PDF. Shared editors
modify the poster's common layout settings, not a separate private layout.

Before editing, a user must acquire the poster's PID/UID lease. Other editors
receive HTTP 423 while that lease is held; viewing remains available.
`MULTIUSER_TIMEOUT` is the lease lifetime in seconds (default 300).
Requests by the lease holder refresh it; long-running editing requests keep
it alive until they finish. Idle WebSockets do not keep an edit lease alive.
Expired leases can be acquired by another editor, and subsequent saves from
the previous editor must reacquire the lease.

With `MULTIPLE_SERVERS=FALSE`, an `asyncio.Lock` guards a process-local
`cachetools.TLRUCache`. Set `MULTIPLE_SERVERS=TRUE` or `YES` whenever more than
one container **or worker process** handles requests. In that mode,
`MEMORYSTORE_REDIS_URL` must point to a shared Google Memorystore for Redis
instance (use `rediss://` with in-transit encryption). Atomic Redis scripts
validate and refresh leases; Redis failures return HTTP 503 rather than
falling back to process-local locks. The legacy spelling `MULTPLE_SERVERS`
is accepted only when `MULTIPLE_SERVERS` is absent.

Run the focused sharing tests with isolated PostgreSQL schemas and Redis:

```sh
POSTERS_TEST_DATABASE_URL=postgresql://localhost/presto \
TEST_REDIS_URL=redis://localhost:6379/15 bin/python -m unittest tests.test_sharing
```

## Server-side sessions

After sign-in, one owned unpurchased poster is selected and opened at
`/layout/edit`; multiple owned unpurchased posters open `/posters/list`.
Shared posters do not count toward this choice, and a pending sharing invitation
continues first. With no owned unpurchased posters, the existing workflow resume
behavior is retained. Users can create and manage any number of unpurchased and
purchased posters from the poster list.

Sessions use Redis 7 or newer. Start Redis before the application and set
`SECRET_KEY` to a random secret of at least 32 bytes. `REDIS_URL` defaults to
`redis://localhost:6379/0`; use a private, access-controlled Redis service in
production. Redis keys use the `presto:session:` prefix and expire automatically.
Signed payloads retain the existing server-side chatbot memory and optimistic
concurrency checks. Redis failures fail requests rather than falling back to
PostgreSQL or accepting an unverified session.

`SESSION_MAX_AGE` (seconds, default 600) is an inactivity timeout: normal HTTP
requests renew it. `/system/timecheck` validates the HttpOnly session cookie and
returns `remaining_seconds`, `expires_at` (Unix seconds), and the display `name`
without renewing or creating a session by default. A timecheck marked with
`X-Session-Activity: 1` renews a live session after mouse movement, clicking,
touching, or a key press. Missing/expired sessions redirect to
`/account/signout`. Both `/account/signout` forms show Wikkit's personalized
expiry notice, clear session cookies, and do not start a new session.
Wikkit waits locally for the `login` button, which opens `/account/signin` just
like the page's sign-in link, without reconnecting the expired session.

Pages poll every minute and schedule five- and two-minute Wikkit warnings only
in the respective (5, 7) and (2, 4) minute windows. Repeated polls never reset
warnings for the same expiration; real activity starts a new expiration cycle.
The deadline is rechecked before redirecting, to honor renewal in another tab.

`SESSION_COOKIE_SECURE=true` is the default and requires HTTPS. Only local HTTP
development should set it to `false`. `SESSION_BACKEND=none` explicitly disables
sessions; `auto` enables Redis when `SECRET_KEY` or `REDIS_URL` is configured.
The old `postgres` backend is no longer supported. Deployment invalidates old
PostgreSQL sessions; users must sign in again. The unused `chatbot_session` table
can be dropped after deployment; no user or poster data is migrated.

Run session integration tests against an isolated Redis database:

```sh
TEST_REDIS_URL=redis://localhost:6379/15 bin/python -m unittest tests.test_sessions
node --test tests/sessions.test.js
```

## Test suites

From the repository root, run `bin/python -m pytest` and
`node --test tests/*.test.js`. PostgreSQL and Redis integration tests require
dedicated test services and explicit test URLs; the paid end-to-end test is
also opt-in. See the relevant test modules for their requirements.
