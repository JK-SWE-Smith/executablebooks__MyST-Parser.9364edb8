"""Convert HTML to docutils nodes."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from docutils import nodes

from myst_parser.parsers.parse_html import Data, tokenize_html
from myst_parser.warnings_ import MystWarnings

if TYPE_CHECKING:
    from .base import DocutilsRenderer


def make_error(
    document: nodes.document, error_msg: str, text: str, line_number: int
) -> nodes.system_message:
    return document.reporter.error(
        error_msg,
        nodes.literal_block(text, text),
        line=line_number,
    )


OPTION_KEYS_IMAGE = {"class", "alt", "height", "width", "align", "name"}
# note: docutils also has scale and target

OPTION_KEYS_ADMONITION = {"class", "name"}

# See https://github.com/micromark/micromark-extension-gfm-tagfilter
RE_FLOW = re.compile(
    r"<(\/?)(iframe|noembed|noframes|plaintext|script|style|title|textarea|xmp)(?=[\t\n\f\r />])",
    re.IGNORECASE,
)


def default_html(text: str, source: str, line_number: int) -> list[nodes.Element]:
    raw_html = nodes.raw("", text, format="html")
    raw_html.source = source
    raw_html.line = line_number
    return [raw_html]


def html_to_nodes(text: str, line_number: int, renderer: DocutilsRenderer
    ) -> list[nodes.Element]:
    """Convert HTML to docutils nodes."""
    from .base import DocutilsRenderer
    
    # Check for raw HTML tags that should not be parsed
    if RE_FLOW.search(text):
        # Return raw HTML for certain tags that should not be parsed
        return default_html(text, renderer.source, line_number)
    
    # Tokenize the HTML
    tokens = tokenize_html(text)
    
    # Process tokens and convert to nodes
    return _tokens_to_nodes(tokens, line_number, renderer)


def _tokens_to_nodes(
    tokens: list[Data], line_number: int, renderer: DocutilsRenderer
) -> list[nodes.Element]:
    """Convert HTML tokens to docutils nodes."""
    from .base import DocutilsRenderer
    
    # This is a placeholder - the actual implementation would process
    # the tokens and create appropriate docutils nodes
    # Based on the token types from tokenize_html, we would handle:
    # - Opening tags -> create element nodes
    # - Closing tags -> close element nodes
    # - Text -> create Text nodes
    # - Comments -> create raw nodes or ignore
    
    result: list[nodes.Element] = []
    
    for token in tokens:
        if token.type == "tag":
            # Handle HTML tag
            tag_name = token.name.lower()
            
            if tag_name == "img":
                # Handle image tag
                image_node = nodes.image()
                image_node["uri"] = token.attributes.get("src", "")
                image_node["alt"] = token.attributes.get("alt", "")
                
                # Apply optional attributes
                for key in OPTION_KEYS_IMAGE:
                    if key in token.attributes and key not in ("src", "alt"):
                        image_node[key] = token.attributes[key]
                
                image_node.line = line_number
                result.append(image_node)
                
            elif tag_name in ("admonition", "attention", "caution", "danger", 
                              "error", "hint", "important", "note", "tip", "warning"):
                # Handle admonition tags
                admonition_node = nodes.admonition()
                title = token.attributes.get("title", "")
                if title:
                    title_node = nodes.title(title, title)
                    admonition_node.append(title_node)
                
                # Apply classes
                classes = token.attributes.get("class", "").split()
                if classes:
                    admonition_node["classes"] = classes
                
                admonition_node.line = line_number
                result.append(admonition_node)
                
            else:
                # For other tags, create a container element
                container = nodes.container()
                container.line = line_number
                result.append(container)
                
        elif token.type == "text":
            # Handle text content
            if token.content:
                text_node = nodes.Text(token.content)
                result.append(text_node)
                
        elif token.type == "comment":
            # Handle comments - typically ignored or stored as raw
            pass
    
    return result
