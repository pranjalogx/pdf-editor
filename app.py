"""
COA Customer Info Editor
-------------------------
Streamlit app to overwrite customer-identifying fields (Client Name,
Attention, Address) on Certificate of Analysis PDFs from multiple lab
templates (Cora Science, Cambium Analytica, ...), for one or many files at
once. Each lab's template is auto-detected, and only the fields that
actually exist on that template are updated, using that template's own
layout/background so formatting never bleeds from one lab's style into
another's.

It can also combine each batch's MIT and Micro reports (paired by the Lot
Number printed on them) into one PDF named after the lot, MIT first.

Run locally:
    pip install -r requirements.txt
    streamlit run app.py
"""

import base64
import hashlib
import io
import os
import re
import zipfile

import fitz  # PyMuPDF
import streamlit as st

st.set_page_config(page_title="Super Organics - PDF Editor", layout="centered")

# ---------------------------------------------------------------------------
# Branding: logo + "PDF Editor" (typewriter-style font)
# ---------------------------------------------------------------------------
# Shown on both the login screen (larger, centered) and the main app header
# (smaller, left-aligned) — see render_login_screen() / render_main_header()
# below, called after the password check further down.

_LOGO_PATH = os.path.join(os.path.dirname(__file__), "assets", "logo.png")


def _logo_data_uri(path):
    try:
        with open(path, "rb") as f:
            encoded = base64.b64encode(f.read()).decode()
        return f"data:image/png;base64,{encoded}"
    except FileNotFoundError:
        return None


_logo_uri = _logo_data_uri(_LOGO_PATH)

st.markdown(
    "<style>@import url('https://fonts.googleapis.com/css2?family=Special+Elite&display=swap');</style>",
    unsafe_allow_html=True,
)


def _logo_img_html(height_px):
    if not _logo_uri:
        return ""
    return f'<img src="{_logo_uri}" alt="Super Organics logo" style="height:{height_px}px;" />'


def render_login_brand():
    """Larger, centered logo + 'PDF Editor' — shown above the password box."""
    st.markdown(
        f"""
        <div style="display:flex; flex-direction:column; align-items:center;
                    text-align:center; padding:1.5rem 0 0.5rem;">
            {_logo_img_html(130)}
            <p style="font-family:'Special Elite', monospace; font-size:20px;
                      color:var(--text-secondary, #666); margin:14px 0 0;">PDF Editor</p>
        </div>
        """,
        unsafe_allow_html=True,
    )


def render_main_header():
    """Larger, centered logo + 'PDF Editor' — shown atop the main app."""
    st.markdown(
        f"""
        <div style="display:flex; flex-direction:column; align-items:center;
                    text-align:center; margin-bottom:1rem;">
            {_logo_img_html(100)}
            <p style="font-family:'Special Elite', monospace; font-size:17px;
                      color:var(--text-secondary, #666); margin:10px 0 0;">PDF Editor</p>
        </div>
        """,
        unsafe_allow_html=True,
    )


# ---------------------------------------------------------------------------
# Password protection
# ---------------------------------------------------------------------------
# The default password is "Super.Easy". To change it without editing this
# file, set a secret called APP_PASSWORD (Streamlit Community Cloud: app
# settings -> Secrets; locally: a .streamlit/secrets.toml file with
# APP_PASSWORD = "your-new-password"). That secret, if set, always wins over
# the hardcoded default below.

DEFAULT_APP_PASSWORD = "Super.Easy"


def is_authenticated():
    return bool(st.session_state.get("password_correct"))


def render_login_screen():
    """Dedicated login screen: brand block + password field + submit button.
    Nothing about the rest of the app is shown until this succeeds."""
    render_login_brand()

    with st.form("login_form"):
        pwd = st.text_input("Password", type="password")
        submitted = st.form_submit_button("Unlock Editor", type="primary")

    if submitted:
        correct = st.secrets.get("APP_PASSWORD", DEFAULT_APP_PASSWORD)
        if pwd == correct:
            st.session_state["password_correct"] = True
            st.rerun()
        else:
            st.session_state["password_correct"] = False

    if st.session_state.get("password_correct") is False:
        st.error("😕 Incorrect password")


if not is_authenticated():
    render_login_screen()
    st.stop()

render_main_header()


# ---------------------------------------------------------------------------
# Lab template configuration
# ---------------------------------------------------------------------------
# Add a new lab by adding an entry here: how to recognize it (a snippet of
# plain text that's reliably present, e.g. from a footer disclaimer), which
# fields it actually has, and how far right its Customer Info column runs.
# No background colour is needed: only the old text is removed, so whatever
# the lab drew behind it is left untouched (see _remove_text_only).

TEMPLATES = {
    "cora_science": {
        "display_name": "Cora Science",
        "match_text": "cora science",
        "fields": {
            "Client": {"label": "Client:", "lines": 1},
            "Attention": {"label": "Attention:", "lines": 1},
            "Address": {"label": "Address:", "lines": 2},
        },
        "right_boundary_fraction": 0.5,    # Customer Info column ends ~mid-page
    },
    "cambium": {
        "display_name": "Cambium Analytica",
        "match_text": "cambium",
        "fields": {
            "Client": {"label": "Client:", "lines": 1},
            # Attention/Address don't exist on this template — deliberately
            # left out so they're never attempted even if the user fills
            # those boxes in for a batch that mixes labs.
        },
        "right_boundary_fraction": 0.5,
    },
}

GENERIC_TEMPLATE = {
    "display_name": "Unrecognized template (generic)",
    "match_text": None,
    "fields": {
        "Client": {"label": "Client:", "lines": 1},
        "Attention": {"label": "Attention:", "lines": 1},
        "Address": {"label": "Address:", "lines": 2},
    },
    "right_boundary_fraction": 0.5,
}


def detect_template(first_page_text):
    """Identify which lab template a PDF uses from its page-1 text."""
    lowered = first_page_text.lower()
    for key, cfg in TEMPLATES.items():
        if cfg["match_text"] in lowered:
            return key, cfg
    return "unknown", GENERIC_TEMPLATE


# ---------------------------------------------------------------------------
# Core PDF editing logic
# ---------------------------------------------------------------------------

LABEL_VALUE_GAP = 2             # small pixel gap after the label text
FALLBACK_FONT_SIZE = 9
FALLBACK_FONT_NAME = "helv"

# PyMuPDF span "flags" bit values (see PyMuPDF docs on get_text("dict"))
FLAG_ITALIC = 2
FLAG_BOLD = 16

# Base-14 Helvetica-family fallback fonts, keyed by (bold, italic)
_HELV_VARIANTS = {
    (False, False): "helv",
    (True, False): "hebo",
    (False, True): "heit",
    (True, True): "hebi",
}


def _line_words(words, y0, y1, x_min, x_max):
    """Return words whose vertical center falls within [y0, y1] and whose
    x0 is within [x_min, x_max)."""
    matches = []
    for w in words:
        wx0, wy0, wx1, wy1, text = w[0], w[1], w[2], w[3], w[4]
        cy = (wy0 + wy1) / 2
        if y0 - 1 <= cy <= y1 + 1 and x_min <= wx0 < x_max:
            matches.append(w)
    return matches


def _int_to_rgb(color_int):
    r = ((color_int >> 16) & 255) / 255
    g = ((color_int >> 8) & 255) / 255
    b = (color_int & 255) / 255
    return (r, g, b)


def _capture_span_style(page, rect):
    """
    Read the font, size, color, and exact baseline origin of the text
    currently sitting inside `rect`, BEFORE it gets redacted. Returns a
    dict, or None if nothing found.
    """
    text_dict = page.get_text("dict", clip=rect)
    for block in text_dict.get("blocks", []):
        for line in block.get("lines", []):
            for span in line.get("spans", []):
                return {
                    "font": span.get("font", ""),
                    "size": span.get("size", FALLBACK_FONT_SIZE),
                    "color": _int_to_rgb(span.get("color", 0)),
                    "flags": span.get("flags", 0),
                    "origin": span.get("origin", (rect.x0, rect.y1 - 2)),
                }
    return None


_SUBSET_PREFIX_RE = re.compile(r"^[A-Z]{6}\+")


def _normalize_font_name(name):
    """Strip a PDF subset prefix (e.g. 'ABCDEF+') and normalize case, so
    'ABCDEF+ProximaNova-Regular' and 'ProximaNova-Regular' are recognized
    as the same font."""
    if not name:
        return ""
    return _SUBSET_PREFIX_RE.sub("", name).strip().lower()


def _font_covers_text(fontbuffer, text):
    """
    Check whether every non-space character in `text` actually has a glyph
    in this font file. Reused embedded fonts are often subsetted down to
    only the characters the ORIGINAL page happened to use — e.g. if the
    original text never used a capital "K", the font file literally has no
    "K" glyph, and silently drops it if we reuse that font for new text
    that needs one. Returns True only if every character is covered.
    """
    try:
        from fontTools.ttLib import TTFont

        tt = TTFont(io.BytesIO(fontbuffer), lazy=True, fontNumber=0)
        cmap = tt.getBestCmap()
        if not cmap:
            return False
        return all(ord(ch) in cmap for ch in text if not ch.isspace())
    except Exception:
        # If we can't verify coverage, don't risk using a possibly-broken
        # font — treat it as unsupported so the caller falls back safely.
        return False


def _get_embedded_font_buffer(doc, page, font_name, required_text):
    """
    Try to pull the exact embedded font file used for `font_name` on this
    page, so the replacement text can reuse the identical font rather than
    a lookalike substitute. Matching is done loosely (ignoring subset
    prefixes and case, and falling back to a partial match) since PyMuPDF
    doesn't always report font names identically between get_text('dict')
    spans and get_fonts(). Crucially, a candidate is only used if it
    actually contains a glyph for every character in `required_text` —
    otherwise reusing a subsetted font could silently drop letters it
    never happened to need originally. Returns (fontbuffer, ext) or
    Returns (fontbuffer, ext, xref), or (None, None, None) if no usable,
    fully-covering embedded font was found.
    """
    target = _normalize_font_name(font_name)
    if not target:
        return None, None, None

    exact_matches = []
    partial_matches = []
    seen = set()

    # Look at this page's fonts first, then every other page's. Each page
    # of a PDF can carry its own subset of the same font, containing only
    # the letters that page happened to use — so the copy on (say) page 4
    # may lack a "W" that the copy on page 1 has. Searching the whole
    # document finds a copy that covers the new text, instead of falling
    # back to Helvetica on some pages and not others.
    other_pages = [p for p in doc if p.number != page.number]
    for pg in [page] + other_pages:
        for f in pg.get_fonts(full=True):
            xref, ext, ftype, base_name, ref_name, encoding = f[:6]
            if ext == "n/a" or xref in seen:
                continue  # not embedded, or already considered
            seen.add(xref)
            norm_base = _normalize_font_name(base_name)
            norm_ref = _normalize_font_name(ref_name)
            if target == norm_base or target == norm_ref:
                exact_matches.append(xref)
            elif target in norm_base or norm_base in target:
                partial_matches.append(xref)

    for xref in exact_matches + partial_matches:
        try:
            extracted = doc.extract_font(xref)
            fontbuffer = extracted[3] if len(extracted) > 3 else None
            extracted_ext = extracted[1] if len(extracted) > 1 else None
            if fontbuffer and _font_covers_text(fontbuffer, required_text):
                return fontbuffer, extracted_ext, xref
        except Exception:
            continue

    return None, None, None


def _resolve_fallback_font(flags):
    is_bold = bool(flags & FLAG_BOLD)
    is_italic = bool(flags & FLAG_ITALIC)
    return _HELV_VARIANTS[(is_bold, is_italic)]


def _remove_text_only(page, rects):
    """
    Remove the old value text inside each rect WITHOUT painting anything
    over it. The redaction has no fill colour, and images / vector graphics
    underneath are explicitly left untouched, so whatever sits behind the
    text (plain white on Cora Science, the patterned purple banner on
    Cambium, ...) stays exactly as the lab drew it. Only the glyphs go.

    Earlier versions painted a fill colour and pasted a sampled background
    image over each field. PDF viewers (Chrome, Preview, Acrobat) draw the
    edges of those pasted images slightly differently from the page around
    them, which showed up as a faint outline/box around every edited field.
    Not painting anything at all removes that problem at the source.
    """
    for rect in rects:
        page.add_redact_annot(rect, fill=False, cross_out=False)
    page.apply_redactions(
        images=fitz.PDF_REDACT_IMAGE_NONE,
        graphics=fitz.PDF_REDACT_LINE_ART_NONE,
        text=fitz.PDF_REDACT_TEXT_REMOVE,
    )


def replace_labeled_field(page, label, new_lines, right_boundary_fraction):
    """
    Find `label` (e.g. "Client:") on the page, redact whatever value text
    follows it (same line, plus additional wrapped lines if new_lines has
    more than one entry), and stamp in new_lines instead — reusing the
    original font, size and color, and leaving the background untouched.

    new_lines: list of strings. First entry replaces the same-line value.
               Additional entries replace subsequent line(s) below the label
               (used for a 2-line Address field).
    Returns True if the label was found and replaced.
    """
    hits = page.search_for(label)
    if not hits:
        return False
    label_rect = hits[0]

    right_x = page.rect.width * right_boundary_fraction
    words = page.get_text("words")

    line_height = label_rect.height + 2  # approx spacing between lines
    redact_rects = []
    styles = []

    for i, _ in enumerate(new_lines):
        y0 = label_rect.y0 + line_height * i
        y1 = label_rect.y1 + line_height * i
        x_start = label_rect.x1 + LABEL_VALUE_GAP if i == 0 else label_rect.x0
        found = _line_words(words, y0, y1, x_start, right_x)
        if not found:
            continue
        rect = fitz.Rect(
            min(w[0] for w in found),
            min(w[1] for w in found),
            max(w[2] for w in found),
            max(w[3] for w in found),
        )
        # Capture the original font/size/color/position BEFORE
        # redacting, since redaction removes the underlying text entirely.
        style = _capture_span_style(page, rect) or {}
        redact_rects.append(rect)
        styles.append(style)

    if not redact_rects:
        return False

    # Remove only the old text; the background underneath is left as-is.
    _remove_text_only(page, redact_rects)

    # Stamp in the new text, reusing the original font/size/color/position
    for rect, style, text in zip(redact_rects, styles, new_lines):
        if not text:
            continue

        size = style.get("size", FALLBACK_FONT_SIZE)
        color = style.get("color", (0, 0, 0))
        origin = style.get("origin", (rect.x0, rect.y1 - 2))
        orig_font_name = style.get("font", "")
        flags = style.get("flags", 0)

        use_font = None
        fontbuffer, _ext, font_xref = _get_embedded_font_buffer(
            page.parent, page, orig_font_name, text
        )
        if fontbuffer:
            # Reuse the exact original embedded font. The alias includes the
            # source font's xref: different pages carry different subsets of
            # the same font, and if two of them were inserted on one page
            # under the same name, the PDF would silently reuse the first
            # one for both — dropping letters only the second one has.
            base_alias = "".join(ch for ch in orig_font_name if ch.isalnum()) or "origfont"
            alias = f"{base_alias}{font_xref}"
            try:
                page.insert_font(fontname=alias, fontbuffer=fontbuffer)
                use_font = alias
            except Exception:
                use_font = None
        if not use_font:
            # Fall back to the closest base-14 match, preserving bold/italic
            use_font = _resolve_fallback_font(flags)

        page.insert_text(
            origin, text, fontsize=size, fontname=use_font, color=color
        )

    return True


def _parse_page_spec(spec, num_pages):
    """
    Parse a user-provided page filter for a custom field — e.g. '1,3,5',
    '1-4', 'odd', 'even', or blank (all pages) — into a set of 0-indexed
    page numbers. This exists so a custom field aimed at one recurring
    section (e.g. 'Name:' in Sample Information, appearing on pages
    1, 3, 5 of a merged PDF) doesn't also match an unrelated field that
    happens to share the same label elsewhere (e.g. 'Name:' in an
    Authorization/signature block on pages 2, 4, 6). Invalid or
    out-of-range entries are ignored rather than raising.
    """
    spec = (spec or "").strip().lower()
    if not spec:
        return set(range(num_pages))
    if spec == "odd":
        return {i for i in range(num_pages) if (i + 1) % 2 == 1}
    if spec == "even":
        return {i for i in range(num_pages) if (i + 1) % 2 == 0}

    pages = set()
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            bounds = part.split("-", 1)
            try:
                start, end = int(bounds[0]), int(bounds[1])
            except ValueError:
                continue
            for p in range(start, end + 1):
                if 1 <= p <= num_pages:
                    pages.add(p - 1)
        else:
            try:
                p = int(part)
            except ValueError:
                continue
            if 1 <= p <= num_pages:
                pages.add(p - 1)
    return pages


def replace_labeled_field_all_pages(
    doc, label, new_lines, right_boundary_fraction, page_indices=None
):
    """
    Scan pages of the document for `label`, and apply the replacement on
    every qualifying page where it's found — e.g. the same
    Client/Attention/Address block repeated on page 1 and page 3 of some
    reports. `page_indices`, if given, restricts the search to just those
    0-indexed pages (used by custom fields to avoid matching an unrelated
    same-named field elsewhere in the document); None means every page.
    Returns True if found and replaced on at least one qualifying page.
    """
    found_any = False
    for i, page in enumerate(doc):
        if page_indices is not None and i not in page_indices:
            continue
        found = replace_labeled_field(
            page, label, new_lines, right_boundary_fraction
        )
        found_any = found_any or found
    return found_any


def edit_coa_pdf(
    pdf_bytes, client_name, attention, address_line1, address_line2, custom_fields
):
    """Apply field replacements across every page of the PDF. `custom_fields`
    is a list of (label, value, pages_spec) tuples — label/value already
    validated as non-empty; pages_spec is a raw string like '1,3,5' or ''
    for all pages. Returns (new_pdf_bytes, results_dict, template_key,
    template_display_name)."""
    doc = fitz.open(stream=pdf_bytes, filetype="pdf")

    # Template is identified from page 1's text (footer/branding text is
    # reliably there), even though the fields themselves may repeat on
    # other pages too.
    template_key, template_cfg = detect_template(doc[0].get_text())
    available_fields = template_cfg["fields"]
    right_frac = template_cfg["right_boundary_fraction"]

    requested = {
        "Client": client_name,
        "Attention": attention,
        "Address": [address_line1, address_line2] if (address_line1 or address_line2) else None,
    }

    results = {}
    for field_name, value in requested.items():
        if not value:
            continue
        if field_name not in available_fields:
            # This template doesn't have this field at all (e.g. Cambium
            # has no Attention/Address) — silently skip, no false warning.
            continue
        field_cfg = available_fields[field_name]
        new_lines = value if isinstance(value, list) else [value]
        # Trim/pad to the number of lines this template's field actually has
        new_lines = (new_lines + [""] * field_cfg["lines"])[: field_cfg["lines"]]
        results[field_name] = replace_labeled_field_all_pages(
            doc, field_cfg["label"], new_lines, right_frac
        )

    # Custom fields: user-defined label/value pairs, single line, searched
    # (and replaced on) qualifying pages — not restricted to this
    # template's known column layout, since these can point at any field
    # on any lab's PDF (e.g. "Name:" in the Sample Information block).
    # Like the built-in fields, only the old text is removed, so a custom
    # field on a coloured banner (e.g. "Client:" on Cambium) keeps its
    # background exactly as it was. An optional page
    # filter avoids matching an unrelated same-named field elsewhere
    # (e.g. a signature "Name:" in an Authorization block).
    for label, value, pages_spec in custom_fields:
        page_indices = _parse_page_spec(pages_spec, len(doc))
        results[f'Custom "{label}"'] = replace_labeled_field_all_pages(
            doc,
            label,
            [value],
            right_boundary_fraction=1.0,
            page_indices=page_indices,
        )

    out = io.BytesIO()
    doc.save(out)
    doc.close()
    out.seek(0)
    return out.read(), results, template_key, template_cfg["display_name"]


# ---------------------------------------------------------------------------
# Combining MIT + Micro reports
# ---------------------------------------------------------------------------
# Each batch usually arrives as two separate PDFs from the lab: an MIT
# (potency) report and a Micro (microbial) report. Both show the same Lot
# Number, which is how they're paired up. In the combined file the MIT
# report always comes first, and the file is named after the Lot Number
# (e.g. SF016.pdf) — replacing the manual merge step on a separate website.

# Label text that precedes the lot/batch code on each lab's template.
LOT_LABELS = ("Lot Number:", "Batch/Lot Code:")

# Ordering rule for a combined file: the report whose FIRST test parameter
# is "Mitragynine" (the MIT / In-Process report) goes first; the other
# report(s) follow in upload order. If no report — or more than one —
# starts with Mitragynine, the upload order is kept and a warning asks you
# to check the page order.
FIRST_FILE_PARAMETER = "Mitragynine"

# Only used to label files in the "Files that will be created" table.
MICRO_MARKERS = ("Microbial Examination",)


def _words_after_label(page, labels):
    """Return the words printed to the right of the first of `labels` found
    on this page (same line, left to right), or an empty list."""
    words = page.get_text("words")
    for label in labels:
        hits = page.search_for(label)
        if not hits:
            continue
        label_rect = hits[0]
        same_line = _line_words(
            words, label_rect.y0, label_rect.y1, label_rect.x1, page.rect.width
        )
        if same_line:
            same_line.sort(key=lambda w: w[0])
            return [w[4].strip() for w in same_line if w[4].strip()]
    return []


def _find_lot_number(page):
    """Return the lot/batch code printed after a known label, or None."""
    found = _words_after_label(page, LOT_LABELS)
    return found[0] if found else None


def _first_parameter(doc):
    """Return the first test parameter listed in the report (the first row
    under the first "PARAMETER" column heading, e.g. "Mitragynine" or
    "Total Aerobic Plate Count"), or None if there's no such table."""
    for page in doc:
        words = page.get_text("words")
        headers = [w for w in words if w[4] == "PARAMETER"]
        if not headers:
            continue
        header = min(headers, key=lambda w: (w[1], w[0]))
        # The parameter column ends where the next heading on that line
        # (e.g. "SPECIFICATION") begins.
        next_heads = [
            w for w in words
            if abs(w[1] - header[1]) < 2 and w[0] > header[2]
        ]
        col_end = min((w[0] for w in next_heads), default=page.rect.width)
        below = [
            w for w in words
            if w[1] > header[3] + 1 and w[0] < col_end
        ]
        if not below:
            continue
        top = min(w[1] for w in below)
        row = sorted((w for w in below if abs(w[1] - top) < 2), key=lambda w: w[0])
        return " ".join(w[4] for w in row).strip() or None
    return None


def read_report_info(pdf_bytes):
    """Work out a report's Lot Number, its first test parameter, and a label
    for the preview table. Returns {"lot", "first_param", "kind"} where
    kind is "MIT" (first parameter is Mitragynine), "Micro" or "Other"."""
    doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    try:
        lot = _find_lot_number(doc[0]) if len(doc) else None
        first_param = _first_parameter(doc)
        text = "\n".join(page.get_text() for page in doc)
    finally:
        doc.close()

    if first_param and first_param.startswith(FIRST_FILE_PARAMETER):
        kind = "MIT"
    elif any(m in text for m in MICRO_MARKERS):
        kind = "Micro"
    else:
        kind = "Other"
    return {"lot": lot, "first_param": first_param, "kind": kind}


def merge_pdfs(pdf_bytes_list):
    """Join several PDFs into one, in the order given."""
    merged = fitz.open()
    for pdf_bytes in pdf_bytes_list:
        src = fitz.open(stream=pdf_bytes, filetype="pdf")
        merged.insert_pdf(src)
        src.close()
    out = merged.tobytes(garbage=1, deflate=True)
    merged.close()
    return out


def _safe_filename(text):
    cleaned = re.sub(r'[\\/:*?"<>|]+', "-", text).strip(" .")
    return cleaned or "report"


def plan_outputs(files, combine):
    """
    Decide which output PDFs to produce from the uploaded files.

    files:   list of dicts with "name", "lot", "kind" (one per upload).
    combine: when True, reports sharing a Lot Number are merged into one
             PDF named "<Lot>.pdf", MIT first. When False, every file is
             processed on its own, as before ("<name>_updated.pdf").

    Returns a list of {"out_name", "members" (indexes into files, in
    merge order), "notes" (list of warnings to show)}.
    """
    groups = []
    if combine:
        by_lot = {}
        for i, f in enumerate(files):
            if f["lot"]:
                by_lot.setdefault(f["lot"].upper(), []).append(i)
            else:
                groups.append({
                    "lot": None,
                    "members": [i],
                    "notes": ["No Lot Number found, so it was processed on its own."],
                })
        for lot_key, members in by_lot.items():
            # The report whose first parameter is Mitragynine goes first;
            # everything else keeps its upload order.
            starts_mit = [i for i in members if files[i]["kind"] == "MIT"]
            notes = []
            if len(members) == 1:
                notes.append("No matching MIT/Micro report for this lot was uploaded, so it was saved on its own.")
            elif len(starts_mit) == 1:
                members = starts_mit + [i for i in members if i not in starts_mit]
            else:
                found = "no report starts" if not starts_mit else f"{len(starts_mit)} reports start"
                notes.append(
                    f"Couldn't tell which report goes first ({found} with "
                    f"{FIRST_FILE_PARAMETER}), so the upload order was kept. "
                    "Please check the page order."
                )
            if len(members) > 2:
                notes.append(
                    f"{len(members)} reports share this lot. They were all "
                    "combined. Check that this is intended."
                )
            groups.append({
                "lot": files[members[0]]["lot"],
                "members": members,
                "notes": notes,
            })
    else:
        groups = [{"lot": None, "members": [i], "notes": []} for i in range(len(files))]

    used = set()
    for g in groups:
        if combine and g["lot"]:
            base = _safe_filename(g["lot"])
        else:
            base = files[g["members"][0]]["name"].rsplit(".", 1)[0] + "_updated"
        name, n = f"{base}.pdf", 2
        while name.lower() in used:
            name, n = f"{base} ({n}).pdf", n + 1
        used.add(name.lower())
        g["out_name"] = name
    return groups



# ---------------------------------------------------------------------------
# Streamlit UI
# ---------------------------------------------------------------------------

st.caption(
    "Fill in only what you need to change. Fields that don't exist on a "
    "given lab's template (e.g. Attention/Address on Cambium reports) are "
    "automatically skipped for that file."
)

row1a, row1b = st.columns(2)
with row1a:
    new_client = st.text_input("Client Name")
with row1b:
    new_attention = st.text_input("Attention")

row2a, row2b = st.columns(2)
with row2a:
    new_address1 = st.text_input("Address Line 1")
with row2b:
    new_address2 = st.text_input("Address Line 2")

with st.expander("Custom fields (optional)", expanded=False):
    st.caption(
        "Type the exact label text as it appears in the PDF (e.g. 'Name:'), "
        "and the new value to put in its place. Works on any template — "
        "handy for one-off fields the options above don't cover, like the "
        "'Name:' field in a Cora Science Sample Information block. If that "
        "label also appears elsewhere for something else (e.g. a signature "
        "'Name:' field), use Pages to target just the ones you mean — "
        "e.g. '1,3,5', a range like '1-4', or 'odd'/'even'. Leave Pages "
        "blank to search the whole document."
    )
    custom_field_inputs = []
    for i in (1, 2):
        c1, c2, c3 = st.columns([2, 2, 1])
        with c1:
            lbl = st.text_input(f"Custom Field {i} — label to find", key=f"custom_label_{i}")
        with c2:
            val = st.text_input(f"Custom Field {i} — new value", key=f"custom_value_{i}")
        with c3:
            pages = st.text_input(
                f"Pages", key=f"custom_pages_{i}", placeholder="all"
            )
        custom_field_inputs.append((lbl.strip(), val.strip(), pages.strip()))

uploaded_files = st.file_uploader(
    "Upload PDF(s)", type=["pdf"], accept_multiple_files=True
)

combine_reports = st.checkbox(
    "Combine each lot's MIT + Micro reports into one PDF (MIT first), named by Lot Number",
    value=True,
    help="Upload both reports for each batch, in any order and with any file "
    "names. Reports showing the same Lot Number are joined into one file "
    "such as SF016.pdf. Several batches can be uploaded at once. Untick to "
    "edit each uploaded file on its own, as before.",
)


# A fingerprint of this file's code. It's part of the cache key below, so
# whenever the app is updated, results cached by the previous version are
# ignored instead of being reused (Streamlit keeps its cache in memory
# across code updates, so an old rule's answers could otherwise linger).
try:
    with open(__file__, "rb") as _f:
        _CODE_VERSION = hashlib.sha1(_f.read()).hexdigest()
except Exception:
    _CODE_VERSION = "unknown"


@st.cache_data(show_spinner=False)
def _cached_report_info(pdf_bytes, code_version):
    return read_report_info(pdf_bytes)


file_infos = []
for uf in uploaded_files or []:
    try:
        info = _cached_report_info(uf.getvalue(), _CODE_VERSION)
    except Exception:
        info = {"lot": None, "kind": "Other"}
    file_infos.append({"name": uf.name, **info})

output_plan = plan_outputs(file_infos, combine_reports) if file_infos else []

if output_plan and combine_reports:
    st.markdown("**Files that will be created**")
    st.dataframe(
        [
            {
                "Output file": g["out_name"],
                "Combined from (in order)": "  →  ".join(
                    f"{file_infos[i]['kind']}: {file_infos[i]['name']}" for i in g["members"]
                ),
                "Check": "⚠️ " + " ".join(g["notes"]) if g["notes"] else "✓",
            }
            for g in output_plan
        ],
        hide_index=True,
        use_container_width=True,
    )

apply_clicked = st.button("Apply Changes", type="primary", disabled=not uploaded_files)

if apply_clicked:
    # Validate custom fields: both label and value must be filled to use one.
    valid_custom_fields = []
    for i, (lbl, val, pages) in enumerate(custom_field_inputs, start=1):
        if lbl and val:
            valid_custom_fields.append((lbl, val, pages))
        elif lbl or val:
            st.warning(
                f"⚠️ Custom Field {i} has only a label or only a value filled "
                "in — it needs both, so it will be skipped."
            )

    any_field_provided = bool(
        new_client or new_attention or new_address1 or new_address2 or valid_custom_fields
    )
    any_merge = any(len(g["members"]) > 1 for g in output_plan)
    if not any_field_provided and not any_merge:
        st.info("No fields were entered, so nothing was changed. Fill in at least one field above.")
    else:
        if not any_field_provided:
            st.info("No fields were entered, so the reports were only combined, not edited.")
        edited_files = []       # list of (filename, bytes)
        total_changes = 0       # total successful field replacements, across all files
        file_bytes = [uf.getvalue() for uf in uploaded_files]

        for g in output_plan:
            member_names = [file_infos[i]["name"] for i in g["members"]]
            label = ", ".join(member_names)
            try:
                if len(g["members"]) > 1:
                    source = merge_pdfs([file_bytes[i] for i in g["members"]])
                else:
                    source = file_bytes[g["members"][0]]
                new_bytes, results, template_key, template_name = edit_coa_pdf(
                    source,
                    new_client,
                    new_attention,
                    new_address1,
                    new_address2,
                    valid_custom_fields,
                )
            except Exception as e:
                st.error(f"❌ Failed to process **{label}**: {e}")
                continue

            total_changes += sum(1 for ok in results.values() if ok)

            missed = [field for field, ok in results.items() if not ok]
            if missed:
                st.warning(
                    f"⚠️ In **{g['out_name']}** ({template_name}), could not locate "
                    f"field(s): {', '.join(missed)}. Those fields were left "
                    "unchanged."
                )
            for note in g["notes"]:
                st.warning(f"⚠️ **{g['out_name']}**: {note}")

            template_note = template_name
            if template_key == "unknown":
                template_note += " — please double-check the output"

            edited_files.append((g["out_name"], new_bytes))
            if len(member_names) > 1:
                st.success(
                    f"✅ Created **{g['out_name']}** from {len(member_names)} reports "
                    f"({' → '.join(file_infos[i]['kind'] for i in g['members'])})  ·  "
                    f"detected template: {template_note}"
                )
            else:
                st.success(f"✅ Processed **{label}** → **{g['out_name']}**  ·  detected template: {template_note}")

        if edited_files:
            # Build the ZIP now and stash everything in session_state —
            # download buttons trigger a rerun, and without this the results
            # would vanish the instant a button is clicked.
            zip_buf = io.BytesIO()
            with zipfile.ZipFile(zip_buf, "w") as zf:
                for name, data in edited_files:
                    zf.writestr(name, data)
            st.session_state["zip_bytes"] = zip_buf.getvalue()
            st.session_state["edited_files"] = edited_files
            st.session_state["total_changes"] = total_changes

if st.session_state.get("zip_bytes"):
    st.divider()
    n = st.session_state["total_changes"]
    files_out = st.session_state.get("edited_files", [])
    st.success(
        f"✅ {len(files_out)} file{'s' if len(files_out) != 1 else ''} ready  ·  "
        f"{n} change{'s' if n != 1 else ''} applied"
    )
    st.download_button(
        "⬇️ Download all as ZIP",
        data=st.session_state["zip_bytes"],
        file_name="updated_coas.zip",
        mime="application/zip",
        type="primary",
    )
    if len(files_out) > 1:
        st.caption("Or download individual files:")
    if files_out:
        for name, data in files_out:
            st.download_button(
                f"⬇️ {name}",
                data=data,
                file_name=name,
                mime="application/pdf",
                key=f"dl_{name}",
            )
