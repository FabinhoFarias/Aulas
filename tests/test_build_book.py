import importlib.util
import shutil
import tempfile
import unittest
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

from tools.build_book import build, render_illustrations, render_tex, safe_extract


class BuildBookTests(unittest.TestCase):
    def test_build_uses_main_input_order_and_generates_book_navigation(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            archive = root / "overleaf.zip"
            with zipfile.ZipFile(archive, "w") as zipped:
                zipped.writestr(
                    "main.tex",
                    r"\title{Apostila de Teste}"
                    r"\author{Autoria\\\href{https://www.instagram.com/teste/}{@teste}}"
                    r"\date{2026}"
                    r"\input{chapters/second}\input{chapters/first}",
                )
                zipped.writestr(
                    "chapters/first.tex",
                    r"\chapter{Primeiro}\section{Conceitos}Texto \(x+1\)."
                    r"\section{Conceitos}Lista:\begin{enumerate}[label=\alph*)]"
                    r"\item Primeiro\item Segundo\end{enumerate}",
                )
                zipped.writestr("chapters/second.tex", r"\chapter{Segundo}\section{Exemplos}Mais conteúdo.")

            source = root / "source"
            safe_extract(archive, source)
            output = root / "book"
            self.assertEqual(build(source, output), 2)

            landing = (output / "index.html").read_text(encoding="utf-8")
            first_chapter = (output / "chapters/01-segundo.html").read_text(encoding="utf-8")
            self.assertLess(landing.index("Segundo"), landing.index("Primeiro"))
            self.assertIn('href="chapters/01-segundo.html#exemplos"', landing)
            self.assertIn('href="img/logo.ico"', landing)
            self.assertIn('href="https://www.instagram.com/teste/"', landing)
            self.assertIn("@teste", landing)
            self.assertIn('href="../img/logo.ico"', first_chapter)
            self.assertIn('src="img/FotoEntradaCIn.jpg"', landing)
            self.assertIn('class="toc-chapter"', landing)
            self.assertTrue((output / "img/logo.ico").is_file())
            self.assertTrue((output / "img/FotoEntradaCIn.jpg").is_file())
            self.assertIn("MathJax", first_chapter)
            second_chapter = (output / "chapters/02-primeiro.html").read_text(encoding="utf-8")
            self.assertIn(r"\(x+1\)", second_chapter)
            self.assertIn('id="conceitos-2"', second_chapter)
            self.assertIn("<ol><li>Primeiro</li><li>Segundo</li></ol>", second_chapter)
            self.assertNotIn("[label=", second_chapter)
            self.assertIn("section-sidebar", first_chapter)

    def test_math_and_lists_remain_renderable_html(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            rendered = render_tex(
                r"Texto \footnote{Nota \cite{ref}}."
                r"\begin{itemize}\item Um\item Dois\end{itemize}"
                r"\begin{align*}x &= 1\end{align*}",
                root,
                root / "chapter.html",
            )
            self.assertIn('<span class="footnote">(Nota )</span>', rendered)
            self.assertIn("<ul><li>Um</li><li>Dois</li></ul>", rendered)
            self.assertIn(r"\[\begin{aligned}x &= 1\end{aligned}\]", rendered)

    def test_tikz_illustration_is_inserted_as_a_vector_image(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            figure = r"\begin{tikzpicture}\draw (0,0) -- (1,1);\end{tikzpicture}"
            svg = root / "illustrations/figure-001.svg"
            rendered = render_tex(
                f"Gráfico:{figure}",
                root,
                root / "chapters/one.html",
                {figure: svg},
            )
            self.assertIn('src="../illustrations/figure-001.svg"', rendered)
            self.assertIn('class="vector-illustration"', rendered)
            self.assertNotIn("Ilustração vetorial disponível no PDF original", rendered)

    def test_figures_and_text_after_lists_render_as_valid_html_blocks(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            figure = r"\begin{tikzpicture}\draw (0,0) -- (1,1);\end{tikzpicture}"
            rendered = render_tex(
                r"\begin{figure}[H]\centering\resizebox{\textwidth}{!}{"
                + figure
                + r"}\caption{Legenda da figura}\end{figure}"
                + "\n\n"
                + r"Antes da lista:\begin{itemize}\item Um item\end{itemize}Depois da lista.",
                root,
                root / "chapters/one.html",
                {figure: root / "illustrations/figure-001.svg"},
            )

            self.assertIn(
                '<figcaption class="caption">Legenda da figura</figcaption></figure>',
                rendered,
            )
            self.assertIn("</ul><p>Depois da lista.</p>", rendered)
            self.assertNotIn(r"\resizebox", rendered)
            self.assertNotIn("</p><span class=\"caption\">", rendered)

    @unittest.skipUnless(
        shutil.which("tectonic") and importlib.util.find_spec("pymupdf"),
        "Tectonic e PyMuPDF são necessários para testar a compilação vetorial.",
    )
    def test_pgfpicture_svg_is_cropped_to_the_drawing(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "figure.tex"
            source.write_text(
                r"\begin{pgfpicture}"
                r"\pgfpathcircle{\pgfpoint{1cm}{1cm}}{1cm}"
                r"\pgfusepath{stroke}"
                r"\end{pgfpicture}",
                encoding="utf-8",
            )

            rendered = render_illustrations([source], "", root, root)
            svg = ET.parse(next(iter(rendered.values()))).getroot()
            view_box = [float(value) for value in svg.attrib["viewBox"].split()]

            self.assertLess(view_box[2], 100)
            self.assertLess(view_box[3], 100)

    def test_links_reject_executable_schemes(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            rendered = render_tex(
                r"\href{https://example.com}{site}"
                r"\href{javascript:alert(1)}{unsafe}",
                root,
                root / "chapter.html",
            )
            self.assertIn('<a href="https://example.com">site</a>', rendered)
            self.assertNotIn("javascript:", rendered)
            self.assertIn("unsafe", rendered)

    def test_zip_path_traversal_is_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            archive = root / "unsafe.zip"
            with zipfile.ZipFile(archive, "w") as zipped:
                zipped.writestr("../outside.txt", "nope")
            with self.assertRaises(ValueError):
                safe_extract(archive, root / "source")


if __name__ == "__main__":
    unittest.main()
