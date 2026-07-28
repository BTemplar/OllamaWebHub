from django import template
from django.utils.safestring import mark_safe
import html
import logging
import re
import uuid

import markdown as md
import nh3
from pygments import highlight
from pygments.lexers import get_lexer_by_name
from pygments.formatters import HtmlFormatter

logger = logging.getLogger(__name__)
register = template.Library()

# Allow common Markdown HTML plus Pygments/code-header markup.
_ALLOWED_TAGS = {
    "a",
    "abbr",
    "b",
    "blockquote",
    "br",
    "button",
    "code",
    "div",
    "em",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "hr",
    "i",
    "li",
    "ol",
    "p",
    "pre",
    "span",
    "strong",
    "sub",
    "sup",
    "table",
    "tbody",
    "td",
    "th",
    "thead",
    "tr",
    "ul",
}

_ALLOWED_ATTRIBUTES = {
    "a": {"href", "title"},
    "abbr": {"title"},
    "button": {"class", "type", "data-clipboard-target", "data-target", "data-lang"},
    "code": {"class"},
    "div": {"class", "id"},
    "pre": {"class"},
    "span": {"class"},
    "td": {"align", "colspan", "rowspan"},
    "th": {"align", "colspan", "rowspan"},
}

_ALLOWED_URL_SCHEMES = {"http", "https", "mailto"}


def _sanitize_html(raw_html: str) -> str:
    """Strip dangerous HTML while keeping Markdown and code-block chrome."""
    return nh3.clean(
        raw_html,
        tags=_ALLOWED_TAGS,
        attributes=_ALLOWED_ATTRIBUTES,
        url_schemes=_ALLOWED_URL_SCHEMES,
        link_rel="noopener noreferrer",
    )


def process_code_blocks(text: str) -> list:
    """
    Processes code blocks in the given text.

    Args:
        text (str): The text to process.

    Returns:
        list: A list of tuples containing the processed code blocks.
    """
    pattern = re.compile(
        r"(?P<code>```(?P<lang>\w+)\n(?P<content>.*?)\n```)",
        re.DOTALL,
    )

    parts = []
    last_end = 0

    for match in pattern.finditer(text):
        start = match.start()
        if start > last_end:
            parts.append(("text", text[last_end:start]))

        lang = match.group("lang").lower()
        code_content = match.group("content")
        parts.append(("code", lang, code_content))
        last_end = match.end()

    if last_end < len(text):
        parts.append(("text", text[last_end:]))

    return parts


@register.filter(name="markdown")
def markdown_filter(text: str):
    """
    Converts a markdown text to sanitized HTML.

    Args:
        text (str): The markdown text to convert.

    Returns:
        str: The converted HTML (marked safe after sanitization).
    """
    if text is None:
        text = ""
    try:
        processed_parts = []
        parts = process_code_blocks(text)

        for part in parts:
            if part[0] == "text":
                html_part = md.markdown(part[1], extensions=["tables", "extra"])
                processed_parts.append(_sanitize_html(html_part))
            elif part[0] == "code":
                lang, code = part[1], part[2]
                block_id = f"code-{uuid.uuid4().hex[:8]}"

                try:
                    lexer = get_lexer_by_name(lang, stripall=True)
                    lang_name = lexer.name
                except Exception:
                    lexer = get_lexer_by_name("text")
                    lang_name = lang if lang else "Code"

                formatter = HtmlFormatter(
                    cssclass="codehilite",
                    linenos=False,
                    style="default",
                )
                highlighted = highlight(code, lexer, formatter)

                safe_lang = html.escape(lang, quote=True)
                safe_lang_name = html.escape(lang_name)
                header = (
                    f'<div class="code-header">'
                    f"<span>{safe_lang_name}</span>"
                    f'<div class="code-actions">'
                    f'<button type="button" class="btn btn-primary mt-3 copy-btn" '
                    f'data-clipboard-target="#{block_id}">Copy</button>'
                    f'<button type="button" class="btn btn-primary mt-3 download-btn" '
                    f'data-target="#{block_id}" data-lang="{safe_lang}">Download</button>'
                    f"</div>"
                    f"</div>"
                )

                processed_parts.append(
                    f"{header}"
                    f'<div id="{block_id}" class="code-block">'
                    f"{highlighted}"
                    f"</div>"
                )

        final_html = "\n".join(processed_parts)
        return mark_safe(
            f'<div class="markdown-content">{_sanitize_html(final_html)}</div>'
        )

    except Exception as e:
        logger.error("Markdown processing error: %s", e)
        return mark_safe(f"<pre>{html.escape(str(text))}</pre>")
