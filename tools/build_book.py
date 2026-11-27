#!/usr/bin/env python3
"""Build a static HTML book from an Overleaf ZIP or extracted project."""

from __future__ import annotations

import argparse
import html
import os
import re
import shutil
import subprocess
import tempfile
import unicodedata
import zipfile
from datetime import date as date_class
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_ARCHIVE = ROOT / "Matematica_Essencial_Overleaf.zip"
DEFAULT_OUTPUT = ROOT
BOOK_STYLESHEET = ROOT / "book.css"
HEADING_RE = re.compile(r"\\(chapter|section|subsection|subsubsection)\*?\s*\{([^{}]*)\}")
INPUT_RE = re.compile(r"\\(?:input|include)\s*\{([^{}]+)\}")
TOKEN_RE = re.compile(r"@@BOOKTOKEN(\d+)@@")
ILLUSTRATION_RE = re.compile(
    r"\\begin\{(tikzpicture|pgfpicture)\}.*?\\end\{\1\}", re.S
)
TIKZ_LIBRARY_RE = re.compile(r"\\usetikzlibrary\{([^{}]+)\}")


def slugify(value: str) -> str:
    value = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode()
    value = re.sub(r"[^a-zA-Z0-9]+", "-", value.lower()).strip("-")
    return value or "capitulo"


def command_argument(source: str, command: str) -> str | None:
    match = re.search(rf"\\{re.escape(command)}\s*\{{", source)
    if not match:
        return None
    start = match.end()
    depth = 1
    for index in range(start, len(source)):
        if source[index] == "{":
            depth += 1
        elif source[index] == "}":
            depth -= 1
            if depth == 0:
                return source[start:index]
    return None


def safe_extract(archive: Path, destination: Path) -> None:
    destination.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(archive) as zipped:
        for member in zipped.infolist():
            path = PurePosixPath(member.filename)
            if path.is_absolute() or ".." in path.parts:
                raise ValueError(f"Caminho inseguro no ZIP: {member.filename}")
            if member.is_dir():
                continue
            target = destination.joinpath(*path.parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            with zipped.open(member) as source, target.open("wb") as output:
                shutil.copyfileobj(source, output)


def find_main(source_root: Path) -> Path:
    candidates = sorted(source_root.rglob("main.tex"))
    if not candidates:
        raise FileNotFoundError(f"Nenhum main.tex encontrado em {source_root}")
    return candidates[0]


def ordered_tex_files(main_file: Path, source_root: Path) -> list[Path]:
    ordered: list[Path] = []
    visited: set[Path] = set()

    def visit(path: Path) -> None:
        path = path.resolve()
        if path in visited:
            return
        if not path.is_relative_to(source_root.resolve()):
            raise ValueError(f"Arquivo LaTeX fora da pasta do projeto: {path}")
        if not path.is_file():
            raise FileNotFoundError(f"Arquivo incluído pelo main.tex não existe: {path}")
        visited.add(path)
        ordered.append(path)
        text = path.read_text(encoding="utf-8")
        for match in INPUT_RE.finditer(text):
            requested = match.group(1).strip()
            include = Path(requested)
            if include.suffix != ".tex":
                include = include.with_suffix(".tex")
            candidates = (path.parent / include, source_root / include)
            resolved = next((candidate for candidate in candidates if candidate.is_file()), None)
            if resolved is None:
                raise FileNotFoundError(
                    f"Não foi possível localizar o arquivo incluído: {requested} ({path})"
                )
            visit(resolved)

    visit(main_file)
    return [path for path in ordered if path.suffix.lower() == ".tex" and path != main_file]


def replace_braced_command(text: str, command: str, render) -> str:
    pattern = re.compile(rf"\\{re.escape(command)}\*?\s*\{{")
    while match := pattern.search(text):
        start = match.end()
        depth = 1
        end = start
        while end < len(text) and depth:
            if text[end] == "{":
                depth += 1
            elif text[end] == "}":
                depth -= 1
            end += 1
        if depth:
            break
        replacement = render(text[start : end - 1])
        text = text[: match.start()] + replacement + text[end:]
    return text


def replace_argument_command(text: str, command: str, argument_count: int, render) -> str:
    pattern = re.compile(rf"\\{re.escape(command)}\s*\{{")
    while match := pattern.search(text):
        arguments = []
        cursor = match.end() - 1
        for _ in range(argument_count):
            while cursor < len(text) and text[cursor].isspace():
                cursor += 1
            if cursor >= len(text) or text[cursor] != "{":
                break
            start = cursor + 1
            depth = 1
            cursor += 1
            while cursor < len(text) and depth:
                if text[cursor] == "{":
                    depth += 1
                elif text[cursor] == "}":
                    depth -= 1
                cursor += 1
            if depth:
                break
            arguments.append(text[start : cursor - 1])
        if len(arguments) != argument_count:
            break
        text = text[: match.start()] + render(*arguments) + text[cursor:]
    return text


def replace_two_argument_command(text: str, command: str, render) -> str:
    return replace_argument_command(text, command, 2, render)


def safe_link(value: str) -> str | None:
    value = value.strip()
    parsed = urlsplit(value)
    if parsed.scheme and parsed.scheme.lower() not in {"http", "https", "mailto"}:
        return None
    if any(ord(char) < 32 for char in value):
        return None
    return value


def render_illustrations(
    files: list[Path], main_source: str, source_root: Path, output: Path
) -> dict[str, Path]:
    figures: list[tuple[Path, str]] = []
    seen: set[str] = set()
    for path in files:
        source = re.sub(
            r"(?m)(?<!\\)%.*$", "", path.read_text(encoding="utf-8")
        )
        for match in ILLUSTRATION_RE.finditer(source):
            figure = match.group(0)
            if figure not in seen:
                seen.add(figure)
                figures.append((path, figure))

    if not figures:
        return {}

    tectonic = shutil.which("tectonic")
    if tectonic is None:
        raise RuntimeError("Renderizar TikZ exige Tectonic instalado (https://tectonic-typesetting.github.io/).")
    try:
        import pymupdf
    except ImportError as error:
        raise RuntimeError("Renderizar TikZ exige PyMuPDF. Instale com `python3 -m pip install -r requirements.txt`.") from error

    illustration_dir = output / "illustrations"
    if illustration_dir.exists():
        shutil.rmtree(illustration_dir)
    illustration_dir.mkdir(parents=True)

    libraries = sorted(
        {
            library.strip()
            for match in TIKZ_LIBRARY_RE.finditer(main_source)
            for library in match.group(1).split(",")
            if library.strip()
        }
    )
    library_setup = (
        "\\usetikzlibrary{" + ",".join(libraries) + "}\n" if libraries else ""
    )
    rendered: dict[str, Path] = {}
    for index, (source_file, figure) in enumerate(figures, start=1):
        destination = illustration_dir / f"figure-{index:03d}.svg"
        with tempfile.TemporaryDirectory(prefix="tikz-figure-") as temporary:
            workdir = Path(temporary)
            tex_file = workdir / "figure.tex"
            is_pgfpicture = figure.startswith(r"\begin{pgfpicture}")
            document_class = (
                "\\documentclass[border=3pt]{standalone}\n"
                if is_pgfpicture
                else "\\documentclass[tikz,border=3pt]{standalone}\n"
            )
            tikz_package = "\\usepackage{tikz}\n" if is_pgfpicture else ""
            preamble = (
                document_class
                + tikz_package
                + "\\usepackage{amsmath}\n"
                + "\\usepackage{amssymb}\n"
                + "\\usepackage{graphicx}\n"
                + "\\usepackage{xcolor}\n"
                + library_setup
            )
            tex_file.write_text(
                preamble
                + "\\begin{document}\n"
                + figure
                + "\n\\end{document}\n",
                encoding="utf-8",
            )
            result = subprocess.run(
                [tectonic, "-X", "compile", "figure.tex"],
                cwd=workdir,
                capture_output=True,
                text=True,
                timeout=120,
                check=False,
            )
            pdf_file = workdir / "figure.pdf"
            if result.returncode != 0 or not pdf_file.is_file():
                details = (result.stdout + "\n" + result.stderr).strip()
                raise RuntimeError(
                    f"Falha ao renderizar figura {index} de {source_file}:\n{details[-5000:]}"
                )
            with pymupdf.open(pdf_file) as document:
                if len(document) != 1:
                    raise RuntimeError(
                        f"A figura {index} de {source_file} gerou {len(document)} páginas, esperada uma."
                    )
                destination.write_text(
                    document[0].get_svg_image(text_as_path=True),
                    encoding="utf-8",
                )
        rendered[figure] = destination
    return rendered


def render_tex(
    text: str,
    source_root: Path,
    output_page: Path,
    illustrations: dict[str, Path] | None = None,
) -> str:
    tokens: list[str] = []

    def protect(value: str) -> str:
        token = f"@@BOOKTOKEN{len(tokens)}@@"
        tokens.append(value)
        return token

    text = re.sub(r"(?m)(?<!\\)%.*$", "", text)
    def render_illustration(match: re.Match[str]) -> str:
        figure = match.group(0)
        if illustrations is None or figure not in illustrations:
            raise ValueError("Figura TikZ/PGF sem SVG gerado; execute o renderizador de ilustrações.")
        image_path = os.path.relpath(illustrations[figure], output_page.parent)
        return protect(
            '<figure class="vector-illustration">'
            f'<img src="{html.escape(Path(image_path).as_posix(), quote=True)}" '
            'alt="Ilustração matemática" loading="lazy">'
            "</figure>"
        )

    text = ILLUSTRATION_RE.sub(render_illustration, text)
    def display_math(match: re.Match[str]) -> str:
        environment = match.group(1).rstrip("*")
        body = match.group(2).strip()
        if environment == "equation":
            return protect(r"\[" + body + r"\]")
        inner_environment = {"align": "aligned", "gather": "gathered", "multline": "gathered"}[
            environment
        ]
        return protect(
            r"\[\begin{" + inner_environment + "}" + body + r"\end{" + inner_environment + r"}\]"
        )

    text = re.sub(
        r"\\begin\{(equation\*?|align\*?|gather\*?|multline\*?)\}(.*?)\\end\{\1\}",
        display_math,
        text,
        flags=re.S,
    )
    text = re.sub(r"\\\[(.*?)\\\]", lambda match: protect(r"\[" + match.group(1) + r"\]"), text, flags=re.S)
    text = re.sub(r"(?<!\\)\$\$(.*?)\$\$", lambda match: protect(r"\[" + match.group(1) + r"\]"), text, flags=re.S)
    text = re.sub(r"(?<!\\)\$(.+?)(?<!\\)\$", lambda match: protect(r"\(" + match.group(1) + r"\)"), text, flags=re.S)

    for match in list(re.finditer(r"\\includegraphics(?:\[[^\]]*\])?\s*\{([^{}]+)\}", text)):
        image_path = match.group(1).strip()
        if not Path(image_path).suffix:
            image_path += ".png"
        target = (source_root / image_path).resolve()
        if target.is_relative_to(source_root.resolve()) and target.is_file():
            relative = Path(os.path.relpath(target, output_page.parent)).as_posix()
            alt = html.escape(Path(image_path).stem.replace("_", " "))
            replacement = protect(f'<img src="{html.escape(relative)}" alt="{alt}">')
        else:
            replacement = protect('<span class="missing-image">Imagem não encontrada no projeto LaTeX.</span>')
        text = text.replace(match.group(0), replacement, 1)

    def render_table(match: re.Match[str]) -> str:
        body = re.sub(r"\\(?:hline|toprule|midrule|bottomrule)", "", match.group(1))
        body = re.sub(r"\\multicolumn\{\d+\}\{[^{}]*\}\{([^{}]*)\}", r"\1", body)
        rows = [row.strip() for row in re.split(r"\\\\(?:\s*\[[^\]]+\])?", body) if row.strip()]
        rendered_rows = []
        for row in rows:
            cells = []
            for value in row.split("&"):
                cell = value.strip()
                cell = replace_braced_command(cell, "textbf", lambda inner: f"<strong>{inner}</strong>")
                cell = replace_braced_command(cell, "textit", lambda inner: f"<em>{inner}</em>")
                cell = html.escape(cell, quote=False)
                cell = cell.replace("&lt;strong&gt;", "<strong>").replace("&lt;/strong&gt;", "</strong>")
                cell = cell.replace("&lt;em&gt;", "<em>").replace("&lt;/em&gt;", "</em>")
                cells.append(f"<td>{cell}</td>")
            rendered_rows.append("<tr>" + "".join(cells) + "</tr>")
        return protect('<div class="table-wrap"><table>' + "".join(rendered_rows) + "</table></div>")

    text = re.sub(
        r"\\begin\{tabular\}\{[^{}]*\}(.*?)\\end\{tabular\}",
        render_table,
        text,
        flags=re.S,
    )

    text = re.sub(r"\\begin\{(itemize|enumerate)\}(?:\[[^\]]*\])?", lambda m: "<ul>" if m.group(1) == "itemize" else "<ol>", text)
    text = re.sub(r"\\end\{(itemize|enumerate)\}", lambda m: "</ul>" if m.group(1) == "itemize" else "</ol>", text)
    text = re.sub(r"\\item(?:\[[^\]]*\])?", "</li><li>", text)
    text = re.sub(r"(<(?:ul|ol)>)\s*</li><li>", r"\1<li>", text)
    text = re.sub(r"<li>\s+", "<li>", text)
    text = re.sub(r"(?<!</li>)</(ul|ol)>", r"</li></\1>", text)
    text = re.sub(r"\\begin\{thebibliography\}\{[^{}]*\}", "<ol class=\"references\">", text)
    text = text.replace(r"\end{thebibliography}", "</ol>")
    text = re.sub(r"\\bibitem(?:\[[^\]]*\])?\s*\{[^{}]*\}", "</li><li>", text)
    text = re.sub(r"(<ol class=\"references\">)\s*</li><li>", r"\1<li>", text)

    for command, tag in (("textbf", "strong"), ("textit", "em"), ("emph", "em"), ("texttt", "code"), ("underline", "u")):
        text = replace_braced_command(text, command, lambda value, tag=tag: f"<{tag}>{value}</{tag}>")
    text = replace_two_argument_command(text, "textcolor", lambda _color, value: value)
    text = replace_braced_command(text, "caption", lambda value: f'<span class="caption">{value}</span>')
    text = replace_two_argument_command(
        text,
        "captionof",
        lambda _kind, caption: f'<span class="caption">{caption}</span>',
    )
    text = replace_argument_command(text, "resizebox", 3, lambda _width, _height, content: content)
    text = replace_braced_command(text, "footnote", lambda value: f'<span class="footnote">({value})</span>')

    def render_link(url: str, label: str) -> str:
        safe_url = safe_link(url)
        if safe_url is None:
            return label
        return f'<a href="{html.escape(safe_url, quote=True)}">{label}</a>'

    text = replace_two_argument_command(
        text,
        "href",
        render_link,
    )

    def render_url(value: str) -> str:
        safe_url = safe_link(value)
        if safe_url is None:
            return html.escape(value)
        escaped_url = html.escape(safe_url, quote=True)
        return f'<a href="{escaped_url}">{html.escape(value)}</a>'

    text = replace_braced_command(text, "url", render_url)

    text = re.sub(r"\\(?:label|cite\w*|ref|pageref|index)\s*\{[^{}]*\}", "", text)
    text = re.sub(r"\\(?:hspace|vspace|setlength|addtolength)\*?\s*(?:\[[^\]]*\])?\s*\{[^{}]*\}", "", text)
    text = re.sub(r"\\(?:noindent|centering|newpage|clearpage|pagebreak|small|large|Large|Huge|smallskip|medskip|bigskip)\b", "", text)
    text = re.sub(r"\\begin\{(?:center|figure|table|flushleft|flushright)\}(?:\[[^\]]*\])?", "", text)
    text = re.sub(r"\\end\{(?:center|figure|table|flushleft|flushright)\}", "", text)
    text = re.sub(r"\\(?:begin|end)\{adjustbox\}(?:\{[^{}]*\})?", "", text)
    text = re.sub(r"\\(?:maketitle|tableofcontents|frontmatter|mainmatter|appendix)\b", "", text)
    text = re.sub(r"\\\\(?:\[[^\]]+\])?", "<br>", text)
    text = re.sub(r"\\[,;! ]", " ", text)
    for latex, char in ((r"\&", "&amp;"), (r"\%", "%"), (r"\_", "_"), (r"\#", "#"), (r"\{", "{"), (r"\}", "}"), (r"\$", "$")):
        text = text.replace(latex, char)
    text = re.sub(r"\\[a-zA-Z]+\*?(?:\[[^\]]*\])?", "", text)

    blocks = []
    for block in re.split(r"\n\s*\n", text.strip()):
        block = block.strip()
        if not block:
            continue
        if TOKEN_RE.fullmatch(block) or re.match(r"^<(?:ul|ol|table|div|figure|blockquote)", block):
            blocks.append(block)
        else:
            blocks.append(f"<p>{block.replace(chr(10), ' ')}</p>")
    result = "\n".join(blocks)
    result = html.escape(result, quote=False)
    result = result.replace("&lt;", "<").replace("&gt;", ">")
    for index, value in enumerate(tokens):
        result = result.replace(f"@@BOOKTOKEN{index}@@", value)
    result = re.sub(
        r"(</(?:ul|ol)>)\s*([^<]+?)\s*</p>",
        lambda match: f"{match.group(1)}<p>{match.group(2).strip()}</p>",
        result,
    )
    result = re.sub(
        r"(</figure>)\s*<span class=\"caption\">(.*?)</span>\s*</p>",
        lambda match: (
            f'<figcaption class="caption">{match.group(2)}</figcaption>{match.group(1)}'
        ),
        result,
        flags=re.S,
    )
    result = re.sub(
        r"<p>((?:(?!</p>).)*?)<(ul|ol|div|table|figure)\b",
        r"<p>\1</p><\2",
        result,
        flags=re.S,
    )
    list_depth = 0

    def normalize_list_markup(match: re.Match[str]) -> str:
        nonlocal list_depth
        token = match.group(0)
        if token.startswith("</ul") or token.startswith("</ol"):
            list_depth = max(0, list_depth - 1)
            return token
        if token.startswith("<ul") or token.startswith("<ol"):
            list_depth += 1
            return token
        return "" if list_depth else token

    result = re.sub(r"</?(?:ul|ol)\b[^>]*>|</?p>", normalize_list_markup, result)
    result = re.sub(
        r"(</div>)(\s*)(<span class=\"caption\">.*?</span>)\s*</p>",
        r"\1<p>\3</p>",
        result,
        flags=re.S,
    )
    result = re.sub(r"<p>\s*(<(?:div|ul|ol|table|figure))", r"\1", result)
    result = re.sub(r"(</(?:div|ul|ol|table|figure)>)\s*</p>", r"\1", result)
    result = re.sub(r"<p>\s*</p>", "", result)
    return result


def chapter_parts(files: list[Path]) -> tuple[list[tuple[str, str]], str]:
    chapters: list[tuple[str, str]] = []
    intro: list[str] = []
    current_title: str | None = None
    current_body: list[str] = []
    for path in files:
        source = re.sub(r"(?m)(?<!\\)%.*$", "", path.read_text(encoding="utf-8"))
        position = 0
        for match in HEADING_RE.finditer(source):
            if match.group(1) != "chapter":
                continue
            if current_title is None:
                intro.append(source[position : match.start()])
            else:
                current_body.append(source[position : match.start()])
                chapters.append((current_title, "".join(current_body)))
            current_title = match.group(2).strip()
            current_body = []
            position = match.end()
        tail = source[position:]
        if current_title is None:
            intro.append(tail)
        else:
            current_body.append(tail)
    if current_title is not None:
        chapters.append((current_title, "".join(current_body)))
    return chapters, "".join(intro)


def render_sections(
    source: str,
    source_root: Path,
    output_page: Path,
    illustrations: dict[str, Path],
) -> tuple[str, list[tuple[str, str]]]:
    matches = list(HEADING_RE.finditer(source))
    sections: list[tuple[str, str]] = []
    fragments: list[str] = []
    seen_anchors: set[str] = set()
    cursor = 0
    intro = source[: matches[0].start()] if matches else source
    if intro.strip():
        fragments.append(render_tex(intro, source_root, output_page, illustrations))
    for match in matches:
        level, title = match.group(1), match.group(2).strip()
        if level == "chapter":
            continue
        anchor = slugify(title)
        suffix = 2
        original_anchor = anchor
        while anchor in seen_anchors:
            anchor = f"{original_anchor}-{suffix}"
            suffix += 1
        seen_anchors.add(anchor)
        sections.append((title, anchor))
        cursor = match.end()
        next_heading = next((item for item in matches if item.start() >= cursor), None)
        end = next_heading.start() if next_heading else len(source)
        tag = {"section": "h2", "subsection": "h3", "subsubsection": "h4"}[level]
        fragments.append(f'<{tag} id="{anchor}">{html.escape(title)}</{tag}>')
        body = source[cursor:end]
        if body.strip():
            fragments.append(render_tex(body, source_root, output_page, illustrations))
    return "\n".join(fragments), sections


def page_template(
    title: str,
    content: str,
    css_path: str,
    mathjax: bool = True,
    favicon_path: str = "img/logo.ico",
) -> str:
    math_script = (
        '<script>MathJax = {tex: {inlineMath: [["\\\\(", "\\\\)"]], displayMath: [["\\\\[", "\\\\]"]], '
        'processEnvironments: true}};</script><script defer '
        'src="https://cdn.jsdelivr.net/npm/mathjax@3/es5/tex-chtml.js"></script>'
        if mathjax
        else ""
    )
    return f"""<!doctype html>
<html lang="pt-br">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="color-scheme" content="light">
  <title>{html.escape(title)}</title>
  <link rel="stylesheet" href="{html.escape(css_path, quote=True)}">
  <link rel="icon" href="{html.escape(favicon_path, quote=True)}" type="image/x-icon">
  {math_script}
</head>
<body>
{content}
</body>
</html>
"""


def build(source_root: Path, output: Path) -> int:
    main_file = find_main(source_root)
    main_source = main_file.read_text(encoding="utf-8")
    files = ordered_tex_files(main_file, source_root)
    chapters, _ = chapter_parts(files)
    if not chapters:
        raise ValueError("O projeto não possui nenhum comando \\chapter{...}.")

    title = command_argument(main_source, "title") or "Livro de Matemática"
    author = command_argument(main_source, "author") or ""
    date = command_argument(main_source, "date") or ""
    if date.strip() == r"\today":
        date = date_class.today().strftime("%d/%m/%Y")
    output.mkdir(parents=True, exist_ok=True)
    if output.resolve() != ROOT.resolve():
        asset_dir = output / "img"
        asset_dir.mkdir(parents=True, exist_ok=True)
        for asset_name in ("logo.ico", "FotoEntradaCIn.jpg"):
            shutil.copyfile(ROOT / "img" / asset_name, asset_dir / asset_name)
    illustrations = render_illustrations(files, main_source, source_root, output)
    chapter_dir = output / "chapters"
    if chapter_dir.exists():
        shutil.rmtree(chapter_dir)
    chapter_dir.mkdir(parents=True)

    rendered: list[dict[str, object]] = []
    used_names: set[str] = set()
    for number, (chapter_title, body) in enumerate(chapters, start=1):
        name = f"{number:02d}-{slugify(chapter_title)}"
        while name in used_names:
            name += "-2"
        used_names.add(name)
        relative_page = Path("chapters") / f"{name}.html"
        output_page = output / relative_page
        fragment, sections = render_sections(body, source_root, output_page, illustrations)
        chapter_link = relative_page.as_posix()
        rendered.append(
            {
                "title": chapter_title,
                "link": chapter_link,
                "sections": sections,
                "file": output_page,
                "fragment": fragment,
            }
        )

    # Render after collecting chapters so each sidebar and previous/next link is complete.
    for number, item in enumerate(rendered, start=1):
        output_page = item["file"]
        fragment = item["fragment"]
        (output_page).write_text(
            page_template(
                f"{number}. {item['title']}",
                '<header class="book-top"><a href="../index.html">← Sumário do livro</a></header>'
                '<div class="book-layout"><aside class="book-sidebar"><a class="brand" href="../index.html">'
                f"{html.escape(title)}</a><nav aria-label=\"Capítulos\">"
                + "".join(
                    f'<a class="chapter-link{" active" if index == number else ""}" href="../{other["link"]}">'
                    f'{index}. {html.escape(str(other["title"]))}</a>'
                    for index, other in enumerate(rendered, start=1)
                )
                + "</nav></aside>"
                '<main class="book-content"><div class="breadcrumbs"><a href="../index.html">Início</a> / '
                f"Capítulo {number}</div><article><h1>{html.escape(str(item['title']))}</h1>{fragment}"
                + chapter_navigation(rendered, number)
                + "</article></main>"
                + section_navigation(item["sections"])
                + "</div>",
                "../book.css",
                favicon_path="../img/logo.ico",
            ),
            encoding="utf-8",
        )

    toc = "".join(
        f'<li class="toc-chapter"><details><summary>'
        f'<span class="toc-number">{index:02d}</span>'
        f'<span class="toc-title">{html.escape(str(item["title"]))}</span>'
        f'<span class="toc-count">{len(item["sections"])} tópicos</span>'
        + "</summary><div class=\"toc-chapter-content\">"
        + f'<a class="toc-open" href="{item["link"]}">Abrir capítulo <span aria-hidden="true">→</span></a>'
        + (
            '<ul class="toc-sections">'
            + "".join(
                f'<li><a href="{item["link"]}#{anchor}">{html.escape(section)}</a></li>'
                for section, anchor in item["sections"]
            )
            + "</ul>"
            if item["sections"]
            else ""
        )
        + "</div></details></li>"
        for index, item in enumerate(rendered, start=1)
    )
    landing = (
        '<header class="book-cover"><div class="cover-inner"><div class="cover-copy">'
        '<p class="eyebrow">LIVRO DIGITAL</p>'
        f"<h1>{html.escape(title)}</h1><p class=\"author\">{re.sub(r'</?p>', '', render_tex(author, source_root, output / 'index.html'))}</p>"
        f"<p class=\"publication-date\">{re.sub(r'</?p>', '', render_tex(date, source_root, output / 'index.html'))}</p>"
        f'<a class="start-reading" href="{rendered[0]["link"]}">Começar a leitura <span aria-hidden="true">→</span></a>'
        '</div><img class="cover-photo" src="img/FotoEntradaCIn.jpg" alt="Fábio Filho"></div></header>'
        '<main class="landing"><section class="preface"><p class="eyebrow">MATEMÁTICA • FÁBIO FILHO</p>'
        '<h2>Aprenda no seu ritmo</h2>'
        '<p>Explore os capítulos e escolha um tópico para começar. O conteúdo segue a organização do livro original.</p>'
        '</section><section class="contents"><div class="contents-heading"><div>'
        '<p class="eyebrow">CONTEÚDO DO LIVRO</p><h2>Sumário</h2></div>'
        '<p>Selecione um capítulo para ver seus tópicos.</p></div><ol class="toc-list">'
        + toc
        + "</ol></section><footer>Versão web gerada a partir do projeto LaTeX do Overleaf.</footer></main>"
    )
    (output / "index.html").write_text(
        page_template(title, landing, "book.css", favicon_path="img/logo.ico"),
        encoding="utf-8",
    )
    stylesheet = output / "book.css"
    if stylesheet.resolve() != BOOK_STYLESHEET.resolve():
        shutil.copyfile(BOOK_STYLESHEET, stylesheet)
    return len(chapters)


def chapter_navigation(chapters: list[dict[str, object]], number: int) -> str:
    links = []
    if number > 1:
        previous = chapters[number - 2]
        links.append(f'<a class="previous" href="../{previous["link"]}">← {html.escape(str(previous["title"]))}</a>')
    if number < len(chapters):
        following = chapters[number]
        links.append(f'<a class="next" href="../{following["link"]}">{html.escape(str(following["title"]))} →</a>')
    return '<nav class="chapter-pagination" aria-label="Navegação entre capítulos">' + "".join(links) + "</nav>"


def section_navigation(sections: list[tuple[str, str]]) -> str:
    if not sections:
        return ""
    return '<aside class="section-sidebar"><p>NESTE CAPÍTULO</p><nav aria-label="Seções">' + "".join(
        f'<a href="#{anchor}">{html.escape(title)}</a>' for title, anchor in sections
    ) + "</nav></aside>"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", nargs="?", type=Path, default=DEFAULT_ARCHIVE, help="ZIP do Overleaf ou pasta extraída")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT, help="Pasta das páginas HTML geradas")
    args = parser.parse_args()

    input_path = args.input.resolve()
    if input_path.is_file() and zipfile.is_zipfile(input_path):
        with tempfile.TemporaryDirectory(prefix="apostila-overleaf-") as temporary:
            source_root = Path(temporary)
            safe_extract(input_path, source_root)
            count = build(source_root, args.output.resolve())
    elif input_path.is_dir():
        count = build(input_path.resolve(), args.output.resolve())
    else:
        raise FileNotFoundError(f"Entrada não encontrada ou não é um ZIP válido: {input_path}")

    print(f"Livro atualizado: {count} capítulos em {args.output.resolve() / 'index.html'}")


if __name__ == "__main__":
    main()
