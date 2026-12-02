# COA Customer Info Editor

A Streamlit app that overwrites customer-identifying fields (**Client
Name**, **Attention**, **Address**) on Certificate of Analysis PDFs — from
multiple lab templates (Cora Science, Cambium Analytica, more addable
later) — and lets you download the edited file(s). It can also combine each
batch's MIT and Micro reports into a single PDF named after the Lot Number,
so no separate merge website is needed.

## Recent fixes

- **Updates now take effect straight away.** The app remembers what it
  read from each uploaded PDF to stay fast, and Streamlit kept those
  results in memory across code updates, so a re-uploaded file could still
  be judged by the previous version's rules. Cached results are now tied
  to the app's code, so an update discards them automatically.
- **Page order now follows one simple rule:** the report whose first test
  parameter is "Mitragynine" goes first. This also fixes the "couldn't be
  identified as MIT or Micro" warning on In-Process reports that include a
  Total Coliforms test (e.g. lot 0003762).
- **MIT + Micro reports are now combined automatically.** Upload both
  reports for each batch (any file names, any order, several batches at
  once). The app reads each report's **Lot Number**, pairs the two reports
  that share it, puts the MIT (potency) report first and the Micro
  (microbial) report second, applies your field changes to every page, and
  names the result after the lot, e.g. `SF016.pdf`. A "Files that will be
  created" table shows the pairing before you click Apply, and warnings
  appear if a report has no partner, two reports of the same kind share a
  lot, or a report can't be identified. Each file can now also be
  downloaded on its own, besides the ZIP. Untick the "Combine…" box to
  edit each upload separately as before.
- **No more outline/box around edited fields.** Edited values used to show
  a faint rectangle around them in Chrome, Preview and Acrobat. That's
  because the app painted a fill colour and pasted a copied image of the
  background over each old value, and viewers draw the edges of those
  pasted images slightly differently from the rest of the page. Now the
  app removes only the old text and paints nothing, so whatever the lab
  drew behind it (plain white on Cora Science, the patterned purple banner
  on Cambium) stays exactly as it was. Edited fields now look just like the
  untouched ones, e.g. the Testing Facility block.
- **Same font on every page.** Each page of a PDF can carry its own
  partial copy of a font, with only the letters that page used. The app
  now looks for a copy that has all the needed letters across the whole
  document, not just the current page. It also keeps each copy separate,
  so repeated blocks (e.g. page 4 of a Cora report) no longer switch to
  Helvetica or drop a letter. Helvetica is now only used for a letter the
  lab's PDF doesn't contain anywhere.
- **Cambium background pattern (superseded).** The earlier approach of
  copying a nearby piece of the pattern has been replaced by the fix
  above: the real background is never touched, so nothing needs
  copying.
- **Font matching is now more robust.** Previously, if the exact embedded
  font couldn't be matched by name, the app silently fell back to a plain
  Helvetica substitute — which looked subtly different from fonts like
  Calibri or ProximaNova. Font matching now ignores PDF subset prefixes
  (e.g. `ABCDEF+`) and case, and falls back only if the real font genuinely
  can't be found or loaded — so replaced text reliably matches the
  original font.
- **Dedicated login screen.** A centered logo + "PDF Editor" appear above
  the password field before anything else in the app is shown; the same
  branding (centered, larger) appears atop the main app after logging in.
- **Green accent color.** Streamlit's default accent is red — buttons,
  focused input borders, etc. This is now a green sampled from the logo
  (set in `.streamlit/config.toml`), so it matches the brand instead.
- **Custom fields are now collapsible.** "Custom fields (optional)" is a
  collapsed section by default (click to expand) instead of always-visible
  fields, and no longer shows Streamlit's automatic anchor-link icon.
- **Font glyph coverage is now verified before reusing a font.** Some PDFs
  embed a font that's subsetted down to only the characters the original
  page happened to use — e.g. if the original text never used a capital
  "K", that font file has no "K" glyph at all. Reusing it for new text
  needing that letter silently dropped it. The app now checks that a
  candidate font actually covers every character in the new text before
  reusing it, falling back to a safe substitute otherwise.
- **Custom fields can now be limited to specific pages.** If a label (e.g.
  "Name:") appears more than once in a document for different things (a
  Sample Information field vs. an unrelated Authorization/signature field),
  each custom field now has an optional **Pages** box — e.g. `1,3,5`,
  `1-4`, or `odd`/`even` — so it only touches the occurrences you mean.
  Leave it blank to search the whole document as before.

## How it works

Instead of hardcoding the old text to find-and-replace (which would break
every week when the old value changes), the app:

1. Locates the field **labels** ("Client:", "Attention:", "Address:")
   **on every page of the PDF** — some reports repeat these fields on more
   than one page (e.g. page 1 and page 3), and all occurrences get updated.
2. Reads whatever text currently sits to the right of (and, for Address,
   below) each label.
3. Removes that old text (really deleting it, not just covering it
   up) without painting anything over it, so the background stays exactly
   as the lab made it. Then it writes your new text in the same spot.

This means it keeps working automatically each week without any code
changes, as long as the label text and general layout stay the same.

## Password

The app is protected by a password: **`Super.Easy`**

Whoever opens the link will need to type this in before they can see or use
anything. Nothing is shown until the correct password is entered.

### Changing the password later
You don't need to edit the code. On Streamlit Community Cloud:
1. Go to your app's page, click the **⋮** menu → **Settings** → **Secrets**
2. Add:
   ```
   APP_PASSWORD = "your-new-password"
   ```
3. Save — the app restarts automatically with the new password.

If no `APP_PASSWORD` secret is set, it falls back to `Super.Easy`.

## Files in this folder

```
coa_app/
├── app.py
├── requirements.txt
├── .streamlit/
│   └── config.toml     <- theme color (green accent instead of Streamlit's default red)
├── assets/
│   └── logo.png        <- Super Organics logo shown next to the title
└── README.md
```

When uploading to GitHub, make sure to also create the `.streamlit` and
`assets` folders and upload their files inside them (drag-and-drop the
whole folder, or use "Add file → Upload files" and type the folder name
into the path box, e.g. `.streamlit/config.toml`). Folder names are
case-sensitive on GitHub/Streamlit Cloud — `.streamlit` and `assets` must
be lowercase exactly as shown. If either file is missing, the app still
works — it just falls back to Streamlit's default red accent color, and/or
shows the title without a logo.

## Setup

```bash
pip install -r requirements.txt
streamlit run app.py
```

This opens the app in your browser (usually `http://localhost:8501`).

## Usage

1. Fill in whichever fields you need to change — **everything is optional**.
   Client Name and Attention sit side by side; Address Line 1 / Line 2
   underneath.
2. Fill in Custom Fields if needed (see below).
3. Upload the PDFs: for each batch, both the MIT and the Micro report as
   you received them. Several batches can go in one upload, as long as
   they're all for the same client (the fields above apply to every file).
4. Check the **Files that will be created** table: one row per batch,
   e.g. `SF016.pdf` = MIT `I24130…` → Micro `I24349…`.
5. Click **Apply Changes**.
6. Download everything with **Download all as ZIP**, or each file with its
   own button.

### Combining MIT + Micro reports
- Reports are paired by the **Lot Number** printed on them (Cora Science's
  "Lot Number:", Cambium's "Batch/Lot Code:"), not by file name, so the
  lab's file names (`I24130_CoA_rev00.pdf`) or your own (`WMT003 - In
  Process.pdf`) both work.
- **Order rule:** the report whose **first test parameter is
  "Mitragynine"** (the MIT / In-Process report) goes first; the other
  report follows. Micro reports start with "Total Aerobic Plate Count", so
  they always come second.
- If no report — or more than one — for a lot starts with Mitragynine
  (e.g. a kava-only product, or two revisions of the same report), the
  upload order is kept and a warning asks you to check the page order.
- The combined file is named `<Lot Number>.pdf`.
- If a report's partner wasn't uploaded, it's still edited and saved as
  `<Lot Number>.pdf` on its own, with a warning.
- To edit files individually instead (named `<original name>_updated.pdf`),
  untick **Combine each lot's MIT + Micro reports…**.

### Built-in fields
Client Name, Attention, Address Line 1 / Line 2 — matched against each
template's known layout (see the table below).

### Custom fields
Two extra slots where you type the **exact label text** as it appears in
the PDF (e.g. `Name:`) and the new value to replace it with. Unlike the
built-in fields, custom fields:
- search **every page** of the PDF by default, not just page 1
- can be limited to specific pages via the **Pages** box — e.g. `1,3,5`,
  `1-4`, or `odd`/`even` — useful when the same label appears more than
  once for different things (e.g. a Sample Information "Name:" field vs.
  an unrelated Authorization/signature "Name:" field). Leave Pages blank
  to search the whole document.
- aren't restricted to a specific column, so they can match a label
  anywhere on the page
- only support a single-line value (not a 2-line field like Address)
- work on any template, since you're telling the app exactly what text to
  find

Both the label and value must be filled in for a custom field to be used —
if only one is filled, that field is skipped with a warning so you notice.

## Deploying so you don't have to run it locally

If you'd rather have a hosted link instead of running this on your machine
each time:

- Push this folder to a GitHub repo and deploy free on
  [Streamlit Community Cloud](https://streamlit.io/cloud) (a few clicks,
  no server management).
- Or run it internally on a small VM/Docker container if it needs to stay
  on your company network.

## Supported lab templates

The app auto-detects which lab issued the report (from text that's reliably
present in the PDF, like a footer disclaimer) and only touches fields that
actually exist on that template:

| Lab | Fields it updates | Notes |
|---|---|---|
| **Cora Science** | Client, Attention, Address (2 lines) | White page background |
| **Cambium Analytica** | Client only | Patterned purple header band. Only the old text is removed, so the banner behind it is never touched |
| Unrecognized template | Client, Attention, Address (best-effort) | Flagged in the app so you can double-check the result |

If you batch-upload a mix of Cora Science and Cambium PDFs together with all
four fields filled in, each file only gets the fields its own template
actually has — Attention/Address are silently skipped for Cambium files,
no error shown.

### Adding another lab later

Each lab is just one entry in the `TEMPLATES` dict at the top of `app.py`:
a snippet of text to recognize it by, which fields it has, and where its
Customer Info column ends. No background colour is needed, and no other
code changes are needed.

## Notes / limitations

- Assumes the Customer Information fields, wherever they repeat, use the
  **same column layout** each time (both Cora Science and Cambium
  Analytica templates keep the same left-column position on every page
  they appear on). If a lab ever places the same field in a different
  column on a later page, that occurrence may need its own boundary rule —
  let me know and I can add it.
- If a label can't be found (e.g. a differently formatted PDF), the app
  will warn you which field it skipped rather than silently failing.
- **Font, size, color, and position are preserved automatically.** Before
  redacting each field, the app reads the exact font, size, color, and
  baseline position of the existing text. When possible it re-embeds and
  reuses the *exact* original font file; if that specific font can't be
  extracted, it falls back to the closest Helvetica match while still
  preserving bold/italic styling. Nothing about layout/style needs to be
  configured manually.
- If a new lab's template changes its label wording or layout, the label
  search will still work as long as the label strings themselves don't
  change; otherwise add/adjust its entry in `TEMPLATES`.
