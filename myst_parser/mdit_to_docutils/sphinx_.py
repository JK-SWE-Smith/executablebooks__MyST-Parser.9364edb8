"""Convert Markdown-it tokens to docutils nodes, including sphinx specific elements."""

from __future__ import annotations

import os
from pathlib import Path
from typing import cast
from uuid import uuid4

from docutils import nodes
from markdown_it.tree import SyntaxTreeNode
from sphinx import addnodes
from sphinx.domains.math import MathDomain
from sphinx.environment import BuildEnvironment
from sphinx.ext.intersphinx import InventoryAdapter
from sphinx.util import logging

from myst_parser import inventory
from myst_parser.mdit_to_docutils.base import DocutilsRenderer, token_line
from myst_parser.warnings_ import MystWarnings

LOGGER = logging.getLogger(__name__)


class SphinxRenderer(DocutilsRenderer):
    """A markdown-it-py renderer to populate (in-place) a `docutils.document` AST.

    This is sub-class of `DocutilsRenderer` that handles sphinx specific aspects,
    such as cross-referencing.
    """

    @property
    def sphinx_env(self) -> BuildEnvironment:
        """Return the Sphinx environment."""
        return self.env

    def _process_wrap_node(self, wrap_node: nodes.Element, token:
        SyntaxTreeNode, explicit: bool, classes: list[str], path_dest: str):
        """Process a wrap node, which is a node that wraps a link."""
        # Get the inner reference node
        ref_node = wrap_node.children[0] if wrap_node.children else None
        if ref_node is None:
            return

        # Set classes on the wrap node
        if classes:
            wrap_node['classes'].extend(classes)

        # Handle the path destination
        if path_dest:
            # Check if it's a relative path that needs handling
            if not path_dest.startswith(('http://', 'https://', '#')):
                # Handle relative paths
                path_dest = self._handle_relative_docs(path_dest)
            ref_node['refuri'] = path_dest

    def _handle_relative_docs(self, destination: str) -> str:
        """Make the path relative to an "including" document

        This is set when using the `relative-docs` option of the MyST `include` directive
        """
        # Get the current document's directory
        current_doc = self.document.settings.get('source', '')
        if current_doc:
            doc_dir = os.path.dirname(current_doc)
            # If destination is relative, make it relative to including doc
            if not os.path.isabs(destination):
                # Combine with the including document's directory
                destination = os.path.normpath(os.path.join(doc_dir, destination))
                # Convert to relative path from source root if possible
                src_dir = self.sphinx_env.srcdir
                try:
                    destination = os.path.relpath(destination, src_dir)
                except ValueError:
                    # On Windows, relpath can fail if paths are on different drives
                    pass
        return destination

    def render_link_project(self, token: SyntaxTreeNode) -> None:
        """Render a link to a project (intersphinx reference)."""
        # Get the link target from the token
        dest = token.attrGet('href') or ''
        text = token.children[0].content if token.children else ''

        # Look up the target in inventories
        matches = self.get_inventory_matches(
            invs=None,
            domains=None,
            otypes=None,
            target=dest
        )

        if matches:
            # Create a reference node to the matched target
            match = matches[0]
            ref_node = addnodes.pending_xref(
                text,
                refdomain=match.domain,
                reftype=match.typ,
                reftarget=match.target,
                refdoc=self.sphinx_env.docname,
            )
            ref_node['classes'] = ['external', f'{match.domain}:{match.typ}']
            self.current_node.append(ref_node)
        else:
            # No match found, render as unknown link
            self.render_link_unknown(token)

    def render_link_path(self, token: SyntaxTreeNode) -> None:
        """Render a link to a path."""
        dest = token.attrGet('href') or ''
        text = token.children[0].content if token.children else ''

        # Handle relative paths
        dest = self._handle_relative_docs(dest)

        # Create a reference node
        ref_node = nodes.reference(text, text, refuri=dest)
        ref_node['classes'] = ['internal', 'path']
        self.current_node.append(ref_node)

    def render_link_unknown(self, token: SyntaxTreeNode) -> None:
        """Render link token `[text](link "title")`,
        where the link has not been identified as an external URL.
        """
        dest = token.attrGet('href') or ''
        title = token.attrGet('title') or ''
        text = token.children[0].content if token.children else ''

        # Check if it's a internal reference (starts with #)
        if dest.startswith('#'):
            # Internal reference
            ref_node = nodes.reference(text, text, refuri=dest)
            ref_node['classes'] = ['internal', 'xref']
            self.current_node.append(ref_node)
        elif dest.startswith('http://') or dest.startswith('https://'):
            # External URL
            ref_node = nodes.reference(text, text, refuri=dest, refexterna=True)
            ref_node['classes'] = ['external']
            if title:
                ref_node['title'] = title
            self.current_node.append(ref_node)
        else:
            # Try to resolve as a document path
            self.render_link_path(token)

    def get_inventory_matches(self, *, invs: (str | None), domains: (str |
        None), otypes: (str | None), target: (str | None)) -> list[inventory
        .InvMatch]:
        """Get inventory matches for cross-references."""
        # Get the inventory adapter from Sphinx environment
        inv_adapter = InventoryAdapter(self.sphinx_env)

        matches = []
        try:
            # Look up the target in the inventories
            for inv_name in (invs or [None]):
                inv = inv_adapter.get_inventory(inv_name) if inv_name else inv_adapter
                if inv is None:
                    continue

                # Search through the inventory for matches
                for inv_type, inv_data in inv.items():
                    if otypes and inv_type not in otypes:
                        continue

                    if isinstance(inv_data, dict):
                        for item_name, item_data in inv_data.items():
                            if item_name == target:
                                # Found a match
                                domain = ''
                                if ':' in inv_type:
                                    # Parse domain:object_type format
                                    parts = inv_type.split(':', 1)
                                    if len(parts) == 2:
                                        domain, obj_type = parts
                                    else:
                                        obj_type = inv_type
                                else:
                                    obj_type = inv_type

                                if domains and domain not in domains:
                                    continue

                                matches.append(inventory.InvMatch(
                                    target=target,
                                    domain=domain,
                                    typ=obj_type,
                                    priority=1,
                                ))
        except Exception:
            pass

        return matches

    def render_math_block_label(self, token: SyntaxTreeNode) -> None:
        """Render math with referenceable labels, e.g. ``$a=1$ (label)``."""
        # Get the math content
        content = token.content if hasattr(token, 'content') else ''

        # Extract label if present
        label = None
        if '(' in content and ')' in content:
            # Try to extract label from content like "a=1 (label)"
            import re
            match = re.search(r'\(([^)]+)\)\s*$', content)
            if match:
                label = match.group(1)
                # Remove label from content
                content = re.sub(r'\s*\([^)]+\)\s*$', '', content).strip()

        # Create math block node
        math_node = nodes.math_block(content, content, nowrap=False)
        math_node['classes'] = ['math']

        if label:
            math_node['label'] = label

        # Add target for cross-referencing
        target = self.add_math_target(math_node)
        if target is not None:
            self.current_node.append(target)

        self.current_node.append(math_node)
        self.current_node = math_node

    def _random_label(self) -> str:
        """Generate a random label for math blocks."""
        return f'math-{uuid4().hex[:8]}'

    def render_amsmath(self, token: SyntaxTreeNode) -> None:
        """Renderer for the amsmath extension."""
        # Get the amsmath environment type and content
        env_type = token.attrGet('env') or 'align'
        content = token.content if hasattr(token, 'content') else ''

        # Create the appropriate math node based on environment type
        if env_type in ('align', 'alignat', 'gathered', 'aligned', 'gather'):
            # Multi-line math environment
            math_node = nodes.math_block(content, content, nowrap=False)
            math_node['classes'] = ['amsmath', env_type]

            # Generate a label if not present
            label = self._random_label()
            math_node['label'] = label

            # Add target
            target = self.add_math_target(math_node)
            if target is not None:
                self.current_node.append(target)

            self.current_node.append(math_node)
            self.current_node = math_node
        else:
            # Single equation
            math_node = nodes.math_block(content, content, nowrap=False)
            math_node['classes'] = ['amsmath', env_type]
            self.current_node.append(math_node)
            self.current_node = math_node

    def add_math_target(self, node: nodes.math_block) -> nodes.target:
        """Add a target node for math block cross-references."""
        # Get or generate label
        label = node.get('label')
        if not label:
            label = self._random_label()
            node['label'] = label

        # Create target node
        target = nodes.target(ids=[label], refuri='')
        target['classes'] = ['math-target']

        # Register with Sphinx math domain
        math_domain = self.sphinx_env.get_domain('math')
        if math_domain:
            docname = self.sphinx_env.docname
            math_domain.note_equation(
                docname,
                label,
                location=node,
            )

        return target
