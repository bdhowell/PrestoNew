import gzip
import io
import os
import tarfile
import unittest
from pathlib import Path
from unittest.mock import patch

import arxiv_latex

ROOT = Path(__file__).resolve().parents[1]
ATTENTION = ROOT / "PDFs" / "Attention is All You Need.pdf"

# Formula regions Docling found in the Attention paper (PDF points, bottom-left origin).
ATTENTION_FORMULAS = [
    {"id": "#/texts/90", "kind": "formula", "provenance": [{"page_no": 4, "bbox": {
        "l": 219.97, "t": 326.35, "r": 504.67, "b": 300.96, "coord_origin": "BOTTOMLEFT"}}]},
    {"id": "#/texts/98", "kind": "formula", "provenance": [{"page_no": 5, "bbox": {
        "l": 186.94, "t": 645.49, "r": 410.92, "b": 633.79, "coord_origin": "BOTTOMLEFT"}}]},
    {"id": "#/texts/99", "kind": "formula", "provenance": [{"page_no": 5, "bbox": {
        "l": 224.50, "t": 629.36, "r": 425.06, "b": 615.70, "coord_origin": "BOTTOMLEFT"}}]},
    {"id": "#/texts/109", "kind": "formula", "provenance": [{"page_no": 5, "bbox": {
        "l": 226.90, "t": 222.87, "r": 504.67, "b": 213.24, "coord_origin": "BOTTOMLEFT"}}]},
    {"id": "#/texts/118", "kind": "formula", "provenance": [{"page_no": 6, "bbox": {
        "l": 225.69, "t": 455.15, "r": 386.31, "b": 426.27, "coord_origin": "BOTTOMLEFT"}}]},
    {"id": "#/texts/137", "kind": "formula", "provenance": [{"page_no": 7, "bbox": {
        "l": 162.89, "t": 173.99, "r": 504.67, "b": 160.63, "coord_origin": "BOTTOMLEFT"}}]},
]

# The paper's display equations, written the way its source writes them.
ATTENTION_MAIN = r"""\documentclass{article}
\newcommand{\dmodel}{d_{\text{model}}}
\begin{document}
\input{model}
We used the Adam optimizer, varying the learning rate:
\begin{equation}
lrate = \dmodel^{-0.5} \cdot
  \min({step\_num}^{-0.5},
    {step\_num} \cdot {warmup\_steps}^{-1.5})
\end{equation}
\end{document}
"""
ATTENTION_MODEL = r"""
\begin{equation}
   \mathrm{Attention}(Q, K, V) = \mathrm{softmax}(\frac{QK^T}{\sqrt{d_k}})V
\end{equation}
\begin{align*}
    \mathrm{MultiHead}(Q, K, V) &= \mathrm{Concat}(\mathrm{head_1}, ..., \mathrm{head_h})W^O\\
%    \mathrm{where} \mathrm{head_i} &= \mathrm{Attention}(QW_Q_i)\\
    \text{where}~\mathrm{head_i} &= \mathrm{Attention}(QW^Q_i, KW^K_i, VW^V_i)\\
\end{align*}
\begin{equation}
   \mathrm{FFN}(x)=\max(0, xW_1 + b_1) W_2 + b_2
\end{equation}
\begin{align*}
    PE_{(pos,2i)} = sin(pos / 10000^{2i/\dmodel}) \\
    PE_{(pos,2i+1)} = cos(pos / 10000^{2i/\dmodel})
\end{align*}
"""


def tar_gz(files: dict[str, str]) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for name, text in files.items():
            data = text.encode()
            info = tarfile.TarInfo(name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


class IdentifierTests(unittest.TestCase):
    def test_filename_of_an_arxiv_download(self) -> None:
        self.assertEqual(arxiv_latex.arxiv_id("2611.17820v1.pdf", b"not read"), "2611.17820v1")
        self.assertEqual(arxiv_latex.arxiv_id("2611.17820.pdf", b"not read"), "2611.17820")

    def test_first_page_stamp(self) -> None:
        self.assertEqual(arxiv_latex.arxiv_id(ATTENTION.name, ATTENTION.read_bytes()), "1706.03762v7")
        turing = ROOT / "PDFs" / "turing.pdf"
        self.assertIsNone(arxiv_latex.arxiv_id(turing.name, turing.read_bytes()))

    def test_unreadable_pdf_is_not_an_arxiv_paper(self) -> None:
        self.assertIsNone(arxiv_latex.arxiv_id("paper.pdf", b"%PDF-1.7 broken"))

    def test_old_style_stamp(self) -> None:
        self.assertEqual(arxiv_latex.STAMP_ID.search("arXiv:hep-th/9901001v2 [hep-th]").group(1),
                         "hep-th/9901001v2")


class SourceFileTests(unittest.TestCase):
    def test_tar_gz_keeps_tex_and_style_files_only(self) -> None:
        files = arxiv_latex.source_files(tar_gz({
            "main.tex": "\\documentclass{article}", "sections/a.tex": "A",
            "macros.sty": "S", "figure.pdf": "binary", "../escape.tex": "outside",
        }))
        self.assertEqual(set(files), {"main.tex", "sections/a.tex", "macros.sty"})

    def test_single_gzipped_tex_file(self) -> None:
        files = arxiv_latex.source_files(gzip.compress(b"\\documentclass{article}\\begin{document}x"))
        self.assertEqual(list(files), ["main.tex"])

    def test_withheld_source_yields_nothing(self) -> None:
        self.assertEqual(arxiv_latex.source_files(b"%PDF-1.5 only the PDF"), {})
        self.assertEqual(arxiv_latex.source_files(b"\x1f\x8bnot really gzip"), {})

    def test_oversized_archive_is_refused(self) -> None:
        with patch.object(arxiv_latex, "MAX_UNPACKED_BYTES", 100):
            self.assertEqual(arxiv_latex.source_files(gzip.compress(b"\\documentclass" + b" " * 200)), {})


class LatexTests(unittest.TestCase):
    def test_comments_are_removed_but_escaped_percent_kept(self) -> None:
        text = "a = 50\\% % a comment\n\\\\% after a line break\n\\iffalse hidden \\fi shown"
        self.assertEqual(arxiv_latex.strip_comments(text), "a = 50\\% \n\\\\\n shown")

    def test_macro_definitions_expand(self) -> None:
        definitions = arxiv_latex.macros(
            r"\newcommand{\R}{\mathbb{R}} \newcommand\vect[1]{\mathbf{#1}}"
            r"\renewcommand*{\pair}[2][x]{(#1, #2)} \DeclareMathOperator*{\argmax}{arg\,max}"
            r"\def\half{\frac{1}{2}} \def\sq#1{#1^2} \def\a@internal{no}"
        )
        self.assertNotIn("a@internal", definitions)
        self.assertEqual(
            arxiv_latex.expand_macros(r"\vect{v} \in \R^n, \pair{y} \pair[z]{w}, \argmax_x \half \sq{t}", definitions),
            r"\mathbf{v} \in \mathbb{R}^n, (x, y) (z, w), \operatorname*{arg\,max}_x \frac{1}{2} t^2",
        )

    def test_expansion_keeps_control_words_apart_and_stops_runaway_macros(self) -> None:
        definitions = arxiv_latex.macros(r"\newcommand{\dm}{d_\text}\newcommand{\loop}{\loop\loop}")
        self.assertEqual(arxiv_latex.expand_macros(r"\dm x", definitions), r"d_\text x")
        self.assertIsNone(arxiv_latex.expand_macros(r"\loop", definitions))

    def test_display_equations_are_found_in_order_and_cleaned(self) -> None:
        document = r"""
        Inline $x$ and an escaped \$ sign, then \[ a = b. \]
        $$ c = d $$
        \begin{equation}\label{eq:e} e = f, \end{equation}
        \begin{eqnarray} g & = & h \\ i & = & j \nonumber \end{eqnarray}
        \begin{gather} k \\[2pt] l \end{gather}
        \begin{alignat}{2} m &= n & o &= p \end{alignat}
        \begin{equation}\begin{split} q &= r \\ &= s \end{split}\end{equation}
        \begin{align} \begin{cases} t & u \\ v & w \end{cases} \end{align}
        \begin{figure} not math \end{figure}
        """
        found = [arxiv_latex.equation(*item) for item in arxiv_latex.display_math(document)]
        self.assertEqual([item.latex for item in found], [
            "a = b", "c = d", "e = f",
            r"\begin{array}{rcl}g & = & h \\ i & = & j\end{array}",
            r"\begin{gathered}k \\ l\end{gathered}",
            "m = n o = p",
            r"\begin{split} q &= r \\ &= s \end{split}",
            r"\begin{cases} t & u \\ v & w \end{cases}",
        ])
        self.assertEqual(found[2].label, "eq:e")
        self.assertEqual(found[3].rows, ["g = h", "i = j"])

    def test_layout_commands_and_mathjax_gaps_are_smoothed_over(self) -> None:
        item = arxiv_latex.equation(
            "align*", r" \hat\mathbf{x}_0 \coloneqq \bm{\mu} \eqqcolon y \addtocounter{equation}{1}\nonumber ",
        )
        self.assertEqual(item.latex, r"\hat{\mathbf{x}}_0 \mathrel{:=} \boldsymbol{\mu} \mathrel{=:} y")

    def test_leading_connecting_words_are_dropped(self) -> None:
        strip = arxiv_latex.without_lead_in
        self.assertEqual(
            strip(r"\text{where}~\mathrm{head_i} = \mathrm{Attention}(QW^Q_i)"),
            r"\mathrm{head_i} = \mathrm{Attention}(QW^Q_i)",
        )
        self.assertEqual(strip(r"\mbox{and}\quad y = 2"), "y = 2")
        self.assertEqual(strip(r"\text{ s.t. }\, x \ge 0"), r"x \ge 0")
        self.assertEqual(
            strip(r"\begin{aligned}x &= 1 \\ &\text{with}\; y = 2\end{aligned}"),
            r"\begin{aligned}x &= 1 \\ &y = 2\end{aligned}",
        )
        # Prose inside the text box, a word in the middle, or nothing else left: unchanged.
        for kept in (r"\text{where $x$ is} y", r"x = 1 \text{ and } y = 2", r"\text{where}",
                     r"\textrm{andrew} = 1"):
            self.assertEqual(strip(kept), kept)

    def test_aligned_rows_keep_their_alignment(self) -> None:
        item = arxiv_latex.equation("align*", r" a &= b \\ c &= d \\ ")
        self.assertEqual(item.latex, r"\begin{aligned}a &= b \\ c &= d\end{aligned}")
        self.assertEqual(item.rows, ["a = b", "c = d"])

    def test_paper_equations_follow_inputs_and_local_packages(self) -> None:
        files = {
            "paper.tex": "\\documentclass{article}\\usepackage{notation,amsmath}\n"
                         "\\begin{document}\\include{body}\\end{document}",
            "notation.sty": r"\newcommand{\loss}{\mathcal{L}}",
            "body.tex": r"\[ \loss = 0 \] % \[ ignored \]",
            "unused.tex": r"\begin{equation} z \end{equation}",
        }
        self.assertEqual([item.latex for item in arxiv_latex.equations(files)], [r"\mathcal{L} = 0"])
        self.assertEqual(arxiv_latex.equations({"notes.tex": "no document"}), [])

    def test_shorthand_for_display_environments_is_followed(self) -> None:
        files = {"p.tex": r"\newcommand{\be}{\begin{equation}}\def\ee{\end{equation}}"
                          r"\newcommand{\x}{\mathbf{x}}\begin{document}\be \x = 1 \ee\end{document}"}
        self.assertEqual([item.latex for item in arxiv_latex.equations(files)], [r"\mathbf{x} = 1"])

    def test_self_inclusion_does_not_repeat(self) -> None:
        files = {"p.tex": r"\begin{document}\input{p}\input{p}\[ a+b \]\end{document}"}
        self.assertEqual([item.latex for item in arxiv_latex.equations(files)], ["a+b"])


class MatchingTests(unittest.TestCase):
    def equations(self) -> list[arxiv_latex.Equation]:
        return arxiv_latex.equations({"ms.tex": ATTENTION_MAIN, "model.tex": ATTENTION_MODEL})

    def test_attention_formulas_match_their_source_equations(self) -> None:
        glyphs = arxiv_latex.formula_glyphs(ATTENTION.read_bytes(), ATTENTION_FORMULAS)
        self.assertTrue(glyphs["#/texts/90"].startswith("Attention(Q, K, V ) = softmax("))
        matched = arxiv_latex.match([glyphs[item["id"]] for item in ATTENTION_FORMULAS], self.equations())
        self.assertEqual(matched, [
            r"\mathrm{Attention}(Q, K, V) = \mathrm{softmax}(\frac{QK^T}{\sqrt{d_k}})V",
            # Docling split this aligned pair into two regions: each gets its row.
            r"\mathrm{MultiHead}(Q, K, V) = \mathrm{Concat}(\mathrm{head_1}, ..., \mathrm{head_h})W^O",
            r"\text{where}~\mathrm{head_i} = \mathrm{Attention}(QW^Q_i, KW^K_i, VW^V_i)",
            r"\mathrm{FFN}(x)=\max(0, xW_1 + b_1) W_2 + b_2",
            # ...and kept this pair together, so it gets both rows.
            r"\begin{gathered}PE_{(pos,2i)} = sin(pos / 10000^{2i/d_{\text{model}}}) \\ "
            r"PE_{(pos,2i+1)} = cos(pos / 10000^{2i/d_{\text{model}}})\end{gathered}",
            r"lrate = d_{\text{model}}^{-0.5} \cdot \min({step\_num}^{-0.5}, "
            r"{step\_num} \cdot {warmup\_steps}^{-1.5})",
        ])

    def test_unmatched_formulas_get_nothing_and_rows_are_used_once(self) -> None:
        found = arxiv_latex.equations({"m.tex": "\\begin{document}"
                                       r"\[ \alpha_1 + \beta_2 = \gamma_3 + \delta_4 \] \[ E = mc^2 \] \[ \sum_i x_i = 1 \]"})
        self.assertEqual(
            arxiv_latex.match(["∑i xi = 1 (3)", "nothing alike here", "α1 + β2 = γ3 + δ5 (1)", "x"], found),
            # Floats can put formulas out of source order, so that alone doesn't stop a match.
            [r"\sum_i x_i = 1", None, r"\alpha_1 + \beta_2 = \gamma_3 + \delta_4", None],
        )
        # Two regions showing the same equation: only one gets it.
        self.assertEqual(
            arxiv_latex.match(["α1 + β2 = γ3 + δ4", "α1 + β2 = γ3 + δ5"], found),
            [r"\alpha_1 + \beta_2 = \gamma_3 + \delta_4", None],
        )

    def test_order_breaks_ties_between_repeated_equations(self) -> None:
        found = arxiv_latex.equations({"m.tex": "\\begin{document}"
                                       r"\[ a+b=c+d \] \[ x^2 + y^2 = z^2 \] \[ a + b = c + d \]"})
        self.assertEqual(arxiv_latex.match(["x2 + y2 = z2", "a + b = c + d"], found),
                         [r"x^2 + y^2 = z^2", "a + b = c + d"])
        self.assertEqual(arxiv_latex.match(["a + b = c + d", "x2 + y2 = z2"], found),
                         ["a+b=c+d", r"x^2 + y^2 = z^2"])

    def test_region_with_a_stray_line_of_prose_still_matches(self) -> None:
        found = arxiv_latex.equations({"m.tex": "\\begin{document}"
                                       r"\[ \widehat{x}^{(k)} = \frac{x^{(k)} - E[x^{(k)}]}{\sqrt{Var[x^{(k)}]}} \]"})
        glyphs = "xb(k) = x(k) − E[x(k)] p Var[x(k)] ation and variance are c"
        self.assertEqual(arxiv_latex.match([glyphs], found), [found[0].latex])
        # ...but not when the equation is only a small part of the region.
        self.assertEqual(arxiv_latex.match([glyphs + " and a much longer stretch of other text here"], found),
                         [None])

    def test_short_formulas_need_a_near_exact_match(self) -> None:
        found = arxiv_latex.equations({"m.tex": r"\begin{document}\[ a+b=c \]"})
        self.assertEqual(arxiv_latex.match(["a + b = d"], found), [None])
        self.assertEqual(arxiv_latex.match(["a + b = c (2)"], found), ["a+b=c"])
        self.assertEqual(arxiv_latex.match(["a + b"], found), [None])  # Too few glyphs to tell.


class FormulaLatexTests(unittest.TestCase):
    def test_arxiv_pdf_gets_checked_source_latex_by_element(self) -> None:
        source = tar_gz({"ms.tex": ATTENTION_MAIN, "model.tex": ATTENTION_MODEL})
        elements = [{"id": "#/pictures/0", "kind": "picture"}, *ATTENTION_FORMULAS]
        with patch.object(arxiv_latex, "fetch_source", return_value=source) as fetch, \
                patch.object(arxiv_latex, "renders", side_effect=lambda items: [
                    "FFN" not in item for item in items]) as renders:
            latex = arxiv_latex.formula_latex(ATTENTION.name, ATTENTION.read_bytes(), elements)
        fetch.assert_called_once_with("1706.03762v7")
        self.assertEqual(len(renders.call_args.args[0]), 6)
        # The one MathJax rejects is left to the usual path.
        self.assertEqual(set(latex), {item["id"] for item in ATTENTION_FORMULAS} - {"#/texts/109"})
        self.assertTrue(latex["#/texts/90"].startswith(r"\mathrm{Attention}"))

    def test_unchecked_latex_is_kept_when_mathjax_is_unavailable(self) -> None:
        source = tar_gz({"ms.tex": ATTENTION_MAIN, "model.tex": ATTENTION_MODEL})
        with patch.object(arxiv_latex, "fetch_source", return_value=source), \
                patch.object(arxiv_latex, "renders", return_value=None):
            latex = arxiv_latex.formula_latex(ATTENTION.name, ATTENTION.read_bytes(), ATTENTION_FORMULAS)
        self.assertEqual(len(latex), 6)

    def test_nothing_without_formulas_source_or_permission(self) -> None:
        pdf = ATTENTION.read_bytes()
        with patch.object(arxiv_latex, "fetch_source", return_value=None) as fetch:
            self.assertEqual(arxiv_latex.formula_latex(ATTENTION.name, pdf, [{"id": "p", "kind": "picture"}]), {})
            fetch.assert_not_called()
            self.assertEqual(arxiv_latex.formula_latex(ATTENTION.name, pdf, ATTENTION_FORMULAS), {})
            fetch.assert_called_once()
        with patch.dict(os.environ, {"ARXIV_LATEX": "false"}), \
                patch.object(arxiv_latex, "fetch_source") as fetch:
            self.assertEqual(arxiv_latex.formula_latex(ATTENTION.name, pdf, ATTENTION_FORMULAS), {})
            fetch.assert_not_called()

    def test_unexpected_errors_never_escape(self) -> None:
        with patch.object(arxiv_latex, "fetch_source", side_effect=RuntimeError("boom")):
            self.assertEqual(
                arxiv_latex.formula_latex(ATTENTION.name, ATTENTION.read_bytes(), ATTENTION_FORMULAS), {},
            )

    def test_fetch_uses_a_generic_client_and_limits_size(self) -> None:
        import httpx

        requests = []

        def handler(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            return httpx.Response(200, content=b"x" * 50)

        transport = httpx.MockTransport(handler)
        original = httpx.stream

        def stream(method: str, url: str, **kwargs: object):
            kwargs.pop("follow_redirects", None)
            kwargs.pop("timeout", None)
            client = httpx.Client(transport=transport)
            return client.stream(method, url, **kwargs)  # type: ignore[arg-type]

        with patch.object(arxiv_latex.httpx, "stream", stream):
            self.assertEqual(arxiv_latex.fetch_source("1706.03762v7"), b"x" * 50)
            with patch.object(arxiv_latex, "MAX_DOWNLOAD_BYTES", 10):
                self.assertIsNone(arxiv_latex.fetch_source("1706.03762v7"))
        self.assertEqual(str(requests[0].url), "https://arxiv.org/e-print/1706.03762v7")
        self.assertEqual(requests[0].headers["user-agent"], arxiv_latex.USER_AGENT)
        self.assertIs(httpx.stream, original)


class MathJaxTests(unittest.TestCase):
    def test_mathjax_rejects_unknown_macros(self) -> None:
        results = arxiv_latex.renders([r"\frac{a}{b}", r"\begin{aligned}a &= b\end{aligned}", r"\notamacro x"])
        if results is None:
            self.skipTest("Chromium or the MathJax CDN is unavailable")
        self.assertEqual(results, [True, True, False])


if __name__ == "__main__":
    unittest.main()
