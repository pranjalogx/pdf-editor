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

Run locally:
    pip install -r requirements.txt
    streamlit run app.py
"""

import base64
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
# fields it actually has, and what to use as the background color if the
# app can't auto-detect a fill behind the text (see _detect_background_fill).

TEMPLATES = {
    "cora_science": {
        "display_name": "Cora Science",
        "match_text": "cora science",
        "fields": {
            "Client": {"label": "Client:", "lines": 1},
            "Attention": {"label": "Attention:", "lines": 1},
            "Address": {"label": "Address:", "lines": 2},
        },
        "fallback_bg": (1, 1, 1),          # white page background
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
        "fallback_bg": (0.298, 0.2235, 0.3098),  # dark purple header band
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
    "fallback_bg": (1, 1, 1),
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
    (None, None) if no usable, fully-covering embedded font was found.
    """
    target = _normalize_font_name(font_name)
    if not target:
        return None, None

    exact_matches = []
    partial_matches = []

    for f in page.get_fonts(full=True):
        xref, ext, ftype, base_name, ref_name, encoding = f[:6]
        if ext == "n/a":
            continue  # not actually embedded — nothing to extract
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
                return fontbuffer, extracted_ext
        except Exception:
            continue

    return None, None


def _resolve_fallback_font(flags):
    is_bold = bool(flags & FLAG_BOLD)
    is_italic = bool(flags & FLAG_ITALIC)
    return _HELV_VARIANTS[(is_bold, is_italic)]


def _detect_background_fill(page, rect, fallback):
    """
    Find the smallest filled drawing (rectangle/path) that contains `rect`,
    and return its fill color — so redacting text sitting on a colored
    banner (e.g. Cambium's dark purple header) restores that color instead
    of leaving a white patch. Falls back to `fallback` if nothing is found.
    """
    try:
        drawings = page.get_drawings()
    except Exception:
        drawings = []

    cx = (rect.x0 + rect.x1) / 2
    cy = (rect.y0 + rect.y1) / 2

    best_fill, best_area = None, None
    for d in drawings:
        fill = d.get("fill")
        if not fill:
            continue
        r = d.get("rect")
        if r is None:
            continue
        if r.x0 <= cx <= r.x1 and r.y0 <= cy <= r.y1:
            area = abs(r.width * r.height)
            if best_area is None or area < best_area:
                best_area, best_fill = area, fill

    return best_fill if best_fill is not None else fallback


# A sampled area whose pixels vary less than this (0-255 scale, per-channel
# standard deviation) is treated as a flat color rather than a texture.
FLAT_BACKGROUND_STD_THRESHOLD = 2.0


def _measure_pixmap_flatness(pix, threshold=FLAT_BACKGROUND_STD_THRESHOLD):
    """
    Decide whether a sampled area is a flat color rather than a pattern,
    and if flat, report its exact average color.

    A flat area needs no image patch — a flat fill reproduces it exactly —
    and pasting an image over it can only introduce visible seams. Using
    the measured average color (rather than the template's assumed color)
    makes that fill an exact match even when the two differ slightly.

    Returns (is_flat, rgb_tuple_or_None) with rgb components in 0-1 range.
    On failure returns (True, None), erring toward the safer no-patch path.
    """
    try:
        import numpy as np
        from PIL import Image

        img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
        arr = np.asarray(img, dtype=np.float32).reshape(-1, 3)
        # Per-channel spread across the sampled area; a pattern shows up as
        # meaningful variation in at least one channel.
        if float(arr.std(axis=0).max()) >= threshold:
            return False, None
        mean = arr.mean(axis=0) / 255.0
        return True, (float(mean[0]), float(mean[1]), float(mean[2]))
    except Exception:
        return True, None


def _capture_background_patch(page, rect, page_width, page_height, zoom=4, feather_px=6):
    """
    Some templates (e.g. Cambium's header) have a decorative pattern behind
    the text rather than a flat color, which a flat-color redaction would
    otherwise erase, leaving a visible flat patch. This tries several
    same-size spots near `rect` (right, left, below, above — whichever is
    genuinely clear of other text/content) and samples whatever pattern is
    there to use as a textured replacement. The sampled patch has its edges
    feathered (faded via alpha) so it blends into the surrounding fill
    gradually rather than leaving a hard rectangular seam.

    Crucially, a patch is only returned for a genuinely TEXTURED background.
    On a flat background (e.g. a plain white Cora Science page) the flat
    redaction fill is already a perfect match, so pasting an image there
    would only add faint grey edges where the pasted image meets the page.
    In that case this returns None and the caller relies on the flat fill.

    Returns (patch_png_or_None, flat_rgb_or_None):
      - textured area  -> (png bytes, None)
      - flat area      -> (None, exact sampled colour) so the caller can
                          fill with a perfect match instead of a guess
      - nothing usable -> (None, None), caller keeps its own fallback
    """
    gap = 25
    w, h = rect.width, rect.height
    candidates = [
        fitz.Rect(rect.x1 + gap, rect.y0, rect.x1 + gap + w, rect.y1),   # right
        fitz.Rect(rect.x0 - gap - w, rect.y0, rect.x0 - gap, rect.y1),   # left
        fitz.Rect(rect.x0, rect.y1 + gap * 0.3, rect.x1, rect.y1 + gap * 0.3 + h),  # below
        fitz.Rect(rect.x0, rect.y0 - gap * 0.3 - h, rect.x1, rect.y0 - gap * 0.3),  # above
    ]

    for cand in candidates:
        if cand.x0 < 0 or cand.x1 > page_width or cand.y0 < 0 or cand.y1 > page_height:
            continue
        try:
            if page.get_text("words", clip=cand):
                continue  # not clear of other text — skip this spot
            pix = page.get_pixmap(clip=cand, matrix=fitz.Matrix(zoom, zoom))
            is_flat, flat_rgb = _measure_pixmap_flatness(pix)
            if is_flat:
                # Flat background: a flat fill is already seamless, so an
                # image patch here would only create edges.
                return None, flat_rgb
            return _feather_pixmap(pix, feather_px=feather_px), None
        except Exception:
            continue

    return None, None


def _feather_pixmap(pix, feather_px=6):
    """Convert a PyMuPDF Pixmap into feathered-edge PNG bytes (alpha fades
    to 0 at the border), so pasting it back over a redacted area blends
    smoothly instead of showing a hard rectangular edge."""
    from PIL import Image
    import numpy as np

    img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
    arr = np.array(img).astype(np.float32)
    h, w = arr.shape[:2]
    f = max(1, min(feather_px, h // 2, w // 2))

    alpha = np.full((h, w), 255.0, dtype=np.float32)
    ramp = np.linspace(0, 255, f)
    alpha[:f, :] = np.minimum(alpha[:f, :], ramp[:, None])
    alpha[-f:, :] = np.minimum(alpha[-f:, :], ramp[::-1][:, None])
    alpha[:, :f] = np.minimum(alpha[:, :f], ramp[None, :])
    alpha[:, -f:] = np.minimum(alpha[:, -f:], ramp[::-1][None, :])

    rgba = np.dstack([arr, alpha]).astype(np.uint8)
    out_img = Image.fromarray(rgba, "RGBA")
    buf = io.BytesIO()
    out_img.save(buf, format="PNG")
    return buf.getvalue()


def replace_labeled_field(page, label, new_lines, right_boundary_fraction, fallback_bg):
    """
    Find `label` (e.g. "Client:") on the page, redact whatever value text
    follows it (same line, plus additional wrapped lines if new_lines has
    more than one entry), and stamp in new_lines instead — reusing the
    original font, size, color, and background fill.

    new_lines: list of strings. First entry replaces the same-line value.
               Additional entries replace subsequent line(s) below the label
               (used for a 2-line Address field).
    Returns True if the label was found and replaced.
    """
    hits = page.search_for(label)
    if not hits:
        return False
    label_rect = hits[0]

    page_width = page.rect.width
    page_height = page.rect.height
    right_x = page_width * right_boundary_fraction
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
        # Capture the original font/size/color/position/background BEFORE
        # redacting, since redaction removes the underlying text entirely.
        style = _capture_span_style(page, rect) or {}
        style["bg"] = _detect_background_fill(page, rect, fallback_bg)
        patch_png, flat_rgb = _capture_background_patch(
            page, rect, page_width, page_height
        )
        style["bg_patch"] = patch_png
        if flat_rgb is not None:
            # The area really is flat: use the colour measured from the page
            # itself, which matches exactly even if the template's assumed
            # colour is slightly off.
            style["bg"] = flat_rgb
        redact_rects.append(rect)
        styles.append(style)

    if not redact_rects:
        return False

    # Redact each region using ITS OWN detected background color (not a
    # single hardcoded white), so colored banners stay intact.
    for rect, style in zip(redact_rects, styles):
        page.add_redact_annot(rect, fill=style.get("bg", fallback_bg))
    page.apply_redactions()

    # If the background isn't a flat color (e.g. a decorative pattern
    # behind Cambium's header text), paste back a same-row swatch sampled
    # before redaction (feathered at the edges so it blends in), so the
    # texture isn't left as a flat patch.
    for rect, style in zip(redact_rects, styles):
        patch_png = style.get("bg_patch")
        if patch_png is not None:
            try:
                page.insert_image(rect, stream=patch_png)
            except Exception:
                pass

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
        fontbuffer, _ext = _get_embedded_font_buffer(page.parent, page, orig_font_name, text)
        if fontbuffer:
            # Reuse the exact original embedded font
            alias = "".join(ch for ch in orig_font_name if ch.isalnum()) or "origfont"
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
    doc, label, new_lines, right_boundary_fraction, fallback_bg, page_indices=None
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
            page, label, new_lines, right_boundary_fraction, fallback_bg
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
    fallback_bg = template_cfg["fallback_bg"]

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
            doc, field_cfg["label"], new_lines, right_frac, fallback_bg
        )

    # Custom fields: user-defined label/value pairs, single line, searched
    # (and replaced on) qualifying pages — not restricted to this
    # template's known column layout, since these can point at any field
    # on any lab's PDF (e.g. "Name:" in the Sample Information block).
    # Still uses THIS template's own detected background color as a
    # fallback (not a hardcoded white), so a custom field pointed at a
    # field that happens to sit on a colored banner (e.g. "Client:" on
    # Cambium) doesn't leave a wrong-colored patch. An optional page
    # filter avoids matching an unrelated same-named field elsewhere
    # (e.g. a signature "Name:" in an Authorization block).
    for label, value, pages_spec in custom_fields:
        page_indices = _parse_page_spec(pages_spec, len(doc))
        results[f'Custom "{label}"'] = replace_labeled_field_all_pages(
            doc,
            label,
            [value],
            right_boundary_fraction=1.0,
            fallback_bg=fallback_bg,
            page_indices=page_indices,
        )

    out = io.BytesIO()
    doc.save(out)
    doc.close()
    out.seek(0)
    return out.read(), results, template_key, template_cfg["display_name"]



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
    if not any_field_provided:
        st.info("No fields were entered, so nothing was changed. Fill in at least one field above.")
    else:
        edited_files = []       # list of (filename, bytes)
        total_changes = 0       # total successful field replacements, across all files

        for uf in uploaded_files:
            pdf_bytes = uf.read()
            try:
                new_bytes, results, template_key, template_name = edit_coa_pdf(
                    pdf_bytes,
                    new_client,
                    new_attention,
                    new_address1,
                    new_address2,
                    valid_custom_fields,
                )
            except Exception as e:
                st.error(f"❌ Failed to process **{uf.name}**: {e}")
                continue

            total_changes += sum(1 for ok in results.values() if ok)

            missed = [field for field, ok in results.items() if not ok]
            if missed:
                st.warning(
                    f"⚠️ In **{uf.name}** ({template_name}), could not locate "
                    f"field(s): {', '.join(missed)}. Those fields were left "
                    "unchanged."
                )

            template_note = template_name
            if template_key == "unknown":
                template_note += " — please double-check the output"

            out_name = uf.name.rsplit(".", 1)[0] + "_updated.pdf"
            edited_files.append((out_name, new_bytes))
            st.success(f"✅ Processed **{uf.name}**  ·  detected template: {template_note}")

        if edited_files:
            # Build the ZIP now and stash it in session_state — download
            # buttons trigger a rerun, and without this the results would
            # vanish the instant the button is clicked.
            zip_buf = io.BytesIO()
            with zipfile.ZipFile(zip_buf, "w") as zf:
                for name, data in edited_files:
                    zf.writestr(name, data)
            st.session_state["zip_bytes"] = zip_buf.getvalue()
            st.session_state["total_changes"] = total_changes

if st.session_state.get("zip_bytes"):
    st.divider()
    n = st.session_state["total_changes"]
    st.success(f"✅ {n} change{'s' if n != 1 else ''} applied")
    st.download_button(
        "⬇️ Download all as ZIP",
        data=st.session_state["zip_bytes"],
        file_name="updated_coas.zip",
        mime="application/zip",
    )
