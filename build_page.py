r"""Turn content/potential_flow.ipynb into the site's front page.

    python build_page.py dist/index.html

How it works:
  1. Every code cell is run here, in order (page/live.py), so the page opens
     with all text, maths and plots already in place.
  2. The page (page/page.js, page/worker.js) then loads Python in the browser and runs the same
     cells again, so sliders and editable cells can rerun code live.

What readers see is set by comments in a code cell. At its top (several can be stacked):
  (nothing)                    code shown, then its output
  # page:hide                  output only, no code
  # page:fold                  code folded behind a "Code" toggle
  # page:edit                  code in an editor with a Run button
  # page:edit rerun=2          ...Run also reruns the next 2 code cells
  # page:rerun=2               for a cell with sliders: rerun only the next 2
                               cells when a slider moves (default: all below)
Anywhere in a cell (the hidden code still runs):
  # page:hide-from             hide the code from here...
  # page:hide-to               ...to here (without it: to the end of the cell)
Anywhere in a cell, a slider for the variable on the next line:
  # page:slider (0.5, 5.0, 0.1)
  Vinf = 1                     (min, max, step); the value is where it starts
Headings fold: a markdown heading (## ...) folds everything below it, up to the
next heading of the same or a higher level. Sections start open; put
<!-- page:closed --> in the heading's cell to start it folded.
Inside a section the page has two columns: text (markdown cells) on the left,
code cells with their sliders and plots on the right, each next to the text
above it. Text with no code after it sits in one narrower column, centred on the page. On narrow screens
they stack into one column.
TikZ diagrams: a ```tikz fenced block in a markdown cell becomes a drawing on
the page (TikZJax compiles it in the browser). \usetikzlibrary{...} and
\usepackage{...} lines in the block are picked up; without a \begin{...} the
code is wrapped in a tikzpicture. Colab shows the code as it is.
Give a diagram a name with ```tikz {#name}; a link to it, [some words](#name),
then shows the diagram in a small popup when the reader hovers over the words
(and jumps to it when clicked). Colab shows a plain link.
```tikz {.wide-only} and ```tikz {.narrow-only} show a diagram only on wide screens or
only on phones (641 px is the line), so a wide drawing can have a stacked copy for phones.
Citations: [@key] or \cite{key} in a markdown cell, with the entry in
content/references.bib, becomes a numbered link like [1]; a References section
is added at the end (see citations.py). Colab shows the key as written.
Outputs are anything printed and Plotly figures (fig.show() or a figure on the
last line).
"""
import ast
import html
import json
import re
import sys
from pathlib import Path

import nbformat
import plotly
from nbconvert.filters.markdown_mistune import markdown2html_mistune
from pygments import highlight
from pygments.formatters import HtmlFormatter
from pygments.lexers import PythonLexer

ROOT = Path(__file__).parent
sys.path.insert(0, str(ROOT / "page"))
import live  # noqa: E402
from citations import Citations  # noqa: E402

NOTEBOOK = ROOT / "content" / "potential_flow.ipynb"
BIBLIOGRAPHY = ROOT / "content" / "references.bib"
NOTEBOOK_URL = "notebooks/index.html?path=potential_flow.ipynb"
PYODIDE_VERSION = "314.0.7"
TIKZJAX = "https://cdn.jsdelivr.net/npm/@drgrice1/tikzjax@1.0.0-beta24/dist/"
TIKZ_HEAD = (f'<link rel="stylesheet" href="{TIKZJAX}fonts.css">\n'
             f'  <script defer src="{TIKZJAX}tikzjax.js"></script>')
ALL = 1_000_000  # "rerun=all"



# ---- reading a cell's markers -------------------------------------------------

def read_first_line(src):
    """What the marker lines at the top of a cell ask for, e.g. "# page:edit rerun=2"
    -> {"edit": True, "rerun": 2}. Several can be stacked: "# page:rerun=1" then "# page:hide"."""
    opts = {}
    for line in src.strip().splitlines():
        line = line.strip()
        words = line.lstrip("#").strip().removeprefix("page:").split()
        if not line:
            continue
        if (not line.startswith("#") or not words or words[0] == "slider"
                or not all(w in ("hide", "fold", "edit") or w.startswith("rerun=") for w in words)):
            break  # code, a slider or an ordinary comment: the markers are over
        for word in words:
            if word.startswith("rerun="):
                n = word[len("rerun="):]
                if not (n == "all" or n.isdigit()):
                    raise SystemExit(f"'{line}': rerun= needs a number or 'all'")
                opts["rerun"] = ALL if n == "all" else int(n)
            else:
                opts[word] = True
    return opts


def read_sliders(src):
    """{name: (min, max, step, start value)} for the cell's "# page:slider" lines."""
    try:
        found = live.find_sliders(src)
    except (ValueError, SyntaxError) as err:
        raise SystemExit(f"slider: {err}")
    sliders = {}
    for name, (limits, value, _) in found.items():
        try:
            lo, hi, step = limits
            value = ast.literal_eval(value)
        except (ValueError, TypeError, SyntaxError):
            raise SystemExit(f"slider {name}: write '# page:slider (min, max, step)' above '{name} = number'")
        sliders[name] = (lo, hi, step, min(max(value, lo), hi))  # start inside the range
    return sliders


def shown_code(src):
    """The cell's code without the lines between "# page:hide-from" and "# page:hide-to"."""
    shown, hiding = [], False
    for line in src.splitlines():
        marker = line.replace(" ", "").strip()
        if marker == "#page:hide-from":
            hiding = True
        elif marker == "#page:hide-to":
            hiding = False
        elif not hiding:
            shown.append(line)
    return live.clean("\n".join(shown)).strip()


# ---- HTML pieces ---------------------------------------------------------------

LOADING = '<span class="status"><span class="spinner"></span>Loading Python</span>'


def html_outputs(outputs):
    parts = []
    for out in outputs:
        if out["type"] == "text":
            parts.append(f'<pre class="output">{html.escape(out["text"])}</pre>')
        elif out["type"] == "plot":
            fig = json.dumps(out["figure"]).replace("</", "<\\/")
            parts.append(f'<div class="plot"></div><script type="application/json" class="fig">{fig}</script>')
    return f'<div class="outputs">{"".join(parts)}</div>'


def html_code(code, folded):
    pretty = highlight(code, PythonLexer(), HtmlFormatter(cssclass="highlight"))
    return f'<details class="code"{"" if folded else " open"}><summary>Code</summary>{pretty}</details>'


def html_editor(code, rerun):
    return (f'<div class="editor loading" data-rerun="{rerun}">'
            f'<textarea spellcheck="false" disabled>{html.escape(code)}</textarea>'
            '<div class="bar"><button type="button" disabled>Run</button>' + LOADING +
            '<span class="hint">Edit the code, then Run (or Shift+Enter)</span></div></div>')


def html_sliders(sliders, rerun):
    rows = "".join(
        f'<label class="control"><span>{name}</span>'
        f'<input type="range" name="{name}" min="{lo}" max="{hi}" step="{step}" value="{value}" disabled>'
        f'<output>{value}</output></label>'
        for name, (lo, hi, step, value) in sliders.items())
    return f'<div class="sliders loading" data-rerun="{rerun}">{rows}{LOADING}</div>'


# ---- TikZ diagrams ------------------------------------------------------------

TIKZ_RE = re.compile(r"^```tikz[ \t]*(?:\{([^}\n]*)\})?[ \t]*\n(.*?)^```[ \t]*$", re.M | re.S)
# what may go between the braces: {#name}, {.wide-only}, {.narrow-only}, or a name and a class
TIKZ_ATTR_RE = re.compile(r"#([A-Za-z][\w-]*)|\.(wide-only|narrow-only)")
TIKZ_LIBRARY_RE = re.compile(r"^\s*\\usetikzlibrary\{([^}]*)\}\s*$", re.M)
TIKZ_PACKAGE_RE = re.compile(r"^\s*\\usepackage(?:\[([^\]]*)\])?\{([^}]*)\}\s*$", re.M)


def html_tikz(code, attrs_src=None):
    """A ```tikz block as a <script type="text/tikz">, which TikZJax turns into an SVG.
    A named block ({#name}) gets that id, so [words](#name) can point at it.
    {.wide-only} / {.narrow-only} show the diagram only on wide screens / phones (style.css),
    so a wide drawing can have a stacked version for phones."""
    name, classes = None, []
    for m in TIKZ_ATTR_RE.finditer(attrs_src or ""):
        if m.group(1):
            name = m.group(1)
        else:
            classes.append(m.group(2))
    libraries = [lib.strip() for m in TIKZ_LIBRARY_RE.finditer(code) for lib in m.group(1).split(",")]
    packages = {pkg.strip(): m.group(1) or "" for m in TIKZ_PACKAGE_RE.finditer(code)
                for pkg in m.group(2).split(",")}
    code = TIKZ_PACKAGE_RE.sub("", TIKZ_LIBRARY_RE.sub("", code)).strip()
    if "\\begin{" not in code:
        code = f"\\begin{{tikzpicture}}\n{code}\n\\end{{tikzpicture}}"
    if "</script" in code.lower():
        raise SystemExit("tikz block: it can't contain '</script'")
    attrs = ""
    if libraries:
        attrs += f' data-tikz-libraries="{html.escape(",".join(libraries))}"'
    if packages:
        attrs += f' data-tex-packages="{html.escape(json.dumps(packages))}"'
    div_id = f' id="{name}"' if name else ""
    div_class = " ".join(["tikz", *classes])
    return f'<div class="{div_class}"{div_id}><script type="text/tikz"{attrs}>\n{code}\n</script></div>'


def markdown(src, cites):
    """Markdown cell text to HTML, with ```tikz blocks as diagrams and citations numbered."""
    blocks = []

    def stash(m):
        blocks.append(html_tikz(m.group(2), m.group(1)))
        return f"\n\nTIKZBLOCK{len(blocks) - 1}\n\n"

    out = markdown2html_mistune(cites.replace(TIKZ_RE.sub(stash, src)))
    for i, block in enumerate(blocks):
        out = out.replace(f"<p>TIKZBLOCK{i}</p>", block)
    return out


# ---- the page ------------------------------------------------------------------

HEADING_RE = re.compile(r"(#{1,6})\s+\S.*")
CLOSED = "<!-- page:closed -->"  # in a heading's markdown cell: its section starts folded


def build(nb, bib=BIBLIOGRAPHY):
    ns = {"__name__": "__main__"}
    cites = Citations(bib)
    parts, cells, title = [], [], None
    # Like Colab, each heading (after the title) folds everything below it up to
    # the next heading of the same or a higher level: text, code, sliders, plots.
    levels = []  # the heading levels of the sections we're inside
    # Inside a section, text and code sit side by side: a row holds some markdown
    # cells (left) and the code cells that follow them (right).
    row = None  # {"theory": [...], "code": [...]} while a row is being filled

    def close_row():
        nonlocal row
        if row and not row["code"]:  # text with no code next to it: full width
            parts.append('<div class="row wide">' + "".join(row["theory"]) + "</div>")
        elif row:
            parts.append('<div class="row"><div class="theory">' + "".join(row["theory"]) +
                         '</div><div class="code-col">' + "".join(row["code"]) + "</div></div>")
        row = None

    def add_text(html_text):
        nonlocal row
        if not levels:  # above the first section: one column, as before
            parts.append(html_text)
            return
        if row and row["code"]:  # new text after code starts the next row
            close_row()
        row = row or {"theory": [], "code": []}
        row["theory"].append(html_text)

    def add_code(html_cell):
        nonlocal row
        if not levels:
            parts.append(html_cell)
            return
        row = row or {"theory": [], "code": []}
        row["code"].append(html_cell)

    def close_sections(level):
        close_row()
        while levels and levels[-1] >= level:
            parts.append("</div></details>")
            levels.pop()

    for cell in nb.cells:
        if cell.cell_type == "markdown":
            src = cell.source.strip()
            if CLOSED in src:  # it may be on any line, even above the heading
                src = src.replace(CLOSED, "").strip() + "\n" + CLOSED
            first, _, rest = src.partition("\n")
            if title is None and src.startswith("# "):  # the notebook's title
                title = first[2:]
                parts.append(f"<header><h1>{html.escape(title)}</h1>{markdown(rest, cites)}</header>"
                             f'<p><a class="button" href="{NOTEBOOK_URL}">Open as notebook</a></p>')
            elif m := HEADING_RE.fullmatch(first.strip()):  # a new section
                level = len(m.group(1))
                close_sections(level)
                levels.append(level)
                is_open = "" if CLOSED in src else " open"
                parts.append(f'<details class="section"{is_open}><summary>{markdown(first, cites)}</summary>'
                             '<div class="section-body">')
                if rest.replace(CLOSED, "").strip():
                    add_text(f"<section>{markdown(rest.replace(CLOSED, ''), cites)}</section>")
            else:
                add_text(f"<section>{markdown(src, cites)}</section>")
            continue

        index = len(cells)
        cells.append(cell.source)
        opts = read_first_line(cell.source)
        sliders = read_sliders(cell.source)
        outputs = live.run_cell(cell.source, ns, {k: v[3] for k, v in sliders.items()})
        code = shown_code(cell.source)

        pieces = []
        if sliders:
            pieces.append(html_sliders(sliders, opts.get("rerun", ALL)))
        if opts.get("edit") and not sliders:  # a cell has sliders or an editor, not both
            # the editor holds all the code, since what's in it is what runs
            pieces.append(html_editor(live.clean(cell.source).strip(), opts.get("rerun", 0)))
        elif code and not opts.get("hide"):
            pieces.append(html_code(code, folded=opts.get("fold", False)))
        pieces.append(html_outputs(outputs))
        add_code(f'<div class="cell" data-cell="{index}">{"".join(pieces)}</div>')
    close_sections(0)
    if refs := cites.bibliography():  # numbered in order of first citation
        # always open: a plain heading, no fold toggle
        parts.append(f'<div class="references-section"><h2>References</h2>{refs}</div>')
    return title or "Potential flow", "\n".join(parts), cells


def main(dest="dist/index.html", notebook=NOTEBOOK):
    title, body, cells = build(nbformat.read(notebook, as_version=4))
    config = {  # read by page.js
        "pyodide": f"https://cdn.jsdelivr.net/pyodide/v{PYODIDE_VERSION}/full/",
        "plotly": plotly.__version__,
        "cells": cells,
        "live_py": (ROOT / "page" / "live.py").read_text(),
    }
    page = (ROOT / "page" / "template.html").read_text()
    page = (page.replace("{{title}}", html.escape(title))
                .replace("{{plotly_js}}", plotly.offline.get_plotlyjs_version())
                .replace("{{config}}", json.dumps(config).replace("</", "<\\/"))
                .replace("{{tikz}}", TIKZ_HEAD if 'type="text/tikz"' in body else "")
                .replace("{{body}}", body))
    css = (ROOT / "page" / "style.css").read_text()
    css += HtmlFormatter(style="monokai").get_style_defs(".highlight")  # code colours, dark

    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(page)
    (dest.parent / "style.css").write_text(css)
    for name in ("page.js", "worker.js"):
        (dest.parent / name).write_text((ROOT / "page" / name).read_text())


if __name__ == "__main__":
    main(*sys.argv[1:3])
