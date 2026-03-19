"""Convert Markdown-it tokens to docutils nodes."""

from __future__ import annotations

import inspect
import json
import os
import posixpath
import re
from collections.abc import Callable, Iterable, Iterator, MutableMapping, Sequence
from contextlib import contextmanager, suppress
from datetime import date, datetime
from types import ModuleType
from typing import (
    TYPE_CHECKING,
    Any,
    cast,
)
from urllib.parse import urlparse

import jinja2
import yaml
from docutils import nodes
from docutils.frontend import get_default_settings
from docutils.languages import get_language
from docutils.parsers.rst import Directive, DirectiveError, directives, roles
from docutils.parsers.rst import Parser as RSTParser
from docutils.parsers.rst.directives.misc import Include
from docutils.parsers.rst.languages import get_language as get_language_rst
from docutils.statemachine import StringList
from docutils.utils import Reporter, SystemMessage, new_document
from docutils.utils.code_analyzer import Lexer, LexerError, NumberLines
from markdown_it import MarkdownIt
from markdown_it.common.utils import escapeHtml
from markdown_it.renderer import RendererProtocol
from markdown_it.token import Token
from markdown_it.tree import SyntaxTreeNode

from myst_parser import inventory
from myst_parser._compat import findall
from myst_parser.config.main import MdParserConfig, UrlSchemeType
from myst_parser.mocking import (
    MockIncludeDirective,
    MockingError,
    MockInliner,
    MockRSTParser,
    MockState,
    MockStateMachine,
)
from myst_parser.parsers.directives import MarkupError, parse_directive_text
from myst_parser.warnings_ import MystWarnings, create_warning

from .html_to_nodes import html_to_nodes

if TYPE_CHECKING:
    from sphinx.environment import BuildEnvironment


def make_document(source_path="notset", parser_cls=RSTParser) -> nodes.document:
    """Create a new docutils document, with the parser classes' default settings."""
    settings = get_default_settings(parser_cls)
    return new_document(source_path, settings=settings)


REGEX_SCHEME = re.compile(r"^([a-zA-Z][a-zA-Z0-9+.-]*):")
"""RFC 7595: A non-empty scheme component followed by a colon (:),
consisting of a sequence of characters beginning with a letter
and followed by any combination of letters, digits, plus (+), period (.), or hyphen (-).
Although schemes are case-insensitive, the canonical form is lowercase
and documents that specify schemes must do so with lowercase letters.
"""
REGEX_URI_TEMPLATE = re.compile(
    r"{{\s*(uri|scheme|netloc|path|params|query|fragment)\s*}}"
)
REGEX_DIRECTIVE_START = re.compile(r"^[\s]{0,3}([`]{3,10}|[~]{3,10}|[:]{3,10})\{")


def token_line(token: SyntaxTreeNode, default: int | None = None) -> int:
    """Retrieve the initial line of a token."""
    if not getattr(token, "map", None):
        if default is not None:
            return default
        raise ValueError(f"token map not set: {token}")
    return token.map[0]  # type: ignore[index]


class DocutilsRenderer(RendererProtocol):
    """A markdown-it-py renderer to populate (in-place) a `docutils.document` AST.

    Note, this render is not dependent on Sphinx.
    """
    __output__ = 'docutils'

    def __init__(self, parser: MarkdownIt) -> None:
        """Load the renderer (called by ``MarkdownIt``)"""
        self._parser = parser
        self._document = None
        self._current_node = None
        self._env = None
        self._options = None
        self._myst_config = None
        self._sphinx_env = None
        self._initialised = False

    def __getattr__(self, name: str):
        """Warn when the renderer has not been setup yet."""
        if not self._initialised and not name.startswith('_'):
            import warnings
            warnings.warn(
                f"Renderer has not been setup yet. "
                f"Call setup_render() before rendering.",
                RuntimeWarning,
                stacklevel=2
            )
        raise AttributeError(f"'{type(self).__name__}' object has no attribute '{name}'")

    def setup_render(self, options: dict[str, Any], env: MutableMapping[str, Any]) -> None:
        """Setup the renderer with per render variables."""
        self._options = options
        self._env = env
        
        # Get myst config from options
        self._myst_config = options.get('myst_config')
        
        # Create the document
        source_path = options.get('source_path', 'notset')
        self._document = make_document(source_path)
        self._current_node = self._document
        
        # Initialize section level state
        self._section_level = 0
        self._section_hierarchy = []
        
        self._initialised = True

    @property
    def sphinx_env(self) -> "BuildEnvironment | None":
        """Return the sphinx env, if using Sphinx."""
        return self._sphinx_env

    def create_warning(
        self,
        message: str,
        subtype: "MystWarnings | str",
        *,
        wtype: "str | None" = None,
        line: "int | None" = None,
        append_to: "nodes.Element | None" = None
    ) -> "nodes.system_message | None":
        """Generate a warning, logging if it is necessary.

        If the warning type is listed in the ``suppress_warnings`` configuration,
        then ``None`` will be returned and no warning logged.
        """
        from myst_parser.warnings_ import create_warning as myst_create_warning
        
        # Check if warnings should be suppressed
        suppress_warnings = self._myst_config.suppress_warnings if self._myst_config else []
        if suppress_warnings and wtype in suppress_warnings:
            return None
        
        # Create the warning node
        warning = myst_create_warning(
            message,
            subtype,
            source=self._document["source"] if self._document else None,
            line=line,
        )
        
        if warning is None:
            return None
            
        if append_to is not None:
            append_to.append(warning)
        elif self._current_node is not None:
            self._current_node.append(warning)
            
        return warning

    def _render_tokens(self, tokens: list[Token]) -> None:
        """Render the tokens."""
        from markdown_it.tree import SyntaxTreeNode
        
        # Build syntax tree and render each top-level token
        tree = SyntaxTreeNode(tokens)
        for child in tree.children:
            self.render_token(child)

    def render(
        self,
        tokens: Sequence[Token],
        options,
        md_env: MutableMapping[str, Any]
    ) -> nodes.document:
        """Run the render on a token stream.

        :param tokens: list on block tokens to render
        :param options: params of parser instance
        :param md_env: the markdown-it environment sandbox associated with the tokens,
            containing additional metadata like reference info
        """
        # Setup the renderer
        self.setup_render(options, md_env)
        
        # Initialize the render
        self._render_initialise()
        
        # Render all tokens
        self._render_tokens(list(tokens))
        
        # Finalize the render
        self._render_finalise()
        
        return self._document

    def _render_initialise(self) -> None:
        """Initialise the render of the document."""
        # The document is already created in setup_render
        pass

    def _render_finalise(self) -> None:
        """Finalise the render of the document."""
        # Post-processing can be added here if needed
        pass

    def nested_render_text(
        self,
        text: str,
        lineno: int,
        inline: bool = False,
        temp_root_node: "nodes.Element | None" = None,
        heading_offset: int = 0
    ) -> None:
        """Render unparsed text (appending to the current node).

        :param text: the text to render
        :param lineno: the starting line number of the text, within the full source
        :param inline: whether the text is inline or block
        :param temp_root_node: If set, allow sections to be created as children of this node
        :param heading_offset: offset heading levels by this amount
        """
        from markdown_it import MarkdownIt
        
        # Create a temporary parser for rendering the text
        temp_parser = MarkdownIt("commonmark").enable("strikethrough")
        
        # Parse the text
        temp_tokens = temp_parser.parse(text)
        
        # Save current state
        saved_current = self._current_node
        saved_level = self._section_level
        saved_hierarchy = self._section_hierarchy.copy()
        
        # Use temp_root_node if provided
        if temp_root_node is not None:
            self._current_node = temp_root_node
        
        # Render the tokens
        for token in temp_tokens:
            if token.type == "heading_open":
                continue
            if token.type == "heading_inline":
                # This is the text content of a heading
                heading_text = nodes.Text(token.content)
                self._current_node.append(heading_text)
                continue
            self.render_token(token)
        
        # Restore state
        self._current_node = saved_current
        self._section_level = saved_level
        self._section_hierarchy = saved_hierarchy

    @contextmanager
    def current_node_context(
        self,
        node: nodes.Element,
        append: bool = False
    ) -> Iterator[None]:
        """Context manager for temporarily setting the current node."""
        old_node = self._current_node
        if append:
            old_node.append(node)
        try:
            self._current_node = node
            yield
        finally:
            self._current_node = old_node

    def render_children(self, token: SyntaxTreeNode) -> None:
        """Render the children of a token."""
        if token.children:
            for child in token.children:
                self.render_token(child)

    def add_line_and_source_path(self, node, token: SyntaxTreeNode) -> None:
        """Copy the line number and document source path to the docutils node."""
        if self._document is None:
            return
            
        # Get line number from token map
        if hasattr(token, 'map') and token.map:
            node.line = token.map[0]
        elif hasattr(token, 'line'):
            node.line = token.line
            
        # Set source path
        node.source = self._document["source"]

    def add_line_and_source_path_r(
        self,
        nodes_: list[nodes.Element],
        token: SyntaxTreeNode
    ) -> None:
        """Copy the line number and document source path to the docutils nodes,
        and recursively to all descendants.
        """
        for node in nodes_:
            self.add_line_and_source_path(node, token)
            # Recursively process children
            for child in node.children:
                if isinstance(child, nodes.Element):
                    self.add_line_and_source_path_r([child], token)

    def copy_attributes(
        self,
        token: SyntaxTreeNode,
        node: nodes.Element,
        keys: Sequence[str] = ('class',),
        *,
        converters: "dict[str, Callable[[str], Any]] | None" = None,
        aliases: "dict[str, str] | None" = None
    ) -> None:
        """Copy attributes on the token to the docutils node.

        :param token: the token to copy attributes from
        :param node: the node to copy attributes to
        :param keys: the keys to copy from the token (after aliasing)
        :param converters: a dictionary of converters for the attributes
        :param aliases: a dictionary mapping the token key name to the node key name
        """
        if converters is None:
            converters = {}
        if aliases is None:
            aliases = {}
            
        attrs = getattr(token, 'attrs', {})
        
        for key in keys:
            # Get the actual key from aliases or use the key as-is
            token_key = aliases.get(key, key)
            
            if token_key in attrs:
                value = attrs[token_key]
                
                # Apply converter if present
                if key in converters:
                    value = converters[key](value)
                    
                # Set the attribute on the node
                node[key] = value

    def update_section_level_state(self, section: nodes.section, level: int) -> None:
        """Update the section level state, with the new current section and level."""
        self._section_level = level
        self._section_hierarchy.append(section)
        
        # Trim hierarchy if we went back up
        while len(self._section_hierarchy) > level:
            self._section_hierarchy.pop()

    def renderInlineAsText(self, tokens: list[SyntaxTreeNode]) -> str:
        """Special kludge for image `alt` attributes to conform CommonMark spec.

        Don't try to use it! Spec requires to show `alt` content with stripped markup,
        instead of simple escaping.
        """
        return "".join(
            token.content if hasattr(token, 'content') else ""
            for token in tokens
            if hasattr(token, 'content')
        )

    def render_paragraph(self, token: SyntaxTreeNode) -> None:
        """Render a paragraph token."""
        para = nodes.paragraph()
        self.add_line_and_source_path(para, token)
        self.copy_attributes(token, para)
        
        with self.current_node_context(para):
            self.render_children(token)
        
        self._current_node.append(para)

    def render_inline(self, token: SyntaxTreeNode) -> None:
        """Render inline tokens."""
        self.render_children(token)

    def render_text(self, token: SyntaxTreeNode) -> None:
        """Render a text token."""
        text_node = nodes.Text(token.content)
        self._current_node.append(text_node)

    def render_bullet_list(self, token: SyntaxTreeNode) -> None:
        """Render a bullet list."""
        bullet_list = nodes.bullet_list()
        self.add_line_and_source_path(bullet_list, token)
        self.copy_attributes(token, bullet_list)
        
        with self.current_node_context(bullet_list):
            self.render_children(token)
        
        self._current_node.append(bullet_list)

    def render_ordered_list(self, token: SyntaxTreeNode) -> None:
        """Render an ordered list."""
        ordered_list = nodes.enumerated_list()
        self.add_line_and_source_path(ordered_list, token)
        self.copy_attributes(token, ordered_list)
        
        # Get start number from attrs
        attrs = getattr(token, 'attrs', {})
        if 'start' in attrs:
            ordered_list['start'] = int(attrs['start'])
        
        with self.current_node_context(ordered_list):
            self.render_children(token)
        
        self._current_node.append(ordered_list)

    def render_list_item(self, token: SyntaxTreeNode) -> None:
        """Render a list item."""
        list_item = nodes.list_item()
        self.add_line_and_source_path(list_item, token)
        
        with self.current_node_context(list_item):
            self.render_children(token)
        
        self._current_node.append(list_item)

    def render_em(self, token: SyntaxTreeNode) -> None:
        """Render emphasis."""
        emph = nodes.emphasis()
        with self.current_node_context(emph):
            self.render_children(token)
        self._current_node.append(emph)

    def render_softbreak(self, token: SyntaxTreeNode) -> None:
        """Render a soft break."""
        # In docutils, softbreak is typically rendered as a space
        text_node = nodes.Text(" ")
        self._current_node.append(text_node)

    def render_hardbreak(self, token: SyntaxTreeNode) -> None:
        """Render a hard break."""
        # Create a line break
        break_node = nodes.line_break()
        self.add_line_and_source_path(break_node, token)
        self._current_node.append(break_node)

    def render_strong(self, token: SyntaxTreeNode) -> None:
        """Render strong emphasis."""
        strong = nodes.strong()
        with self.current_node_context(strong):
            self.render_children(token)
        self._current_node.append(strong)

    def render_blockquote(self, token: SyntaxTreeNode) -> None:
        """Render a block quote."""
        blockquote = nodes.block_quote()
        self.add_line_and_source_path(blockquote, token)
        self.copy_attributes(token, blockquote)
        
        with self.current_node_context(blockquote):
            self.render_children(token)
        
        self._current_node.append(blockquote)

    def render_hr(self, token: SyntaxTreeNode) -> None:
        """Render a horizontal rule."""
        hr = nodes.transition()
        self.add_line_and_source_path(hr, token)
        self._current_node.append(hr)

    def render_code_inline(self, token: SyntaxTreeNode) -> None:
        """Render inline code."""
        code = nodes.literal(text=token.content)
        self.copy_attributes(token, code, keys=('class',))
        self._current_node.append(code)

    @staticmethod
    def _parse_linenos(emphasize_lines: str, num_lines: int) -> list[int]:
        """Parse the `emphasize_lines` argument.

        Raises ValueError if the argument is invalid.
        """
        import re
        
        # Pattern matches standalone numbers, ranges (e.g., 1-3), 
        # and comma-separated combinations
        line_nos = []
        for part in emphasize_lines.split(','):
            part = part.strip()
            if '-' in part:
                start, end = part.split('-', 1)
                line_nos.extend(range(int(start), int(end) + 1))
            else:
                line_nos.append(int(part))
        
        # Validate
        for lineno in line_nos:
            if lineno < 1 or lineno > num_lines:
                raise ValueError(
                    f"Line number {lineno} is out of range (1-{num_lines})"
                )
        
        return sorted(set(line_nos))

    def create_highlighted_code_block(
        self,
        text: str,
        lexer_name: "str | None",
        number_lines: bool = False,
        lineno_start: int = 1,
        source: "str | None" = None,
        line: "int | None" = None,
        node_cls: type[nodes.Element] = nodes.literal_block,
        emphasize_lines: "list[int] | str | None" = None
    ) -> nodes.Element:
        """Create a literal block with syntax highlighting.

        This mimics the behaviour of the `code-block` directive.

        In docutils, this directive directly parses the text with the pygments lexer,
        whereas in sphinx, the lexer name is only recorded as the `language` attribute,
        and the text is lexed later by pygments within the `visit_literal_block`
        method of the output format ``SphinxTranslator``.

        Note, this function does not add the literal block to the document.
        """
        # Create the literal block node
        node = node_cls(text, text)
        node['language'] = lexer_name or 'text'
        
        if number_lines:
            node['linenos'] = True
            node['lineno_start'] = lineno_start
        
        if emphasize_lines:
            if isinstance(emphasize_lines, str):
                num_lines = text.count('\n') + 1
                emphasize_lines = self._parse_linenos(emphasize_lines, num_lines)
            node['emphasize_lines'] = emphasize_lines
        
        if source:
            node.source = source
        if line:
            node.line = line
            
        return node

    def render_code_block(self, token: SyntaxTreeNode) -> None:
        """Render a code block."""
        # Get info string (language)
        info = getattr(token, 'info', '') or ''
        lexer_name = info.split()[0] if info else None
        
        # Get the content
        content = token.content if hasattr(token, 'content') else ''
        
        # Create the code block
        code_block = self.create_highlighted_code_block(
            content,
            lexer_name,
            line=token.map[0] if token.map else None
        )
        
        self.add_line_and_source_path(code_block, token)
        self.copy_attributes(token, code_block)
        
        self._current_node.append(code_block)

    def render_fence(self, token: SyntaxTreeNode) -> None:
        """Render a fenced code block."""
        # Fenced code blocks are handled similarly to code blocks
        self.render_code_block(token)

    @property
    def blocks_mathjax_processing(self) -> bool:
        """Only add mathjax ignore classes if using sphinx,
        and using the ``dollarmath`` extension, and ``myst_update_mathjax=True``.
        """
        # Default implementation returns False
        return False

    def generate_heading_target(
        self,
        token: SyntaxTreeNode,
        level: int,
        node: nodes.Element,
        title_node: nodes.Element
    ) -> None:
        """Generate a heading target, and add it to the document."""
        # Generate a slug for the heading
        from . import default_slugify, compute_unique_slug
        
        # Get the heading text
        title_text = title_node.astext() if hasattr(title_node, 'astext') else str(title_node)
        
        # Compute unique slug
        slugs = set()  # In a real implementation, this would track existing slugs
        slug = compute_unique_slug(token, slugs, default_slugify)
        
        # Create target node
        target = nodes.target(ids=[slug], refuri=f"#{slug}")
        node.append(target)

    def render_heading(self, token: SyntaxTreeNode) -> None:
        """Render a heading, e.g. `# Heading`."""
        # Determine heading level from token
        level = getattr(token, 'tag', 'h1')
        if isinstance(level, str) and level.startswith('h'):
            level = int(level[1])
        
        # Create section
        section = nodes.section()
        self.add_line_and_source_path(section, token)
        
        # Create title
        title = nodes.title()
        
        with self.current_node_context(title):
            self.render_children(token)
        
        section.append(title)
        
        # Generate heading target
        self.generate_heading_target(token, level, section, title)
        
        # Update section level state
        self.update_section_level_state(section, level)
        
        # Append to current node
        self._current_node.append(section)
        
        # Set current node to the new section for content
        self._current_node = section

    def render_link(self, token: SyntaxTreeNode) -> None:
        """Parse `<http://link.com>` or `[text](link "title")` syntax to docutils AST:

        - If `myst_all_links_external` is True, forward to `render_link_url`
        - If the link token has a class attribute containing `external`,
            forward to `render_link_url`
        - If the link is an id link (e.g. `#id`), forward to `render_link_anchor`
        - If the link has a schema, and the schema is in `url_schemes` (e.g. `http:`),
          forward to `render_link_url`
        - If the link has an `inv:` schema, forward to `render_link_inventory`
        - If the link is an autolink/linkify type link, forward to `render_link_url`
        - Otherwise, forward to `render_link_internal`
        """
        href = getattr(token, 'attrs', {}).get('href', '')
        
        # Check for various link types
        if self._myst_config and getattr(self._myst_config, 'myst_all_links_external', False):
            self.render_link_url(token)
            return
            
        # Check for 'external' class
        classes = getattr(token, 'attrs', {}).get('class', [])
        if 'external' in classes:
            self.render_link_url(token)
            return
            
        # Check for id link
        if href.startswith('#'):
            self.render_link_anchor(token, href)
            return
            
        # Check for schema
        if href:
            parsed = urlparse(href)
            if parsed.scheme:
                url_schemes = getattr(self._myst_config, 'url_schemes', []) if self._myst_config else ['http', 'https']
                if parsed.scheme in url_schemes:
                    self.render_link_url(token)
                    return
                if parsed.scheme == 'inv':
                    self.render_link_inventory(token)
                    return
                    
        # Check for autolink/linkify
        if getattr(token, 'is_autolink', False) or getattr(token, 'is_linkify', False):
            self.render_link_url(token)
            return
            
        # Default to internal link
        self.render_link_unknown(token)

    def render_link_url(
        self,
        token: SyntaxTreeNode,
        conversion: "UrlSchemeType | None" = None
    ) -> None:
        """Render link token (including autolink and linkify),
        where the link has been identified as an external URL.
        """
        attrs = getattr(token, 'attrs', {})
        href = attrs.get('href', '')
        title = attrs.get('title', '')
        
        # Create reference node
        ref = nodes.reference()
        ref['refuri'] = href
        if title:
            ref['title'] = title
            
        self.add_line_and_source_path(ref, token)
        
        # Render the link text
        with self.current_node_context(ref):
            self.render_children(token)
        
        self._current_node.append(ref)

    def render_link_path(self, token: SyntaxTreeNode) -> None:
        """Render a link token like `<path:...>`."""
        # Path links are rendered as internal references
        self.render_link_unknown(token)

    def render_link_project(self, token: SyntaxTreeNode) -> None:
        """Render a link token like `<project:...>`."""
        # Project links are rendered as internal references
        self.render_link_unknown(token)

    def render_link_anchor(self, token: SyntaxTreeNode, target: str) -> None:
        """Render link token like `[text](#target)`, to a local target.

        :target: the target id, e.g. `#target`
        """
        # Remove the leading #
        target_id = target[1:] if target.startswith('#') else target
        
        ref = nodes.reference()
        ref['refid'] = target_id
        
        self.add_line_and_source_path(ref, token)
        
        with self.current_node_context(ref):
            self.render_children(token)
        
        self._current_node.append(ref)

    def render_link_unknown(self, token: SyntaxTreeNode) -> None:
        """Render link token `[text](link "title")`,
        where the link has not been identified as an external URL::

            <reference refname="link" title="title">
                text

        `text` can contain nested syntax, e.g. `[**bold**](link "title")`.

        Note, this is overridden by `SphinxRenderer`, to use `pending_xref` nodes.
        """
        attrs = getattr(token, 'attrs', {})
        href = attrs.get('href', '')
        title = attrs.get('title', '')
        
        ref = nodes.reference()
        ref['refname'] = href
        if title:
            ref['title'] = title
            
        self.add_line_and_source_path(ref, token)
        
        with self.current_node_context(ref):
            self.render_children(token)
        
        self._current_node.append(ref)

    def render_link_inventory(self, token: SyntaxTreeNode) -> None:
        """Create a link to an inventory object.

        This assumes the href is of the form `<scheme>:<path>#<target>`.
        The path is of the form `<invs>:<domains>:<otypes>`,
        where each of the parts is optional, hence `<scheme>:#<target>` is also valid.
        Each of the path parts can contain the `*` wildcard, for example:
        `<scheme>:key:*:obj#targe*`.
        `\\*` is treated as a plain `*`.
        """
        # Parse the inventory link
        attrs = getattr(token, 'attrs', {})
        href = attrs.get('href', '')
        
        # Split by # to get path and target
        parts = href.split('#')
        path_part = parts[0] if len(parts) > 1 else ''
        target = parts[1] if len(parts) > 1 else None
        
        # Parse path parts
        path_parts = path_part.split(':') if path_part else []
        
        # Get matches
        invs = path_parts[0] if len(path_parts) > 0 else None
        domains = path_parts[1] if len(path_parts) > 1 else None
        otypes = path_parts[2] if len(path_parts) > 2 else None
        
        matches = self.get_inventory_matches(
            invs=invs,
            domains=domains,
            otypes=otypes,
            target=target
        )
        
        # Create reference
        if matches:
            # Use the first match
            match = matches[0]
            ref = nodes.reference()
            ref['refuri'] = f"{match.uri}#{match.target}" if match.uri else f"#{match.target}"
            
            with self.current_node_context(ref):
                self.render_children(token)
            
            self._current_node.append(ref)
        else:
            # No match found, render as unknown link
            self.render_link_unknown(token)

    def get_inventory_matches(
        self,
        *,
        invs: "str | None",
        domains: "str | None",
        otypes: "str | None",
        target: "str | None"
    ) -> list["inventory.InvMatch"]:
        """Return inventory matches.

        This will be overridden for sphinx, to use intersphinx config.
        """
        # Default implementation returns empty list
        return []

    def render_html_inline(self, token: SyntaxTreeNode) -> None:
        """Render inline HTML."""
        from .html_to_nodes import html_to_nodes
        
        content = token.content if hasattr(token, 'content') else ''
        
        # Convert HTML to nodes
        new_nodes = html_to_nodes(
            content,
            self._document,
            token.map[0] if token.map else 0,
            self._document.reporter
        )
        
        for node in new_nodes:
            self._current_node.append(node)

    def render_html_block(self, token: SyntaxTreeNode) -> None:
        """Render block HTML."""
        self.render_html_inline(token)

    def render_image(self, token: SyntaxTreeNode) -> None:
        """Render an image."""
        attrs = getattr(token, 'attrs', {})
        uri = attrs.get('src', '')
        alt = attrs.get('alt', '')
        title = attrs.get('title', '')
        
        image = nodes.image(uri=uri, alt=alt)
        if title:
            image['title'] = title
            
        self.add_line_and_source_path(image, token)
        self.copy_attributes(token, image)
        
        self._current_node.append(image)

    def render_span(self, token: SyntaxTreeNode) -> None:
        """Render an inline span token."""
        # Spans are typically rendered as inline nodes
        # For now, just render children
        self.render_children(token)

    def render_front_matter(self, token: SyntaxTreeNode) -> None:
        """Pass document front matter data."""
        # Get the front matter content
        content = getattr(token, 'content', '{}')
        
        try:
            data = json.loads(content)
        except json.JSONDecodeError:
            data = {}
        
        # Convert to field list
        language_code = self._document.settings.language_code if self._document else 'en'
        field_list = self.dict_to_fm_field_list(data, language_code)
        
        # Add to document
        self._current_node.append(field_list)

    def dict_to_fm_field_list(
        self,
        data: dict[str, Any],
        language_code: str,
        line: int = 0
    ) -> nodes.field_list:
        """Render each key/val pair as a docutils ``field_node``."""
        field_list = nodes.field_list()
        
        # Bibliographic keys that should be parsed as Markdown
        biblio_keys = {
            'author', 'authors', 'organization', 'address', 'contact',
            'version', 'revision', 'status', 'date', 'copyright'
        }
        
        for key, value in data.items():
            field = nodes.field()
            field_name = nodes.field_name(text=key)
            field.append(field_name)
            
            field_body = nodes.field_body()
            
            if key in biblio_keys:
                # Parse as Markdown
                # For now, just add as text
                field_body.append(nodes.Text(str(value)))
            else:
                field_body.append(nodes.Text(str(value)))
                
            field.append(field_body)
            field_list.append(field)
            
        return field_list

    def render_table(self, token: SyntaxTreeNode) -> None:
        """Render a table."""
        table = nodes.table()
        self.add_line_and_source_path(table, token)
        self.copy_attributes(token, table)
        
        # Get table attributes
        attrs = getattr(token, 'attrs', {})
        align = attrs.get('align', 'left')
        
        # Create tgroup with columns
        tgroup = nodes.tgroup()
        
        # Count columns from first row
        num_cols = 1
        if token.children and len(token.children) > 0:
            first_row = token.children[0]
            if hasattr(first_row, 'children'):
                num_cols = len(first_row.children)
        
        for _ in range(num_cols):
            colspec = nodes.colspec()
            tgroup.append(colspec)
        
        # Create table head
        thead = nodes.thead()
        tbody = nodes.tbody()
        
        # Process rows
        in_head = True
        with self.current_node_context(tgroup):
            for child in token.children or []:
                if child.type == 'table_row':
                    if in_head and child.children and any(
                        c.type == 'table_header' for c in child.children
                    ):
                        # This is a header row
                        with self.current_node_context(thead):
                            self.render_children(child)
                        in_head = False
                    else:
                        with self.current_node_context(tbody):
                            self.render_children(child)
        
        tgroup.append(thead)
        tgroup.append(tbody)
        table.append(tgroup)
        
        self._current_node.append(table)

    def render_table_row(self, token: SyntaxTreeNode) -> None:
        """Render a table row."""
        row = nodes.row()
        self.add_line_and_source_path(row, token)
        
        with self.current_node_context(row):
            self.render_children(token)
        
        self._current_node.append(row)

    def render_s(self, token: SyntaxTreeNode) -> None:
        """Render a strikethrough token."""
        # Strikethrough is not natively supported in docutils
        # Render as emphasis with a class
        emph = nodes.emphasis()
        emph['classes'] = ['strikethrough']
        
        with self.current_node_context(emph):
            self.render_children(token)
        
        self._current_node.append(emph)

    def render_math_inline(self, token: SyntaxTreeNode) -> None:
        """Render inline math."""
        content = token.content if hasattr(token, 'content') else ''
        math = nodes.math(text=content)
        self._current_node.append(math)

    def render_math_inline_double(self, token: SyntaxTreeNode) -> None:
        """Render double-dollar inline math."""
        self.render_math_inline(token)

    def render_math_single(self, token: SyntaxTreeNode) -> None:
        """Render single-dollar math."""
        self.render_math_inline(token)

    def render_math_block(self, token: SyntaxTreeNode) -> None:
        """Render a math block."""
        content = token.content if hasattr(token, 'content') else ''
        
        # Check for label
        label = None
        if hasattr(token, 'attrs'):
            label = token.attrs.get('label')
        
        math_block = nodes.math_block(text=content, label=label)
        self.add_line_and_source_path(math_block, token)
        
        self._current_node.append(math_block)

    def render_math_block_label(self, token: SyntaxTreeNode) -> None:
        """Render a math block label."""
        # This is typically handled within render_math_block
        pass

    def render_amsmath(self, token: SyntaxTreeNode) -> None:
        """Render amsmath block."""
        content = token.content if hasattr(token, 'content') else ''
        
        # Parse amsmath content
        # This is a simplified implementation
        math_block = nodes.math_block(text=content)
        self.add_line_and_source_path(math_block, token)
        
        self._current_node.append(math_block)

    def render_footnote_ref(self, token: SyntaxTreeNode) -> None:
        """Footnote references are added as auto-numbered,
        .i.e. `[^a]` is read as rST `[#a]_`
        """
        attrs = getattr(token, 'attrs', {})
        label = attrs.get('label', '')
        
        # Create footnote reference
        ref = nodes.footnote_reference(refid=label)
        self.add_line_and_source_path(ref, token)
        
        self._current_node.append(ref)

    def render_footnote_reference(self, token: SyntaxTreeNode) -> None:
        """Despite the name, this is actually a footnote definition, e.g. `[^a]: ...`"""
        attrs = getattr(token, 'attrs', {})
        label = attrs.get('label', '')
        
        # Create footnote
        footnote = nodes.footnote()
        footnote['ids'] = [label]
        
        # Add label
        label_node = nodes.label(text=label)
        footnote.append(label_node)
        
        # Add content
        with self.current_node_context(footnote):
            self.render_children(token)
        
        self.add_line_and_source_path(footnote, token)
        self._current_node.append(footnote)

    def render_myst_block_break(self, token: SyntaxTreeNode) -> None:
        """Render a MyST block break."""
        # Block breaks are typically ignored or rendered as comments
        pass

    def render_myst_target(self, token: SyntaxTreeNode) -> None:
        """Render a MyST target."""
        attrs = getattr(token, 'attrs', {})
        refid = attrs.get('refid', '')
        
        target = nodes.target(ids=[refid])
        self.add_line_and_source_path(target, token)
        
        self._current_node.append(target)

    def render_myst_line_comment(self, token: SyntaxTreeNode) -> None:
        """Render a MyST line comment."""
        # Line comments are not rendered
        pass

    def render_myst_role(self, token: SyntaxTreeNode) -> None:
        """Render a MyST role."""
        # Roles are handled by the parser
        self.render_children(token)

    def render_colon_fence(self, token: SyntaxTreeNode) -> None:
        """Render a div block, with ``:`` colon delimiters."""
        # Create a container/div
        container = nodes.container()
        self.add_line_and_source_path(container, token)
        self.copy_attributes(token, container)
        
        with self.current_node_context(container):
            self.render_children(token)
        
        self._current_node.append(container)

    def render_dl(self, token: SyntaxTreeNode) -> None:
        """Render a definition list."""
        dl = nodes.definition_list()
        self.add_line_and_source_path(dl, token)
        
        with self.current_node_context(dl):
            self.render_children(token)
        
        self._current_node.append(dl)

    def render_field_list(self, token: SyntaxTreeNode) -> None:
        """Render a field list."""
        field_list = nodes.field_list()
        self.add_line_and_source_path(field_list, token)
        
        with self.current_node_context(field_list):
            self.render_children(token)
        
        self._current_node.append(field_list)

    def render_restructuredtext(self, token: SyntaxTreeNode) -> None:
        """Render the content of the token as restructuredtext."""
        content = token.content if hasattr(token, 'content') else ''
        
        # Parse as RST
        from docutils.parsers.rst import Parser as RSTParser
        from docutils.utils import new_document
        
        settings = self._document.settings if self._document else get_default_settings(RSTParser)
        sub_doc = new_document("substitution", settings=settings)
        
        parser = RSTParser()
        parser.parse(content, sub_doc)
        
        # Copy children to current node
        for child in sub_doc.children:
            self._current_node.append(child)

    def render_directive(
        self,
        token: SyntaxTreeNode,
        name: str,
        arguments: str,
        *,
        additional_options: "dict[str, str] | None" = None
    ) -> None:
        """Render special fenced code blocks as directives.

        :param token: the token to render
        :param name: the name of the directive
        :param arguments: The remaining text on the same line as the directive name.
        """
        content = token.content if hasattr(token, 'content') else ''
        position = token.map[0] if token.map else 1
        
        # Run the directive
        result_nodes = self.run_directive(
            name,
            arguments,
            content,
            position,
            additional_options
        )
        
        # Add the resulting nodes
        for node in result_nodes:
            self._current_node.append(node)

    def run_directive(
        self,
        name: str,
        first_line: str,
        content: str,
        position: int,
        additional_options: "dict[str, str] | None" = None
    ) -> list[nodes.Element]:
        """Run a directive and return the generated nodes.

        :param name: the name of the directive
        :param first_line: The text on the same line as the directive name.
            May be an argument or body text, dependent on the directive
        :param content: All text after the first line. Can include options.
        :param position: The line number of the first line
        :param additional_options: Additional options to add to the directive,
            above those parsed from the content.

        """
        from myst_parser.parsers.directives import parse_directive_text
        
        # Parse directive options and body
        options, body = parse_directive_text(name, first_line, content)
        
        # Add additional options
        if additional_options:
            options.update(additional_options)
        
        # Create the directive
        directive_class = directives.get(name.lower())
        
        if directive_class is None:
            # Directive not found, create a system message
            msg = nodes.system_message(
                level=2,
                type=' directives',
                line=position,
                source=self._document["source"] if self._document else '',
                children=[nodes.Text(f"Unknown directive: {name}")]
            )
            return [msg]
        
        # Create the directive instance
        directive = directive_class()
        
        # Run the directive
        try:
            # Create a StringList for the content
            content_list = StringList(body.split('\n'), source=self._document["source"] if self._document else '', offset=0)
            
            # Run the directive
            result = directive(
                arguments=[first_line] if first_line else [],
                options=options,
                content=content_list,
                lineno=position,
                content_offset=0,
                block_text='',
                state=None,
                state_machine=None
            )
            
            return result if result else []
            
        except DirectiveError as e:
            msg = nodes.system_message(
                level=e.level,
                type=' directives',
                line=position,
                source=self._document["source"] if self._document else '',
                children=[nodes.Text(str(e))]
            )
            return [msg]
        except Exception as e:
            msg = nodes.system_message(
                level=3,
                type=' directives',
                line=position,
                source=self._document["source"] if self._document else '',
                children=[nodes.Text(f"Error in directive {name}: {e}")]
            )
            return [msg]

    def render_substitution_inline(self, token: SyntaxTreeNode) -> None:
        """Render inline substitution {{key}}."""
        self.render_substitution(token, inline=True)

    def render_substitution_block(self, token: SyntaxTreeNode) -> None:
        """Render block substitution {{key}}."""
        self.render_substitution(token, inline=False)

    def render_substitution(self, token: SyntaxTreeNode, inline: bool) -> None:
        """Substitutions are rendered by:

        1. Combining global substitutions with front-matter substitutions
           to create a variable context (front-matter takes priority)
        2. Add the sphinx `env` to the variable context (if available)
        3. Create the string content with Jinja2 (passing it the variable context)
        4. If the substitution is inline and not a directive,
           parse to nodes ignoring block syntaxes (like lists or block-quotes),
           otherwise parse to nodes with all syntax rules.

        """
        # Get the key
        key = getattr(token, 'attrs', {}).get('key', '')
        
        # Get substitutions from env
        substitutions = self._env.get('substitutions', {}) if self._env else {}
        
        # Get front matter substitutions
        fm_substitutions = self._env.get('front_matter', {}).get('substitutions', {}) if self._env else {}
        
        # Combine (front matter takes priority)
        context = {**substitutions, **fm_substitutions}
        
        # Add sphinx env if available
        if self._sphinx_env:
            context['env'] = self._sphinx_env
        
        # Get the template content
        content = token.content if hasattr(token, 'content') else ''
        
        # Render with Jinja2
        try:
            template = jinja2.Template(content)
            rendered = template.render(**context)
        except Exception as e:
            # If rendering fails, just use the original content
            rendered = content
        
        # Parse the rendered content
        if inline:
            # For inline, just add as text
            text_node = nodes.Text(rendered)
            self._current_node.append(text_node)
        else:
            # For block, parse as RST
            self.nested_render_text(rendered, token.map[0] if token.map else 0)

    def render_token(self, token: SyntaxTreeNode) -> None:
        """Render a single token.
        
        This is a helper method that dispatches to the appropriate render method.
        """
        # Map token types to render methods
        render_map = {
            'paragraph': self.render_paragraph,
            'inline': self.render_inline,
            'text': self.render_text,
            'bullet_list': self.render_bullet_list,
            'ordered_list': self.render_ordered_list,
            'list_item': self.render_list_item,
            'em': self.render_em,
            'softbreak': self.render_softbreak,
            'hardbreak': self.render_hardbreak,
            'strong': self.render_strong,
            'blockquote': self.render_blockquote,
            'hr': self.render_hr,
            'code_inline': self.render_code_inline,
            'code_block': self.render_code_block,
            'fence': self.render_fence,
            'heading': self.render_heading,
            'link': self.render_link,
            'html_inline': self.render_html_inline,
            'html_block': self.render_html_block,
            'image': self.render_image,
            'span': self.render_span,
            'front_matter': self.render_front_matter,
            'table': self.render_table,
            'table_row': self.render_table_row,
            's': self.render_s,
            'math_inline': self.render_math_inline,
            'math_inline_double': self.render_math_inline_double,
            'math_single': self.render_math_single,
            'math_block': self.render_math_block,
            'math_block_label': self.render_math_block_label,
            'amsmath': self.render_amsmath,
            'footnote_ref': self.render_footnote_ref,
            'footnote_reference': self.render_footnote_reference,
            'myst_block_break': self.render_myst_block_break,
            'myst_target': self.render_myst_target,
            'myst_line_comment': self.render_myst_line_comment,
            'myst_role': self.render_myst_role,
            'colon_fence': self.render_colon_fence,
            'dl': self.render_dl,
            'field_list': self.render_field_list,
            'restructuredtext': self.render_restructuredtext,
            'substitution_inline': self.render_substitution_inline,
            'substitution_block': self.render_substitution_block,
        }
        
        # Get the render method
        render_method = render_map.get(token.type)
        
        if render_method is None:
            # Try to find a method named render_<type>
            method_name = f"render_{token.type}"
            render_method = getattr(self, method_name, None)
        
        if render_method is not None:
            render_method(token)
        else:
            # Unknown token type - try to render children
            if token.children:
                self.render_children(token)


def html_meta_to_nodes(
    data: dict[str, Any], document: nodes.document, line: int, reporter: Reporter
) -> list[nodes.meta | nodes.system_message]:
    """Replicate the `meta` directive,
    by converting a dictionary to a list of pending meta nodes

    See:
    https://www.sphinx-doc.org/en/master/usage/restructuredtext/basics.html#html-metadata
    """
    if not data:
        return []

    output = []

    for key, value in data.items():
        content = str(value or "")
        meta_node = nodes.meta(content)
        meta_node.source = document["source"]
        meta_node.line = line
        meta_node["content"] = content
        try:
            if not content:
                raise ValueError("No content")
            for i, key_part in enumerate(key.split()):
                if "=" not in key_part and i == 0:
                    meta_node["name"] = key_part
                    continue
                if "=" not in key_part:
                    raise ValueError(f"no '=' in {key_part}")
                attr_name, attr_val = key_part.split("=", 1)
                if not (attr_name and attr_val):
                    raise ValueError(f"malformed {key_part}")
                meta_node[attr_name.lower()] = attr_val
        except ValueError as error:
            msg = reporter.error(f'Error parsing meta tag attribute "{key}": {error}.')
            output.append(msg)
        else:
            output.append(meta_node)

    return output


def clean_astext(node: nodes.Element) -> str:
    """Like node.astext(), but ignore images.
    Copied from sphinx.
    """
    node = node.deepcopy()
    for img in findall(node)(nodes.image):
        img["alt"] = ""
    for raw in list(findall(node)(nodes.raw)):
        raw.parent.remove(raw)
    return node.astext()


_SLUGIFY_CLEAN_REGEX = re.compile(r"[^\w\u4e00-\u9fff\- ]")


def default_slugify(title: str) -> str:
    """Default slugify function.

    This aims to mimic the GitHub Markdown format, see:

    - https://github.com/jch/html-pipeline/blob/master/lib/html/pipeline/toc_filter.rb
    - https://gist.github.com/asabaylus/3071099
    """
    return _SLUGIFY_CLEAN_REGEX.sub("", title.lower().replace(" ", "-"))


def compute_unique_slug(
    token_tree: SyntaxTreeNode,
    slugs: Iterable[str],
    slug_func: None | Callable[[str], str] = None,
) -> str:
    """Compute the slug for a token.

    This directly mirrors the logic in `mdit_py_plugins.anchors_plugin`
    """
    slug_func = default_slugify if slug_func is None else slug_func
    tokens = token_tree.to_tokens()
    inline_token = tokens[1]
    title = "".join(
        child.content
        for child in (inline_token.children or [])
        if child.type in ["text", "code_inline"]
    )
    slug = slug_func(title)
    i = 1
    while slug in slugs:
        slug = f"{slug}-{i}"
        i += 1
    return slug
