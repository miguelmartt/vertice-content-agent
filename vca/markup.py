"""De HTML a texto: para enseñarle a la IA un artículo ya publicado y para saber qué hay en una página.

`html_to_markup` devuelve el mismo marcado con el que la IA escribe los borradores (**negrita**, `código`,
[texto](/ruta), listas, tablas y bloques de código), así al mejorar un artículo ve también sus enlaces.
"""

from __future__ import annotations

import html
import re
from html.parser import HTMLParser
from typing import Dict, List, Optional, Tuple

from .drafts import bars

HEADINGS = {"h1": "## ", "h2": "## ", "h3": "### ", "h4": "### ", "h5": "### ", "h6": "### "}


class _Converter(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.blocks: List[str] = []
        self.buffer: List[str] = []
        self.prefix = ""
        self.lists: List[str] = []
        self.links: List[str] = []
        self.quotes: List[str] = []  # etiquetas que han abierto una cita, para cerrarla con la suya
        self.divs: List[bool] = []
        self.pre: Optional[List[str]] = None
        self.language = ""
        self.row: Optional[List[str]] = None
        self.header_row = False

    def flush(self) -> None:
        text = re.sub(r"\s+", " ", "".join(self.buffer)).strip()
        self.buffer = []
        if not text:
            return
        if self.row is not None:
            self.row.append(bars(text, "\\|"))
            return
        prefix = "> " if self.quotes and not self.prefix else self.prefix
        self.blocks.append(prefix + text)
        self.prefix = ""

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        attr: Dict[str, str] = {k: v or "" for k, v in attrs}
        if tag in HEADINGS:
            self.flush()
            self.prefix = HEADINGS[tag]
        elif tag in ("p", "section", "article", "figure"):
            self.flush()
        elif tag in ("ul", "ol"):
            self.flush()
            self.lists.append(tag)
        elif tag == "li":
            self.flush()
            self.prefix = "1. " if self.lists and self.lists[-1] == "ol" else "- "
        elif tag == "blockquote":
            self.flush()
            self.quotes.append(tag)
        elif tag == "div":
            self.flush()
            callout = "callout" in attr.get("class", "")
            self.divs.append(callout)
            if callout:
                self.quotes.append(tag)
        elif tag == "pre":
            self.flush()
            self.pre, self.language = [], ""
        elif tag == "code":
            if self.pre is None:
                self.buffer.append("`")
            else:
                match = re.search(r"language-([\w-]+)", attr.get("class", ""))
                self.language = match.group(1) if match else ""
        elif tag in ("strong", "b"):
            self.buffer.append("**")
        elif tag == "a":
            self.links.append(attr.get("href", ""))
            self.buffer.append("[")
        elif tag == "tr":
            self.flush()
            self.row, self.header_row = [], False
        elif tag in ("td", "th"):
            self.flush()
            self.header_row = self.header_row or tag == "th"
        elif tag == "br":
            self.buffer.append(" ")

    def handle_endtag(self, tag: str) -> None:
        if tag in HEADINGS or tag in ("p", "li", "section", "article", "figure"):
            self.flush()
        elif tag in ("ul", "ol"):
            self.flush()
            if self.lists:
                self.lists.pop()
        elif tag == "blockquote":
            self.flush()
            if self.quotes:
                self.quotes.pop()
        elif tag == "div":
            self.flush()
            if self.divs and self.divs.pop() and self.quotes:
                self.quotes.pop()
        elif tag == "pre" and self.pre is not None:
            code = "".join(self.pre).strip("\n")
            self.pre = None
            self.blocks.append(f"```{self.language}\n{code}\n```")
        elif tag == "code" and self.pre is None:
            self.buffer.append("`")
        elif tag in ("strong", "b"):
            self.buffer.append("**")
        elif tag == "a" and self.links:
            self.buffer.append(f"]({self.links.pop()})")
        elif tag in ("td", "th"):
            if self.row is not None and not "".join(self.buffer).strip():
                self.row.append("")
            self.flush()
        elif tag == "tr" and self.row is not None:
            row, self.row = self.row, None
            self.blocks.append("| " + " | ".join(row) + " |")
            if self.header_row:
                self.blocks.append("|" + " --- |" * len(row))

    def handle_data(self, data: str) -> None:
        if self.pre is not None:
            self.pre.append(data)
        else:
            self.buffer.append(data)


def html_to_markup(source: str) -> str:
    parser = _Converter()
    parser.feed(source)
    parser.close()
    parser.flush()
    out = ""
    for block in parser.blocks:
        # Las listas y las filas de una tabla van seguidas; lo demás, separado por una línea en blanco.
        tight = out and block[:2] in ("- ", "1.", "| ", "|-", "| -") and out.rsplit("\n", 1)[-1][:2] == block[:2]
        tight = tight or bool(out and block.startswith("|") and out.rsplit("\n", 1)[-1].startswith("|"))
        out += ("" if not out else "\n" if tight else "\n\n") + block
    return out


def page_text(source: str) -> str:
    """El texto visible de una página, sin etiquetas, scripts ni estilos."""
    source = re.sub(r"<(script|style|template)\b.*?</\1\s*>", " ", source, flags=re.S | re.I)
    # Un «<» suelto (a < b, <=>) es texto, como en el navegador: una etiqueta empieza por letra, /, ! o ?.
    return html.unescape(re.sub(r"<[A-Za-z/!?][^>]*>", "", source))
